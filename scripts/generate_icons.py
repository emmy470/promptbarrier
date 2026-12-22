"""Generate desktop icon assets matching the promptbarrier logo mark."""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[1]
BACKGROUND_TOP = (16, 43, 70, 255)
BACKGROUND_BOTTOM = (20, 89, 101, 255)
FOREGROUND = (234, 251, 249, 255)
BADGE = (81, 222, 195, 255)
BADGE_BORDER = (22, 68, 83, 255)
DARK = (16, 43, 70, 255)


def _scale(value: float, canvas: int) -> int:
    return round(value * canvas / 160)


def _gradient(size: int) -> Image.Image:
    image = Image.new("RGBA", (size, size))
    draw = ImageDraw.Draw(image)
    for y in range(size):
        ratio = y / max(size - 1, 1)
        color = tuple(
            round(BACKGROUND_TOP[index] * (1 - ratio) + BACKGROUND_BOTTOM[index] * ratio)
            for index in range(4)
        )
        draw.line((0, y, size, y), fill=color)
    mask = Image.new("L", (size, size), 0)
    mask_draw = ImageDraw.Draw(mask)
    mask_draw.rounded_rectangle(
        (_scale(7, size), _scale(7, size), _scale(153, size), _scale(153, size)),
        radius=_scale(34, size),
        fill=255,
    )
    result = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    result.paste(image, (0, 0), mask)
    return result


def render_mark(size: int = 1024) -> Image.Image:
    """Render a supersampled, transparent-corner mark at ``size`` pixels."""

    canvas = size * 2
    background = _gradient(canvas)
    overlay = Image.new("RGBA", (canvas, canvas), (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)

    # Rounded border around the gradient tile.
    draw.rounded_rectangle(
        (_scale(7, canvas), _scale(7, canvas), _scale(153, canvas), _scale(153, canvas)),
        radius=_scale(34, canvas),
        outline=(102, 189, 184, 66),
        width=max(2, _scale(1.1, canvas)),
    )

    bubble_width = max(4, _scale(6.5, canvas))
    draw.rounded_rectangle(
        (_scale(33, canvas), _scale(41, canvas), _scale(111, canvas), _scale(110, canvas)),
        radius=_scale(12, canvas),
        outline=FOREGROUND,
        width=bubble_width,
    )

    # Open the bottom edge where the speech-bubble tail attaches.
    gap_left = _scale(50, canvas)
    gap_right = _scale(78, canvas)
    gap_top = _scale(108, canvas)
    gap_bottom = _scale(118, canvas)
    draw.rectangle((gap_left, gap_top, gap_right, gap_bottom), fill=(0, 0, 0, 0))
    tail = [
        (_scale(54, canvas), _scale(106, canvas)),
        (_scale(54, canvas), _scale(125, canvas)),
        (_scale(72, canvas), _scale(108, canvas)),
    ]
    draw.line(tail, fill=FOREGROUND, width=bubble_width, joint="curve")
    for x, y in (tail[0], tail[1], tail[2]):
        radius = bubble_width // 2
        draw.ellipse((x - radius, y - radius, x + radius, y + radius), fill=FOREGROUND)

    # Terminal prompt and underscore inside the bubble.
    prompt_width = max(4, _scale(4.8, canvas))
    prompt = [
        (_scale(51, canvas), _scale(62, canvas)),
        (_scale(62, canvas), _scale(72, canvas)),
        (_scale(51, canvas), _scale(82, canvas)),
    ]
    draw.line(prompt, fill=FOREGROUND, width=prompt_width, joint="curve")
    for x, y in (prompt[0], prompt[1], prompt[2]):
        radius = prompt_width // 2
        draw.ellipse((x - radius, y - radius, x + radius, y + radius), fill=FOREGROUND)
    underscore = [
        (_scale(74, canvas), _scale(82, canvas)),
        (_scale(87, canvas), _scale(82, canvas)),
    ]
    draw.line(underscore, fill=FOREGROUND, width=prompt_width)
    for x, y in underscore:
        radius = prompt_width // 2
        draw.ellipse((x - radius, y - radius, x + radius, y + radius), fill=FOREGROUND)

    # Mint check badge overlapping the lower-right corner of the bubble.
    center_x, center_y = _scale(112, canvas), _scale(108, canvas)
    radius = _scale(23, canvas)
    draw.ellipse(
        (center_x - radius, center_y - radius, center_x + radius, center_y + radius),
        fill=BADGE,
        outline=BADGE_BORDER,
        width=max(4, _scale(4, canvas)),
    )
    check_width = max(4, _scale(5, canvas))
    check = [
        (_scale(103, canvas), _scale(108, canvas)),
        (_scale(109, canvas), _scale(114, canvas)),
        (_scale(121, canvas), _scale(101, canvas)),
    ]
    draw.line(check, fill=DARK, width=check_width, joint="curve")
    for x, y in check:
        cap = check_width // 2
        draw.ellipse((x - cap, y - cap, x + cap, y + cap), fill=DARK)

    background.alpha_composite(overlay)
    return background.resize((size, size), Image.Resampling.LANCZOS)


def main() -> None:
    package_assets = ROOT / "src" / "promptbarrier" / "assets"
    packaging = ROOT / "packaging"
    package_assets.mkdir(parents=True, exist_ok=True)
    packaging.mkdir(parents=True, exist_ok=True)

    mark = render_mark(1024)
    mark.resize((256, 256), Image.Resampling.LANCZOS).save(
        package_assets / "promptbarrier.png",
        optimize=True,
    )
    sizes = [(size, size) for size in (16, 24, 32, 48, 64, 128, 256)]
    mark.save(packaging / "promptbarrier.ico", format="ICO", sizes=sizes)
    mark.save(packaging / "promptbarrier.icns", format="ICNS")
    print(f"Generated icons in {package_assets} and {packaging}")


if __name__ == "__main__":
    main()
