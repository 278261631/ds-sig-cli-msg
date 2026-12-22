"""Draw the application/tray icon without external image assets."""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw

_CANVAS = 256
_TOP = (37, 99, 235)  # blue-600
_BOTTOM = (67, 56, 202)  # indigo-700
_STATUS_COLORS = {
    "running": (34, 197, 94),  # green-500
    "stopped": (148, 163, 184),  # slate-400
    "starting": (245, 158, 11),  # amber-500
    "stopping": (245, 158, 11),
    "error": (239, 68, 68),  # red-500
}


def _lerp(a: tuple[int, int, int], b: tuple[int, int, int], t: float) -> tuple[int, int, int, int]:
    return (
        round(a[0] + (b[0] - a[0]) * t),
        round(a[1] + (b[1] - a[1]) * t),
        round(a[2] + (b[2] - a[2]) * t),
        255,
    )


def make_app_icon(size: int = 256, status: str | None = None) -> Image.Image:
    """Return a rounded blue gradient chat icon, optionally with a status dot."""

    gradient = Image.new("RGBA", (_CANVAS, _CANVAS), (0, 0, 0, 0))
    gradient_draw = ImageDraw.Draw(gradient)
    for y in range(_CANVAS):
        gradient_draw.line([(0, y), (_CANVAS, y)], fill=_lerp(_TOP, _BOTTOM, y / (_CANVAS - 1)))

    mask = Image.new("L", (_CANVAS, _CANVAS), 0)
    ImageDraw.Draw(mask).rounded_rectangle((8, 8, 248, 248), radius=58, fill=255)
    icon = Image.new("RGBA", (_CANVAS, _CANVAS), (0, 0, 0, 0))
    icon.paste(gradient, (0, 0), mask)

    draw = ImageDraw.Draw(icon)
    # Speech bubble and tail.
    draw.rounded_rectangle((48, 58, 208, 174), radius=40, fill=(255, 255, 255, 255))
    draw.polygon([(80, 148), (80, 220), (139, 170)], fill=(255, 255, 255, 255))
    # Three dots suggesting a conversation / assistant.
    for x in (92, 128, 164):
        draw.ellipse((x - 11, 104, x + 11, 126), fill=(37, 99, 235, 255))

    if status is not None:
        color = _STATUS_COLORS.get(status, _STATUS_COLORS["stopped"])
        # Dark keyline keeps the status dot readable on both light and dark taskbars.
        draw.ellipse((163, 163, 245, 245), fill=(15, 23, 42, 255))
        draw.ellipse((170, 170, 238, 238), fill=color + (255,))
        draw.ellipse((178, 177, 198, 197), fill=(255, 255, 255, 70))

    if size != _CANVAS:
        icon = icon.resize((size, size), Image.Resampling.LANCZOS)
    return icon


def ensure_app_assets(root: Path) -> tuple[Path, Path]:
    """Create assets/app.ico and app.png used by the Tk window and shortcuts."""

    assets = root / "assets"
    assets.mkdir(parents=True, exist_ok=True)
    ico_path = assets / "app.ico"
    png_path = assets / "app.png"
    base = make_app_icon(256)
    if not ico_path.exists():
        base.save(ico_path, format="ICO", sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
    if not png_path.exists():
        base.save(png_path, format="PNG")
    return ico_path, png_path


if __name__ == "__main__":
    root_dir = Path(__file__).resolve().parent.parent
    ico, png = ensure_app_assets(root_dir)
    print(f"Generated {ico} and {png}")
