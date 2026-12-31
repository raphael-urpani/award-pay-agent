"""The README banner and GitHub social preview (rendered locally, no network)."""

import itertools

from PIL import Image, ImageChops

from award_agent.app import banner

FONTS = banner.FONTS


def test_the_two_images_have_githubs_sizes(tmp_path):
    written = banner.main([str(tmp_path)])
    assert written == 0
    with Image.open(tmp_path / "banner.png") as b:
        assert b.size == (1280, 400) and b.format == "PNG"
    with Image.open(tmp_path / "social-preview.png") as s:
        assert s.size == (1280, 640) and s.format == "PNG"


def test_only_the_self_hosted_fonts_are_used():
    for path in banner.FONT_FILES.values():
        assert path.parent.parent == FONTS and path.is_file()


def test_the_background_is_the_apps_ink_and_the_accent_its_lime():
    img = banner.render(1280, 400).convert("RGB")
    corner = img.getpixel((5, 5))
    assert all(
        abs(c - i) <= 12 for c, i in zip(corner, (0x0B, 0x0B, 0x0C), strict=True)
    )
    lime = (0xE5, 0xF2, 0x6B)
    assert any(
        all(abs(c - t) <= 6 for c, t in zip(px, lime, strict=True))
        for px in img.get_flattened_data()
    )


def test_the_render_is_reproducible():
    assert banner.render(1280, 400).tobytes() == banner.render(1280, 400).tobytes()


def test_everything_drawn_stays_inside_the_margin():
    # GitHub crops social previews at the edges; keep 80 px clear on each side.
    for width, height in ((1280, 400), (1280, 640)):
        plain = banner._background(width, height)
        img = banner.render(width, height)
        box = (
            ImageChops.difference(img, plain)
            .convert("L")
            .point(lambda v: 255 if v > 40 else 0)
            .getbbox()
        )
        assert box is not None
        left, top, right, bottom = box
        assert left >= 80 and right <= width - 80, (width, height, box)
        assert top >= 40 and bottom <= height - 40, (width, height, box)


# The architecture image (README): the committed file and a fresh render.

ROOT = FONTS.parents[4]
ASSET = next(
    (
        p
        for p in (
            ROOT / "public/docs/assets/architecture.png",  # this repo
            ROOT / "docs/assets/architecture.png",  # the public repo
        )
        if p.parent.is_dir()
    ),
    ROOT / "docs/assets/architecture.png",
)


def test_the_architecture_image_is_committed_and_fits_the_width():
    assert ASSET.is_file(), ASSET
    with Image.open(ASSET) as img:
        assert img.format == "PNG"
        assert img.width <= 1280 and img.height <= 900


def test_main_writes_the_architecture_image(tmp_path):
    assert banner.main([str(tmp_path)]) == 0
    with Image.open(tmp_path / "architecture.png") as img:
        assert img.width <= 1280


def test_the_architecture_text_is_large_enough_for_the_readme_column():
    # GitHub shows README images about 880 px wide: 20 px at 1280 is about 14 px.
    assert min(banner.ARCH_TEXT_PX.values()) >= 20


def test_the_architecture_has_both_rows_the_key_and_the_two_colours():
    img = banner.render_architecture().convert("RGB")
    colours = set(img.get_flattened_data())
    assert banner.LIME in colours and banner.NODE_CODE in colours
    names = [n for row in banner.ARCH_ROWS.values() for n in row]
    assert {"Extraction", "Explanation"} <= set(banner.AI_NODES)
    assert {"Checks", "Question", "Rules engine", "Verdict", "Grounding check"} <= set(
        names
    ) - set(banner.AI_NODES)


def test_every_architecture_label_fits_its_box():
    banner.render_architecture()  # raises ValueError if a label is too wide


def test_the_architecture_stays_inside_the_margin():
    plain = banner._background(*banner.ARCH_SIZE)
    box = (
        ImageChops.difference(banner.render_architecture(), plain)
        .convert("L")
        .point(lambda v: 255 if v > 40 else 0)
        .getbbox()
    )
    w, h = banner.ARCH_SIZE
    assert box[0] >= 24 and box[2] <= w - 24 and box[1] >= 16 and box[3] <= h - 16


def _points_along(polyline, step=1.0):
    for (x0, y0), (x1, y1) in itertools.pairwise(polyline):
        n = max(1, int(max(abs(x1 - x0), abs(y1 - y0)) / step))
        for i in range(n + 1):
            yield x0 + (x1 - x0) * i / n, y0 + (y1 - y0) * i / n


def test_no_connector_crosses_a_heading():
    drawn = {}
    banner.render_architecture(record=drawn)
    assert len(drawn["headings"]) == 2 and len(drawn["connectors"]) >= 10
    pad = 6
    for text, (x0, y0, x1, y1) in drawn["headings"].items():
        for line in drawn["connectors"]:
            for x, y in _points_along(line):
                assert not (x0 - pad <= x <= x1 + pad and y0 - pad <= y <= y1 + pad), (
                    text,
                    line,
                )
