"""Draw the Agent Bridge icon (same shapes as logo.svg) and save icon.png and icon.ico.

Usage: pip install pillow && python assets/make_icons.py
"""
from pathlib import Path

from PIL import Image, ImageDraw

HERE = Path(__file__).resolve().parent
S = 1024           # drawing size; scaled down for smaller icons
K = S / 256        # logo.svg uses a 256x256 viewBox

ORANGE, LAVENDER, BLUE, LIGHT = (224, 138, 85), (185, 147, 214), (111, 160, 239), (236, 236, 234)


def p(v):
    return round(v * K)


def mix(a, b, t):
    return tuple(round(x + (y - x) * t) for x, y in zip(a, b))


def arch_colour(t):
    # orange -> lavender -> blue, as in logo.svg
    return mix(ORANGE, LAVENDER, t * 2) if t < .5 else mix(LAVENDER, BLUE, (t - .5) * 2)


def draw():
    img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    # background: rounded square with a vertical gradient
    bg = Image.new("RGBA", (S, S))
    bd = ImageDraw.Draw(bg)
    for y in range(S):
        bd.line([(0, y), (S, y)], fill=mix((42, 42, 39), (22, 22, 21), y / S) + (255,))
    mask = Image.new("L", (S, S), 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, S - 1, S - 1], radius=p(58), fill=255)
    img.paste(bg, (0, 0), mask)
    # deck: drawn on its own layer so its transparency blends with the background
    deck = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    dd = ImageDraw.Draw(deck)
    dd.line([(p(44), p(170)), (p(212), p(170))], fill=LIGHT + (255,), width=p(8))
    for x in (44, 212):
        dd.ellipse([p(x - 4), p(166), p(x + 4), p(174)], fill=LIGHT + (255,))
    deck.putalpha(deck.getchannel("A").point(lambda a: a * 46 // 255))
    img.alpha_composite(deck)
    d = ImageDraw.Draw(img)
    # arch: quadratic curve M66 156 Q128 24 190 156, drawn as overlapping dots for a colour gradient
    r = p(9)
    steps = 600
    for i in range(steps + 1):
        t = i / steps
        x = (1 - t) ** 2 * 66 + 2 * (1 - t) * t * 128 + t ** 2 * 190
        y = (1 - t) ** 2 * 156 + 2 * (1 - t) * t * 24 + t ** 2 * 156
        c = arch_colour((x - 66) / 124)
        d.ellipse([p(x) - r, p(y) - r, p(x) + r, p(y) + r], fill=c + (255,))
    # messages
    for x, y in ((97, 106), (128, 90), (159, 106)):
        d.ellipse([p(x - 8), p(y - 8), p(x + 8), p(y + 8)], fill=LIGHT + (255,))
    # agents
    for x, c in ((66, ORANGE), (190, BLUE)):
        d.ellipse([p(x - 28), p(164 - 28), p(x + 28), p(164 + 28)], fill=c + (255,))
        d.ellipse([p(x - 11), p(164 - 11), p(x + 11), p(164 + 11)], fill=mix(c, (22, 22, 21), .35) + (255,))
    return img


def main():
    img = draw()
    img.resize((512, 512), Image.LANCZOS).save(HERE / "icon.png")
    img.save(HERE / "icon.ico", sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
    print("Wrote icon.png and icon.ico")


if __name__ == "__main__":
    main()
