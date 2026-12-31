"""The response cache (docs/design/extraction.md section 7.3).

The key covers the model, the call settings, the prompt and schema versions,
the document kind and the document's bytes, so re-running an unchanged case
is free and a changed prompt or schema never reuses a stale answer. The
cache lives in .cache/extraction/ (git-ignored).
"""

import hashlib
import json
from collections.abc import Mapping
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
CACHE_DIR = REPO_ROOT / ".cache" / "extraction"


def cache_key(
    *,
    model: str,
    settings: Mapping,
    prompt_version: str,
    schema_version: str,
    document: str,
    data: bytes,
) -> str:
    payload = {
        "model": model,
        "settings": settings,
        "prompt_version": prompt_version,
        "schema_version": schema_version,
        "document": document,
        "data_sha256": hashlib.sha256(data).hexdigest(),
    }
    text = json.dumps(payload, sort_keys=True, default=str)
    return hashlib.sha256(text.encode()).hexdigest()


class ResponseCache:
    """One JSON file per key. With enabled=False (--no-cache) nothing is
    read from it, but fresh answers are still written."""

    def __init__(self, folder: Path, *, enabled: bool = True) -> None:
        self.folder = Path(folder)
        self.enabled = enabled

    def _path(self, key: str) -> Path:
        return self.folder / f"{key}.json"

    def get(self, key: str) -> dict | None:
        if not self.enabled or not self._path(key).is_file():
            return None
        return json.loads(self._path(key).read_text(encoding="utf-8"))

    def put(self, key: str, entry: dict) -> None:
        self.folder.mkdir(parents=True, exist_ok=True)
        self._path(key).write_text(json.dumps(entry, sort_keys=True), encoding="utf-8")
