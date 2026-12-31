"""Load a synthetic set, checking every case file against its manifest, and
give the agent only what a real user would (agent_inputs).

The held-out set (evals/heldout/) is refused unless heldout=True is passed
(the eval's --heldout flag): design section 7. The check is on the path
alone, before any file is opened.
"""

import hashlib
import json
import os
from datetime import date, time
from pathlib import Path

from pydantic import Field

from award_agent.rules.models import EmploymentType, Frozen, Level
from award_agent.synthetic.models import Case, PayPeriod, Payslip

REPO_ROOT = Path(__file__).resolve().parents[3]
HELDOUT_DIR = REPO_ROOT / "evals" / "heldout"


class HeldOutRefusedError(PermissionError):
    """The held-out set was asked for without --heldout."""


def _normal(path: str | Path) -> Path:
    return Path(os.path.normpath(os.path.abspath(path)))


def is_heldout_path(path: str | Path) -> bool:
    p, held = _normal(path), _normal(HELDOUT_DIR)
    return p == held or held in p.parents


def load_cases(path: str | Path, *, heldout: bool = False) -> tuple[Case, ...]:
    if is_heldout_path(path) and not heldout:
        raise HeldOutRefusedError(
            f"{path} is the held-out set: it is only loaded for the final "
            "evaluation run, with --heldout"
        )
    folder = Path(path)
    manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    listed = manifest["cases"]
    on_disk = sorted(p.name for p in (folder / "cases").glob("*.json"))
    if on_disk != sorted(listed):
        raise ValueError("case files on disk don't match the manifest")
    cases = []
    for name in sorted(listed):
        data = (folder / "cases" / name).read_bytes()
        if hashlib.sha256(data).hexdigest() != listed[name]:
            raise ValueError(f"{name}: hash doesn't match the manifest")
        cases.append(Case.model_validate_json(data))
    return tuple(cases)


class AgentShift(Frozen):
    """A roster shift as the user gives it. The ID is only its place in the
    roster (S01, S02 ...), so it says nothing about the case."""

    shift_id: str = Field(pattern=r"^S\d{2}$")
    date: date
    start: time
    finish: time
    meal_break_start: time | None = None
    meal_break_end: time | None = None


class AgentInputs(Frozen):
    """Everything the agent and the eval runner may see of a case."""

    employment_type: EmploymentType
    level: Level
    pay_period: PayPeriod
    roster: tuple[AgentShift, ...]
    payslip: Payslip


def agent_inputs(case: Case) -> AgentInputs:
    """What a real user would give the agent: employment type and level, the
    pay period, the roster and the payslip. No answer, meta, tags or case ID."""
    return AgentInputs(
        employment_type=case.employee.employment_type,
        level=case.employee.level,
        pay_period=case.pay_period,
        roster=tuple(
            AgentShift(
                shift_id=f"S{n:02d}",
                date=s.date,
                start=s.start,
                finish=s.finish,
                meal_break_start=s.meal_break_start,
                meal_break_end=s.meal_break_end,
            )
            for n, s in enumerate(case.roster.shifts, start=1)
        ),
        payslip=case.payslip,
    )
