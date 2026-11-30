# Notes

## Parser (backend/parser.py)
- CSV format: header `date,description,amount`; date `YYYY-MM-DD`; amount a `.`-decimal in EUR; negative = expense, positive = income.
- Strict: bad date, non-decimal amount (e.g. `12,50`), missing column or empty description raises `ValueError` with the line number. Nothing is guessed.
- The parser does not know about transfers: the savings transfer is an ordinary negative row. Excluding own-account transfers from savings is `analysis.py`'s job.
- Sample data (synthetic): 25 rows each. Sept income 1100.00 / expenses 1227.18; Oct income 1100.00 / expenses 1266.67 (both include the savings transfer). 3 ambiguous rows per file (`PAYPAL *XYZ`, `POS ####`).

## Categories and analysis
- `CATEGORIES` in `backend/categorise.py` is the fixed list; anything else raises `ValueError`.
- `data/sample_sept_labels.csv` is hand-labelled ground truth for the later model evaluation (Sept only; 3 "Needs review"). Rows are matched to the statement by order, and date + description are checked.
- Totals are signed like the statement. `spend()` flips to positive spend; `variance = actual - budget` (positive = over budget). A category present on only one side counts as 0 on the other.
- Savings = income - expenses, excluding "Transfer to own account". "Needs review" amounts count as expenses (conservative) and are also reported separately via `needs_review_total`. Sept savings = -27.18.
- `check_totals` raises if the category totals do not sum to the statement total.

## Model categorisation
- `llm.categorise_with_model` is the only code that imports `openai` and reads `OPENAI_API_KEY` / `OPENAI_MODEL` (via python-dotenv). It returns raw text; `categorise.parse_model_answer` validates it.
- Wire format: sends `{id, description, amount}` per transaction (id = list index; dates are not sent); expects `{"categories": [{"id": 0, "category": "Rent"}, ...]}`.
- Bad content is downgraded, never trusted: invalid JSON or wrong shape -> all "Needs review"; unknown category, missing id, duplicated id -> that line only. The model never returns amounts, so amounts cannot change.
- Infrastructure problems (missing env var, network/API error) raise instead of becoming "Needs review", so config errors are not hidden.
- Privacy: descriptions and amounts go to OpenAI. Fine for synthetic samples; decide consciously before using real statements.
- Limitations / ideas: one API call per statement (no batching for long statements); no live evaluation against `sample_sept_labels.csv` yet.

## Sign check (categorise.check_signs)
- After validation, a negative amount labelled "Income", or a positive amount labelled Rent/Groceries/Eating out/Transport/Subscriptions/Shopping, becomes "Needs review".
- "Other" and "Transfer to own account" are sign-neutral (money back from savings, unknown refunds); a zero amount is neutral.
- Side effect: a genuine refund labelled e.g. "Groceries" lands in "Needs review" until we decide how to treat refunds.

## Agent (backend/agent.py)
- `answer_question(question, transactions, categories, budget)` -> `AgentResult(answer, tool_calls, finished)`. `categories` is the per-transaction label list; `budget` is `{category: Decimal}`.
- Tools: totals_by_category, variance, savings, needs_review_items, list_transactions(category). They wrap `analysis.py` (two new pure functions added there). Results are JSON with money as strings, never floats; zero is shown as "0.00".
- One step = one model call, max 5 (`MAX_STEPS`). If the model is still asking for tools after step 5, the result is a fixed message with `finished=False`; nothing is invented.
- Tool problems (unknown tool, bad arguments, unknown category, no budget set, exception in a tool) are returned to the model as `{"error": ...}` and never crash the loop. Infrastructure errors from llm.py (missing key, network) propagate.
- `variance` and `savings` results include `needs_review_spend` (positive) so the model can mention uncertain amounts. `needs_review_items.total` is the signed sum of the items (negative = money out).
- Idea for later (not built): check that every number in the final answer appears in some tool result, and flag it if not. Today this rule is enforced by the system prompt only.
- Not yet run against the real model; tests use a scripted fake.

## Number check (agent.unverified_numbers)
- After the model's final answer, every number in it must appear in a successful tool result from the same run. Otherwise `AgentResult.answer` starts with a "Warning: these numbers could not be verified ..." line (followed by the original text) and `unverified_numbers` lists them as written.
- Same value in another format is accepted: 208.10 = 208,10 = -208.10 = 1.234,56 = 1,234.56 (sign ignored; "1,234" may be 1234 or 1.234). Dates and numbers inside descriptions count, because they appear in tool results.
- Error results are not a source of truth (they can echo text the model supplied). "1. " list markers at line start are ignored. The fixed step-limit message is not checked.
- Numbers that appear in the user's own question are also accepted (e.g. "is 200 too much?" -> "200"). A count the model works out itself ("3 items") is still flagged unless a tool result contains it. Caveat: a number echoed from the question is trusted, even if the model attaches a wrong claim to it.
- This catches invented figures; it does not prove the number is attached to the right label (e.g. 8.10 described as the wrong category).

## Web interface (backend/main.py, frontend/)
- Endpoints: `POST /api/analyse` (CSV text + budget), `POST /api/review` (assign a category to a "Needs review" line), `POST /api/ask` (agent question), plus `/health`. Errors are `{"error": "..."}`: 400 bad input, 409 nothing analysed yet, 503 missing `OPENAI_API_KEY`/`OPENAI_MODEL`, 502 any other model failure (generic message; exception text is not echoed).
- **Limit: the analysis lives in memory** (`main._STATE`). Single user, demo only: each upload replaces it, it is lost on restart, and two people using the server at once would overwrite each other. Needs a session id or storage before any real use.
- The CSV is posted as JSON text (`file.text()` in the browser) instead of multipart, to avoid adding `python-multipart`. `parser.parse_csv_text` does the parsing (also strips a BOM); `parse_csv(path)` wraps it.
- Limits: 1 MB, 300 transactions (one model call per statement, no batching yet).
- Budget: the 7 spending categories, non-negative decimals sent as text; a missing category counts as 0.00, so its whole spend shows as over budget.
- Manual review uses the same sign rule as the model's labels (no "Income" for money out, no expense category for money in); the message suggests "Other". Only "Needs review" lines can be reassigned. A genuine refund must go to "Other" for now.
- The page does no arithmetic: every figure, including `over_budget`, comes from the API. Statement text is inserted with `textContent` only.
- Verified with TestClient tests and fake models, and by running the real server with a fake model; not yet tried in a browser or against the real model.

## Student focus
- Page title "Spend Analyzer, for students"; the privacy note stays under the upload box.
- Budget defaults (EUR/month, my rough estimates for a student in Milan, not sourced; editable): Rent 600, Groceries 200, Eating out 100, Transport 30, Subscriptions 20, Shopping 50, Other 40. Worth checking against real numbers from the team.
- Agent prompt: student on a tight budget, plain language, at most 5 sentences, concrete suggestions from their own numbers only, no generic or investment advice. The 5-sentence limit is a prompt instruction, not enforced in code.
- Three clickable example questions fill the question box.

## Evaluation (eval/run_eval.py)
- `python -m eval.run_eval` categorises `data/sample_sept.csv` 3 times with the real model and compares each run with `data/sample_sept_labels.csv`. It prints the report and saves `eval/results.md` (model name and UTC date included; synthetic data only).
- Metrics: matching % overall, per run and per hand-label category (pooled over runs; `n/a` where Sept has no such transaction); mismatches per transaction with each run's answer; consistency = share of transactions with the same category in all 3 runs (right or wrong); reconciliation = category totals equal the statement total in every run, plus the amount each run put in "Needs review". Percentages are computed from counts with Decimal.
- "Target met" means at least 90% matching (README goal) and exact totals in all runs.
- Stops with exit code 1 and writes nothing if OPENAI_API_KEY / OPENAI_MODEL is missing or a model call fails. Tests use the fake model only.
- Sept is the only labelled month, so this measures 25 transactions: treat the percentages as a rough signal. No real-model result exists yet.

## Privacy (backend/privacy.py)
- `anonymise(description)` is pure regex, no model. Masks IBAN, email, codice fiscale (incl. omocodia), phone numbers (+39 / 0039 / international, Italian mobile, landline with a separator), card numbers (13-19 digits or `****1234` forms; not even the last 4 are kept) and names after DA, A FAVORE DI, BONIFICO [SEPA|ISTANTANEO|ESTERO] A/DA, ORDINANTE, BENEFICIARIO. Merchants stay (every description in the Sept and Oct samples is unchanged).
- What is sent: `categorise.categorise` passes only anonymised description strings to `llm.py` (ids + text; no amounts, no dates, not even the sign). `llm.categorise_with_model` raises `TypeError` for anything but plain strings. The agent's tool results use anonymised descriptions and amounts, with no per-transaction dates; it also sees category totals, variance and savings. The UI says so.
- Names: everything after the transfer word is masked while the words look like a name, up to a stop word (CAUSALE, IBAN, CF, RIF, ... see `STOPWORDS`), a digit, a placeholder or the end. No word cap (a 5-word name is fully masked). A word that is not in `STOPWORDS` right after the name is absorbed into it. Bare DA needs 2+ words so "PAGAMENTO DA ESSELUNGA SPA" stays.
- Limits: names not introduced by those words ("PAGAMENTO POS MARIO ROSSI", "PAYPAL *LUCA VERDI"), nicknames, street addresses, other account numbers, and dates or amounts written inside the description text are NOT masked. Employer names after DA can get masked (they become "Needs review", the safe direction). Long reference numbers that look like phone numbers or cards are masked. No checksum validation. Regex rules cannot guarantee that no personal data leaves; the preview box exists so the user can check before clicking Analyse.
- Trade-off: without amounts or sign the model categorises from wording alone, so expect more "Needs review" (e.g. refunds, salary lines without clear wording) and `check_signs` still downgrades contradictions. Re-run `python -m eval.run_eval` once a key exists to measure the effect.
- `POST /api/preview` returns original and sent text per row (no model call, nothing stored); the page shows it before enabling Analyse.
- `data/sample_private.csv`: 16 synthetic rows with fake personal data (documentation-example IBANs, test card numbers, example.com emails, invented names and codice fiscale), used by tests.

## Agent trace in the page
- `/api/ask` also returns `steps` (one per tool call: step number, tool, arguments, label like `list_transactions(Eating out)`, a one-line summary, ok flag) and `numbers_checked` (distinct numbers in the answer). `tools_used` is kept.
- Summaries are built in Python from the tool result (counts and figures copied from it, nothing recomputed) and never contain transaction descriptions. Errors show as `error: ...`.
- The page shows them in a `<details>` section "How the agent got this answer", open by default for demos, followed by "Numbers checked against tool results: all verified / not verified: ... / no numbers in this answer / not checked, the agent ran out of steps". Nothing is streamed: the trace appears together with the answer.

- The `variance` tool result now carries `actual` and `budget` per category next to `variance`, so a model quoting "208.10 against a 200.00 budget" passes the number check. The user's budget amounts are therefore sent to the model with questions (they are the user's own settings, like the totals).
## Human labels
- 24 Nov: data/demo_nov_labels.csv labelled by hand by the group (70 rows). Judgment calls: refund -> Other, gift received -> Other, tabaccheria -> Shopping, electricity bill -> Other, books -> Shopping.
## Evaluation: two sets
- `python -m eval.run_eval` now evaluates two sets, 3 runs each (6 real API calls), and reports them separately in `eval/results.md`: a summary table with one row per set, then a full section per set (matching overall / per run / per category, mismatches, consistency, totals check, target verdict). Nothing is pooled or averaged across the sets.
  - easy set: `data/sample_sept.csv` vs `data/sample_sept_labels.csv` (25 transactions)
  - realistic set: `data/demo_nov.csv` vs `data/demo_nov_labels.csv` (70 transactions, with personal data, refunds and unclear lines)
- All files are read and validated before the first model call, so a labels file that does not match its statement stops the run with no API cost. A model failure names the set it happened in and saves nothing.
- Hand totals used by the tests for demo_nov: statement total -410.06 (1,159.95 in, 1,570.01 out); label counts Groceries 14, Eating out 24, Needs review 3. The labels files are ground truth and were not changed.

## Budget vs actual chart (frontend)
- Plain SVG drawn in `app.js` (`renderChart`, called from `renderResults`), under the results table; the table stays. One row per table row: a bar for actual, a tick for budget, blue (`--chart-under`) when under budget and orange (`--chart-over`) when over, using the API's `over_budget` flag. Labels print the API's own strings (`208.10 / 200 (+8.10 over)`); the word "over" means colour is not the only cue. The table still shows over-budget in red.
- The only maths in JS is geometry: bar and tick positions are scaled against the largest actual/budget value (bad or zero values give an empty bar, no NaN).
- Colours are the reference palette's blue and orange (validator: pass in light and dark against the page's card surfaces); dark mode swaps the CSS variables.
- Checked outside a browser: bar widths and tick positions proportional to the API values, over/under classes, zero and bad inputs, with the chart code run against a fake DOM. Not yet looked at in a real browser: check the right-aligned amount labels at phone width.
- Money display: the API returns amounts as typed (a budget of `600` comes back as `600`, a variance as `-40`). The page pads amounts to two decimals with `fmt2()` in the table and the chart (labels and tooltips): string padding only, no arithmetic; amounts with more than two decimals are shown unchanged. The API is unchanged. The chart keeps a 24-unit right margin (and `overflow: visible`) so the right-aligned amount labels are not cut off.

## Memory for a single local user (backend/user_state.py)
- `data/user_state.json` (gitignored with `data/user_state.json*`) keeps the last budget and the savings of each analysed month: `{"version": 1, "budget": {...} | null, "months": {"2025-09": "-27.18"}}`. Money is stored as strings and parsed with Decimal; writes are atomic. Only `main.py` imports the module; `llm.py`, `agent.py`, `categorise.py`, `privacy.py` and `eval/` do not (a test checks it), so the file and the saved history are never sent to the model.
- Budget: every successful analysis saves the submitted budget (edits are saved the same way); the page pre-fills the form from `GET /api/memory` on load, still editable. Nothing is saved when an upload fails (bad CSV, bad budget, several months, model error).
- Savings: keyed by `YYYY-MM` from the transaction dates. Saving a month replaces that month's figure, so re-uploading it never adds it twice. A manual review re-records the month, because a review can change savings (for example assigning a line to "Transfer to own account"). The figure is `analysis.savings` as on screen: transfers excluded, "Needs review" lines counted as spending. Running total = sum of the months; it can be negative.
- A statement whose dates cover more than one month is refused (400, names the months), by `/api/preview` too, before any model call. A partial month counts as its month.
- `POST /api/reset` deletes the file and also clears the analysis in memory, so a later review cannot re-save a month the user just wiped. The page shows a "Reset my data" button (with a confirm dialog) whenever something is saved.
- An unreadable or invalid file is moved to `user_state.json.corrupt` and treated as empty (the app keeps working, nothing is silently overwritten). A failed write returns a clear 500.
- Limits: single local user, no locking, not safe for concurrent use; the budget amounts still reach the model through the `variance` tool (the form values, as before), the history does not.
- Tests redirect the file to a temporary folder for every test (`tests/conftest.py`) and a session check fails if the real file is touched.

## gpt-6.1-terra request parameters (llm.py)
- Found with a diagnostic that made the same two calls as `llm.py` on 2 fake transactions and printed only the error messages: (1) categorising failed with `Unsupported value: 'temperature' does not support 0 ... Only the default (1) value is supported`; (2) the agent's tool call failed with `Function tools with reasoning_effort are not supported ... in /v1/chat/completions ... set reasoning_effort to 'none'`.
- Fix: no `temperature` in either call; `reasoning_effort="none"` in `chat_with_tools`. Categorising keeps the default reasoning effort. Verified on the real model: categorising, and the agent loop with a tool result fed back on the second turn.
- Consequence: no `temperature=0`, so categories can vary a little between runs; `python -m eval.run_eval` measures that (consistency across 3 runs).

## Categorising prompt: "Needs review" was far too frequent (llm.py)
- Symptom (real model, demo_nov): 17 of 70 lines ended as "Needs review", including all 8 delivery orders. Diagnosed with one real call that replayed the parsing step by step: 16 times the model itself answered "Needs review", once the sign check downgraded a refund. No JSON, truncation, missing-id or invalid-category problem (finish_reason `stop`, 70 of 70 ids).
- Cause: after amounts and signs stopped being sent, the prompt said "if not sure ... use Needs review. Do not guess", and the model read "the text alone does not show what the money was for" as unsure for anything that could be several things.
- Fix: the prompt now gives guidance by type of business (restaurants, cafes, bars and food delivery -> Eating out; supermarkets, grocery shops, markets and bakeries -> Groceries; public transport, trains and taxis -> Transport; streaming and music -> Subscriptions; shops, clothing and online stores -> Shopping; salary or money received -> Income; own savings -> Transfer to own account; cash withdrawals, bank fees and refunds -> Other) and says "Needs review" is only for descriptions with no clue about what was bought, giving "POS 1234" and "PAYPAL *XYZ" as examples. No merchant name from our data files is in the prompt (`tests/test_prompt.py` checks this against all sample statements) so the evaluation is not overfitted. The two examples do appear in our data as requested, so those 3 rows per set are no longer an independent test.
- Result (`python -m eval.run_eval`, gpt-6.1-terra, 3 runs per set): Sept 100.0% (75/75); Nov 94.3% (198/210), 100% consistent across runs, totals exact. Needs review fell from 17 to 3 (the three truly unclear lines). Without those 3 lines x 3 runs: Sept 66/66, Nov 189/201 (94.0%).
- The 4 remaining Nov mismatches are all hand label "Other" vs a defensible model answer: gym -> Subscriptions, pharmacy -> Shopping, a received gift transfer -> Income, florist gift -> Shopping. That is a taxonomy question (what belongs in "Other"), not a prompt bug; I left it alone rather than add guidance that would only fit our labels.

## Your Coach
- After each successful `/api/analyse`, the existing agent loop (`agent._run_agent`, max 5 steps, same system prompt) runs once with the fixed `COACH_REQUEST`. No second agent; `llm.py` is unchanged. A review does not run it again: the page keeps the tips and says they predate the change. A Coach failure never fails the analysis (totals are shown, with a short generic error).
- New tool `habit_cost` (all agent runs): per merchant with 3+ purchases, count, this month's total, average per purchase and total x 12, in Decimal. Spending only (no money in, Income, own-account transfers or Needs review). Merchant = anonymised description, upper case, without numbers after `#`, `N.`, ORDER/ORDINE/TICKET/BIGLIETTO and without any word holding 4+ digits; short numbers such as house numbers stay. Average is rounded half up to the cent.
- Decision (group): the average per purchase was added so that "skip one" savings can be verified. Multiples the model works out itself are flagged.
- Decision (group): `habit_cost` was added to the expected tool list in `test_system_prompt_rules_and_tools`; no other expected result changed.
- The reply must be a JSON list of `{title, detail, saving}`; numbers are read as text (no floats), badly formed items are dropped, at most 5 are kept (fewer than 4 are still shown). Anything else gives no tips and an error.
- Number check: the same `unverified_numbers` on each tip's three fields, but without the request text, so its "4-5" cannot verify anything. A saving with no number is flagged too.
- Privacy: masking is unchanged and no dates or saved history are sent. What changed is timing: totals, budget, amounts and anonymised descriptions now reach the model after every analysis, not only when the user asks. The preview text says so ("For categorising, amounts and dates are never sent").
- Tests: `conftest.py` now blocks the real OpenAI client, because API tests that fake only the categoriser would otherwise reach the Coach's real call.
- One real run (gpt-6.1-terra, demo_nov, default budget): 5 tips, 4 tool calls, all 6 numbers verified. Quality gaps seen: one tip said "over budget last month" (it is the analysed month) and gave no concrete action; no tip addressed Eating out as a whole, the largest overrun (134.00). A single run, not an evaluation.
- Limits:
  - The number check ignores sign and does not prove a number fits its claim: a count or another category's figure can "verify" a wrong saving, including per_year given as a monthly saving.
  - "Concrete", "this month", "no generic or investment advice" and "4-5 tips" rely on the prompt only.
  - Savings in different tips can overlap (a bar visit is also Eating out); they must not be added up.
  - Payments to different people can group together as "... [NAME]"; the same shop written two ways stays two merchants.
  - per_year assumes every month is like this one.
  - Analysis takes longer and costs more API calls.

## Chat bubble (frontend)
- "Ask a question" is now a round button fixed bottom-right that opens a panel (example chips, conversation, "How the agent got this answer" under each answer). Frontend only; `/api/ask` is unchanged. This replaces the single answer box described above.
- Chips fill the question box and do not send (as before). Escape or Close closes the panel; the conversation stays.
- Before an analysis is on screen, the panel says to analyse first and sends nothing. The page decides this itself, so after a reload it asks for a new analysis even if the server still holds the old one. If the server has lost it (restart), its 409 message appears in the chat.
- Each question is still answered on its own: earlier messages are not sent to the model, and the panel says so. Follow-ups such as "and groceries?" will not be understood.
- After a new analysis or a review, old answers stay with a note that they used earlier figures. "Reset my data" clears the conversation and drops any answer still on its way. The conversation lives only in the page: a reload clears it, nothing is saved.
- Checked in headless Chrome at 1000px and 375px with a faked server (open/close, no send before analysis, history, warning, error, reset); not tried by hand, on a real phone or against the real model.

## UI cleanup (frontend only)
- Replaces the earlier notes about on-page explanations and the agent trace: explanatory sentences and both "How the ... got this" sections are gone. `/api/ask` and `/api/analyse` are unchanged and still return `steps` and `numbers_checked` (API tests still cover them).
- One badge per tip and per chat answer: "✓ verified" or "⚠ unverified numbers" (the tooltip lists them; tooltips do not show on touch screens). The server's warning paragraph is hidden in the chat because the badge replaces it. A tip with no saving amount gets the warning badge. An answer with no numbers, or an unfinished one, gets no badge, so nothing unchecked is called verified.
- "✓ verified" only means each number appears in the agent's tool results, not that it supports the claim (see Your Coach limits). The page no longer explains this.
- Privacy: the two paragraphs became one line that keeps both facts: categorising sends anonymised descriptions only (to OpenAI); the Coach and chat also see totals, budget and amounts, never transaction dates.
- Also removed: the CSV column format (a wrong file still gets an error naming the missing columns) and the hint that the chat does not remember earlier questions (still true).
- Currency stays visible in "Your monthly budget (EUR)" and the chart title.
- Layout: full width; table and chart side by side from 960px; Coach cards 1 / 2 / 3 columns (from 640px and 1024px); review items in columns when there is room; smaller table text under 480px.
- Frontend tests: removed the two assertions for "How the Coach got these" and "How the agent got this answer"; added `test_page_has_no_explanations_or_agent_steps_only_badges`.
- Checked in headless Chrome at 1440, 900 and 375px with a faked server. The chart's text is still very small on a phone (it scales with the width).

## Layout tweak (frontend only)
- Page is centred, at most 1400px wide, with 24px side padding (12px on phones). This replaces the edge-to-edge layout above.
- First row from 896px: statement (narrow) beside budget (wide); budget inputs are a fixed-width grid. The preview moved below this row, so it now comes after the Analyse button in the page.
- The preview shows only masked rows; "Show all N" / "Show masked only" toggles the full table and resets for each new file. With nothing masked the table is hidden until toggled; with everything masked there is no toggle.
- Trade-off: unmasked rows are hidden by default, but those are where a missed name would be ("PAGAMENTO POS MARIO ROSSI", see Privacy limits). To check for one, the user has to open the full table.
- On a 375x667 phone the cards stack and Analyse starts just below the first screen.
- Frontend tests: no existing test changed; added `test_page_layout_top_row_and_masked_only_preview`.

## Structured Coach (replaces the tips described under "Your Coach")
- The flat 4-5 tips are gone. `coach` in `/api/analyse` is now `{summary, cards, steps, finished, numbers_checked, unverified_numbers, error}`; there is one card per budget category with `{category, verdict, actual, budget, variance, merchants, analysis, ideas, unverified_numbers, numbers_checked}`. No challenges section exists or was built.
- Decisions (group): verdict is Python's (over = above budget; watch = 90% to 100% used; Rent within budget is always doing well). `challenge_saving`: one fewer purchase saves the merchant's average this month (half up to the cent), per year = that x 12; merchants bought from 2+ times. I also left Rent out of saving options (fixed cost).
- The model sends only `{good, fix, categories: [{category, analysis, ideas: [{merchant, action}]}]}`. Python looks up (category, merchant) and attaches the saving; any figure the model puts in those fields is ignored. Unknown, wrong-category and repeated merchants are dropped; max 3 ideas. One idea per merchant, so a category with one eligible merchant shows one idea, and one with none shows none.
- Cards, verdicts and merchant groups are pure Python, so they still show when the model fails or replies badly.
- Merchant groups use the habit_cost grouping; their totals are net and add up to the category's actual. The unit is "order" (ORDER/ORDINE in the name), "transaction" (group includes money back), else "purchase": a statement cannot tell a "visit".
- The verdict is sent to the model as `status`: the key "verdict" contains "VERDI", a fake surname the privacy test scans for. The test was left strict.
- Card badge covers the sentence and the improvement shown; each idea in the panel has its own. After a review the whole Coach snapshot stays, marked as out of date.
- Tests changed with the group's permission: `habit_cost, challenge_saving` end the expected tool list; the tip-format tests were replaced by structured-analysis tests.
- One real run (gpt-6.1-terra, demo_nov): 2 model calls (variance, habit_cost, challenge_saving), no error, 9 of 9 ideas matched, 15 numbers verified. Weakness: every card sentence only restated verdict, spend and budget; none said what drives the figure. The three Eating out ideas together are far smaller than its 134.00 overrun. Categories differed slightly from the earlier run (Shopping 161.28 vs 166.88), as expected without temperature=0.
- Limits: a verified number may still not support its sentence; an action's wording could disagree with "one fewer"; "one sentence" and advice quality rely on the prompt; an average may match no real purchase; repeated cash withdrawals in Other could appear as ideas.

## Compact Coach cards (replaces the card and badge notes under "Structured Coach")
- A card shows category, status, "X € of Y €", a progress bar (capped at full) and one short sentence on what is going well or not, and why. No saving ideas on cards; they are in the detail panel with the merchant groups.
- The `variance` tool result now has `top_merchants` (top 3 per category) so the Coach can say why. No new tool.
- Python hides a card sentence that quotes both the spent amount and the budget. Quoting one of them is allowed; "short" and "gives a reason" rely on the prompt.
- Decisions (group): ideas come from up to 3 repeat merchants per category with the biggest monthly total, one fewer purchase each, valued at that merchant's own average; savings under 5 € a month are skipped (exactly 5 € is kept). `idea_options` does this; `challenge_saving` is still the unfiltered calculation. Ideas are ordered by merchant total.
- One badge for the whole Coach section ("✓ verified", or "⚠ unverified numbers" if anything fails). A failing summary, card sentence or idea also carries its own warning. Chat answers keep their own badge.
- "€" everywhere: page text and prompts changed; AI-written text is also converted on display (`euros()` in app.js), so the API strings themselves are unchanged. Bank descriptions are shown as written. The example chip still says "50 euros".
- Tests changed: `test_challenge_saving_tool_result` (5 options instead of 6) and `test_at_most_three_ideas_per_card` (test purchases raised from 2 € to 6 €; same expected result).
- One real run (gpt-6.1-terra, demo_nov): no error, 7 of 7 ideas matched, nothing unverified, sentences gave reasons without repeating the card figures. One reason was misleading: Shopping "led by Zalando and university bookstore", but Amazon is split into two merchant groups ("... ORDINE INVIATO A [EMAIL]") that together (47.48 €) exceed Zalando (39.90 €). Grouping was not changed. The number check cannot catch a wrong "why".
- Not checked in a browser after this change (visual check left to the group).

## Merchant names (analysis._merchant)
- A merchant name is the anonymised description, upper case, without order/ticket numbers, without masked placeholders ([IBAN], [EMAIL], [CF], [PHONE], [CARD], [NAME]) and without trailing ORDINE, ORDER, INVIATO A, or a leftover label (CARTA, IBAN, CF, TEL). Used by habit_cost, merchant groups and saving ideas. What is sent to the model for categorising is unchanged.
- So "AMAZON EU SARL ORDINE INVIATO A [EMAIL]" and "AMAZON EU SARL" are one merchant, and "GLOVO ORDER 10231" is "GLOVO". "order" vs "purchase" is now read from the full descriptions: a group counts as orders if any of its lines says ORDER/ORDINE (so both Amazon lines are "orders").
- demo_nov: no other merchant is split by this kind of wording. Kept apart on purpose: ATM ticket / ATM monthly pass; the two Trenitalia lines (different routes and wording); Zalando / its refund.
- Limits: dropping [NAME] means transfers to different people with the same wording share a group; the same shop written in other ways (branch, city) stays separate; removed words in the middle of a description stay.
- Tests: with the group's permission, 16 expected-name strings changed ("GLOVO ORDER" to "GLOVO"; the anonymised-name test now expects "AMAZON"). No amounts or counts changed. Added `test_the_two_amazon_lines_are_one_merchant`.

## Chat memory
- Replaces the earlier note that each question is answered on its own. `/api/ask` accepts an optional `history` of `{question, answer}`; the response is unchanged. Badly formed history is a 400 with no model call.
- A turn is a question and its answer; the last 6 are sent, as plain messages (no old tool calls or results). Cap: question 1000, answer 1500 characters, about 15,000 characters of history at most.
- The page keeps only finished answers (flagged ones included; not errors, step-limit or empty answers), as the model wrote them (no server warning, no € conversion). It is a JavaScript variable: a reload clears it; nothing is written to disk and the server stores nothing.
- Decisions (group): numbers typed in the current or a re-sent question count as verified, numbers from earlier answers never do; a new analysis restarts the memory (a review keeps it); `privacy.anonymise` now masks the current question too, not only the history. Masking happens before cutting.
- Only what the model saw before is sent again: questions, its own answers, anonymised descriptions and amounts inside them. Transaction dates are still never sent; a date the user types is not removed.
- The system prompt says earlier messages only explain follow-ups and that figures must be fetched again.
- `tests/test_chat_memory.py` runs the real memory and clear functions from app.js with Node or macOS jsc, and is skipped where neither exists (for example Windows without Node). No existing test changed.
- One real exchange (gpt-6.1-terra, demo_nov): "Am I over budget on eating out?" then "and groceries?" was understood, called the tools again, and all numbers verified. A single exchange, not an evaluation.
- Limits: masking is pattern-based, so some typed names get through (see Privacy). History comes from the browser and the server cannot prove it is what was really said: it is masked and capped, and its answers never verify numbers, but its questions can. The restart after a new analysis is enforced by this page only, so a second open tab could still send older turns. Not checked in a real browser.
