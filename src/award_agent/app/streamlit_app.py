"""The Streamlit Community Cloud entrypoint (decision 54).

Cloud runs `streamlit run src/award_agent/app/streamlit_app.py` and installs
requirements.txt from this folder; it doesn't install the project, so src/ is
put on the path. The backend (app/inprocess.py) is built once per process and
shared by every visitor's session, so the caps and the places are the app's,
not a session's. The secrets go to the backend only; this page shows none.

Locally: uv run streamlit run src/award_agent/app/streamlit_app.py
(with no .streamlit/secrets.toml, the demo only)."""

import sys
from pathlib import Path

SRC = Path(__file__).resolve().parents[2]
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

import streamlit as st
from streamlit.errors import StreamlitSecretNotFoundError

from award_agent.app import inprocess, ui


@st.cache_resource
def _backend() -> inprocess.InProcess:
    try:
        secrets = {k: st.secrets[k] for k in inprocess.SECRET_NAMES if k in st.secrets}
    except StreamlitSecretNotFoundError:  # no secrets at all: the demo only
        secrets = {}
    return inprocess.build_backend(secrets)


st.session_state.setdefault("backend", _backend().client)
ui.main()
