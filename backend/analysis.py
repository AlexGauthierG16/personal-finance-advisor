"""All totals, variances and savings, computed in code (Decimal only, never the model).

Sign convention: totals keep the statement's signs (expenses negative, income positive).
`spend` and `variance` work with spend as positive numbers; variance = actual - budget,
so positive means over budget.
"""
import re
from decimal import ROUND_HALF_UP, Decimal

from backend import privacy
from backend.categorise import CATEGORIES, INCOME, NEEDS_REVIEW, TRANSFER

ZERO = Decimal("0")
NOT_SPENDING = (INCOME, TRANSFER, NEEDS_REVIEW)
CENT = Decimal("0.01")
HABIT_MIN_COUNT = 3

# Order and ticket numbers, removed so that repeat visits to one merchant group together.
_MARKED_NUMBER = re.compile(r"(?:#|\bN\.)\s*\d[\w/-]*", re.IGNORECASE)  # "#12", "N. 12"
_ORDER_NUMBER = re.compile(r"\b(ORDER|ORDINE|TICKET|BIGLIETTO)\s+\d[\w/-]*", re.IGNORECASE)
LONG_NUMBER_DIGITS = 4  # any word with this many digits is taken to be a reference


def totals_by_category(transactions, categories) -> dict[str, Decimal]:
    """Signed total per category; `categories[i]` is the label of `transactions[i]`."""
    if len(categories) != len(transactions):
        raise ValueError(f"{len(categories)} labels for {len(transactions)} transactions")
    totals = {c: ZERO for c in CATEGORIES}
    for tx, cat in zip(transactions, categories):
        if cat not in totals:
            raise ValueError(f"unknown category {cat!r}")
        totals[cat] += tx.amount
    return totals


def check_totals(totals, transactions) -> None:
    """Raise if the category totals do not add up to the statement total."""
    statement = sum((t.amount for t in transactions), ZERO)
    by_category = sum(totals.values(), ZERO)
    if by_category != statement:
        raise ValueError(f"categories sum to {by_category}, statement sums to {statement}")


def needs_review_total(totals) -> Decimal:
    """Amount (signed) on lines the model was unsure about, reported separately."""
    return -totals.get(NEEDS_REVIEW, ZERO)


def spend(totals) -> dict[str, Decimal]:
    """Positive spend per category; excludes income, own-account transfers and Needs review."""
    return {c: -v for c, v in totals.items() if c not in NOT_SPENDING}


def variance(actual, budget) -> dict[str, Decimal]:
    """actual - budget per category (positive = over budget); missing side counts as 0."""
    return {c: actual.get(c, ZERO) - budget.get(c, ZERO) for c in {*actual, *budget}}


def savings(totals) -> Decimal:
    """Income minus expenses, excluding transfers to own account.

    Needs review lines count as expenses (conservative); see needs_review_total.
    """
    expenses = sum((-v for c, v in totals.items() if c not in (INCOME, TRANSFER)), ZERO)
    return totals.get(INCOME, ZERO) - expenses


def needs_review_items(transactions, categories) -> list:
    """The transactions labelled "Needs review", in statement order."""
    if len(categories) != len(transactions):
        raise ValueError(f"{len(categories)} labels for {len(transactions)} transactions")
    return [t for t, c in zip(transactions, categories) if c == NEEDS_REVIEW]


def transactions_in_category(transactions, categories, category) -> list:
    """The transactions labelled with `category`, in statement order."""
    if category not in CATEGORIES:
        raise ValueError(f"unknown category {category!r}")
    if len(categories) != len(transactions):
        raise ValueError(f"{len(categories)} labels for {len(transactions)} transactions")
    return [t for t, c in zip(transactions, categories) if c == category]


def statement_month(transactions) -> str:
    """The month ("YYYY-MM") a statement covers; raises ValueError if it covers none or several."""
    months = sorted({f"{t.date.year:04d}-{t.date.month:02d}" for t in transactions})
    if not months:
        raise ValueError("The statement has no transactions.")
    if len(months) > 1:
        shown = ", ".join(months[:6]) + (" ..." if len(months) > 6 else "")
        raise ValueError(f"This statement covers {len(months)} months ({shown}). "
                         "Upload one month at a time so each month is counted once.")
    return months[0]


def _merchant(description: str) -> str:
    """The anonymised description without order/ticket numbers, upper case ("" if nothing is left).

    Short numbers that are not marked as references (a house number) are kept.
    """
    text = _MARKED_NUMBER.sub("", privacy.anonymise(description))
    text = _ORDER_NUMBER.sub(r"\1", text)
    words = [w for w in text.split() if sum(ch.isdigit() for ch in w) < LONG_NUMBER_DIGITS]
    return " ".join(words).upper()


def habit_cost(transactions, categories) -> list[dict]:
    """Per merchant with three or more purchases: {merchant, count, total, average, per_year}.

    Spending only (money out; no Income, own-account transfers or Needs review). Amounts are
    positive Decimals: total is this month's, average is total / count rounded half up to the
    cent, per_year is total x 12. Largest total first.
    """
    if len(categories) != len(transactions):
        raise ValueError(f"{len(categories)} labels for {len(transactions)} transactions")
    amounts: dict[str, list[Decimal]] = {}
    for tx, category in zip(transactions, categories):
        if tx.amount < 0 and category not in NOT_SPENDING:
            merchant = _merchant(tx.description)
            if merchant:
                amounts.setdefault(merchant, []).append(-tx.amount)
    habits = []
    for merchant, spent in amounts.items():
        if len(spent) >= HABIT_MIN_COUNT:
            total = sum(spent, ZERO)
            habits.append({"merchant": merchant, "count": len(spent), "total": total,
                           "average": (total / len(spent)).quantize(CENT, rounding=ROUND_HALF_UP),
                           "per_year": total * 12})
    return sorted(habits, key=lambda h: (-h["total"], h["merchant"]))
