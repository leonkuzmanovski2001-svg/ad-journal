"""The app icon, drawn from the AD mark in the rail.

The rail's mark is text: a bold "A" filled with the accent gradient
(120 degrees, accent to grad2) and a "D" in the text colour. This draws
the same mark in the default theme's colours (Neon) on that theme's
panel, as a Windows .ico at every size the shell asks for. It is drawn
rather than committed, so the repository holds no binary image, and
written under data/, which git ignores.

Needs Pillow, from the `desktop` extra.
"""

from __future__ import annotations

from pathlib import Path

# The Neon palette, from frontend/src/themes.js.
PANEL = (13, 18, 32, 255)  # panel #0D1220
LINE = (47, 60, 96, 255)  # line2 #2F3C60
BONE = (234, 240, 255, 255)  # bone #EAF0FF
ACCENT = (34, 211, 238)  # accent #22D3EE
GRAD2 = (167, 139, 250)  # grad2 #A78BFA

SIZES = [(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)]
# Bold faces, nearest first to the rail's Space Grotesk 700.
FONTS = ("segoeuib.ttf", "arialbd.ttf", "DejaVuSans-Bold.ttf")


def _font(size: int):
    from PIL import ImageFont

    for name in FONTS:
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default(size=size)


def draw(size: int = 256):
    """The mark as a square RGBA image."""
    from PIL import Image, ImageDraw

    image = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    canvas = ImageDraw.Draw(image)
    radius = size // 5
    canvas.rounded_rectangle(
        (0, 0, size - 1, size - 1), radius=radius, fill=PANEL, outline=LINE, width=max(1, size // 64)
    )

    font = _font(int(size * 0.56))
    a_box = canvas.textbbox((0, 0), "A", font=font)
    d_box = canvas.textbbox((0, 0), "D", font=font)
    # Tight, as the rail's -0.5px letter spacing is.
    gap = -int(size * 0.02)
    width = (a_box[2] - a_box[0]) + gap + (d_box[2] - d_box[0])
    height = max(a_box[3], d_box[3]) - min(a_box[1], d_box[1])
    x = (size - width) // 2 - a_box[0]
    y = (size - height) // 2 - min(a_box[1], d_box[1])

    # The "A": a gradient seen through the letter's shape.
    mask = Image.new("L", (size, size), 0)
    ImageDraw.Draw(mask).text((x, y), "A", font=font, fill=255)
    gradient = Image.new("RGBA", (size, size))
    pixels = gradient.load()
    for i in range(size):
        for j in range(size):
            # 120deg CSS gradient: along x, leaning down.
            t = min(1.0, max(0.0, (i * 0.866 + j * 0.5) / (size * 1.366)))
            pixels[i, j] = tuple(round(a + (b - a) * t) for a, b in zip(ACCENT, GRAD2)) + (255,)
    image.paste(gradient, (0, 0), mask)

    d_x = x + (a_box[2] - a_box[0]) + gap + (a_box[0] - d_box[0])
    canvas.text((d_x, y), "D", font=font, fill=BONE)
    return image


def ensure_icon(path: Path) -> Path | None:
    """Write the .ico once; None when Pillow is not installed."""
    if path.is_file():
        return path
    try:
        image = draw(256)
    except ImportError:
        return None
    path.parent.mkdir(parents=True, exist_ok=True)
    image.save(path, format="ICO", sizes=SIZES)
    return path
