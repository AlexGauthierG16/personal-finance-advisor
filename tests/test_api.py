import json
from decimal import Decimal as D
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend import llm, main
from backend.categorise import CATEGORIES, read_labels
from backend.parser import parse_csv

DATA = Path(__file__).resolve().parent.parent / "data"
SEPT_CSV = (DATA / "sample_sept.csv").read_text(encoding="utf-8")
BUDGET = {"Groceries": "200.00", "Rent": "650.00", "Eating out": "120.00"}

client = TestClient(main.app)


@pytest.fixture(autouse=True)
def clean_state():
    main._STATE.clear()
    yield
    main._STATE.clear()


@pytest.fixture
def labels():
    txs = parse_csv(DATA / "sample_sept.csv")
    return read_labels(DATA / "sample_sept_labels.csv", txs)


def model_answer(labels):
    return json.dumps({"categories": [{"id": i, "category": c} for i, c in enumerate(labels)]})


def fake_categoriser(monkeypatch, raw):
    monkeypatch.setattr(llm, "categorise_with_model", lambda txs, cats: raw)


def fake_agent(monkeypatch, replies):
    calls = []

    def fake(messages, tools):
        calls.append(json.loads(json.dumps(messages)))
        return replies[len(calls) - 1]
    monkeypatch.setattr(llm, "chat_with_tools", fake)
    return calls


def analyse(csv=SEPT_CSV, budget=BUDGET):
    return client.post("/api/analyse", json={"csv": csv, "budget": budget})


@pytest.fixture
def analysed(monkeypatch, labels):
    fake_categoriser(monkeypatch, model_answer(labels))
    r = analyse()
    assert r.status_code == 200
    return r.json()


def row(payload, category):
    return next(r for r in payload["rows"] if r["category"] == category)


def tool_call(name, args="{}"):
    return {"content": None, "tool_calls": [{"id": "c1", "name": name, "arguments": args}]}


def text(t):
    return {"content": t, "tool_calls": []}


def no_key(monkeypatch):
    monkeypatch.setattr(llm, "load_dotenv", lambda *a, **k: None)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_MODEL", raising=False)


# ---------------------------------------------------------------- /api/analyse

def test_analyse_numbers(analysed):
    p = analysed
    assert p["transaction_count"] == 25
    g = row(p, "Groceries")
    assert (g["actual"], g["budget"], g["variance"], g["over_budget"]) == ("208.10", "200.00", "8.10", True)
    e = row(p, "Eating out")
    assert (e["actual"], e["variance"], e["over_budget"]) == ("107.80", "-12.20", False)
    r = row(p, "Rent")
    assert (r["variance"], r["over_budget"]) == ("0.00", False)
    t = row(p, "Transport")  # no budget given -> 0.00, spend shows as over
    assert (t["actual"], t["budget"], t["variance"]) == ("43.40", "0.00", "43.40")
    assert p["income"] == "1100.00"
    assert p["savings"] == "-27.18"
    assert p["transfers"] == "100.00"
    assert {r["category"] for r in p["rows"]} == {"Rent", "Groceries", "Eating out", "Transport",
                                                  "Subscriptions", "Shopping", "Other"}


def test_analyse_needs_review(analysed):
    nr = analysed["needs_review"]
    assert nr["total"] == "-37.90"
    assert nr["spend"] == "37.90"
    assert [(i["id"], i["description"], i["amount"]) for i in nr["items"]] == [
        (9, "PAYPAL *XYZ", "-15.00"), (13, "POS 4421", "-14.00"), (21, "POS 7730", "-8.90")]
    assert "Needs review" not in analysed["assignable_categories"]
    assert set(analysed["assignable_categories"]) == set(CATEGORIES) - {"Needs review"}


def test_analyse_broken_model_answer_is_all_needs_review(monkeypatch):
    fake_categoriser(monkeypatch, "not json {")
    r = analyse()
    assert r.status_code == 200
    assert r.json()["needs_review"]["total"] == "-127.18"
    assert len(r.json()["needs_review"]["items"]) == 25


def test_analyse_replaces_previous_state(monkeypatch, labels):
    fake_categoriser(monkeypatch, model_answer(labels))
    analyse()
    csv2 = "date,description,amount\n2025-10-01,SALARY,500.00\n2025-10-02,MYSTERY,-5.00\n"
    fake_categoriser(monkeypatch, json.dumps({"categories": [{"id": 0, "category": "Income"}]}))
    r = analyse(csv2, {})
    assert r.status_code == 200
    assert r.json()["transaction_count"] == 2
    assert r.json()["needs_review"]["total"] == "-5.00"  # missing id 1 -> Needs review


def test_analyse_bad_csv(monkeypatch):
    fake_categoriser(monkeypatch, "{}")
    r = analyse("date,description,amount\n01/09/2025,SHOP,-1.00\n")
    assert r.status_code == 400
    assert "line 2" in r.json()["error"]


@pytest.mark.parametrize("csv", ["date,description,amount\n", "", "date,description\n2025-09-01,X\n"])
def test_analyse_empty_or_malformed_csv(csv):
    assert analyse(csv).status_code == 400


def test_analyse_too_many_rows():
    rows = "".join(f"2025-09-01,SHOP {i},-1.00\n" for i in range(301))
    r = analyse("date,description,amount\n" + rows)
    assert r.status_code == 400
    assert "300" in r.json()["error"]


def test_analyse_too_large():
    r = analyse("date,description,amount\n" + "x" * 1_000_001)
    assert r.status_code == 400


@pytest.mark.parametrize("budget", [
    {"Rent": "-1"}, {"Rent": "abc"}, {"Rent": "NaN"}, {"Rent": None}, {"Fun money": "10"},
    {"Income": "10"}, {"Rent": True},
])
def test_analyse_bad_budget(monkeypatch, budget):
    fake_categoriser(monkeypatch, "{}")
    r = analyse(budget=budget)
    assert r.status_code == 400
    assert "error" in r.json()


def test_analyse_missing_key_is_a_clear_error(monkeypatch):
    no_key(monkeypatch)
    r = analyse()
    assert r.status_code == 503
    assert "OPENAI_API_KEY" in r.json()["error"]
    assert main._STATE == {}


def test_analyse_other_model_failure(monkeypatch):
    def boom(txs, cats):
        raise ConnectionError("secret-detail")
    monkeypatch.setattr(llm, "categorise_with_model", boom)
    r = analyse()
    assert r.status_code == 502
    assert "secret-detail" not in r.json()["error"]


# ---------------------------------------------------------------- /api/review

def review(id, category):
    return client.post("/api/review", json={"id": id, "category": category})


def test_review_recomputes(analysed):
    r = review(9, "Shopping")  # PAYPAL *XYZ, -15.00
    assert r.status_code == 200
    p = r.json()
    assert row(p, "Shopping")["actual"] == "83.99"     # 68.99 + 15.00
    assert p["needs_review"]["total"] == "-22.90"
    assert p["needs_review"]["spend"] == "22.90"
    assert [i["id"] for i in p["needs_review"]["items"]] == [13, 21]
    assert p["savings"] == "-27.18"
    assert row(p, "Shopping")["variance"] == "83.99"   # no Shopping budget


def test_review_all_three_leaves_nothing_to_review(analysed):
    review(9, "Shopping")
    review(13, "Other")
    p = review(21, "Eating out").json()
    assert p["needs_review"]["items"] == []
    assert p["needs_review"]["total"] == "0.00"
    assert row(p, "Eating out")["actual"] == "116.70"  # 107.80 + 8.90


@pytest.mark.parametrize("id,category", [
    (99, "Shopping"), (-1, "Shopping"), (0, "Shopping"),   # out of range / already labelled
    (9, "Fun money"), (9, "Needs review"),
    (9, "Income"),                                          # negative amount can't be Income
])
def test_review_rejected(analysed, id, category):
    r = review(id, category)
    assert r.status_code == 400
    assert "error" in r.json()
    # state unchanged: the line is still waiting for review
    assert main._STATE["labels"][9] == "Needs review"


def test_review_without_analysis():
    assert review(0, "Shopping").status_code == 409


# ---------------------------------------------------------------- /api/ask

def ask(question="How are my savings?"):
    return client.post("/api/ask", json={"question": question})


def test_ask_verified_answer(monkeypatch, analysed):
    calls = fake_agent(monkeypatch, [tool_call("savings"), text("Your savings are -27.18 EUR.")])
    r = ask()
    assert r.status_code == 200
    body = r.json()
    assert body["answer"] == "Your savings are -27.18 EUR."
    assert body["warning"] is False
    assert body["unverified_numbers"] == []
    assert body["finished"] is True
    assert body["tools_used"] == ["savings"]
    assert len(calls) == 2


def test_ask_invented_number_gets_warning(monkeypatch, analysed):
    fake_agent(monkeypatch, [tool_call("savings"), text("Savings are -27.18 but save 150.00 more.")])
    body = ask().json()
    assert body["warning"] is True
    assert body["unverified_numbers"] == ["150.00"]
    assert body["answer"].startswith("Warning")
    assert "Savings are -27.18 but save 150.00 more." in body["answer"]


def test_ask_accepts_numbers_from_the_question(monkeypatch, analysed):
    fake_agent(monkeypatch, [tool_call("variance"), text("Groceries are 8.10 over your 200.")])
    body = ask("Is 200 enough for groceries?").json()
    assert body["warning"] is False


def test_ask_uses_reviewed_labels(monkeypatch, analysed):
    review(9, "Shopping")
    calls = fake_agent(monkeypatch, [tool_call("totals_by_category"), text("Shopping is -83.99.")])
    body = ask().json()
    assert body["warning"] is False
    tool_msg = [m for m in calls[1] if m["role"] == "tool"][0]
    assert json.loads(tool_msg["content"])["totals"]["Shopping"] == "-83.99"


def test_ask_step_limit_reported(monkeypatch, analysed):
    fake_agent(monkeypatch, [tool_call("savings")] * 5)
    body = ask().json()
    assert body["finished"] is False
    assert "5 steps" in body["answer"]


def test_ask_without_analysis():
    assert ask().status_code == 409


@pytest.mark.parametrize("question", ["", "   ", "x" * 1001])
def test_ask_bad_question(analysed, question):
    r = ask(question)
    assert r.status_code == 400
    assert "error" in r.json()


def test_ask_missing_key(monkeypatch, analysed):
    no_key(monkeypatch)
    r = ask()
    assert r.status_code == 503
    assert "OPENAI_API_KEY" in r.json()["error"]


def test_ask_other_model_failure(monkeypatch, analysed):
    def boom(messages, tools):
        raise TimeoutError("secret-detail")
    monkeypatch.setattr(llm, "chat_with_tools", boom)
    r = ask()
    assert r.status_code == 502
    assert "secret-detail" not in r.json()["error"]


# ---------------------------------------------------------------- static files

def test_page_and_assets_are_served():
    assert client.get("/health").json() == {"ok": True}
    page = client.get("/")
    assert page.status_code == 200 and "<html" in page.text
    assert client.get("/app.js").status_code == 200
    assert client.get("/style.css").status_code == 200


# ---------------------------------------------------------------- /api/preview and privacy

PRIVATE_CSV = (DATA / "sample_private.csv").read_text(encoding="utf-8")


def preview(csv=SEPT_CSV):
    return client.post("/api/preview", json={"csv": csv})


def forbid_model(monkeypatch):
    def boom(*args, **kwargs):
        raise AssertionError("the model must not be called")
    monkeypatch.setattr(llm, "categorise_with_model", boom)
    monkeypatch.setattr(llm, "chat_with_tools", boom)


def test_preview_shows_original_and_what_is_sent(monkeypatch):
    forbid_model(monkeypatch)
    r = preview(PRIVATE_CSV)
    assert r.status_code == 200
    body = r.json()
    assert len(body["rows"]) == 16
    assert body["masked_count"] == 10
    second = body["rows"][1]
    assert second == {"original": "BONIFICO DA ROSSI MARIO CAUSALE PAGAMENTO LEZIONI",
                      "sent": "BONIFICO DA [NAME] CAUSALE PAGAMENTO LEZIONI", "masked": True}
    first = body["rows"][0]
    assert first == {"original": "ESSELUNGA MILANO LORENTEGGIO",
                     "sent": "ESSELUNGA MILANO LORENTEGGIO", "masked": False}
    assert all("amount" not in row and "date" not in row for row in body["rows"])


def test_preview_of_a_clean_statement_masks_nothing(monkeypatch):
    forbid_model(monkeypatch)
    body = preview().json()
    assert body["masked_count"] == 0
    assert len(body["rows"]) == 25


def test_preview_creates_no_state(monkeypatch):
    forbid_model(monkeypatch)
    preview(PRIVATE_CSV)
    assert main._STATE == {}


@pytest.mark.parametrize("csv", ["date,description,amount\n01/09/2025,SHOP,-1.00\n",
                                 "date,description,amount\n", "", "x" * 1_000_001])
def test_preview_rejects_bad_statements(csv):
    r = preview(csv)
    assert r.status_code == 400
    assert "error" in r.json()


def test_preview_too_many_rows():
    rows = "".join(f"2025-09-01,SHOP {i},-1.00\n" for i in range(301))
    assert preview("date,description,amount\n" + rows).status_code == 400


def test_analyse_sends_only_anonymised_descriptions(monkeypatch):
    sent = []

    def capture(descriptions, categories):
        sent.append(descriptions)
        return "not json"
    monkeypatch.setattr(llm, "categorise_with_model", capture)
    r = analyse(PRIVATE_CSV, {})
    assert r.status_code == 200
    assert sent[0][1] == "BONIFICO DA [NAME] CAUSALE PAGAMENTO LEZIONI"
    assert all(type(d) is str for d in sent[0])
    joined = " ".join(sent[0]).upper()
    for secret in ["ROSSI", "BIANCHI", "VERDI", "IT60X0542811101000000123456", "5555555555554444",
                   "BNCNNA90A41F205Q", "EXAMPLE.COM"]:
        assert secret not in joined
    # the user's own view keeps the original text
    items = r.json()["needs_review"]["items"]
    assert items[1]["description"] == "BONIFICO DA ROSSI MARIO CAUSALE PAGAMENTO LEZIONI"


# ---------------------------------------------------------------- the agent's steps

def test_ask_returns_the_steps_in_order(monkeypatch, analysed):
    fake_agent(monkeypatch, [tool_call("savings"),
                             tool_call("list_transactions", '{"category": "Eating out"}'),
                             text("Savings are -27.18; eating out was -107.80.")])
    body = ask().json()
    assert body["steps"] == [
        {"step": 1, "tool": "savings", "arguments": {}, "label": "savings",
         "summary": "savings -27.18, with 37.90 in Needs review counted as spending", "ok": True},
        {"step": 2, "tool": "list_transactions", "arguments": {"category": "Eating out"},
         "label": "list_transactions(Eating out)", "summary": "7 transactions, total -107.80", "ok": True},
    ]
    assert body["tools_used"] == ["savings", "list_transactions"]
    assert body["numbers_checked"] == 2
    assert body["warning"] is False and body["finished"] is True


def test_ask_unknown_tool_is_a_failed_step_not_an_api_error(monkeypatch, analysed):
    fake_agent(monkeypatch, [tool_call("delete_everything"), text("I cannot do that.")])
    r = ask()
    assert r.status_code == 200
    (step,) = r.json()["steps"]
    assert step["ok"] is False and step["tool"] == "delete_everything"
    assert r.json()["numbers_checked"] == 0


def test_ask_invented_number_is_counted_and_flagged(monkeypatch, analysed):
    fake_agent(monkeypatch, [tool_call("savings"), text("Savings -27.18, save 150.00 more.")])
    body = ask().json()
    assert body["warning"] is True
    assert body["numbers_checked"] == 2
    assert body["unverified_numbers"] == ["150.00"]


def test_ask_without_tools_has_no_steps(monkeypatch, analysed):
    fake_agent(monkeypatch, [text("I can only look at your statement.")])
    body = ask().json()
    assert body["steps"] == [] and body["tools_used"] == []


def test_ask_step_limit_reports_unfinished_with_its_steps(monkeypatch, analysed):
    fake_agent(monkeypatch, [tool_call("savings")] * 5)
    body = ask().json()
    assert body["finished"] is False
    assert [s["step"] for s in body["steps"]] == [1, 2, 3, 4, 5]


def test_ask_quoting_the_budget_is_verified(monkeypatch, analysed):
    fake_agent(monkeypatch, [tool_call("variance"),
                             text("Eating out: 107.80 spent against a 120.00 budget, 12.20 under.")])
    body = ask().json()
    assert body["warning"] is False
    assert body["unverified_numbers"] == []
    assert body["numbers_checked"] == 3


# ---------------------------------------------------------------- memory: budget and savings

from backend import user_state  # noqa: E402

OCT_CSV = (DATA / "sample_oct.csv").read_text(encoding="utf-8")
TWO_MONTHS = "date,description,amount\n2025-09-30,SHOP A,-1.00\n2025-10-01,SHOP B,-2.00\n"
SAVED_BUDGET = {"Rent": "650.00", "Groceries": "200.00", "Eating out": "120.00", "Transport": "0.00",
                "Subscriptions": "0.00", "Shopping": "0.00", "Other": "0.00"}


def memory():
    r = client.get("/api/memory")
    assert r.status_code == 200
    return r.json()


def oct_labels(descriptions):
    """October has no labels file: salary is Income, the savings transfer is a transfer, rest Other.
    Hand result: savings = 1100.00 - (1266.67 - 150.00) = -16.67."""
    return model_answer([
        "Income" if d.startswith("BONIFICO STIPENDIO")
        else "Transfer to own account" if d.startswith("TRASFERIMENTO") else "Other"
        for d in descriptions])


def fake_october(monkeypatch):
    monkeypatch.setattr(llm, "categorise_with_model", lambda descriptions, categories: oct_labels(descriptions))


def test_memory_is_empty_at_first():
    assert memory() == {"budget": None, "saved_so_far": "0.00", "months": 0, "by_month": {}}


def test_analyse_saves_the_budget_and_the_month(analysed):
    assert analysed["memory"] == {"budget": SAVED_BUDGET, "saved_so_far": "-27.18", "months": 1,
                                  "by_month": {"2025-09": "-27.18"}, "month": "2025-09"}
    assert memory() == {k: v for k, v in analysed["memory"].items() if k != "month"}
    on_disk = json.loads(user_state.STATE_PATH.read_text(encoding="utf-8"))
    assert on_disk["months"] == {"2025-09": "-27.18"} and on_disk["budget"] == SAVED_BUDGET


def test_same_month_twice_counts_once_and_an_edited_budget_is_saved(monkeypatch, labels):
    fake_categoriser(monkeypatch, model_answer(labels))
    analyse(budget=BUDGET)
    r = analyse(budget={**BUDGET, "Rent": "700.00"})
    assert r.status_code == 200
    m = memory()
    assert m["months"] == 1 and m["saved_so_far"] == "-27.18"
    assert m["budget"]["Rent"] == "700.00" and m["budget"]["Groceries"] == "200.00"


def test_two_different_months_add_up(monkeypatch, labels):
    fake_categoriser(monkeypatch, model_answer(labels))
    analyse()
    fake_october(monkeypatch)
    r = analyse(OCT_CSV)
    assert r.status_code == 200
    assert r.json()["memory"]["month"] == "2025-10"
    m = memory()
    assert m["saved_so_far"] == "-43.85"                    # -27.18 + -16.67
    assert m["months"] == 2
    assert m["by_month"] == {"2025-09": "-27.18", "2025-10": "-16.67"}
    analyse(OCT_CSV)                                        # October again: still counted once
    assert memory()["saved_so_far"] == "-43.85" and memory()["months"] == 2


def test_a_review_that_changes_savings_updates_the_month(analysed):
    assert memory()["saved_so_far"] == "-27.18"
    r = review(9, "Transfer to own account")               # PAYPAL -15.00 no longer counts as spending
    assert r.status_code == 200
    assert r.json()["savings"] == "-12.18"                  # 1100.00 - (1127.18 - 15.00)
    assert r.json()["memory"]["by_month"] == {"2025-09": "-12.18"}
    assert memory()["saved_so_far"] == "-12.18" and memory()["months"] == 1
    review(13, "Shopping")                                  # stays spending: figure unchanged
    assert memory()["saved_so_far"] == "-12.18"


def test_a_review_that_keeps_savings_leaves_the_month_alone(analysed):
    review(9, "Shopping")
    assert memory()["saved_so_far"] == "-27.18"


def test_a_statement_spanning_two_months_is_refused(monkeypatch):
    forbid_model(monkeypatch)
    for call in (lambda: analyse(TWO_MONTHS), lambda: preview(TWO_MONTHS)):
        r = call()
        assert r.status_code == 400
        error = r.json()["error"]
        assert "2025-09" in error and "2025-10" in error and "2 months" in error
    assert memory()["months"] == 0 and memory()["budget"] is None
    assert main._STATE == {}


def test_failed_analyses_save_nothing(monkeypatch):
    fake_categoriser(monkeypatch, "{}")
    assert analyse("date,description,amount\n01/09/2025,SHOP,-1.00\n").status_code == 400
    assert analyse(budget={"Rent": "-1"}).status_code == 400

    def boom(descriptions, categories):
        raise ConnectionError("down")
    monkeypatch.setattr(llm, "categorise_with_model", boom)
    assert analyse().status_code == 502
    assert memory() == {"budget": None, "saved_so_far": "0.00", "months": 0, "by_month": {}}
    assert not user_state.STATE_PATH.exists()


def test_a_missing_api_key_saves_nothing(monkeypatch):
    no_key(monkeypatch)
    assert analyse().status_code == 503
    assert memory() == {"budget": None, "saved_so_far": "0.00", "months": 0, "by_month": {}}
    assert not user_state.STATE_PATH.exists()


def test_a_write_failure_is_a_clear_error_not_a_crash(monkeypatch, labels):
    fake_categoriser(monkeypatch, model_answer(labels))

    def disk_full(*args, **kwargs):
        raise OSError("disk full")
    monkeypatch.setattr(user_state, "record_month", disk_full)
    r = analyse()
    assert r.status_code == 500
    assert "save" in r.json()["error"].lower()


def test_reset_clears_the_memory_and_the_analysis(analysed):
    assert memory()["months"] == 1
    r = client.post("/api/reset")
    assert r.status_code == 200
    assert r.json() == {"budget": None, "saved_so_far": "0.00", "months": 0, "by_month": {}}
    assert memory() == r.json()
    assert not user_state.STATE_PATH.exists()
    assert main._STATE == {}
    assert review(9, "Shopping").status_code == 409         # nothing to review: and nothing re-saved
    assert ask().status_code == 409
    assert memory()["months"] == 0


def test_analysing_again_after_a_reset_starts_from_zero(monkeypatch, labels):
    fake_categoriser(monkeypatch, model_answer(labels))
    analyse()
    client.post("/api/reset")
    assert analyse().status_code == 200
    assert memory()["months"] == 1 and memory()["saved_so_far"] == "-27.18"


def test_reset_with_nothing_saved_is_fine():
    r = client.post("/api/reset")
    assert r.status_code == 200 and r.json()["months"] == 0


def test_the_saved_history_never_reaches_the_model(monkeypatch, labels):
    fake_categoriser(monkeypatch, model_answer(labels))
    analyse()
    fake_october(monkeypatch)
    analyse(OCT_CSV)
    calls = fake_agent(monkeypatch, [tool_call("savings"), text("Savings are -16.67.")])
    body = ask().json()
    assert body["warning"] is False
    sent = json.dumps(calls)
    assert "-16.67" in sent                                  # this month's own figure, as before
    for private in ["-43.85", "-27.18", "2025-09", "2025-10", "saved_so_far", "by_month", "user_state"]:
        assert private not in sent, private


def test_the_running_total_is_not_part_of_what_categorising_sends(monkeypatch):
    sent = []

    def capture(descriptions, categories):
        sent.append(descriptions)
        return oct_labels(descriptions)
    monkeypatch.setattr(llm, "categorise_with_model", capture)
    user_state.record_month("2025-08", D("123.45"))
    analyse(OCT_CSV)
    assert "123.45" not in json.dumps(sent)


# ---------------------------------------------------------------- the Coach

ANALYSIS = {"good": "Rent is on budget.", "fix": "Cancel something worth 150.00.",
            "categories": [{"category": "Eating out", "analysis": "Eating out was 107.80.",
                            "ideas": [{"merchant": "GLOVO", "action": "One delivery less."}]}]}


def analyse_with_coach(monkeypatch, labels, replies=None, csv=SEPT_CSV):
    fake_categoriser(monkeypatch, model_answer(labels))
    both = {"content": None, "tool_calls": [{"id": n, "name": n, "arguments": "{}"}
                                            for n in ("variance", "challenge_saving")]}
    calls = fake_agent(monkeypatch, replies or [both, text(json.dumps(ANALYSIS))])
    return analyse(csv), calls


def card_of(coach_payload, category):
    return next(c for c in coach_payload["cards"] if c["category"] == category)


def test_analyse_returns_the_structured_coach(monkeypatch, labels):
    r, calls = analyse_with_coach(monkeypatch, labels)
    assert r.status_code == 200
    assert len(calls) == 2                                   # one Coach run
    c = r.json()["coach"]
    assert set(c) == {"summary", "cards", "steps", "finished", "numbers_checked",
                      "unverified_numbers", "error"}
    assert c["summary"] == {"good": ANALYSIS["good"], "fix": ANALYSIS["fix"],
                            "unverified_numbers": ["150.00"], "numbers_checked": 1}
    assert [x["category"] for x in c["cards"]] == list(main.BUDGET_CATEGORIES)
    e = card_of(c, "Eating out")
    assert set(e) == {"category", "verdict", "actual", "budget", "variance", "merchants", "analysis",
                      "ideas", "unverified_numbers", "numbers_checked"}
    assert (e["ideas"][0]["saving"], e["ideas"][0]["per_year"]) == ("18.93", "227.16")
    assert card_of(c, "Groceries")["verdict"] == "over"
    assert [s["tool"] for s in c["steps"]] == ["variance", "challenge_saving"]
    assert c["finished"] is True and c["error"] is None
    assert c["unverified_numbers"] == ["150.00"]


@pytest.mark.parametrize("failure", [RuntimeError("secret-detail"), ConnectionError("secret-detail")])
def test_a_coach_failure_keeps_the_analysis_and_the_python_cards(monkeypatch, labels, failure):
    fake_categoriser(monkeypatch, model_answer(labels))

    def boom(messages, tools):
        raise failure
    monkeypatch.setattr(llm, "chat_with_tools", boom)
    r = analyse()
    assert r.status_code == 200
    assert row(r.json(), "Groceries")["actual"] == "208.10"
    c = r.json()["coach"]
    assert c["summary"] is None and c["steps"] == [] and c["error"]
    assert card_of(c, "Groceries")["verdict"] == "over" and card_of(c, "Groceries")["merchants"]
    assert all(x["analysis"] is None and x["ideas"] == [] for x in c["cards"])
    assert "secret-detail" not in json.dumps(r.json())
    assert memory()["months"] == 1


def test_failed_categorisation_never_starts_the_coach(monkeypatch):
    calls = fake_agent(monkeypatch, [])

    def boom(descriptions, categories):
        raise ConnectionError("down")
    monkeypatch.setattr(llm, "categorise_with_model", boom)
    assert analyse().status_code == 502
    assert calls == []


def test_review_does_not_run_the_coach_again(monkeypatch, labels):
    _, calls = analyse_with_coach(monkeypatch, labels)
    r = review(9, "Shopping")
    assert r.status_code == 200 and "coach" not in r.json()
    assert len(calls) == 2


def test_the_coach_sees_no_personal_data_dates_or_history(monkeypatch):
    user_state.record_month("2025-08", D("123.45"))
    monkeypatch.setattr(llm, "categorise_with_model",
                        lambda descriptions, categories: model_answer(["Other"] * len(descriptions)))
    everything = ["habit_cost", "challenge_saving", "totals_by_category", "variance", "savings",
                  "needs_review_items"]
    asks = [{"id": n, "name": n, "arguments": "{}"} for n in everything]
    asks.append({"id": "list", "name": "list_transactions", "arguments": '{"category": "Other"}'})
    calls = fake_agent(monkeypatch, [{"content": None, "tool_calls": asks}, text("{}")])
    assert analyse(PRIVATE_CSV, BUDGET).status_code == 200
    sent = json.dumps(calls).upper()
    assert "[NAME]" in sent                                  # the tools did return the lines
    for secret in ["ROSSI", "BIANCHI", "VERDI", "IT60X0542811101000000123456", "5555555555554444",
                   "BNCNNA90A41F205Q", "EXAMPLE.COM", "2025-", "123.45", "SAVED_SO_FAR", "BY_MONTH"]:
        assert secret not in sent, secret


def test_page_has_the_coach_under_the_chart():
    page = client.get("/").text
    assert page.index('id="chart"') < page.index("Your Coach") < page.index('id="review"')
    assert "For categorising, amounts and dates are never sent" in page


def test_page_has_the_coach_summary_cards_and_detail_dialog():
    page, script, style = (client.get(u).text for u in ("/", "/app.js", "/style.css"))
    for part in ['id="coach-summary"', 'id="coach-cards"', '<dialog id="coach-detail"',
                 'id="detail-merchants"', 'id="detail-ideas"', 'id="detail-close"']:
        assert part in page, part
    assert "showModal()" in script and "a year" in script and 'id="coach-tips"' not in page
    for verdict in ["verdict-good", "verdict-watch", "verdict-over"]:
        assert "." + verdict in style, verdict


# ---------------------------------------------------------------- the chat bubble

def test_page_has_a_floating_chat_instead_of_the_ask_section():
    page = client.get("/").text
    assert "5. Ask a question" not in page and '<section id="ask"' not in page
    assert page.index("</main>") < page.index('id="chat-toggle"')      # outside the page flow
    panel = page[page.index('id="chat-panel"'):page.index("<script")]
    for part in ['id="chat-log"', 'id="ask-form"', 'id="question"', "Where can I save 50 euros this month?",
                 "Am I over budget on eating out?", "What are my biggest expenses?"]:
        assert part in panel, part
    script = client.get("/app.js").text
    assert '"/api/ask"' in script
    assert "Analyse a statement first" in script


# ---------------------------------------------------------------- the clean page

def test_page_has_no_explanations_or_agent_steps_only_badges():
    page, script, style = (client.get(u).text for u in ("/", "/app.js", "/style.css"))
    for gone in ["How the Coach got these", "How the agent got", "<details", "Starting values",
                 "Ask about your own spending", "Upload your bank statement", "Columns:",
                 "Variance = actual", "Written by the AI", "only you see this",
                 "never added twice", "Pick the right category"]:
        assert gone not in page + script, gone
    assert "✓ verified" in script and "⚠ unverified numbers" in script
    assert page.count('class="note"') == 1                    # the one privacy line
    note = page[page.index('class="note"'):].split("</p>")[0]
    assert "amounts and dates are never sent" in note
    assert "Coach and chat also see" in note and "amounts" in note.split("Coach and chat")[1]
    assert "52rem" not in style                               # no narrow centred column
    assert page.index('class="results-grid"') < page.index('id="rows"') < page.index('id="chart"')


# ---------------------------------------------------------------- page layout

def test_page_layout_top_row_and_masked_only_preview():
    page, script, style = (client.get(u).text for u in ("/", "/app.js", "/style.css"))
    assert "max-width: 1400px" in style and "margin: 0 auto" in style
    # statement and budget share the first row; the preview comes after it
    assert (page.index('class="top-grid"') < page.index('id="h-upload"') < page.index('id="h-budget"')
            < page.index('id="analyse-btn"') < page.index('id="preview"') < page.index('id="results"'))
    preview = page[page.index('id="preview"'):page.index('id="results"')]
    assert 'id="preview-toggle"' in preview and 'class="note"' in preview
    assert "Show all ${" in script


# ---------------------------------------------------------------- compact cards, one badge, €

def test_page_coach_has_one_badge_progress_bars_and_the_euro_sign():
    page, script, style = (client.get(u).text for u in ("/", "/app.js", "/style.css"))
    assert 'id="coach-check"' in page
    assert "EUR" not in page
    with_code = [line.strip() for line in script.splitlines() if "EUR" in line]
    assert with_code and all(line.startswith(".replace(/") for line in with_code)   # only to replace it
    assert "card-bar" in script and ".card-bar" in style
    card_code = script[script.index("function coachCard("):script.index("function openDetail(")]
    assert "saving" not in card_code.lower() and "idea" not in card_code.lower()


# ---------------------------------------------------------------- chat memory

def ask_with(history, question="and groceries?"):
    return client.post("/api/ask", json={"question": question, "history": history})


def sent_turns(messages):
    return [(m["role"], m["content"]) for m in messages if m["role"] != "system"]


def test_ask_passes_the_history_to_the_model(monkeypatch, analysed):
    calls = fake_agent(monkeypatch, [text("ok")])
    history = [{"question": "Am I over on eating out?", "answer": "No."}]
    assert ask_with(history).status_code == 200
    assert sent_turns(calls[0]) == [("user", "Am I over on eating out?"), ("assistant", "No."),
                                    ("user", "and groceries?")]


def test_only_the_latest_turns_are_read_and_sent(monkeypatch, analysed):
    calls = fake_agent(monkeypatch, [text("ok")])
    history = ["junk older than the cap"] + [{"question": f"q{c}", "answer": "a"} for c in "abcdef"]
    assert ask_with(history).status_code == 200
    assert len(sent_turns(calls[0])) == 13


@pytest.mark.parametrize("history", [
    "text", {"question": "q", "answer": "a"}, None, ["text"], [{"question": "q"}],
    [{"question": "q", "answer": ""}], [{"question": 5, "answer": "a"}],
    [{"question": "  ", "answer": "a"}],
])
def test_badly_formed_history_is_refused_without_a_model_call(monkeypatch, analysed, history):
    forbid_model(monkeypatch)
    r = ask_with(history)
    assert r.status_code == 400 and "history" in r.json()["error"].lower()


def test_the_server_remembers_no_conversation_even_after_reset(monkeypatch, labels):
    fake_categoriser(monkeypatch, model_answer(labels))
    analyse()
    calls = fake_agent(monkeypatch, [text("first")])
    ask_with([], "remember the word pineapple")
    calls = fake_agent(monkeypatch, [text("ok")])
    ask_with([], "second")
    assert sent_turns(calls[0]) == [("user", "second")]
    client.post("/api/reset")
    assert ask_with([]).status_code == 409                   # nothing left to ask about
    fake_agent(monkeypatch, [text("{}")])
    analyse()
    calls = fake_agent(monkeypatch, [text("ok")])
    assert ask("third").status_code == 200                   # no history key at all
    assert sent_turns(calls[0]) == [("user", "third")]
    assert "pineapple" not in json.dumps(calls)


def test_page_has_a_new_chat_button():
    page, script = client.get("/").text, client.get("/app.js").text
    panel = page[page.index('id="chat-panel"'):page.index("<script")]
    assert 'id="new-chat"' in panel and "New chat" in panel
    assert "history: chatMemory.history()" in script
    assert "The AI no longer sees the messages above." in script
