"""The upload widget that replaces Streamlit's own uploader (design 3.1; decision 52).

Streamlit 1.69's uploader posts each file to its own HTTP route, which parses
it with Starlette's form parser at its default 1 MB spool: anything larger is
written to a temporary file on disk. This widget instead reads the two files
in the browser and sends their bytes to the page's Python over Streamlit's
websocket, as one trigger value: {"payslip": base64, "roster": base64}. No
HTTP upload, no file name, nothing written to disk. The page decodes them,
posts them to the backend, and lets them go; the inputs are cleared.

The JavaScript makes no network call of its own and reads no file name."""

import base64
import binascii
from collections.abc import Mapping

import streamlit as st

MAX_FILE = 10 * 1024 * 1024
KINDS = ("payslip", "roster")
ACCEPT = ".pdf,.jpg,.jpeg,.png,application/pdf,image/jpeg,image/png"

HTML = f"""
<div class="award-upload">
  <label>Payslip <input type="file" id="payslip" accept="{ACCEPT}"></label>
  <label>Roster <input type="file" id="roster" accept="{ACCEPT}"></label>
  <button id="send" type="button">Check my pay</button>
  <p id="status" role="status"></p>
</div>
"""

CSS = """
.award-upload { display: grid; gap: 0.75rem; max-width: 32rem; }
.award-upload label { display: grid; gap: 0.25rem; font-weight: 600; }
.award-upload input[type=file] { color: var(--st-text-color); font: inherit; }
.award-upload input[type=file]::file-selector-button {
  margin-right: 0.8rem; padding: 0.4rem 1rem; border-radius: 999px; font: inherit;
  border: 1px solid var(--st-border-color, #2C2C31); background: transparent;
  color: var(--st-text-color); cursor: pointer;
}
.award-upload button::after {
  content: "\\2192"; display: inline-grid; place-items: center; width: 1.8rem; height: 1.8rem;
  margin-left: 0.7rem; border-radius: 50%; background: #0B0B0C; color: var(--st-primary-color);
}
.award-upload button { display: inline-flex; align-items: center; padding-right: 0.35rem !important; }
.award-upload input[type=file]:focus-visible,
.award-upload button:focus-visible { outline: 2px solid #C9B8FF; outline-offset: 2px; }
.award-upload button {
  justify-self: start; padding: 0.5rem 1.2rem;
  border: 1px solid var(--st-primary-color); background: var(--st-primary-color);
  color: #0B0B0C; font-weight: 700; border-radius: 999px; cursor: pointer;
}
"""

JS = """
export default function (component) {
  const { parentElement, setTriggerValue } = component;
  const pick = (id) => parentElement.querySelector("#" + id);
  const LIMIT = 10 * 1024 * 1024;
  const KINDS = ["payslip", "roster"];

  const toBase64 = (buffer) => {
    const bytes = new Uint8Array(buffer);
    let binary = "";
    for (let i = 0; i < bytes.length; i += 0x8000) {
      binary += String.fromCharCode.apply(null, bytes.subarray(i, i + 0x8000));
    }
    return btoa(binary);
  };

  pick("send").onclick = async () => {
    const status = pick("status");
    const files = {};
    for (const kind of KINDS) {
      files[kind] = pick(kind).files[0];
      if (!files[kind]) {
        status.textContent = "Choose both a payslip and a roster.";
        return;
      }
      if (files[kind].size > LIMIT) {
        status.textContent = "The " + kind + " is over 10 MB.";
        return;
      }
    }
    status.textContent = "Sending...";
    const value = {};
    for (const kind of KINDS) {
      value[kind] = toBase64(await files[kind].arrayBuffer());
      pick(kind).value = "";
    }
    setTriggerValue("submitted", value);
    status.textContent = "";
  };
}
"""

_component = None


class UploadRefused(ValueError):
    """A plain message for the page; nothing is sent to the backend."""


def mount(key: str):
    """Shows the widget; its result's .submitted is the value, once, on the
    run after the visitor presses the button, and None otherwise."""
    global _component
    if _component is None:
        _component = st.components.v2.component(
            "award_pay_upload", html=HTML, css=CSS, js=JS
        )
    return _component(key=key, on_submitted_change=lambda: None)


def decode(value: Mapping[str, str]) -> dict[str, bytes]:
    if not isinstance(value, Mapping) or any(
        not isinstance(value.get(k), str) for k in KINDS
    ):
        raise UploadRefused("Choose both a payslip and a roster.")
    documents = {}
    for kind in KINDS:
        text = value[kind]
        if len(text) > 4 * (MAX_FILE // 3 + 1):
            raise UploadRefused(f"The {kind} is over 10 MB.")
        try:
            data = base64.b64decode(text, validate=True)
        except (binascii.Error, ValueError):
            raise UploadRefused(
                f"The {kind} couldn't be read. Try choosing it again."
            ) from None
        if len(data) > MAX_FILE:
            raise UploadRefused(f"The {kind} is over 10 MB.")
        documents[kind] = data
    return documents
