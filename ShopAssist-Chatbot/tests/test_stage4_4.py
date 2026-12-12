"""Stage 4.4 verification: Claude prices built in, and the "demo data only" marker on free hosted lanes.

Owner decisions (2026-12-12)
  * the demo will use Claude Haiku, Sonnet or Opus as primary and backup (hosted)
  * free hosted lanes carry a one-line "demo data only" marker on the banner and in check_lanes
    (a Gemini free tier can let Google use and review what is sent)
Run:  python tests\\test_stage4_4.py      (no network, no keys)

NEEDS
  N1  Sonnet 5.5 and Opus 5.5 have built-in prices, so the price guard knows them
  N2  at the default ceiling Sonnet runs and Opus is blocked until the owner raises it on purpose
  N3  the cost per call is shown for each model
  N4  a free hosted lane is marked demo-only on the banner and in check_lanes; nothing else is
  N5  the settings template and the guide explain it
"""
import contextlib, os, subprocess, sys, tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ["SHOPASSIST_NO_DOTENV"] = "1"   # tests never read your private .env
_TMP = tempfile.mkdtemp()
os.environ["DATABASE_PATH"] = os.path.join(_TMP, "test_shop44.db")
os.environ["LOG_DIR"] = os.path.join(_TMP, "logs")
for k in ("LLM_PRIMARY", "LLM_BACKUP", "LLM_LOCAL", "LLM_PRICE_PRIMARY", "LLM_PRICE_BACKUP", "LLM_PRICE_CEILING", "USD_TO_NGN"):
    os.environ.pop(k, None)
os.environ["ANTHROPIC_API_KEY"] = "test-key-anthropic"
os.environ["GROQ_API_KEY"] = "test-key-groq"
os.environ["GEMINI_API_KEY"] = "test-key-gemini"

from langchain_core.messages import AIMessage         # noqa: E402

import check_lanes                                    # noqa: E402
from app import budget, db, llm                       # noqa: E402

db.init_db()
HAIKU = llm.Lane("primary", "anthropic", "claude-haiku-5-5")
SONNET = llm.Lane("primary", "anthropic", "claude-sonnet-5-5")
OPUS = llm.Lane("primary", "anthropic", "claude-opus-5-5")
GROQ = llm.Lane("primary", "groq", "openai/gpt-oss-120b")
GEM = llm.Lane("backup", "gemini", "gemini-3.1-flash-lite")
LOCAL = llm.Lane("local", "ollama", "llama3.1:8b")
MARK = "DEMO DATA ONLY (free tier)"


class G:
    def invoke(self, inp, config=None): return {"messages": list(inp["messages"])}


def router(lanes):
    return llm.LaneRouter(prompt="p", tools=[], lanes=lanes, graph_builder=lambda lane: G(), clock=lambda: 1000.0, sleep=lambda s: None)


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


# ---------------- N1: built-in prices ----------------
def test_n1_the_three_claude_models_have_built_in_prices():
    assert budget.price_for(HAIKU) == (0.10, 0.50, False)
    assert budget.price_for(SONNET) == (2.0, 10.0, False)
    assert budget.price_for(OPUS) == (4.0, 20.0, False)


def test_n1_dated_model_names_match_and_other_models_do_not():
    for name, want in (("claude-sonnet-5-5-20261001", (2.0, 10.0)), ("CLAUDE-OPUS-5-5", (4.0, 20.0))):
        assert budget.price_for(llm.Lane("primary", "anthropic", name))[:2] == want, name
    for other in ("claude-opus-5", "claude-sonnet-4-6", "claude-haiku-4-5", "claude-sonnet-5"):
        assert budget.price_for(llm.Lane("primary", "anthropic", other))[2] is True, f"{other} must stay unknown"


def test_n1_the_owners_own_price_setting_beats_the_table():
    with env(LLM_PRICE_PRIMARY="5,25"): assert budget.price_for(SONNET) == (5.0, 25.0, False)


# ---------------- N2: the guard at the default ceiling ----------------
def test_n2_haiku_and_sonnet_run_at_the_default_ceiling():
    assert budget.LLM_PRICE_CEILING == (3.0, 15.0)
    assert budget.price_problem(HAIKU) is None and budget.price_problem(SONNET) is None


def test_n2_opus_is_blocked_until_the_owner_raises_the_ceiling_on_purpose():
    why = budget.price_problem(OPUS)
    assert "above your ceiling" in why and "$4 in / $20 out" in why and "LLM_PRICE_CEILING" in why
    with ceiling((4.0, 20.0)): assert budget.price_problem(OPUS) is None
    with ceiling(None): assert budget.price_problem(OPUS) is None


def test_n2_a_sonnet_primary_with_a_haiku_backup_is_a_working_pair():
    lines = router([SONNET, llm.Lane("backup", "anthropic", "claude-haiku-5-5")]).describe()
    assert all(": ready," in l and "BLOCKED" not in l for l in lines), lines
    assert len(router([SONNET, llm.Lane("backup", "anthropic", "claude-haiku-5-5")]).available_lanes()) == 2


def test_n2_an_opus_lane_says_why_it_is_off_on_the_banner():
    line = router([OPUS]).describe()[0]
    assert "BLOCKED by the price guard" in line and "LLM_PRICE_CEILING" in line


# ---------------- N3: cost per call ----------------
def test_n3_cost_per_model_call():
    assert abs(budget.estimate_call_usd(HAIKU) - 0.00035) < 1e-12
    assert abs(budget.estimate_call_usd(SONNET) - 0.007) < 1e-12
    assert abs(budget.estimate_call_usd(OPUS) - 0.014) < 1e-12
    assert "₦9.38" in budget.estimate_text(SONNET) and "₦18.76" in budget.estimate_text(OPUS)


def test_n3_the_default_daily_budget_is_small_for_sonnet_and_opus():
    calls = lambda lane: int(0.50 / budget.estimate_call_usd(lane))
    assert calls(SONNET) == 71 and calls(OPUS) == 35, "the settings template says about 70 and 35: keep it true"


# ---------------- N4: the demo-only marker ----------------
def test_n4_which_lanes_count_as_free_hosted():
    with env(LLM_PRICE_PRIMARY="0,0", LLM_PRICE_BACKUP="0,0"):
        assert budget.free_hosted(GROQ) and budget.free_hosted(GEM)
    assert not budget.free_hosted(HAIKU) and not budget.free_hosted(SONNET), "paid lanes are not marked"
    assert not budget.free_hosted(LOCAL), "a local model is free but nothing leaves the machine"
    assert not budget.free_hosted(GEM), "an unknown price is not a known-free price"


def test_n4_the_banner_marks_a_free_hosted_lane_and_nothing_else():
    with env(LLM_PRICE_PRIMARY="0,0", LLM_PRICE_BACKUP="0,0"):
        lines = router([GROQ, GEM, LOCAL]).describe()
        assert lines[0].endswith(f": ready, free, {MARK}") and lines[1].endswith(f": ready, free, {MARK}")
        assert lines[2].endswith(": ready, free") and MARK not in lines[2]
    lines = router([HAIKU]).describe(); assert MARK not in lines[0]


def test_n4_a_free_lane_without_a_key_or_blocked_is_not_marked():
    with env(LLM_PRICE_PRIMARY="0,0", GROQ_API_KEY=None):
        line = router([GROQ]).describe()[0]
        assert "OFF (GROQ_API_KEY not set)" in line and MARK not in line


def test_n4_check_lanes_prints_the_marker_for_a_free_hosted_lane_even_when_the_call_fails():
    class M:
        def invoke(self, text): return AIMessage(content="OK", usage_metadata={"input_tokens": 8, "output_tokens": 1, "total_tokens": 9})
    def boom(lane): raise RuntimeError("down")
    with env(LLM_PRICE_PRIMARY="0,0"):
        ok, bad = [], []
        check_lanes.run([GROQ], lambda l: M(), lambda l: [], out=ok.append)
        check_lanes.run([GROQ], boom, lambda l: [], out=bad.append)
    for buf in (ok, bad):
        text = "\n".join(buf)
        assert MARK in text and "Use a paid lane for real customers" in text and "Gemini terms" in text


def test_n4_check_lanes_does_not_mark_paid_or_local_lanes():
    class M:
        def invoke(self, text): return AIMessage(content="OK", usage_metadata={"input_tokens": 8, "output_tokens": 1, "total_tokens": 9})
    buf = []
    check_lanes.run([HAIKU, LOCAL], lambda l: M(), lambda l: [], out=buf.append)
    assert MARK not in "\n".join(buf)


def test_n4_the_chat_banner_shows_the_marker_end_to_end():
    r = subprocess.run([sys.executable, "-m", "chat", "--quiet"], cwd=str(ROOT), input=b"quit\n", capture_output=True, timeout=120,
                       env={**os.environ, "PYTHONIOENCODING": "cp1252", "DATABASE_PATH": os.path.join(_TMP, "chat.db"),
                            "LLM_PRIMARY": "groq:openai/gpt-oss-120b", "LLM_PRICE_PRIMARY": "0,0", "LLM_LOCAL": ""})
    assert r.returncode == 0 and MARK.encode() in r.stdout, r.stdout.decode("utf-8", "replace") + r.stderr.decode("utf-8", "replace")


# ---------------- N5: settings and guide ----------------
def test_n5_the_template_and_the_guide_explain_the_claude_models_and_the_marker():
    t = (ROOT / ".env.example").read_text(encoding="utf-8")
    assert "Sonnet 5.5 $2/$10" in t and "Opus 5.5 $4/$20" in t and "LLM_PRICE_CEILING=4,20" in t and "about 70 Sonnet or 35 Opus" in t
    d = (ROOT / "CUSTOMIZE.md").read_text(encoding="utf-8")
    assert "Using Claude models." in d and "Free lanes are demo-only." in d and MARK in d and "share one balance" in d


if __name__ == "__main__":
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_")]
    failed = 0
    for name, fn in tests:
        try: fn(); print(f"PASS  {name}")
        except Exception as e:
            failed += 1
            print(f"FAIL  {name}: {type(e).__name__}: {e}")
    print(f"\n{len(tests) - failed}/{len(tests)} passed"); sys.exit(1 if failed else 0)
