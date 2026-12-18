"""Model lanes (Stage 4.1): the bot's "brain" is a setting, not a code change.

Why: a 14B model on a 2 GB-GPU laptop took 5-8 minutes per turn. Production needs
a brain that answers in seconds, costs almost nothing and survives a provider outage.

How it works
  * Up to three LANES, each "provider:model", tried in order:  primary -> backup -> local
      LLM_PRIMARY=anthropic:claude-haiku-5-5      (paid, fast)
      LLM_BACKUP=groq:openai/gpt-oss-120b         (a different provider; free tiers have low limits)
      LLM_LOCAL=ollama:llama3.1:8b                (free but slow: last resort)
  * Hosted lanes get a short timeout and one retry; then the next lane is used.
  * A lane that fails with a bad key / no credit / rate limit is paused for a while
    (circuit breaker) and the operator is told once a day.
  * Paid lanes are skipped when today's budget is used up (see budget.py).
  * If every lane fails the caller gets LaneUnavailable and shows the limited-mode message.
  * The guards in agent.py apply to every lane, whatever model is behind it.
"""
import os
import re
import threading
import time
from dataclasses import dataclass

from langchain_core.messages import HumanMessage, SystemMessage

from app import budget, openrouter_catalog
from app.config import (LLM_BACKUP, LLM_LOCAL, LLM_MAX_OUTPUT_TOKENS, LLM_PRIMARY,
                        LLM_TIMEOUT_HOSTED, LLM_TIMEOUT_LOCAL, OLLAMA_BASE_URL,
                        OLLAMA_KEEP_ALIVE, OLLAMA_NUM_CTX)
from app.session import STATE_MSG_NAME

SUPPORTED = ("anthropic", "openai", "groq", "gemini", "openrouter", "mistral", "cerebras", "ollama")
KEY_ENV = {"anthropic": "ANTHROPIC_API_KEY", "openai": "OPENAI_API_KEY", "groq": "GROQ_API_KEY",
           "gemini": "GEMINI_API_KEY", "openrouter": "OPENROUTER_API_KEY",
           "mistral": "MISTRAL_API_KEY", "cerebras": "CEREBRAS_API_KEY"}
# OpenAI-compatible endpoints (verify against each provider's docs before relying on them)
BASE_URL = {"groq": "https://api.groq.com/openai/v1",
            "gemini": "https://generativelanguage.googleapis.com/v1beta/openai/",
            "openrouter": "https://openrouter.ai/api/v1",
            "mistral": "https://api.mistral.ai/v1",
            "cerebras": "https://api.cerebras.ai/v1"}


SHORT_WAIT_SECONDS = 6.0     # a rate limit this short is waited out inside the turn, then retried once
MAX_REST_SECONDS = 120       # the longest a rate-limited lane is rested


class MissingKey(Exception):
    pass


class MissingPackage(Exception):
    pass


class LaneUnavailable(Exception):
    """No lane could answer. `tried` is [(lane label, reason), ...]; `timings` the ms each attempt took."""
    def __init__(self, tried, timings=None):
        super().__init__("no model lane available: " + (", ".join(f"{a}={b}" for a, b in tried) or "none configured"))
        self.tried = tried
        self.timings = list(timings or [])


@dataclass(frozen=True)
class Lane:
    slot: str        # primary | backup | local
    provider: str
    model: str

    @property
    def hosted(self) -> bool:
        return self.provider != "ollama"

    @property
    def label(self) -> str:
        return f"{self.slot}:{self.provider}:{self.model}"


@dataclass
class Use:
    """What one model call used (for diagnostics, cost and speed measurement)."""
    lane: Lane
    ms: int
    in_tokens: int
    out_tokens: int
    cost_micro: int
    load_ms: int = 0
    prefill_ms: int = 0
    decode_ms: int = 0


def parse_lane(slot: str, spec: str) -> Lane | None:
    spec = (spec or "").strip()
    if not spec:
        return None
    provider, sep, model = spec.partition(":")        # split ONCE: ollama models contain ':'
    provider = provider.strip().lower()
    if not sep or not model.strip():
        raise ValueError(f"LLM_{slot.upper()}='{spec}' must look like provider:model "
                         "(for example anthropic:claude-haiku-5-5)")
    if provider not in SUPPORTED:
        raise ValueError(f"unknown provider '{provider}' in LLM_{slot.upper()}; "
                         f"supported: {', '.join(SUPPORTED)}")
    return Lane(slot, provider, model.strip())


def configured_lanes() -> list[Lane]:
    lanes = []
    for slot, spec in (("primary", LLM_PRIMARY), ("backup", LLM_BACKUP), ("local", LLM_LOCAL)):
        try:
            lane = parse_lane(slot, spec)
        except ValueError as e:
            print(f"[llm] ignoring lane: {e}")
            continue
        if lane:
            lanes.append(lane)
    return lanes


def has_key(lane: Lane) -> bool:
    return (not lane.hosted) or bool(os.getenv(KEY_ENV[lane.provider], "").strip())


def _supported_kwargs(cls, wanted: dict) -> dict:
    """Pass only options this installed version of the class understands, so an older
    langchain package can never stop the app from starting."""
    fields = getattr(cls, "model_fields", {}) or {}
    names = set(fields)
    for f in fields.values():
        if getattr(f, "alias", None):
            names.add(f.alias)
        if isinstance(getattr(f, "validation_alias", None), str):
            names.add(f.validation_alias)
    return {k: v for k, v in wanted.items() if k in names}


def make_chat_model(lane: Lane):
    if lane.provider == "ollama":
        from langchain_ollama import ChatOllama
        wanted = {"model": lane.model, "base_url": OLLAMA_BASE_URL, "temperature": 0,
                  "num_ctx": OLLAMA_NUM_CTX, "keep_alive": OLLAMA_KEEP_ALIVE,
                  "num_predict": LLM_MAX_OUTPUT_TOKENS,
                  "client_kwargs": {"timeout": LLM_TIMEOUT_LOCAL}}
        if lane.model.lower().startswith("qwen3"):
            wanted["think"] = False                      # qwen3 "thinking" is far too slow here
        return ChatOllama(**_supported_kwargs(ChatOllama, wanted))
    key = os.getenv(KEY_ENV[lane.provider], "").strip()
    if not key:
        raise MissingKey(f"{KEY_ENV[lane.provider]} is not set")
    common = {"model": lane.model, "api_key": key, "timeout": LLM_TIMEOUT_HOSTED,
              "max_retries": 0, "max_tokens": LLM_MAX_OUTPUT_TOKENS, "temperature": 0}
    if lane.provider == "anthropic":
        try:
            from langchain_anthropic import ChatAnthropic
        except ImportError as e:
            raise MissingPackage("run:  pip install langchain-anthropic") from e
        return ChatAnthropic(**_supported_kwargs(ChatAnthropic, common))
    try:
        from langchain_openai import ChatOpenAI
    except ImportError as e:
        raise MissingPackage("run:  pip install langchain-openai") from e
    if lane.provider in BASE_URL:
        common["base_url"] = BASE_URL[lane.provider]
    return ChatOpenAI(**_supported_kwargs(ChatOpenAI, common))


_BILLING_PHRASES = ("credit balance is too low", "insufficient_quota", "exceeded your current quota",
                    "payment required", "billing_hard_limit", "out of credits")


def classify(e: Exception) -> str:
    """auth | billing | rate_limit | transient | other

    Order matters. A provider's 429 message often ends with an upgrade link that contains
    the word "billing" (Groq's does), so billing is decided only by SPECIFIC phrases or 402,
    and a plain rate limit is never mistaken for a payment problem."""
    name = type(e).__name__.lower()
    text = str(e).lower()
    status = getattr(e, "status_code", None) or getattr(getattr(e, "response", None), "status_code", None)
    if status in (401, 403) or "authentication" in name or "invalid api key" in text:
        return "auth"
    if status == 402 or any(p in text for p in _BILLING_PHRASES):
        return "billing"
    if status == 429 or "ratelimit" in name or "rate limit" in text or "rate_limit" in text:
        return "rate_limit"
    if (isinstance(status, int) and status >= 500) or "timeout" in name or "timed out" in text \
            or "connect" in name or "overloaded" in text or isinstance(e, (TimeoutError, ConnectionError)):
        return "transient"
    return "other"


def retry_after(e: Exception) -> float | None:
    """How long the provider asked us to wait, in seconds (header or message), else None."""
    headers = getattr(getattr(e, "response", None), "headers", None)
    try:
        if headers and headers.get("retry-after"):
            return float(headers.get("retry-after"))
    except (TypeError, ValueError, AttributeError):
        pass
    text = str(e).lower()
    m = re.search(r"try again in (\d+(?:\.\d+)?)\s*ms", text)            # milliseconds first
    if m:
        return float(m.group(1)) / 1000
    m = re.search(r"try again in (?:(\d+)m(?!s))?\s*(?:(\d+(?:\.\d+)?)s)?", text)
    if m and (m.group(1) or m.group(2)):
        return int(m.group(1) or 0) * 60 + float(m.group(2) or 0)
    return None


def fold_state_note(msgs: list) -> list:
    """Some providers reject a system message in the MIDDLE of a conversation. Fold the
    per-turn state note into the customer message that follows it instead."""
    out, pending = [], None
    for m in msgs:
        if isinstance(m, SystemMessage) and getattr(m, "name", None) == STATE_MSG_NAME:
            pending = m.content
            continue
        if pending is not None and isinstance(m, HumanMessage):
            m = HumanMessage(content=f"<system_state>\n{pending}\n</system_state>\n\n{m.content}")
            pending = None
        out.append(m)
    if pending is not None:
        out.append(HumanMessage(content=f"<system_state>\n{pending}\n</system_state>"))
    return out


def shape_for_lane(lane: Lane, msgs: list) -> list:
    return fold_state_note(msgs) if lane.hosted else list(msgs)


def _text(m) -> str:
    c = m["content"] if isinstance(m, dict) else getattr(m, "content", "")
    return c if isinstance(c, str) else str(c)


def usage_from(new_msgs: list) -> tuple[int, int, int, int, int]:
    """-> (input tokens, output tokens, load ms, prefill ms, decode ms) summed over the AI messages."""
    i = o = load = pre = dec = 0
    for m in new_msgs:
        if getattr(m, "type", "") != "ai":
            continue
        u = getattr(m, "usage_metadata", None) or {}
        md = getattr(m, "response_metadata", None) or {}
        if u:
            i += int(u.get("input_tokens", 0))
            o += int(u.get("output_tokens", 0))
        elif md.get("prompt_eval_count") is not None:          # Ollama's own counts
            i += int(md.get("prompt_eval_count") or 0)
            o += int(md.get("eval_count") or 0)
        load += int(md.get("load_duration", 0) or 0) // 1_000_000
        pre += int(md.get("prompt_eval_duration", 0) or 0) // 1_000_000
        dec += int(md.get("eval_duration", 0) or 0) // 1_000_000
    return i, o, load, pre, dec


FAIL_FAST_MARKERS = ("empty response",)


def fail_fast(e: Exception) -> bool:
    """A temporary error that retrying the same model will not cure, so go straight to the next lane. Seen live:
    OpenRouter's "502 Provider returned an empty response" on tool calls failed on BOTH attempts every time
    (five of five), wasting about 5 seconds per customer message."""
    return any(m in str(e).lower() for m in FAIL_FAST_MARKERS)


def block_reason(lane) -> str | None:
    """Why a lane may not run, worded for the banner: the MODEL CHECK first (an OpenRouter name that does not
    exist, or a model that cannot use tools), then the PRICE GUARD."""
    m = openrouter_catalog.model_problem(lane)
    if m:
        return f"BLOCKED by the model check: {m}"
    p = budget.price_problem(lane)
    if p:
        return f"BLOCKED by the price guard: {p}"
    return None


class LaneRouter:
    """Drop-in for the old `agent`: .invoke({"messages": [...]}) -> {"messages": [...]}."""

    def __init__(self, prompt=None, tools=None, lanes=None, graph_builder=None,
                 clock=time.monotonic, sleep=time.sleep):
        self.prompt, self.tools = prompt, list(tools or [])
        self.lanes = configured_lanes() if lanes is None else list(lanes)
        self._builder = graph_builder or self._real_graph
        self._graphs, self._down_until, self._fails = {}, {}, {}
        self._alerted: dict[str, str] = {}                   # lane label -> day of its price-guard alert
        self._clock, self._sleep = clock, sleep
        self._tl = threading.local()                          # per-thread: last use + errors

    # ----- read-only helpers -----
    @property
    def last(self) -> Use | None:
        return getattr(self._tl, "last", None)

    @property
    def last_errors(self) -> list:
        return getattr(self._tl, "errors", [])

    def describe(self) -> list[str]:
        if not self.lanes:
            return ["no model lane configured: set LLM_PRIMARY or LLM_LOCAL"]
        out = []
        for lane in self.lanes:
            problem = block_reason(lane)
            if not has_key(lane):
                state = f"OFF ({KEY_ENV.get(lane.provider)} not set)"
            elif problem:
                state = problem
                if problem.startswith("BLOCKED by the model check"):   # a price means nothing for a model that is not there
                    out.append(f"{lane.label}: {state}")
                    continue
            else:
                state = "ready"
            a, b, assumed = budget.price_for(lane)
            price = "free" if not (a or b) else f"${a:g}/${b:g} per M tokens" + (" (ASSUMED: set LLM_PRICE_" + lane.slot.upper() + ")" if assumed else "")
            if budget.price_source(lane) == "openrouter":
                price += " (price from OpenRouter)"
                note = budget.price_override_note(lane)
                if note:
                    price += f" [NOTE: {note}]"
            estimate = budget.estimate_text(lane)
            marker = budget.DEMO_ONLY if state == "ready" and budget.free_hosted(lane) else ""
            out.append(f"{lane.label}: {state}, {price}" + (f", {estimate}" if estimate else "") + (f", {marker}" if marker else ""))
        return out

    def available_lanes(self) -> list[Lane]:
        now = self._clock()
        return [ln for ln in self.lanes
                if has_key(ln) and self._down_until.get(ln.label, 0) <= now and budget.lane_allowed(ln)
                and block_reason(ln) is None]

    def _alert_blocked(self) -> None:
        """Tell the operator, at most once a day per lane, that the price guard switched a lane off."""
        day = budget.today()
        for ln in self.lanes:
            if not has_key(ln) or self._alerted.get(ln.label) == day:
                continue
            model = openrouter_catalog.model_problem(ln)
            problem = None if model else budget.price_problem(ln)
            if model or problem:
                self._alerted[ln.label] = day
                if model:
                    budget.notify_operator(f"lane_model_blocked:{ln.label}",
                                           f"Model lane {ln.label} is switched off by the model check: {model}")
                else:
                    budget.notify_operator(f"lane_price_blocked:{ln.label}",
                                           f"Model lane {ln.label} is switched off by the price guard: {problem}")

    # ----- building -----
    def _real_graph(self, lane: Lane):
        from langgraph.prebuilt import create_react_agent
        return create_react_agent(make_chat_model(lane), self.tools, prompt=self.prompt)

    def _graph(self, lane: Lane):
        if lane.label not in self._graphs:
            self._graphs[lane.label] = self._builder(lane)
        return self._graphs[lane.label]

    # ----- failures -----
    @property
    def last_timings(self) -> list:
        return getattr(self._tl, "timings", [])

    def _failed(self, lane: Lane, kind: str, err: Exception, wait: float | None = None) -> None:
        label, now = lane.label, self._clock()
        print(f"[llm] {label} failed ({kind}): {err!r}")
        if kind in ("auth", "billing"):
            self._down_until[label] = now + 1800
            budget.notify_operator(f"lane_{kind}:{label}",
                                   f"Model lane {label} stopped ({kind}). Check its API key and credit.")
        elif kind == "rate_limit":
            rest = 60.0 if wait is None else min(max(wait + 1.0, 2.0), MAX_REST_SECONDS)
            self._down_until[label] = now + rest
        elif kind == "transient":
            self._fails[label] = self._fails.get(label, 0) + 1
            if self._fails[label] >= 3:
                self._down_until[label] = now + 60
                self._fails[label] = 0

    @staticmethod
    def _run_hook(hook) -> None:
        if hook:
            try:
                hook()
            except Exception as e:                           # an undo hook must never break the turn
                print(f"[llm] before_retry hook failed: {e!r}")

    # ----- the call -----
    def invoke(self, inp: dict, config=None) -> dict:
        """inp["messages"]: the conversation. inp["before_retry"] (optional): called before every
        attempt that follows a failure, so the caller can undo side effects a half-finished
        attempt left behind (tools may already have run)."""
        msgs = list(inp["messages"])
        before_retry = inp.get("before_retry")
        self._tl.last, self._tl.errors, self._tl.timings = None, [], []
        self._alert_blocked()
        tried: list[tuple[str, str]] = []
        timings: list[int] = []
        for lane in self.available_lanes():
            waited = False
            for attempt in range(2 if lane.hosted else 1):
                if tried:
                    self._run_hook(before_retry)
                started = self._clock()
                shaped = shape_for_lane(lane, msgs)
                try:
                    graph = self._graph(lane)
                    result = graph.invoke({"messages": shaped}, config) if config else graph.invoke({"messages": shaped})
                except Exception as e:                       # classify, then retry or move on
                    kind = classify(e)
                    wait = retry_after(e) if kind == "rate_limit" else None
                    self._failed(lane, kind, e, wait)
                    tried.append((lane.label, kind))
                    timings.append(int((self._clock() - started) * 1000))
                    if kind == "transient" and not fail_fast(e) and attempt < (1 if lane.hosted else 0):
                        self._sleep(0.5)                     # only when a second attempt follows: no wait before giving up
                        continue
                    if kind == "rate_limit" and wait is not None and wait <= SHORT_WAIT_SECONDS and not waited:
                        waited = True                        # a few seconds: wait it out and retry once
                        self._sleep(wait + 0.3)
                        self._down_until.pop(lane.label, None)
                        continue
                    break
                self._fails[lane.label] = 0
                ms = int((self._clock() - started) * 1000)
                new = list(result["messages"])[len(shaped):]
                self._tl.last = self._usage(lane, shaped, new, ms)
                self._tl.errors, self._tl.timings = tried, timings
                return {"messages": msgs + new}              # indexes stay valid for the caller
        self._tl.errors, self._tl.timings = tried, timings
        raise LaneUnavailable(tried, timings)

    def prepare(self) -> list[dict]:
        """Load every available lane NOW (import its package, build its graph) so the first
        customer does not pay that start-up cost. Never raises."""
        self._alert_blocked()
        out = []
        for lane in self.available_lanes():
            started = self._clock()
            try:
                self._graph(lane)
                ok, err = True, ""
            except Exception as e:
                ok, err = False, f"{type(e).__name__}: {e}"
            out.append({"lane": lane.label, "ok": ok, "ms": int((self._clock() - started) * 1000), "error": err})
        return out

    def _usage(self, lane: Lane, shaped: list, new: list, ms: int) -> Use:
        i, o, load, pre, dec = usage_from(new)
        if lane.hosted and not (i or o):                    # provider gave no counts: estimate
            calls = max(1, sum(1 for m in new if getattr(m, "type", "") == "ai"))
            i = sum(len(_text(m)) for m in shaped) // 4 * calls
            o = sum(len(_text(m)) for m in new if getattr(m, "type", "") == "ai") // 4
        return Use(lane, ms, i, o, budget.record(lane, i, o), load, pre, dec)

    def warm_up(self) -> bool:
        """Load the local model into memory before the first customer arrives.
        Only when the local model is the FIRST lane (otherwise it would waste memory)."""
        lanes = self.available_lanes()
        if not lanes or lanes[0].hosted:
            return False
        try:
            make_chat_model(lanes[0]).invoke("hi")
            return True
        except Exception as e:
            print(f"[llm] warm-up skipped: {e!r}")
            return False
