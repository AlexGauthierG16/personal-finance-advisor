# Spend Analyzer

## What this is
- We help students understand their spending: the model categorises bank transactions, Python computes and verifies every number.
- User: a student with one or more bank statements (CSV) who wants to compare monthly spending with a budget, without manual entry.
- Done by 26 Nov: import statements, confirm a monthly budget, categorise transactions, show verified totals and budget variances, flag uncertain items for review.
- "Your Coach": after each analysis the agent writes two summary lines and, per budget category, one sentence and saving ideas; each category has a card (doing well / watch / over) and a detail panel with merchant groups. Unverified numbers are flagged. There is no challenges section.

## How to run it
- Create venv: `python3 -m venv .venv`
- Activate: `source .venv/bin/activate` (macOS) or `.venv\Scripts\Activate.ps1` (Windows)
- Install: `pip install -r requirements.txt`
- Start: `uvicorn backend.main:app --reload`; page at http://127.0.0.1:8000, `/health` returns `{"ok": true}`
- Tests: `pytest` from the repo root
- Evaluate the model (needs `OPENAI_API_KEY` and `OPENAI_MODEL` in `.env`; makes 6 real API calls: 3 runs on each of two sets): `python -m eval.run_eval` from the repo root; the report is saved to `eval/results.md`

## Where things live
- `backend/main.py`: entry point; serves the page and the API on one port.
- `backend/llm.py`: the only file that calls the model (categorising and tool calling).
- `backend/parser.py`: reads statements into transactions.
- Chat memory: the browser keeps this page's finished turns and sends them with `/api/ask`; the server stores none. `agent.py` sends at most the last 6 (question 1000, answer 1500 characters), masked before cutting. "New chat" and "Reset my data" clear them; a new analysis restarts them; a review does not. Numbers typed in re-sent questions count as verified; numbers from earlier answers never do.
- `backend/privacy.py`: masks personal data (IBAN, card, codice fiscale, email, phone, names after transfer words) in descriptions before anything goes to the model.
- `backend/user_state.py`: local single-user memory in `data/user_state.json` (gitignored): the last budget and the savings of each analysed month. Only main.py uses it.
- `backend/categorise.py`: gets categories from llm.py and validates the structured output.
- `backend/analysis.py`: all totals, variances, savings, repeat-merchant costs (`habit_cost`), merchant groups, saving options (`challenge_saving`) and category verdicts, in code. Verdict: over = above budget; watch = 90-100% used (never Rent); else doing well.
- `backend/agent.py`: runs the tool-calling loop (max 5 steps) and executes the tools that wrap analysis.py; the API call itself is in llm.py. The same loop answers questions and runs the Coach (`coach()`, fixed request, structured JSON, same number check). The model never supplies a saving or a verdict: it names a merchant and an action, and Python attaches the figures. Every `/api/analyse` therefore makes extra model calls (up to 5).
- `frontend/`: plain HTML, CSS and JavaScript, no framework.
- `data/`: synthetic sample statements only.
- `eval/`: `run_eval.py` runs the model 3 times on each of two sets (easy: sample_sept, realistic: demo_nov) and compares it with the hand labels, reporting the sets separately.
- `tests/`: one test per feature, with fixtures whose expected totals are known. `tests/conftest.py` blocks the real OpenAI client in every test; keep that guard.
- `NOTES.md`: decisions, limitations, ideas for later.

## How to behave
1. State assumptions before coding. Ask when an ambiguity affects correctness.
2. Never guess a column's meaning, a date format, a currency or a transaction's sign. Ask.
3. The model only categorises. Every number shown to the user is computed in Python. Money is integer cents or Decimal, never float.
4. Use the fixed category list and validated structured output. Uncertain lines are labelled "Needs review" and their amounts are shown separately.
5. Variance = actual − budget (positive means over budget). Savings = income − expenses, excluding transfers between the user's own accounts.
6. Write a failing test first, then make it pass. Check totals against fixtures with known results.
7. Make the smallest change that works; touch only what the task needs.
8. When done, say how you verified it. Record decisions in NOTES.md.

## What not to do
- No new frameworks, no database, no features nobody asked for.
- Never edit a test or an expected result to make it pass. If a test seems wrong, say so and ask.
- Never call the model outside `backend/llm.py`.
- Never send raw descriptions to the model; always go through privacy.py. The same applies to typed chat questions and to re-sent chat history.
- Never commit `data/user_state.json` or send it to the model (no budget history, no savings totals).
- Never read, print or commit `.env`. Never commit real bank statements.
- Never invent transactions, amounts, dates or balances.
- Never combine currencies without an agreed conversion rule.

## Mistakes we have seen
- Plain `pytest` could not import `backend`; `pytest.ini` fixes the path. Always run tests from the repo root.
- gpt-6.1-terra rejected our API calls with BadRequestError (HTTP 502): it only accepts the default `temperature` (we sent `temperature=0`), and function tools on `/v1/chat/completions` need `reasoning_effort="none"`. Fake-model tests cannot catch this, so `tests/test_llm_request.py` pins the request parameters; after changing `llm.py` or the model name, check one real call.
- `sed -i` without '' fails on macOS; use Python or the edit tool to change files.
- Claude tried to weaken a privacy test (allow part of a name to leak) to make it pass. Fix the code, never the test.
## Human check of the ground truth
- 24 Nov: Alex checked all 25 rows of data/sample_sept_labels.csv by hand. 0 corrections needed.