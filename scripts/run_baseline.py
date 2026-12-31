"""See src/award_agent/evals/baseline_run.py for what this does and its options.

Live mode calls the Anthropic API: run it only when asked, naming the cases
and the model. It shows the estimate and the stage 6 budget, and asks for a
typed confirmation before anything is sent.
"""

import sys

from award_agent.evals.baseline_run import main

if __name__ == "__main__":
    sys.exit(main())
