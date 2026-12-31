"""The README banner (1280x400), GitHub's social preview (1280x640) and the
README's architecture image (1280 wide), in the app's style (decision 53): ink background with grain, the Unbounded heading
"Check your pay" with a lime wavy underline under "pay", and the Caveat line.

    uv run python -m award_agent.app.banner docs/assets

Rendered locally with Pillow and the self-hosted OFL fonts; no network. The
grain is seeded, so the images are the same on every run.
"""

import itertools
import math
import random
import sys
from collections.abc import Sequence
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont

FONTS = Path(__file__).with_name("static") / "fonts"
FONT_FILES = {
    "heading": FONTS / "unbounded" / "Unbounded-Variable.ttf",
    "body": FONTS / "inter" / "Inter-Variable.ttf",
    "hand": FONTS / "caveat" / "Caveat-Variable.ttf",
}
INK = (0x0B, 0x0B, 0x0C)
TEXT = (0xF4, 0xF4, 0xEF)
GREY = (0xA6, 0xA6, 0xAD)
LIME = (0xE5, 0xF2, 0x6B)
SEED = 20261231


def _font(kind: str, size: int, weight: int) -> ImageFont.FreeTypeFont:
    font = ImageFont.truetype(str(FONT_FILES[kind]), size)
    axes = font.get_variation_axes()
    values = [weight if a["name"] == b"Weight" else a["default"] for a in axes]
    font.set_variation_by_axes(values)
    return font


def _background(width: int, height: int) -> Image.Image:
    img = Image.new("RGB", (width, height), INK)
    # A soft lime glow, low on the right (as the result card has).
    glow = Image.new("L", (width, height), 0)
    ImageDraw.Draw(glow).ellipse(
        (width * 0.55, height * 0.45, width * 1.25, height * 1.6), fill=34
    )
    glow = glow.filter(ImageFilter.GaussianBlur(width // 10))
    img = Image.composite(Image.new("RGB", (width, height), LIME), img, glow)
    # Grain: seeded noise, a few levels either way.
    rng = random.Random(SEED)
    noise = Image.frombytes(
        "L",
        (width, height),
        bytes(rng.randrange(122, 135) for _ in range(width * height)),
    )
    grain = Image.merge("RGB", (noise, noise, noise))
    return ImageChops.add(img, grain, scale=1.0, offset=-128)


def _wave(draw: ImageDraw.ImageDraw, x0: float, x1: float, y: float, amp: float):
    points, step, period = [], 2, amp * 4.2
    x = x0
    while x <= x1:
        points.append((x, y + amp * math.sin((x - x0) / period * 2 * math.pi)))
        x += step
    draw.line(points, fill=LIME, width=max(4, round(amp * 0.9)), joint="curve")


def render(width: int, height: int) -> Image.Image:
    img = _background(width, height)
    draw = ImageDraw.Draw(img)
    social = height > 500
    margin = 96
    # The heading is as large as fits between the margins, capped.
    size = 132 if social else 104
    while size > 40:
        heading = _font("heading", size, 800)
        if heading.getlength("Check your pay") <= width - 2 * margin:
            break
        size -= 2
    hand = _font("hand", 50 if social else 44, 600)
    body = _font("body", 26 if social else 22, 500)

    first, word = "Check your ", "pay"
    top = (height - size * (2.6 if social else 2.2)) / 2 - 4
    draw.text((margin, top), first, font=heading, fill=TEXT)
    x_word = margin + draw.textlength(first, font=heading)
    draw.text((x_word, top), word, font=heading, fill=TEXT)
    w_word = draw.textlength(word, font=heading)
    bottom = top + heading.getbbox("Check your pay")[3]
    _wave(draw, x_word + 4, x_word + w_word - 4, bottom + size * 0.16, size * 0.07)

    y_hand = bottom + size * 0.38
    draw.text(
        (margin + 6, y_hand),
        "the AI reads it, the code does the maths",
        font=hand,
        fill=LIME,
    )
    y_body = y_hand + (78 if social else 66)
    draw.text(
        (margin + 6, y_body),
        "Payslip checks under the Restaurant Industry Award 2020",
        font=body,
        fill=GREY,
    )
    if social:
        draw.text(
            (margin + 6, y_body + 40),
            "award-pay-agent.streamlit.app",
            font=body,
            fill=TEXT,
        )
    return img


# The architecture image: the pipeline in two rows, AI steps lime, code dark.

NODE_CODE = (0x1E, 0x1E, 0x22)
PANEL = (0x16, 0x16, 0x19)
EDGE = (0x8A, 0x8A, 0x92)
ARCH_SIZE = (1280, 800)
ARCH_TEXT_PX = {"title": 26, "sub": 21, "panel": 22, "label": 28, "key": 21}
AI_NODES = ("Extraction", "Explanation")
# name: (title lines, subtitle)
NODES = {
    "Documents": (["Payslip and", "roster"], "PDF, scan or photo"),
    "Extraction": (["Extraction"], "Claude Sonnet 5.5"),
    "Checks": (["Checks"], "C1–C8"),
    "Question": (["Question to", "the user"], "up to 3 rounds"),
    "Rules engine": (["Rules engine"], "award rates"),
    "Verdict": (["Verdict"], "by code"),
    "Explanation": (["Explanation"], "Claude Sonnet 5.5"),
    "Grounding check": (["Grounding", "check"], "figures and clauses"),
    "Result": (["Result"], "for the user"),
    "Template": (["Template"], "the fallback"),
}
ARCH_ROWS = {
    "1. Read": ("Documents", "Extraction", "Checks", "Question"),
    "2. Check and explain": (
        "Rules engine",
        "Verdict",
        "Explanation",
        "Grounding check",
        "Result",
    ),
}


def _arrow(draw, points, *, colour=EDGE, width=3, head=12):
    draw.line(points, fill=colour, width=width, joint="curve")
    (x0, y0), (x1, y1) = points[-2], points[-1]
    angle = math.atan2(y1 - y0, x1 - x0)
    left = (x1 - head * math.cos(angle - 0.45), y1 - head * math.sin(angle - 0.45))
    right = (x1 - head * math.cos(angle + 0.45), y1 - head * math.sin(angle + 0.45))
    draw.polygon([(x1, y1), left, right], fill=colour)


def _node(draw, name, box, fonts):
    x0, y0, x1, y1 = box
    ai = name in AI_NODES
    draw.rounded_rectangle(
        box,
        radius=16,
        fill=LIME if ai else NODE_CODE,
        outline=INK if ai else EDGE,
        width=2,
    )
    titles, sub = NODES[name]
    lines = [(t, fonts["title"], INK if ai else TEXT) for t in titles]
    lines.append((sub, fonts["sub"], (0x3A, 0x3D, 0x10) if ai else GREY))
    heights = [f.getbbox("Hg")[3] + 6 for _, f, _ in lines]
    y = (y0 + y1) / 2 - sum(heights) / 2
    for (text, font, colour), h in zip(lines, heights, strict=True):
        w = draw.textlength(text, font=font)
        if w > (x1 - x0) - 16:
            raise ValueError(f"label too wide for its box: {text!r}")
        draw.text(((x0 + x1) / 2 - w / 2, y), text, font=font, fill=colour)
        y += h


def _label(draw, xy, text, font, *, anchor="mm"):
    draw.text(xy, text, font=font, fill=LIME, anchor=anchor)


def render_architecture(record: dict | None = None) -> Image.Image:
    """The pipeline image. If given, `record` receives the heading text boxes
    and every connector's polyline (for the layout tests)."""
    width, height = ARCH_SIZE
    img = _background(width, height)
    draw = ImageDraw.Draw(img)
    drawn = record if record is not None else {}
    drawn["headings"], drawn["connectors"] = {}, []
    real_arrow = _arrow

    def _arrow_rec(d, points, **kw):
        drawn["connectors"].append(list(points))
        real_arrow(d, points, **kw)

    def heading(xy, text):
        draw.text(xy, text, font=panel_font, fill=TEXT)
        drawn["headings"][text] = draw.textbbox(xy, text, font=panel_font)

    px = ARCH_TEXT_PX
    fonts = {
        "title": _font("body", px["title"], 650),
        "sub": _font("body", px["sub"], 450),
    }
    panel_font = _font("heading", px["panel"], 700)
    label_font = _font("hand", px["label"], 600)
    key_font = _font("body", px["key"], 500)

    # The key, top right.
    x = width - 40
    for text, fill, outline in (("Code", NODE_CODE, EDGE), ("AI (Claude)", LIME, INK)):
        w = draw.textlength(text, font=key_font)
        draw.text((x - w, 30), text, font=key_font, fill=TEXT)
        draw.rounded_rectangle(
            (x - w - 38, 31, x - w - 12, 55), 6, fill=fill, outline=outline, width=2
        )
        x -= w + 70

    boxes = {}
    # Row 1: four nodes, a wide gap for the question loop.
    draw.rounded_rectangle(
        (40, 76, width - 40, 320), 22, fill=PANEL, outline=(0x2C, 0x2C, 0x32), width=2
    )
    heading((64, 92), "1. Read")
    nw, nh, y = 220, 130, 150
    xs = [64, 324, 584, 1004]
    for name, x0 in zip(ARCH_ROWS["1. Read"], xs, strict=True):
        boxes[name] = (x0, y, x0 + nw, y + nh)
    # Row 2: five nodes, the template under the grounding check.
    draw.rounded_rectangle(
        (40, 400, width - 40, height - 24),
        22,
        fill=PANEL,
        outline=(0x2C, 0x2C, 0x32),
        width=2,
    )
    y2 = 474
    widths2 = (200, 160, 220, 220, 170)
    x0 = 64
    for name, w in zip(ARCH_ROWS["2. Check and explain"], widths2, strict=True):
        boxes[name] = (x0, y2, x0 + w, y2 + nh)
        x0 += w + 42
    # Right of where the "all clear" arrow comes in, so no line crosses it.
    entry = (boxes["Rules engine"][0] + boxes["Rules engine"][2]) / 2
    heading((entry + 36, 416), "2. Check and explain")
    g = boxes["Grounding check"]
    boxes["Template"] = (g[0], y2 + nh + 50, g[2], y2 + nh + 50 + 84)
    # The template node is shorter: title and subtitle on one line each.
    for name, box in boxes.items():
        _node(draw, name, box, fonts)

    def mid_r(n):
        b = boxes[n]
        return (b[2], (b[1] + b[3]) / 2)

    def mid_l(n):
        b = boxes[n]
        return (b[0], (b[1] + b[3]) / 2)

    gap = 4
    for a, b in (("Documents", "Extraction"), ("Extraction", "Checks")):
        _arrow_rec(
            draw, [(mid_r(a)[0] + gap, mid_r(a)[1]), (mid_l(b)[0] - gap, mid_l(b)[1])]
        )
    c, q = boxes["Checks"], boxes["Question"]
    _arrow_rec(draw, [(c[2] + gap, c[1] + 40), (q[0] - gap, q[1] + 40)])
    _label(draw, ((c[2] + q[0]) / 2, c[1] + 18), "gap or mismatch", label_font)
    _arrow_rec(draw, [(q[0] - gap, q[3] - 40), (c[2] + gap, c[3] - 40)])
    _label(draw, ((c[2] + q[0]) / 2, c[3] - 12), "answer", label_font)
    # All clear: from the checks down to the rules engine.
    r = boxes["Rules engine"]
    cx, rx = (c[0] + c[2]) / 2, (r[0] + r[2]) / 2
    _arrow_rec(draw, [(cx, c[3] + gap), (cx, 360), (rx, 360), (rx, r[1] - gap)])
    _label(draw, (cx + 14, 340), "all clear", label_font, anchor="lm")
    row2 = ARCH_ROWS["2. Check and explain"]
    for a, b in itertools.pairwise(row2):
        _arrow_rec(
            draw, [(mid_r(a)[0] + gap, mid_r(a)[1]), (mid_l(b)[0] - gap, mid_l(b)[1])]
        )
    g, res = boxes["Grounding check"], boxes["Result"]
    _label(draw, ((g[2] + res[0]) / 2, g[1] - 18), "passes", label_font)
    t = boxes["Template"]
    gx = (g[0] + g[2]) / 2
    _arrow_rec(draw, [(gx, g[3] + gap), (gx, t[1] - gap)])
    _label(
        draw, (gx - 14, (g[3] + t[1]) / 2), "rejected twice", label_font, anchor="rm"
    )
    rcx, ty = (res[0] + res[2]) / 2, (t[1] + t[3]) / 2
    _arrow_rec(draw, [(t[2] + gap, ty), (rcx, ty), (rcx, res[3] + gap)])
    return img


def main(argv: Sequence[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    out = Path(args[0] if args else "docs/assets")
    out.mkdir(parents=True, exist_ok=True)
    render(1280, 400).save(out / "banner.png", optimize=True)
    render(1280, 640).save(out / "social-preview.png", optimize=True)
    render_architecture().save(out / "architecture.png", optimize=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
