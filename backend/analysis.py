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
CHALLENGE_MIN_COUNT = 2
IDEA_MIN_SAVING = Decimal("5")  # smaller monthly savings are not worth suggesting
IDEAS_PER_CATEGORY = 3
WATCH_SHARE = Decimal("0.9")  # "watch" from this share of the budget used
NO_SAVING_OPTION = ("Rent",)  # fixed cost: "one payment less" is not advice
OVER, WATCH, DOING_WELL = "over", "watch", "doing well"
NO_MERCHANT = "(NO MERCHANT NAME)"

# Order and ticket numbers, removed so that repeat visits to one merchant group together.
_MARKED_NUMBER = re.compile(r"(?:#|\bN\.)\s*\d[\w/-]*", re.IGNORECASE)  # "#12", "N. 12"
_ORDER_NUMBER = re.compile(r"\b(ORDER|ORDINE|TICKET|BIGLIETTO)\s+\d[\w/-]*", re.IGNORECASE)
LONG_NUMBER_DIGITS = 4  # any word with this many digits is taken to be a reference
_PLACEHOLDER = re.compile(r"\[(?:IBAN|EMAIL|CF|PHONE|CARD|NAME)\]")  # what privacy.py puts in
# Words that are not part of a merchant's name when they end it: order wording, and the labels
# left behind once the number or placeholder after them is gone.
_TRAILING = re.compile(r"(?:^|\s+)(?:ORDINE|ORDER|INVIATO\s+A|CARTA|IBAN|CF|TEL\.?)$")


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
    """The merchant name in an anonymised description, upper case ("" if nothing is left).

    Removed: order/ticket numbers, masked placeholders, and trailing order words or labels.
    Short numbers that are not marked as references (a house number) are kept.
    """
    text = _MARKED_NUMBER.sub("", privacy.anonymise(description))
    text = _ORDER_NUMBER.sub(r"\1", text)
    text = _PLACEHOLDER.sub(" ", text)
    words = [w for w in text.split() if sum(ch.isdigit() for ch in w) < LONG_NUMBER_DIGITS]
    name, previous = " ".join(words).upper(), None
    while name != previous:  # "X ORDINE INVIATO A" loses one ending at a time
        previous, name = name, _TRAILING.sub("", name)
    return name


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


def _unit(lines) -> str:
    """What to call one line of a group: a bank statement cannot tell a "visit" apart.

    Read from the full descriptions, because the merchant name no longer says "order".
    """
    if any(t.amount > 0 for t in lines):
        return "transaction"  # the group includes money back
    ordered = any(re.search(r"\b(ORDER|ORDINE)\b", t.description, re.IGNORECASE) for t in lines)
    return "order" if ordered else "purchase"


def merchant_breakdown(transactions, categories, category) -> list[dict]:
    """One category's transactions per merchant: {merchant, count, unit, total}.

    total is the net spend (positive), so the groups add up to spend()[category].
    Largest total first.
    """
    lines: dict[str, list] = {}
    for tx in transactions_in_category(transactions, categories, category):
        lines.setdefault(_merchant(tx.description) or NO_MERCHANT, []).append(tx)
    groups = [{"merchant": m, "count": len(txs), "unit": _unit(txs),
               "total": -sum((t.amount for t in txs), ZERO)}
              for m, txs in lines.items()]
    return sorted(groups, key=lambda g: (-g["total"], g["merchant"]))


def challenge_saving(transactions, categories) -> list[dict]:
    """What one fewer purchase saves, per spending category and merchant bought from twice or more.

    {category, merchant, count, saving, per_year}: saving is this month's average purchase
    (rounded half up to the cent), per_year is that saving x 12. Money out only; no Rent.
    Ordered by category, then by the merchant's total, largest first.
    """
    if len(categories) != len(transactions):
        raise ValueError(f"{len(categories)} labels for {len(transactions)} transactions")
    amounts: dict[tuple, list[Decimal]] = {}
    for tx, category in zip(transactions, categories):
        if tx.amount < 0 and category not in NOT_SPENDING + NO_SAVING_OPTION:
            merchant = _merchant(tx.description)
            if merchant:
                amounts.setdefault((category, merchant), []).append(-tx.amount)
    options = []
    ordered = sorted(amounts.items(),
                     key=lambda kv: (CATEGORIES.index(kv[0][0]), -sum(kv[1], ZERO), kv[0][1]))
    for (category, merchant), spent in ordered:
        if len(spent) >= CHALLENGE_MIN_COUNT:
            saving = (sum(spent, ZERO) / len(spent)).quantize(CENT, rounding=ROUND_HALF_UP)
            options.append({"category": category, "merchant": merchant, "count": len(spent),
                            "saving": saving, "per_year": saving * 12})
    return options


def idea_options(transactions, categories) -> list[dict]:
    """The challenge_saving options worth suggesting: per category, the (up to) three repeat
    merchants with the biggest total this month, leaving out savings under 5 a month.
    """
    chosen, per_category = [], {}
    for option in challenge_saving(transactions, categories):  # biggest total first
        category = option["category"]
        if option["saving"] >= IDEA_MIN_SAVING and per_category.get(category, 0) < IDEAS_PER_CATEGORY:
            per_category[category] = per_category.get(category, 0) + 1
            chosen.append(option)
    return chosen


def category_verdict(actual: Decimal, budget: Decimal, category: str) -> str:
    """"over" above budget; "watch" from 90% of it (never for Rent); else "doing well"."""
    if actual > budget:
        return OVER
    if category != "Rent" and actual > 0 and actual >= budget * WATCH_SHARE:
        return WATCH
    return DOING_WELL
