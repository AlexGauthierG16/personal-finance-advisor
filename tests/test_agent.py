import copy
import json
from decimal import Decimal as D
from pathlib import Path

import pytest

from backend import agent, llm
from backend.categorise import CATEGORIES, read_labels
from backend.parser import parse_csv

DATA = Path(__file__).resolve().parent.parent / "data"
BUDGET = {"Groceries": D("200.00"), "Rent": D("650.00"), "Eating out": D("120.00")}


@pytest.fixture
def sept():
    txs = parse_csv(DATA / "sample_sept.csv")
    return txs, read_labels(DATA / "sample_sept_labels.csv", txs)


def call(name, args="{}", id="c1"):
    return {"id": id, "name": name, "arguments": args}


def say(text):
    return {"content": text, "tool_calls": []}


def ask(tool_calls):
    return {"content": None, "tool_calls": tool_calls}


class FakeModel:
    """Scripted stand-in for llm.chat_with_tools. `script` is a list of replies, or a callable."""

    def __init__(self, monkeypatch, script):
        self.script = script
        self.calls = []  # deep copies of (messages, tools) per model call
        monkeypatch.setattr(llm, "chat_with_tools", self)

    def __call__(self, messages, tools):
        self.calls.append((copy.deepcopy(messages), tools))
        if callable(self.script):
            return self.script(len(self.calls))
        return self.script[len(self.calls) - 1]


def run(sept, question="How am I doing?", budget=BUDGET):
    txs, labels = sept
    return agent.answer_question(question, txs, labels, budget)


def tool_results(messages):
    return [json.loads(m["content"]) for m in messages if m["role"] == "tool"]


def test_tool_then_answer(monkeypatch, sept):
    fake = FakeModel(monkeypatch, [ask([call("savings")]), say("Your savings are -27.18 EUR.")])
    result = run(sept)
    assert result.answer == "Your savings are -27.18 EUR."
    assert result.finished is True
    assert len(fake.calls) == 2
    assert [c["name"] for c in result.tool_calls] == ["savings"]
    second_messages = fake.calls[1][0]
    assert second_messages[-1]["role"] == "tool"
    assert "-27.18" in second_messages[-1]["content"]
    assert second_messages[-1]["tool_call_id"] == "c1"
    assert any(m["role"] == "user" and m["content"] == "How am I doing?" for m in second_messages)


def test_stops_after_five_steps(monkeypatch, sept):
    fake = FakeModel(monkeypatch, lambda n: ask([call("savings", id=f"c{n}")]))
    result = run(sept)
    assert len(fake.calls) == 5
    assert result.finished is False
    assert "5" in result.answer
    assert len(result.tool_calls) == 5


def test_answer_on_fifth_step_is_accepted(monkeypatch, sept):
    script = [ask([call("savings", id=f"c{i}")]) for i in range(4)] + [say("done: -27.18")]
    FakeModel(monkeypatch, script)
    result = run(sept)
    assert result.finished is True and result.answer == "done: -27.18"


def test_unknown_tool_does_not_crash(monkeypatch, sept):
    fake = FakeModel(monkeypatch, [ask([call("delete_everything")]), say("I cannot do that.")])
    result = run(sept)
    assert result.answer == "I cannot do that."
    (res,) = tool_results(fake.calls[1][0])
    assert "unknown tool" in res["error"]
    assert result.tool_calls[0]["name"] == "delete_everything"


@pytest.mark.parametrize("args", ["not json", "[1, 2]", "null"])
def test_bad_arguments_do_not_crash(monkeypatch, sept, args):
    fake = FakeModel(monkeypatch, [ask([call("list_transactions", args)]), say("ok")])
    assert run(sept).answer == "ok"
    (res,) = tool_results(fake.calls[1][0])
    assert "error" in res


def test_list_transactions_unknown_category_is_an_error(monkeypatch, sept):
    fake = FakeModel(monkeypatch, [ask([call("list_transactions", '{"category": "Fun money"}')]), say("ok")])
    run(sept)
    (res,) = tool_results(fake.calls[1][0])
    assert "error" in res


def test_list_transactions_result(monkeypatch, sept):
    fake = FakeModel(monkeypatch, [ask([call("list_transactions", '{"category": "Groceries"}')]), say("ok")])
    run(sept)
    (res,) = tool_results(fake.calls[1][0])
    assert len(res["transactions"]) == 6
    assert res["total"] == "-208.10"
    # no per-transaction date: dates are never sent to the model
    assert res["transactions"][0] == {"description": "ESSELUNGA MILANO LORENTEGGIO", "amount": "-42.30"}


def test_two_tool_calls_in_one_reply(monkeypatch, sept):
    fake = FakeModel(monkeypatch, [ask([call("savings", id="a"), call("needs_review_items", id="b")]), say("ok")])
    result = run(sept)
    tool_msgs = [m for m in fake.calls[1][0] if m["role"] == "tool"]
    assert [m["tool_call_id"] for m in tool_msgs] == ["a", "b"]
    assert [c["name"] for c in result.tool_calls] == ["savings", "needs_review_items"]
    assistant = [m for m in fake.calls[1][0] if m["role"] == "assistant"][0]
    assert [t["id"] for t in assistant["tool_calls"]] == ["a", "b"]


def test_needs_review_items_result(monkeypatch, sept):
    fake = FakeModel(monkeypatch, [ask([call("needs_review_items")]), say("ok")])
    run(sept)
    (res,) = tool_results(fake.calls[1][0])
    assert res["total"] == "-37.90"
    assert [t["description"] for t in res["items"]] == ["PAYPAL *XYZ", "POS 4421", "POS 7730"]


def test_totals_by_category_result(monkeypatch, sept):
    fake = FakeModel(monkeypatch, [ask([call("totals_by_category")]), say("ok")])
    run(sept)
    (res,) = tool_results(fake.calls[1][0])
    assert res["totals"]["Groceries"] == "-208.10"
    assert res["totals"]["Income"] == "1100.00"
    assert list(res["totals"]) == list(CATEGORIES)


def test_variance_result_positive_means_over(monkeypatch, sept):
    fake = FakeModel(monkeypatch, [ask([call("variance")]), say("ok")])
    run(sept)
    (res,) = tool_results(fake.calls[1][0])
    assert res["variance"]["Groceries"] == "8.10"       # 208.10 - 200.00
    assert res["variance"]["Rent"] == "0.00"
    assert res["variance"]["Eating out"] == "-12.20"    # 107.80 - 120.00


def test_variance_without_budget_is_an_error(monkeypatch, sept):
    fake = FakeModel(monkeypatch, [ask([call("variance")]), say("No budget set.")])
    run(sept, budget={})
    (res,) = tool_results(fake.calls[1][0])
    assert "budget" in res["error"]


def test_system_prompt_rules_and_tools(monkeypatch, sept):
    fake = FakeModel(monkeypatch, [say("hi")])
    run(sept)
    messages, tools = fake.calls[0]
    assert messages[0]["role"] == "system"
    prompt = messages[0]["content"]
    assert "tool result" in prompt                      # numbers only from tool results
    assert "own arithmetic" in prompt or "calculate" in prompt
    assert "cannot" in prompt or "can't" in prompt      # say so when data cannot answer
    assert "Needs review" in prompt
    assert all(c in prompt for c in CATEGORIES)
    names = [t["function"]["name"] for t in tools]
    assert names == ["totals_by_category", "variance", "savings", "needs_review_items", "list_transactions",
                     "habit_cost", "challenge_saving"]
    enum = next(t for t in tools if t["function"]["name"] == "list_transactions")["function"]["parameters"]["properties"]["category"]["enum"]
    assert tuple(enum) == CATEGORIES


def test_infrastructure_errors_propagate(monkeypatch, sept):
    def boom(messages, tools):
        raise RuntimeError("OPENAI_API_KEY is not set (put it in .env)")
    monkeypatch.setattr(llm, "chat_with_tools", boom)
    with pytest.raises(RuntimeError):
        run(sept)


def test_llm_chat_with_tools_missing_env(monkeypatch):
    monkeypatch.setattr(llm, "load_dotenv", lambda *a, **k: None)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_MODEL", raising=False)
    with pytest.raises(RuntimeError, match="OPENAI_API_KEY"):
        llm.chat_with_tools([{"role": "user", "content": "hi"}], [])


# --- number verification: every number in the final answer must appear in a tool result ---

def test_answer_with_numbers_from_tools_passes_unchanged(monkeypatch, sept):
    text = "You spent 208,10 on groceries and 650.00 on rent."  # tool results say -208.10 / -650.00
    FakeModel(monkeypatch, [ask([call("totals_by_category")]), say(text)])
    result = run(sept)
    assert result.unverified_numbers == []
    assert result.answer == text
    assert result.finished is True


def test_invented_number_gets_a_warning(monkeypatch, sept):
    text = "Your savings are -27.18 EUR, but you could save 150.00 more."
    FakeModel(monkeypatch, [ask([call("savings")]), say(text)])
    result = run(sept)
    assert result.unverified_numbers == ["150.00"]
    assert result.answer != text
    assert result.answer.startswith("Warning")
    assert "150.00" in result.answer.split("\n")[0]       # listed in the warning line
    assert "-27.18" not in result.answer.split("\n")[0]   # verified numbers are not listed
    assert text in result.answer                          # original answer is still included
    assert result.finished is True


def test_numbers_without_any_tool_call_are_unverified(monkeypatch, sept):
    FakeModel(monkeypatch, [say("You spent about 300 EUR.")])
    assert run(sept).unverified_numbers == ["300"]


def test_numbers_from_error_results_do_not_count(monkeypatch, sept):
    # the error text echoes the tool name, so "999" appears in a tool result - but only an error
    FakeModel(monkeypatch, [ask([call("delete_999")]), say("It is 999.")])
    assert run(sept).unverified_numbers == ["999"]


def test_amounts_and_description_numbers_from_tool_results_pass(monkeypatch, sept):
    text = "You paid 42.30 at Esselunga; POS 4421 needs review."
    FakeModel(monkeypatch, [ask([call("list_transactions", '{"category": "Groceries"}', id="a"),
                                 call("needs_review_items", id="b")]), say(text)])
    assert run(sept).unverified_numbers == []


def test_list_markers_and_trailing_punctuation_are_ignored(monkeypatch, sept):
    text = "1. Rent: 650.00\n2. Groceries: 208.10."
    FakeModel(monkeypatch, [ask([call("totals_by_category")]), say(text)])
    assert run(sept).unverified_numbers == []


def test_duplicates_are_listed_once(monkeypatch, sept):
    FakeModel(monkeypatch, [say("Try 150 or 150 or 75.")])
    assert run(sept).unverified_numbers == ["150", "75"]


def trace_with(**result):
    return [{"name": "t", "arguments": "{}", "result": result}]


@pytest.mark.parametrize("answer", [
    "208.10", "208,10", "-208.10", "€208.10", "EUR 208,10.", "(208.10)",
])
def test_same_value_different_formatting(answer):
    assert agent.unverified_numbers(answer, trace_with(total="-208.10")) == []


@pytest.mark.parametrize("answer", ["1,234.56", "1.234,56", "1234.56", "1234,56"])
def test_thousands_separators(answer):
    assert agent.unverified_numbers(answer, trace_with(total="1234.56")) == []


def test_near_miss_is_not_a_match():
    trace = trace_with(total="-208.10")
    assert agent.unverified_numbers("208.11", trace) == ["208.11"]
    assert agent.unverified_numbers("20.81", trace) == ["20.81"]
    assert agent.unverified_numbers("1,234.57", trace_with(total="1234.56")) == ["1,234.57"]


def test_trailing_zeros_do_not_matter():
    assert agent.unverified_numbers("208.1 and 208.100", trace_with(total="208.10")) == []


def test_no_numbers_means_nothing_to_verify():
    assert agent.unverified_numbers("You are under budget.", []) == []


# --- numbers the user typed in the question are accepted ---

def test_number_from_question_is_accepted():
    answer = "200 is lower than what you spent."
    assert agent.unverified_numbers(answer, [], "Is 200 too much for groceries?") == []
    assert agent.unverified_numbers(answer, [], "") == ["200"]


def test_question_number_formatting_and_other_numbers():
    q = "Can I afford 1.234,50 this month?"
    assert agent.unverified_numbers("1,234.50 is a lot; also 77.", [], q) == ["77"]


def test_question_number_accepted_end_to_end(monkeypatch, sept):
    FakeModel(monkeypatch, [ask([call("variance")]), say("Groceries are 8.10 over, so 200 is exceeded.")])
    result = run(sept, question="Is 200 too much for groceries?")
    assert result.unverified_numbers == []


def test_invented_number_still_flagged_with_question(monkeypatch, sept):
    FakeModel(monkeypatch, [ask([call("variance")]), say("200 is exceeded; try 150.00 instead.")])
    result = run(sept, question="Is 200 too much for groceries?")
    assert result.unverified_numbers == ["150.00"]


# --- student-focused system prompt ---

def test_system_prompt_is_for_students():
    p = agent.SYSTEM_PROMPT
    assert "student" in p and "tight budget" in p
    assert "5 sentences" in p
    assert "plain" in p                                   # plain language
    assert "concrete" in p and "own numbers" in p         # practical, based on their data
    assert "investment" in p                              # explicitly no investment advice
    assert "generic" in p                                 # no generic financial advice


def test_a_date_in_the_answer_is_flagged_because_dates_are_never_sent(monkeypatch, sept):
    FakeModel(monkeypatch, [ask([call("list_transactions", '{"category": "Groceries"}')]),
                            say("On 2025-09-02 you paid 42.30 at Esselunga.")])
    assert run(sept).unverified_numbers == ["2025", "09", "02"]


# --- the agent's work made visible: steps and numbers_checked ---

def steps_of(result):
    return agent.describe_steps(result.tool_calls)


def test_steps_in_order_with_tool_names_and_arguments(monkeypatch, sept):
    FakeModel(monkeypatch, [
        ask([call("totals_by_category", id="a")]),
        ask([call("list_transactions", '{"category": "Eating out"}', id="b")]),
        say("done"),
    ])
    assert steps_of(run(sept)) == [
        {"step": 1, "tool": "totals_by_category", "arguments": {}, "label": "totals_by_category",
         "summary": "9 categories with transactions", "ok": True},
        {"step": 2, "tool": "list_transactions", "arguments": {"category": "Eating out"},
         "label": "list_transactions(Eating out)", "summary": "7 transactions, total -107.80", "ok": True},
    ]


@pytest.mark.parametrize("name,args,summary", [
    ("variance", "{}", "7 categories, 4 over budget: Groceries, Shopping, Subscriptions, Transport"),
    ("savings", "{}", "savings -27.18, with 37.90 in Needs review counted as spending"),
    ("needs_review_items", "{}", "3 transactions, total -37.90"),
    ("list_transactions", '{"category": "Groceries"}', "6 transactions, total -208.10"),
    ("list_transactions", '{"category": "Other"}', "0 transactions, total 0.00"),
])
def test_step_summaries(monkeypatch, sept, name, args, summary):
    FakeModel(monkeypatch, [ask([call(name, args)]), say("ok")])
    (step,) = steps_of(run(sept))
    assert step["summary"] == summary
    assert step["ok"] is True


def test_two_tool_calls_in_one_reply_are_two_ordered_steps(monkeypatch, sept):
    FakeModel(monkeypatch, [ask([call("savings", id="a"), call("needs_review_items", id="b")]), say("ok")])
    steps = steps_of(run(sept))
    assert [(s["step"], s["tool"]) for s in steps] == [(1, "savings"), (2, "needs_review_items")]


def test_unknown_tool_step_is_marked_as_an_error(monkeypatch, sept):
    FakeModel(monkeypatch, [ask([call("delete_everything")]), say("no")])
    (step,) = steps_of(run(sept))
    assert step["ok"] is False
    assert step["summary"].startswith("error: unknown tool")
    assert step["tool"] == "delete_everything" and step["arguments"] == {}


def test_malformed_arguments_keep_the_raw_text(monkeypatch, sept):
    FakeModel(monkeypatch, [ask([call("list_transactions", "not json")]), say("no")])
    (step,) = steps_of(run(sept))
    assert step["ok"] is False
    assert step["arguments"] == "not json"
    assert step["label"] == "list_transactions"
    assert step["summary"].startswith("error:")


def test_unknown_category_and_missing_budget_are_error_steps(monkeypatch, sept):
    FakeModel(monkeypatch, [ask([call("list_transactions", '{"category": "Fun money"}', id="a"),
                                 call("variance", id="b")]), say("no")])
    steps = steps_of(run(sept, budget={}))
    assert [s["ok"] for s in steps] == [False, False]
    assert "Fun money" in steps[0]["summary"]
    assert "budget" in steps[1]["summary"]


def test_no_tool_calls_means_no_steps(monkeypatch, sept):
    FakeModel(monkeypatch, [say("I can only look at your statement.")])
    assert steps_of(run(sept)) == []


def test_step_limit_run_still_has_its_steps(monkeypatch, sept):
    FakeModel(monkeypatch, lambda n: ask([call("savings", id=f"c{n}")]))
    result = run(sept)
    assert result.finished is False
    assert [s["step"] for s in steps_of(result)] == [1, 2, 3, 4, 5]


def test_numbers_checked_counts_distinct_numbers(monkeypatch, sept):
    FakeModel(monkeypatch, [ask([call("savings")]), say("Savings -27.18; 37.90 is uncertain; again -27.18.")])
    result = run(sept)
    assert result.numbers_checked == 2
    assert result.unverified_numbers == []


def test_numbers_checked_zero_when_the_answer_has_no_numbers(monkeypatch, sept):
    FakeModel(monkeypatch, [say("You are under budget.")])
    assert run(sept).numbers_checked == 0


def test_numbers_checked_includes_invented_numbers(monkeypatch, sept):
    FakeModel(monkeypatch, [ask([call("savings")]), say("Savings -27.18 but save 150.00 more.")])
    result = run(sept)
    assert result.numbers_checked == 2
    assert result.unverified_numbers == ["150.00"]


def test_answer_numbers_ignores_list_markers():
    assert agent.answer_numbers("1. Rent 650.00\n2. Rent 650,00 and 12") == ["650.00", "650,00", "12"]


# --- the variance tool also returns actual and budget, so quoting them can be verified ---

def test_variance_result_includes_actual_and_budget(monkeypatch, sept):
    fake = FakeModel(monkeypatch, [ask([call("variance")]), say("ok")])
    run(sept)
    (res,) = tool_results(fake.calls[1][0])
    assert res["actual"]["Groceries"] == "208.10"
    assert res["budget"]["Groceries"] == "200.00"
    assert res["variance"]["Groceries"] == "8.10"
    assert res["actual"]["Eating out"] == "107.80" and res["budget"]["Eating out"] == "120.00"
    assert res["actual"]["Transport"] == "43.40" and res["budget"]["Transport"] == "0.00"   # no budget set
    assert set(res["actual"]) == set(res["budget"]) == set(res["variance"])


def test_quoting_actual_and_budget_from_variance_is_verified(monkeypatch, sept):
    FakeModel(monkeypatch, [ask([call("variance")]),
                            say("Groceries: 208.10 spent against a 200.00 budget, so 8.10 over. "
                                "Eating out: 107.80 against 120.00, so 12.20 under.")])
    result = run(sept)
    assert result.unverified_numbers == []
    assert result.numbers_checked == 6


def test_a_wrong_budget_figure_is_still_flagged(monkeypatch, sept):
    FakeModel(monkeypatch, [ask([call("variance")]), say("Groceries: 208.10 against a 250.00 budget.")])
    assert run(sept).unverified_numbers == ["250.00"]


# --- habit_cost as a tool ---

def test_habit_cost_tool_result(monkeypatch, sept):
    fake = FakeModel(monkeypatch, [ask([call("habit_cost")]), say("ok")])
    (step,) = steps_of(run(sept))
    (res,) = tool_results(fake.calls[1][0])
    assert res["habits"][2] == {"merchant": "GLOVO", "count": 3, "total": "56.80",
                                "average": "18.93", "per_year": "681.60"}
    assert len(res["habits"]) == 3
    assert not any(ch.isdigit() for ch in res["note"])     # a digit here would count as verified
    assert step["summary"] == "3 merchants seen three or more times" and step["ok"]


# --- challenge_saving as a tool, and the verdict in variance ---

def test_challenge_saving_tool_result(monkeypatch, sept):
    fake = FakeModel(monkeypatch, [ask([call("challenge_saving")]), say("ok")])
    (step,) = steps_of(run(sept))
    (res,) = tool_results(fake.calls[1][0])
    assert res["options"][2] == {"category": "Eating out", "merchant": "GLOVO", "purchases": 3,
                                 "saving_per_month": "18.93", "saving_per_year": "227.16"}
    assert not any(ch.isdigit() for ch in res["note"])
    assert step["summary"] == "5 saving options" and step["ok"]        # one is under 5 a month


def test_variance_result_carries_the_python_verdict(monkeypatch, sept):
    fake = FakeModel(monkeypatch, [ask([call("variance")]), say("ok")])
    run(sept)
    (res,) = tool_results(fake.calls[1][0])
    assert res["status"]["Groceries"] == "over"
    assert res["status"]["Eating out"] == "doing well"   # 107.80 of 120.00 is 89.8%
    assert res["status"]["Rent"] == "doing well"         # exactly on budget, but rent


# --- the Coach: the same loop with a fixed request, a structured analysis, the same number check ---

CATEGORY_ORDER = ["Rent", "Groceries", "Eating out", "Transport", "Subscriptions", "Shopping", "Other"]


def idea(merchant="GLOVO", action="Order one delivery less.", **extra):
    return {"merchant": merchant, "action": action, **extra}


def entry(category="Eating out", analysis="Eating out was 107.80.", ideas=None):
    return {"category": category, "analysis": analysis,
            "ideas": [idea()] if ideas is None else ideas}


def reply(*entries, good="Rent is on budget.", fix="Groceries are 8.10 over."):
    return json.dumps({"good": good, "fix": fix, "categories": list(entries) or [entry()]})


def coach(monkeypatch, sept, final, tools=("variance", "challenge_saving")):
    script = [ask([call(name, id=name) for name in tools])] if tools else []
    script.append(say(final))
    fake = FakeModel(monkeypatch, script)
    return agent.coach(*sept, BUDGET), fake


def card(result, category):
    return next(c for c in result.cards if c["category"] == category)


def test_coach_uses_the_same_loop_with_a_fixed_request(monkeypatch, sept):
    result, fake = coach(monkeypatch, sept, reply())
    messages, tools = fake.calls[0]
    assert messages == [{"role": "system", "content": agent.SYSTEM_PROMPT},
                        {"role": "user", "content": agent.COACH_REQUEST}]
    assert tools == agent.TOOLS
    assert [c["name"] for c in result.tool_calls] == ["variance", "challenge_saving"]
    assert result.finished and result.error is None


def test_coach_request_states_the_rules():
    r = agent.COACH_REQUEST
    for needed in ["variance", "habit_cost", "challenge_saving", "JSON", "good", "fix", "analysis",
                   "ideas", "merchant", "action", "one sentence", "status", "furthest over budget",
                   "this month", "exactly one fewer", "investment", "generic", "arithmetic",
                   "Do not write any saving"] + CATEGORY_ORDER:
        assert needed in r, needed


def test_coach_has_a_card_for_every_budget_category_with_python_figures(monkeypatch, sept):
    result, _ = coach(monkeypatch, sept, reply(entry(), entry("Fun money"), entry("Income")))
    assert [c["category"] for c in result.cards] == CATEGORY_ORDER
    e = card(result, "Eating out")
    assert (e["actual"], e["budget"], e["variance"], e["verdict"]) == ("107.80", "120.00", "-12.20", "doing well")
    assert e["merchants"][0] == {"merchant": "GLOVO", "count": 3, "unit": "order", "total": "56.80"}
    assert e["analysis"] == "Eating out was 107.80."
    assert card(result, "Rent")["analysis"] is None and card(result, "Rent")["ideas"] == []
    assert card(result, "Groceries")["verdict"] == "over"
    assert result.summary["good"] == "Rent is on budget." and result.summary["fix"] == "Groceries are 8.10 over."


def test_python_attaches_the_saving_and_ignores_the_models(monkeypatch, sept):
    sent = idea("glovo", saving="999.00", per_year="1.00")
    result, _ = coach(monkeypatch, sept, reply(entry(ideas=[sent])))
    assert card(result, "Eating out")["ideas"] == [{
        "merchant": "GLOVO", "action": "Order one delivery less.", "count": 3, "unit": "order",
        "saving": "18.93", "per_year": "227.16", "unverified_numbers": [], "numbers_checked": 0}]
    assert result.unverified_numbers == []


def test_ideas_that_match_no_saving_option_are_dropped(monkeypatch, sept):
    ideas = [idea("INVENTED BAR"), idea("BAR LUCE NAVIGLI"),     # one purchase: no option
             idea("ESSELUNGA MILANO LORENTEGGIO"),               # another category
             idea(action=""), {"merchant": "GLOVO"}, "junk",
             idea(), idea(action="Again."), idea("BAR BASSO MILANO", "Skip one coffee.")]
    result, _ = coach(monkeypatch, sept, reply(entry(ideas=ideas)))
    assert [(i["merchant"], i["saving"]) for i in card(result, "Eating out")["ideas"]] == [
        ("GLOVO", "18.93"), ("BAR BASSO MILANO", "11.75")]


def test_at_most_three_ideas_per_card(monkeypatch):
    from datetime import date
    from backend.parser import Transaction
    txs = [Transaction(date(2025, 1, 1), name, D("-6.00")) for name in "ABCD" for _ in range(2)]
    FakeModel(monkeypatch, [say(reply(entry(ideas=[idea(n, "Skip one.") for n in "ABCD"])))])
    result = agent.coach(txs, ["Eating out"] * 8, BUDGET)
    assert [i["merchant"] for i in card(result, "Eating out")["ideas"]] == ["A", "B", "C"]


def test_invented_numbers_are_flagged_where_they_are(monkeypatch, sept):
    final = reply(entry(analysis="You spent 777.00.", ideas=[idea(action="Skip 55 orders.")]),
                  entry("Groceries", "Groceries cost 208.10.", ideas=[]), fix="Save 888 now.")
    result, _ = coach(monkeypatch, sept, final)
    e = card(result, "Eating out")
    assert e["unverified_numbers"] == ["777.00"] and e["ideas"][0]["unverified_numbers"] == ["55"]
    g = card(result, "Groceries")
    assert g["unverified_numbers"] == [] and g["numbers_checked"] == 1
    assert result.summary["unverified_numbers"] == ["888"]
    assert result.unverified_numbers == ["888", "777.00", "55"]
    assert result.numbers_checked == 4


def test_coach_request_numbers_do_not_count_as_verified(monkeypatch, sept):
    monkeypatch.setattr(agent, "COACH_REQUEST", "Write about 41 and 43.")
    result, _ = coach(monkeypatch, sept, reply(entry(analysis="41 and 43."), good="ok", fix="ok"), tools=())
    assert card(result, "Eating out")["unverified_numbers"] == ["41", "43"]


def test_coach_accepts_json_in_a_code_fence(monkeypatch, sept):
    result, _ = coach(monkeypatch, sept, "```json\n" + reply() + "\n```")
    assert result.error is None and card(result, "Eating out")["ideas"]


def assert_python_cards_only(result):
    assert result.summary is None and result.error
    assert [c["category"] for c in result.cards] == CATEGORY_ORDER
    assert all(c["analysis"] is None and c["ideas"] == [] for c in result.cards)
    assert card(result, "Groceries")["actual"] == "208.10" and card(result, "Groceries")["merchants"]


@pytest.mark.parametrize("final", [
    "Here is my advice.", "[]", "{}", '{"good": "a", "fix": "b"}',
    '{"good": "", "fix": "b", "categories": []}', '{"good": 1, "fix": null, "categories": []}',
    '{"good": "a", "fix": "b", "categories": {}}', '{"good": NaN, "fix": "b", "categories": []}',
])
def test_coach_bad_output_keeps_the_python_cards(monkeypatch, sept, final):
    result, _ = coach(monkeypatch, sept, final)
    assert_python_cards_only(result)
    assert "format" in result.error


def test_coach_step_limit(monkeypatch, sept):
    fake = FakeModel(monkeypatch, lambda n: ask([call("savings", id=f"c{n}")]))
    result = agent.coach(*sept, BUDGET)
    assert len(fake.calls) == agent.MAX_STEPS
    assert result.finished is False and "steps" in result.error
    assert len(result.tool_calls) == agent.MAX_STEPS
    assert_python_cards_only(result)


def test_coach_empty_reply(monkeypatch, sept):
    result, _ = coach(monkeypatch, sept, "")
    assert result.finished is False and "empty" in result.error
    assert_python_cards_only(result)


# --- the card sentence, and which ideas come first ---

def test_variance_result_names_each_categorys_top_merchants(monkeypatch, sept):
    fake = FakeModel(monkeypatch, [ask([call("variance")]), say("ok")])
    run(sept)
    (res,) = tool_results(fake.calls[1][0])
    assert res["top_merchants"]["Eating out"] == [
        {"merchant": "GLOVO", "transactions": 3, "total": "56.80"},
        {"merchant": "BAR BASSO MILANO", "transactions": 2, "total": "23.50"},
        {"merchant": "BAR TICINESE", "transactions": 1, "total": "18.00"}]


def test_coach_request_asks_for_a_short_reason_and_the_euro_sign():
    r = agent.COACH_REQUEST
    for needed in ["short", "going well or what is not", "why", "top_merchants",
                   "Do not repeat the spent amount or the budget", "every merchant"]:
        assert needed in r, needed
    assert "€" in agent.SYSTEM_PROMPT and "never EUR" in agent.SYSTEM_PROMPT


@pytest.mark.parametrize("sentence,shown", [
    ("Eating out is 107.80 against a 120.00 budget.", False),
    ("You spent 107,80 of your 120 budget.", False),
    ("Well managed: 12.20 to spare this month.", True),
    ("Mostly Glovo orders, 56.80 of it.", True),
    ("Within your 120.00 budget, mostly Glovo.", True),
])
def test_a_card_sentence_that_only_repeats_the_card_is_hidden(monkeypatch, sept, sentence, shown):
    result, _ = coach(monkeypatch, sept, reply(entry(analysis=sentence)))
    assert card(result, "Eating out")["analysis"] == (sentence if shown else None)


def test_rent_exactly_on_budget_may_name_the_figure_once(monkeypatch, sept):
    result, _ = coach(monkeypatch, sept, reply(entry("Rent", "Right on your 650.00 budget.", ideas=[])))
    assert card(result, "Rent")["analysis"] == "Right on your 650.00 budget."


def test_ideas_are_ordered_by_the_merchants_impact(monkeypatch, sept):
    ideas = [idea("BAR BASSO MILANO", "Skip one coffee."), idea()]
    result, _ = coach(monkeypatch, sept, reply(entry(ideas=ideas)))
    assert [i["merchant"] for i in card(result, "Eating out")["ideas"]] == ["GLOVO", "BAR BASSO MILANO"]


def test_an_idea_under_five_a_month_is_dropped(monkeypatch, sept):
    result, _ = coach(monkeypatch, sept, reply(entry("Transport", ideas=[idea("ATM MILANO TICKET")])))
    assert card(result, "Transport")["ideas"] == []


# --- conversation memory: earlier turns are context, nothing more ---

def turn(question, answer="OK."):
    return {"question": question, "answer": answer}


def follow_up(monkeypatch, sept, question, history, script=None):
    fake = FakeModel(monkeypatch, script or [say("ok")])
    result = agent.answer_question(question, *sept, BUDGET, history=history)
    return result, fake


def conversation(messages):
    return [(m["role"], m["content"]) for m in messages[1:]]


def test_a_follow_up_receives_the_previous_turns_in_order(monkeypatch, sept):
    history = [turn("Am I over budget on eating out?", "No, you are under."),
               turn("What about rent?", "Rent is on budget.")]
    _, fake = follow_up(monkeypatch, sept, "and groceries?", history)
    messages = fake.calls[0][0]
    assert messages[0] == {"role": "system", "content": agent.SYSTEM_PROMPT}
    assert conversation(messages) == [
        ("user", "Am I over budget on eating out?"), ("assistant", "No, you are under."),
        ("user", "What about rent?"), ("assistant", "Rent is on budget."),
        ("user", "and groceries?")]


def test_history_is_capped_at_the_last_six_turns(monkeypatch, sept):
    history = [turn(f"question {c}", f"answer {c}") for c in "abcdefghi"]
    _, fake = follow_up(monkeypatch, sept, "next?", history)
    sent = conversation(fake.calls[0][0])
    assert agent.MAX_HISTORY_TURNS == 6
    assert len(sent) == 13
    assert sent[0] == ("user", "question d") and sent[-2] == ("assistant", "answer i")


def test_long_history_texts_are_cut(monkeypatch, sept):
    _, fake = follow_up(monkeypatch, sept, "next?", [turn("q " * 5000, "a " * 5000)])
    (_, question), (_, answer), _ = conversation(fake.calls[0][0])
    assert len(question) == agent.MAX_HISTORY_QUESTION_CHARS == 1000
    assert len(answer) == agent.MAX_HISTORY_ANSWER_CHARS == 1500


def test_questions_and_history_are_masked_before_sending(monkeypatch, sept):
    history = [turn("Did BONIFICO DA ROSSI MARIO arrive?", "It came from mario.rossi@example.com.")]
    _, fake = follow_up(monkeypatch, sept,
                        "What about IT60X0542811101000000123456 and card 5555555555554444?", history)
    sent = json.dumps(fake.calls[0][0])
    for secret in ["ROSSI", "example.com", "IT60X0542811101000000123456", "5555555555554444"]:
        assert secret not in sent, secret
    assert all(p in sent for p in ["[NAME]", "[EMAIL]", "[IBAN]", "[CARD]"])


def test_masking_happens_before_cutting(monkeypatch, sept):
    # cut first and half an IBAN would be left, which no longer looks like one
    padding = "x" * (agent.MAX_HISTORY_ANSWER_CHARS - 14) + " "
    _, fake = follow_up(monkeypatch, sept, "next?", [turn("q", padding + "IT60X0542811101000000123456")])
    assert "IT60X" not in json.dumps(fake.calls[0][0])


def test_numbers_from_earlier_questions_count(monkeypatch, sept):
    result, _ = follow_up(monkeypatch, sept, "and groceries?", [turn("Can I save 55 this month?")],
                          [say("You asked about 55.")])
    assert result.unverified_numbers == []


def test_numbers_from_earlier_answers_never_count(monkeypatch, sept):
    result, _ = follow_up(monkeypatch, sept, "and again?", [turn("Savings?", "They are -27.18.")],
                          [say("Still -27.18.")])
    assert result.unverified_numbers == ["27.18"]


def test_an_earlier_figure_fetched_again_from_the_tools_counts(monkeypatch, sept):
    result, _ = follow_up(monkeypatch, sept, "and again?", [turn("Savings?", "They are -27.18.")],
                          [ask([call("savings")]), say("Still -27.18.")])
    assert result.unverified_numbers == []


def test_a_number_from_a_question_beyond_the_cap_no_longer_counts(monkeypatch, sept):
    history = [turn("Can I save 55?")] + [turn(f"question {c}") for c in "abcdef"]
    result, _ = follow_up(monkeypatch, sept, "next?", history, [say("You asked about 55.")])
    assert result.unverified_numbers == ["55"]


def test_without_history_nothing_changes_and_the_coach_gets_none(monkeypatch, sept):
    _, fake = follow_up(monkeypatch, sept, "How am I doing?", [])
    assert conversation(fake.calls[0][0]) == [("user", "How am I doing?")]
    fake = FakeModel(monkeypatch, [say("{}")])
    agent.coach(*sept, BUDGET)
    assert conversation(fake.calls[0][0]) == [("user", agent.COACH_REQUEST)]


def test_system_prompt_says_to_fetch_figures_again(monkeypatch, sept):
    p = agent.SYSTEM_PROMPT
    assert "follow-up" in p and "call the tools again" in p and "outdated" in p
