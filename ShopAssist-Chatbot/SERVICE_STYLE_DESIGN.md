# ShopAssist: Warm Service Design (greeting, tone, cross-selling and upselling)

> **Status: DESIGN APPROVED (the owner answered all ten decisions on 2026-12-12). Greeting and tone (Stage 4.5) BUILT on 2026-12-12; suggestions (Stage 5D) not built: build only on the owner's "go".**
> Where it fits: greeting and tone = **Stage 4.5** (small). Suggestions = **Stage 5D** (medium, after 5A because the limits decide what may be suggested).
> Written to the owner's standing rules: situation first, a council of opposing views, loopholes found, decisions listed with a recommended default.

---

## 1. The request, and the situation it lands in

The owner wants the bot to behave like a courteous human customer-service person:
1. **Welcome the customer by the time of day**, in a pleasant, customary, friendly tone.
2. **Cross-sell and up-sell lightly**, by suggesting items that are really in stock.

What the code does today (read from the repo on 2026-12-12):

| Fact | Where | Why it matters |
|---|---|---|
| The only tone rule is one line: "Friendly, concise, plain language", messages under ~400 characters | `app/agent.py` (SYSTEM_PROMPT, line 28) | There is no greeting logic and no suggestion logic at all |
| Nigeria's time is already defined: `WAT = UTC+1`, no daylight saving | `app/textfmt.py` line 12 | A time-of-day greeting needs no new time-zone code (and no `tzdata` package on Windows) |
| After `get_price_quote` the **system** shows the quote and the prompt tells the model to **add nothing** | `app/tools.py` (get_price_quote), SYSTEM_PROMPT | A suggestion cannot be tacked on after the quote by the model. It must come **before** the quote, or be written by code |
| A chat is "new" only after `SESSION_TTL_HOURS = 24` idle | `app/config.py` line 110, `app/session.py` | A customer who returns in the evening, 6 hours later, would not count as new, so no greeting |
| Order of authority: code answers YES/NO, quotes, branches; the model chooses tools and phrases | `app/agent.py` `_run_agent` | Greeting and suggestions must follow the house rule: **code decides, the model phrases** |
| The webhook never reads the WhatsApp profile name | `app/main.py`, `app/whatsapp.py` | We have no name for the customer unless they give one |
| Products have `name, description, category` only; no "related items" data | `app/db.py` line 76 | Cross-selling needs new data (section 5) |
| Anti-hoarding limits are ON (3 reservations per 24 hours today; share and value caps come in 5A) | Stage 4.2 and design 5A | A suggestion must never push a customer into a limit |

## 2. Council of views

| Voice | What it says | Verdict |
|---|---|---|
| **The customer** | Politeness is expected: skipping a greeting feels cold, but a speech before the answer wastes data and time. Suggestions are welcome when they are relevant and ignorable. They are resented when repeated or when they delay the order. | Greet **once**, in one short line. Suggest **once**, as a question. Never block the order. |
| **The shop owner** | Every extra item is margin. A good counter person always asks "anything else?". But the shop's real value is repeat customers, so pushing does damage. | Allow it, shop-curated, and **show the shop the numbers** (shown, accepted, declined). |
| **The skeptic (loopholes)** | Warmth scripted by a model reads fake. Upselling by a bot looks like a dark pattern. A model that invents "our best seller" or "only 2 left!" is lying. | No invented claims. Only facts from the database. Honest, optional wording. |
| **The engineer** | A greeting that depends on the model obeying a prompt will drift. A suggestion the model picks by itself will hallucinate products or break stock and limit rules. | **Code selects** the greeting and the suggestion; the model only words them. Test the code, review live transcripts for the wording. |
| **The cost watcher** | Pleasantries add a few tokens per message. A suggestion tool adds at most one model call per order (about $0.007 on Sonnet, $0.00035 on Haiku). | Acceptable. Keep it short; measure. |
| **The cultural view** | Nigerian customer-service norms: greet first, "please" and "thank you", respect for elders. But "sir/ma" guessed wrongly, or heavy slang from a bot, lands badly. | Warm and respectful Nigerian English. No gender guessing. Mirror the customer's style; never start slang or Pidgin. |

## 3. Loopholes found (and how the design closes each)

1. **Greeting repeated every message.** Code decides whether this message gets a greeting; the model is told "do not greet again" otherwise.
2. **Wrong time of day.** Always Lagos time (`WAT`), never the server's clock.
3. **"Good night" as an opener.** In English it is a farewell. Late hours use a neutral "Hello", not a time word.
4. **A greeting in the middle of a complaint or an error.** No pleasantry opener when the customer is escalating, cancelling or reporting a problem.
5. **Returning customer not greeted.** A **gap rule**: greet again after a quiet gap (proposed 3 hours), even inside the 24-hour session.
6. **Assuming gender or status ("sir", "ma").** Not used unless the customer used it first.
7. **Using the WhatsApp profile name.** Not used: it can be a business name, an emoji, or someone else's phone. Use a name only if the customer gave one in the chat.
8. **Suggesting something that is out of stock, "Low", or at another branch.** Suggestions come only from the **confirmed branch**, only in the "In stock" band (not "Low: N left").
9. **A suggestion that breaks a limit.** If adding one unit would trigger the share or value caps, it is not suggested.
10. **Invented claims** ("most popular", "20% off", "only 2 left", "limited time"). The model may not say these; the tool result carries only name, real price and stock band.
11. **Pestering.** Max 1 suggestion per message and 2 per order; after "no", "just that" or "nothing else", stop for that order. "No suggestions please" is remembered for the chat.
12. **Upselling a pricier item the customer never asked about.** Upsell only when the customer asked for options or compared; otherwise cross-sell only. Never more than +30% on the item.
13. **Suggesting age-restricted or sensitive goods** (alcohol, tobacco, medicines, baby formula). A per-product `no_suggest` flag plus a category list the owner supplies.
14. **A suggestion that confuses the YES that confirms a quote.** The suggestion happens **before** the quote, in normal conversation, so YES always means "confirm this quote".
15. **The model forgetting or ignoring the greeting instruction.** If live transcripts show it does, the fallback is a code-written greeting line placed in front of the reply (deterministic).

## 4. Design A: Warm greeting and tone (Stage 4.5, small, no database change)

**Greeting by time of day (code):** a small function `greeting_for(now_wat)`:

| Lagos time | Greeting word |
|---|---|
| 05:00 to 11:59 | "Good morning" |
| 12:00 to 16:59 | "Good afternoon" |
| 17:00 to 20:59 | "Good evening" |
| 21:00 to 04:59 | "Hello" (neutral, no time word) |

**When it is used:** on the first message of a conversation, or after a quiet gap (`GREETING_GAP_HOURS`, proposed 3). If the customer opens with their own greeting ("good morning"), the bot returns it in kind. Never twice in a row. Not used when the message is an escalation, cancellation or complaint.

**How it reaches the model:** code adds one short line to the per-turn context that the model already receives (the place where open orders are listed), for example:
*"It is morning in Lagos. This is the customer's first message: begin with 'Good morning' and one short welcome, then answer. Do not greet again."* On other turns the line says *"Do not greet again."*

**Tone guide (added to the system prompt, replacing the one-line rule):**
- Warm, courteous, plain Nigerian English; "please" and "thank you" used naturally; acknowledge before answering.
- Pleasantries are **one short phrase**, not a paragraph (messages stay under ~400 characters).
- No guessing "sir/ma"; no profile name; no slang or Pidgin unless the customer uses it, and then only lightly.
- No emojis unless the customer uses one.
- No pleasantries inside an error, a refusal, a limit message or an escalation: be clear and kind instead.
- Closing: a short thank-you when the customer says thanks or ends the chat.

**Examples (the model words them; these are the target feel):**
- Morning, customer asks for a price: *"Good morning, welcome! Let me check that for you. Which city or area will you pick up in, please?"*
- Evening, plain "hi": *"Good evening, welcome! How can I help you today?"*
- Late night: *"Hello, welcome! What can I help you with?"*
- After the customer thanks us: *"You're most welcome. Have a lovely day!"*

**Optional code-owned closing line** on the order-confirmation message (which is already code-written): *"Thank you for shopping with us."* Deterministic and free.

## 5. Design B: Cross-selling and upselling (Stage 5D, medium)

**Principle: suggest, never push. Code picks; the model asks.**

**Where it happens:** a new tool `suggest_additions(product_ids)` that the model may call **after the basket is clear and before `get_price_quote`**. The model then asks one friendly question ("Would you like to add X, ₦3,200, to go with it?"). If the customer says yes, the model includes it in the basket it quotes. YES to the quote keeps its one meaning.

**Data (small):** a `product_links` table: `(product_id, related_id, kind)` with `kind = goes_with` (shop-curated, up to 3 per product), plus a per-product `no_suggest` flag. For the demo, seed it for the demo catalogue (for example rice goes with cooking oil, tomato paste, seasoning; detergent with softener). The 5B CSV importer later gets a `goes_with` column, so shops fill it themselves. Co-purchase statistics from real orders can replace hand-curated links later, once there is volume.

**Rules enforced by code (the tool returns nothing if any rule fails):**
1. Branch is confirmed; the suggestion comes only from that branch.
2. The customer is buying (a basket exists). Never during track, cancel, amend, complaint or escalation.
3. At most **1 suggestion per message and 2 per order flow**; none after "no", "just that" or "nothing else"; none if the customer said "no suggestions".
4. Not already in the basket and not already declined in this chat.
5. In stock in the **"In stock" band** (not "Low"), and adding one unit does not trigger any limit.
6. Not flagged `no_suggest`.
7. **Cross-sell** is the default. **Upsell** (same category, one price step up, at most +30%) only when the customer asked for options or compared.
8. The tool result carries only: name, price exactly from the database, stock band. The model may not add popularity, discount, scarcity or urgency claims.

**Measuring it (events, hashed phone only):** `suggestion_shown`, `suggestion_accepted` (the item appears in the next quote), `suggestion_declined`. This gives each shop a real acceptance rate and tells us whether the feature earns its place.

## 6. Cost and model choice

- Greeting: about 40 to 60 extra prompt tokens per message. Negligible.
- Suggestions: at most one extra model call per order flow: about **$0.007 on Sonnet 5.5**, **$0.014 on Opus 5.5**, **$0.00035 on Haiku 5.5** (estimate basis 3,000 tokens in and 100 out; prices checked 2026-12-12).
- Warm, natural wording is where larger models help most. Haiku follows instructions well but sounds more clipped. Test the same transcripts on Haiku and Sonnet before settling.

## 7. Staging and verification

| Stage | What | Size | Verification |
|---|---|---|---|
| **4.5** Greeting and tone | `greeting_for()`, per-turn greeting line, gap rule, tone guide in the prompt, optional closing line | Small | Unit tests for every boundary of the table (04:59, 05:00, 11:59, 12:00, 16:59, 17:00, 20:59, 21:00), the gap rule, "do not greet twice", escalation exception; then a live transcript review on Haiku and Sonnet |
| **5D** Suggestions | `product_links` + `no_suggest`, `suggest_additions` tool and rules, events, demo seed | Medium | Unit tests for each of the 8 rules, a no-invented-product check, limit interaction, deliberate-break tests; live transcript review |

5D waits for 5A because rule 5 depends on the limits.

## 8. Decisions (all answered by the owner on 2026-12-12)

**Answers:** 1 approved; 2 yes; 3 yes; 4 yes; 5 yes; 6 yes; 7 yes; 9 yes; 10 recommended order accepted (4.5, then 5A, then 5D; reorder, see `REORDER_DESIGN.md`, is slotted by decision R8). **8: the never-suggest list is decided by each shop owner**, so it becomes a **per-shop setting** (a category list plus the per-product `no_suggest` flag, using the policy cascade global, shop, branch, item). Proposal, still open: ship the demo with a conservative default list (alcohol, tobacco, medicines, baby formula) that a shop can change, because a shop that forgets to set it should not get a bot suggesting alcohol.

The original questions and my recommended defaults:

1. **Greeting windows** as in the table (morning 05:00, afternoon 12:00, evening 17:00, neutral "Hello" from 21:00). *Recommended: approve.*
2. **Greet again after a quiet gap of 3 hours.** *Recommended: yes.*
3. **Tone:** warm Nigerian English; mirror the customer lightly; never start slang or Pidgin. *Recommended: yes.*
4. **No "sir/ma", no WhatsApp profile name**; a name only if the customer gives one. *Recommended: yes.*
5. **Emojis:** none unless the customer uses one. *Recommended: yes.*
6. **Suggestion limits:** 1 per message, 2 per order, stop after "no". *Recommended: yes.*
7. **Upsell band:** +30% at most, only when the customer asks for options. *Recommended: yes.*
8. **Never-suggest list:** which categories (alcohol, tobacco, medicines, baby formula, others)? *Owner to supply.*
9. **Closing line** "Thank you for shopping with us." on order confirmation. *Recommended: yes.*
10. **Build order:** Stage 4.5 first (small), then 5A, then 5D. *Recommended.*

## 9. Honest risks

- **Warmth can read as fake.** Short and sincere beats long and gushing. We will judge it on real transcripts, not on theory.
- **Upselling can cost trust.** The limits above are deliberately tight; the acceptance numbers will tell us if they are too tight or too loose.
- **Model compliance varies.** A smaller model may sometimes skip or repeat a greeting. The code-prefix fallback (loophole 15) exists for that.
- **Hand-curated links take shop effort.** For the pilot we seed them; shops will not fill them in unless it is easy (hence the CSV column in 5B).
- **Not legal or marketing advice.** Promotional wording and sensitive-goods rules differ by shop and regulator; the owner and the shop decide the never-suggest list.
