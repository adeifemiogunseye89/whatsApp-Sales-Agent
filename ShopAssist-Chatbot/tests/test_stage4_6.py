"""Stage 4.6 verification: OpenRouter's own model list replaces typing model names and prices by hand.

Owner request (2026-12-15): "build the guide for OpenRouter as a prevention stage against manually inputting the
model names, cost and prices". His own slip was typing Gemini 2.5 Flash's price as 2,10 (its real price is 0.30,2.50).
  * the bot reads OpenRouter's public model list ONCE at start-up (chat, server, check_lanes), only when an OpenRouter
    lane exists, saves a copy, and works offline from it
  * each OpenRouter lane gets its real price from that list; the owner's own LLM_PRICE_<SLOT> still wins
  * a model name that does not exist is blocked with a "did you mean" hint; a model that cannot use tools is blocked
  * `python -m check_lanes --models --find <word> --max-out <dollars>` is the finder: names and prices, copy-ready
Run:  python tests\\test_stage4_6.py      (no network: every list is injected or read from a saved copy)

NEEDS
  N1  OpenRouter's format is read correctly and a bad entry never spoils the list
  N2  the saved copy, the network and every failure
  N3  nothing touches the network unless an OpenRouter lane exists
  N4  the price comes from the right place, in the right order
  N5  the model check: unknown names, near-misses, models without tools
  N6  the router, the banner and the daily alert
  N7  check_lanes: the check and the finder
  N8  start-up in chat and the server, end to end, from a saved copy
  N9  settings and docs
"""
import contextlib, json, os, subprocess, sys, tempfile, time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ["SHOPASSIST_NO_DOTENV"] = "1"   # tests never read your private .env
_TMP = tempfile.mkdtemp()
os.environ["DATABASE_PATH"] = os.path.join(_TMP, "test_shop46.db")
os.environ["LOG_DIR"] = os.path.join(_TMP, "logs")
for k in ("LLM_PRIMARY", "LLM_BACKUP", "LLM_LOCAL", "LLM_PRICE_PRIMARY", "LLM_PRICE_BACKUP", "LLM_PRICE_CEILING", "USD_TO_NGN",
          "OPENROUTER_CATALOG", "OPENROUTER_CATALOG_TTL_HOURS", "OPENROUTER_CATALOG_TIMEOUT"):
    os.environ.pop(k, None)
os.environ["OPENROUTER_API_KEY"] = "sk-or-v1-test"
os.environ["ANTHROPIC_API_KEY"] = "test-key-anthropic"
os.environ["GROQ_API_KEY"] = "test-key-groq"

from langchain_core.messages import AIMessage                # noqa: E402

import check_lanes                                           # noqa: E402
from app import budget, config, db, llm, openrouter_catalog as cat   # noqa: E402

db.init_db()


def model(mid, p, c, ctx=100000, tools=True):
    return {"id": mid, "context_length": ctx, "pricing": {"prompt": str(p), "completion": str(c)},
            "supported_parameters": ["tools", "tool_choice", "max_tokens"] if tools else ["max_tokens"]}


PAYLOAD = {"data": [
    model("google/gemini-2.5-flash", 0.0000003, 0.0000025, 1048576),
    model("anthropic/claude-haiku-5.5", 0.0000001, 0.0000005, 200000),
    model("anthropic/claude-sonnet-5.5", 0.000002, 0.00001, 200000),
    model("anthropic/claude-opus-5.5", 0.000004, 0.00002, 200000),
    model("anthropic/claude-haiku-5.5:batch", 0.00000005, 0.00000025, 200000),
    model("meta/free-chat:free", 0, 0, 32000),
    model("some/no-tools-model", 0.000001, 0.000002, 32000, tools=False),
    model("openrouter/auto", -1, -1, 2000000),
    model("openai/text-embedding-3-small", 0.00000002, 0, 8192, tools=False),
]}
MODELS = cat.parse(PAYLOAD)

GEM = llm.Lane("primary", "openrouter", "google/gemini-2.5-flash")
HAIKU = llm.Lane("backup", "openrouter", "anthropic/claude-haiku-5.5")
SONNET = llm.Lane("primary", "openrouter", "anthropic/claude-sonnet-5.5")
OPUS = llm.Lane("primary", "openrouter", "anthropic/claude-opus-5.5")
DIRECT = llm.Lane("primary", "anthropic", "claude-sonnet-5-5")
MARK = "DEMO DATA ONLY (free tier)"


@contextlib.contextmanager
def fresh(models=None, enabled=True, **settings):
    """A clean catalog (optionally with a list installed), its own cache folder, and temporary settings."""
    cat.reset(); NET.clear()
    old_dir, old = config.LOG_DIR, {k: getattr(config, k) for k in ("OPENROUTER_CATALOG", "OPENROUTER_CATALOG_TTL_HOURS", "OPENROUTER_CATALOG_TIMEOUT")}
    config.LOG_DIR = tempfile.mkdtemp(dir=_TMP)
    config.OPENROUTER_CATALOG = enabled
    for k, v in settings.items(): setattr(config, k, v)
    if models is not None: cat.install(models)
    try: yield Path(config.LOG_DIR)
    finally:
        cat.reset(); config.LOG_DIR = old_dir
        for k, v in old.items(): setattr(config, k, v)


@contextlib.contextmanager
def env(**kv):
    old = {k: os.environ.get(k) for k in kv}
    for k, v in kv.items():
        os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
    try: yield
    finally:
        for k, v in old.items():
            os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)


@contextlib.contextmanager
def fake_day(day):
    old = budget.today; budget.today = lambda: day
    try: yield
    finally: budget.today = old


@contextlib.contextmanager
def webhook():
    sent, old_url, old_post = [], budget.HUMAN_ESCALATION_WEBHOOK, budget.httpx.post
    budget.HUMAN_ESCALATION_WEBHOOK = "http://alerts.example/hook"
    budget.httpx.post = lambda url, json=None, timeout=None: sent.append(json)
    try: yield sent
    finally: budget.HUMAN_ESCALATION_WEBHOOK, budget.httpx.post = old_url, old_post


class G:
    def __init__(self): self.calls = 0
    def invoke(self, inp, config=None):
        self.calls += 1
        return {"messages": list(inp["messages"]) + [AIMessage(content="ok", usage_metadata={"input_tokens": 10, "output_tokens": 2, "total_tokens": 12})]}


def router(lanes, **graphs):
    return llm.LaneRouter(prompt="p", tools=[], lanes=lanes, graph_builder=lambda l: graphs.get(l.slot) or G(), clock=lambda: 1000.0, sleep=lambda s: None)


NET = []


def must_not_be_called(url, timeout):
    NET.append(url)                                      # the loader swallows errors on purpose: so RECORD the call
    raise AssertionError("the network must not be touched here")


# ================= N1: reading OpenRouter's format =================
def test_n1_prices_become_dollars_per_million_tokens():
    g = MODELS["google/gemini-2.5-flash"]
    assert (g["in"], g["out"], g["ctx"], g["tools"]) == (0.3, 2.5, 1048576, True)
    assert (MODELS["anthropic/claude-haiku-5.5"]["in"], MODELS["anthropic/claude-haiku-5.5"]["out"]) == (0.1, 0.5)
    assert MODELS["meta/free-chat:free"]["in"] == 0 and MODELS["meta/free-chat:free"]["out"] == 0


def test_n1_tool_support_is_read_from_supported_parameters():
    assert MODELS["some/no-tools-model"]["tools"] is False and MODELS["anthropic/claude-opus-5.5"]["tools"] is True


def test_n1_a_negative_or_missing_price_is_unknown_not_free():
    assert MODELS["openrouter/auto"]["in"] is None and MODELS["openrouter/auto"]["out"] is None
    got = cat.parse({"data": [{"id": "x/no-pricing"}, {"id": "x/bad", "pricing": {"prompt": "abc", "completion": None}}]})
    assert got["x/no-pricing"]["in"] is None and got["x/bad"]["in"] is None and got["x/bad"]["out"] is None


def test_n1_a_malformed_entry_never_spoils_the_list():
    got = cat.parse({"data": [None, "text", {"name": "no id"}, {"id": ""}, model("ok/one", 0.000001, 0.000002)]})
    assert list(got) == ["ok/one"]
    assert cat.parse(None) == {} and cat.parse([]) == {} and cat.parse({"data": "nope"}) == {}


# ================= N2: the saved copy, the network and every failure =================
def test_n2_the_network_is_used_when_there_is_no_copy_and_a_copy_is_saved():
    with fresh() as d:
        cat._fetcher = lambda url, timeout: PAYLOAD
        got = cat.load(now=1000.0)
        assert got["google/gemini-2.5-flash"]["out"] == 2.5 and cat.status() == "OpenRouter"
        saved = json.loads((d / "openrouter_models.json").read_text(encoding="utf-8"))
        assert saved["fetched_at"] == 1000.0 and "google/gemini-2.5-flash" in saved["models"]


def test_n2_a_fresh_saved_copy_is_used_without_the_network():
    with fresh():
        cat._fetcher = lambda url, timeout: PAYLOAD
        cat.load(now=1000.0)
        cat._fetcher = must_not_be_called
        got = cat.load(now=1000.0 + 3600)
        assert "google/gemini-2.5-flash" in got and cat.status() == "saved copy" and NET == []


def test_n2_a_stale_copy_is_refreshed():
    with fresh():
        cat._fetcher = lambda url, timeout: PAYLOAD
        cat.load(now=1000.0)
        newer = {"data": [model("new/model", 0.000001, 0.000002)]}
        cat._fetcher = lambda url, timeout: newer
        got = cat.load(now=1000.0 + 25 * 3600)
        assert list(got) == ["new/model"] and cat.status() == "OpenRouter"


def test_n2_the_copy_lifetime_is_a_setting():
    with fresh(OPENROUTER_CATALOG_TTL_HOURS=1):
        cat._fetcher = lambda url, timeout: PAYLOAD
        cat.load(now=1000.0)
        cat._fetcher = lambda url, timeout: {"data": [model("new/model", 0.000001, 0.000002)]}
        assert "google/gemini-2.5-flash" in cat.load(now=1000.0 + 1800)      # inside the hour: the copy
        assert list(cat.load(now=1000.0 + 3700)) == ["new/model"]            # past the hour: refreshed


def test_n2_when_openrouter_cannot_be_reached_an_old_copy_is_used():
    with fresh():
        cat._fetcher = lambda url, timeout: PAYLOAD
        cat.load(now=1000.0)
        def down(url, timeout): raise ConnectionError("no route to host")
        cat._fetcher = down
        got = cat.load(now=1000.0 + 99 * 3600)
        assert "google/gemini-2.5-flash" in got and cat.status() == "old saved copy"


def test_n2_with_no_copy_and_no_network_the_list_is_empty_and_nothing_raises():
    with fresh():
        def down(url, timeout): raise ConnectionError("no route to host")
        cat._fetcher = down
        assert cat.load() == {} and cat.status() == ""


def test_n2_an_empty_list_from_openrouter_counts_as_a_failure():
    with fresh() as d:
        cat._fetcher = lambda url, timeout: {"data": []}
        assert cat.load() == {} and cat.status() == "" and not (d / "openrouter_models.json").exists(), "an empty list is never saved"
    with fresh():                                        # ... and it must not replace a good (old) saved copy
        cat._fetcher = lambda url, timeout: PAYLOAD
        cat.load(now=1000.0)
        cat._fetcher = lambda url, timeout: {"data": []}
        got = cat.load(now=1000.0 + 99 * 3600)
        assert "google/gemini-2.5-flash" in got and cat.status() == "old saved copy"


def test_n2_a_corrupt_saved_copy_is_ignored():
    with fresh() as d:
        (d / "openrouter_models.json").write_text("{ not json", encoding="utf-8")
        cat._fetcher = lambda url, timeout: PAYLOAD
        assert "google/gemini-2.5-flash" in cat.load() and cat.status() == "OpenRouter"


def test_n2_a_copy_that_cannot_be_saved_is_not_an_error():
    with fresh():
        blocker = Path(_TMP) / "a-file-not-a-folder"; blocker.write_text("x")
        config.LOG_DIR = str(blocker / "logs")                              # cannot be created under a file
        cat._fetcher = lambda url, timeout: PAYLOAD
        assert "google/gemini-2.5-flash" in cat.load()


# ================= N3: the network is touched only when it must be =================
def test_n3_nothing_is_read_until_an_entry_point_warms_it():
    with fresh(enabled=True):
        cat._fetcher = must_not_be_called
        assert cat.get() == {} and cat.lookup("google/gemini-2.5-flash") is None and cat.price("google/gemini-2.5-flash") is None
        assert budget.price_for(GEM)[2] is True, "price_for must not fetch: it falls through to 'unknown'"
        assert NET == []


def test_n3_only_an_openrouter_lane_makes_warm_read_the_list():
    with fresh():
        cat._fetcher = must_not_be_called
        cat.warm([DIRECT, llm.Lane("local", "ollama", "llama3.1:8b")], out=lambda s: None)
        assert cat.get() == {} and NET == [], "no OpenRouter lane: no network"
    with fresh():
        calls = []
        cat._fetcher = lambda url, timeout: calls.append(url) or PAYLOAD
        lines = []
        cat.warm([GEM], out=lines.append)
        assert len(calls) == 1 and cat.get() and "model list: 9 models (OpenRouter)" in lines[0]


def test_n3_the_switch_turns_everything_off():
    with fresh(enabled=False):
        cat._fetcher = must_not_be_called
        cat.warm([GEM], out=lambda s: None)
        assert cat.get() == {} and cat.model_problem(GEM) is None and NET == [], "switched off: no network"
    with fresh(MODELS):                                  # a list already installed, then the switch goes off
        config.OPENROUTER_CATALOG = False
        assert cat.get() == {} and cat.price("google/gemini-2.5-flash") is None and cat.model_problem(GEM) is None


def test_n3_the_start_up_line_says_what_happened_when_it_failed():
    with fresh():
        def down(url, timeout): raise ConnectionError("no route to host")
        cat._fetcher = down
        lines = []
        cat.warm([GEM], out=lines.append)
        assert "could not read the model list (no route to host)" in lines[0] and "built-in prices" in lines[0]


# ================= N4: where the price comes from =================
def test_n4_the_price_comes_from_openrouters_list():
    with fresh(MODELS):
        assert budget.price_for(GEM) == (0.3, 2.5, False) and budget.price_source(GEM) == "openrouter"


def test_n4_on_an_openrouter_lane_openrouters_price_beats_a_price_line_rule_b():
    with fresh(MODELS), env(LLM_PRICE_PRIMARY="2,10"):
        assert budget.price_for(GEM) == (0.3, 2.5, False) and budget.price_source(GEM) == "openrouter"


def test_n4_your_price_line_is_used_when_openrouter_does_not_list_the_model():
    with fresh(MODELS), env(LLM_PRICE_PRIMARY="2,10"):
        unlisted = llm.Lane("primary", "openrouter", "some/unlisted-model")
        assert budget.price_for(unlisted) == (2.0, 10.0, False) and budget.price_source(unlisted) == "env"
    with fresh(), env(LLM_PRICE_PRIMARY="2,10"):                     # no list at all (offline, no saved copy)
        assert budget.price_for(GEM) == (2.0, 10.0, False) and budget.price_source(GEM) == "env"


def test_n4_openrouters_price_beats_the_built_in_one():
    with fresh({**MODELS, "anthropic/claude-haiku-5.5": {"in": 0.2, "out": 0.9, "ctx": 1, "tools": True}}):
        assert budget.price_for(HAIKU) == (0.2, 0.9, False)


def test_n4_without_the_list_a_dotted_openrouter_name_matches_the_built_in_prices():
    with fresh():
        assert budget.price_for(SONNET) == (2.0, 10.0, False) and budget.price_source(SONNET) == "built-in"
        assert budget.price_for(HAIKU)[:2] == (0.10, 0.50) and budget.price_for(OPUS)[:2] == (4.0, 20.0)


def test_n4_other_providers_never_use_the_openrouter_list():
    with fresh(MODELS):
        groq = llm.Lane("primary", "groq", "google/gemini-2.5-flash")
        assert budget.price_for(groq)[2] is True and budget.price_source(groq) == "assumed"


def test_n4_a_routing_suffix_uses_the_base_price_and_an_exact_variant_uses_its_own():
    with fresh(MODELS):
        assert budget.price_for(llm.Lane("primary", "openrouter", "google/gemini-2.5-flash:nitro"))[:2] == (0.3, 2.5)
        assert budget.price_for(llm.Lane("primary", "openrouter", "anthropic/claude-haiku-5.5:batch"))[:2] == (0.05, 0.25)


def test_n4_an_unknown_price_with_no_list_is_still_blocked_as_before():
    with fresh():
        lane = llm.Lane("primary", "openrouter", "some/new-model")
        assert "price is unknown" in budget.price_problem(lane)


# ================= N5: the model check =================
def test_n5_a_dash_for_a_dot_is_caught_with_the_right_name():
    with fresh(MODELS):
        why = cat.model_problem(llm.Lane("primary", "openrouter", "google/gemini-2-5-flash"))
        assert "OpenRouter has no model named 'google/gemini-2-5-flash'" in why and "Did you mean: google/gemini-2.5-flash?" in why


def test_n5_a_near_miss_gets_the_closest_names():
    with fresh(MODELS):
        assert "google/gemini-2.5-flash" in cat.model_problem(llm.Lane("primary", "openrouter", "google/gemini-2.5-flsh"))
        assert "anthropic/claude-sonnet-5.5" in cat.model_problem(llm.Lane("primary", "openrouter", "anthropic/claud-sonnet-5.5"))


def test_n5_the_same_name_with_different_punctuation_wins_even_among_many_look_alikes():
    crowd = {f"x/model-5.{i}": {"in": 1.0, "out": 2.0, "ctx": 1, "tools": True} for i in range(1, 8)}
    with fresh(crowd):
        why = cat.model_problem(llm.Lane("primary", "openrouter", "x/model-5-5"))
        assert why.endswith("Did you mean: x/model-5.5?"), why


def test_n5_gibberish_points_to_the_finder():
    with fresh(MODELS):
        why = cat.model_problem(llm.Lane("primary", "openrouter", "zzzz/qqqq"))
        assert "OpenRouter has no model named 'zzzz/qqqq'" in why and "python -m check_lanes --models --find <word>" in why


def test_n5_a_model_that_cannot_use_tools_is_blocked_because_the_bot_would_silently_break():
    with fresh(MODELS):
        why = cat.model_problem(llm.Lane("primary", "openrouter", "some/no-tools-model"))
        assert "cannot use tools" in why and "look up products and place orders" in why
        assert cat.model_problem(GEM) is None


def test_n5_names_are_matched_ignoring_case_and_with_routing_suffixes():
    with fresh(MODELS):
        for name in ("Google/Gemini-2.5-Flash", "google/gemini-2.5-flash:nitro", "google/gemini-2.5-flash:floor"):
            assert cat.model_problem(llm.Lane("primary", "openrouter", name)) is None, name


def test_n5_it_never_blocks_on_a_guess():
    with fresh():                                       # no list at all
        assert cat.model_problem(llm.Lane("primary", "openrouter", "zzzz/qqqq")) is None
    with fresh(MODELS):                                 # a lane of another provider
        assert cat.model_problem(DIRECT) is None and cat.model_problem(llm.Lane("local", "ollama", "x")) is None


# ================= N6: router, banner, alert =================
def test_n6_the_banner_shows_the_real_price_and_where_it_came_from_without_any_price_line():
    with fresh(MODELS), env(LLM_PRICE_PRIMARY=None):
        line = router([GEM]).describe()[0]
        assert ": ready, $0.3/$2.5 per M tokens (price from OpenRouter), about $0.00115 (₦1.54) per model call" in line, line


def test_n6_a_missing_price_line_no_longer_blocks_an_openrouter_lane():
    with fresh(MODELS), env(LLM_PRICE_PRIMARY=None, LLM_PRICE_BACKUP=None):
        r = router([GEM, HAIKU])
        assert [l.slot for l in r.available_lanes()] == ["primary", "backup"]


def test_n6_a_wrong_model_name_blocks_the_lane_and_the_next_lane_answers():
    bad = llm.Lane("primary", "openrouter", "google/gemini-2-5-flash")
    with fresh(MODELS), fake_day("2051-01-01"), webhook():
        first, second = G(), G()
        r = router([bad, HAIKU], primary=first, backup=second)
        line = r.describe()[0]
        assert "BLOCKED by the model check: OpenRouter has no model named 'google/gemini-2-5-flash'" in line and "Did you mean: google/gemini-2.5-flash?" in line
        r.invoke({"messages": []})
        assert first.calls == 0 and second.calls == 1


def test_n6_a_model_without_tools_is_skipped_even_though_its_price_is_known():
    nt = llm.Lane("primary", "openrouter", "some/no-tools-model")
    with fresh(MODELS), fake_day("2051-03-01"), webhook():
        first, second = G(), G()
        r = router([nt, HAIKU], primary=first, backup=second)
        assert budget.price_problem(nt) is None, "the price is fine: only the model check can stop this lane"
        assert [l.slot for l in r.available_lanes()] == ["backup"]
        line = r.describe()[0]
        assert "BLOCKED by the model check" in line and "cannot use tools" in line
        r.invoke({"messages": []})
        assert first.calls == 0 and second.calls == 1


def test_n6_a_model_check_block_shows_only_the_block_no_meaningless_price_or_advice():
    bad = llm.Lane("primary", "openrouter", "google/gemini-2-5-flash")
    with fresh(MODELS), env(LLM_PRICE_PRIMARY=None):
        line = router([bad]).describe()[0]
        assert line.startswith("primary:openrouter:google/gemini-2-5-flash: BLOCKED by the model check:")
        assert "ASSUMED" not in line and "LLM_PRICE" not in line and "per model call" not in line and "per M tokens" not in line, line
        nt = router([llm.Lane("primary", "openrouter", "some/no-tools-model")]).describe()[0]
        assert "cannot use tools" in nt and "per M tokens" not in nt


def test_n6_the_price_guard_still_applies_to_the_prices_read_from_openrouter():
    with fresh(MODELS), env(LLM_PRICE_PRIMARY=None):
        line = router([OPUS]).describe()[0]
        assert "BLOCKED by the price guard" in line and "$4 in / $20 out" in line and "above your ceiling" in line


def test_n6_the_daily_alert_names_the_model_check_and_the_price_guard_keeps_its_old_name():
    bad = llm.Lane("primary", "openrouter", "google/gemini-2-5-flash")
    with fresh(MODELS), env(LLM_PRICE_PRIMARY=None), webhook() as sent:
        with fake_day("2051-02-01"):
            r = router([bad, OPUS.__class__("backup", "openrouter", "anthropic/claude-opus-5.5")])
            r.invoke({"messages": []}) if False else r._alert_blocked(); r._alert_blocked()
            kinds = sorted(s["type"] for s in sent)
            assert kinds == ["lane_model_blocked:" + bad.label, "lane_price_blocked:backup:openrouter:anthropic/claude-opus-5.5"], kinds
            assert any("switched off by the model check" in s["text"] and "Did you mean" in s["text"] for s in sent)


def test_n6_a_free_openrouter_model_is_marked_demo_only():
    free = llm.Lane("primary", "openrouter", "meta/free-chat:free")
    with fresh(MODELS), env(LLM_PRICE_PRIMARY=None):
        line = router([free]).describe()[0]
        assert line.endswith(f": ready, free (price from OpenRouter), {MARK}"), line


# ================= N7: check_lanes =================
def ok_model():
    class M:
        def invoke(self, text): return AIMessage(content="OK", usage_metadata={"input_tokens": 8, "output_tokens": 1, "total_tokens": 9})
    return M()


def test_n7_a_lane_with_a_wrong_name_is_not_called_and_says_what_to_do():
    bad = llm.Lane("primary", "openrouter", "google/gemini-2-5-flash")
    called = []
    with fresh(MODELS):
        r = check_lanes.check_lane(bad, lambda l: called.append(l), lister=lambda l: [])
        assert not called and r["kind"] == "model_check" and not r["ok"]
        buf = []
        code = check_lanes.run([bad], lambda l: called.append(l), lambda l: [], out=buf.append)
        text = "\n".join(buf)
        assert code == 1 and "BLOCKED by the model check" in text and "Did you mean: google/gemini-2.5-flash?" in text and not called


def test_n7_the_finder_lists_tool_capable_models_cheapest_output_first_without_free_or_batch():
    with fresh(MODELS):
        ids = [mid for mid, m in check_lanes.catalog_rows()]
        assert ids == ["anthropic/claude-haiku-5.5", "google/gemini-2.5-flash", "anthropic/claude-sonnet-5.5", "anthropic/claude-opus-5.5"], ids


def test_n7_find_needs_every_word_and_max_out_is_a_ceiling():
    with fresh(MODELS):
        assert [m for m, _ in check_lanes.catalog_rows("claude")] == ["anthropic/claude-haiku-5.5", "anthropic/claude-sonnet-5.5", "anthropic/claude-opus-5.5"]
        assert [m for m, _ in check_lanes.catalog_rows("claude sonnet")] == ["anthropic/claude-sonnet-5.5"]
        assert [m for m, _ in check_lanes.catalog_rows("", 3)] == ["anthropic/claude-haiku-5.5", "google/gemini-2.5-flash"]
        assert check_lanes.catalog_rows("nothing-like-this") == []


def test_n7_max_out_includes_a_model_priced_exactly_at_the_limit():
    with fresh(MODELS):
        assert "google/gemini-2.5-flash" in [m for m, _ in check_lanes.catalog_rows("", 2.5)]
        assert "google/gemini-2.5-flash" not in [m for m, _ in check_lanes.catalog_rows("", 2.4)]


def test_n7_all_adds_free_batch_no_tools_and_unknown_price_models():
    with fresh(MODELS):
        ids = {mid for mid, m in check_lanes.catalog_rows(show_all=True)}
        assert {"meta/free-chat:free", "anthropic/claude-haiku-5.5:batch", "some/no-tools-model", "openrouter/auto"} <= ids


def test_n7_the_table_is_readable_and_ends_with_how_to_use_a_name():
    buf = []
    with fresh(MODELS):
        check_lanes.print_catalog(GEM, "gemini", None, False, buf.append)
    text = "\n".join(buf)
    assert "1 of 1 shown for 'gemini'" in text and "google/gemini-2.5-flash" in text and "in $0.3  out $2.5 per M" in text and "ctx 1048k" in text
    assert "LLM_PRIMARY=openrouter:<id>" in text and "so you do not need LLM_PRICE_PRIMARY" in text


def test_n7_all_flags_free_and_no_tools_rows():
    buf = []
    with fresh(MODELS):
        check_lanes.print_catalog(GEM, "", None, True, buf.append)
    text = "\n".join(buf)
    assert "NO TOOLS" in text and "(free tier: demo data only)" in text and "price unknown" in text


def test_n7_a_long_list_is_cut_with_a_hint_and_an_empty_result_says_so():
    many = {f"vendor/model-{i:03d}": {"in": 1.0, "out": 1.0 + i / 1000, "ctx": 8000, "tools": True} for i in range(60)}
    buf = []
    with fresh(many):
        check_lanes.print_catalog(GEM, "", None, False, buf.append)
        assert "40 of 60 shown" in "\n".join(buf) and "... 20 more: narrow with --find" in "\n".join(buf)
        none = []
        check_lanes.print_catalog(GEM, "zzz", None, False, none.append)
        assert "nothing matches" in "\n".join(none)


def test_n7_the_finder_replaces_the_generic_list_for_openrouter_lanes_and_falls_back_without_a_list():
    listed = []
    def lister(lane): listed.append(lane); return check_lanes.ModelList(["a", "b"])
    with fresh(MODELS):
        buf = []
        check_lanes.run([GEM], lambda l: ok_model(), lister, show_models=True, find="gemini", out=buf.append)
        assert not listed and "OpenRouter models (models that can use tools)" in "\n".join(buf) and "Chat models this key can use" not in "\n".join(buf)
    with fresh():                                            # no list: the old behaviour
        buf = []
        with env(LLM_PRICE_PRIMARY="0.3,2.5"):
            check_lanes.run([GEM], lambda l: ok_model(), lister, show_models=True, out=buf.append)
        assert listed and "Chat models this key can use (2):" in "\n".join(buf)


def test_n7_the_command_line_flags():
    seen = {}
    old = check_lanes.run
    check_lanes.run = lambda **kw: seen.update(kw) or 0
    old_lanes = llm.configured_lanes
    llm.configured_lanes = lambda: []
    try:
        check_lanes.main(["--models", "--find", "gemini", "--max-out", "3"])
        assert seen == {"show_models": True, "show_all": False, "find": "gemini", "max_out": 3.0}
        check_lanes.main(["--find", "claude sonnet"]); assert seen["show_models"] is True and seen["find"] == "claude sonnet"
        buf = []
        import io, contextlib as cl
        with cl.redirect_stdout(io.StringIO()) as out:
            assert check_lanes.main(["--max-out", "abc"]) == 2
        assert "--max-out must be a number" in out.getvalue() and "'abc'" in out.getvalue()
    finally:
        check_lanes.run, llm.configured_lanes = old, old_lanes


def test_n7_main_reads_the_list_only_when_an_openrouter_lane_is_configured():
    old_run, old_lanes = check_lanes.run, llm.configured_lanes
    check_lanes.run = lambda **kw: 0
    try:
        with fresh():
            cat._fetcher = must_not_be_called
            llm.configured_lanes = lambda: [DIRECT]
            check_lanes.main([])
            assert NET == [], "no OpenRouter lane: no network"
            calls = []
            cat._fetcher = lambda url, timeout: calls.append(1) or PAYLOAD
            llm.configured_lanes = lambda: [GEM]
            import io, contextlib as cl
            with cl.redirect_stdout(io.StringIO()): check_lanes.main([])
            assert calls == [1]
    finally:
        check_lanes.run, llm.configured_lanes = old_run, old_lanes


# ================= N8: start-up, end to end, from a saved copy (no network) =================
def saved_copy_dir():
    d = tempfile.mkdtemp(dir=_TMP)
    Path(d, "openrouter_models.json").write_text(json.dumps({"fetched_at": time.time(), "models": MODELS}), encoding="utf-8")
    return d


def child_env(logdir, **extra):
    return {**os.environ, "PYTHONIOENCODING": "cp1252", "DATABASE_PATH": os.path.join(_TMP, "e2e.db"), "LOG_DIR": logdir,
            "LLM_LOCAL": "", "LLM_PRICE_PRIMARY": "", "LLM_PRICE_BACKUP": "", **extra}


def test_n8_chat_shows_the_real_price_with_no_price_line_and_a_wrong_name_is_caught():
    r = subprocess.run([sys.executable, "-m", "chat", "--quiet"], cwd=str(ROOT), input=b"quit\n", capture_output=True, timeout=120,
                       env=child_env(saved_copy_dir(), LLM_PRIMARY="openrouter:google/gemini-2.5-flash", LLM_BACKUP="openrouter:google/gemini-2-5-flash"))
    out = r.stdout.decode("utf-8", "replace")
    assert r.returncode == 0, r.stderr.decode("utf-8", "replace")
    assert "[openrouter] model list: 9 models (saved copy)" in out
    assert "primary:openrouter:google/gemini-2.5-flash: ready, $0.3/$2.5 per M tokens (price from OpenRouter)" in out
    assert "BLOCKED by the model check: OpenRouter has no model named 'google/gemini-2-5-flash'" in out and "Did you mean: google/gemini-2.5-flash?" in out


def test_n8_server_start_up_does_the_same():
    r = subprocess.run([sys.executable, "-c", "import asyncio; from app import main; asyncio.run(main.startup())"], cwd=str(ROOT), capture_output=True, timeout=120,
                       env=child_env(saved_copy_dir(), LLM_PRIMARY="openrouter:google/gemini-2.5-flash", LLM_BACKUP="openrouter:anthropic/claude-haiku-5.5"))
    out = r.stdout.decode("utf-8", "replace")
    assert r.returncode == 0, r.stderr.decode("utf-8", "replace")
    assert "[openrouter] model list: 9 models (saved copy)" in out and "(price from OpenRouter)" in out and "BLOCKED" not in out


def test_n8_check_lanes_with_a_blocked_lane_runs_end_to_end():
    r = subprocess.run([sys.executable, "-m", "check_lanes", "--models", "--find", "gemini"], cwd=str(ROOT), capture_output=True, timeout=120,
                       env=child_env(saved_copy_dir(), LLM_PRIMARY="openrouter:google/gemini-2-5-flash"))
    out = r.stdout.decode("utf-8", "replace")
    assert r.returncode == 1 and "Traceback" not in out + r.stderr.decode("utf-8", "replace")
    assert "BLOCKED by the model check" in out and "Did you mean: google/gemini-2.5-flash?" in out


def test_n8_every_entry_point_reads_the_list_at_start_up():
    for name in ("chat.py", "check_lanes.py", "app/main.py"):
        assert "openrouter_catalog.warm" in (ROOT / name).read_text(encoding="utf-8"), name


# ================= N9: settings and docs =================
def test_n9_the_defaults_and_a_typo_in_a_setting():
    assert config.OPENROUTER_CATALOG is True and config.OPENROUTER_CATALOG_TTL_HOURS == 24 and config.OPENROUTER_CATALOG_TIMEOUT == 8
    out = subprocess.run([sys.executable, "-c", "import app.config"], cwd=str(ROOT), capture_output=True, text=True, timeout=60,
                         env={**os.environ, "OPENROUTER_CATALOG_TTL_HOURS": "a day"})
    assert out.returncode != 0 and "OPENROUTER_CATALOG_TTL_HOURS" in out.stderr + out.stdout and "Traceback" not in out.stderr, out.stderr
    for off in ("off", "OFF", "0", "false", "no"):
        o = subprocess.run([sys.executable, "-c", "from app import config; print(config.OPENROUTER_CATALOG)"], cwd=str(ROOT), capture_output=True,
                           text=True, timeout=60, env={**os.environ, "OPENROUTER_CATALOG": off})
        assert o.stdout.strip() == "False", off


def test_n9_the_template_and_the_guide_describe_it():
    t = (ROOT / ".env.example").read_text(encoding="utf-8")
    assert "#OPENROUTER_CATALOG=on" in t and "#OPENROUTER_CATALOG_TTL_HOURS=24" in t and "#OPENROUTER_CATALOG_TIMEOUT=8" in t and "did you mean" in t
    d = (ROOT / "CUSTOMIZE.md").read_text(encoding="utf-8")
    assert "OpenRouter lanes (Stage 4.6)" in d and "--find gemini --max-out 3" in d and "OPENROUTER_CATALOG" in d


if __name__ == "__main__":
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_")]
    failed = 0
    for name, fn in tests:
        try: fn(); print(f"PASS  {name}")
        except Exception as e:
            failed += 1
            print(f"FAIL  {name}: {type(e).__name__}: {e}")
    print(f"\n{len(tests) - failed}/{len(tests)} passed"); sys.exit(1 if failed else 0)
