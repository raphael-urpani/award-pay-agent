"""The end-to-end agent eval on the dev set, replaying recordings: no API calls.

    uv run python scripts/run_agent_eval.py --replay
    uv run python scripts/run_agent_eval.py --replay --summary "$GITHUB_STEP_SUMMARY"

Fails (exit 1) on a missed underpayment, a false alarm, an explanation that
fails the grounding check after its retry, a stale recording, or verdict
accuracy below the last accepted run (decision 41). --live (stage 6c) makes live
explanation calls: only when asked, naming the cases and the model; it shows the
estimate and the stage 6 budget and asks for a typed confirmation first.
Design: docs/design/agent.md sections 6 and 7.
"""

from award_agent.evals.replay import main

if __name__ == "__main__":
    raise SystemExit(main())
