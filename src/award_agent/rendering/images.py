"""Scanned-looking images and phone photos made from the PDFs (design 2.2).

All randomness comes from a random.Random seeded from the case's hash, so
the same case always gives the same bytes (with the same library versions).
"""

from io import BytesIO
from random import Random

import pypdfium2 as pdfium
from PIL import Image, ImageChops, ImageDraw, ImageFilter

SCAN_DPI = 150
PHOTO_DPI = 300
PHOTO_SIZE = (3024, 4032)  # a 12-megapixel phone camera, portrait


def page_image(pdf: bytes, dpi: int) -> Image.Image:
    doc = pdfium.PdfDocument(pdf)
    try:
        bitmap = doc[0].render(scale=dpi / 72)
        return bitmap.to_pil().convert("RGB")
    finally:
        doc.close()


def cover(image: Image.Image, boxes: list[tuple[int, int, int, int]]) -> Image.Image:
    """Glare patches: fully opaque over each box, soft at the edges."""
    if not boxes:
        return image
    mask = Image.new("L", image.size, 0)
    draw = ImageDraw.Draw(mask)
    for x0, y0, x1, y1 in boxes:
        # Wide sideways, tight vertically: the patch must not reach the rows
        # above or below, whose fields the truth records as printed.
        pad_x, pad_y = max(12, (y1 - y0)), max(6, (y1 - y0) // 6)
        box = (x0 - pad_x, y0 - pad_y, x1 + pad_x, y1 + pad_y)
        draw.rounded_rectangle(box, radius=pad_y, fill=255)
    mask = mask.filter(ImageFilter.GaussianBlur(2))
    white = Image.new("RGB", image.size, (250, 250, 246))
    return Image.composite(white, image, mask)


def _jpeg(image: Image.Image, quality: int) -> bytes:
    out = BytesIO()
    image.save(out, format="JPEG", quality=quality, optimize=False)
    return out.getvalue()


def scan(page: Image.Image, rng: Random) -> bytes:
    grey = page.convert("L").point(lambda v: min(v, 244))  # paper isn't pure white
    grey = grey.rotate(
        rng.uniform(-1.5, 1.5), resample=Image.BICUBIC, expand=True, fillcolor=244
    )
    w, h = grey.size
    noise = Image.frombytes("L", (w, h), rng.randbytes(w * h))
    specks = noise.point(lambda v: 60 if v == 0 else 255)  # about 0.4% dark dots
    grey = ImageChops.darker(grey, specks).filter(ImageFilter.GaussianBlur(0.4))
    return _jpeg(grey, quality=70)


def _solve(a: list[list[float]], b: list[float]) -> list[float]:
    """Gaussian elimination with partial pivoting (8 unknowns)."""
    n = len(b)
    m = [row[:] + [b[i]] for i, row in enumerate(a)]
    for col in range(n):
        pivot = max(range(col, n), key=lambda r: abs(m[r][col]))
        m[col], m[pivot] = m[pivot], m[col]
        for r in range(n):
            if r != col:
                f = m[r][col] / m[col][col]
                m[r] = [x - f * y for x, y in zip(m[r], m[col], strict=True)]
    return [m[i][n] / m[i][i] for i in range(n)]


def _perspective(
    dest: list[tuple[float, float]], src: list[tuple[float, float]]
) -> list[float]:
    """Coefficients mapping output points (dest) back to input points (src)."""
    rows, rhs = [], []
    for (x, y), (u, v) in zip(dest, src, strict=True):
        rows.append([x, y, 1, 0, 0, 0, -u * x, -u * y])
        rhs.append(u)
        rows.append([0, 0, 0, x, y, 1, -v * x, -v * y])
        rhs.append(v)
    return _solve(rows, rhs)


BACKGROUNDS = ((118, 92, 66), (92, 96, 102), (158, 148, 132), (70, 74, 60))


def photo(page: Image.Image, rng: Random) -> bytes:
    pw, ph = page.size
    size = PHOTO_SIZE if ph >= pw else PHOTO_SIZE[::-1]
    cw, ch = size
    background = Image.new("RGB", size, rng.choice(BACKGROUNDS))
    # The page fills most of the frame, tilted a little.
    scale = min(cw * 0.86 / pw, ch * 0.86 / ph)
    w, h = pw * scale, ph * scale
    x0, y0 = (cw - w) / 2, (ch - h) / 2

    def jitter() -> float:
        return rng.uniform(-0.035, 0.035) * min(cw, ch)

    dest = [
        (x0 + jitter(), y0 + jitter()),
        (x0 + w + jitter(), y0 + jitter()),
        (x0 + w + jitter(), y0 + h + jitter()),
        (x0 + jitter(), y0 + h + jitter()),
    ]
    src = [(0, 0), (pw, 0), (pw, ph), (0, ph)]
    coeffs = _perspective(dest, src)
    warped = page.transform(size, Image.PERSPECTIVE, coeffs, Image.BICUBIC)
    mask = Image.new("L", page.size, 255).transform(
        size, Image.PERSPECTIVE, coeffs, Image.BICUBIC
    )
    background.paste(warped, (0, 0), mask)
    # Uneven light from one side.
    # Rotate, then keep only the middle (inside the rotation's circle), so no
    # filled corners turn into hard bands when it is scaled up.
    light = Image.linear_gradient("L").rotate(
        rng.uniform(0, 360), resample=Image.BICUBIC
    )
    light = light.crop((38, 38, 218, 218)).resize(size, Image.BICUBIC)
    light = light.point(lambda v: 175 + v * 80 // 255)
    lit = ImageChops.multiply(background, Image.merge("RGB", (light, light, light)))
    lit = lit.filter(ImageFilter.GaussianBlur(rng.uniform(0.8, 1.5)))
    return _jpeg(lit, quality=82)
