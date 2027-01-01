# 3D view of a print, worked out from its G-code
#
# Copyright (C) 2026  Klipper HAOS contributors
#
# This file may be distributed under the terms of the GNU GPLv3 license.
"""Turn a G-code file into a small picture that knows its layers.

Runs as a separate process with the lowest priority (python model.py IN OUT),
because reading a large file takes seconds and must never hold up Klipper.

The bed is seen from the front corner. In that view a higher layer always
hides a lower one, so drawing the layers in order leaves the finished surface.
It is drawn at twice the resolution of the screen; every pixel then keeps the
two main shades below it and the layers that made them. The screen colors what
is below the current layer and leaves the rest gray.
"""
import array
import base64
import bisect
import json
import math
import operator
import os
import re
import sys

VERSION = 2
VIEW_W, VIEW_H = 212, 196  # pixels
MAX_SEGMENTS = 5000000
MAX_RECTS = 5000  # above this the picture is made simpler, so that drawing ends
MAX_ZOOM = 8.     # pixels per mm
LINE = .45        # mm, width of a printed line
SUB = 2           # drawn this much larger, for soft edges
SKIP = {"Custom", "Skirt", "Prime tower", "Wipe tower", "Skirt/Brim"}
SX, SY, SZ = math.cos(math.radians(30)), .5, .82
# Shades: 1-8 walls from dark to light, then the top, inside, support and bed
WALL_TONES = 8
TOP, INSIDE, SUPPORT, BED, EDGE = 9, 10, 11, 12, 13
WALLS = {"Outer wall", "Overhang wall", "External perimeter",
         "Overhang perimeter", "WALL-OUTER"}
TOPS = {"Top surface", "Top solid infill", "Ironing", "SKIN", "Bridge"}
WORD = re.compile(r"([XYZEFIJ])(-?\d*\.?\d+)")


def shade_of(kind):
    if kind in WALLS:
        return 1
    if kind in TOPS:
        return TOP
    return SUPPORT if kind.lower().startswith("support") else INSIDE


def parse_time(text):
    units = {"d": 86400, "h": 3600, "m": 60, "s": 1}
    return sum(int(n) * units[u] for n, u in re.findall(r"(\d+)\s*([dhms])", text))


def read(path):
    """Extrusion moves by layer, with the file position and time of each."""
    points = array.array("f")   # x0, y0, x1, y1 for every segment
    shades = array.array("B")
    starts, heights, offsets, times = [], [], [], []
    info = {"estimate": 0, "filament": "", "grams": 0.}
    x = y = z = 0.
    e = 0.
    feed, clock = 50., 0.
    relative_e = relative = False
    kind, skip, shade = "", False, INSIDE
    size = os.path.getsize(path)
    position = 0
    reported = -1
    marks = False  # the slicer says where layers begin
    with open(path, "rb") as f:
        for raw in f:
            position += len(raw)
            first = raw[:1]
            if first == b"G":
                command = raw[:3]
                if command in (b"G1 ", b"G0 ", b"G2 ", b"G3 "):
                    line = raw.split(b";", 1)[0].decode("ascii", "ignore")
                    v = {a: float(b) for a, b in WORD.findall(line)}
                    if "F" in v:
                        feed = max(1., v["F"] / 60.)
                    nx, ny, nz = v.get("X", x), v.get("Y", y), v.get("Z", z)
                    if relative:
                        nx, ny, nz = (x + v.get("X", 0.), y + v.get("Y", 0.),
                                      z + v.get("Z", 0.))
                    ne = v.get("E")
                    push = 0.
                    if ne is not None:
                        push = ne if relative_e else ne - e
                        e = e + ne if relative_e else ne
                    length = math.hypot(nx - x, ny - y)
                    clock += (length or abs(nz - z) or abs(push)) / feed
                    if push > 0 and length > 0 and not skip:
                        if (not starts or not marks
                                and nz > heights[-1] + .01):
                            starts.append(len(shades))
                            heights.append(nz)
                            offsets.append(position - len(raw))
                            times.append(clock)
                        elif heights[-1] is None:
                            heights[-1] = nz
                        path_points = [(x, y), (nx, ny)]
                        if command in (b"G2 ", b"G3 "):
                            path_points = arc(x, y, nx, ny, v.get("I", 0.),
                                              v.get("J", 0.), command == b"G2 ")
                        for (ax, ay), (bx, by) in zip(path_points, path_points[1:]):
                            points.extend((ax, ay, bx, by))
                            shades.append(shade)
                        if len(shades) > MAX_SEGMENTS:
                            raise ValueError("too many moves")
                    x, y, z = nx, ny, nz
                elif raw.startswith(b"G92"):
                    for a, b in WORD.findall(raw.decode("ascii", "ignore")):
                        if a == "E":
                            e = float(b)
                elif raw.startswith(b"G90"):
                    relative = False
                elif raw.startswith(b"G91"):
                    relative = True
            elif first == b";":
                if raw.startswith((b";LAYER_CHANGE", b";LAYER:")):
                    if not marks and starts:
                        # Lines before the first mark are not part of the print
                        del points[:], shades[:]
                        starts, heights, offsets, times = [], [], [], []
                    marks = True
                    if not starts or starts[-1] != len(shades):
                        starts.append(len(shades))
                        heights.append(None)
                        offsets.append(position)
                        times.append(clock)
                elif raw.startswith(b";TYPE:"):
                    kind = raw[6:].decode("utf-8", "ignore").strip()
                    skip, shade = kind in SKIP, shade_of(kind)
                elif b"=" in raw:
                    name, value = raw[1:].decode("utf-8", "ignore").split("=", 1)
                    name = name.strip()
                    if name.startswith("estimated printing time (normal"):
                        info["estimate"] = parse_time(value)
                    elif name == "filament_type":
                        info["filament"] = value.strip().split(";")[0]
                    elif name == "total filament used [g]":
                        info["grams"] = float(value.split(",")[0])
                elif raw.startswith(b";TIME:") and not info["estimate"]:
                    info["estimate"] = int(float(raw[6:]))
            elif first == b"M":
                if raw.startswith(b"M83"):
                    relative_e = True
                elif raw.startswith(b"M82"):
                    relative_e = False
            percent = position * 90 // max(1, size)
            if percent != reported and percent % 5 == 0:
                reported = percent
                print(percent, flush=True)
    while starts and starts[-1] == len(shades):
        for values in (starts, heights, offsets, times):
            values.pop()
    if not shades:
        raise ValueError("no printed lines found")
    last = 0.
    for n, height in enumerate(heights):
        last = heights[n] = height if height is not None else last
    return points, shades, starts, heights, offsets, times + [clock], info


def arc(x, y, nx, ny, i, j, clockwise):
    cx, cy, r = x + i, y + j, math.hypot(i, j)
    a0, a1 = math.atan2(y - cy, x - cx), math.atan2(ny - cy, nx - cx)
    turn = (a0 - a1 if clockwise else a1 - a0) % (2 * math.pi) or 2 * math.pi
    n = max(2, min(64, int(r * turn / 1.) + 1))
    sign = -1 if clockwise else 1
    out = [(cx + r * math.cos(a0 + sign * turn * k / n),
            cy + r * math.sin(a0 + sign * turn * k / n)) for k in range(n)]
    return out + [(nx, ny)]


def extent(points, starts, heights, corners):
    """The box around the print and the bed in the picture, in mm."""
    us = [(x - y) * SX for x, y in corners]
    vs = [-(x + y) * SY for x, y in corners]
    for a, b, z in zip(starts, starts[1:] + [len(points) // 4], heights):
        xs, ys = points[4 * a:4 * b:2], points[4 * a + 1:4 * b:2]
        across = array.array("f", map(operator.sub, xs, ys))
        along = array.array("f", map(operator.add, xs, ys))
        us += [min(across) * SX, max(across) * SX]
        vs += [-max(along) * SY - z * SZ, -min(along) * SY - z * SZ]
    return min(us), min(vs), max(us), max(vs)


def rasterize(data, cell):
    """Shade and layer of every dot, SUB x SUB dots for each cell."""
    points, shades, starts, heights = data[:4]
    w, h = VIEW_W // cell * SUB, VIEW_H // cell * SUB
    xs, ys = points[::2], points[1::2]
    x0, y0, x1, y1 = min(xs), min(ys), max(xs), max(ys)
    del xs, ys
    margin = max(2., .05 * max(x1 - x0, y1 - y0))
    x0, y0, x1, y1 = x0 - margin, y0 - margin, x1 + margin, y1 + margin
    bed = ((x0, y0), (x1, y0), (x1, y1), (x0, y1))
    left, upper, right, lower = extent(points, starts, heights, bed)
    zoom = min((VIEW_W - 6) / (right - left), (VIEW_H - 6) / (lower - upper),
               MAX_ZOOM) * SUB / cell
    ox = w / 2. - (right + left) / 2. * zoom
    oy = h / 2. - (lower + upper) / 2. * zoom
    layer = array.array("H", [0]) * (w * h)
    shade = bytearray(w * h)

    corners = [((x - y) * SX * zoom + ox, oy - (x + y) * SY * zoom) for x, y in bed]
    for j in range(h):
        cross = []
        for (ax, ay), (bx, by) in zip(corners, corners[1:] + corners[:1]):
            if (ay <= j + .5) != (by <= j + .5):
                cross.append(ax + (j + .5 - ay) * (bx - ax) / (by - ay))
        if len(cross) == 2:
            a, b = max(0, int(min(cross))), min(w - 1, int(max(cross)))
            shade[j * w + a:j * w + b + 1] = bytes([BED]) * (b - a + 1)
            for i in range(SUB):
                shade[j * w + min(w - 1, a + i)] = EDGE
                shade[j * w + max(0, b - i)] = EDGE

    # A line is as wide as in reality, or nozzle-wide gaps would show
    brush = max(1, int(math.ceil(LINE * zoom)))
    stride = float(max(1, brush // 2))
    kx, ky = SX * zoom, SY * zoom
    ox, oy = ox - (brush - 1) / 2., oy - (brush - 1) / 2.
    tones = [bytes([n]) * brush for n in range(EDGE + 1)]
    bounds = list(starts) + [len(shades)]
    for n, z in enumerate(heights):
        lift = oy - z * SZ * zoom
        mark = array.array("H", [n + 1]) * brush
        for s in range(bounds[n], bounds[n + 1]):
            ax, ay, bx, by = points[4 * s:4 * s + 4]
            u0, v0 = (ax - ay) * kx + ox, lift - (ax + ay) * ky
            u1, v1 = (bx - by) * kx + ox, lift - (bx + by) * ky
            tone = shades[s]
            if tone == 1:
                # Light from the right: how far the wall faces it
                dx, dy = bx - ax, by - ay
                tone += int((WALL_TONES - 1) * abs(dy)
                            / (math.hypot(dx, dy) or 1.) + .5)
            paint = tones[tone]
            steps = int(max(abs(u1 - u0), abs(v1 - v0)) / stride) + 1
            du, dv = (u1 - u0) / steps, (v1 - v0) / steps
            for _ in range(steps + 1):
                i, j = int(u0), int(v0)
                if 0 <= i <= w - brush and 0 <= j <= h - brush:
                    for p in range(j * w + i, (j + brush) * w + i, w):
                        layer[p:p + brush] = mark
                        shade[p:p + brush] = paint
                u0 += du
                v0 += dv
    find_tops(w, h, layer, shade, heights, SZ * zoom)
    return w, h, layer, shade


def find_tops(w, h, layer, shade, heights, scale):
    """A dot with nothing printed above it is a top, whatever the slicer says.

    On a wall the dots a little higher in the picture belong to higher layers.
    On a top they belong to the same layer, or to something behind it.
    """
    gaps = [b - a for a, b in zip([0.] + heights, heights)]
    up = int(math.ceil(1.5 * max(gaps) * scale)) + 1
    rise = .4 * up / scale
    limit = [0] + [bisect.bisect_left(heights, z + rise) + 1 for z in heights]
    inside = tuple(range(1, WALL_TONES + 1)) + (INSIDE,)
    for p in range(up * w + SUB, w * h - SUB):
        if shade[p] in inside:
            least, above = limit[layer[p]], p - up * w
            # Beside it as well: the edge of a wall is not perfectly straight
            if (layer[above] < least and layer[above - SUB] < least
                    and layer[above + SUB] < least):
                shade[p] = TOP


def alike(a, b):
    """Shades so close that blending them would only cost time."""
    return a == b or (max(a, b) <= WALL_TONES and abs(a - b) <= 2 and min(a, b))


def reduce_dots(w, h, layer, shade, soft):
    """For every cell: its main shade and layer, the next ones, and how much."""
    out = []
    for j in range(0, h, SUB):
        for i in range(j * w, (j + 1) * w, SUB):
            places = (i, i + 1, i + w, i + w + 1)
            found = {}
            for p in places:
                found.setdefault(shade[p], []).append(layer[p])
            if len(found) == 1:
                out.append((shade[i], max(found[shade[i]]), 0, 0, 0))
                continue
            first, second = sorted(found, key=lambda s: (-len(found[s]), s))[:2]
            if not soft or alike(first, second):
                out.append((first, max(found[first]), 0, 0, 0))
            else:
                out.append((first, max(found[first]), second, max(found[second]),
                            1 if len(found[second]) == 1 else 2))
    return out


def smooth(w, h, cells):
    """Remove single odd cells; they cost time to draw and look like noise."""
    source = list(cells)
    for j in range(1, h - 1):
        for p in range(j * w + 1, (j + 1) * w - 1):
            shade, _, _, _, part = source[p]
            if part or shade == EDGE:
                continue
            near = (source[p - 1], source[p + 1], source[p - w], source[p + w])
            shades = [n[0] for n in near]
            if shade in shades:
                continue
            best = max(shades, key=shades.count)
            if shades.count(best) >= 2 and best != EDGE:
                cells[p] = next(n for n in near if n[0] == best)[:2] + (0, 0, 0)


def count_rects(w, h, cells):
    total = 0
    for y0 in range(0, h, 8):
        above = set()
        for y in range(y0, min(h, y0 + 8)):
            row = [(c[0], c[2], c[4]) for c in cells[y * w:(y + 1) * w]] + [None]
            runs, start = set(), 0
            for x in range(1, w + 1):
                if row[x] != row[start]:
                    if row[start][0] or row[start][1]:
                        runs.add((start, x, row[start]))
                    start = x
            total += len(runs - above)
            above = runs
    return total


def encode(cells):
    """Numbers for the cells, and what each layer changes in them.

    A cell is 4 x mix + 2 while its main shade is not printed + 1 while its
    second shade is not. An event is 4 x cell + the bit that its layer clears.
    """
    mixes, known = [], {}

    def mix(*key):
        if key not in known:
            known[key] = len(mixes)
            mixes.append(key)
        return known[key]
    mix(0, 0, 0)
    values, events = array.array("H"), []
    for p, (a, la, b, lb, part) in enumerate(cells):
        mix(a, 0, 0)
        bits = 0
        for bit, shade, n in ((2, a, la), (1, b, lb)):
            if 0 < shade < BED:
                bits |= bit
                events.append((n, p << 2 | bit))
        values.append(mix(a, b, part) << 2 | bits)
    events.sort()
    return values, mixes, events


def packed(code, values):
    values = array.array(code, values)
    if sys.byteorder == "big":
        values.byteswap()
    return base64.b64encode(values.tobytes()).decode()


def unpacked(code, text):
    values = array.array(code)
    values.frombytes(base64.b64decode(text))
    if sys.byteorder == "big":
        values.byteswap()
    return values


def convert(source, target):
    try:
        os.nice(19)
        with open("/proc/self/oom_score_adj", "w") as f:
            f.write("900")
    except (AttributeError, OSError):
        pass
    data = read(source)
    drawn = None
    for cell, soft in ((1, True), (1, False), (2, False)):
        if drawn is None or drawn[0] != cell:
            drawn = (cell,) + rasterize(data, cell)
        w, h = drawn[1] // SUB, drawn[2] // SUB
        cells = reduce_dots(*drawn[1:], soft=soft)
        smooth(w, h, cells)
        if count_rects(w, h, cells) <= MAX_RECTS:
            break
    _, _, _, heights, offsets, times, info = data
    values, mixes, events = encode(cells)
    layers = [n for n, _ in events]
    result = dict(info, version=VERSION, w=w, h=h, cell=cell, mixes=mixes,
                  cells=packed("H", values),
                  events=packed("I", [e for _, e in events]),
                  done=[bisect.bisect_right(layers, n)
                        for n in range(len(heights) + 1)],
                  offsets=offsets, times=times, size=os.path.getsize(source))
    with open(target + ".part", "w") as f:
        json.dump(result, f)
    os.replace(target + ".part", target)


class Model:
    def __init__(self, path):
        with open(path) as f:
            d = json.load(f)
        if d["version"] != VERSION:
            raise ValueError("made by another version")
        self.w, self.h, self.cell = d["w"], d["h"], d["cell"]
        self.mixes = [tuple(m) for m in d["mixes"]]  # shade, shade, quarters
        self._cells, self._upto = unpacked("H", d["cells"]), 0
        self._events, self._done = unpacked("I", d["events"]), d["done"]
        # The same cell without a soft edge, for a quick first picture
        number = {m[0]: n for n, m in enumerate(self.mixes) if not m[2]}
        number[EDGE] = number.get(BED, 0)
        self.plain = [number[m[0]] << 2 | bits & 2
                      for m in self.mixes for bits in range(4)]
        self.offsets, self.times = d["offsets"], d["times"]
        self.count = len(self.offsets)
        self.estimate, self.filament = d["estimate"], d["filament"]
        self.grams, self.size = d["grams"], d["size"]

    def layer_at(self, position):
        """Number of the layer being printed, 0 before the first."""
        return bisect.bisect_right(self.offsets, position)

    def fraction(self, position):
        """Share of the printing time, better than the share of the file."""
        n = self.layer_at(position)
        first, total = self.times[0], self.times[-1]
        if not n or total <= first:
            return 0.
        a = self.offsets[n - 1]
        b = self.offsets[n] if n < self.count else self.size
        part = min(1., (position - a) / float(max(1, b - a)))
        now = self.times[n - 1] + part * (self.times[n] - self.times[n - 1])
        return min(1., (now - first) / (total - first))

    def cells(self, upto):
        """The cells, see encode(), with everything up to layer `upto` printed.

        Always the same array: only what the layers in between change is
        touched, because this runs inside Klipper.
        """
        upto = max(0, min(self.count, upto))
        a, b = self._done[self._upto], self._done[upto]
        cells = self._cells
        for event in self._events[min(a, b):max(a, b)]:
            cells[event >> 2] ^= event & 3
        self._upto = upto
        return cells


if __name__ == "__main__":
    convert(sys.argv[1], sys.argv[2])
