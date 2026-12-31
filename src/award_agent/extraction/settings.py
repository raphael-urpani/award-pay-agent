"""The API keys (docs/design/extraction.md section 8; the MAPD key, decision 48).

This is the only module that reads .env, or a host's secret store. dotenv_values returns a dict and
doesn't touch os.environ, so the key is never exported to the shell or to
child processes. It is held as a SecretStr and passed straight to the
provider; it is never printed or logged.
"""

from collections.abc import Mapping
from pathlib import Path

from dotenv import dotenv_values
from pydantic import SecretStr

REPO_ROOT = Path(__file__).resolve().parents[3]
ENV_FILE = REPO_ROOT / ".env"
KEY_NAME = "ANTHROPIC_API_KEY"
FWC_KEY_NAME = "FWC_API_KEY"  # the MAPD API (scripts/fetch_mapd.py, decision 48)


class MissingKeyError(RuntimeError):
    """No .env file, or no key in it."""


def load_api_key(env_file: Path = ENV_FILE, name: str = KEY_NAME) -> SecretStr:
    if not env_file.is_file():
        raise MissingKeyError(
            f"no .env file at {env_file}. Create it with one line, {name}=..., "
            "(it is git-ignored)"
        )
    key = (dotenv_values(env_file).get(name) or "").strip()
    if not key:
        raise MissingKeyError(f"{name} is missing or empty in {env_file}")
    return SecretStr(key)


def api_key_from(secrets: Mapping, name: str = KEY_NAME) -> SecretStr:
    """The key from a host's secret store (Streamlit's st.secrets on Community
    Cloud, decision 54). The error names the setting, never its value."""
    key = str(secrets.get(name) or "").strip()
    if not key:
        raise MissingKeyError(f"{name} is missing or empty in the app's secrets")
    return SecretStr(key)
