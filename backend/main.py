# FastAPI app: serves frontend/ at / plus the API (/api/preview, /api/analyse, /api/review, /api/ask,
# /api/memory, /api/reset) and GET /health, on one port.
import logging
import os
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from backend import analysis, categorise, privacy, user_state
from backend.agent import MAX_HISTORY_TURNS, answer_question, coach, coach_cards, describe_steps, money
from backend.categorise import BUDGET_CATEGORIES, CATEGORIES, INCOME, NEEDS_REVIEW
from backend.parser import parse_csv_text

MAX_CSV_CHARS = 1_000_000
MAX_ROWS = 300  # one model call per statement; no batching yet
MAX_QUESTION_CHARS = 1000

app = FastAPI()

# The current analysis, in memory. Single user, demo only: replaced by every /api/analyse,
# lost on restart, not safe for several users at once (see NOTES.md).
_STATE: dict = {}


class PreviewRequest(BaseModel):
    csv: str


class AnalyseRequest(BaseModel):
    csv: str
    budget: dict = {}


class ReviewRequest(BaseModel):
    id: int
    category: str


class AskRequest(BaseModel):
    question: str
    history: Any = []  # the browser's earlier turns; checked by _parse_history


class ApiError(Exception):
    def __init__(self, status: int, message: str):
        self.status, self.message = status, message


@app.exception_handler(ApiError)
def _api_error(request, exc: ApiError):
    return JSONResponse({"error": exc.message}, status_code=exc.status)


def _model_call(fn, *args):
    """Run a function that calls the model; turn failures into clear API errors."""
    try:
        return fn(*args)
    except RuntimeError as e:  # llm.py raises this when OPENAI_API_KEY / OPENAI_MODEL is missing
        raise ApiError(503, f"{e}. Restart the server after fixing it.") from e
    except Exception as e:
        raise ApiError(502, f"The model call failed ({type(e).__name__}). "
                            "Check the API key, the model name and the network, then try again.") from e


def _parse_budget(raw: dict) -> dict:
    budget = {}
    for category, value in raw.items():
        if category not in BUDGET_CATEGORIES:
            raise ApiError(400, f"budget: unknown category {category!r}")
        if isinstance(value, bool) or not isinstance(value, (str, int, float)):
            raise ApiError(400, f"budget for {category}: expected an amount")
        try:
            amount = Decimal(str(value).strip())
        except InvalidOperation:
            raise ApiError(400, f"budget for {category}: {value!r} is not a number") from None
        if not amount.is_finite() or amount < 0:
            raise ApiError(400, f"budget for {category}: must be a number of 0 or more")
        budget[category] = amount
    return {c: budget.get(c, Decimal("0.00")) for c in BUDGET_CATEGORIES}


def _parse_history(raw) -> list[dict]:
    """The turns that will be used, each with a non-empty question and answer."""
    wrong = ApiError(400, "Chat history must be a list of {question, answer} texts.")
    if not isinstance(raw, list):
        raise wrong
    recent = raw[-MAX_HISTORY_TURNS:]
    for turn in recent:
        if not (isinstance(turn, dict) and all(
                isinstance(turn.get(k), str) and turn[k].strip() for k in ("question", "answer"))):
            raise wrong
    return recent


def _require_state():
    if not _STATE:
        raise ApiError(409, "Upload and analyse a statement first.")
    return _STATE


def _analysis_payload() -> dict:
    s = _STATE
    totals = analysis.totals_by_category(s["transactions"], s["labels"])
    analysis.check_totals(totals, s["transactions"])
    spend = analysis.spend(totals)
    variance = analysis.variance(spend, s["budget"])
    items = analysis.needs_review_items(s["transactions"], s["labels"])
    ids = [i for i, label in enumerate(s["labels"]) if label == NEEDS_REVIEW]
    return {
        "rows": [
            {"category": c, "actual": money(spend[c]), "budget": money(s["budget"][c]),
             "variance": money(variance[c]), "over_budget": variance[c] > 0}
            for c in BUDGET_CATEGORIES
        ],
        "income": money(totals[INCOME]),
        "savings": money(analysis.savings(totals)),
        "transfers": money(-totals[categorise.TRANSFER]),
        "needs_review": {
            "items": [{"id": i, "date": t.date.isoformat(), "description": t.description,
                       "amount": money(t.amount)} for i, t in zip(ids, items)],
            "total": money(sum((t.amount for t in items), Decimal("0"))),
            "spend": money(analysis.needs_review_total(totals)),
        },
        "assignable_categories": [c for c in CATEGORIES if c != NEEDS_REVIEW],
        "transaction_count": len(s["transactions"]),
        "memory": {**user_state.summary(), "month": s["month"]},
    }


def _read_statement(csv_text: str) -> list:
    """Parse an uploaded statement with the size and row limits; raises ApiError(400)."""
    if len(csv_text) > MAX_CSV_CHARS:
        raise ApiError(400, "The file is too large (limit 1 MB).")
    try:
        transactions = parse_csv_text(csv_text)
    except ValueError as e:
        raise ApiError(400, f"Could not read the statement: {e}") from e
    if not transactions:
        raise ApiError(400, "The statement has no transactions.")
    if len(transactions) > MAX_ROWS:
        raise ApiError(400, f"Too many transactions ({len(transactions)}); the limit is {MAX_ROWS}.")
    try:
        analysis.statement_month(transactions)  # one month per statement, so each month counts once
    except ValueError as e:
        raise ApiError(400, str(e)) from e
    return transactions


def _remember(save_budget: bool) -> None:
    """Write the current budget (optional) and this month's savings to the local memory."""
    s = _STATE
    savings = analysis.savings(analysis.totals_by_category(s["transactions"], s["labels"]))
    try:
        if save_budget:
            user_state.save_budget(s["budget"])
        user_state.record_month(s["month"], savings)
    except OSError as e:
        raise ApiError(500, f"Could not save your data ({Path(user_state.STATE_PATH).name}): "
                            f"{type(e).__name__}.") from e


def _coach_payload() -> dict:
    """The Coach's analysis of the current statement. A failure here never fails the analysis:
    the cards' figures, verdicts and merchant groups come from Python either way."""
    s = _STATE
    try:
        result = coach(s["transactions"], s["labels"], s["budget"])
    except Exception as e:  # the totals are already computed and saved: show them anyway
        logging.warning("Coach failed: %s", type(e).__name__)
        return {"summary": None, "cards": coach_cards(s["transactions"], s["labels"], s["budget"]),
                "steps": [], "finished": False, "numbers_checked": 0, "unverified_numbers": [],
                "error": "The Coach could not run this time. Your figures are not affected; "
                         "click Analyse to try again."}
    return {"summary": result.summary, "cards": result.cards,
            "steps": describe_steps(result.tool_calls), "finished": result.finished,
            "numbers_checked": result.numbers_checked,
            "unverified_numbers": result.unverified_numbers, "error": result.error}


@app.post("/api/preview")
def api_preview(req: PreviewRequest):
    """What would be sent to the AI for each row. No model call, nothing stored."""
    rows = []
    for t in _read_statement(req.csv):
        sent = privacy.anonymise(t.description)
        rows.append({"original": t.description, "sent": sent, "masked": sent != t.description})
    return {"rows": rows, "masked_count": sum(r["masked"] for r in rows)}


@app.post("/api/analyse")
def api_analyse(req: AnalyseRequest):
    transactions = _read_statement(req.csv)
    budget = _parse_budget(req.budget)
    labels = _model_call(categorise.categorise, transactions)
    _STATE.clear()
    _STATE.update(transactions=transactions, labels=labels, budget=budget,
                  month=analysis.statement_month(transactions))
    _remember(save_budget=True)
    return {**_analysis_payload(), "coach": _coach_payload()}


@app.post("/api/review")
def api_review(req: ReviewRequest):
    s = _require_state()
    if not 0 <= req.id < len(s["transactions"]):
        raise ApiError(400, "No such transaction.")
    if s["labels"][req.id] != NEEDS_REVIEW:
        raise ApiError(400, "Only transactions marked 'Needs review' can be reassigned.")
    if req.category not in CATEGORIES or req.category == NEEDS_REVIEW:
        raise ApiError(400, f"Choose one of: {', '.join(c for c in CATEGORIES if c != NEEDS_REVIEW)}.")
    tx = s["transactions"][req.id]
    if categorise.check_signs([req.category], [tx]) != [req.category]:
        direction = "money in" if tx.amount > 0 else "money out"
        raise ApiError(400, f"{req.category!r} does not fit a transaction of {money(tx.amount)} "
                            f"({direction}). Pick another category, for example 'Other'.")
    s["labels"][req.id] = req.category
    _remember(save_budget=False)  # a review can change savings: keep the stored month in step
    return _analysis_payload()


@app.post("/api/ask")
def api_ask(req: AskRequest):
    s = _require_state()
    question = req.question.strip()
    if not question or len(question) > MAX_QUESTION_CHARS:
        raise ApiError(400, f"Write a question of 1 to {MAX_QUESTION_CHARS} characters.")
    history = _parse_history(req.history)  # used for this call only, never stored
    result = _model_call(answer_question, question, s["transactions"], s["labels"], s["budget"],
                         history)
    return {
        "answer": result.answer,
        "warning": bool(result.unverified_numbers),
        "unverified_numbers": result.unverified_numbers,
        "finished": result.finished,
        "tools_used": [c["name"] for c in result.tool_calls],
        "steps": describe_steps(result.tool_calls),
        "numbers_checked": result.numbers_checked,
    }


@app.get("/api/memory")
def api_memory():
    return user_state.summary()


@app.post("/api/reset")
def api_reset():
    """Forget the saved budget and savings, and the analysis on screen."""
    try:
        user_state.reset()
    except OSError as e:
        raise ApiError(500, f"Could not delete your saved data: {type(e).__name__}.") from e
    _STATE.clear()
    return user_state.summary()


@app.get("/health")
def health():
    return {"ok": True}


FRONTEND_DIR = Path(__file__).resolve().parent.parent / "frontend"
app.mount("/", StaticFiles(directory=FRONTEND_DIR, html=True), name="frontend")

if __name__ == "__main__":
    import uvicorn

    load_dotenv()
    uvicorn.run(app, host="0.0.0.0", port=int(os.getenv("PORT", "8000")))
