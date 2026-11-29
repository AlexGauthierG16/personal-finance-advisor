from datetime import date
from decimal import Decimal as D
from pathlib import Path

import pytest

from backend.analysis import (
    check_totals, habit_cost, needs_review_items, needs_review_total, savings, spend,
    totals_by_category, transactions_in_category, variance,
)
from backend.categorise import CATEGORIES, read_labels
from backend.parser import Transaction, parse_csv

DATA = Path(__file__).resolve().parent.parent / "data"

# Hand-computed from sample_sept.csv + sample_sept_labels.csv (signed: expenses negative).
SEPT_TOTALS = {
    "Rent": D("-650.00"),
    "Groceries": D("-208.10"),      # Esselunga 126.70 + Carrefour 81.40
    "Eating out": D("-107.80"),     # Glovo 56.80 + bars 51.00
    "Transport": D("-43.40"),
    "Subscriptions": D("-10.99"),
    "Shopping": D("-68.99"),
    "Income": D("1100.00"),
    "Transfer to own account": D("-100.00"),
    "Other": D("0.00"),
    "Needs review": D("-37.90"),    # 15.00 + 14.00 + 8.90
}
SEPT_STATEMENT_SUM = D("-127.18")   # 1100.00 - 1227.18
SEPT_SAVINGS = D("-27.18")          # 1100.00 - (1227.18 - 100.00 transfer)


@pytest.fixture
def sept():
    txs = parse_csv(DATA / "sample_sept.csv")
    labels = read_labels(DATA / "sample_sept_labels.csv", txs)
    return txs, labels


def test_labels_file_shape(sept):
    txs, labels = sept
    assert len(labels) == len(txs) == 25
    assert labels.count("Needs review") == 3
    assert set(labels) <= set(CATEGORIES)


def test_totals_by_category(sept):
    totals = totals_by_category(*sept)
    assert totals == SEPT_TOTALS
    assert list(totals) == list(CATEGORIES)
    assert all(isinstance(v, D) for v in totals.values())
    assert sum(totals.values()) == SEPT_STATEMENT_SUM


def test_check_totals_ok_and_tampered(sept):
    txs, labels = sept
    totals = totals_by_category(txs, labels)
    check_totals(totals, txs)  # no error
    totals["Groceries"] += D("0.01")
    with pytest.raises(ValueError):
        check_totals(totals, txs)


def test_unknown_category_raises(sept):
    txs, labels = sept
    with pytest.raises(ValueError):
        totals_by_category(txs, labels[:-1] + ["Fun money"])


def test_label_count_mismatch_raises(sept):
    txs, labels = sept
    with pytest.raises(ValueError):
        totals_by_category(txs, labels[:-1])


def test_read_labels_mismatch_raises(sept, tmp_path):
    txs, _ = sept
    p = tmp_path / "bad.csv"
    p.write_text("date,description,category\n2025-09-01,SOMETHING ELSE,Income\n", encoding="utf-8")
    with pytest.raises(ValueError):
        read_labels(p, txs)


def test_needs_review_reported_separately(sept):
    totals = totals_by_category(*sept)
    assert needs_review_total(totals) == D("37.90")


def test_savings_excludes_transfer(sept):
    txs, labels = sept
    totals = totals_by_category(txs, labels)
    assert savings(totals) == SEPT_SAVINGS
    totals["Transfer to own account"] = D("-999.00")
    assert savings(totals) == SEPT_SAVINGS


def test_spend_is_positive_and_excludes_non_spending(sept):
    s = spend(totals_by_category(*sept))
    assert s["Groceries"] == D("208.10")
    assert "Income" not in s and "Transfer to own account" not in s and "Needs review" not in s


def test_variance_positive_means_over_budget():
    actual = {"Groceries": D("208.10"), "Rent": D("650.00"), "Eating out": D("107.80"),
              "Shopping": D("68.99")}
    budget = {"Groceries": D("200.00"), "Rent": D("650.00"), "Eating out": D("120.00"),
              "Transport": D("40.00")}
    v = variance(actual, budget)
    assert v["Groceries"] == D("8.10")
    assert v["Rent"] == D("0.00")
    assert v["Eating out"] == D("-12.20")
    assert v["Shopping"] == D("68.99")      # spend with no budget
    assert v["Transport"] == D("-40.00")    # budget with no spend
    assert all(isinstance(x, D) for x in v.values())


def test_hand_made_transactions():
    txs = [Transaction(__import__("datetime").date(2025, 1, 1), "X", D("-0.10")),
           Transaction(__import__("datetime").date(2025, 1, 2), "Y", D("-0.20"))]
    totals = totals_by_category(txs, ["Other", "Other"])
    assert totals["Other"] == D("-0.30")  # exact, no float error


def test_needs_review_items(sept):
    txs, labels = sept
    items = needs_review_items(txs, labels)
    assert [(t.description, t.amount) for t in items] == [
        ("PAYPAL *XYZ", D("-15.00")),
        ("POS 4421", D("-14.00")),
        ("POS 7730", D("-8.90")),
    ]
    assert sum((t.amount for t in items), D("0")) == D("-37.90")


def test_transactions_in_category(sept):
    txs, labels = sept
    groceries = transactions_in_category(txs, labels, "Groceries")
    assert len(groceries) == 6
    assert sum((t.amount for t in groceries), D("0")) == D("-208.10")
    assert transactions_in_category(txs, labels, "Other") == []


def test_transactions_in_category_unknown_raises(sept):
    txs, labels = sept
    with pytest.raises(ValueError):
        transactions_in_category(txs, labels, "Fun money")


# --- habit_cost: merchants seen three or more times ---

def made(*rows):
    """Transactions from (description, amount) pairs."""
    return [Transaction(date(2025, 1, 1), d, D(a)) for d, a in rows]


def habits_of(*rows, label="Shopping"):
    return habit_cost(made(*rows), [label] * len(rows))


def test_habit_cost_sept_by_hand(sept):
    # Esselunga 42.30+35.80+48.60, Carrefour 27.45+31.20+22.75, Glovo 18.50+21.90+16.40
    assert habit_cost(*sept) == [
        {"merchant": "ESSELUNGA MILANO LORENTEGGIO", "count": 3, "total": D("126.70"),
         "average": D("42.23"), "per_year": D("1520.40")},
        {"merchant": "CARREFOUR EXPRESS MILANO", "count": 3, "total": D("81.40"),
         "average": D("27.13"), "per_year": D("976.80")},
        {"merchant": "GLOVO ORDER", "count": 3, "total": D("56.80"),
         "average": D("18.93"), "per_year": D("681.60")},
    ]


def test_habit_cost_needs_three_visits():
    assert habits_of(("BAR", "-1.00"), ("BAR", "-1.00")) == []


@pytest.mark.parametrize("descriptions", [
    ("GLOVO ORDER 10231", "GLOVO ORDER 7", "glovo  order 10312"),
    ("SHOP ORDINE 12", "SHOP ORDINE 13", "SHOP ORDINE"),
    ("ATM TICKET N. 5", "ATM TICKET 66", "ATM TICKET #777"),
    ("TRENO BIGLIETTO 1A2", "TRENO BIGLIETTO 99", "TRENO BIGLIETTO"),
    ("CINEMA #12", "CINEMA # 13", "CINEMA"),
    ("POS BAR 4421", "POS BAR 20251103", "POS BAR AB1234CD"),
])
def test_habit_cost_removes_order_and_ticket_numbers(descriptions):
    (habit,) = habits_of(*((d, "-2.00") for d in descriptions))
    assert habit["count"] == 3 and habit["total"] == D("6.00")
    assert not any(ch.isdigit() for ch in habit["merchant"])


def test_habit_cost_keeps_short_numbers_that_are_not_references():
    (habit,) = habits_of(*[("TABACCHERIA VIA PADOVA 12", "-2.00")] * 3)
    assert habit["merchant"] == "TABACCHERIA VIA PADOVA 12"


def test_habit_cost_counts_spending_only():
    rows = made(*[("SALARY", "10.00")] * 3, *[("SAVINGS", "-10.00")] * 3,
                *[("POS", "-10.00")] * 3, *[("SHOP REFUND", "5.00")] * 3,
                ("SHOP", "-1.00"), ("SHOP", "-1.00"), ("SHOP", "5.00"))
    labels = (["Income"] * 3 + ["Transfer to own account"] * 3 + ["Needs review"] * 3
              + ["Other"] * 3 + ["Shopping", "Shopping", "Other"])
    assert habit_cost(rows, labels) == []


def test_habit_cost_average_rounds_half_a_cent_up():
    (habit,) = habits_of(*[("BAR", "-0.03")] * 2, *[("BAR", "-0.02")] * 2)  # 0.10 / 4 = 0.025
    assert habit["average"] == D("0.03")
    assert all(isinstance(habit[k], D) for k in ("total", "average", "per_year"))


def test_habit_cost_sorts_by_total_then_name():
    rows = [("B", "-1.00")] * 3 + [("C", "-2.00")] * 3 + [("A", "-1.00")] * 3
    assert [h["merchant"] for h in habits_of(*rows)] == ["C", "A", "B"]


def test_habit_cost_merchants_are_anonymised():
    (habit,) = habits_of(*[("AMAZON MARIA.VERDI@EXAMPLE.COM CARTA 5555555555554444", "-3.00")] * 3)
    assert habit["merchant"] == "AMAZON [EMAIL] CARTA [CARD]"


def test_habit_cost_label_count_mismatch_raises(sept):
    txs, labels = sept
    with pytest.raises(ValueError):
        habit_cost(txs, labels[:-1])
