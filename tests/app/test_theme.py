"""The visual design (step 8b; decision 53): Streamlit's [theme] in
.streamlit/config.toml, one small CSS file, and self-hosted OFL fonts.
Text contrast meets WCAG AA; nothing is loaded from another site."""

import re
import tomllib
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
CONFIG = REPO / ".streamlit" / "config.toml"
APP = REPO / "src" / "award_agent" / "app"
CSS = APP / "style.css"
SVG_NS = "http://www.w3.org/2000/svg"  # a namespace name, never fetched


@pytest.fixture(scope="module")
def config() -> dict:
    return tomllib.loads(CONFIG.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def css() -> str:
    return CSS.read_text(encoding="utf-8")


def variables(css: str) -> dict[str, str]:
    return dict(re.findall(r"--([a-z-]+):\s*(#[0-9A-Fa-f]{6})\s*;", css))


def luminance(hex_colour: str) -> float:
    def channel(c: int) -> float:
        c = c / 255
        return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4

    r, g, b = (int(hex_colour[i : i + 2], 16) for i in (1, 3, 5))
    return 0.2126 * channel(r) + 0.7152 * channel(g) + 0.0722 * channel(b)


def contrast(a: str, b: str) -> float:
    la, lb = sorted((luminance(a), luminance(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


def test_contrast_formula():
    assert round(contrast("#000000", "#FFFFFF"), 1) == 21.0
    assert round(contrast("#777777", "#FFFFFF"), 2) == 4.48


# --- Colours -----------------------------------------------------------------------


def test_the_theme_colours(config, css):
    theme = config["theme"]
    v = variables(css)
    assert theme["base"] == "dark"
    assert theme["primaryColor"].upper() == "#E5F26B" == v["lime"].upper()
    assert theme["backgroundColor"] == v["ink"] and theme["textColor"] == v["text"]
    assert theme["secondaryBackgroundColor"] == v["card"]
    assert theme["buttonRadius"] == "full"  # pill buttons
    assert theme["baseRadius"]


def text_pairs(config, css) -> list[tuple[str, str, str]]:
    t, v = config["theme"], variables(css)
    pairs = [
        ("body text on the page", t["textColor"], t["backgroundColor"]),
        ("body text on a card", t["textColor"], t["secondaryBackgroundColor"]),
        ("grey text on the page", v["grey"], t["backgroundColor"]),
        ("grey text on a card", v["grey"], t["secondaryBackgroundColor"]),
        ("button text on lime", v["ink"], v["lime"]),
        ("lime accent text on the page", v["lime"], t["backgroundColor"]),
        ("links on the page", t["linkColor"], t["backgroundColor"]),
        ("handwritten accent on the page", v["lime"], t["backgroundColor"]),
    ]
    from award_agent.app import ui

    pairs += [
        ("case tag text", t["grayTextColor"], t["grayBackgroundColor"]),
        ("sample pill text", v["ink"], v["sample"]),
        ("text in a short row", ui.SHORT_ROW_TEXT, ui.SHORT_ROW_BG),
    ]
    for outcome in ("correct", "underpaid", "cant-check", "needs-confirmation"):
        pairs.append((f"{outcome} badge text", v["ink"], v[f"badge-{outcome}"]))
    return pairs


def test_text_contrast_meets_wcag_aa(config, css):
    for name, fg, bg in text_pairs(config, css):
        assert contrast(fg, bg) >= 4.5, (name, fg, bg, round(contrast(fg, bg), 2))


def test_selected_outlines_are_visible(config, css):
    """WCAG 1.4.11: a focus or selected outline needs 3:1 against its background."""
    v, t = variables(css), config["theme"]
    for bg in (t["backgroundColor"], t["secondaryBackgroundColor"]):
        assert contrast(v["lavender"], bg) >= 3.0


def test_lime_never_means_good_or_an_underpayment(css):
    v = variables(css)
    badges = {k: c.upper() for k, c in v.items() if k.startswith("badge-")}
    assert set(badges) == {
        "badge-correct",
        "badge-underpaid",
        "badge-cant-check",
        "badge-needs-confirmation",
    }
    assert v["lime"].upper() not in badges.values()
    assert len(set(badges.values())) == 4  # each outcome its own colour
    for rule in re.findall(r"\.badge-(?:correct|underpaid)[^{]*\{[^}]*\}", css):
        assert "--lime" not in rule and v["lime"].lower() not in rule.lower()


# --- Fonts ----------------------------------------------------------------------------


def test_the_fonts_are_self_hosted_ofl_files(config):
    theme = config["theme"]
    faces = theme["fontFaces"]
    assert {f["family"] for f in faces} == {"Unbounded", "Inter", "Caveat"}
    for face in faces:
        assert face["url"].startswith("app/static/fonts/"), face
        path = APP / face["url"].removeprefix("app/")
        assert path.exists() and path.read_bytes()[:4] == b"\x00\x01\x00\x00"
        licence = (path.parent / "OFL.txt").read_text(encoding="utf-8")
        assert "SIL Open Font License, Version 1.1" in licence
    assert theme["headingFont"].startswith("Unbounded")
    assert theme["font"].startswith("Inter")
    assert config["server"]["enableStaticServing"] is True


def test_the_handwritten_font_is_used_once(css):
    assert css.count("Caveat") == 1


# --- Nothing from another site -------------------------------------------------------------


def test_no_font_or_style_comes_from_another_site(config, css):
    for name, text in (("config", CONFIG.read_text(encoding="utf-8")), ("css", css)):
        cleaned = text.replace(SVG_NS, "")
        for banned in (
            "http:",
            "https:",
            "//",
            "@import",
            "googleapis",
            "gstatic",
            "cdn",
        ):
            assert banned not in cleaned, (name, banned)
    for target in re.findall(r"url\(\s*['\"]?([^'\")]+)", css):
        assert target.startswith(("data:", "%23", "#")), target
    assert config["browser"]["gatherUsageStats"] is False


def test_the_result_card_has_a_soft_lime_glow_at_its_foot(css):
    rule = re.search(r"\.st-key-card-result \{[^}]*\}", css).group(0)
    assert "radial-gradient" in rule and "229, 242, 107" in rule


def test_the_css_is_small_and_in_one_file(css):
    assert len(css.splitlines()) <= 200
    sources = (APP / "ui.py").read_text(encoding="utf-8")
    assert "<style" not in sources and "style.css" in sources


def test_the_page_loads_the_css_and_badges_the_outcome(rate_book):
    from fastapi.testclient import TestClient
    from streamlit.testing.v1 import AppTest

    from award_agent.app.backend_client import BackendClient
    from award_agent.app.run import demo_backend

    at = AppTest.from_file(str(APP / "ui.py"), default_timeout=60)
    at.session_state["backend"] = BackendClient(http=TestClient(demo_backend()))
    at.run()
    assert any(".badge" in str(e.proto) for e in at.get("html"))  # the stylesheet
    at.radio(key="demo_case").set_value(
        "Public holiday hours paid at the ordinary rate"
    ).run()
    at.button(key="run_demo").click().run()
    assert not at.exception
    assert [s.value for s in at.subheader] == ["Underpaid by $321.58"]
    badges = [m.value for m in at.markdown if "badge-underpaid" in m.value]
    assert len(badges) == 1
    assert badges[0].startswith('<span class="badge badge-underpaid">Underpaid</span>')


def test_the_local_run_reads_this_config(tmp_path):
    from award_agent.app import run

    assert run.STREAMLIT_CWD == REPO  # Streamlit reads .streamlit/config.toml from here


def test_the_css_survives_streamlits_html_cleaning(css):
    """st.html cleans with DOMPurify, which drops a <style> element whose text
    holds a raw "<" (the inline SVG grain did, and the whole sheet was lost)."""
    assert "<" not in css  # ">" is harmless (and CSS's child selector)
