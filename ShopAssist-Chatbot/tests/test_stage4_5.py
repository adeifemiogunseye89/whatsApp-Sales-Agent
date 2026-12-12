"""Stage 4.5 verification: time-of-day greeting, tone guide, thank-you line.

Owner decisions (2026-12-12)
  * greeting by Lagos time: Good morning 05:00-11:59, Good afternoon 12:00-16:59, Good evening 17:00-20:59,
    a neutral "Hello" from 21:00 to 04:59
  * greet on the first message of a chat and again after a quiet gap of 3 hours
  * warm Nigerian English; mirror the customer lightly; never start slang or Pidgin; no "sir/ma"; no WhatsApp
    profile name; no emoji unless the customer uses one
  * closing line "Thank you for shopping with us." on the order confirmation
Run:  python tests\\test_stage4_5.py      (no network, no keys)

NEEDS
  N1  the right greeting word for every boundary of the table, in Lagos time
  N2  the quiet-gap rule decides when a greeting is due
  N3  the per-turn state note tells the model (and is never saved)
  N4  the prompt change is the tone block only: every safety rule is byte-identical
  N5  the order confirmation ends with the thank-you line; cancel and amend texts are untouched
  N6  a whole conversation: greeted once, greeted again after the gap, code-answered turns carry no greeting
  N7  the setting, the template and the guide
"""
import contextlib, hashlib, json, os, subprocess, sys, tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ["SHOPASSIST_NO_DOTENV"] = "1"   # tests never read your private .env
_TMP = tempfile.mkdtemp()
os.environ["DATABASE_PATH"] = os.path.join(_TMP, "test_shop45.db")
os.environ["LOG_DIR"] = os.path.join(_TMP, "logs")
for k in ("LLM_PRIMARY", "LLM_BACKUP", "LLM_LOCAL", "GREETING_GAP_HOURS"):
    os.environ.pop(k, None)

from langchain_core.messages import AIMessage, SystemMessage     # noqa: E402

from app import branches, db, orders, textfmt, tools            # noqa: E402
from app import session as S                                     # noqa: E402

db.init_db()
CLOSING = "Thank you for shopping with us."
# fingerprint of everything in the system prompt from "TOOLS:" onwards, taken from the pushed repo before Stage 4.5
SAFETY_LEN, SAFETY_SHA = 3181, "038dad1286adebf7a40e3b103f869f39926ad60c20b9fac6c2ef03a1d99f493b"


def lagos(h, m=0): return datetime(2026, 12, 12, h, m, tzinfo=textfmt.WAT)


class FakeAgent:
    def __init__(self, replies): self.replies, self.inputs = list(replies), []
    def invoke(self, inp):
        self.inputs.append(inp)
        r = self.replies.pop(0) if len(self.replies) > 1 else self.replies[0]
        return {"messages": list(inp["messages"]) + [AIMessage(content=r)]}


def run_agent_with(fake):
    from app import agent as A
    A.agent = fake
    return A


def state_note(inp):
    notes = [m for m in inp["messages"] if isinstance(m, SystemMessage) and getattr(m, "name", None) == S.STATE_MSG_NAME]
    assert len(notes) == 1, "exactly one state note per model call"
    return notes[0].content


@contextlib.contextmanager
def clock(epoch=None, lag=None, gap=None):
    old = S._now, S.now_wat, S.GREETING_GAP_HOURS
    if epoch is not None: S._now = lambda: epoch
    if lag is not None: S.now_wat = lambda: lag
    if gap is not None: S.GREETING_GAP_HOURS = gap
    try: yield
    finally: S._now, S.now_wat, S.GREETING_GAP_HOURS = old


def call(tool_fn, phone, **args):
    tools.set_context(phone)
    return tool_fn.invoke(args)


def shopper(phone):
    S.clear(phone)
    call(tools.set_pickup_location, phone, place="Lekki")
    branches.confirm_proposal(S.get_session(phone)); S.get_session(phone).take_outbox()
    S.get_session(phone).branch_just_confirmed = False


# ---------------- N1: the greeting table ----------------
TABLE = [(0, 0, "Hello", "late"), (4, 59, "Hello", "late"), (5, 0, "Good morning", "morning"), (11, 59, "Good morning", "morning"),
         (12, 0, "Good afternoon", "afternoon"), (16, 59, "Good afternoon", "afternoon"), (17, 0, "Good evening", "evening"),
         (20, 59, "Good evening", "evening"), (21, 0, "Hello", "late"), (23, 59, "Hello", "late")]


def test_n1_every_boundary_of_the_greeting_table():
    for h, m, word, part in TABLE:
        assert textfmt.greeting_word(lagos(h, m)) == word and textfmt.part_of_day(lagos(h, m)) == part, (h, m)


def test_n1_utc_times_are_converted_to_lagos_time():
    utc = lambda h, m: datetime(2026, 12, 12, h, m, tzinfo=timezone.utc)
    assert textfmt.greeting_word(utc(23, 30)) == "Hello"            # 00:30 in Lagos
    assert textfmt.greeting_word(utc(4, 30)) == "Good morning"      # 05:30 in Lagos
    assert textfmt.greeting_word(utc(10, 59)) == "Good morning"     # 11:59 in Lagos
    assert textfmt.greeting_word(utc(11, 0)) == "Good afternoon"    # 12:00 in Lagos
    assert textfmt.greeting_word(utc(20, 0)) == "Hello"             # 21:00 in Lagos


def test_n1_a_time_without_a_zone_is_taken_as_lagos_time():
    assert textfmt.greeting_word(datetime(2026, 12, 12, 9, 0)) == "Good morning"


def test_n1_night_never_opens_with_good_night():
    assert "Good night" not in {textfmt.greeting_word(lagos(h)) for h in range(24)}


def test_n1_now_wat_is_the_current_lagos_time():
    n = textfmt.now_wat()
    assert n.utcoffset() == timedelta(hours=1) and abs(n - datetime.now(timezone.utc)) < timedelta(seconds=5)


# ---------------- N2: the quiet-gap rule ----------------
def fresh_chat(phone, at=1000.0):
    S.clear(phone)
    with clock(epoch=at):
        s = S.get_session(phone)
        S.append_message(s, "user", "hi"); s.save()
    return s


def test_n2_a_new_chat_greets():
    S.clear("2348000004501")
    assert S.get_session("2348000004501").greeting_due() is True


def test_n2_a_message_inside_the_gap_does_not():
    s = fresh_chat("2348000004502")
    with clock(epoch=1000.0 + 60): assert s.greeting_due() is False


def test_n2_exactly_at_the_gap_greets_and_one_second_before_does_not():
    s = fresh_chat("2348000004503")
    with clock(epoch=1000.0 + 3 * 3600 - 1): assert s.greeting_due() is False
    with clock(epoch=1000.0 + 3 * 3600): assert s.greeting_due() is True


def test_n2_the_gap_is_configurable_and_accepts_decimals():
    s = fresh_chat("2348000004504")
    with clock(epoch=1000.0 + 30, gap=0.01): assert s.greeting_due() is False      # 0.01 hour = 36 seconds
    with clock(epoch=1000.0 + 40, gap=0.01): assert s.greeting_due() is True


def test_n2_after_a_reset_a_greeting_is_due_again():
    s = fresh_chat("2348000004505")
    with clock(epoch=1000.0 + 60): assert s.greeting_due() is False
    S.clear("2348000004505")
    assert S.get_session("2348000004505").greeting_due() is True


# ---------------- N3: the state note ----------------
def test_n3_the_state_note_carries_the_word_for_the_time():
    s = S.get_session("2348000004511"); s.greet_now = True
    for h, m, word, part in TABLE:
        with clock(lag=lagos(h, m)):
            note = s.state_message().content
        assert f"It is {part} in Lagos." in note and f'Begin with "{word}"' in note and "Do not greet again in later messages." in note, (h, m)


def test_n3_without_a_due_greeting_the_note_says_do_not_greet_again():
    s = S.get_session("2348000004512"); s.greet_now = False
    note = s.state_message().content
    assert "GREETING: Do not greet again." in note and "Begin with" not in note


def test_n3_the_flag_is_never_saved():
    p = "2348000004513"; S.clear(p)
    s = S.get_session(p); s.greet_now = True; s.save()
    assert "greet_now" not in json.loads(s.to_json())
    S._cache.pop(p, None)
    assert S.get_session(p).greet_now is False


# ---------------- N4: the prompt ----------------
def prompt():
    from app import agent as A
    return A.SYSTEM_PROMPT


def test_n4_every_safety_rule_is_byte_identical():
    seg = prompt().split("TOOLS:")[1]
    assert (len(seg), hashlib.sha256(seg.encode("utf-8")).hexdigest()) == (SAFETY_LEN, SAFETY_SHA), \
        "the TOOLS, LOCATION, BRANCH, ORDERS and STRICT RULES text changed: Stage 4.5 may only change the tone block"


def test_n4_each_approved_tone_rule_is_present():
    p = prompt()
    for phrase in ("Warm, courteous, plain Nigerian English", '"please" and "thank you"', "ONE short phrase, never a paragraph",
                   "Greet ONLY when the system state tells you to", "return the greeting in kind", "Never greet twice in a row",
                   'never say "sir" or "ma" unless the customer used it first', "Never use a name unless the customer told you",
                   "Never start slang or Pidgin", "No emojis unless the customer used one; then at most one",
                   "No pleasantries inside an error, a limit message, a refusal or a complaint", "Have a lovely day",
                   "Use WhatsApp formatting: *bold* for prices, totals and pickup codes.", "under ~400 characters"):
        assert phrase in p, phrase


def test_n4_the_old_tone_line_is_gone_and_the_block_comes_first_and_once():
    p = prompt()
    assert "Friendly, concise, plain language" not in p
    assert p.count("TONE & FORMAT:") == 1 and p.index("TONE & FORMAT:") < p.index("TOOLS:")


# ---------------- N5: the confirmation ----------------
ORDER = {"order_id": "SA-1234", "pickup_code": "4821", "items_json": json.dumps([{"quantity": 2, "name": "Peak Milk Tin", "product_id": "P-1", "unit_price_kobo": 205000}]),
         "total_kobo": 410000, "expires_at": "2026-12-12 15:00:00", "branch_name": "Lekki", "status": "RESERVED"}
BRANCH = {"name": "Lekki", "address": "12 Admiralty Way, Lekki"}


def test_n5_the_receipt_ends_with_the_closing_line_and_keeps_every_other_line():
    lines = orders.receipt_text(BRANCH, ORDER).split("\n")
    assert lines[-1] == CLOSING
    assert lines[:3] == ["*Order reserved at Lekki*", "Order ID: *SA-1234*", "Pickup code: *4821*"]
    assert lines[3] == "2 × Peak Milk Tin" and lines[4].startswith("Total to pay at pickup: *") and lines[5] == "Pickup: 12 Admiralty Way, Lekki"
    assert lines[6].startswith("Held until ") and lines[6].endswith("Show your pickup code at the counter.") and len(lines) == 8


def test_n5_cancel_and_amend_messages_are_unchanged():
    for text in (orders.cancelled_text(ORDER), orders.amended_text(ORDER)):
        assert CLOSING not in text


def test_n5_a_real_confirmation_after_yes_ends_with_the_thank_you():
    p = "2348000004551"; shopper(p)
    call(tools.get_price_quote, p, items=[tools.CartItem(product_id="P-2001", quantity=1)])
    assert orders.confirm_pending(S.get_session(p)).split("\n")[-1] == CLOSING


# ---------------- N6: a whole conversation ----------------
def test_n6_the_first_message_is_greeted_once_with_the_right_word():
    p = "2348000004561"; S.clear(p); fake = FakeAgent(["Good morning, welcome! Which city or area will you pick up in, please?"])
    A = run_agent_with(fake)
    with clock(epoch=5000.0, lag=lagos(9, 14)):
        A.run_agent(p, "how much is rice?")
        A.run_agent(p, "and oil?")
    first, second = state_note(fake.inputs[0]), state_note(fake.inputs[1])
    assert "It is morning in Lagos." in first and 'Begin with "Good morning"' in first
    assert "GREETING: Do not greet again." in second and "Begin with" not in second


def test_n6_after_the_quiet_gap_the_customer_is_greeted_again_with_the_new_time_of_day():
    p = "2348000004562"; S.clear(p); fake = FakeAgent(["Hello!"]); A = run_agent_with(fake)
    with clock(epoch=5000.0, lag=lagos(9, 14)): A.run_agent(p, "hi")
    with clock(epoch=5000.0 + 4 * 3600, lag=lagos(13, 20)): A.run_agent(p, "hi again")
    note = state_note(fake.inputs[1])
    assert "It is afternoon in Lagos." in note and 'Begin with "Good afternoon"' in note


def test_n6_a_customer_inside_the_gap_is_not_greeted_again():
    p = "2348000004563"; S.clear(p); fake = FakeAgent(["Hello!"]); A = run_agent_with(fake)
    with clock(epoch=5000.0, lag=lagos(9, 14)): A.run_agent(p, "hi")
    with clock(epoch=5000.0 + 2 * 3600, lag=lagos(11, 14)): A.run_agent(p, "hi again")
    assert "Do not greet again." in state_note(fake.inputs[1])


def test_n6_a_code_answered_yes_involves_no_model_and_ends_with_the_thank_you():
    p = "2348000004564"; shopper(p); fake = FakeAgent(["should not be used"]); A = run_agent_with(fake)
    call(tools.get_price_quote, p, items=[tools.CartItem(product_id="P-2001", quantity=1)])
    reply = A.run_agent(p, "yes")
    assert fake.inputs == [] and reply.split("\n")[-1] == CLOSING


def test_n6_the_state_note_is_still_never_stored_in_the_history():
    p = "2348000004565"; S.clear(p); A = run_agent_with(FakeAgent(["Hello!"]))
    with clock(epoch=5000.0, lag=lagos(9, 14)): A.run_agent(p, "hi")
    assert not [m for m in S.get_session(p).messages if getattr(m, "name", None) == S.STATE_MSG_NAME]


# ---------------- N7: setting, template, guide ----------------
def test_n7_the_default_gap_is_three_hours():
    from app import config
    assert config.GREETING_GAP_HOURS == 3.0


def test_n7_the_gap_setting_accepts_decimals_from_the_env_file():
    out = subprocess.run([sys.executable, "-c", "from app import config; print(config.GREETING_GAP_HOURS)"], cwd=str(ROOT),
                         capture_output=True, text=True, timeout=60, env={**os.environ, "GREETING_GAP_HOURS": "0.01"})
    assert out.returncode == 0 and out.stdout.strip() == "0.01", out.stderr


def test_n7_a_typo_in_the_gap_setting_is_explained():
    out = subprocess.run([sys.executable, "-c", "import app.config"], cwd=str(ROOT), capture_output=True, text=True, timeout=60,
                         env={**os.environ, "GREETING_GAP_HOURS": "three"})
    assert out.returncode != 0 and "GREETING_GAP_HOURS" in out.stderr + out.stdout and "Traceback" not in out.stderr, out.stderr


def test_n7_the_template_and_the_guide_describe_the_greeting():
    assert "GREETING_GAP_HOURS=3" in (ROOT / ".env.example").read_text(encoding="utf-8")
    d = (ROOT / "CUSTOMIZE.md").read_text(encoding="utf-8")
    assert "GREETING_GAP_HOURS" in d and "Greeting and tone (Stage 4.5)" in d and "Good evening" in d and CLOSING in d


if __name__ == "__main__":
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_")]
    failed = 0
    for name, fn in tests:
        try: fn(); print(f"PASS  {name}")
        except Exception as e:
            failed += 1
            print(f"FAIL  {name}: {type(e).__name__}: {e}")
    print(f"\n{len(tests) - failed}/{len(tests)} passed"); sys.exit(1 if failed else 0)
