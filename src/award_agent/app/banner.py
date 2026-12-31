"""The README banner (1280x400) and GitHub's social preview (1280x640), in the
app's style (decision 53): ink background with grain, the Unbounded heading
"Check your pay" with a lime wavy underline under "pay", and the Caveat line.

    uv run python -m award_agent.app.banner docs/assets

Rendered locally with Pillow and the self-hosted OFL fonts; no network. The
grain is seeded, so the images are the same on every run.
"""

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


def main(argv: Sequence[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    out = Path(args[0] if args else "docs/assets")
    out.mkdir(parents=True, exist_ok=True)
    render(1280, 400).save(out / "banner.png", optimize=True)
    render(1280, 640).save(out / "social-preview.png", optimize=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
