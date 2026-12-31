"""The front end's only way out: HTTP to the backend on localhost (design 2.1).

It holds no key. A refusal from the backend (or no backend) comes back as
{"status": "refused", "error", "message", "http_status"}, with the backend's
own plain message, for the page to show as it is."""

from collections.abc import Mapping

import httpx

DEFAULT_URL = "http://127.0.0.1:8000"
URL_NAME = "AWARD_BACKEND_URL"
UNREACHABLE = "The checking service isn't reachable. Try again in a minute."
FALLBACK = "Something went wrong. Nothing was kept."
KINDS = ("payslip", "roster")


class BackendClient:
    def __init__(
        self, base_url: str = DEFAULT_URL, *, http: httpx.Client | None = None
    ) -> None:
        self.base_url = base_url
        self.http = http or httpx.Client(base_url=base_url, timeout=180)

    @classmethod
    def from_env(cls, environ: Mapping[str, str]) -> "BackendClient":
        return cls(environ.get(URL_NAME) or DEFAULT_URL)

    def _call(self, method: str, path: str, **kwargs) -> httpx.Response | dict:
        try:
            return self.http.request(method, path, **kwargs)
        except httpx.TransportError:
            return {
                "status": "refused",
                "error": "backend_unreachable",
                "message": UNREACHABLE,
                "http_status": None,
            }

    def _json(self, method: str, path: str, **kwargs) -> dict:
        r = self._call(method, path, **kwargs)
        if isinstance(r, dict):
            return r
        if r.status_code == 204:
            return {"status": "ended"}
        try:
            body = r.json()
        except ValueError:
            body = {}
        if r.is_success:
            return body
        return {
            "status": "refused",
            "error": body.get("error", "error"),
            "message": body.get("message", FALLBACK),
            "http_status": r.status_code,
        }

    # --- Demo ---------------------------------------------------------------------

    def demo_cases(self) -> dict:
        return self._json("GET", "/demo/cases")

    def demo_document(self, name: str, kind: str) -> tuple[str, bytes] | dict:
        r = self._call("GET", f"/demo/cases/{name}/{kind}")
        if isinstance(r, dict):
            return r
        if not r.is_success:
            return {"status": "refused", "error": "not_found", "message": FALLBACK}
        return r.headers.get("content-type", ""), r.content

    def start_demo(self, name: str) -> dict:
        return self._json("POST", f"/demo/cases/{name}/checks")

    # --- Live -----------------------------------------------------------------------

    def start_live(self, access_code: str, documents: Mapping[str, bytes]) -> dict:
        """The two documents as a form upload, with generic part names: the
        visitor's file names are never sent."""
        files = {k: (k, documents[k], "application/octet-stream") for k in KINDS}
        return self._json(
            "POST", "/checks", files=files, headers={"X-Access-Code": access_code}
        )

    # --- Either ---------------------------------------------------------------------

    def answer(self, check_id: str, round: int, replies: list[dict]) -> dict:
        return self._json(
            "POST",
            f"/checks/{check_id}/answers",
            json={"round": round, "replies": replies},
        )

    def end(self, check_id: str) -> dict:
        return self._json("DELETE", f"/checks/{check_id}")
