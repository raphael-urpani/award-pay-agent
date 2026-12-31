"""The README banner and GitHub social preview (rendered locally, no network)."""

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
