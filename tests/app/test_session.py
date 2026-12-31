"""The backend core (docs/design/app.md 2.2): PausingUser and round-by-round
check sessions. Each answer re-runs the deterministic steps from the stored
layer 2 with all replies so far; the explainer is called once, after the
last round. No change to the flow's logic: the 200 dev cases give the same
rounds, outcome and result whether run straight through or round by round."""

import asyncio
import dataclasses
from datetime import UTC, datetime, timedelta

import pytest
from pydantic import BaseModel

from award_agent.agent.explain import Explainer
from award_agent.agent.flow import Reply, run_on_inputs
from award_agent.app.session import (
    BadReplies,
    CheckSession,
    Done,
    NeedAnswers,
    PausingUser,
    Questions,
    RoundMismatch,
    SessionClosed,
    SessionStore,
    StaleRound,
)
from award_agent.evals.simulated_user import MainUser
from award_agent.synthetic.load import agent_inputs


class CountingExplainer(Explainer):
    """The template explainer (no model), counting its calls."""

    def __init__(self) -> None:
        super().__init__(None)
        self.calls = 0

    async def explain(self, result):
        self.calls += 1
        return await super().explain(result)


class BadFirstUser(MainUser):
    """Answers round 1 with replies that don't parse, then as the main user:
    the flow re-asks, so these cases take two rounds or more."""

    def __init__(self, inputs) -> None:
        super().__init__(inputs)
        self.round = 0

    def answer(self, questions):
        self.round += 1
        if self.round == 1:
            return [Reply(target=q.target, text="??") for q in questions]
        return super().answer(questions)


def session_for(extracted, case_id, rate_book, calendar, explainer=None):
    extraction, x = extracted[case_id]
    return CheckSession(
        x,
        rate_book=rate_book,
        calendar=calendar,
        explainer=explainer or CountingExplainer(),
        extraction=extraction,
    )


def drive(session: CheckSession, user) -> tuple[object, list[int]]:
    """Answers every round the session asks, as `user` would."""
    step = asyncio.run(session.start())
    asked = []
    while isinstance(step, Questions):
        asked.append(step.round)
        step = asyncio.run(session.answer(step.round, user.answer(step.questions)))
    return step, asked


def straight(extracted, case, rate_book, calendar, user):
    extraction, x = extracted[case.case_id]
    return asyncio.run(
        run_on_inputs(
            x,
            user=user,
            rate_book=rate_book,
            calendar=calendar,
            explainer=Explainer(None),
            extraction=extraction,
        )
    )


def same_run(a, b) -> None:
    assert a.rounds == b.rounds
    assert a.outcome == b.outcome and a.first_outcome == b.first_outcome
    assert a.underpayment == b.underpayment and a.expected_gross == b.expected_gross
    assert a.result == b.result
    assert a.supplied == b.supplied and a.confirmed_checks == b.confirmed_checks
    assert a.open_questions == b.open_questions
    assert a.cant_check_codes == b.cant_check_codes
    assert a.explanation == b.explanation
    assert a.inputs == b.inputs and a.log == b.log


# --- Same results as the flow ------------------------------------------------------


def test_all_200_dev_cases_run_the_same_round_by_round(
    dev_cases, extracted, rate_book, calendar
):
    with_rounds = 0
    for case in dev_cases:
        explainer = CountingExplainer()
        session = session_for(extracted, case.case_id, rate_book, calendar, explainer)
        step, asked = drive(session, MainUser(agent_inputs(case)))
        assert isinstance(step, Done), case.case_id
        same_run(
            step.run,
            straight(
                extracted, case, rate_book, calendar, MainUser(agent_inputs(case))
            ),
        )
        assert asked == [r.number for r in step.run.rounds]
        assert explainer.calls == 1, case.case_id  # once, after the last round
        with_rounds += bool(asked)
    # The comparison covers the cases that ask: 19 on the dev set (17 take one
    # round, 2 take two).
    assert with_rounds >= 19


def test_cases_that_take_two_rounds_run_the_same(
    dev_cases, extracted, rate_book, calendar
):
    multi = full = 0
    for case in dev_cases:
        first = asyncio.run(
            session_for(extracted, case.case_id, rate_book, calendar).start()
        )
        if isinstance(first, Done):
            continue
        session = session_for(extracted, case.case_id, rate_book, calendar)
        step, asked = drive(session, BadFirstUser(agent_inputs(case)))
        same_run(
            step.run,
            straight(
                extracted, case, rate_book, calendar, BadFirstUser(agent_inputs(case))
            ),
        )
        multi += len(asked) >= 2
        full += len(asked) == 3
    # All 19 cases that ask take two rounds or more; 2 use all three.
    assert multi >= 19 and full >= 2


# --- PausingUser ---------------------------------------------------------------------


def test_pausing_user_answers_stored_rounds_then_pauses():
    from award_agent.agent.questions import AnswerType  # noqa: F401  (questions are opaque here)

    class Q:
        def __init__(self, target):
            self.target = target

    user = PausingUser([[Reply(target="gross", text="$1.00")]], asked=[("gross",)])
    assert user.answer([Q("gross")]) == [Reply(target="gross", text="$1.00")]
    with pytest.raises(NeedAnswers) as stop:
        user.answer([Q("period_end")])
    assert stop.value.round == 2 and [q.target for q in stop.value.questions] == [
        "period_end"
    ]


def test_pausing_user_refuses_a_replayed_round_that_asks_something_else():
    class Q:
        def __init__(self, target):
            self.target = target

    user = PausingUser([[Reply(target="gross", text="1")]], asked=[("gross",)])
    with pytest.raises(RoundMismatch):
        user.answer([Q("period_end")])


# --- One session ---------------------------------------------------------------------


def a_case(dev_cases, extracted, rate_book, calendar, *, asks: bool):
    for case in dev_cases:
        step = asyncio.run(
            session_for(extracted, case.case_id, rate_book, calendar).start()
        )
        if isinstance(step, Questions) == asks:
            return case
    raise AssertionError("no such dev case")


def test_a_case_with_no_questions_is_done_at_once(
    dev_cases, extracted, rate_book, calendar
):
    case = a_case(dev_cases, extracted, rate_book, calendar, asks=False)
    explainer = CountingExplainer()
    session = session_for(extracted, case.case_id, rate_book, calendar, explainer)
    step = asyncio.run(session.start())
    assert isinstance(step, Done) and explainer.calls == 1
    assert session.done is step


def test_questions_wait_for_answers_without_an_explanation_call(
    dev_cases, extracted, rate_book, calendar
):
    case = a_case(dev_cases, extracted, rate_book, calendar, asks=True)
    explainer = CountingExplainer()
    session = session_for(extracted, case.case_id, rate_book, calendar, explainer)
    step = asyncio.run(session.start())
    assert isinstance(step, Questions) and step.round == 1 and step.questions
    assert explainer.calls == 0
    replies = MainUser(agent_inputs(case)).answer(step.questions)
    step = asyncio.run(session.answer(1, replies))
    assert isinstance(step, Done) and explainer.calls == 1


def test_a_reply_for_another_round_is_stale(dev_cases, extracted, rate_book, calendar):
    case = a_case(dev_cases, extracted, rate_book, calendar, asks=True)
    session = session_for(extracted, case.case_id, rate_book, calendar)
    step = asyncio.run(session.start())
    replies = MainUser(agent_inputs(case)).answer(step.questions)
    for wrong in (0, 2, 3):
        with pytest.raises(StaleRound):
            asyncio.run(session.answer(wrong, replies))
    done = asyncio.run(session.answer(1, replies))
    assert isinstance(done, Done)
    with pytest.raises(SessionClosed):  # the result was returned: the check is gone
        asyncio.run(session.answer(1, replies))


def test_replies_must_answer_the_rounds_own_questions(
    dev_cases, extracted, rate_book, calendar
):
    case = a_case(dev_cases, extracted, rate_book, calendar, asks=True)
    session = session_for(extracted, case.case_id, rate_book, calendar)
    step = asyncio.run(session.start())
    target = step.questions[0].target
    with pytest.raises(BadReplies):
        asyncio.run(session.answer(1, [Reply(target="not.asked", text="1")]))
    with pytest.raises(BadReplies):
        asyncio.run(
            session.answer(
                1, [Reply(target=target, text="1"), Reply(target=target, text="2")]
            )
        )
    # Refused replies change nothing: the round is still open.
    replies = MainUser(agent_inputs(case)).answer(step.questions)
    assert isinstance(asyncio.run(session.answer(1, replies)), Done)


def test_start_runs_once(dev_cases, extracted, rate_book, calendar):
    case = a_case(dev_cases, extracted, rate_book, calendar, asks=True)
    session = session_for(extracted, case.case_id, rate_book, calendar)
    asyncio.run(session.start())
    with pytest.raises(StaleRound):
        asyncio.run(session.start())


def test_an_ended_session_refuses_everything(dev_cases, extracted, rate_book, calendar):
    case = a_case(dev_cases, extracted, rate_book, calendar, asks=True)
    session = session_for(extracted, case.case_id, rate_book, calendar)
    step = asyncio.run(session.start())
    session.end()
    with pytest.raises(SessionClosed):
        asyncio.run(
            session.answer(1, MainUser(agent_inputs(case)).answer(step.questions))
        )


class SlowExplainer(CountingExplainer):
    """Pauses inside the explanation call, as a live one would."""

    async def explain(self, result):
        await asyncio.sleep(0.05)
        return await super().explain(result)


def test_two_replies_at_once_are_refused(dev_cases, extracted, rate_book, calendar):
    case = a_case(dev_cases, extracted, rate_book, calendar, asks=True)
    explainer = SlowExplainer()
    session = session_for(extracted, case.case_id, rate_book, calendar, explainer)
    step = asyncio.run(session.start())
    replies = MainUser(agent_inputs(case)).answer(step.questions)

    async def both():
        return await asyncio.gather(
            session.answer(1, replies),
            session.answer(1, replies),
            return_exceptions=True,
        )

    first, second = asyncio.run(both())
    assert isinstance(first, Done)
    assert isinstance(second, StaleRound) and "already being worked on" in str(second)
    assert explainer.calls == 1


def _bytes_inside(value, seen=None) -> list[int]:
    seen = seen if seen is not None else set()
    if id(value) in seen:
        return []
    seen.add(id(value))
    if isinstance(value, (bytes, bytearray)):
        return [len(value)]
    if isinstance(value, BaseModel):
        return [
            n
            for k in type(value).model_fields
            for n in _bytes_inside(getattr(value, k), seen)
        ]
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return [
            n
            for f in dataclasses.fields(value)
            for n in _bytes_inside(getattr(value, f.name), seen)
        ]
    if isinstance(value, dict):
        return [n for v in value.values() for n in _bytes_inside(v, seen)]
    if isinstance(value, (list, tuple, set, frozenset)):
        return [n for v in value for n in _bytes_inside(v, seen)]
    if hasattr(value, "__dict__") and type(value).__module__.startswith(
        "award_agent.app"
    ):
        return [n for v in vars(value).values() for n in _bytes_inside(v, seen)]
    return []


def test_a_session_keeps_no_document_bytes(dev_cases, extracted, rate_book, calendar):
    case = a_case(dev_cases, extracted, rate_book, calendar, asks=True)
    session = session_for(extracted, case.case_id, rate_book, calendar)
    asyncio.run(session.start())
    assert _bytes_inside(session) == []


# --- The store -----------------------------------------------------------------------


class Clock:
    def __init__(self):
        self.now = datetime(2026, 12, 26, 9, 0, tzinfo=UTC)

    def __call__(self):
        return self.now


def test_the_store_gives_unguessable_ids(dev_cases, extracted, rate_book, calendar):
    store = SessionStore()
    case = dev_cases[0]
    a = store.add(session_for(extracted, case.case_id, rate_book, calendar))
    b = store.add(session_for(extracted, case.case_id, rate_book, calendar))
    assert a != b and len(a) >= 32
    assert store.get("no-such-id") is None
    store.drop(a)
    assert store.get(a) is None and store.get(b) is not None


def test_idle_sessions_go_15_minutes_after_their_last_request(
    dev_cases, extracted, rate_book, calendar
):
    """Design 3.2: dropped "when the session expires 15 minutes after its
    last request"; the default, with no idle limit passed."""
    clock = Clock()
    store = SessionStore(clock=clock)
    assert store.idle == timedelta(minutes=15)
    case = dev_cases[0]
    a = store.add(session_for(extracted, case.case_id, rate_book, calendar))
    b = store.add(session_for(extracted, case.case_id, rate_book, calendar))
    clock.now += timedelta(minutes=14, seconds=59)
    assert store.get(a) is not None  # a request: a's clock starts again
    clock.now += timedelta(seconds=2)
    assert store.get(b) is None  # 15 minutes and 1 second idle: gone
    session_a = store.get(a)
    clock.now += timedelta(minutes=15, seconds=1)
    assert store.get(a) is None and len(store) == 0
    assert session_a.ended  # dropped means ended: it refuses any later reply


def test_no_session_is_left_in_the_store_after_its_result(
    dev_cases, extracted, rate_book, calendar
):
    """Design 3.2: the session (layer 2, the replies, the result) is dropped
    as soon as the result is returned, with or without questions."""
    for asks in (False, True):
        case = a_case(dev_cases, extracted, rate_book, calendar, asks=asks)
        store = SessionStore()
        session = session_for(extracted, case.case_id, rate_book, calendar)
        check_id = store.add(session)
        step, _ = drive(session, MainUser(agent_inputs(case)))
        assert isinstance(step, Done)
        assert store.get(check_id) is None and len(store) == 0
        assert session.ended
        assert (
            session.x is None and session.extraction is None and session.replies == []
        )
        assert step.run.outcome is not None  # the caller still has its copy


def test_dropping_a_session_ends_it(dev_cases, extracted, rate_book, calendar):
    store = SessionStore()
    case = a_case(dev_cases, extracted, rate_book, calendar, asks=True)
    session = session_for(extracted, case.case_id, rate_book, calendar)
    step = asyncio.run(session.start())
    store.drop(store.add(session))
    with pytest.raises(SessionClosed):
        asyncio.run(
            session.answer(
                step.round, MainUser(agent_inputs(case)).answer(step.questions)
            )
        )


def test_on_end_is_called_once_with_the_run_or_none(
    dev_cases, extracted, rate_book, calendar
):
    """Step 6: the spend reservation is settled when a check ends, with the
    finished run (its explanation's usage) or None when it ended without one
    (expired, deleted or failed)."""
    for asks in (False, True):
        case = a_case(dev_cases, extracted, rate_book, calendar, asks=asks)
        store = SessionStore()
        session = session_for(extracted, case.case_id, rate_book, calendar)
        seen = []
        session.on_end = seen.append
        store.add(session)
        step, _ = drive(session, MainUser(agent_inputs(case)))
        assert seen == [step.run]
        session.end()
        assert seen == [step.run]  # once only
    clock = Clock()
    store = SessionStore(clock=clock)
    case = a_case(dev_cases, extracted, rate_book, calendar, asks=True)
    expired = session_for(extracted, case.case_id, rate_book, calendar)
    dropped = session_for(extracted, case.case_id, rate_book, calendar)
    seen = {"expired": [], "dropped": []}
    expired.on_end = seen["expired"].append
    dropped.on_end = seen["dropped"].append
    for s in (expired, dropped):
        asyncio.run(s.start())
    store.add(expired)
    store.drop(store.add(dropped))
    clock.now += timedelta(minutes=16)
    assert len(store) == 0
    assert seen == {"expired": [None], "dropped": [None]}
