"""Spend control and operator alerts for the model lanes (Stage 4.1).

Why: a paid model must never be able to run up a bill the founder did not choose.
  * every model call is counted (tokens -> micro-dollars) per day and per lane
  * an alert goes out once a day at BUDGET_ALERT_PERCENT and again at 100%
  * at 100% PAID lanes are skipped (free lanes, such as local Ollama, still work)
Money is integer micro-dollars: dollars-per-million-tokens x tokens = micro-dollars.
"""
import os
from datetime import datetime

import httpx

from app import db
from app import openrouter_catalog
from app.config import (BUDGET_ALERT_PERCENT, DAILY_BUDGET_USD, HUMAN_ESCALATION_WEBHOOK,
                        LLM_PRICE_CEILING, USD_TO_NGN)
from app.textfmt import WAT

# USD per million tokens (input, output). Override per lane with e.g.
#   LLM_PRICE_PRIMARY=0.10,0.50      (0,0 for a free tier)
# Checked on 2026-12-12 against Anthropic's pricing pages (standard rates; Haiku 5.5 costs more only above
# 100K prompt tokens, which a chat never reaches). Prices change: LLM_PRICE_<SLOT> always wins.
KNOWN_PRICES = {"claude-haiku-5-5": (0.10, 0.50), "claude-sonnet-5-5": (2.0, 10.0), "claude-opus-5-5": (4.0, 20.0)}
UNKNOWN_HOSTED_PRICE = (1.0, 3.0)    # deliberately pessimistic: an unknown price must not hide spend


def today() -> str:
    return datetime.now(WAT).strftime("%Y-%m-%d")        # the shop's day (Lagos time)


def price_for(lane) -> tuple[float, float, bool]:
    """-> (input $/M, output $/M, assumed). `assumed` is True when we had to guess."""
    if lane.provider == "ollama":
        return 0.0, 0.0, False
    if lane.provider == "openrouter":                     # RULE B: on OpenRouter lanes OpenRouter's own list is the truth,
        p = openrouter_catalog.price(lane.model)          # even over a (possibly stale) LLM_PRICE_<SLOT> line
        if p:
            return p[0], p[1], False
    raw = os.getenv(f"LLM_PRICE_{lane.slot.upper()}", "").strip()
    if raw:
        try:
            a, b = raw.split(",")
            return float(a), float(b), False
        except ValueError:
            pass
    low = lane.model.lower()
    for name, (a, b) in KNOWN_PRICES.items():
        if name in low or name in low.replace(".", "-"):   # OpenRouter spells 5.5 where Anthropic writes 5-5
            return a, b, False
    return (*UNKNOWN_HOSTED_PRICE, True)


def price_source(lane) -> str:
    """Where the price comes from: 'local', 'env' (LLM_PRICE_<SLOT>), 'openrouter', 'built-in' or 'assumed'."""
    if lane.provider == "ollama":
        return "local"
    if lane.provider == "openrouter" and openrouter_catalog.price(lane.model):
        return "openrouter"                               # rule B: before any LLM_PRICE_<SLOT>
    raw = os.getenv(f"LLM_PRICE_{lane.slot.upper()}", "").strip()
    if raw:
        try:
            a, b = raw.split(",")
            float(a), float(b)
            return "env"
        except ValueError:
            pass
    return "assumed" if price_for(lane)[2] else "built-in"


def price_override_note(lane) -> str | None:
    """Rule B's visible side: an OpenRouter lane has OpenRouter's price, and a LLM_PRICE_<SLOT> that disagrees
    (or is not even 'input,output') is IGNORED. Say so, and say where the stale value is set."""
    if lane.provider != "openrouter":
        return None
    p = openrouter_catalog.price(lane.model)
    name = f"LLM_PRICE_{lane.slot.upper()}"
    raw = os.getenv(name, "").strip()
    if not p or not raw:
        return None
    try:
        a, b = (float(x) for x in raw.split(","))
        if all(abs(x - y) <= 0.01 * max(y, 1e-9) for x, y in ((a, p[0]), (b, p[1]))):
            return None                                   # the same price: nothing to tell
    except ValueError:
        pass
    from app import config                                # (late import: config does not import budget)
    return (f"your {name} ({raw}) is IGNORED: OpenRouter's list says ${p[0]:g}/${p[1]:g}. Remove that line; "
            f"it is set in {config.origin(name)}")


DEMO_ONLY = "DEMO DATA ONLY (free tier)"


def free_hosted(lane) -> bool:
    """A hosted lane on a free tier (price known to be 0,0): fine for demo data, not for real customers,
    because free tiers can let the provider use and review what is sent (Google's Gemini terms say so)."""
    if lane.provider == "ollama":
        return False
    a, b, assumed = price_for(lane)
    return not assumed and a == 0 and b == 0


EST_TOKENS_IN, EST_TOKENS_OUT = 3000, 100      # a typical model call: the basis of the cost estimate shown to the owner


def price_setting_error(lane) -> str | None:
    """The owner wrote LLM_PRICE_<SLOT> but not as 'input,output'."""
    raw = os.getenv(f"LLM_PRICE_{lane.slot.upper()}", "").strip()
    if not raw:
        return None
    try:
        a, b = raw.split(",")
        float(a), float(b)
        return None
    except ValueError:
        return f"LLM_PRICE_{lane.slot.upper()} is '{raw}' but must look like input,output (for example 0.10,0.50)"


def price_problem(lane) -> str | None:
    """Why the PRICE GUARD switches a hosted lane off (None = it may run).

    Any model may be used; the guard only stops silent cost:
      * a hosted lane whose price is unknown must have LLM_PRICE_<SLOT> set (0,0 for a free tier)
      * a hosted lane priced above LLM_PRICE_CEILING is switched off until the owner raises the ceiling
    Ollama is free. LLM_PRICE_CEILING=0 switches the whole guard off."""
    ceiling = LLM_PRICE_CEILING
    if ceiling is None or lane.provider == "ollama":
        return None
    bad = None if (lane.provider == "openrouter" and openrouter_catalog.price(lane.model)) else price_setting_error(lane)
    if bad:
        return bad                                        # (an OpenRouter price is not typed, so a typo in the line is moot)
    a, b, assumed = price_for(lane)
    if assumed:
        return (f"its price is unknown: set LLM_PRICE_{lane.slot.upper()}=input,output "
                "(US dollars per million tokens; 0,0 for a free tier)")
    if a > ceiling[0] or b > ceiling[1]:
        return (f"its price (${a:g} in / ${b:g} out per million tokens) is above your ceiling "
                f"(${ceiling[0]:g} / ${ceiling[1]:g}); raise LLM_PRICE_CEILING to allow it, "
                "or set it to 0 to switch this guard off")
    return None


def estimate_call_usd(lane) -> float:
    a, b, _ = price_for(lane)
    return (EST_TOKENS_IN * a + EST_TOKENS_OUT * b) / 1_000_000


def estimate_text(lane) -> str:
    """e.g. 'about $0.00035 (₦0.47) per model call'; empty for a free lane."""
    usd = estimate_call_usd(lane)
    return "" if usd == 0 else f"about ${usd:.5f} (₦{usd * USD_TO_NGN:.2f}) per model call"


def is_paid(lane) -> bool:
    a, b, _ = price_for(lane)
    return a > 0 or b > 0


def cost_micro(lane, in_tokens: int, out_tokens: int) -> int:
    a, b, _ = price_for(lane)
    return round(in_tokens * a + out_tokens * b)


def _usd(x: float) -> str:
    return f"${x:.2f}" if x >= 0.01 else f"${x:g}"       # tiny budgets must not print as $0.00


def budget_micro() -> int:
    return round(DAILY_BUDGET_USD * 1_000_000)


def spent_micro(day: str | None = None) -> int:
    return db.llm_spent_micro(day or today())


def exhausted() -> bool:
    cap = budget_micro()
    return cap > 0 and spent_micro() >= cap


def lane_allowed(lane) -> bool:
    return not (is_paid(lane) and exhausted())


def notify_operator(kind: str, text: str) -> bool:
    """Tell the operator ONCE per day per kind (webhook if configured, else the console)."""
    if not db.alert_once(today(), kind):
        return False
    print(f"[operator alert] {text}")
    if HUMAN_ESCALATION_WEBHOOK:
        try:
            httpx.post(HUMAN_ESCALATION_WEBHOOK, json={"type": kind, "text": text}, timeout=10)
        except Exception as e:
            print(f"[operator alert failed] {e!r}")
    return True


def record(lane, in_tokens: int, out_tokens: int) -> int:
    """Count one model call; returns its cost in micro-dollars. Never raises."""
    try:
        cost = cost_micro(lane, in_tokens, out_tokens)
        db.add_llm_usage(today(), lane.label, 1, in_tokens, out_tokens, cost)
        cap = budget_micro()
        if cap > 0 and cost > 0:
            pct = spent_micro() * 100 / cap
            if pct >= 100:
                notify_operator("budget_exhausted",
                                f"Daily model budget of {_usd(DAILY_BUDGET_USD)} is used up. "
                                "Paid model lanes are paused until tomorrow.")
            elif pct >= BUDGET_ALERT_PERCENT:
                notify_operator("budget_alert",
                                f"{pct:.0f}% of today's {_usd(DAILY_BUDGET_USD)} model budget is used.")
        return cost
    except Exception as e:                      # accounting must never break a customer's reply
        print(f"[budget error] {e!r}")
        return 0
