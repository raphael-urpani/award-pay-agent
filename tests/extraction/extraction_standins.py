"""Stand-in models for the extraction agents: no API calls.

A perfect stand-in answers with exactly what the renderer printed (the
rendering truth), the way a flawless reader would: printed text is READ,
covered text is UNREADABLE, anything left out is NOT_SHOWN.
"""

import json

from pydantic import BaseModel
from pydantic_ai.messages import ModelResponse, TextPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from award_agent.extraction.agent import Document
from award_agent.extraction.models import (
    LineKindGuess,
    PayslipExtraction,
    PrintedLine,
    PrintedShift,
    Read,
    ReadStatus,
    RosterExtraction,
)
from award_agent.rendering.truth import Component, Printed, Shown


def read_of(field: Printed) -> Read:
    if field.status is Shown.PRINTED:
        return Read(status=ReadStatus.READ, text=field.text)
    if field.status is Shown.OBSCURED:
        return Read(status=ReadStatus.UNREADABLE)
    return Read(status=ReadStatus.NOT_SHOWN)


def extraction_from_truth(truth) -> PayslipExtraction | RosterExtraction:
    if truth.document == "payslip":
        lines = []
        for line in truth.lines:
            loading = line.component is Component.LOADING
            lines.append(
                PrintedLine(
                    label=read_of(line.label),
                    kind=LineKindGuess.LOADING_COMPONENT
                    if loading
                    else LineKindGuess(line.kind.value),
                    loading_for=LineKindGuess(line.kind.value) if loading else None,
                    quantity=read_of(line.quantity),
                    rate=read_of(line.rate),
                    amount=read_of(line.amount),
                )
            )
        return PayslipExtraction(
            employer_code=read_of(truth.employer_code),
            employee_code=read_of(truth.employee_code),
            classification=read_of(truth.classification),
            period_start=read_of(truth.period_start),
            period_end=read_of(truth.period_end),
            pay_date=read_of(truth.pay_date),
            frequency=read_of(truth.frequency),
            lines=tuple(lines),
            gross=read_of(truth.gross),
        )
    return RosterExtraction(
        employee_code=read_of(truth.employee_code),
        classification=read_of(truth.classification),
        period_start=read_of(truth.period_start),
        period_end=read_of(truth.period_end),
        shifts=tuple(
            PrintedShift(
                date=read_of(s.date),
                start=read_of(s.start),
                finish=read_of(s.finish),
                meal_break_start=read_of(s.meal_break_start),
                meal_break_end=read_of(s.meal_break_end),
                hours_shown=read_of(s.hours_shown),
            )
            for s in truth.shifts
        ),
    )


class Calls:
    """Counts the requests stand-in models answer."""

    def __init__(self) -> None:
        self.count = 0


def answering(output: BaseModel, calls: Calls | None = None) -> FunctionModel:
    """A model that answers every request with `output` as native JSON."""

    def respond(messages, info: AgentInfo) -> ModelResponse:
        if calls is not None:
            calls.count += 1
        return ModelResponse(parts=[TextPart(output.model_dump_json())])

    return FunctionModel(respond, model_name="standin")


def answering_raw(text: str) -> FunctionModel:
    def respond(messages, info: AgentInfo) -> ModelResponse:
        return ModelResponse(parts=[TextPart(text)])

    return FunctionModel(respond, model_name="standin")


def documents_of(pair) -> dict:
    """The runner's documents for one case: (Document, truth) per kind."""
    payslip, roster = pair
    return {
        "payslip": (Document("payslip", payslip.pdf, "application/pdf"), payslip.truth),
        "roster": (Document("roster", roster.pdf, "application/pdf"), roster.truth),
    }


def as_json(model: BaseModel) -> dict:
    return json.loads(model.model_dump_json())
