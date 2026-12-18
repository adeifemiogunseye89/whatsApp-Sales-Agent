"""Check every model lane with ONE tiny real call and say, in plain English, what to fix.

Run from the project folder:
    python -m check_lanes             test each lane in your .env (primary, backup, local)
    python -m check_lanes --models    also list the chat models each key can use
    python -m check_lanes --all       the same, plus the models hidden as not-chat (in case the filter is wrong)
    python -m check_lanes --where     which .env file is read and where each setting really comes from
                                      (a PowerShell or Windows variable beats the .env file)
    python -m check_lanes --models --find gemini --max-out 3
                                      OpenRouter lanes: list models from OpenRouter's own list with prices and tool
                                      support, filtered by a word and a top output price (dollars per million)

Why: a lane can be "ready" in the banner and still fail on the first real message
(no credit, a retired model name, a rate limit). This finds out BEFORE a customer does.
It makes one call of a few tokens per lane: a fraction of a naira, nothing if the lane is free.
"""
import os
import re
import sys
import time

import httpx

from app import budget, llm, openrouter_catalog
from app.config import LLM_TIMEOUT_LOCAL, OLLAMA_BASE_URL
from app.textfmt import safe_console


def _http_get(url: str, headers: dict | None = None) -> dict:
    r = httpx.get(url, headers=headers, timeout=15)
    r.raise_for_status()
    return r.json()


# Words that mark a model as NOT a chat model (image, speech, embedding, safety, research agents...).
# Matched against whole words of the name, so "alive" or "deliver" are never caught by accident.
NON_CHAT_WORDS = {"embed", "embedding", "embeddings", "tts", "audio", "image", "imagen", "veo", "live",
                  "whisper", "orpheus", "guard", "safeguard", "moderation", "transcribe", "speech", "aqa",
                  "computer", "antigravity", "research", "rerank", "realtime", "dall", "sora",
                  "lyria", "banana", "robotics", "genie"}       # music, image-editing, robotics and world models


class ModelList(list):
    """A plain list of names that also remembers which non-chat models were hidden."""
    hidden = 0
    hidden_names: list = []


def is_chat_model(name: str) -> bool:
    words = re.split(r"[^a-z0-9.]+", name.lower())
    return not any(w in NON_CHAT_WORDS or w.startswith("embed") for w in words if w)


def _copy_ready(name: str) -> str:
    return name[len("models/"):] if name.startswith("models/") else name      # Gemini lists "models/<name>"


def list_models(lane, http_get=_http_get, limit: int | None = None) -> ModelList:
    """The CHAT models this lane's key can use, with names ready to paste into .env:
    non-chat models (image, speech, embedding, safety) are hidden and counted, the
    'models/' prefix is dropped, and nothing is cut off. Empty if the list cannot be fetched."""
    try:
        if lane.provider == "ollama":
            data = http_get(f"{OLLAMA_BASE_URL.rstrip('/')}/api/tags")
            names = [m["name"] for m in data.get("models", [])]
        else:
            key = os.getenv(llm.KEY_ENV[lane.provider], "")
            if lane.provider == "anthropic":
                data = http_get("https://api.anthropic.com/v1/models",
                                {"x-api-key": key, "anthropic-version": "2023-06-01"})
            else:
                base = llm.BASE_URL.get(lane.provider, "https://api.openai.com/v1")
                data = http_get(base.rstrip("/") + "/models", {"Authorization": f"Bearer {key}"})
            names = [m["id"] for m in data.get("data", [])]
    except Exception:
        return ModelList()
    clean = {_copy_ready(n) for n in names}
    chat = sorted(n for n in clean if is_chat_model(n))
    out = ModelList(chat if limit is None else chat[:limit])
    out.hidden = len(clean) - len(chat)
    out.hidden_names = sorted(n for n in clean if not is_chat_model(n))
    return out


def _one_line(err, limit: int = 300) -> str:
    """The provider's own words, on one line: the most useful clue when a call fails."""
    return " ".join(str(err).split())[:limit]


def _wrap(names: list[str], width: int = 100) -> list[str]:
    lines, line = [], ""
    for n in names:
        piece = n + ", "
        if line and len(line) + len(piece) > width:
            lines.append(line.rstrip(", "))
            line = ""
        line += piece
    if line:
        lines.append(line.rstrip(", "))
    return lines


def explain(kind: str, lane, err: Exception, wait: float | None = None, models: list[str] | None = None) -> str:
    """Plain-English cause and fix for a failed lane."""
    key_name = llm.KEY_ENV.get(lane.provider, "")
    if kind == "price_guard":
        return f"The price guard has switched this lane off because {err}."
    if kind == "model_check":
        return f"The model check has switched this lane off because {err}"
    if kind == "no_key":
        return f"No API key found. Add {key_name}=... to your .env file (see CUSTOMIZE.md, section 8)."
    if kind == "no_package":
        return f"A needed package is missing. {err}"
    if kind == "auth":
        return ("The provider rejected the key. Check it was copied completely (no spaces or quotes), "
                "has not been revoked, and belongs to this provider. If unsure, create a new key in "
                "the provider's console and update .env.")
    if kind == "billing":
        return ("The account has no usable credit or has reached its spending limit. Add credit on the "
                "provider's billing page, or use a different lane. (A chat subscription such as Claude "
                "Pro is separate from API credit.)")
    if kind == "rate_limit":
        extra = f" It asked for a wait of about {wait:g} seconds." if wait else ""
        return ("The provider's request or token limit was reached." + extra + " Free tiers are small: "
                "wait a minute and run this check again, or move to a paid tier or add a backup provider.")
    if kind == "transient":
        if lane.provider == "ollama":
            return (f"Ollama is not answering at {OLLAMA_BASE_URL}. Open the Ollama app (or run: ollama serve), "
                    "then check the model name with: ollama list")
        return ("Could not get an answer from the provider (a network problem, or a busy or unavailable model). "
                "If a model list loaded, your internet works, so it is probably the provider: the line "
                "'Provider said' shows its own words. Retry, or try another model.")
    text = str(err).lower()
    if "not found" in text or "does not exist" in text or "404" in text:
        shown = (" Chat models this key can use: " + ", ".join(models[:15]) + (", ... (run with --models for the full list)" if len(models) > 15 else "") + ".") if models else \
                " Run this check with --models to list what your key can use."
        return (f"This key cannot use the model name '{lane.model}' (it may be retired, mistyped, or not "
                f"included in your plan).{shown} Then fix the lane in .env.")
    return f"Unexpected problem: {type(err).__name__}: {err}"


def check_lane(lane, factory=llm.make_chat_model, lister=list_models, clock=time.monotonic,
               show_models: bool = False) -> dict:
    started = clock()
    wait = None
    model_problem = openrouter_catalog.model_problem(lane) if llm.has_key(lane) else None   # no call, no spend
    if model_problem:
        return {"lane": lane.label, "ok": False, "kind": "model_check", "ms": 0,
                "fix": explain("model_check", lane, model_problem), "models": [], "estimate": ""}
    problem = budget.price_problem(lane) if llm.has_key(lane) else None      # the price guard comes next: no call, no spend
    if problem:
        models = lister(lane) if show_models else []
        return {"lane": lane.label, "ok": False, "kind": "price_guard", "ms": 0,
                "fix": explain("price_guard", lane, problem), "models": models or [],
                "estimate": budget.estimate_text(lane)}
    try:
        reply = factory(lane).invoke("Reply with the single word OK.")
    except Exception as e:
        if isinstance(e, llm.MissingKey):
            kind = "no_key"
        elif isinstance(e, llm.MissingPackage):
            kind = "no_package"
        else:
            kind = llm.classify(e)
            wait = llm.retry_after(e) if kind == "rate_limit" else None
        models = lister(lane) if (show_models or kind == "other") else None
        return {"lane": lane.label, "ok": False, "kind": kind, "ms": int((clock() - started) * 1000),
                "fix": explain(kind, lane, e, wait, models), "models": models or [],
                "detail": "" if kind in ("no_key", "no_package") else _one_line(e)}
    i, o, *_ = llm.usage_from([reply])
    return {"lane": lane.label, "ok": True, "ms": int((clock() - started) * 1000), "in": i, "out": o,
            "cost_micro": budget.cost_micro(lane, i, o), "estimate": budget.estimate_text(lane),
            "text": str(getattr(reply, "content", "")).strip()[:40],
            "models": lister(lane) if show_models else []}


CATALOG_ROWS = 40


def catalog_rows(find: str = "", max_out: float | None = None, show_all: bool = False) -> list:
    """OpenRouter models from its own list, cheapest output first. By default only models that can use tools
    (this bot needs them) and that have a known price, without the ':free' and ':batch' variants."""
    words = [w for w in find.lower().split() if w]
    rows = []
    for mid, m in openrouter_catalog.get().items():
        low = mid.lower()
        if words and not all(w in low for w in words):
            continue
        if not show_all and (not m["tools"] or m["in"] is None or m["out"] is None or low.endswith((":free", ":batch"))):
            continue
        if max_out is not None and (m["out"] is None or m["out"] > max_out):
            continue
        rows.append((mid, m))
    rows.sort(key=lambda r: (r[1]["out"] if r[1]["out"] is not None else float("inf"), r[0]))
    return rows


def print_catalog(lane, find: str, max_out, show_all: bool, out) -> None:
    rows = catalog_rows(find, max_out, show_all)
    what = "everything, including free, batch and no-tools models" if show_all else "models that can use tools"
    out(f"  OpenRouter models ({what}), cheapest output first; {min(len(rows), CATALOG_ROWS)} of {len(rows)} shown"
        + (f" for '{find}'" if find else "") + ":")
    for mid, m in rows[:CATALOG_ROWS]:
        price = "price unknown" if m["in"] is None or m["out"] is None else f"in ${m['in']:g}  out ${m['out']:g} per M"
        flags = ("" if m["tools"] else "  NO TOOLS") + ("  (free tier: demo data only)" if mid.lower().endswith(":free") else "")
        out(f"    {mid:<46} {price:<30} ctx {m['ctx'] // 1000}k{flags}")
    if len(rows) > CATALOG_ROWS:
        out(f"    ... {len(rows) - CATALOG_ROWS} more: narrow with --find <word> or --max-out <dollars per million output tokens>")
    if not rows:
        out("    nothing matches: try a shorter --find word")
    slot = lane.slot.upper()
    out(f"  Use one as LLM_{slot}=openrouter:<id>. Its price is read from OpenRouter automatically, "
        f"so you do not need LLM_PRICE_{slot}.")


def run(lanes=None, factory=llm.make_chat_model, lister=list_models, show_models: bool = False, out=print,
        show_all: bool = False, find: str = "", max_out: float | None = None) -> int:
    lanes = llm.configured_lanes() if lanes is None else lanes
    if not lanes:
        out("No model lane is configured. Set LLM_PRIMARY (hosted) or LLM_LOCAL (Ollama) in your .env file.")
        return 1
    good = 0
    for lane in lanes:
        out(f"\n{lane.label}")
        note = budget.price_override_note(lane)
        if note:
            out(f"  NOTE: {note}")
        if budget.free_hosted(lane):
            out(f"  {budget.DEMO_ONLY}: free tiers can let the provider use and review what is sent "
                "(Google's Gemini terms say so). Use a paid lane for real customers.")
        if not lane.hosted:
            out(f"  (a local model can take a minute or more the first time; waiting up to {LLM_TIMEOUT_LOCAL}s)")
        use_catalog = lane.provider == "openrouter" and bool(openrouter_catalog.get())
        r = check_lane(lane, factory, lister, show_models=show_models and not use_catalog)
        if r["ok"]:
            good += 1
            out(f"  OK in {r['ms'] / 1000:.1f}s, replied '{r['text']}', {r['in']} tokens in / {r['out']} out, "
                f"about ${r['cost_micro'] / 1_000_000:.5f}")
            if r.get("estimate"):
                out(f"  Estimated cost in the bot: {r['estimate']} "
                    f"(basis: {budget.EST_TOKENS_IN:,} tokens in and {budget.EST_TOKENS_OUT} out; a customer message uses 1 to 2 calls)")
        elif r["kind"] == "price_guard":
            out("  BLOCKED by the price guard")
            out(f"  Fix: {r['fix']}")
        elif r["kind"] == "model_check":
            out("  BLOCKED by the model check")
            out(f"  Fix: {r['fix']}")
        else:
            out(f"  FAILED ({r['kind']}) after {r['ms'] / 1000:.1f}s")
            out(f"  Fix: {r['fix']}")
            if r.get("detail"):
                out(f"  Provider said: {r['detail']}")
        models = r["models"]
        if show_models and use_catalog:
            print_catalog(lane, find, max_out, show_all, out)
        elif models and (show_models or not r["ok"]):
            out(f"  Chat models this key can use ({len(models)}):")
            for line in _wrap(models):
                out("    " + line)
            hidden = getattr(models, "hidden", 0)
            if hidden:
                out(f"  ({hidden} other models are hidden: image, speech, embedding, music and safety models are not chat models.)")
                if show_all:
                    out("  Hidden models (in case the filter is wrong):")
                    for line in _wrap(list(getattr(models, "hidden_names", []))):
                        out("    " + line)
                else:
                    out("  Run with --all to see their names.")
            slot = lane.slot.upper()
            out(f"  Use one as LLM_{slot}={lane.provider}:<name>. A model that is not in the built-in price list "
                f"also needs LLM_PRICE_{slot}=input,output.")
    out("")
    out(f"{good} of {len(lanes)} lane(s) working." + ("" if good else " Fix the lines marked 'Fix:' above, then run this again."))
    return 0 if good else 1


def _flag(argv, name):
    i = argv.index(name) if name in argv else -1
    return argv[i + 1] if 0 <= i < len(argv) - 1 else None


def main(argv=None) -> int:
    safe_console()
    argv = sys.argv[1:] if argv is None else argv
    if "--where" in argv:                                    # which .env is read, and where each setting really comes from
        from app import config
        for line in config.env_report():
            print(line)
        return 0
    find = _flag(argv, "--find") or ""
    raw = _flag(argv, "--max-out")
    try:
        max_out = float(raw) if raw else None
    except ValueError:
        print(f"--max-out must be a number (US dollars per million output tokens), but you wrote '{raw}'.")
        return 2
    openrouter_catalog.warm(llm.configured_lanes())          # only reads OpenRouter's list when an OpenRouter lane exists
    return run(show_models="--models" in argv or "--all" in argv or "--find" in argv,
               show_all="--all" in argv, find=find, max_out=max_out)


if __name__ == "__main__":
    sys.exit(main())
