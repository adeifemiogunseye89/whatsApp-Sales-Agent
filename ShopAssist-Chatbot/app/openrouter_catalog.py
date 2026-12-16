"""OpenRouter's public model list: real prices, real names, tool support (Stage 4.6).

Why: typing an OpenRouter model name or its price by hand goes wrong (a dash instead of a dot, Sonnet's
price on a Gemini model). OpenRouter publishes both, so the bot reads them instead.

  * read ONCE at start-up (chat, the server, check_lanes) and only when an OpenRouter lane is configured;
    nothing else in the program ever touches the network for this
  * a copy is saved in the log folder and reused for OPENROUTER_CATALOG_TTL_HOURS; if OpenRouter cannot be
    reached the saved copy is used even if old; with no copy at all the catalog is simply empty, and the bot
    behaves exactly as before (built-in prices, or the owner's LLM_PRICE_<SLOT>)
  * the owner's explicit LLM_PRICE_<SLOT> always wins over anything read here
  * OPENROUTER_CATALOG=off switches the whole thing off
"""
import difflib
import json
import os
import re
import time
from pathlib import Path

import httpx

from app import config

URL = "https://openrouter.ai/api/v1/models"
_enabled = False                   # turned on only by warm(), and only when an OpenRouter lane exists
_models: dict | None = None        # id -> {"in": $/M or None, "out": $/M or None, "ctx": int, "tools": bool}
_source = ""                       # where the list came from: "OpenRouter", "saved copy", "old saved copy"
_error = ""
_fetcher = None                    # tests replace this: fetcher(url, timeout) -> parsed JSON


def _http_get(url: str, timeout: float):
    r = httpx.get(url, timeout=timeout)
    r.raise_for_status()
    return r.json()


def parse(payload) -> dict:
    """OpenRouter's documented format -> {id: {in, out, ctx, tools}}. Prices are US dollars per MILLION tokens
    (OpenRouter publishes dollars per token, as text). A negative or missing price (the auto router) is None."""
    out = {}
    for m in (payload or {}).get("data", []) if isinstance(payload, dict) else []:
        try:
            mid = str(m["id"]).strip()
            if not mid:
                continue
            pricing = m.get("pricing") or {}

            def per_m(key):
                try:
                    v = float(pricing.get(key))
                except (TypeError, ValueError):
                    return None
                return None if v < 0 else round(v * 1_000_000, 6)
            out[mid] = {"in": per_m("prompt"), "out": per_m("completion"),
                        "ctx": int(m.get("context_length") or 0),
                        "tools": "tools" in (m.get("supported_parameters") or [])}
        except (KeyError, TypeError, AttributeError):
            continue                                     # one malformed entry never spoils the list
    return out


def _cache_path() -> Path:
    return Path(config.LOG_DIR) / "openrouter_models.json"


def _read_cache():
    try:
        data = json.loads(_cache_path().read_text(encoding="utf-8"))
        models = data["models"]
        if isinstance(models, dict) and models:
            return float(data["fetched_at"]), models
    except Exception:
        pass
    return None


def _write_cache(models: dict, now: float) -> None:
    try:
        path = _cache_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"fetched_at": now, "models": models}), encoding="utf-8")
        os.replace(tmp, path)
    except Exception:
        pass                                             # a copy that cannot be saved is not an error


def load(now: float | None = None) -> dict:
    """The model list: a fresh saved copy, else OpenRouter, else an old saved copy, else empty. Never raises."""
    global _models, _source, _error
    now = time.time() if now is None else now
    cached = _read_cache()
    ttl = config.OPENROUTER_CATALOG_TTL_HOURS * 3600
    if cached and now - cached[0] < ttl:
        _models, _source, _error = cached[1], "saved copy", ""
        return _models
    try:
        models = parse((_fetcher or _http_get)(URL, config.OPENROUTER_CATALOG_TIMEOUT))
        if not models:
            raise ValueError("the list was empty")
        _write_cache(models, now)
        _models, _source, _error = models, "OpenRouter", ""
    except Exception as e:
        _error = " ".join(str(e).split())[:120] or type(e).__name__
        if cached:
            _models, _source = cached[1], "old saved copy"
        else:
            _models, _source = {}, ""
    return _models


def get() -> dict:
    """The memoised list; empty unless warm() enabled it. Never touches the network by itself."""
    if not config.OPENROUTER_CATALOG or not _enabled:
        return {}
    return _models if _models is not None else {}


def warm(lanes, out=print) -> None:
    """Load the list at start-up, but only when an OpenRouter lane is configured. Prints one status line."""
    global _enabled
    if not config.OPENROUTER_CATALOG or not any(getattr(l, "provider", "") == "openrouter" for l in lanes):
        return
    _enabled = True
    models = load()
    if models:
        out(f"[openrouter] model list: {len(models)} models ({_source}); prices and model names are checked against it")
    else:
        out(f"[openrouter] could not read the model list ({_error}) and there is no saved copy: "
            "using built-in prices, or the LLM_PRICE_<SLOT> you set")


def install(models: dict, source: str = "test") -> None:
    """Install a ready-made list (tests)."""
    global _enabled, _models, _source, _error
    _enabled, _models, _source, _error = True, models, source, ""


def reset() -> None:
    global _enabled, _models, _source, _error, _fetcher
    _enabled, _models, _source, _error, _fetcher = False, None, "", "", None


def status() -> str:
    return _source


def _key(model_id: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", model_id.lower()).strip("-")


def lookup(model_id: str) -> dict | None:
    """The entry for a model id: exact, then ignoring case, then (for a routing suffix such as ':nitro')
    the entry for the part before the last colon."""
    models = get()
    if not models:
        return None
    if model_id in models:
        return models[model_id]
    low = {k.lower(): v for k, v in models.items()}
    if model_id.lower() in low:
        return low[model_id.lower()]
    if ":" in model_id:
        base = model_id.rsplit(":", 1)[0].lower()
        if base in low:
            return low[base]
    return None


def price(model_id: str):
    """(input $/M, output $/M) from OpenRouter's list, or None."""
    e = lookup(model_id)
    if e and e["in"] is not None and e["out"] is not None:
        return e["in"], e["out"]
    return None


def suggest(model_id: str, n: int = 3) -> list[str]:
    """Names to offer when a model is not found: the same name with different punctuation first (the usual
    mistake: a dash for a dot), then the closest spellings."""
    models = get()
    key = _key(model_id)
    same = sorted(m for m in models if _key(m) == key)
    if same:
        return same[:n]
    low = {m.lower(): m for m in models}
    return [low[c] for c in difflib.get_close_matches(model_id.lower(), list(low), n=n, cutoff=0.6)]


def model_problem(lane) -> str | None:
    """Why the MODEL CHECK blocks an OpenRouter lane (None = fine, or nothing to check against)."""
    if getattr(lane, "provider", "") != "openrouter":
        return None
    models = get()
    if not models:
        return None                                      # no list: never block on a guess
    entry = lookup(lane.model)
    if entry is None:
        sug = suggest(lane.model)
        hint = (f" Did you mean: {', '.join(sug)}?" if sug
                else " Browse the list with: python -m check_lanes --models --find <word>")
        return f"OpenRouter has no model named '{lane.model}'.{hint}"
    if not entry["tools"]:
        return (f"'{lane.model}' cannot use tools, which this bot needs to look up products and place orders. "
                "Choose one that can: python -m check_lanes --models --find <word>")
    return None
