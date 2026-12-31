"""Demo mode (docs/design/app.md 2.3; step 7).

Five dev cases, one for each outcome, and a sixth that is phone photos of
both documents (photo reading is a key feature), run from the committed
recordings:
extraction from tests/extraction/recordings/claude-sonnet-5-5/ and the
explanation from tests/agent/recordings/claude-sonnet-5-5/, through
replay_model. No network, no key and no spend. The documents the visitor sees
are rendered in memory from the case, as the replay does. Only
agent_inputs(case) is used, never the whole case file.

The question case suggests the main simulated user's answer. With it, or with
"I don't know", the recorded explanation for that answer is used; any other
answer changes the explanation input, so the template explanation is shown,
labelled TEMPLATE_NOTE.

Every demo response carries SAMPLE_NOTICE: these are synthetic documents, not
a real person's pay.
"""

import json
from dataclasses import dataclass
from pathlib import Path

from award_agent.agent.explain import PROMPT_VERSION as EXPLAIN_PROMPT_VERSION
from award_agent.agent.explain import SCHEMA_VERSION as EXPLAIN_SCHEMA_VERSION
from award_agent.agent.explain import Explainer, input_hash
from award_agent.agent.questions import Question
from award_agent.agent.result import ExplanationInput
from award_agent.evals.replay import (
    DEV_DIR,
    EXPLANATION_RECORDINGS,
    EXTRACTION_RECORDINGS,
)
from award_agent.evals.simulated_user import MainUser
from award_agent.extraction.agent import (
    PROMPT_VERSION,
    SCHEMA_VERSION,
    CaseExtraction,
    Document,
    extract_case,
    replay_model,
)
from award_agent.extraction.run import TRUTH
from award_agent.rendering.render import render_case
from award_agent.rules.rates import RateBook
from award_agent.synthetic.load import agent_inputs, load_cases

SAMPLE_NOTICE = (
    "Sample data: a synthetic payslip and roster made up for this demo, "
    "not a real person's pay."
)
TEMPLATE_NOTE = "demo: template explanation, because no live call was made"
KINDS = ("payslip", "roster")
MEDIA_TYPES = {"pdf": "application/pdf", "jpg": "image/jpeg", "png": "image/png"}


@dataclass(frozen=True)
class DemoCase:
    name: str
    case_id: str
    title: str


DEMO_CASES = (
    DemoCase("correct", "DEV-0002", "Paid correctly"),
    DemoCase("underpaid", "DEV-0016", "Fewer hours paid than worked"),
    DemoCase(
        "wrong_rate", "DEV-0050", "Public holiday hours paid at the ordinary rate"
    ),
    DemoCase(
        "needs_confirmation", "DEV-0055", "The gross pay is missing: one question"
    ),
    DemoCase("cant_check", "DEV-0072", "A public holiday the check can't price"),
    DemoCase("photo", "DEV-0001", "A phone photo: paid at a lower level's rate"),
)


class DemoExplainer(Explainer):
    """Replays whichever recorded explanation was made for this exact input
    (the main answer's, or "I don't know"'s); else the template."""

    def __init__(self, records: list[dict]) -> None:
        super().__init__(None)
        self.records = records

    async def explain(self, result: ExplanationInput):
        wanted = (EXPLAIN_PROMPT_VERSION, EXPLAIN_SCHEMA_VERSION, input_hash(result))
        self.model = None
        for r in self.records:
            if (r["prompt_version"], r["schema_version"], r["input_hash"]) == wanted:
                self.model = replay_model(json.dumps(r["responses"]))
                break
        return await super().explain(result)


def _load(path: Path) -> dict | None:
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


class Demo:
    def __init__(
        self,
        *,
        rate_book: RateBook,
        cases_dir: Path = DEV_DIR,
        extraction_dir: Path = EXTRACTION_RECORDINGS,
        explanation_dir: Path = EXPLANATION_RECORDINGS,
    ) -> None:
        self.rate_book = rate_book
        self.extraction_dir = Path(extraction_dir)
        self.explanation_dir = Path(explanation_dir)
        wanted = {c.case_id for c in DEMO_CASES}
        cases = {c.case_id: c for c in load_cases(cases_dir) if c.case_id in wanted}
        self.cases = {c.name: c for c in DEMO_CASES}
        self.inputs = {c.name: agent_inputs(cases[c.case_id]) for c in DEMO_CASES}
        self._documents: dict[str, dict[str, tuple[str, bytes]]] = {}
        self._truths: dict[str, dict[str, object]] = {}

    def get(self, name: str) -> DemoCase | None:
        return self.cases.get(name)

    def listing(self) -> list[dict]:
        return [
            {
                "name": c.name,
                "title": c.title,
                "documents": {k: f"/demo/cases/{c.name}/{k}" for k in KINDS},
                "format": self.format(c.name),
            }
            for c in DEMO_CASES
        ]

    def format(self, name: str) -> str:
        """ "photo" when the payslip is a phone photo, else "pdf" (for the tag)."""
        media_type, _ = self.document(name, "payslip")
        return "pdf" if media_type == "application/pdf" else "photo"

    def sample(self, name: str) -> dict:
        return {"case": name, "title": self.cases[name].title, "notice": SAMPLE_NOTICE}

    def document(self, name: str, kind: str) -> tuple[str, bytes]:
        """The media type and bytes of a case's document, rendered in memory."""
        if name not in self._documents:
            case = self.cases[name]
            files = render_case(case.case_id, self.inputs[name], self.rate_book).files
            docs = {}
            for file_name, data in files.items():
                stem, _, ext = file_name.partition(".")
                if stem in KINDS and ext in MEDIA_TYPES:
                    docs[stem] = (MEDIA_TYPES[ext], data)
            self._documents[name] = docs
            self._truths[name] = {
                k: TRUTH[k].model_validate_json(files[f"{k}.truth.json"]) for k in KINDS
            }
        return self._documents[name][kind]

    def truths(self, name: str) -> dict[str, object]:
        """What each rendered document prints (its truth sidecar), for tests."""
        self.document(name, KINDS[0])
        return self._truths[name]

    async def extraction(self, name: str) -> CaseExtraction:
        """The recorded extraction responses, through the real extraction code."""
        case_id = self.cases[name].case_id
        models = {}
        for kind in KINDS:
            record = _load(self.extraction_dir / f"{case_id}-{kind}.json")
            if record is None or (
                record["prompt_version"],
                record["schema_version"],
            ) != (
                PROMPT_VERSION,
                SCHEMA_VERSION,
            ):
                raise LookupError(f"no current recording for {case_id} {kind}")
            models[kind] = replay_model(json.dumps(record["responses"]))
        empty = {k: Document(k, b"", "application/pdf") for k in KINDS}
        return await extract_case(empty["payslip"], empty["roster"], models)

    def explainer(self, name: str) -> DemoExplainer:
        case_id = self.cases[name].case_id
        names = (f"{case_id}-explanation.json", f"{case_id}-dont_know-explanation.json")
        records = [
            r for n in names if (r := _load(self.explanation_dir / n)) is not None
        ]
        return DemoExplainer(records)

    def suggested(self, name: str, questions: list[Question]) -> dict[str, str]:
        """The main simulated user's answer to each question, offered first."""
        replies = MainUser(self.inputs[name]).answer(questions)
        return {r.target: r.text for r in replies}
