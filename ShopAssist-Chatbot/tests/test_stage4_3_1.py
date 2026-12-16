"""Stage 4.3.1 verification: fixes found by running Stage 4.3 on the owner's Windows machine.

Evidence
  * test_stage4_3 failed once on his PC: the chat banner crashed with
      UnicodeEncodeError: 'charmap' codec can't encode character '\\u20a6'
    because the Stage 4.3 banner shows the cost in naira, and when output goes to a pipe or a
    file Windows uses cp1252, which has no naira sign. His real console was fine, but the SERVER
    prints the same banner at start-up, so a server whose output is redirected (a log file, a
    service) would have failed to start.
  * his `check_lanes` said "network problem" for Gemini although the model list had just loaded
    (so his internet worked), and hid the provider's own message
  * his Gemini list still showed music, image-editing, robotics and world models as "chat" models
Run:  python tests\\test_stage4_3_1.py      (no network, no keys)

NEEDS
  N1  a naira sign can never crash the program (the exact failure is reproduced first)
  N2  a failed check shows the provider's own words and a fix that fits the facts
  N3  the model filter knows the families seen in the owner's list, and --all shows what was hidden
"""
import io, os, subprocess, sys, tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ["SHOPASSIST_NO_DOTENV"] = "1"   # tests never read your private .env
_TMP = tempfile.mkdtemp()
os.environ["DATABASE_PATH"] = os.path.join(_TMP, "test_shop431.db")
os.environ["LOG_DIR"] = os.path.join(_TMP, "logs")
for k in ("LLM_PRIMARY", "LLM_BACKUP", "LLM_LOCAL", "LLM_PRICE_PRIMARY", "LLM_PRICE_BACKUP", "LLM_PRICE_CEILING", "USD_TO_NGN"):
    os.environ.pop(k, None)
os.environ["ANTHROPIC_API_KEY"] = "test-key-anthropic"
os.environ["GEMINI_API_KEY"] = "test-key-gemini"
os.environ["LLM_PRICE_BACKUP"] = "0,0"        # the Gemini test lane is on the free tier, so the price guard lets it through

import check_lanes                                    # noqa: E402
from app import llm, textfmt                          # noqa: E402

NAIRA_UTF8 = "\u20a6".encode("utf-8")
HAIKU = llm.Lane("primary", "anthropic", "claude-haiku-5-5")
GEM = llm.Lane("backup", "gemini", "gemini-3.1-flash-lite")

# the 34 names the owner's Stage 4.3 check_lanes printed as "chat models" for Gemini
OWNER_GEMINI_34 = [
    "gemini-2.5-flash", "gemini-2.5-flash-lite", "gemini-2.5-pro", "gemini-3-flash-preview", "gemini-3.1-flash-lite",
    "gemini-3.1-flash-lite-preview", "gemini-3.1-pro-preview", "gemini-3.1-pro-preview-customtools", "gemini-3.5-flash",
    "gemini-3.5-flash-lite", "gemini-3.6-flash", "gemini-3.7-flash", "gemini-3.8-flash", "gemini-4-argon", "gemini-4-carbon",
    "gemini-4-hydrogen", "gemini-4-neon", "gemini-decision-1", "gemini-flash-latest", "gemini-flash-lite-latest",
    "gemini-nano-banana-2.1", "gemini-omni-1.1-flash", "gemini-omni-1.2-flash", "gemini-omni-flash-preview", "gemini-pro-latest",
    "gemini-robotics-er-2-preview", "gemini-robotics-er-2-streaming-preview", "gemma-4-26b-a4b-it", "gemma-4-31b-it", "genie-4",
    "lyria-3-clip-preview", "lyria-3-pro-preview", "lyria-3.5", "nano-banana-pro-preview"]
NOW_HIDDEN = {"gemini-nano-banana-2.1", "gemini-robotics-er-2-preview", "gemini-robotics-er-2-streaming-preview", "genie-4",
              "lyria-3-clip-preview", "lyria-3-pro-preview", "lyria-3.5", "nano-banana-pro-preview"}


class Err(Exception):
    def __init__(self, message="", status=None):
        super().__init__(message); self.status_code = status


def child(code, **env):
    """Run python -c in a child whose stdout is a PIPE with the Windows pipe encoding (cp1252)."""
    return subprocess.run([sys.executable, "-c", code], cwd=str(ROOT), capture_output=True, timeout=120,
                          env={**os.environ, "PYTHONIOENCODING": "cp1252", "DATABASE_PATH": os.path.join(_TMP, "c.db"), **env})


# ---------------- N1: a naira sign can never crash the program ----------------
def test_n1_the_failure_is_reproduced_first_a_cp1252_pipe_cannot_print_naira():
    r = child('print("\\u20a6 0.47")')
    assert r.returncode != 0 and b"UnicodeEncodeError" in r.stderr, "the control must crash, or the fix proves nothing"


def test_n1_with_the_helper_a_piped_naira_sign_is_written_as_utf8():
    r = child('from app.textfmt import safe_console; safe_console(); print("\\u20a6 0.47")')
    assert r.returncode == 0 and NAIRA_UTF8 in r.stdout, r.stderr


def test_n1_a_console_keeps_its_encoding_but_can_no_longer_crash():
    class Tty(io.BytesIO):
        def isatty(self): return True
    old = sys.stdout, sys.stderr
    tty = io.TextIOWrapper(Tty(), encoding="cp1252", errors="strict")
    sys.stdout = sys.stderr = tty
    try:
        textfmt.safe_console()
        assert tty.encoding == "cp1252" and tty.errors == "replace"
        tty.write("\u20a6 ok"); tty.flush()
        assert tty.buffer.getvalue() == b"? ok", "unencodable characters become '?', never an exception"
    finally:
        sys.stdout, sys.stderr = old


def test_n1_a_stream_that_cannot_be_reconfigured_is_left_alone():
    old = sys.stdout, sys.stderr
    class Odd:
        def isatty(self): return False
        def write(self, s): return len(s)
        def flush(self): pass
    sys.stdout = sys.stderr = Odd()
    try: textfmt.safe_console()            # must not raise
    finally: sys.stdout, sys.stderr = old


def test_n1_the_chat_banner_survives_a_cp1252_pipe():
    r = subprocess.run([sys.executable, "-m", "chat", "--quiet"], cwd=str(ROOT), input=b"quit\n", capture_output=True, timeout=120,
                       env={**os.environ, "PYTHONIOENCODING": "cp1252", "DATABASE_PATH": os.path.join(_TMP, "chat.db"),
                            "LLM_PRIMARY": "anthropic:claude-haiku-5-5", "LLM_LOCAL": ""})
    assert r.returncode == 0 and b"about $0.00035" in r.stdout and NAIRA_UTF8 in r.stdout, r.stderr.decode("utf-8", "replace")


def test_n1_server_start_up_survives_a_cp1252_pipe():
    r = child("import asyncio; from app import main; asyncio.run(main.startup())",
              LLM_PRIMARY="anthropic:claude-haiku-5-5", LLM_LOCAL="")
    assert r.returncode == 0 and b"about $0.00035" in r.stdout, r.stderr.decode("utf-8", "replace")


def test_n1_every_entry_point_prepares_the_console():
    for name in ("chat.py", "check_lanes.py", "app/main.py"):
        s = (ROOT / name).read_text(encoding="utf-8")
        assert "safe_console()" in s and "import safe_console" in s, f"{name} must call safe_console()"


# ---------------- N2: honest diagnostics ----------------
def test_n2_a_failed_check_shows_the_providers_own_words_on_one_line():
    def boom(lane): raise Err("Error code: 503 -\n {'error': {'message': 'The model is overloaded.   Please try again later.'}}", 503)
    r = check_lanes.check_lane(GEM, boom, lister=lambda l: [])
    assert r["kind"] == "transient" and "\n" not in r["detail"] and "The model is overloaded. Please try again later." in r["detail"]
    buf = []
    check_lanes.run([GEM], boom, lambda l: [], out=buf.append)
    assert any(line.startswith("  Provider said: Error code: 503") for line in buf)


def test_n2_the_providers_words_are_cut_at_300_characters():
    def boom(lane): raise Err("x" * 1000, 503)
    assert len(check_lanes.check_lane(GEM, boom, lambda l: [])["detail"]) == 300


def test_n2_no_provider_line_for_a_missing_key_or_package():
    for exc in (llm.MissingKey("GEMINI_API_KEY is not set"), llm.MissingPackage("run:  pip install langchain-openai")):
        def factory(lane, e=exc): raise e
        buf = []; check_lanes.run([GEM], factory, lambda l: [], out=buf.append)
        assert not any("Provider said" in line for line in buf)


def test_n2_the_temporary_error_explanation_no_longer_blames_the_internet_when_the_list_loaded():
    fix = check_lanes.explain("transient", GEM, Err("overloaded", 529))
    assert "network problem" in fix and "model list loaded" in fix and "your internet works" in fix and "Provider said" in fix
    assert "Check your internet connection" not in fix, "that advice was wrong when the model list had just loaded"


def test_n2_the_local_lane_explanation_is_unchanged():
    assert "Ollama is not answering" in check_lanes.explain("transient", llm.Lane("local", "ollama", "llama3.1:8b"), ConnectionError("x"))


# ---------------- N3: the model filter and --all ----------------
def test_n3_the_families_in_the_owners_list_are_now_hidden():
    got = check_lanes.list_models(GEM, lambda url, headers=None: {"data": [{"id": "models/" + n} for n in OWNER_GEMINI_34]})
    assert set(got.hidden_names) == NOW_HIDDEN and got.hidden == 8
    assert len(got) == 26 and not NOW_HIDDEN & set(got), got
    for keep in ("gemini-3.5-flash", "gemini-3.8-flash", "gemini-4-argon", "gemma-4-31b-it", "gemini-omni-1.1-flash", "gemini-pro-latest"):
        assert keep in got, keep


def test_n3_the_new_words_match_whole_words_only():
    for chat in ("gemini-3.5-flash", "bananas-chat-1", "geniexp-chat"): assert check_lanes.is_chat_model(chat), chat
    for other in ("lyria-3.5", "nano-banana-pro-preview", "gemini-robotics-er-2", "genie-4"): assert not check_lanes.is_chat_model(other), other


def test_n3_all_shows_the_hidden_names_and_the_default_points_to_it():
    ml = check_lanes.ModelList(["gemini-3.5-flash"]); ml.hidden = 2; ml.hidden_names = ["genie-4", "lyria-3.5"]
    class M:
        def invoke(self, text):
            from langchain_core.messages import AIMessage
            return AIMessage(content="OK", usage_metadata={"input_tokens": 3, "output_tokens": 1, "total_tokens": 4})
    plain, full = [], []
    with __import__("contextlib").ExitStack() as st:
        check_lanes.run([HAIKU], lambda l: M(), lambda l: ml, show_models=True, out=plain.append)
        check_lanes.run([HAIKU], lambda l: M(), lambda l: ml, show_models=True, show_all=True, out=full.append)
    assert "Run with --all to see their names." in "\n".join(plain) and "genie-4" not in "\n".join(plain)
    assert "Hidden models (in case the filter is wrong):" in "\n".join(full) and "genie-4, lyria-3.5" in "\n".join(full)


def test_n3_the_command_line_flags_do_what_they_say():
    seen = {}
    old = check_lanes.run
    check_lanes.run = lambda **kw: seen.update(kw) or 0
    try:
        assert check_lanes.main([]) == 0 and seen == {"show_models": False, "show_all": False, "find": "", "max_out": None}
        check_lanes.main(["--models"]); assert seen == {"show_models": True, "show_all": False, "find": "", "max_out": None}
        check_lanes.main(["--all"]); assert seen == {"show_models": True, "show_all": True, "find": "", "max_out": None}, "--all implies the model list too"
    finally:
        check_lanes.run = old


def test_n3_the_flag_is_documented():
    assert "--all" in (ROOT / "CUSTOMIZE.md").read_text(encoding="utf-8")


if __name__ == "__main__":
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_")]
    failed = 0
    for name, fn in tests:
        try: fn(); print(f"PASS  {name}")
        except Exception as e:
            failed += 1
            print(f"FAIL  {name}: {type(e).__name__}: {e}")
    print(f"\n{len(tests) - failed}/{len(tests)} passed"); sys.exit(1 if failed else 0)
