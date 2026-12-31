"""Read payslips and rosters into agent_inputs(case)'s fields (stage 5c).

The LLM only copies text as printed (layer 1); code parses it (layer 2),
checks it, and the rules engine does all the pay maths. Design:
docs/design/extraction.md; decisions 29-33.

PydanticAI's start-up banner and its daily version check (a network call)
are turned off here, before it is imported. These are flags, not secrets.
"""

import os

os.environ.setdefault("PYDANTIC_AI_NO_VERSION_CHECK", "1")
os.environ.setdefault("PYDANTIC_AI_NO_BANNER", "1")
