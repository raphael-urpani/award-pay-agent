"""Round-by-round check sessions (docs/design/app.md 2.2).

The flow asks its questions through a synchronous User.answer(questions)
inside run_on_inputs, for up to 3 rounds. A web request can't wait inside
that loop, so a session re-runs the deterministic part each time the visitor
answers:

- PausingUser(replies_so_far) answers round n from the stored replies, and
  raises NeedAnswers(round=n, questions) when it has none. run_on_inputs only
  calls the explainer after its last round, so a paused run makes no
  explanation call.
- CheckSession keeps layer 2 (ExtractedInputs) and the extraction's results
  (the model's responses, never the documents), plus the rounds so far.
  start() runs the flow with no replies; answer(n, replies) adds round n's
  replies and runs it again from layer 2. Steps 3 to 6 are code with no API
  calls, so a re-run gives the same earlier rounds (PausingUser checks it
  does). The explainer is called once per check, after the last round.
- A reply for any round but the open one is refused (StaleRound, the API's
  409), and so is a second reply while one is being worked on. Replies must
  answer the round's own questions, once each (BadReplies, a 422).
- SessionStore holds the open sessions under unguessable IDs. It drops one
  as soon as its result is returned, when it's ended, or 15 minutes after its
  last request (design 3.2). A dropped session lets go of layer 2, the
  extraction and the replies; the caller keeps the result it was given.

No change to the flow's logic: tests/app/test_session.py runs the 200 dev
cases straight through and round by round and requires the same rounds,
outcome and result.
"""

import asyncio
import secrets
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from award_agent.agent.explain import Explainer
from award_agent.agent.flow import AgentRun, Reply, run_on_inputs
from award_agent.agent.questions import Question
from award_agent.extraction.agent import CaseExtraction
from award_agent.extraction.models import ExtractedInputs
from award_agent.rules.holidays import HolidayCalendar
from award_agent.rules.rates import RateBook


class NeedAnswers(Exception):
    """The flow reached a round the session has no replies for."""

    def __init__(self, round: int, questions: Sequence[Question]) -> None:
        super().__init__(f"round {round} needs answers")
        self.round = round
        self.questions = tuple(questions)


class RoundMismatch(RuntimeError):
    """A re-run asked something other than what the visitor answered. The
    flow is deterministic, so this means a bug, never a visitor's error."""


class StaleRound(Exception):
    """A reply for a round other than the open one (the API's 409)."""


class BadReplies(ValueError):
    """Replies that don't answer the round's own questions (a 422)."""


class SessionClosed(Exception):
    """The check was ended, or dropped by the store."""


class PausingUser:
    """Answers each round from the stored replies, in order, and pauses at the
    first round it has none for."""

    def __init__(
        self,
        replies_so_far: Sequence[Sequence[Reply]],
        asked: Sequence[Sequence[str]] = (),
    ) -> None:
        self.replies = [list(r) for r in replies_so_far]
        self.asked = [tuple(a) for a in asked]  # each answered round's targets
        self.round = 0

    def answer(self, questions: Sequence[Question]) -> list[Reply]:
        self.round += 1
        n = self.round
        if n > len(self.replies):
            raise NeedAnswers(round=n, questions=questions)
        targets = tuple(q.target for q in questions)
        if n <= len(self.asked) and targets != self.asked[n - 1]:
            raise RoundMismatch(f"round {n} asked {targets}, not {self.asked[n - 1]}")
        return list(self.replies[n - 1])


@dataclass(frozen=True)
class Questions:
    round: int
    questions: tuple[Question, ...]


@dataclass(frozen=True)
class Done:
    run: AgentRun


class CheckSession:
    """One check, from layer 2, answered a round at a time."""

    def __init__(
        self,
        x: ExtractedInputs,
        *,
        rate_book: RateBook,
        calendar: HolidayCalendar,
        explainer: Explainer,
        extraction: CaseExtraction | None = None,
    ) -> None:
        self.x = x
        self.extraction = extraction
        self.rate_book = rate_book
        self.calendar = calendar
        self.explainer = explainer
        self.replies: list[tuple[Reply, ...]] = []
        self.asked: list[tuple[str, ...]] = []
        self.pending: Questions | None = None
        self.done: Done | None = None
        self.started = False
        self.ended = False
        self._lock = asyncio.Lock()
        self.on_done: Callable[[], None] | None = None  # set by the store
        # Called once when the check ends, with its run if it finished (step 6:
        # the spend reservation is settled from it), else None.
        self.on_end: Callable[[AgentRun | None], None] | None = None

    async def start(self) -> Questions | Done:
        self._open()
        if self.started:
            raise StaleRound("this check has already started")
        async with self._busy():
            self.started = True
            return await self._run()

    async def answer(self, round: int, replies: Sequence[Reply]) -> Questions | Done:
        self._open()
        if self.done is not None or self.pending is None:
            raise StaleRound("this check has no open round")
        if round != self.pending.round:
            raise StaleRound(f"round {self.pending.round} is open, not round {round}")
        async with self._busy():
            if self.pending is None or round != self.pending.round:
                raise StaleRound("that round was answered already")
            replies = tuple(replies)
            targets = [r.target for r in replies]
            asked = {q.target for q in self.pending.questions}
            if len(set(targets)) != len(targets):
                raise BadReplies("a question was answered twice")
            if not set(targets) <= asked:
                raise BadReplies("a reply answers a question that wasn't asked")
            self.replies.append(replies)
            self.asked.append(tuple(q.target for q in self.pending.questions))
            try:
                return await self._run()
            except BaseException:
                self.replies.pop()  # nothing changes if the re-run fails
                self.asked.pop()
                raise

    def end(self) -> None:
        """Ends the check and lets go of what it holds."""
        self.ended = True
        on_end, self.on_end = self.on_end, None
        if on_end is not None:
            on_end(self.done.run if self.done is not None else None)
        self.pending = None
        self.x = None
        self.extraction = None
        self.replies = []
        self.asked = []

    def _open(self) -> None:
        if self.ended:
            raise SessionClosed("this check has ended")

    def _busy(self):
        if self._lock.locked():
            raise StaleRound("a reply for this check is already being worked on")
        return self._lock

    async def _run(self) -> Questions | Done:
        user = PausingUser(self.replies, self.asked)
        try:
            run = await run_on_inputs(
                self.x,
                user=user,
                rate_book=self.rate_book,
                calendar=self.calendar,
                explainer=self.explainer,
                extraction=self.extraction,
            )
        except NeedAnswers as stop:
            self.pending = Questions(round=stop.round, questions=stop.questions)
            return self.pending
        self.pending = None
        self.done = done = Done(run=run)
        if self.on_done is not None:
            self.on_done()  # the store drops the session: design 3.2
        else:
            self.end()
        return done


class SessionStore:
    """Open checks under unguessable IDs; idle ones are dropped."""

    def __init__(
        self,
        idle: timedelta = timedelta(minutes=15),
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self.idle = idle
        self.clock = clock
        self._sessions: dict[str, tuple[CheckSession, datetime]] = {}

    def __len__(self) -> int:
        self._expire()
        return len(self._sessions)

    def add(self, session: CheckSession) -> str:
        self._expire()
        check_id = secrets.token_urlsafe(32)
        self._sessions[check_id] = (session, self.clock())
        session.on_done = lambda: self.drop(check_id)
        return check_id

    def get(self, check_id: str) -> CheckSession | None:
        self._expire()
        found = self._sessions.get(check_id)
        if found is None:
            return None
        self._sessions[check_id] = (found[0], self.clock())
        return found[0]

    def drop(self, check_id: str) -> None:
        found = self._sessions.pop(check_id, None)
        if found is not None:
            found[0].end()
            found[0].on_done = None

    def _expire(self) -> None:
        now = self.clock()
        for check_id, (_, seen) in list(self._sessions.items()):
            if now - seen > self.idle:
                self.drop(check_id)
