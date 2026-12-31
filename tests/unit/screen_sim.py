"""A stand-in for the Ender 3 V3 SE screen that decodes the real bytes.

It knows the commands of Creality's screen program that we use, refuses
anything else, and repeats the program's title bar quirk. It does not prove
that the real screen behaves the same: fonts and timing are assumptions.
"""

from __future__ import annotations

import struct

TAIL = b"\xcc\x33\xc3\x3c"
WIDTH, HEIGHT = 240, 320
TITLE_BAR = 0x1145


class Screen:
    def __init__(self, font=None):
        self.pixels = [[0] * WIDTH for _ in range(HEIGHT)]
        self.fg = self.bg = 0
        self.font = font or self._pattern
        self.brightness = None
        self.frames = 0

    @staticmethod
    def _pattern(char):
        """Not a real font: 8 x 16 dots that differ for every character."""
        n = ord(char) - 32
        return [0 if n == 0 or row in (0, 15) else (n * 37 + row * 11) & 0x7E
                for row in range(16)]

    def feed(self, data: bytes):
        assert len(data) <= 55, "too long for one message to the mainboard"
        assert data.endswith(TAIL)
        for frame in data[:-4].split(TAIL):
            assert frame[0] == 0xAA, frame
            self.frames += 1
            getattr(self, f"_cmd_{frame[1]:02x}")(frame[2:])

    def _box(self, x0, y0, x1, y1, color):
        assert 0 <= x0 <= x1 < WIDTH and 0 <= y0 <= y1 < HEIGHT, (x0, y0, x1, y1)
        if x0 <= 1 and y0 <= 1 and y1 < 40 and x1 > 230:
            color = TITLE_BAR
        for y in range(y0, y1 + 1):
            self.pixels[y][x0:x1 + 1] = [color] * (x1 - x0 + 1)

    def _cmd_40(self, body):
        self.fg, self.bg = struct.unpack(">HH", body)

    def _cmd_5b(self, body):
        self._box(*struct.unpack(">4H", body), self.fg)

    def _cmd_5f(self, body):
        (self.brightness,) = body
        assert self.brightness <= 0x40

    def _cmd_56(self, body):
        values = struct.unpack(f">{len(body) // 2}H", body)
        points = list(zip(values[::2], values[1::2]))
        assert 2 <= len(points) <= 10
        for (x0, y0), (x1, y1) in zip(points, points[1:]):
            steps = max(abs(x1 - x0), abs(y1 - y0), 1)
            for i in range(steps + 1):
                self.pixels[y0 + round((y1 - y0) * i / steps)][
                    x0 + round((x1 - x0) * i / steps)] = self.fg

    def _cmd_98(self, body):
        x, y, zero, mode, size, fg, bg = struct.unpack(">HHBBBHH", body[:11])
        text = body[11:].decode("ascii")
        assert (zero, size, mode & 0x3F) == (0, 1, 2)
        assert text and len(text) <= 30
        assert x + 8 * len(text) <= WIDTH and y + 16 <= HEIGHT, (x, y, text)
        for n, char in enumerate(text):
            for row, bits in enumerate(self.font(char)):
                for col in range(8):
                    if bits & (0x80 >> col):
                        self.pixels[y + row][x + n * 8 + col] = fg
                    elif mode & 0x40:
                        self.pixels[y + row][x + n * 8 + col] = bg


def run(canvas, screen, limit=1e9):
    """Send everything that waits; returns the seconds it takes."""
    spent = 0.0
    while spent < limit:
        item = canvas.pump()
        if item is None:
            break
        screen.feed(item[0])
        spent += item[1]
    return spent
