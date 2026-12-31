"""The baseline: one LLM call per case, against the pipeline (design section
5; decision 39).

It is given the same rendered documents as the agent, the fixed prompt
(design 5.3), the public holidays in the pay period and, in variant B, the
Fair Work Ombudsman pay guide. It never sees agent_inputs, the engine's
output or the answer key. High effort, adaptive thinking, no tools.

Variant B's pay guide goes first in every request, marked for the 1-hour
cache, so normal and batch calls read it from the cache after the first
(design 5.2). The holiday line is the only text that changes by case, so it
comes after the cached part.

A "need_information" answer gets one follow-up round: the simulated user
answers the listed items and the baseline answers again. An answer that
fails the schema after one retry, or whose amounts don't parse, is
unanswered: scored as a wrong verdict and also counted on its own.
"""

import hashlib
import json
import re
import time
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Literal

from pydantic import BaseModel
from pydantic_ai import Agent, NativeOutput, capture_run_messages
from pydantic_ai.exceptions import UnexpectedModelBehavior
from pydantic_ai.messages import (
    BinaryContent,
    CachePoint,
    ModelMessagesTypeAdapter,
    ModelResponse,
)
from pydantic_ai.models.anthropic import AnthropicModelSettings
from pydantic_ai.usage import UsageLimits

from award_agent.agent.grounding import _unknown, allowed_values, tokens
from award_agent.agent.questions import AnswerType, show_date
from award_agent.agent.result import ExplanationInput
from award_agent.evals.metrics import CaseRecord, effect_of
from award_agent.evals.simulated_user import MainUser, typed
from award_agent.extraction.agent import Document
from award_agent.extraction.costs import Usage
from award_agent.extraction.normalise import ParseError, parse_date, parse_money
from award_agent.extraction.score import Effect, answer_key
from award_agent.rendering.choose import RENDER_SEED, choose
from award_agent.rendering.render import build_documents
from award_agent.rendering.truth import Shown
from award_agent.rules.holidays import HolidayStatus
from award_agent.synthetic.load import agent_inputs
from award_agent.synthetic.models import LineKind

REPO_ROOT = Path(__file__).resolve().parents[3]
GUIDE_PATH = REPO_ROOT / "data" / "raw" / "payguides_MA000119 - 1 July 2026.pdf"
RECORDINGS = REPO_ROOT / "tests" / "evals" / "recordings" / "baseline"
Variant = Literal["A", "B"]


class GuideMissing(RuntimeError):
    pass


def load_guide(path: Path = GUIDE_PATH) -> bytes:
    """The pay guide the design names, and no other (design 5.2)."""
    if not Path(path).is_file():
        raise GuideMissing(
            f"the pay guide isn't there: data/raw/{Path(path).name} is needed for "
            "variant B (docs/design/agent.md 5.2). Download it from Fair Work into "
            "data/raw/ and record it in data/SOURCES.md; no other source is used."
        )
    return Path(path).read_bytes()


# --- The prompt (design 5.3; fixed, and versioned by its hash) ------------------

_GUIDE_LINE = (
    "You are also given the Fair Work Ombudsman pay guide for this award, which\n"
    "applies from the first full pay period starting on or after 1 July 2026.\n"
)


def _instructions(variant: Variant) -> str:
    return (
        "You are checking whether an employee in Victoria, Australia was paid at least the minimum\n"
        "required by the Restaurant Industry Award 2020 [MA000119] for one pay period.\n"
        "\n"
        "You are given the employee's payslip and their roster or timesheet for the same pay period.\n"
        + (_GUIDE_LINE if variant == "B" else "")
        + "\n"
        "Work out the minimum gross pay due for the times worked on the roster, compare it with the\n"
        "gross pay on the payslip, and choose one verdict:\n"
        '- "underpaid": the payslip\'s gross pay is less than the minimum due, by any amount;\n'
        '- "correct": it is the same or more;\n'
        '- "cant_check": one of the situations listed below applies;\n'
        "- \"need_information\": a value you need isn't on the documents or can't be read. List each one.\n"
        "\n"
        "Rules and assumptions (the same ones the checking tool uses):\n"
        "- The employee is an adult. The workplace is in metropolitan Melbourne.\n"
        "- Public holidays in this pay period: listed at the end of the message.\n"
        "- Pay only the times worked on the roster. The only unpaid time is a meal break shown on\n"
        "  the roster. Don't check rostering rules, and there is no overtime.\n"
        "- The Monday-to-Friday additions for 10 pm to midnight and midnight to 6 am are paid per\n"
        "  hour or part of an hour actually worked, on the day the minutes are worked.\n"
        "- Each payslip line is hours times rate, rounded to the cent. Compare to the cent, with no\n"
        "  tolerance.\n"
        '- Answer "cant_check", and say which applies, if:\n'
        "  - any shift is before 1 July 2026 or after 30 June 2027;\n"
        "  - a shift is in July 2026 and you don't know when the first full pay period starting on or\n"
        "    after 1 July began;\n"
        "  - part of a shift on a Monday-to-Friday public holiday is between 10 pm and 6 am;\n"
        "  - a casual shift is under 2 hours, or work on a public holiday is under the award's\n"
        "    minimum payment.\n"
        "\n"
        'Give amounts as dollars and cents, for example "845.20". In "explanation", explain your\n'
        "verdict to the employee in plain English, citing award clauses."
    )


INSTRUCTIONS: dict[str, str] = {v: _instructions(v) for v in ("A", "B")}


def _short_hash(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()[:12]


PROMPT_VERSION = {v: _short_hash(t) for v, t in INSTRUCTIONS.items()}


# --- The output (design 5.4) -------------------------------------------------------


class BaselineLine(BaseModel):
    kind: str
    paid_hours: str | None = None
    paid_rate: str | None = None
    paid_amount: str | None = None
    correct_hours: str | None = None
    correct_rate: str | None = None
    correct_amount: str | None = None


class MissingItem(BaseModel):
    field: str
    reason: str


class BaselineAnswer(BaseModel):
    verdict: Literal["correct", "underpaid", "cant_check", "need_information"]
    expected_gross: str | None = None
    paid_gross: str | None = None
    underpayment: str | None = None
    lines: list[BaselineLine] = []
    cant_check_reasons: list[str] = []
    missing_information: list[MissingItem] = []
    explanation: str


SCHEMA_VERSION = _short_hash(
    json.dumps(BaselineAnswer.model_json_schema(), sort_keys=True)
)
MODEL_SETTINGS = AnthropicModelSettings(
    anthropic_effort="high", anthropic_thinking={"type": "adaptive"}, max_tokens=32_000
)
USAGE_LIMITS = UsageLimits(request_limit=2)  # one retry if the schema fails
AGENTS = {
    v: Agent(
        output_type=NativeOutput(BaselineAnswer), instructions=t, name=f"baseline_{v}"
    )
    for v, t in INSTRUCTIONS.items()
}


# --- The input ----------------------------------------------------------------------


def _printed_period(truth) -> tuple[date, date] | None:
    start, end = truth.period_start, truth.period_end
    if start.status is not Shown.PRINTED or end.status is not Shown.PRINTED:
        return None
    try:
        return parse_date(start.text), parse_date(end.text)
    except ParseError:
        return None


def holiday_line(payslip_truth, roster_truth, calendar) -> str:
    """The public holidays in the pay period printed on the documents (the
    payslip's, else the roster's): read from what is printed, nothing else."""
    period = _printed_period(payslip_truth) or _printed_period(roster_truth)
    if period is None:
        return "Public holidays in this pay period: not known (no pay period is shown)."
    first, last = period
    names = {}
    for entry in calendar.entries:
        if (
            first <= entry.date <= last
            and calendar.status(entry.date) is HolidayStatus.HOLIDAY
        ):
            names.setdefault(entry.date, entry.name)
    if not names:
        return "Public holidays in this pay period: none."
    listed = "; ".join(f"{show_date(d)} ({names[d]})" for d in sorted(names))
    return f"Public holidays in this pay period: {listed}."


def baseline_documents(case, rate_book, calendar, rendered=None):
    """(payslip, roster, holiday line) for one case: the agent's documents.
    `rendered` (extraction.run.rendered_documents) gives the real scans and
    photos; without it the PDFs are drawn in memory, as the replay does."""
    return _documents_and_truth(case, rate_book, calendar, rendered)[:3]


def _documents_and_truth(case, rate_book, calendar, rendered=None):
    """As baseline_documents, plus each document's truth sidecar (for the
    ungrounded-numbers count; the baseline never sees it)."""
    if rendered is not None:
        docs = rendered(case)
        (payslip, p_truth), (roster, r_truth) = docs["payslip"], docs["roster"]
    else:
        inputs = agent_inputs(case)
        choice = choose(case.case_id, inputs.employment_type, RENDER_SEED)
        p, r = build_documents(inputs, choice, rate_book)
        payslip = Document("payslip", p.pdf, "application/pdf")
        roster = Document("roster", r.pdf, "application/pdf")
        p_truth, r_truth = p.truth, r.truth
    return payslip, roster, holiday_line(p_truth, r_truth, calendar), p_truth, r_truth


def baseline_prompt(
    variant: Variant,
    payslip: Document,
    roster: Document,
    holidays: str,
    guide: bytes | None,
) -> list:
    parts: list = []
    if variant == "B":
        if guide is None:
            raise GuideMissing("variant B needs the pay guide")
        parts += [
            BinaryContent(data=guide, media_type="application/pdf"),
            CachePoint(ttl="1h"),
        ]
    return parts + [
        "This is the payslip.",
        BinaryContent(data=payslip.data, media_type=payslip.media_type),
        "This is the roster or timesheet.",
        BinaryContent(data=roster.data, media_type=roster.media_type),
        holidays,
    ]


# --- The simulated user's follow-up answers --------------------------------------

_LINE_WORDS = {
    LineKind.ORDINARY: "ordinary",
    LineKind.SATURDAY: "saturday",
    LineKind.SUNDAY: "sunday",
    LineKind.PUBLIC_HOLIDAY: "public holiday",
    LineKind.LATE_NIGHT: "late",
    LineKind.EARLY_MORNING: "early",
}


_MONTHS = [
    "january",
    "february",
    "march",
    "april",
    "may",
    "june",
    "july",
    "august",
    "september",
    "october",
    "november",
    "december",
]


def _mentions(text: str, on) -> bool:
    """Whether the text names this date: 1 January 2027, 1 Jan, 2027-01-01,
    1/1/2027 or 01/01/2027."""
    month = _MONTHS[on.month - 1]
    forms = (
        on.isoformat(),
        f"{on.day}/{on.month}/{on.year}",
        f"{on.day:02d}/{on.month:02d}/{on.year}",
        f"{on.day} {month}",
        f"{on.day} {month[:3]}",
    )
    return any(re.search(rf"(?<![\d/-]){re.escape(f)}(?![\d/])", text) for f in forms)


def _shift_time(t: str, user: MainUser) -> tuple[str, AnswerType] | None:
    for shift in user.inputs.roster:
        if _mentions(t, shift.date):
            for name in ("finish", "start"):
                if name in t:
                    return f"shifts.{shift.shift_id}.{name}", AnswerType.TIME
            if "break" in t:
                return f"shifts.{shift.shift_id}.meal_break", AnswerType.MEAL_BREAK
    return None


def _words_target(t: str, user: MainUser) -> tuple[str, AnswerType] | None:
    if "first full pay period" in t:
        return "first_full_pay_period_start", AnswerType.DATE
    if "gross" in t:
        return "gross", AnswerType.MONEY
    if "classification" in t or "level" in t:
        return "classification", AnswerType.CLASSIFICATION
    if "period" in t and "start" in t:
        return "period_start", AnswerType.DATE
    if "period" in t and "end" in t:
        return "period_end", AnswerType.DATE
    # A shift's own time or break, by its date, before any payslip line: a
    # finish-time question often says why (the hours on a public holiday).
    if found := _shift_time(t, user):
        return found
    for kind, word in _LINE_WORDS.items():
        if word in t and any(w in t for w in ("rate", "hours", "amount", "count")):
            name = "rate" if "rate" in t else "amount" if "amount" in t else "quantity"
            answer = (
                AnswerType.MONEY
                if name != "quantity"
                else AnswerType.HOURS
                if kind not in (LineKind.LATE_NIGHT, LineKind.EARLY_MORNING)
                else AnswerType.COUNT
            )
            return f"lines.{kind.value}.{name}", answer
    return None


def _target(
    field: str, user: MainUser, reason: str = ""
) -> tuple[str, AnswerType] | None:
    """Which value a free-text item asks for, by its words (best effort): the
    field's own words first, then with its reason."""
    return _words_target(field.lower(), user) or (
        _words_target(f"{field} {reason}".lower(), user) if reason else None
    )


def answer_missing(user: MainUser, items: list[MissingItem]) -> str:
    lines = []
    for item in items:
        found = _target(item.field, user, item.reason)
        value = user.truth(found[0]) if found else None
        if found and found[1] is AnswerType.MEAL_BREAK and value == "none":
            value = None
            text = typed(None, AnswerType.MEAL_BREAK)
        elif value is None:
            text = "I don't know"
        else:
            text = typed(value, found[1])
        lines.append(f"- {item.field}: {text}")
    return "The employee's answers:\n" + "\n".join(lines)


# --- Running one case ----------------------------------------------------------------


@dataclass(frozen=True)
class BaselineRun:
    answer: BaselineAnswer | None  # the final answer; None if unanswered
    first: BaselineAnswer | None
    followed_up: bool
    unanswered: bool
    unanswered_reason: str | None
    calls: tuple[Usage, ...]  # one per agent run (a schema retry is a second request)
    recording: str  # every response, in order, as JSON
    latency_s: float


def _amounts_parse(answer: BaselineAnswer) -> str | None:
    for name in ("expected_gross", "paid_gross", "underpayment"):
        value = getattr(answer, name)
        if value is None:
            if name == "underpayment" and answer.verdict == "underpaid":
                return "no underpayment amount"
            continue
        try:
            parse_money(value)
        except ParseError as e:
            return f"{name} {value!r} doesn't parse: {e}"
    return None


def _usage_of(responses: list[ModelResponse]) -> Usage:
    total = Usage(requests=0)
    for r in responses:
        total = total + Usage.from_run(r.usage).model_copy(update={"requests": 1})
    return total


async def run_baseline_case(
    variant: Variant,
    payslip: Document,
    roster: Document,
    holidays: str,
    guide: bytes | None,
    model,
    *,
    user: MainUser | None = None,
    capabilities=None,
    model_settings=MODEL_SETTINGS,
) -> BaselineRun:
    agent = AGENTS[variant]
    responses: list[ModelResponse] = []
    calls: list[Usage] = []
    started = time.perf_counter()
    first = final = None
    followed_up = False
    reason = None
    history = None
    prompt = baseline_prompt(variant, payslip, roster, holidays, guide)
    for round_ in range(2):
        with capture_run_messages() as messages:
            try:
                result = await agent.run(
                    prompt,
                    model=model,
                    message_history=history,
                    model_settings=model_settings,
                    usage_limits=USAGE_LIMITS,
                    capabilities=capabilities,
                )
            except UnexpectedModelBehavior as e:
                new = [
                    m
                    for m in messages
                    if isinstance(m, ModelResponse)
                    and not any(m is r for r in responses)
                ]
                responses += new
                calls.append(_usage_of(new))
                reason = f"the answer failed the schema after one retry: {e}"
                final = None
                break
        new = [m for m in result.new_messages() if isinstance(m, ModelResponse)]
        responses += new
        calls.append(_usage_of(new))
        final = result.output
        if round_ == 0:
            first = final
        if final.verdict != "need_information" or user is None or round_ == 1:
            break
        followed_up = True
        history = result.all_messages()
        prompt = answer_missing(user, final.missing_information)
    if final is not None and reason is None:
        reason = _amounts_parse(final)
        if reason is not None:
            final = None
    return BaselineRun(
        answer=final,
        first=first,
        followed_up=followed_up,
        unanswered=final is None,
        unanswered_reason=reason,
        calls=tuple(calls),
        recording=ModelMessagesTypeAdapter.dump_json(responses).decode(),
        latency_s=time.perf_counter() - started,
    )


# --- Scoring (design 5.5) ------------------------------------------------------------

OUTCOMES = {"need_information": "needs_confirmation"}


def score_baseline(
    case,
    run: BaselineRun,
    *,
    cost: Decimal = Decimal(0),
    latency_s: float | None = None,
    ungrounded: int | None = None,
) -> CaseRecord:
    key = answer_key(case)
    choice = choose(case.case_id, case.employee.employment_type, RENDER_SEED)
    if run.unanswered:
        outcome, underpayment = "unanswered", None
        effect = Effect.PIPELINE_MISMATCH  # a wrong verdict, also counted on its own
    else:
        outcome = OUTCOMES.get(run.answer.verdict, run.answer.verdict)
        underpayment = (
            parse_money(run.answer.underpayment) if outcome == "underpaid" else None
        )
        effect = effect_of(key.verdict.value, key.underpayment, outcome, underpayment)
    asked = run.first is not None and run.first.verdict == "need_information"
    return CaseRecord(
        case_id=case.case_id,
        format=choice.format.value,
        payslip_layout=choice.payslip_layout,
        roster_layout=choice.roster_layout,
        expected_verdict=key.verdict.value,
        expected_underpayment=key.underpayment,
        outcome=outcome,
        underpayment=underpayment,
        effect=effect,
        asked_first_round=asked,
        needs_confirmation_first_round=asked,
        questions=len(run.first.missing_information) if asked else 0,
        rounds=int(run.followed_up),
        explanation_recorded=True,
        explanation_source="baseline",
        first_attempt_rejected=False,
        rejected_after_retry=False,
        fallback_used=False,
        cost_usd=cost,
        latency_s=latency_s,
        unanswered=run.unanswered,
        ungrounded_numbers=ungrounded,
    )


def ungrounded_numbers(
    text: str, result: ExplanationInput, payslip_truth, roster_truth
) -> tuple[str, ...]:
    """Amounts, hours, rates, dates and clauses in the baseline's explanation
    that are in neither the engine's structured result nor the documents."""
    allowed = allowed_values(result)
    for truth in (payslip_truth, roster_truth):
        for text_ in _printed_texts(truth):
            for tok in tokens(text_):
                allowed.add_token(tok)
                if tok.kind == "number" and tok.value is not None:
                    allowed.amounts.add(tok.value)  # documents print money bare
    return tuple(
        dict.fromkeys(t.text.strip() for t in tokens(text) if _unknown(t, allowed))
    )


def _printed_texts(value):
    from award_agent.rendering.truth import Printed

    if isinstance(value, Printed):
        if value.status is Shown.PRINTED and value.text:
            yield value.text
    elif isinstance(value, BaseModel):
        for name in type(value).model_fields:
            yield from _printed_texts(getattr(value, name))
    elif isinstance(value, tuple | list):
        for v in value:
            yield from _printed_texts(v)
