"""Stage 4.3 verification: the price guard and the check_lanes model list.

Owner decisions (2026-11-24 to 30)
  * the paid lane is NOT restricted to one model type (future needs may outgrow any one model)
  * instead: spend-safe flexibility. Any model may be used, but a hosted lane whose price is unknown
    needs LLM_PRICE_<SLOT> set, a lane priced above a ceiling (default $3 in / $15 out per million tokens)
    is switched off with a clear message and one operator alert a day, and the cost per model call is shown
  * `python -m check_lanes --models` shows only chat models, with names ready to paste into .env
    (no "models/" prefix) and nothing cut off (the owner's Gemini list was cut at 25 names)
Run:  python tests\\test_stage4_3.py      (no network, no keys)

NEEDS
  N1  the ceiling setting parses, defaults to 3,15, and a typo explains itself
  N2  the guard blocks unknown and too-expensive prices, and nothing else
  N3  the router skips blocked lanes, says so on the banner, and alerts once a day
  N4  the cost per model call is estimated in dollars and naira
  N5  the model list keeps chat models only, copy-ready and complete
  N6  check_lanes never calls a blocked lane and reports the guard, the estimate and the models
  N7  the chat banner shows the guard
  N8  settings and docs mention it; older suites that predate it switch it off explicitly
"""
import contextlib, os, subprocess, sys, tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ["SHOPASSIST_NO_DOTENV"] = "1"   # tests never read your private .env
_TMP = tempfile.mkdtemp()
os.environ["DATABASE_PATH"] = os.path.join(_TMP, "test_shop43.db")
os.environ["LOG_DIR"] = os.path.join(_TMP, "logs")
for k in ("LLM_PRIMARY", "LLM_BACKUP", "LLM_LOCAL", "LLM_PRICE_PRIMARY", "LLM_PRICE_BACKUP", "LLM_PRICE_CEILING", "USD_TO_NGN"):
    os.environ.pop(k, None)
os.environ["ANTHROPIC_API_KEY"] = "test-key-anthropic"
os.environ["GROQ_API_KEY"] = "test-key-groq"
os.environ["GEMINI_API_KEY"] = "test-key-gemini"

from langchain_core.messages import AIMessage, HumanMessage      # noqa: E402

import check_lanes                                               # noqa: E402
from app import budget, config, db, llm                          # noqa: E402

db.init_db()
HAIKU = llm.Lane("primary", "anthropic", "claude-haiku-5-5")           # built-in price $0.10 / $0.50
BIG = llm.Lane("primary", "anthropic", "claude-premium-x")             # priced by the test through the environment
FREE = llm.Lane("backup", "groq", "openai/gpt-oss-120b")               # free when LLM_PRICE_BACKUP=0,0
GEM = llm.Lane("backup", "gemini", "gemini-3.1-flash-lite")            # unknown price unless the test sets one
LOCAL = llm.Lane("local", "ollama", "llama3.1:8b")
MSGS = [HumanMessage(content="hi")]

# The owner's real lists, from his own `check_lanes --models` output
GROQ_ALL = ["canopylabs/orpheus-v1-english", "meta-llama/llama-prompt-guard-2-86m", "whisper-large-v3",
            "meta-llama/llama-prompt-guard-2-22m", "canopylabs/orpheus-arabic-saudi", "openai/gpt-oss-20b",
            "whisper-large-v3-turbo", "openai/gpt-oss-safeguard-20b", "qwen/qwen3.8-27b", "openai/gpt-oss-120b", "allam-2-7b"]
GEMINI_ALL = ["models/antigravity-preview-05-2026", "models/antigravity-preview-09-2026", "models/antigravity-preview-latest",
              "models/aqa", "models/deep-research-max-preview-04-2026", "models/deep-research-preview-04-2026",
              "models/gemini-2.5-computer-use-preview-10-2025", "models/gemini-2.5-flash", "models/gemini-2.5-flash-image",
              "models/gemini-2.5-flash-lite", "models/gemini-2.5-flash-native-audio-latest",
              "models/gemini-2.5-flash-native-audio-preview-09-2025", "models/gemini-2.5-flash-native-audio-preview-12-2025",
              "models/gemini-2.5-flash-preview-tts", "models/gemini-2.5-pro", "models/gemini-2.5-pro-preview-tts",
              "models/gemini-3-flash-preview", "models/gemini-3-pro-image", "models/gemini-3-pro-image-preview",
              "models/gemini-3.1-flash-image", "models/gemini-3.1-flash-image-preview", "models/gemini-3.1-flash-lite",
              "models/gemini-3.1-flash-lite-image", "models/gemini-3.1-flash-lite-preview", "models/gemini-3.1-flash-live-preview"]


# ---------------- helpers ----------------
class Clock:
    def __init__(self): self.t = 1000.0
    def __call__(self): return self.t


class Err(Exception):
    def __init__(self, message="", status=None):
        super().__init__(message); self.status_code = status


class Graph:
    def __init__(self, text="ok"): self.text, self.calls = text, 0
    def invoke(self, inp, config=None):
        self.calls += 1
        return {"messages": list(inp["messages"]) + [AIMessage(content=self.text, usage_metadata={"input_tokens": 100, "output_tokens": 5, "total_tokens": 105})]}


def router(lanes, **graphs):
    return llm.LaneRouter(prompt="p", tools=[], lanes=lanes, graph_builder=lambda lane: graphs[lane.slot],
                          clock=Clock(), sleep=lambda s: None)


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
def ceiling(value):
    old = budget.LLM_PRICE_CEILING; budget.LLM_PRICE_CEILING = value
    try: yield
    finally: budget.LLM_PRICE_CEILING = old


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


def listing(names, kind="openai"):
    def get(url, headers=None):
        if "/api/tags" in url: return {"models": [{"name": n} for n in names]}
        return {"data": [{"id": n} for n in names]}
    return get


def subprocess_env(**extra):
    return {**os.environ, "DATABASE_PATH": os.path.join(_TMP, "sub.db"), **extra}


# ---------------- N1: the ceiling setting ----------------
def test_n1_the_default_ceiling_is_three_and_fifteen_dollars():
    assert budget.LLM_PRICE_CEILING == (3.0, 15.0) and config.USD_TO_NGN == 1340.0


def test_n1_ceiling_parsing():
    P = config._price_pair
    with env(ZZ_CEIL="3,15"): assert P("ZZ_CEIL", "3,15") == (3.0, 15.0)
    with env(ZZ_CEIL=" 2.5 , 10 "): assert P("ZZ_CEIL", "3,15") == (2.5, 10.0)
    for off in ("0", "0,0", ""):
        with env(ZZ_CEIL=off): assert P("ZZ_CEIL", "3,15") is None, off
    for bad in ("abc", "3", "3,15,20", "-1,5", "a,b"):
        with env(ZZ_CEIL=bad):
            try: P("ZZ_CEIL", "3,15"); raise AssertionError(bad)
            except SystemExit as e: assert "ZZ_CEIL" in str(e) and "input,output" in str(e) and f"'{bad}'" in str(e), bad


def test_n1_a_typo_in_the_env_file_reads_like_advice_not_a_crash():
    out = subprocess.run([sys.executable, "-c", "import app.config"], cwd=str(ROOT), capture_output=True, text=True, timeout=60,
                         env=subprocess_env(LLM_PRICE_CEILING="three"))
    assert out.returncode != 0 and "LLM_PRICE_CEILING" in out.stderr and "input,output" in out.stderr and "Traceback" not in out.stderr, out.stderr


# ---------------- N2: what the guard blocks ----------------
def test_n2_models_at_or_below_the_ceiling_may_run():
    assert budget.price_problem(HAIKU) is None
    with env(LLM_PRICE_PRIMARY="3,15"): assert budget.price_problem(BIG) is None, "exactly at the ceiling is allowed"
    with env(LLM_PRICE_PRIMARY="1,5"): assert budget.price_problem(BIG) is None
    with env(LLM_PRICE_BACKUP="0,0"): assert budget.price_problem(FREE) is None
    assert budget.price_problem(LOCAL) is None, "a local model is free"


def test_n2_a_model_above_the_ceiling_is_blocked_with_a_clear_reason():
    with env(LLM_PRICE_PRIMARY="15,75"):
        why = budget.price_problem(BIG)
        assert "above your ceiling" in why and "$15 in / $75 out" in why and "$3 / $15" in why and "LLM_PRICE_CEILING" in why and "0" in why
    with env(LLM_PRICE_PRIMARY="5,10"): assert "above your ceiling" in budget.price_problem(BIG), "input too high"
    with env(LLM_PRICE_PRIMARY="1,20"): assert "above your ceiling" in budget.price_problem(BIG), "output too high"


def test_n2_an_unknown_price_is_blocked_until_the_owner_sets_one():
    why = budget.price_problem(GEM)
    assert "price is unknown" in why and "LLM_PRICE_BACKUP" in why and "0,0 for a free tier" in why
    with env(LLM_PRICE_BACKUP="0.25,1.50"): assert budget.price_problem(GEM) is None
    with env(LLM_PRICE_BACKUP="0,0"): assert budget.price_problem(GEM) is None


def test_n2_a_malformed_price_setting_is_called_out():
    with env(LLM_PRICE_BACKUP="cheap"):
        assert "must look like input,output" in budget.price_problem(GEM) and "'cheap'" in budget.price_problem(GEM)


def test_n2_with_the_guard_off_nothing_is_blocked_and_unknown_prices_are_assumed_as_before():
    with ceiling(None), env(LLM_PRICE_PRIMARY="15,75"):
        assert budget.price_problem(GEM) is None and budget.price_problem(BIG) is None
        assert budget.price_for(GEM)[2] is True, "unknown prices are still assumed (and flagged) as before"


def test_n2_price_lookup_is_unchanged():
    assert budget.price_for(HAIKU) == (0.10, 0.50, False)
    with env(LLM_PRICE_BACKUP="0.5,1.5"): assert budget.price_for(FREE) == (0.5, 1.5, False)
    assert budget.price_for(GEM) == (1.0, 3.0, True) and budget.price_for(LOCAL) == (0.0, 0.0, False)


# ---------------- N3: the router ----------------
def test_n3_a_blocked_lane_is_skipped_and_the_next_lane_answers():
    big, free = Graph("from big"), Graph("from free")
    with env(LLM_PRICE_PRIMARY="15,75", LLM_PRICE_BACKUP="0,0"), fake_day("2050-02-01"), webhook():
        r = router([BIG, FREE], primary=big, backup=free)
        assert [l.slot for l in r.available_lanes()] == ["backup"]
        out = r.invoke({"messages": MSGS})
        assert out["messages"][-1].content == "from free" and r.last.lane.slot == "backup" and big.calls == 0


def test_n3_the_banner_says_blocked_and_why_and_a_missing_key_still_says_off():
    with env(LLM_PRICE_PRIMARY="15,75", LLM_PRICE_BACKUP="0,0"):
        lines = router([BIG, FREE, LOCAL], primary=Graph(), backup=Graph(), local=Graph()).describe()
        assert "BLOCKED by the price guard" in lines[0] and "above your ceiling" in lines[0]
        assert lines[1].endswith(": ready, free, DEMO DATA ONLY (free tier)") and lines[2].endswith(": ready, free")
        with env(ANTHROPIC_API_KEY=None):
            assert "OFF (ANTHROPIC_API_KEY not set)" in router([BIG], primary=Graph()).describe()[0]


def test_n3_raising_or_switching_off_the_ceiling_lets_the_lane_run():
    with env(LLM_PRICE_PRIMARY="15,75"), fake_day("2050-03-01"), webhook():
        r = router([BIG], primary=Graph("big"))
        assert r.available_lanes() == []
        with ceiling((20.0, 100.0)): assert [l.slot for l in r.available_lanes()] == ["primary"]
        with ceiling(None): assert [l.slot for l in r.available_lanes()] == ["primary"]


def test_n3_the_operator_is_told_once_a_day_per_blocked_lane():
    with env(LLM_PRICE_PRIMARY="15,75", LLM_PRICE_BACKUP="0,0"), webhook() as sent:
        with fake_day("2050-04-01"):
            r = router([BIG, FREE], primary=Graph(), backup=Graph())
            r.invoke({"messages": MSGS}); r.invoke({"messages": MSGS})
            router([BIG, FREE], primary=Graph(), backup=Graph()).invoke({"messages": MSGS})   # a restart the same day
            assert [s["type"] for s in sent] == ["lane_price_blocked:" + BIG.label], "once, even after a restart"
            assert "price guard" in sent[0]["text"] and "above your ceiling" in sent[0]["text"]
        with fake_day("2050-04-02"):
            r.invoke({"messages": MSGS})
            assert len(sent) == 2, "a new day alerts again"


def test_n3_loading_the_lanes_at_start_also_raises_the_alert_and_never_fails():
    with env(LLM_PRICE_BACKUP=None), fake_day("2050-05-01"), webhook() as sent:
        r = router([GEM, LOCAL], backup=Graph(), local=Graph())
        out = r.prepare()
        assert [o["lane"] for o in out] == [LOCAL.label] and [s["type"] for s in sent] == ["lane_price_blocked:" + GEM.label]


def test_n3_when_every_lane_is_blocked_the_caller_gets_laneunavailable():
    with env(LLM_PRICE_BACKUP=None), fake_day("2050-06-01"), webhook():
        r = router([GEM], backup=Graph())
        try: r.invoke({"messages": MSGS}); raise AssertionError("should fail")
        except llm.LaneUnavailable as e: assert e.tried == []


def test_n3_the_typical_owner_setup_is_all_ready():
    with env(LLM_PRICE_BACKUP="0,0"):
        lines = router([HAIKU, FREE, LOCAL], primary=Graph(), backup=Graph(), local=Graph()).describe()
        assert all("BLOCKED" not in l and "OFF" not in l for l in lines), lines


# ---------------- N4: cost per call ----------------
def test_n4_the_estimate_for_a_known_price():
    assert abs(budget.estimate_call_usd(HAIKU) - 0.00035) < 1e-12
    t = budget.estimate_text(HAIKU)
    assert "$0.00035" in t and "₦0.47" in t and "per model call" in t


def test_n4_free_and_local_lanes_show_no_cost():
    with env(LLM_PRICE_BACKUP="0,0"): assert budget.estimate_text(FREE) == ""
    assert budget.estimate_text(LOCAL) == ""


def test_n4_the_naira_figure_follows_the_rate():
    old = budget.USD_TO_NGN; budget.USD_TO_NGN = 2000.0
    try: assert "₦0.70" in budget.estimate_text(HAIKU)
    finally: budget.USD_TO_NGN = old


def test_n4_the_banner_shows_the_estimate_for_paid_lanes_only():
    with env(LLM_PRICE_BACKUP="0,0"):
        lines = router([HAIKU, FREE], primary=Graph(), backup=Graph()).describe()
        assert "$0.1/$0.5 per M tokens, about $0.00035 (₦0.47) per model call" in lines[0] and lines[1].endswith("free, DEMO DATA ONLY (free tier)")


# ---------------- N5: the model list ----------------
def test_n5_the_owners_real_groq_list_keeps_chat_models_only():
    got = check_lanes.list_models(FREE, listing(GROQ_ALL))
    assert got == ["allam-2-7b", "openai/gpt-oss-120b", "openai/gpt-oss-20b", "qwen/qwen3.8-27b"] and got.hidden == 7


def test_n5_the_owners_real_gemini_list_is_chat_only_copy_ready_and_complete():
    got = check_lanes.list_models(GEM, listing(GEMINI_ALL))
    assert got == ["gemini-2.5-flash", "gemini-2.5-flash-lite", "gemini-2.5-pro", "gemini-3-flash-preview",
                   "gemini-3.1-flash-lite", "gemini-3.1-flash-lite-preview"], got
    assert got.hidden == 19 and not any(n.startswith("models/") for n in got)


def test_n5_nothing_is_cut_off():
    assert len(check_lanes.list_models(FREE, listing([f"model-{i:03d}" for i in range(120)]))) == 120


def test_n5_local_embedding_models_are_hidden_and_chat_models_kept():
    got = check_lanes.list_models(LOCAL, listing(["llama3.1:8b", "nomic-embed-text:latest", "qwen2.5:3b"]))
    assert got == ["llama3.1:8b", "qwen2.5:3b"] and got.hidden == 1


def test_n5_anthropic_names_pass_through_unchanged():
    assert check_lanes.list_models(HAIKU, listing(["claude-sonnet-5-5", "claude-haiku-5-5"])) == ["claude-haiku-5-5", "claude-sonnet-5-5"]


def test_n5_a_listing_failure_gives_an_empty_list():
    def boom(url, headers=None): raise RuntimeError("down")
    got = check_lanes.list_models(FREE, boom); assert got == [] and got.hidden == 0


def test_n5_only_whole_words_mark_a_model_as_not_chat():
    for chat in ("alive-chat", "deliver-mini", "claude-haiku-5-5", "gemini-3.1-flash-lite"): assert check_lanes.is_chat_model(chat), chat
    for other in ("gemini-live-x", "text-embedding-3-small", "nomic-embed-text", "whisper-large-v3", "x-tts-1", "dall-e-3"): assert not check_lanes.is_chat_model(other), other


def test_n5_long_lists_wrap_into_short_lines():
    lines = check_lanes._wrap([f"gemini-model-name-{i}" for i in range(40)], 100)
    assert len(lines) > 3 and all(len(l) <= 102 for l in lines)


def test_n5_the_not_found_fix_shows_copy_ready_names_and_points_to_the_full_list():
    names = [f"model-{i:02d}" for i in range(20)]
    fix = check_lanes.explain("other", GEM, Err("The model `x` does not exist or you do not have access to it.", 404), None, names)
    assert "model-00" in fix and "model-14" in fix and "model-15" not in fix and "run with --models for the full list" in fix


# ---------------- N6: check_lanes ----------------
def test_n6_a_blocked_lane_is_not_called_at_all():
    called = []
    def factory(lane): called.append(lane); return None
    with env(LLM_PRICE_BACKUP=None):
        r = check_lanes.check_lane(GEM, factory, lister=lambda l: [])
    assert not called and r["kind"] == "price_guard" and not r["ok"]
    assert "price guard" in r["fix"] and "LLM_PRICE_BACKUP" in r["fix"]


def test_n6_a_missing_key_is_reported_before_the_price_guard():
    def factory(lane): raise llm.MissingKey("x")
    with env(GEMINI_API_KEY=None, LLM_PRICE_BACKUP=None):
        assert check_lanes.check_lane(GEM, factory, lister=lambda l: [])["kind"] == "no_key"


def test_n6_the_report_shows_the_guard_the_estimate_and_the_models():
    ml = check_lanes.ModelList(["claude-haiku-5-5", "claude-sonnet-5-5"]); ml.hidden = 3
    class M:
        def invoke(self, text): return AIMessage(content="OK", usage_metadata={"input_tokens": 30, "output_tokens": 4, "total_tokens": 34})
    buf = []
    with env(LLM_PRICE_BACKUP=None):
        code = check_lanes.run([HAIKU, GEM], lambda lane: M(), lambda lane: ml, show_models=True, out=buf.append)
    text = "\n".join(buf)
    assert code == 0 and "OK in" in text and "Estimated cost in the bot: about $0.00035" in text
    assert "BLOCKED by the price guard" in text and "Fix: The price guard has switched this lane off because its price is unknown" in text
    assert "Chat models this key can use (2):" in text and "claude-haiku-5-5, claude-sonnet-5-5" in text
    assert "3 other models are hidden" in text and "Use one as LLM_PRIMARY=anthropic:<name>" in text and "LLM_PRICE_PRIMARY=input,output" in text


def test_n6_the_exit_code_is_1_when_every_lane_is_blocked():
    with env(LLM_PRICE_BACKUP=None):
        assert check_lanes.run([GEM], lambda lane: None, lambda lane: [], out=lambda s: None) == 1


def test_n6_the_command_runs_end_to_end_with_a_blocked_lane():
    out = subprocess.run([sys.executable, "-m", "check_lanes"], cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=90,
                         env=subprocess_env(LLM_PRIMARY="gemini:gemini-3.1-flash-lite", LLM_LOCAL=""))
    assert out.returncode == 1 and "Traceback" not in out.stdout + out.stderr, out.stdout + out.stderr
    assert "BLOCKED by the price guard" in out.stdout and "LLM_PRICE_PRIMARY" in out.stdout and "0 of 1 lane(s) working" in out.stdout


# ---------------- N7: the chat banner ----------------
def test_n7_the_chat_banner_shows_the_guard():
    out = subprocess.run([sys.executable, "-m", "chat", "--quiet"], cwd=str(ROOT), input="quit\n", capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=90,
                         env=subprocess_env(LLM_PRIMARY="gemini:gemini-3.1-flash-lite", LLM_LOCAL=""))
    assert out.returncode == 0 and "BLOCKED by the price guard" in out.stdout and "LLM_PRICE_PRIMARY" in out.stdout, out.stdout + out.stderr


# ---------------- N8: settings, docs and older suites ----------------
def test_n8_the_template_and_the_guide_describe_the_guard():
    t = (ROOT / ".env.example").read_text(encoding="utf-8")
    assert "#LLM_PRICE_CEILING=3,15" in t and "#USD_TO_NGN=1340" in t
    d = (ROOT / "CUSTOMIZE.md").read_text(encoding="utf-8")
    assert "Price guard." in d and "LLM_PRICE_CEILING" in d and "only the chat models" in d


def test_n8_older_suites_that_use_unknown_price_lanes_switch_the_guard_off_explicitly():
    for name in ("test_stage4_1.py", "test_stage4_2.py"):
        s = (ROOT / "tests" / name).read_text(encoding="utf-8")
        i = s.find('os.environ["LLM_PRICE_CEILING"] = "0"')
        assert 0 <= i < min(x for x in (s.find("from app"), s.find("import app")) if x >= 0), name


if __name__ == "__main__":
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_")]
    failed = 0
    for name, fn in tests:
        try: fn(); print(f"PASS  {name}")
        except Exception as e:
            failed += 1
            print(f"FAIL  {name}: {type(e).__name__}: {e}")
    print(f"\n{len(tests) - failed}/{len(tests)} passed"); sys.exit(1 if failed else 0)
