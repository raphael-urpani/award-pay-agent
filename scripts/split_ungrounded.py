"""Ungrounded numbers over the baseline subset, split fairly, for baseline B
(Opus), baseline A (Sonnet, its 30 cases only) and the agent (from its
explanation recordings). No API calls. Needs data/raw/ (the pay guide and the
award) and the rendered dev documents, so it runs locally, never in CI.

    uv run python scripts/split_ungrounded.py            # the 60 cases
    uv run python scripts/split_ungrounded.py --cases 30 # variant A's 30
    uv run python scripts/split_ungrounded.py --heldout  # totals only

--heldout splits baseline B's and the agent's held-out explanations
(evals/heldout/live/) and prints counts only: no numbers, no case IDs.
"""

import argparse
import asyncio
import json
from collections import Counter
from datetime import timedelta
from pathlib import Path

from award_agent.evals import baseline_run, replay
from award_agent.evals.baseline import (
    GUIDE_PATH,
    load_guide,
    run_baseline_case,
    ungrounded_numbers,
)
from award_agent.evals.simulated_user import MainUser
from award_agent.evals.subset import load_subset
from award_agent.evals.ungrounded_split import Sources, split_ungrounded
from award_agent.extraction.agent import replay_model
from award_agent.extraction.run import rendered_documents
from award_agent.synthetic.load import agent_inputs, load_cases

ROOT = Path(__file__).resolve().parents[1]
AWARD_PATH = ROOT / "data" / "raw" / "ma000119.pdf"
AGENT_RECORDINGS = ROOT / "tests" / "agent" / "recordings" / "claude-sonnet-5-5"
WRITERS = {  # name: (model, variant); the agent is read from its own recordings
    "Baseline B (Opus)": ("claude-opus-5-5", "B"),
    "Baseline A (Sonnet)": ("claude-sonnet-5-5", "A"),
    "Agent": None,
}


def _agent_text(case_id: str) -> str | None:
    path = AGENT_RECORDINGS / f"{case_id}-explanation.json"
    if not path.is_file():
        return None
    record = json.loads(path.read_text(encoding="utf-8"))
    for part in record["responses"][-1]["parts"]:
        content = part.get("content")
        if isinstance(content, str):
            try:
                return json.loads(content).get("explanation", content)
            except (ValueError, AttributeError):
                return content
    return None


def _baseline_text(
    model, variant, case, payslip, roster, holidays, guide
) -> str | None:
    path = baseline_run.recording_path(
        baseline_run.RECORDINGS, model, variant, case.case_id
    )
    if not path.is_file():
        return None
    record = json.loads(path.read_text(encoding="utf-8"))
    run = asyncio.run(
        run_baseline_case(
            variant,
            payslip,
            roster,
            holidays,
            guide,
            replay_model(json.dumps(record["responses"])),
            user=MainUser(agent_inputs(case)),
        )
    )
    return run.answer.explanation if run.answer else None


def main(argv=None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--cases", type=int, default=60, help="the first N")
    parser.add_argument("--heldout", action="store_true", help="totals only")
    args = parser.parse_args(argv)
    n = args.cases
    sources = Sources.load(GUIDE_PATH, AWARD_PATH)
    if args.heldout:
        from award_agent.evals.heldout import ungrounded_table
        from award_agent.synthetic.load import HELDOUT_DIR

        rate_book, calendar = replay._rules()
        for line in ungrounded_table(
            HELDOUT_DIR,
            sources=sources,
            guide=load_guide(),
            rate_book=rate_book,
            calendar=calendar,
        ):
            print(line)
        return 0
    cases = {c.case_id: c for c in load_cases(ROOT / "data" / "synthetic" / "dev")}
    rate_book, calendar = replay._rules()
    docs = rendered_documents(baseline_run.RENDERED)
    guide = load_guide()
    totals = {w: Counter() for w in WRITERS}
    items = {
        w: {"sources": Counter(), "invented": Counter(), "case_dates": Counter()}
        for w in totals
    }
    for case_id in load_subset()[:n]:
        case = cases[case_id]
        payslip, roster, holidays, p_truth, r_truth = baseline_run._documents_and_truth(
            case, rate_book, calendar, docs
        )
        result = baseline_run.engine_result(case, rate_book, calendar)
        inputs = agent_inputs(case)
        pp = inputs.pay_period
        dates = {  # the pay period and the day after it
            pp.start + timedelta(days=n) for n in range((pp.end - pp.start).days + 2)
        }
        texts = {
            who: (
                _agent_text(case_id)
                if spec is None
                else _baseline_text(*spec, case, payslip, roster, holidays, guide)
            )
            for who, spec in WRITERS.items()
        }
        for who, text in texts.items():
            if text is None:
                totals[who]["not recorded"] += 1
                continue
            totals[who]["cases"] += 1
            found = ungrounded_numbers(text, result, p_truth, r_truth)
            s = split_ungrounded(text, found, sources, dates)
            for name, got in (
                ("sources", s.in_sources),
                ("invented", s.invented),
                ("case_dates", s.case_dates),
            ):
                totals[who][name] += len(got)
                items[who][name].update(got)
    print("| | " + " | ".join(WRITERS) + " |")
    print("|---" * (len(WRITERS) + 1) + "|")
    rows = (
        ("Cases", "cases"),
        ("Not in the result or documents, as counted", None),
        ("in the pay guide or award (true, not ours)", "sources"),
        ("found nowhere (own working or invented)", "invented"),
        ("a date of the case after all (taken out)", "case_dates"),
    )
    for label, key in rows:
        if key is None:
            vals = [
                sum(totals[w][k] for k in ("sources", "invented", "case_dates"))
                for w in WRITERS
            ]
        else:
            vals = [totals[w][key] for w in WRITERS]
        print(f"| {label} | " + " | ".join(str(v) for v in vals) + " |")
    print(
        "| Not recorded | "
        + " | ".join(str(totals[w]["not recorded"]) for w in WRITERS)
        + " |"
    )
    for who in WRITERS:
        for name in ("sources", "invented", "case_dates"):
            if items[who][name]:
                listed = ", ".join(
                    f"{k} ({n})" for k, n in items[who][name].most_common()
                )
                print(f"\n{who}, {name}: {listed}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
