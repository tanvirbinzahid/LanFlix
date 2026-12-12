"""Render dashboard screens to PNG for the README (docs/screenshots/).

Input: JSON {name: {"w", "h", "rows": [[[text, style], ...], ...]}} as
produced by tui.Dashboard.screen() (see docs/screenshots/README.md for the
capture snippet). Output: one PNG per screen, drawn cell by cell on a fixed
grid so box drawing stays aligned whatever font supplies a glyph.

    uv run --with pillow --with fonttools python tools/render_tui_shots.py shots.json docs/screenshots

Needs Pillow + fontTools (not app dependencies) and a monospace font
(Consolas / DejaVu Sans Mono) plus a symbol fallback (Segoe UI Symbol /
DejaVu Sans).
"""
from __future__ import annotations

import json
import os
import sys

from fontTools.ttLib import TTFont
from PIL import Image, ImageDraw, ImageFont

BG = (13, 17, 23)
FG = (201, 209, 217)
COL = {"": FG, "dim": (125, 133, 144), "ok": (63, 185, 80), "warn": (210, 153, 34), "bad": (248, 81, 73),
       "accent": (57, 197, 207), "title": (188, 140, 255), "head": (57, 197, 207), "frame": (88, 129, 196)}
BOLD = {"title", "head", "bar"}

MONO = ["C:/Windows/Fonts/consola.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf"]
MONO_B = ["C:/Windows/Fonts/consolab.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSansMono-Bold.ttf"]
FALLBACK = ["C:/Windows/Fonts/seguisym.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"]
SIZE = 17


def first(paths):
    for p in paths:
        if os.path.exists(p):
            return p
    raise SystemExit(f"no font found: {paths}")


class Fonts:
    def __init__(self):
        self.files = [first(MONO), first(FALLBACK)]
        self.bold = first(MONO_B)
        self.cmaps = [set(TTFont(f).getBestCmap()) for f in self.files]
        self.pil = [ImageFont.truetype(f, SIZE) for f in self.files]
        self.pil_b = ImageFont.truetype(self.bold, SIZE)
        self.cw = round(self.pil[0].getlength("M"))
        self.ch = round(SIZE * 1.32)

    def pick(self, c: str, bold: bool):
        if ord(c) in self.cmaps[0]:
            return self.pil_b if bold else self.pil[0]
        for cm, f in zip(self.cmaps[1:], self.pil[1:]):
            if ord(c) in cm:
                return f
        return self.pil[0]


# box drawing as shapes: font glyphs leave gaps between rows
BARS = "▁▂▃▄▅▆▇"
BOXES = set("─│╭╮╰╯█") | set(BARS)


def draw_box(d, c, x, y, w, h, fg):
    cx, cy = x + w // 2, y + h // 2
    t = 1
    if c == "█":
        d.rectangle([x, y + 2, x + w, y + h - 2], fill=fg)
    elif c in BARS:                                    # sparkline: height in eighths
        top = y + h - 2 - (h - 4) * (BARS.index(c) + 1) // 8
        d.rectangle([x + 1, top, x + w - 1, y + h - 2], fill=fg)
    elif c == "─":
        d.line([x, cy, x + w, cy], fill=fg, width=t)
    elif c == "│":
        d.line([cx, y, cx, y + h], fill=fg, width=t)
    else:
        r = min(w, h) // 2
        if c == "╭":
            d.line([cx, cy + r, cx, y + h], fill=fg, width=t)
            d.line([cx + r, cy, x + w, cy], fill=fg, width=t)
            d.arc([cx, cy, cx + 2 * r, cy + 2 * r], 180, 270, fill=fg, width=t)
        elif c == "╮":
            d.line([cx, cy + r, cx, y + h], fill=fg, width=t)
            d.line([x, cy, cx - r, cy], fill=fg, width=t)
            d.arc([cx - 2 * r, cy, cx, cy + 2 * r], 270, 360, fill=fg, width=t)
        elif c == "╰":
            d.line([cx, y, cx, cy - r], fill=fg, width=t)
            d.line([cx + r, cy, x + w, cy], fill=fg, width=t)
            d.arc([cx, cy - 2 * r, cx + 2 * r, cy], 90, 180, fill=fg, width=t)
        elif c == "╯":
            d.line([cx, y, cx, cy - r], fill=fg, width=t)
            d.line([x, cy, cx - r, cy], fill=fg, width=t)
            d.arc([cx - 2 * r, cy - 2 * r, cx, cy], 0, 90, fill=fg, width=t)


def style_colors(sty: str):
    """(fg, bg or None, bold) for a dashboard style name."""
    if sty == "bar":
        return BG, COL["accent"], True
    if sty == "sel":
        return BG, FG, False
    if sty.endswith("_b"):
        base = sty[:-2]
        return BG, COL.get(base, FG), True
    return COL.get(sty, FG), None, sty in BOLD


def render(screen: dict, fonts: Fonts, title: str) -> Image.Image:
    W, rows = screen["w"], screen["rows"]
    H = len(rows)
    pad, bar = 16, 34
    img = Image.new("RGB", (W * fonts.cw + 2 * pad, H * fonts.ch + 2 * pad + bar), BG)
    d = ImageDraw.Draw(img)
    d.rectangle([0, 0, img.width, bar], fill=(22, 27, 34))           # window title bar
    for i, c in enumerate(((255, 95, 86), (255, 189, 46), (39, 201, 63))):
        d.ellipse([14 + i * 22, 11, 26 + i * 22, 23], fill=c)
    d.text((img.width // 2, bar // 2), title, fill=(139, 148, 158), font=fonts.pil[0], anchor="mm")
    for y, row in enumerate(rows):
        x = 0
        py = pad + bar + y * fonts.ch
        for text, sty in row:
            fg, bgc, bold = style_colors(sty)
            for c in text:
                if x >= W:
                    break
                px = pad + x * fonts.cw
                if bgc:
                    d.rectangle([px, py, px + fonts.cw, py + fonts.ch], fill=bgc)
                if c in BOXES:
                    draw_box(d, c, px, py, fonts.cw, fonts.ch, fg)
                elif c != " ":
                    f = fonts.pick(c, bold)
                    d.text((px + fonts.cw / 2, py + fonts.ch / 2), c, fill=fg, font=f, anchor="mm")
                x += 1
    return img


def main():
    src, out = sys.argv[1], sys.argv[2]
    os.makedirs(out, exist_ok=True)
    shots = json.load(open(src, encoding="utf-8"))
    fonts = Fonts()
    for name, screen in shots.items():
        path = os.path.join(out, f"dashboard-{name}.png")
        render(screen, fonts, f"lanflix dashboard  —  {name}").save(path, optimize=True)
        print(path)


if __name__ == "__main__":
    main()
