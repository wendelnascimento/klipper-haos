# Drawing engine for the Ender 3 V3 SE screen (TJC3224T132_011N, 240 x 320)
#
# Copyright (C) 2026  Klipper HAOS contributors
#
# This file may be distributed under the terms of the GNU GPLv3 license.
"""Send only what changed, never faster than the screen can take it.

A page is a list of Ops. Canvas.show() compares it with what is on the screen
and queues the difference as small commands. Canvas.pump() returns one command
at a time and says how long to wait before the next one, so nothing here ever
blocks Klipper's reactor.

Only commands of the unmodified Creality screen program are used: filled
rectangles, connected lines, and text in its 8 x 16 font. Large digits and
icons are made of rectangles, which is why every color can change without
flashing the screen.
"""
import array
import collections
import struct
import unicodedata

WIDTH, HEIGHT = 240, 320
CHAR_W, CHAR_H = 8, 16
TAIL = b"\xCC\x33\xC3\x3C"
# Longest frame that fits in one Klipper message together with its header.
MAX_FRAME = 50
MAX_TEXT = WIDTH // CHAR_W
MAX_POINTS = 8

Op = collections.namedtuple("Op", "key kind box data bg")


# --- colors -------------------------------------------------------------------
def rgb(value):
    return tuple(int(value[i:i + 2], 16) for i in (0, 2, 4))


def mix(a, b, t):
    return "".join("%02x" % round(x + (y - x) * t) for x, y in zip(rgb(a), rgb(b)))


def rgb565(value):
    r, g, b = rgb(value)
    return (r >> 3) << 11 | (g >> 2) << 5 | b >> 3


def luminance(value):
    def linear(v):
        v /= 255.
        return v / 12.92 if v <= .04045 else ((v + .055) / 1.055) ** 2.4
    r, g, b = (linear(v) for v in rgb(value))
    return .2126 * r + .7152 * g + .0722 * b


def readable_on(value):
    return "141416" if luminance(value) > .2 else "ffffff"


def ascii_text(text):
    """The screen font has ASCII only."""
    text = unicodedata.normalize("NFKD", str(text))
    return "".join(c if " " <= c <= "~" else "?" for c in text
                   if not unicodedata.combining(c))


# --- shapes made of rectangles ------------------------------------------------
SEGMENTS = {"0": "abcdef", "2": "abged", "3": "abgcd", "4": "fgbc", "5": "afgcd",
            "6": "afgedc", "7": "abc", "8": "abcdefg", "9": "abcdfg", "-": "g"}


def glyph(char, h):
    """Rectangles (x, y, w, h) of a large character, and its width."""
    w, s = max(5, round(h * .56)), max(2, round(h * .17))
    r, mid = s // 2, (h - s) // 2
    if char == " ":
        return [], round(h * .2)
    if char == ":":
        return [(0, h // 4, s, s), (0, h - h // 4 - s, s, s)], s
    if char == "1":
        return [(s, 0, s, h), (0, r, s, s)], 2 * s
    if char == "%":
        w, q, t = round(h * .72), max(3, round(h * .28)), max(2, round(h * .12))
        steps = 7
        bar = [(round((w - t) * (1 - i / (steps - 1.))), h * i // steps, t,
                h * (i + 1) // steps - h * i // steps) for i in range(steps)]
        return [(0, 0, q, q), (w - q, h - q, q, q)] + bar, w
    if char == "h":
        return [(0, 0, s, h), (s, mid, w - s - r, s),
                (w - s, mid + r, s, h - mid - r)], w
    if char == "m":
        w = round(h * .8)
        return [(0, mid, s, h - mid), (s, mid, w - s - r, s),
                ((w - s) // 2, mid + s, s, h - mid - s),
                (w - s, mid + r, s, h - mid - r)], w
    if char == "'":  # degree
        q, t = max(5, round(h * .3)), max(2, s // 2)
        return [(0, 0, q, t), (0, q - t, q, t), (0, t, t, q - 2 * t),
                (q - t, t, t, q - 2 * t)], q
    on = SEGMENTS[char]
    has = on.__contains__
    out = []
    for name, y, left, right in (("a", 0, "f", "b"), ("d", h - s, "e", "c")):
        if has(name):
            x0 = r if has(left) else 0
            x1 = w - r if has(right) else w
            out.append((x0, y, x1 - x0, s))
    if has("g"):
        x0 = s if has("f") or has("e") else 0
        out.append((x0, mid, (w - s if has("b") or has("c") else w) - x0, s))
    for x, upper, lower in ((0, "f", "e"), (w - s, "b", "c")):
        y0 = (r if has("a") else 0) if has(upper) else mid
        y1 = (h - r if has("d") else h) if has(lower) else mid + s
        if has(upper) or has(lower):
            out.append((x, y0, s, y1 - y0))
    return out, w


def number_width(text, h):
    gap = max(1, round(h * .13))
    return sum(glyph(c, h)[1] + gap for c in text) - gap


def fit_number(text, h, width):
    while h > 12 and number_width(text, h) > width:
        h -= 1
    return h


# On a 12 x 12 grid
ICONS = {
    "nozzle": [(1, 0, 10, 5), (3, 5, 6, 3), (5, 8, 2, 3)],
    "bed": [(0, 9, 12, 2), (2, 2, 2, 5), (5, 2, 2, 5), (8, 2, 2, 5)],
    "play": [(2, 0, 2, 12), (4, 1, 2, 10), (6, 3, 2, 6), (8, 5, 2, 2)],
    "pause": [(2, 1, 3, 10), (7, 1, 3, 10)],
    "stop": [(1, 1, 10, 10)],
    "down": [(5, 0, 2, 6), (1, 6, 10, 2), (3, 8, 6, 2), (5, 10, 2, 2)],
    "up": [(5, 6, 2, 6), (1, 4, 10, 2), (3, 2, 6, 2), (5, 0, 2, 2)],
    "home": [(5, 0, 2, 2), (3, 2, 6, 2), (1, 4, 10, 2), (2, 6, 3, 6), (7, 6, 3, 6)],
    "drop": [(5, 0, 2, 3), (3, 3, 6, 3), (2, 6, 8, 4), (3, 10, 6, 2)],
    "swap": [(0, 3, 9, 2), (8, 1, 2, 6), (10, 3, 2, 2), (3, 8, 9, 2), (2, 6, 2, 6),
             (0, 8, 2, 2)],
}


class Page:
    """Collects the Ops of one page.

    bg is None when the page has no single background color. Such a page has to
    start with fills that cover the whole screen.
    """

    def __init__(self, bg):
        self.bg = bg
        self.ops = []
        self.art = None

    def _add(self, key, kind, box, data, bg):
        self.ops.append(Op(key, kind, box, data, bg or self.bg))

    def fill(self, key, x, y, w, h, color, bg=None):
        self._add(key, "fill", (x, y, w, h), color, bg)

    def card(self, key, x, y, w, h, color, bg=None):
        self._add(key, "card", (x, y, w, h), color, bg)

    def text(self, key, x, y, text, color, bg=None, chars=None, align="l",
             clear=False):
        """Text of a fixed number of characters, so that it erases itself.

        x is the left edge, the right edge or the middle, as align says. With
        clear=True the letters are drawn without a background.
        """
        text = ascii_text(text)
        chars = min(MAX_TEXT, chars or len(text))
        if len(text) > chars:
            text = text[:max(0, chars - 2)] + ".."
        if align == "c":
            left = x - len(text) * CHAR_W // 2
            pad = max(0, chars - len(text)) // 2
            x, text = left - pad * CHAR_W, " " * pad + text
            text = text.ljust(chars)
        elif align == "r":
            x, text = x - chars * CHAR_W, text.rjust(chars)
        else:
            text = text.ljust(chars)
        if clear:
            stripped = text.lstrip(" ")
            x += (len(text) - len(stripped)) * CHAR_W
            text = stripped.rstrip(" ")
        if text:
            self._add(key, "text", (x, y, len(text) * CHAR_W, CHAR_H),
                      (text, color, None if clear else bg or self.bg), bg)

    def number(self, key, x, y, h, text, color, bg=None, align="l", width=None):
        """Large characters; each is its own Op, so only changed ones redraw."""
        size = fit_number(text, h, width) if width else h
        gap, total = max(1, round(size * .13)), number_width(text, size)
        x -= {"l": 0, "c": total // 2, "r": total}[align]
        y += (h - size) // 2
        for i, char in enumerate(text):
            rects, w = glyph(char, size)
            if rects:
                self._add("%s%d" % (key, i), "rects", (x, y, w, size),
                          (color, tuple((x + a, y + b, c, d)
                                        for a, b, c, d in rects)), bg)
            x += w + gap

    def icon(self, key, x, y, name, color, bg=None, scale=1):
        self._add(key, "rects", (x, y, 12 * scale, 12 * scale),
                  (color, tuple((x + a * scale, y + b * scale, c * scale, d * scale)
                                for a, b, c, d in ICONS[name])), bg)

    def line(self, key, box, points, color, bg=None):
        self._add(key, "line", box, (color, tuple(points)), bg)


Art = collections.namedtuple("Art", "x y cell w h cells colors plain")
Art.__doc__ = """A picture made of cells: an array of indexes in colors.

Index 0 is the background. It is drawn after everything else, from the bottom
up, and only cells that differ from the screen are sent. A new picture is first
drawn with large cells, then refined; plain gives the index to use for that.
The cells may be changed in place while the picture is being drawn."""


def coarse_cells(art, y0, y1, size):
    """Rows y0..y1 with size x size cells that show only their middle."""
    out = array.array("H")
    for y in range(y0, y1, size):
        middle = min(art.h - 1, y + size // 2) * art.w
        row = array.array("H")
        for x in range(0, art.w, size):
            value = art.cells[middle + min(art.w - 1, x + size // 2)]
            row.extend([art.plain[value]] * min(size, art.w - x))
        out.extend(row * min(size, y1 - y))
    return out


def merge_cells(art, todo, old, y0):
    """Cells from row y0 on that changed, as few rectangles per color."""
    w = art.w
    open_ = [a != b for a, b in zip(todo, old)]
    rows, out = len(todo) // w, []
    for y in range(rows):
        base = y * w
        x = 0
        while x < w:
            i = base + x
            if not open_[i]:
                x += 1
                continue
            v, end = todo[i], x + 1
            while end < w and open_[base + end] and todo[base + end] == v:
                end += 1
            h = 1
            while y + h < rows:
                a = (y + h) * w
                if not all(open_[a + x:a + end]) or any(
                        c != v for c in todo[a + x:a + end]):
                    break
                h += 1
            for j in range(h):
                a = (y + j) * w
                open_[a + x:a + end] = [False] * (end - x)
            out.append((v, (art.x + x * art.cell, art.y + (y0 + y) * art.cell,
                            (end - x) * art.cell, h * art.cell)))
            x = end
    out.sort(key=lambda r: r[0])
    return out


def overlap(a, b):
    return (a[0] < b[0] + b[2] and b[0] < a[0] + a[2]
            and a[1] < b[1] + b[3] and b[1] < a[1] + a[3])


class Canvas:
    BAND = 8    # rows of cells that are worked out at a time
    COARSE = 4  # pixels, size of the cells in the first picture

    def __init__(self):
        self.queue = collections.deque()
        self.slow = False
        self.reset()

    def reset(self):
        """Forget what is on the screen."""
        self.queue.clear()
        self.shown = []
        self.color = None
        self.art = self.art_have = self.art_coarse = None
        self.art_queue = collections.deque()

    # -- what to draw
    def show(self, page, full=False, sweep=None, direction=0):
        old = page.art and self.art and page.art[:5] == self.art[:5]
        if (self.art and not page.art) or (page.art and self.art and not old):
            full = True
        if page.art and old and page.art.colors != self.art.colors:
            full = True
        if full or not self.shown:
            self._full(page, sweep, direction)
        else:
            self._difference(page)
        if page.art:
            if self.art_have is None:
                self.art_have = array.array("H", [0]) * len(page.art.cells)
                # The next band of the first picture, None when it is complete
                self.art_coarse = (page.art.h - 1) // self.BAND * self.BAND
            self.art = page.art
        self.shown = page.ops

    def _full(self, page, sweep, direction):
        # What was waiting is outdated, except for the brightness
        self.queue = collections.deque(i for i in self.queue if i[0] == "raw")
        self.art_queue.clear()
        self.art = self.art_have = None
        if sweep and direction and page.bg:
            strips = list(range(0, WIDTH, 40))
            if direction > 0:
                strips.reverse()
            for n, x in enumerate(strips):
                self._rect(sweep, x, 0, 40, HEIGHT)
                if n:
                    self._rect(page.bg, strips[n - 1], 0, 40, HEIGHT)
            self._rect(page.bg, strips[-1], 0, 40, HEIGHT)
        elif page.bg:
            self._rect(page.bg, 0, 0, WIDTH, HEIGHT)
        self._emit(page.ops)

    def _difference(self, page):
        before = {op.key: (n, op) for n, op in enumerate(self.shown)}
        now = {op.key: op for op in page.ops}
        cleared = []  # (place in the old order, box)
        exposed = []  # boxes where everything has to be drawn again
        # Last drawn first: text has to be gone before the card below it is
        for key, (n, op) in reversed(list(before.items())):
            new = now.get(key)
            if new == op:
                continue
            covers = (new is not None and new.box == op.box
                      and new.kind in ("fill", "card", "text")
                      and new.kind == op.kind
                      and not (new.kind == "text" and new.data[2] is None))
            if covers:
                continue
            if op.bg is None:
                exposed.append(op.box)
                continue
            if op.kind == "line":  # less flicker than clearing its box
                self._emit([op._replace(data=(op.bg, op.data[1]))])
                exposed.append(op.box)
                continue
            self._rect(op.bg, *op.box)
            cleared.append((n, op.box))
        painted, redo = [], []
        for op in page.ops:
            n, was = before.get(op.key, (None, None))
            if (op != was or any(overlap(op.box, b) for b in painted + exposed)
                    or any(n > c and overlap(op.box, b) for c, b in cleared)):
                redo.append(op)
                painted.append(op.box)
        self._emit(redo)

    def _emit(self, ops):
        run = None  # neighboring fills of one color become one
        for op in ops:
            if op.kind == "fill":
                x, y, w, h = op.box
                if run and run[0] == op.data and run[1] == x and run[3] == w and (
                        run[2] + run[4] == y):
                    run[4] += h
                    continue
                if run:
                    self._rect(*run)
                run = [op.data, x, y, w, h]
                continue
            if run:
                self._rect(*run)
                run = None
            if op.kind == "card":
                x, y, w, h = op.box
                self._rect(op.data, x + 3, y, w - 6, h)
                self._rect(op.data, x, y + 3, 3, h - 6)
                self._rect(op.data, x + w - 3, y + 3, 3, h - 6)
            elif op.kind == "rects":
                for rect in op.data[1]:
                    self._rect(op.data[0], *rect)
            elif op.kind == "line":
                color, points = op.data
                for i in range(0, len(points) - 1, MAX_POINTS - 1):
                    self.queue.append(("line", color, points[i:i + MAX_POINTS]))
            else:
                self.queue.append(("text", op.box) + op.data)
        if run:
            self._rect(*run)

    def _rect(self, color, x, y, w, h):
        if w <= 0 or h <= 0:
            return
        # Creality's program paints a bar across the top left corner in the
        # color of its own title bar, whatever was asked for: send two halves.
        if x <= 1 and y <= 1 and y + h - 1 < 40 and x + w - 1 > 230:
            self.queue.append(("rect", color, (x, y, 120 - x, h)))
            self.queue.append(("rect", color, (120, y, x + w - 120, h)))
        else:
            self.queue.append(("rect", color, (x, y, w, h)))

    def brightness(self, level):
        self.queue.append(("raw", struct.pack(">BBB", 0xAA, 0x5F, level) + TAIL))

    # -- sending
    @property
    def busy(self):
        return bool(self.queue or self.art_queue
                    or self.art and self.art_have != self.art.cells)

    def _next_band(self):
        art = self.art
        if self.art_coarse is not None:
            y0 = self.art_coarse
            self.art_coarse = y0 - self.BAND if y0 else None
            self._band(y0, coarse_cells(art, y0, min(art.h, y0 + self.BAND),
                                        max(1, self.COARSE // art.cell)))
            return
        step = self.BAND * art.w
        for y0 in range((art.h - 1) // self.BAND * self.BAND, -1, -self.BAND):
            a = y0 * art.w
            want = art.cells[a:a + step]
            if self.art_have[a:a + step] != want:
                self._band(y0, want)
                return

    def _band(self, y0, want):
        a = y0 * self.art.w
        self.art_queue.extend(merge_cells(
            self.art, want, self.art_have[a:a + len(want)], y0))
        self.art_have[a:a + len(want)] = want

    def pump(self):
        """The next bytes for the screen and the pause after them, or None."""
        if self.queue:
            item = self.queue.popleft()
        else:
            while not self.art_queue and self.art and (
                    self.art_coarse is not None or self.art_have != self.art.cells):
                self._next_band()
            if not self.art_queue:
                return None
            index, rect = self.art_queue.popleft()
            item = ("rect", self.art.colors[index], rect)
        area = 0
        if item[0] == "rect":
            x, y, w, h = item[2]
            area = w * h
            data = self._pen(item[1]) + struct.pack(
                ">BB4H", 0xAA, 0x5B, x, y, x + w - 1, y + h - 1) + TAIL
        elif item[0] == "line":
            data = self._pen(item[1]) + struct.pack(">BB", 0xAA, 0x56) + b"".join(
                struct.pack(">HH", x, y) for x, y in item[2]) + TAIL
        elif item[0] == "text":
            (x, y, _, _), text, fg, bg = item[1:]
            data = struct.pack(">BBHHBBBHH", 0xAA, 0x98, x, y, 0,
                               0x02 | (0x40 if bg else 0), 1, rgb565(fg),
                               rgb565(bg or fg)) + text.encode("ascii") + TAIL
        else:
            data = item[1]
        assert len(data) <= MAX_FRAME, item
        wait = max(.003, len(data) / 11000. + .0015) + area * 2.5e-7
        if item[0] == "text":
            wait += len(item[2]) * .0005
        return data, wait * (1.5 if self.slow else 1.)

    def _pen(self, color):
        if color == self.color:
            return b""
        self.color = color
        value = rgb565(color)
        return struct.pack(">BBHH", 0xAA, 0x40, value, value) + TAIL
