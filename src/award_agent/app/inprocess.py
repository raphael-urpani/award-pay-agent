"""The backend in the page's own process, for Streamlit Community Cloud
(decision 54; docs/design/app.md 2.1 and 4).

Community Cloud runs only `streamlit run`, so the FastAPI app from api.py runs
in-process: BackendClient talks to it through Starlette's TestClient, an httpx
transport that calls the app directly (no socket, no second server), on one
event loop kept for the process. Everything behind it is unchanged: the upload
checks, the session store, the spend ledger, the places and the access code.

- **Secrets:** ANTHROPIC_API_KEY and APP_ACCESS_CODE from Streamlit's secrets
  (st.secrets), read once when the backend is built. The key becomes a
  SecretStr handed to the provider; the page never gets it. Without a key there
  is no ledger, so live checks are refused and the demo still runs.
- **Caps:** $1 a day (limits.DAILY_CAP) and $10 a month, at most 2 checks at
  once. No persistent disk, so the ledger is SQLite in memory: a restart (a
  reboot, a redeploy, waking from sleep) starts at $0. The hard backstop is the
  app's own Anthropic workspace with its $10 monthly limit.
- **No per-visitor limit:** Community Cloud documents no client-IP header, and
  st.context.ip_address is the websocket's peer (the platform's proxy), which
  Streamlit itself says "should not be used for security measures". So the
  access code and the caps bound the spend.
- **Rates:** from data/mapd_api/ (decision 48), the files fetched through the
  MAPD API, with the attribution in the notice.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from fastapi.testclient import TestClient

from award_agent.agent.explain import Explainer
from award_agent.app import api
from award_agent.app.backend_client import BackendClient
from award_agent.app.demo import Demo
from award_agent.app.limits import Slots, SpendLedger, access_code_from, utc_now
from award_agent.extraction.agent import live_model
from award_agent.extraction.settings import KEY_NAME, MissingKeyError, api_key_from
from award_agent.rules.holidays import load_public_holidays
from award_agent.rules.rates import ADDITIONS as RATE_ADDITIONS
from award_agent.rules.rates import (
    PENALTY_RATES,
    RATES_DIR,
    RateBook,
    default_rate_book,
)

REPO = Path(__file__).resolve().parents[3]
RATES = RATES_DIR
PENALTIES = PENALTY_RATES
ADDITIONS = RATE_ADDITIONS
HOLIDAYS = REPO / "data" / "processed" / "victorian_public_holidays_2019_2028.ics"
MODEL = "claude-sonnet-5-5"  # extraction (decision 34) and explanations
SECRET_NAMES = (KEY_NAME, "APP_ACCESS_CODE")
VISITOR_LIMITS = False
# requirements.txt beside the entrypoint is `uv export` with these arguments.
EXPORT_ARGS = (
    "--frozen",
    "--no-dev",
    "--no-emit-project",
    "--format",
    "requirements-txt",
)

make_model = live_model  # extraction; tests swap in a stand-in
make_explanation_model = live_model  # tests swap in None (the template)


def app_rate_book() -> RateBook:
    return default_rate_book()


@dataclass
class InProcess:
    client: BackendClient
    ledger: SpendLedger | None
    slots: Slots


def build_backend(secrets: Mapping, *, clock=utc_now) -> InProcess:
    rate_book = app_rate_book()
    try:
        key = api_key_from(secrets)
    except MissingKeyError:
        key = None
    ledger = SpendLedger(":memory:", clock=clock) if key is not None else None
    slots = Slots()

    def extraction_models():
        return {kind: make_model(MODEL, key) for kind in ("payslip", "roster")}

    def explainer():
        return Explainer(make_explanation_model(MODEL, key))

    app = api.create_app(
        extraction_models=extraction_models,
        explainer=explainer,
        rate_book=rate_book,
        calendar=load_public_holidays(HOLIDAYS),
        ledger=ledger,
        slots=slots,
        access_code=access_code_from(
            {k: str(v) for k, v in secrets.items() if k == "APP_ACCESS_CODE"}
        ),
        visitor_limits=VISITOR_LIMITS,
        demo=Demo(rate_book=rate_book),
    )
    # Entered once and kept: one event loop for the process, so the session
    # store's locks and the model clients live on it. Server errors become the
    # API's fixed 500, never a traceback on the page.
    http = TestClient(app, raise_server_exceptions=False)
    http.__enter__()
    return InProcess(client=BackendClient(http=http), ledger=ledger, slots=slots)
