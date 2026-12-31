"""scripts/run_judge.py: the judge's live run and its replay (design 6.1;
decision 40).

    uv run python scripts/run_judge.py --live --model claude-sonnet-5-5 --cases 30 --confirm-full-run
    uv run python scripts/run_judge.py --replay --model claude-sonnet-5-5 --cases 30

It judges the agent's and baseline B's explanations for the first N cases
of the baseline subset (30 cases: 60 explanations), each against the
engine's structured result for its case. Both must be recorded first: the
agent's by a live agent run, the baseline's by a live baseline run.

Each judgement is recorded to tests/evals/recordings/judge/<model>/
<case>-<writer>-judge.json; a case already judged with the current prompt
is replayed, not sent again. Scores go to evals/runs/judge/scores.jsonl,
one line per explanation. The judge's prompt never says which writer wrote
an explanation.
"""

import argparse
import asyncio
import hashlib
import json
from collections.abc import Callable, Sequence
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

from award_agent.agent.flow import run_agent
from award_agent.evals.baseline import RECORDINGS as BASELINE_RECORDINGS
from award_agent.evals.baseline_run import DEV_DIR
from award_agent.evals.baseline_run import _current as baseline_current
from award_agent.evals.baseline_run import recording_path as baseline_recording
from award_agent.evals.batching import LIMIT_ERRORS, refusal_line
from award_agent.evals.judge import (
    CRITERIA,
    JUDGE_MODEL,
    PROMPT_VERSION,
    SCHEMA_VERSION,
    judge_explanation,
    judge_prompt,
)
from award_agent.evals.labels import JudgeItem
from award_agent.evals.live import _extraction_models
from award_agent.evals.replay import EXPLANATION_RECORDINGS, RecordedExplainer, _load
from award_agent.evals.simulated_user import MainUser
from award_agent.evals.spend import (
    EXTRACTION_RECORDINGS,
    LEDGER,
    OPUS,
    BudgetError,
    BudgetStop,
    Ledger,
    SpendTracker,
    judge_estimate,
    usd,
)
from award_agent.evals.subset import load_subset
from award_agent.extraction.agent import Document, live_model, replay_model
from award_agent.extraction.costs import load_prices, scrub, usage_cost
from award_agent.extraction.settings import ENV_FILE, MissingKeyError, load_api_key
from award_agent.rendering.choose import RENDER_SEED, choose
from award_agent.rendering.render import build_documents
from award_agent.synthetic.load import agent_inputs, load_cases

REPO_ROOT = Path(__file__).resolve().parents[3]
RECORDINGS = REPO_ROOT / "tests" / "evals" / "recordings" / "judge"
SCORES = REPO_ROOT / "evals" / "runs" / "judge" / "scores.jsonl"
JUDGED_CASES = 30
BASELINE_VARIANT, BASELINE_MODEL = "B", OPUS


def parse_options(argv: Sequence[str] | None) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        prog="scripts/run_judge.py", description=__doc__.split("\n")[0]
    )
    mode = p.add_mutually_exclusive_group(required=True)
    mode.add_argument("--live", action="store_true", help="calls the API")
    mode.add_argument("--replay", action="store_true", help="from the recordings")
    p.add_argument("--model", choices=[JUDGE_MODEL], required=True)
    p.add_argument("--cases", type=int, required=True, help="the first N subset cases")
    p.add_argument("--max-cost", type=Decimal, default=None, help="USD")
    p.add_argument("--confirm-full-run", action="store_true")
    args = p.parse_args(argv)
    if not 1 <= args.cases <= JUDGED_CASES:
        p.error(f"the judge runs on 1 to {JUDGED_CASES} cases")
    if args.live and args.cases > 20 and not args.confirm_full_run:
        p.error("a run of more than 20 cases needs --confirm-full-run")
    return args


def judge_items(n: int = JUDGED_CASES):
    """(items, results) for the first n subset cases, or why they can't be
    built: the agent's recorded explanation and baseline B's, and the
    engine's structured result for each case."""
    from award_agent.evals.replay import _rules

    rate_book, calendar = _rules()
    cases = {c.case_id: c for c in load_cases(DEV_DIR)}
    items, results = [], {}
    for case_id in load_subset()[:n]:
        case = cases[case_id]
        inputs = agent_inputs(case)
        choice = choose(case_id, inputs.employment_type, RENDER_SEED)
        p, r = build_documents(inputs, choice, rate_book)
        models = _extraction_models(case_id, EXTRACTION_RECORDINGS)
        if isinstance(models, str):
            return models
        record = _load(EXPLANATION_RECORDINGS / f"{case_id}-explanation.json")
        if record is None:
            return f"{case_id}-explanation.json is missing: run the agent live first"
        explainer = RecordedExplainer(record)
        run = asyncio.run(
            run_agent(
                Document("payslip", p.pdf, "application/pdf"),
                Document("roster", r.pdf, "application/pdf"),
                models=models,
                user=MainUser(inputs),
                rate_book=rate_book,
                calendar=calendar,
                explainer=explainer,
            )
        )
        if explainer.stale:
            return f"{case_id}-explanation.json is stale: re-record it"
        path = baseline_recording(
            BASELINE_RECORDINGS, BASELINE_MODEL, BASELINE_VARIANT, case_id
        )
        b = _load(path)
        if b is None or not baseline_current(b, BASELINE_VARIANT):
            return f"baseline {BASELINE_VARIANT} {case_id}.json is missing or stale"
        answer = _baseline_explanation(b)
        if answer is None:
            return f"baseline {BASELINE_VARIANT} {case_id} has no answer to judge"
        results[case_id] = run.result
        common = {
            "case_id": case_id,
            "outcome": run.outcome.value,
            "format": choice.format.value,
        }
        items.append(
            JudgeItem(
                writer="agent",
                fallback_used=run.explanation.fallback_used,
                text=run.explanation.text,
                **common,
            )
        )
        items.append(JudgeItem(writer="baseline", text=answer, **common))
    return items, results


def _baseline_explanation(record: dict) -> str | None:
    """The explanation in the baseline's last answer."""
    from award_agent.evals.baseline import BaselineAnswer

    if record.get("unanswered"):
        return None
    for response in reversed(record["responses"]):
        for part in response.get("parts", []):
            if part.get("part_kind") == "text":
                try:
                    return BaselineAnswer.model_validate_json(
                        part["content"]
                    ).explanation
                except ValueError:
                    continue
    return None


def _name(item: JudgeItem) -> str:
    return f"{item.case_id}-{item.writer}-judge.json"


def _input_hash(result, text) -> str:
    return hashlib.sha256(judge_prompt(result, text).encode()).hexdigest()[:16]


def main(
    argv: Sequence[str] | None = None,
    *,
    make_model=None,
    confirm=input,
    out=print,
    env_file: Path = ENV_FILE,
    ledger_path: Path = LEDGER,
    recordings_dir: Path = RECORDINGS,
    scores_path: Path = SCORES,
    items: Callable | None = None,
) -> int:
    args = parse_options(argv)
    found = (items or (lambda: judge_items(args.cases)))()
    if isinstance(found, str):
        out(f"Stopped: {found}")
        return 2
    all_items, results = found
    wanted = sorted({i.case_id for i in all_items})[: args.cases]
    chosen = [i for i in all_items if i.case_id in wanted]
    folder = Path(recordings_dir) / args.model

    def current(item) -> dict | None:
        record = _load(folder / _name(item))
        if record and (
            record["prompt_version"],
            record["schema_version"],
            record["input_hash"],
        ) == (
            PROMPT_VERSION,
            SCHEMA_VERSION,
            _input_hash(results[item.case_id], item.text),
        ):
            return record
        return None

    todo = [i for i in chosen if current(i) is None]
    if args.replay and todo:
        out(
            f"Not recorded or stale ({len(todo)}): "
            + ", ".join(_name(i) for i in todo[:10])
        )
        return 1
    tracker = model = None
    if todo:
        price = load_prices()[args.model]
        estimate = judge_estimate(price, len(todo))
        run_id = f"{datetime.now(UTC):%Y%m%dT%H%M%S%fZ}-judge-{args.model}"
        tracker = SpendTracker(Ledger(ledger_path), run=run_id, max_cost=args.max_cost)
        for line in tracker.header(
            estimate, f"the judge on {len(todo)} explanations ({args.model})"
        ):
            out(line)
        try:
            tracker.check_start(estimate)
            key = load_api_key(env_file)
        except BudgetError as e:
            out(f"Stopped: {e}")
            return 2
        except MissingKeyError as e:
            out(f"Stopped before the first call: {scrub(str(e))}")
            return 2
        cases = len({i.case_id for i in todo})
        phrase = f"send {cases} case{'s' if cases != 1 else ''} to {args.model}"
        if (
            confirm(
                f'Type "{phrase}" to send {len(todo)} explanations, or anything else to stop: '
            ).strip()
            != phrase
        ):
            out("Not confirmed: nothing was sent.")
            return 2
        model = (
            make_model(args.model, "judge")
            if make_model
            else live_model(args.model, key)
        )
        bound = judge_estimate(price, 1).high * 2

    lines, stopped = [], None
    for item in chosen:
        result = results[item.case_id]
        record = current(item)
        if record is not None:
            judged = asyncio.run(
                judge_explanation(
                    result, item.text, replay_model(json.dumps(record["responses"]))
                )
            )
        else:
            try:
                tracker.guard(bound, _name(item))
            except BudgetStop as e:
                stopped = str(e)
                break
            try:
                judged = asyncio.run(judge_explanation(result, item.text, model))
            except LIMIT_ERRORS as e:
                stopped = refusal_line(e, f"{item.case_id} ({item.writer})")
                break
            tracker.record(
                model=args.model,
                kind="judge",
                case_id=item.case_id,
                usage=judged.usage,
                batch=False,
            )
            folder.mkdir(parents=True, exist_ok=True)
            (folder / _name(item)).write_text(
                scrub(
                    json.dumps(
                        {
                            "case_id": item.case_id,
                            "writer": item.writer,
                            "model": args.model,
                            "prompt_version": PROMPT_VERSION,
                            "schema_version": SCHEMA_VERSION,
                            "input_hash": _input_hash(result, item.text),
                            "usage": judged.usage.model_dump(),
                            "cost_usd": str(
                                usage_cost(
                                    load_prices()[args.model], judged.usage, batch=False
                                )
                            ),
                            "recorded_on": date.today().isoformat(),
                            "responses": json.loads(judged.recording),
                        },
                        indent=2,
                        sort_keys=True,
                    )
                )
                + "\n",
                encoding="utf-8",
            )
        lines.append(
            {
                "case_id": item.case_id,
                "writer": item.writer,
                "outcome": item.outcome,
                "format": item.format,
                "passed": judged.passed,
                "scores": {c: judged.scores[c].model_dump() for c in CRITERIA},
                "model_scores": {
                    c: judged.model_scores[c].model_dump() for c in CRITERIA
                },
                "code_violations": list(judged.code_violations),
            }
        )
    Path(scores_path).parent.mkdir(parents=True, exist_ok=True)
    Path(scores_path).write_text(
        "".join(json.dumps(x) + "\n" for x in lines), encoding="utf-8"
    )
    for writer in ("agent", "baseline"):
        mine = [x for x in lines if x["writer"] == writer]
        if mine:
            per = ", ".join(
                f"{c} {sum(x['scores'][c]['passed'] for x in mine)}/{len(mine)}"
                for c in CRITERIA
            )
            out(
                f"{writer}: {sum(x['passed'] for x in mine)} of {len(mine)} pass all; {per}"
            )
    out(
        "Judge scores count only once hand labels agree at 85% (decision 40): "
        "run scripts/label_explanations.py agreement"
    )
    if tracker is not None:
        out(
            f"Spent {usd(tracker.spent_run)}; stage 6 total {usd(tracker.spent)} of {usd(tracker.budget)}"
        )
    if stopped:
        out(f"Stopped: {stopped}")
        return 1
    return 0
