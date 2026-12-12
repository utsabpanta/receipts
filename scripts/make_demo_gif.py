"""Render `receipts demo` into docs/demo.gif.

Usage: python scripts/make_demo_gif.py docs/demo.gif

Needs Pillow, DejaVu Sans Mono and the Noto Color Emoji font.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys

from PIL import Image, ImageDraw, ImageFont

FONTS = "/usr/share/fonts/truetype"
FONT = ImageFont.truetype(f"{FONTS}/dejavu/DejaVuSansMono.ttf", 15)
BOLD = ImageFont.truetype(f"{FONTS}/dejavu/DejaVuSansMono-Bold.ttf", 15)
EMOJI = ImageFont.truetype(f"{FONTS}/noto/NotoColorEmoji.ttf", 109)
CW = int(FONT.getlength("M"))
LH = 21
COLS, ROWS = 106, 33
PAD, BAR = 22, 36
W, H = COLS * CW + 2 * PAD, ROWS * LH + 2 * PAD + BAR
BG, FG = (13, 17, 23), (201, 209, 217)
COLORS = {
    "31": (255, 123, 114),
    "32": (126, 231, 135),
    "33": (227, 179, 65),
    "35": (210, 168, 255),
    "36": (121, 192, 255),
    "2": (110, 118, 129),
}
ANSI = re.compile(r"\x1b\[([0-9;]*)m")
PROMPT = "\x1b[32m❯\x1b[0m "
_emoji_cache: dict[str, Image.Image] = {}


def plain(line: str) -> str:
    return ANSI.sub("", line)


def emoji_img(ch: str) -> Image.Image:
    if ch not in _emoji_cache:
        im = Image.new("RGBA", (136, 128), (0, 0, 0, 0))
        ImageDraw.Draw(im).text((0, 0), ch, font=EMOJI, embedded_color=True)
        im = im.crop(im.getbbox() or (0, 0, 1, 1))
        size = LH - 4
        width = int(im.width * size / im.height)
        if width > 2 * CW - 2:
            size = int(size * (2 * CW - 2) / width)
            width = 2 * CW - 2
        _emoji_cache[ch] = im.resize((width, size), Image.LANCZOS)
    return _emoji_cache[ch]


def spans(line: str):
    """Yield (text, colour, bold) runs from an ANSI-coloured line."""
    pos, color, bold = 0, FG, False
    for m in ANSI.finditer(line):
        if m.start() > pos:
            yield line[pos : m.start()], color, bold
        codes = m.group(1).split(";")
        if codes in (["0"], [""]):
            color, bold = FG, False
        for code in codes:
            if code == "1":
                bold = True
            elif code in COLORS:
                color = COLORS[code]
        pos = m.end()
    if pos < len(line):
        yield line[pos:], color, bold


def draw_frame(lines: list[str]) -> Image.Image:
    im = Image.new("RGB", (W, H), (30, 34, 41))
    d = ImageDraw.Draw(im)
    d.rounded_rectangle((0, 0, W - 1, H - 1), 12, fill=BG, outline=(48, 54, 61))
    d.rectangle((1, BAR - 1, W - 2, BAR - 1), fill=(48, 54, 61))
    for i, dot in enumerate([(255, 95, 86), (255, 189, 46), (39, 201, 63)]):
        d.ellipse((16 + i * 22, 12, 28 + i * 22, 24), fill=dot)
    title = "receipts demo — a scripted model reviews a real pull request"
    d.text(((W - FONT.getlength(title)) / 2, 9), title, font=FONT, fill=(139, 148, 158))
    for row, line in enumerate(lines[-ROWS:]):
        x, y, col = PAD, BAR + PAD + row * LH, 0
        for text, color, bold in spans(line):
            for ch in text.replace("️", ""):
                if col >= COLS:
                    break
                if ord(ch) >= 0x1F000:
                    e = emoji_img(ch)
                    im.paste(e, (x, y + 1 + (LH - 4 - e.height) // 2), e)
                    x, col = x + 2 * CW, col + 2
                else:
                    d.text((x, y), ch, font=BOLD if bold else FONT, fill=color)
                    x, col = x + CW, col + 1
    return im


def final_scene(out: list[str]) -> list[str]:
    """The first receipt in full, then the ledger."""
    first: list[str] = []
    skipping = False
    for line in out:
        text = plain(line)
        if "PROVEN BUG (new code)" in text:
            break
        if "def test_zero_items_means_zero_pages" in text:
            skipping = True
        if skipping and "on this PR" in text:
            skipping = False
        if not skipping:
            first.append(line)
    tail = out[next(i for i, line in enumerate(out) if "not posted" in line) :]
    omitted = "\x1b[2m    … s2 (proven bug in new code) omitted here …\x1b[0m"
    lines = [PROMPT + "receipts demo", *first, omitted, "", *tail]
    lines = [line for line in lines if "____" not in line]
    compact: list[str] = []
    for line in lines:
        if plain(line).strip() in ("│", "") and compact and plain(compact[-1]).strip() in ("│", ""):
            continue
        compact.append(line)
    assert len(compact) <= ROWS, len(compact)
    return compact


def main(path: str) -> None:
    env = dict(os.environ, FORCE_COLOR="1")
    run = subprocess.run(["receipts", "demo"], capture_output=True, text=True, env=env, check=True)
    frames: list[Image.Image] = []
    durations: list[int] = []

    def add(lines: list[str], ms: int) -> None:
        frames.append(draw_frame(lines))
        durations.append(ms)

    cmd = "receipts demo"
    for i in range(len(cmd) + 1):
        add([PROMPT + cmd[:i] + "\x1b[2m▌\x1b[0m"], 90)
    screen = [PROMPT + cmd]
    add(screen, 500)
    for line in run.stderr.splitlines():
        screen.append(line)
        slow = any(k in line for k in ("▸", "🧾", "🤝", "🗑", "🔧"))
        add(screen, 650 if slow else 260)
    add(screen, 2200)
    add(final_scene(run.stdout.splitlines()), 7000)

    frames[0].save(path, save_all=True, append_images=frames[1:], duration=durations, loop=0, optimize=True)
    print(path, len(frames), "frames", os.path.getsize(path) // 1024, "KB")


if __name__ == "__main__":
    main(sys.argv[1])
