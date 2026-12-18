# Using OpenRouter for the primary and backup brain

> Verified on 2026-12-12 against the real code (Stages 4.3 to 4.5) with a fake key, and against OpenRouter's own pages. No code change is needed.

## 0. Since Stage 4.6: you no longer type prices or guess model names

At start-up the bot reads OpenRouter's own public model list (only when an OpenRouter lane is configured), saves a copy for 24 hours, and then:

- **fills in the real price** of each OpenRouter model, so you **do not need** the `LLM_PRICE_PRIMARY` and `LLM_PRICE_BACKUP` lines: on an OpenRouter lane **OpenRouter's list wins** over them (Stage 4.7, rule B), a leftover line is ignored, and the banner says so;
- **blocks a model name that does not exist**, with a hint, for example *OpenRouter has no model named 'google/gemini-2-5-flash'. Did you mean: google/gemini-2.5-flash?*;
- **blocks a model that cannot use tools**, because the bot would silently stop being able to look up products and place orders;
- shows `(price from OpenRouter)` on the banner, so you can see where each price came from.

Check the start-up line when you run `python -m chat`: `[openrouter] model list: N models (OpenRouter)` means it worked; `(saved copy)` means the copy was used; `could not read the model list (...)` means it could not (the bot then behaves as before: built-in prices, or your `LLM_PRICE_*` lines). `OPENROUTER_CATALOG=off` switches all of this off.

**The finder** replaces hunting for names on the web:

```
python -m check_lanes --models --find gemini --max-out 3
python -m check_lanes --models --find "claude sonnet"
python -m check_lanes --all --find free
```

It lists models that can use tools, with their prices, cheapest output first (`--find` needs every word; `--max-out` is dollars per million output tokens; `--all` also shows free, batch and no-tools models). Copy the name after `openrouter:` in `LLM_PRIMARY`; nothing else to type.

## 1. The `.env` lines (in the `ShopAssist-Chatbot` folder, next to `chat.py`)

Replace your existing `LLM_*` lines (put `#` in front of the old ones, so nothing is duplicated):

```
OPENROUTER_API_KEY=sk-or-v1-paste-your-key-here
LLM_PRIMARY=openrouter:anthropic/claude-sonnet-5.5
LLM_PRICE_PRIMARY=2,10
LLM_BACKUP=openrouter:anthropic/claude-haiku-5.5
LLM_PRICE_BACKUP=0.10,0.50
LLM_LOCAL=
DAILY_BUDGET_USD=3.00
```

Rules: no quotes, no spaces around `=`, the variable must be spelled exactly `OPENROUTER_API_KEY`. Restart `chat` or the server after any change.

| Line | Why |
|---|---|
| `openrouter:` + the model name | `openrouter` selects the lane; everything after the first colon is OpenRouter's model name |
| names use **dots** (`5.5`) | That is OpenRouter's spelling. Anthropic's own uses dashes (`5-5`). Using the wrong one gives "model not found" |
| `LLM_PRICE_PRIMARY` and `LLM_PRICE_BACKUP` | **Required.** The built-in price list knows Anthropic's spelling, not OpenRouter's, so the price guard blocks a lane whose price it cannot find |
| `LLM_LOCAL=` (empty) | Without it a slow local Ollama lane is added as a third lane |
| `DAILY_BUDGET_USD=3.00` | The default 0.50 is only about 70 Sonnet calls. 3.00 is about 430 |

Prices (US dollars per million tokens, input,output): Sonnet 5.5 `2,10`; Haiku 5.5 `0.10,0.50`; Opus 5.5 `4,20` (Opus also needs `LLM_PRICE_CEILING=4,20`, because it is above the default ceiling of `3,15`). Do **not** use the `:batch` variants: they are a cheaper batch tier for non-urgent work, not for live chat.

## 2. Test it, in this order

1. `python -m check_lanes` should show **OK** for both lanes, with `Estimated cost in the bot: about $0.00700` (Sonnet) and `$0.00035` (Haiku).
2. `python -m chat` should show both lanes as `ready` in the banner.
3. Then the scripted chats in `STAGE_4_5_BUILD_PLAN.md` section 5.

## 3. If something goes wrong

| You see | Cause | Fix |
|---|---|---|
| `BLOCKED by the price guard: its price is unknown` | The `LLM_PRICE_*` line is missing or misspelled | Add it exactly as above |
| `BLOCKED ... above your ceiling` | You chose Opus | Set `LLM_PRICE_CEILING=4,20` on purpose |
| `FAILED (auth)` | The key is wrong or has stray spaces or quotes | Re-paste it; check the variable name |
| `FAILED (billing)` | No credits on the account | Add credits on OpenRouter |
| `FAILED (...)` with "model not found" | The model name is misspelled (dash instead of dot) | Check it against OpenRouter's model page; `python -m check_lanes --models` lists names |
| Every customer message gets "We're a bit busy" | Both lanes are blocked or failing | Run `python -m check_lanes` and read the Fix line |
| Replies are cut short or empty | The reply limit is too small | Add `LLM_MAX_OUTPUT_TOKENS=800` |

## 4. Money

- OpenRouter charges **5.5% with a $0.80 minimum** when you buy credits (card), and passes model prices through with no markup. The fee is added on top of what you buy. Buy $10 or $20 at first, not $5 (a $5 purchase pays about 16% in fees). Unused credits can expire after a year.
- Estimated cost: Sonnet about $0.007 per model call, Haiku about $0.00035; a customer message uses 1 to 2 calls. $10 of credit is roughly 1,400 Sonnet calls.
- **Set a spending limit on the key inside OpenRouter** as well. `DAILY_BUDGET_USD` is only the bot's own estimate; OpenRouter's limit is enforced by OpenRouter.
- **Both lanes share one balance.** An empty balance stops both, and a Sonnet plus Haiku pair protects against a *model* problem, not a *billing* problem. OpenRouter itself fails over between the companies that host a model, which covers a hosting outage but not an empty balance.

## 5. Privacy

OpenRouter says it does not log prompts or responses by default, and it passes your request on to the company hosting the model. Your privacy settings decide which hosts it may use, and Zero Data Retention can be enforced there. That is fine for a demo with demo data. **Before any real shop's customers use the bot**, set the privacy options deliberately and have a lawyer read Nigeria's data protection law (NDPA 2023).

## 6. Never

Never paste the key into a chat, a screenshot or a commit. `.env` must be ignored by git: `git check-ignore .env` should print `.env`.

---

## 7. The owner's actual pair (checked 2026-12-12) and what to fix

```
LLM_PRIMARY=openrouter:google/gemini-2.5-flash
LLM_PRICE_PRIMARY=0.30,2.50        # was typed as 2,10: that is Sonnet's price, not Gemini's
LLM_BACKUP=openrouter:anthropic/claude-haiku-5.5
LLM_PRICE_BACKUP=0.10,0.50         # correct
LLM_MAX_OUTPUT_TOKENS=800          # correct syntax, applies to both lanes
LLM_LOCAL=
```

- Gemini 2.5 Flash costs **$0.30 in / $2.50 out** per million tokens on OpenRouter (thinking tokens are billed as output). Typing `2,10` made the bot count each call at about **$0.0070 instead of $0.00115, six times too much**. It is the safe direction, but the daily budget stops six times sooner and the cost shown is wrong.
- At the estimate basis (3,000 tokens in, 100 out) one call costs about **$0.00115 on Gemini and $0.00035 on Haiku**. The backup is the *cheaper* model. Choose between them on quality and speed (the scripted chats), not on price.
- Worst case per call with the 800-token cap: about $0.0029 (Gemini) and $0.0007 (Haiku). The cap only limits what a model *may* generate; you pay for what it does generate.
- Via OpenRouter, Gemini 2.5 Flash does not "think" unless a reasoning setting is sent, and this bot sends none, so the 800 tokens are not eaten by hidden thinking. **Verify it** with the usage check below: if the average output per call is far above about 100 to 200 tokens on the Gemini lane, thinking is on.
- Gemini 2.5 Flash is served by a single host on OpenRouter (Google AI Studio), so OpenRouter cannot fail over to another host for it. A backup from a different company (Haiku) is therefore a real safety net against a Google-side outage. It does not protect against an empty credit balance, which both lanes share.

## 8. Controlling usage from `.env`

| Setting | What it limits | Default | Note |
|---|---|---|---|
| `LLM_PRICE_PRIMARY`, `LLM_PRICE_BACKUP` | Makes the bot's cost counting **accurate** | none | Wrong prices make every other cost control wrong |
| `LLM_MAX_OUTPUT_TOKENS` | Output per model call (both lanes) | 300 | 800 is generous; about 400 would also do |
| `MAX_MESSAGE_CHARS` | Size of one customer message (longer is cut) | 600 | Caps input a customer can send |
| `HISTORY_CAP` | Chat messages sent to the model each call | 20 | Lower it (for example 12) to cut input tokens; the bot remembers less |
| `MODEL_TURNS_PER_HOUR` | Model calls per customer phone per hour | 30 | Stops one phone draining the budget |
| `DAILY_BUDGET_USD` | Everything, per day (the bot's own estimate); then "busy" mode | 0.50 | `BUDGET_ALERT_PERCENT` (80) warns the operator first |
| `LLM_PRICE_CEILING` | Refuses a lane priced above it | `3,15` | Stops an expensive model by accident |
| `LLM_TIMEOUT_HOSTED` | Seconds before a slow call is abandoned (then the backup answers) | 20 | |

**Measure real usage instead of guessing.** The bot writes one line per customer turn to `logs\turns.jsonl` (token counts and cost, never message text). In PowerShell, from the `ShopAssist-Chatbot` folder:

```powershell
Get-Content logs\turns.jsonl | ForEach-Object { $_ | ConvertFrom-Json } | Where-Object { $_.in_tokens } | Group-Object lane | ForEach-Object { $n=$_.Count; [pscustomobject]@{ lane=$_.Name; turns=$n; avg_in=[int](($_.Group | Measure-Object in_tokens -Average).Average); avg_out=[int](($_.Group | Measure-Object out_tokens -Average).Average); avg_cost_usd=[math]::Round((($_.Group | Measure-Object cost_micro_usd -Average).Average)/1e6,5) } }
```

Also set a spending limit on the key inside OpenRouter. It is enforced by OpenRouter, not by this bot.

## 9. Browsing OpenRouter's models from the terminal

OpenRouter's model list is public (no key needed). Each model has `pricing.prompt` and `pricing.completion` (US dollars **per token**, as text), a `context_length` and a `supported_parameters` list; the bot **needs `tools`**, so filter for it. In PowerShell:

```powershell
function Find-OR($word = "", $maxOut = 1000) {
  (Invoke-RestMethod "https://openrouter.ai/api/v1/models?supported_parameters=tools").data |
    Where-Object { $_.id -like "*$word*" -and [double]$_.pricing.prompt -ge 0 -and ([double]$_.pricing.completion * 1e6) -le $maxOut -and $_.id -notlike "*:batch" -and $_.id -notlike "*:free" } |
    Select-Object id,
      @{n="in_perM";  e={[math]::Round([double]$_.pricing.prompt * 1e6, 3)}},
      @{n="out_perM"; e={[math]::Round([double]$_.pricing.completion * 1e6, 3)}},
      @{n="ctx_k";    e={[int]($_.context_length / 1000)}} |
    Sort-Object out_perM | Format-Table -AutoSize
}
Find-OR gemini          # every tool-capable Gemini model, cheapest output first
Find-OR claude          # the Claude models
Find-OR "" 3            # everything whose output costs $3 per million or less
```

Copy the `id` after `openrouter:` in `LLM_PRIMARY`, and the two price columns into `LLM_PRICE_PRIMARY` as `in_perM,out_perM`. Then confirm with `python -m check_lanes`. (`:free` models are left out on purpose: they are rate-limited and the provider may keep the prompts; `:batch` models are a slow bulk tier.) The same list is available inside the project with `python -m check_lanes --models`, but it does not show prices or tool support.

**Stage 4.6 (built 2026-12-15) does this inside the project:** see section 0. The PowerShell finder above still works and shows the same data.

---

## 10. When the banner shows a price you did not expect (Stage 4.7)

Run `python -m check_lanes --where`. It shows which `.env` file is read and where each setting really comes from. **A variable that already exists in your PowerShell session or in Windows beats the `.env` file**, so a line can be commented out in `.env` and still be active. If a price line shows `the process environment ... NOT your .env file`, remove it:

```powershell
Remove-Item Env:LLM_PRICE_PRIMARY, Env:LLM_PRICE_BACKUP      # this terminal only
```

For a Windows-wide variable, open Settings, search for "environment variables", and delete it there; then open a new terminal. Since Stage 4.7 an OpenRouter lane uses OpenRouter's price anyway and the banner tells you when it ignores one, so this is housekeeping, not a problem.

**Comments:** write a comment on its **own line** starting with `#`. A comment after a value on the same line becomes part of the value (`LLM_PRIMARY=openrouter:x  # note` gives the model name `x  # note`).

**`python -m chat --trace`** prints, under each reply, the state note the model was given and every tool it called with the tool's answer. It is on screen only: never saved, never logged. Use it when a reply looks wrong, for example a stock claim with no tool call.
