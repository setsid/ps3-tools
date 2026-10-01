#!/usr/bin/env python3
import os


DARK = {
    "bg": "#0d0f14",
    "surface": "#161a22",
    "border": "#2d3543",
    "text": "#e9ecf3",
    "text_dim": "#9aa4b6",
    "ok": "#4fd39a",
    "info": "#79b8ff",
}

STATUS_TOKENS = {
    "fixed": "ok",
    "investigating": "info",
    "untested": "text_dim",
    "out of scope": "text_dim",
}

DASHED = {"out of scope"}


CARDS = (
    ("black-ops-2.svg", "B2", "Black Ops II", "fixed"),
    ("modern-warfare-3.svg", "M3", "Modern Warfare 3", "fixed"),
    ("black-ops.svg", "B1", "Black Ops", "fixed"),
    ("modern-warfare-2.svg", "M2", "Modern Warfare 2", "fixed"),
    ("world-at-war.svg", "WW", "World at War", "untested"),
    ("modern-warfare.svg", "MW", "Modern Warfare", "untested"),
    ("ghosts.svg", "GH", "Ghosts", "untested"),
    ("advanced-warfare.svg", "AW", "Advanced Warfare", "out of scope"),
)


WIDTH = 180
HEIGHT = 130

INSET = 6.5
PLATE_RADIUS = 14
CARD_RADIUS = 10

CENTRE_X = WIDTH / 2

TILE_SIDE = 44
TILE_X = (WIDTH - TILE_SIDE) / 2
TILE_Y = 16
TILE_RADIUS = 10

TILE_SIZE = 17

TILE_BASELINE = TILE_Y + TILE_SIDE / 2 + TILE_SIZE * 0.35

TITLE_Y = 88
TITLE_SIZE = 13
STATUS_Y = 110
STATUS_SIZE = 10.5

TEXT_LIMIT = WIDTH - INSET * 2 - 16

FONT = "DejaVu Sans, Verdana, sans-serif"

BOLD_ADVANCE = 0.65
REGULAR_ADVANCE = 0.60


def estimate_width(text, size, bold=False):
    advance = BOLD_ADVANCE if bold else REGULAR_ADVANCE
    return len(text) * size * advance


def escape(text):
    return (text.replace("&", "&amp;").replace("<", "&lt;")
            .replace(">", "&gt;").replace('"', "&quot;")
            .replace("'", "&apos;"))


def number(value):
    return f"{value:g}"


def card_svg(letters, title, status):
    accent = DARK[STATUS_TOKENS[status]]
    edge = ' stroke-dasharray="5 4"' if status in DASHED else ""
    label = f"{title}, {status}"
    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{WIDTH}" '
        f'height="{HEIGHT}" viewBox="0 0 {WIDTH} {HEIGHT}" role="img" '
        f'aria-label="{escape(label)}">',
        f'  <title>{escape(label)}</title>',
        f'  <rect x="0" y="0" width="{WIDTH}" height="{HEIGHT}" '
        f'rx="{PLATE_RADIUS}" fill="{DARK["bg"]}"/>',
        f'  <rect x="{number(INSET)}" y="{number(INSET)}" '
        f'width="{number(WIDTH - INSET * 2)}" '
        f'height="{number(HEIGHT - INSET * 2)}" rx="{CARD_RADIUS}" '
        f'fill="{DARK["surface"]}" stroke="{DARK["border"]}" '
        f'stroke-width="1"{edge}/>',
        f'  <rect x="{number(TILE_X)}" y="{TILE_Y}" width="{TILE_SIDE}" '
        f'height="{TILE_SIDE}" rx="{TILE_RADIUS}" fill="{DARK["bg"]}" '
        f'stroke="{DARK["border"]}" stroke-width="1"/>',
        f'  <text x="{number(CENTRE_X)}" y="{number(TILE_BASELINE)}" '
        f'font-family="{FONT}" font-size="{number(TILE_SIZE)}" '
        f'font-weight="bold" text-anchor="middle" '
        f'fill="{accent}">{escape(letters)}</text>',
        f'  <text x="{number(CENTRE_X)}" y="{TITLE_Y}" font-family="{FONT}" '
        f'font-size="{number(TITLE_SIZE)}" font-weight="bold" '
        f'text-anchor="middle" '
        f'fill="{DARK["text"]}">{escape(title)}</text>',
        f'  <text x="{number(CENTRE_X)}" y="{STATUS_Y}" font-family="{FONT}" '
        f'font-size="{number(STATUS_SIZE)}" letter-spacing="0.4" '
        f'text-anchor="middle" fill="{accent}">{escape(status)}</text>',
        '</svg>',
    ]
    return "\n".join(lines) + "\n"


def contrast_ratio(first, second):
    def luminance(colour):
        channels = []
        for start in (1, 3, 5):
            value = int(colour[start:start + 2], 16) / 255.0
            channels.append(value / 12.92 if value <= 0.03928
                            else ((value + 0.055) / 1.055) ** 2.4)
        red, green, blue = channels
        return 0.2126 * red + 0.7152 * green + 0.0722 * blue

    lighter, darker = sorted((luminance(first), luminance(second)),
                             reverse=True)
    return (lighter + 0.05) / (darker + 0.05)


def report_contrast(wanted=4.5):
    print()
    for status, token in sorted(STATUS_TOKENS.items()):
        colour = DARK[token]
        on_card = contrast_ratio(colour, DARK["surface"])
        on_tile = contrast_ratio(colour, DARK["bg"])
        flag = "" if min(on_card, on_tile) >= wanted else "   TOO LOW"
        print(f"  {status:<14} {token:<9} {on_card:5.2f}:1 on the card, "
              f"{on_tile:5.2f}:1 on the tile{flag}")
    title = contrast_ratio(DARK["text"], DARK["surface"])
    print(f"  {'title':<14} {'text':<9} {title:5.2f}:1 on the card")


def report_widths():
    print()
    widest = max((card[2] for card in CARDS), key=len)
    estimate = estimate_width(widest, TITLE_SIZE, bold=True)
    flag = "" if estimate <= TEXT_LIMIT else "   TOO WIDE"
    print(f"  widest title   {widest!r} about {estimate:.0f}px of the "
          f"{number(TEXT_LIMIT)}px a card allows{flag}")
    if estimate > TEXT_LIMIT:
        print("  lower TITLE_SIZE until it fits; the card cannot reflow")


def main():
    here = os.path.dirname(os.path.abspath(__file__))
    out_dir = os.path.join(here, "cards")
    os.makedirs(out_dir, exist_ok=True)
    for name, letters, title, status in CARDS:
        path = os.path.join(out_dir, name)
        body = card_svg(letters, title, status)
        with open(path, "wb") as handle:
            handle.write(body.encode("utf-8"))
        print(f"{name}  {len(body.encode('utf-8'))} bytes")
    report_widths()
    report_contrast()


if __name__ == "__main__":
    main()
