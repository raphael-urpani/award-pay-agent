"""The end-to-end eval in replay mode: no API calls (agent design section 7;
decision 41).

Each dev case's documents are built from agent_inputs(case) (the PDFs and
their truth; scan and photo images aren't drawn, since a replay doesn't read
the bytes). The recorded Sonnet extraction responses are replayed, the
simulated user answers, and the engine, verdict and grounding check run for
real. Explanations are replayed from tests/agent/recordings/ where they have
been recorded; until then the template is used, and counted.

A recording whose prompt, schema or input no longer matches the code is
stale: the run fails, and only a live run (stage 6c) can re-record it.
Live runs are not part of this command.
"""

import argparse
import asyncio
import json
import os
import re
import sys
from collections.abc import Sequence
from decimal import Decimal
from pathlib import Path

from award_agent.agent.explain import (
    EXPLANATION_MODEL,
    Explainer,
    Explanation,
    input_hash,
)
from award_agent.agent.explain import PROMPT_VERSION as EXPLAIN_PROMPT_VERSION
from award_agent.agent.explain import SCHEMA_VERSION as EXPLAIN_SCHEMA_VERSION
from award_agent.agent.flow import run_agent
from award_agent.agent.result import ExplanationInput
from award_agent.evals.metrics import (
    CaseRecord,
    effect_of,
    metrics_table,
    summarise,
    threshold_failures,
)
from award_agent.evals.simulated_user import MainUser
from award_agent.evals.spend import LEDGER
from award_agent.extraction.agent import (
    PROMPT_VERSION,
    SCHEMA_VERSION,
    Document,
    replay_model,
)
from award_agent.extraction.costs import Usage, call_cost, load_prices, usage_cost
from award_agent.extraction.score import answer_key
from award_agent.extraction.settings import ENV_FILE
from award_agent.rendering.choose import RENDER_SEED, choose
from award_agent.rendering.render import build_documents
from award_agent.rules.holidays import HolidayCalendar, load_public_holidays
from award_agent.rules.rates import (
    RateBook,
    default_rate_book,
)
from award_agent.synthetic.load import HELDOUT_DIR, agent_inputs, load_cases

REPO_ROOT = Path(__file__).resolve().parents[3]
DEV_DIR = REPO_ROOT / "data" / "synthetic" / "dev"
PROCESSED = REPO_ROOT / "data" / "processed"
EXTRACTION_MODEL = "claude-sonnet-5-5"
EXTRACTION_RECORDINGS = (
    REPO_ROOT / "tests" / "extraction" / "recordings" / EXTRACTION_MODEL
)
EXPLANATION_RECORDINGS = (
    REPO_ROOT / "tests" / "agent" / "recordings" / EXPLANATION_MODEL
)
RUNS_DIR = REPO_ROOT / "evals" / "runs" / "agent"
DURATION = re.compile(r"PT(?:(\d+)H)?(?:(\d+)M)?(?:([\d.]+)S)?")


def _seconds(duration: str | None) -> float:
    m = DURATION.fullmatch(duration or "")
    if not m:
        return 0.0
    return int(m[1] or 0) * 3600 + int(m[2] or 0) * 60 + float(m[3] or 0)


def _response_seconds(record: dict) -> float:
    return sum(_seconds(r.get("duration")) for r in record["responses"])


class RecordedExplainer(Explainer):
    """Replays a recorded explanation, if its input still matches."""

    def __init__(self, record: dict | None) -> None:
        super().__init__(None)
        self.record = record
        self.stale = False

    async def explain(self, result: ExplanationInput) -> Explanation:
        r = self.record
        if r is None:
            return await super().explain(result)
        if (r["prompt_version"], r["schema_version"], r["input_hash"]) != (
            EXPLAIN_PROMPT_VERSION,
            EXPLAIN_SCHEMA_VERSION,
            input_hash(result),
        ):
            self.stale = True
            return await super().explain(result)
        self.model = replay_model(json.dumps(r["responses"]))
        return await super().explain(result)


def _rules():
    rate_book = default_rate_book()
    calendar = load_public_holidays(
        PROCESSED / "victorian_public_holidays_2019_2028.ics"
    )
    return rate_book, calendar


def _load(path: Path) -> dict | None:
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


def replay_cases(
    cases: Sequence,
    *,
    rate_book: RateBook,
    calendar: HolidayCalendar,
    extraction_dir: Path = EXTRACTION_RECORDINGS,
    explanation_dir: Path = EXPLANATION_RECORDINGS,
) -> tuple[list[CaseRecord], list[str]]:
    prices = load_prices()
    records: list[CaseRecord] = []
    stale: list[str] = []
    for case in cases:
        inputs = agent_inputs(case)
        choice = choose(case.case_id, inputs.employment_type, RENDER_SEED)
        payslip, roster = build_documents(inputs, choice, rate_book)
        recorded = {}
        for kind in ("payslip", "roster"):
            name = f"{case.case_id}-{kind}.json"
            record = _load(Path(extraction_dir) / name)
            if record is None:
                stale.append(f"{name} (missing)")
            elif (record["prompt_version"], record["schema_version"]) != (
                PROMPT_VERSION,
                SCHEMA_VERSION,
            ):
                stale.append(name)
            else:
                recorded[kind] = record
        if len(recorded) < 2:
            continue
        explanation_name = f"{case.case_id}-explanation.json"
        explainer = RecordedExplainer(_load(Path(explanation_dir) / explanation_name))
        run = asyncio.run(
            run_agent(
                Document("payslip", payslip.pdf, "application/pdf"),
                Document("roster", roster.pdf, "application/pdf"),
                models={
                    k: replay_model(json.dumps(r["responses"]))
                    for k, r in recorded.items()
                },
                user=MainUser(inputs),
                rate_book=rate_book,
                calendar=calendar,
                explainer=explainer,
            )
        )
        if explainer.stale:
            stale.append(explanation_name)
        price = prices[EXTRACTION_MODEL]
        cost = sum(
            (
                call_cost(
                    price, r["usage"]["input_tokens"], r["usage"]["output_tokens"]
                )
                for r in recorded.values()
            ),
            Decimal(0),
        )
        e = run.explanation
        explanation_recorded = explainer.record is not None and not explainer.stale
        batch = bool(explanation_recorded and explainer.record.get("batch"))
        if explanation_recorded:
            cost += usage_cost(
                prices[explainer.record.get("model", EXPLANATION_MODEL)],
                Usage(**explainer.record["usage"]),
                batch=batch,
            )
        latency = max(_response_seconds(r) for r in recorded.values())
        if explanation_recorded and not batch:
            # A batch call's timing measures the queue, not the model (design 5.2).
            latency += _response_seconds(explainer.record)
        key = answer_key(case)
        first = run.rounds[0].questions if run.rounds else ()
        records.append(
            CaseRecord(
                case_id=case.case_id,
                format=choice.format.value,
                payslip_layout=choice.payslip_layout,
                roster_layout=choice.roster_layout,
                expected_verdict=key.verdict.value,
                expected_underpayment=key.underpayment,
                outcome=run.outcome.value,
                underpayment=run.underpayment,
                effect=effect_of(
                    key.verdict.value,
                    key.underpayment,
                    run.outcome.value,
                    run.underpayment,
                ),
                asked_first_round=bool(first),
                needs_confirmation_first_round=any(
                    q.code.startswith(("field.", "check.")) for q in first
                ),
                questions=sum(len(r.questions) for r in run.rounds),
                rounds=len(run.rounds),
                explanation_recorded=explanation_recorded,
                explanation_source=e.source,
                first_attempt_rejected=e.first_attempt_passed is False,
                rejected_after_retry=e.rejected_after_retry,
                fallback_used=e.fallback_used,
                words=len(e.body.split()) if e.source == "llm" else None,
                cost_usd=cost,
                latency_s=latency or None,
            )
        )
    return records, stale


def _positive(text: str) -> int:
    value = int(text)
    if value < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return value


def parse_options(argv: Sequence[str] | None) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        prog="scripts/run_agent_eval.py",
        description="End-to-end eval on the dev set: --replay (no API calls, CI) or "
        "--live (calls the API; only when asked, naming the cases and the model).",
    )
    mode = p.add_mutually_exclusive_group(required=True)
    mode.add_argument("--replay", action="store_true", help="replay recordings")
    mode.add_argument("--live", action="store_true", help="live explanations (API)")
    p.add_argument("--case-ids", nargs="+", help="named dev cases only")
    p.add_argument(
        "--summary", type=Path, help="append the metrics table here (CI job summary)"
    )
    p.add_argument("--out", type=Path, default=RUNS_DIR / "ci-latest.json")
    p.add_argument("--accepted", type=Path, default=RUNS_DIR / "accepted.json")
    p.add_argument(
        "--accept", action="store_true", help="record this run as the accepted floor"
    )
    live = p.add_argument_group("live mode")
    live.add_argument("--cases", type=_positive, help="how many cases (required)")
    live.add_argument("--offset", type=int, default=None, help="skip this many first")
    live.add_argument("--model", choices=sorted(load_prices()), help="required")
    live.add_argument(
        "--user", choices=["main", "dont-know", "scripted"], default="main"
    )
    live.add_argument(
        "--injection", action="store_true", help="the one-case injection run"
    )
    live.add_argument("--batch", action="store_true", help="by the Batch API")
    live.add_argument("--chunk-size", type=_positive, default=50)
    live.add_argument("--max-cost", type=Decimal, default=None, help="USD")
    live.add_argument("--confirm-full-run", action="store_true")
    live.add_argument(
        "--heldout",
        action="store_true",
        help="the version 1 held-out run (decision 42): every held-out case, once",
    )
    args = p.parse_args(argv)
    if args.heldout:
        if not args.live:
            p.error("--heldout is a live run: use it with --live")
        if (
            args.batch
            or args.case_ids
            or args.offset is not None
            or args.user != "main"
            or args.injection
        ):
            p.error(
                "--heldout runs the main user on every held-out case by normal "
                "calls: no --batch, --case-ids, --offset, --user or --injection"
            )
        if args.model is not None and args.model != EXPLANATION_MODEL:
            p.error(
                f"--heldout runs the agent's explanation model, {EXPLANATION_MODEL}"
            )
    if args.live:
        if args.cases is None or args.model is None:
            p.error("--live needs --cases and --model")
        if args.case_ids and len(args.case_ids) != args.cases:
            p.error("--case-ids must name exactly --cases cases")
        if args.cases > 20 and not args.confirm_full_run:
            p.error("a run of more than 20 cases needs --confirm-full-run")
        if args.injection and (args.cases != 1 or args.user != "main" or args.batch):
            p.error("--injection is a one-case normal run: --cases 1, the main user")
    elif any(
        (
            args.cases,
            args.model,
            args.injection,
            args.batch,
            args.offset,
            args.max_cost,
            args.heldout,
        )
    ):
        p.error("--cases, --model and the other live options need --live")
    return args


def main(
    argv: Sequence[str] | None = None,
    *,
    make_model=None,
    confirm=input,
    out=print,
    env_file: Path = ENV_FILE,
    ledger_path: Path = LEDGER,
    recordings_dir: Path = EXPLANATION_RECORDINGS.parent,
    runs_dir: Path = RUNS_DIR,
    batching=None,
    heldout_dir: Path = HELDOUT_DIR,
    git=None,
    frozen: dict | None = None,
) -> int:
    args = parse_options(argv)
    if args.live and args.heldout:
        from award_agent.evals.heldout import default_git, run_agent_heldout

        rate_book, calendar = _rules()
        return run_agent_heldout(
            args,
            load_cases(heldout_dir, heldout=True),
            rate_book=rate_book,
            calendar=calendar,
            make_model=make_model,
            confirm=confirm,
            out=out,
            env_file=env_file,
            heldout_dir=heldout_dir,
            git=git or default_git,
            frozen=frozen,
        )
    cases = load_cases(DEV_DIR)  # the dev set only: --heldout is above
    if args.live:
        from award_agent.evals.live import default_batching, main_live

        rate_book, calendar = _rules()
        return main_live(
            args,
            cases,
            rate_book=rate_book,
            calendar=calendar,
            make_model=make_model,
            confirm=confirm,
            out=out,
            env_file=env_file,
            ledger_path=ledger_path,
            recordings_dir=recordings_dir,
            runs_dir=runs_dir,
            extraction_dir=EXTRACTION_RECORDINGS,
            batching=batching or default_batching,
        )
    if args.case_ids:
        by_id = {c.case_id: c for c in cases}
        unknown = [c for c in args.case_ids if c not in by_id]
        if unknown:
            print(f"Unknown dev cases: {', '.join(unknown)}", file=sys.stderr)
            return 2
        cases = [by_id[c] for c in args.case_ids]
    rate_book, calendar = _rules()
    records, stale = replay_cases(cases, rate_book=rate_book, calendar=calendar)
    summary = summarise(records)
    accepted = None
    if not args.accept and args.accepted.exists():
        accepted = json.loads(args.accepted.read_text(encoding="utf-8"))
    failures = threshold_failures(summary, accepted=accepted, stale=stale)
    table = metrics_table(summary)
    report = "## End-to-end eval (replay, no API calls)\n\n" + table + "\n"
    report += (
        "\n"
        + (
            "\n".join(f"- FAIL: {f}" for f in failures)
            if failures
            else "All thresholds passed."
        )
        + "\n"
    )
    print(report)
    if args.summary:
        with args.summary.open("a", encoding="utf-8") as f:
            f.write(report)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    out = {
        **summary,
        "stale": stale,
        "failures": failures,
        "cases": [r.model_dump(mode="json") for r in records],
    }
    args.out.write_text(json.dumps(out, indent=2, default=str) + "\n", encoding="utf-8")
    if args.accept:
        if failures:
            print("Not accepted: the run fails a threshold.", file=sys.stderr)
            return 1
        args.accepted.write_text(
            json.dumps(
                {
                    "verdict_accuracy": summary["all"]["verdict_accuracy"],
                    "cases": summary["all"]["cases"],
                },
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
    return 1 if failures else 0


if __name__ == "__main__":
    os.environ.setdefault("PYDANTIC_AI_NO_VERSION_CHECK", "1")
    sys.exit(main())
