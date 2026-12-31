"""Settings for the whole test suite.

No test may call a model API: PydanticAI refuses every real model request
while ALLOW_MODEL_REQUESTS is False (docs/design/extraction.md section 7.2).
The banner and the daily version check are off, so tests make no network
calls of their own.
"""

import os

os.environ.setdefault("PYDANTIC_AI_NO_VERSION_CHECK", "1")
os.environ.setdefault("PYDANTIC_AI_NO_BANNER", "1")

from pydantic_ai import models

models.ALLOW_MODEL_REQUESTS = False
