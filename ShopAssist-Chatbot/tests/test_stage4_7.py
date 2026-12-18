"""Stage 4.7 verification: what the owner's live tests showed (2026-12-16 and 2026-12-17).

Evidence
  * flash-lite failed 5 of 18 tool turns with "502 Provider returned an empty response"; every retry on the same
    model failed too (5 of 5), so each failed turn cost about 5 extra seconds before the backup answered
  * after he swapped his lanes, the banner showed the OLD prices on the NEW models: LLM_PRICE_<SLOT> belongs to a
    slot, not to a model, and a leftover value beat the truth. Even with every line commented out in .env the old
    values stayed, because a variable in the PowerShell session or in Windows beats the .env file
  * one reply stated stock with no tool call, and nothing on screen showed what the tools had returned
Owner decision (2026-12-17): "take the B": on an OpenRouter lane OpenRouter's list wins over a price line.
Run:  python tests\\test_stage4_7.py      (no network, no keys)

NEEDS
  N1  rule B: OpenRouter's price wins, a disagreeing price line is IGNORED and the banner says so and says where it is set
  N2  an empty-response error moves to the next lane at once; other temporary errors are still retried once
  N3  `chat --trace`: tool calls and results are shown on screen only, never saved, never logged
  N4  `check_lanes --where`: where each setting comes from, other .env files, no key values
  N5  the owner's swapped-lane situation, end to end
  N6  settings and docs
"""
import contextlib, io, json, os, subprocess, sys, tempfile, time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ["SHOPASSIST_NO_DOTENV"] = "1"   # tests never read your private .env
_TMP = tempfile.mkdtemp()
os.environ["DATABASE_PATH"] = os.path.join(_TMP, "test_shop47.db")
os.environ["LOG_DIR"] = os.path.join(_TMP, "logs")
for k in ("LLM_PRIMARY", "LLM_BACKUP", "LLM_PRICE_PRIMARY", "LLM_PRICE_BACKUP", "LLM_PRICE_CEILING", "OPENROUTER_CATALOG"):
    os.environ.pop(k, None)
os.environ["LLM_LOCAL"] = ""
os.environ["OPENROUTER_API_KEY"] = "sk-or-v1-SECRET-VALUE-123"
os.environ["ANTHROPIC_API_KEY"] = "test-key-anthropic"

from langchain_core.messages import AIMessage, SystemMessage, ToolMessage    # noqa: E402

import chat, check_lanes                                                       # noqa: E402
from app import budget, config, db, llm, openrouter_catalog as cat             # noqa: E402
from app import agent as A, session as S                                       # noqa: E402

db.init_db()
MODELS = {   # the real prices from the owner's own Find-OR output
    "anthropic/claude-haiku-5.5": {"in": 0.1, "out": 0.5, "ctx": 1000000, "tools": True},
    "google/gemini-2.5-flash-lite": {"in": 0.05, "out": 0.2, "ctx": 1049000, "tools": True},
    "anthropic/claude-opus-5.5": {"in": 4.0, "out": 20.0, "ctx": 1000000, "tools": True},
}
HAIKU_P = llm.Lane("primary", "openrouter", "anthropic/claude-haiku-5.5")
LITE_B = llm.Lane("backup", "openrouter", "google/gemini-2.5-flash-lite")
OPUS_P = llm.Lane("primary", "openrouter", "anthropic/claude-opus-5.5")
DIRECT = llm.Lane("primary", "anthropic", "claude-sonnet-5-5")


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
def listed(models=MODELS):
    cat.reset(); cat.install(models)
    try: yield
    finally: cat.reset()


class Err(Exception):
    def __init__(self, message="", status=None):
        super().__init__(message); self.status_code = status


# ================= N1: rule B =================
def test_n1_openrouters_price_wins_and_the_ignored_line_is_named_with_where_it_is_set():
    with listed(), env(LLM_PRICE_PRIMARY="0.30,2.50"):
        assert budget.price_for(HAIKU_P) == (0.1, 0.5, False) and budget.price_source(HAIKU_P) == "openrouter"
        note = budget.price_override_note(HAIKU_P)
        assert "your LLM_PRICE_PRIMARY (0.30,2.50) is IGNORED" in note and "OpenRouter's list says $0.1/$0.5" in note
        assert "Remove that line" in note and "the process environment (a PowerShell session or Windows variable), NOT your .env file" in note


def test_n1_a_line_that_agrees_with_openrouter_gets_no_note_but_one_that_differs_does():
    with listed():
        for same in ("0.10,0.50", "0.1005,0.5", "0.1,0.4951"):
            with env(LLM_PRICE_PRIMARY=same): assert budget.price_override_note(HAIKU_P) is None, same
        for differs in ("0.12,0.5", "0.1,0.6", "0.3,2.5"):
            with env(LLM_PRICE_PRIMARY=differs): assert budget.price_override_note(HAIKU_P), differs


def test_n1_a_malformed_line_is_ignored_with_a_note_and_never_blocks_the_lane():
    with listed(), env(LLM_PRICE_PRIMARY="cheap"):
        assert budget.price_problem(HAIKU_P) is None and "IGNORED" in budget.price_override_note(HAIKU_P)


def test_n1_the_banner_says_it_on_the_lane_line():
    with listed(), env(LLM_PRICE_PRIMARY="0.30,2.50"):
        line = llm.LaneRouter(prompt="p", tools=[], lanes=[HAIKU_P], graph_builder=lambda l: None).describe()[0]
        assert "$0.1/$0.5 per M tokens (price from OpenRouter) [NOTE: your LLM_PRICE_PRIMARY (0.30,2.50) is IGNORED" in line, line


def test_n1_the_price_line_is_the_fallback_when_openrouter_does_not_list_the_model():
    unlisted = llm.Lane("primary", "openrouter", "some/unlisted-model")
    with listed(), env(LLM_PRICE_PRIMARY="2,10"):
        assert budget.price_for(unlisted) == (2.0, 10.0, False) and budget.price_override_note(unlisted) is None
    with listed({}), env(LLM_PRICE_PRIMARY="2,10"):        # no list at all
        assert budget.price_for(HAIKU_P) == (2.0, 10.0, False) and budget.price_source(HAIKU_P) == "env"


def test_n1_other_providers_keep_the_old_rule():
    with listed(), env(LLM_PRICE_PRIMARY="1,5"):
        assert budget.price_for(DIRECT) == (1.0, 5.0, False) and budget.price_source(DIRECT) == "env" and budget.price_override_note(DIRECT) is None


def test_n1_a_too_low_stale_line_can_no_longer_hide_an_expensive_model_from_the_price_guard():
    with listed(), env(LLM_PRICE_PRIMARY="0.1,0.5"):        # says cheap; OpenRouter says Opus is $4/$20
        why = budget.price_problem(OPUS_P)
        assert why and "$4 in / $20 out" in why and "above your ceiling" in why


def test_n1_the_cost_the_bot_counts_uses_the_true_price():
    with listed(), env(LLM_PRICE_PRIMARY="0.30,2.50"):
        assert budget.cost_micro(HAIKU_P, 3000, 100) == 350         # 3000 x 0.10 + 100 x 0.50 = 350 micro-dollars


def test_n1_check_lanes_prints_the_note_under_the_lane():
    class M:
        def invoke(self, text): return AIMessage(content="OK", usage_metadata={"input_tokens": 8, "output_tokens": 1, "total_tokens": 9})
    buf = []
    with listed(), env(LLM_PRICE_PRIMARY="0.30,2.50"):
        check_lanes.run([HAIKU_P], lambda l: M(), lambda l: [], out=buf.append)
    assert any(l.startswith("  NOTE: your LLM_PRICE_PRIMARY (0.30,2.50) is IGNORED") for l in buf)


# ================= N2: fail fast =================
class Boom:
    def __init__(self, exc): self.exc, self.calls = exc, 0
    def invoke(self, inp, config=None): self.calls += 1; raise self.exc


class Fine:
    def __init__(self): self.calls = 0
    def invoke(self, inp, config=None):
        self.calls += 1
        return {"messages": list(inp["messages"]) + [AIMessage(content="ok", usage_metadata={"input_tokens": 10, "output_tokens": 2, "total_tokens": 12})]}


def two_lane_router(primary, backup, sleeps):
    return llm.LaneRouter(prompt="p", tools=[], lanes=[HAIKU_P, LITE_B], graph_builder=lambda l: primary if l.slot == "primary" else backup,
                          clock=lambda: 1000.0, sleep=sleeps.append)


def test_n2_the_empty_response_error_is_recognised():
    assert llm.fail_fast(Err("Error code: 502 - Provider returned an empty response", 502))
    assert llm.fail_fast(Err("PROVIDER RETURNED AN EMPTY RESPONSE"))
    for other in ("Error code: 503 - overloaded", "Connection error.", "Request timed out.", "Error code: 502 - Bad gateway"):
        assert not llm.fail_fast(Err(other, 502)), other


def test_n2_an_empty_response_goes_straight_to_the_backup_with_no_second_try_and_no_wait():
    with listed(), env(LLM_PRICE_PRIMARY=None, LLM_PRICE_BACKUP=None):
        sleeps, first, second = [], Boom(Err("Error code: 502 - Provider returned an empty response", 502)), Fine()
        r = two_lane_router(first, second, sleeps)
        r.invoke({"messages": []})
        assert first.calls == 1 and second.calls == 1 and sleeps == []
        assert r._tl.errors == [(HAIKU_P.label, "transient")], "one failed attempt is recorded, not two"


def test_n2_any_other_temporary_error_is_still_retried_once_on_the_same_model():
    with listed(), env(LLM_PRICE_PRIMARY=None, LLM_PRICE_BACKUP=None):
        sleeps, first, second = [], Boom(Err("Error code: 503 - The model is overloaded", 503)), Fine()
        r = two_lane_router(first, second, sleeps)
        r.invoke({"messages": []})
        assert first.calls == 2 and second.calls == 1 and sleeps == [0.5]


def test_n2_no_half_second_wait_is_spent_after_the_last_attempt_on_a_lane():
    with listed(), env(LLM_PRICE_PRIMARY=None, LLM_PRICE_BACKUP=None):
        sleeps, first, second = [], Boom(Err("Error code: 503 - The model is overloaded", 503)), Fine()
        two_lane_router(first, second, sleeps).invoke({"messages": []})
        assert sleeps == [0.5], "one wait between the two attempts, none before moving on to the next lane"


def test_n2_a_retry_can_still_recover_a_normal_temporary_error():
    class Flaky(Fine):
        def invoke(self, inp, config=None):
            if self.calls == 0:
                self.calls += 1
                raise ConnectionError("Connection error.")
            return Fine.invoke(self, inp, config)           # (Fine counts this second call itself)
    with listed(), env(LLM_PRICE_PRIMARY=None, LLM_PRICE_BACKUP=None):
        first, second = Flaky(), Fine()
        two_lane_router(first, second, []).invoke({"messages": []})
        assert first.calls == 2 and second.calls == 0


# ================= N3: --trace =================
SEARCH = AIMessage(content="", tool_calls=[{"name": "search_products", "args": {"query": "rice", "note": "₦"}, "id": "t1"}])
RESULT = ToolMessage(content="Jasmine   Rice 5kg\n  ₦13,900 (5 in stock)", tool_call_id="t1", name="search_products")


class Scripted:
    def __init__(self, new): self.new = new
    def invoke(self, inp): return {"messages": list(inp["messages"]) + list(self.new)}


def test_n3_trace_lines_show_calls_and_results_short_and_on_one_line():
    lines = A.trace_lines([SEARCH, RESULT, AIMessage(content="We have rice.")])
    assert lines[0] == '-> search_products({"query": "rice", "note": "₦"})'
    assert lines[1] == "<- search_products: Jasmine Rice 5kg ₦13,900 (5 in stock)"
    assert len(lines) == 2
    long = A.trace_lines([ToolMessage(content="x" * 1000, tool_call_id="t", name="big")])[0]
    assert long.endswith("...") and len(long) == len("<- big: ") + 300 + 3


def test_n3_a_real_turn_records_the_state_note_and_the_tool_traffic():
    p = "2348000004701"; S.clear(p); A.agent = Scripted([SEARCH, RESULT, AIMessage(content="We have Jasmine Rice 5kg at ₦13,900.")])
    A.run_agent(p, "price of rice?")
    tr = S.get_session(p).last_trace
    assert tr[0].startswith("state note given to the model: ") and "GREETING:" in tr[0]
    assert any(l.startswith("-> search_products(") for l in tr) and any(l.startswith("<- search_products: Jasmine Rice") for l in tr)


def shopper(phone):
    """A customer with a confirmed branch (the same set-up the Stage 4.5 tests use)."""
    from app import branches, tools
    S.clear(phone)
    tools.set_context(phone)
    tools.set_pickup_location.invoke({"place": "Lekki"})
    branches.confirm_proposal(S.get_session(phone)); S.get_session(phone).take_outbox()
    S.get_session(phone).branch_just_confirmed = False


def test_n3_a_code_answered_turn_shows_no_stale_trace_from_the_turn_before():
    from app import tools
    p = "2348000004702"; shopper(p)
    A.agent = Scripted([SEARCH, RESULT, AIMessage(content="We have Jasmine Rice 5kg at ₦13,900.")])
    A.run_agent(p, "price of rice?")
    assert any("search_products" in l for l in S.get_session(p).last_trace), "the model turn is traced"
    tools.set_context(p)
    tools.get_price_quote.invoke({"items": [tools.CartItem(product_id="P-2001", quantity=1)]})
    A.agent = Scripted([AIMessage(content="should not be used")])
    reply = A.run_agent(p, "yes")                       # answered by code: no model call at all
    assert "Order reserved" in reply and S.get_session(p).last_trace == [], "the earlier turn's tool traffic must not linger"


def test_n3_the_trace_is_never_saved_and_never_written_to_the_log():
    p = "2348000004703"; S.clear(p); A.agent = Scripted([SEARCH, RESULT, AIMessage(content="We have Jasmine Rice 5kg at ₦13,900.")])
    A.run_agent(p, "price of rice?")
    s = S.get_session(p)
    assert s.last_trace and "last_trace" not in json.loads(s.to_json())
    S._cache.pop(p, None)
    assert S.get_session(p).last_trace == []
    log = (Path(os.environ["LOG_DIR"]) / "turns.jsonl").read_text(encoding="utf-8").strip().split("\n")[-1]
    assert "Jasmine" not in log and "state note" not in log and "13,900" not in log, "the permanent log holds counts and names only"


def run_chat_with(replies, *, trace):
    """Drive chat.main() with typed lines and a stand-in for the agent, and return what it printed."""
    typed = iter(["hello", "quit"])
    def fake_run(phone, text):
        S.get_session(phone).last_trace = replies
        return "a reply"
    old = (chat.run_agent, chat.TRACE, chat.QUIET, __builtins__["input"] if isinstance(__builtins__, dict) else __builtins__.input)
    chat.run_agent, chat.TRACE, chat.QUIET = fake_run, trace, True
    import builtins
    builtins.input = lambda prompt="": next(typed)
    buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(buf): chat.main()
    finally:
        chat.run_agent, chat.TRACE, chat.QUIET = old[0], old[1], old[2]
        builtins.input = old[3]
    return buf.getvalue()


def test_n3_chat_prints_the_trace_only_when_asked():
    on = run_chat_with(["-> search_products({})", "<- search_products: ok"], trace=True)
    assert "Bot: a reply" in on and "      [trace] -> search_products({})" in on and "      [trace] <- search_products: ok" in on
    assert "[trace]" not in run_chat_with(["-> x({})"], trace=False)
    assert "(no model call this turn: the reply was written by code)" in run_chat_with([], trace=True)


def test_n3_the_flag_is_read_from_the_command_line():
    assert 'TRACE = "--trace" in sys.argv' in (ROOT / "chat.py").read_text(encoding="utf-8")


# ================= N4: --where =================
def test_n4_origin_names_the_source_of_each_value():
    old = (config.ENV_FILE, dict(config.ENV_FILE_VALUES))
    try:
        config.ENV_FILE = Path("C:/proj/.env"); config.ENV_FILE_VALUES.clear()
        config.ENV_FILE_VALUES.update({"ZZ_SAME": "a", "ZZ_DIFF": "file-value"})
        with env(ZZ_SAME="a", ZZ_DIFF="session-value", ZZ_ONLY_ENV="x", ZZ_NONE=None):
            assert config.origin("ZZ_NONE") == "not set (the built-in default is used)"
            assert config.origin("ZZ_SAME").startswith("the .env file (") and "proj" in config.origin("ZZ_SAME")
            assert "OVERRIDES the different value in your .env file" in config.origin("ZZ_DIFF")
            assert "NOT your .env file" in config.origin("ZZ_ONLY_ENV")
    finally:
        config.ENV_FILE = old[0]; config.ENV_FILE_VALUES.clear(); config.ENV_FILE_VALUES.update(old[1])


def test_n4_the_loader_records_the_file_skips_commented_lines_and_still_lets_the_environment_win():
    f = Path(tempfile.mkdtemp(dir=_TMP)) / ".env"
    f.write_text("#ZZ_COMMENTED=1,2\nZZ_LOADED=hello\nZZ_KEEP=from-file\n  ZZ_SPACED = padded  \n", encoding="utf-8")
    old = (config.ENV_FILE, dict(config.ENV_FILE_VALUES), os.environ.pop("SHOPASSIST_NO_DOTENV"))
    try:
        with env(ZZ_KEEP="from-session", ZZ_LOADED=None, ZZ_COMMENTED=None, ZZ_SPACED=None):
            config._load_dotenv(f)
            assert config.ENV_FILE == f and "ZZ_COMMENTED" not in config.ENV_FILE_VALUES and "ZZ_COMMENTED" not in os.environ
            assert os.environ["ZZ_LOADED"] == "hello" and os.environ["ZZ_SPACED"] == "padded"
            assert os.environ["ZZ_KEEP"] == "from-session", "a real environment variable still wins"
            assert "OVERRIDES" in config.origin("ZZ_KEEP") and str(f) in config.origin("ZZ_LOADED")
    finally:
        os.environ["SHOPASSIST_NO_DOTENV"] = old[2]; config.ENV_FILE = old[0]; config.ENV_FILE_VALUES.clear(); config.ENV_FILE_VALUES.update(old[1])
        for k in ("ZZ_LOADED", "ZZ_SPACED"): os.environ.pop(k, None)


def test_n4_the_report_shows_sources_hides_keys_and_says_how_to_remove_a_session_variable():
    with env(LLM_PRICE_PRIMARY="0.30,2.50", LLM_PRIMARY="openrouter:anthropic/claude-haiku-5.5"):
        text = "\n".join(config.env_report())
    assert "LLM_PRICE_PRIMARY" in text and "0.30,2.50" in text and "the process environment" in text
    assert "OPENROUTER_API_KEY" in text and "set (value hidden)" in text and "SECRET-VALUE-123" not in text
    assert "Remove-Item Env:NAME" in text


def test_n4_the_report_warns_about_other_env_files_and_a_missing_one():
    base = Path(tempfile.mkdtemp(dir=_TMP)); (base / "proj" / "app").mkdir(parents=True)
    (base / "proj" / "app" / ".env").write_text("X=1"); (base / ".env").write_text("X=2")
    old_file, old_env = config.__file__, config.ENV_FILE
    try:
        config.__file__ = str(base / "proj" / "app" / "config.py"); config.ENV_FILE = None
        with env(SHOPASSIST_NO_DOTENV=None):
            text = "\n".join(config.env_report())
        assert "Settings file: NOT FOUND" in text and str(base / "proj" / ".env") in text
        assert f"Another .env exists but is NOT read by the bot: {base / 'proj' / 'app' / '.env'}" in text
        assert f"Another .env exists but is NOT read by the bot: {base / '.env'}" in text
    finally:
        config.__file__, config.ENV_FILE = old_file, old_env


def test_n4_where_runs_from_the_command_line_and_exits_cleanly():
    out = subprocess.run([sys.executable, "-m", "check_lanes", "--where"], cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8",
                         errors="replace", timeout=90, env={**os.environ, "LLM_PRICE_PRIMARY": "0.30,2.50", "DATABASE_PATH": os.path.join(_TMP, "w.db")})
    assert out.returncode == 0 and "Traceback" not in out.stderr, out.stderr
    assert "LLM_PRICE_PRIMARY" in out.stdout and "the process environment" in out.stdout and "SECRET-VALUE-123" not in out.stdout


# ================= N5: the owner's swapped lanes, end to end =================
def test_n5_the_swap_that_misled_the_owner_now_shows_the_truth_and_says_why():
    p = Path(tempfile.mkdtemp(dir=_TMP)); (p / "openrouter_models.json").write_text(json.dumps({"fetched_at": time.time(), "models": MODELS}), encoding="utf-8")
    r = subprocess.run([sys.executable, "-m", "chat", "--quiet"], cwd=str(ROOT), input=b"quit\n", capture_output=True, timeout=120,
                       env={**os.environ, "PYTHONIOENCODING": "cp1252", "LOG_DIR": str(p), "DATABASE_PATH": os.path.join(_TMP, "e2e.db"),
                            "LLM_PRIMARY": "openrouter:anthropic/claude-haiku-5.5", "LLM_BACKUP": "openrouter:google/gemini-2.5-flash-lite",
                            "LLM_PRICE_PRIMARY": "0.30,2.50", "LLM_PRICE_BACKUP": "0.10,0.50"})        # the stale slot prices
    out = r.stdout.decode("utf-8", "replace")
    assert r.returncode == 0, r.stderr.decode("utf-8", "replace")
    assert "primary:openrouter:anthropic/claude-haiku-5.5: ready, $0.1/$0.5 per M tokens (price from OpenRouter) [NOTE: your LLM_PRICE_PRIMARY (0.30,2.50) is IGNORED" in out
    assert "backup:openrouter:google/gemini-2.5-flash-lite: ready, $0.05/$0.2 per M tokens (price from OpenRouter) [NOTE: your LLM_PRICE_BACKUP (0.10,0.50) is IGNORED" in out
    assert "about $0.00035" in out and "about $0.00035 (₦0.47)" in out.replace("N0.47", "₦0.47")


# ================= N6: docs =================
def test_n6_the_template_and_the_guide_describe_rule_b_trace_and_where():
    t = (ROOT / ".env.example").read_text(encoding="utf-8")
    assert "OpenRouter's list WINS over such a line" in t and "did you mean" in t
    d = (ROOT / "CUSTOMIZE.md").read_text(encoding="utf-8")
    assert "OpenRouter's list wins" in d and "--trace" in d and "--where" in d and "never saved, never logged" in d and "no longer retried on the same model" in d


if __name__ == "__main__":
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_")]
    failed = 0
    for name, fn in tests:
        try: fn(); print(f"PASS  {name}")
        except Exception as e:
            failed += 1
            print(f"FAIL  {name}: {type(e).__name__}: {e}")
    print(f"\n{len(tests) - failed}/{len(tests)} passed"); sys.exit(1 if failed else 0)
