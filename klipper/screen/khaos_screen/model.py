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
Every cell of the picture stores its shade and the layer that made it; the
screen colors the cells up to the current layer and leaves the rest gray.
"""
import array
import base64
import bisect
import json
import math
import os
import re
import sys

VERSION = 1
VIEW_W, VIEW_H = 212, 196  # pixels
MAX_SEGMENTS = 5000000
MAX_RECTS = 420   # above this, larger cells are used so that drawing stays quick
MAX_ZOOM = 4.5    # pixels per mm; beyond it single lines would show gaps
SKIP = {"Custom", "Skirt", "Prime tower", "Wipe tower", "Skirt/Brim"}
SX, SY, SZ = math.cos(math.radians(30)), .5, .82
# Shades: 1-3 walls from dark to light, 4 top, 5 inside, 6 support, 7-8 bed
TOP, INSIDE, SUPPORT, BED, EDGE = 4, 5, 6, 7, 8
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


def rasterize(data, cell):
    points, shades, starts, heights = data[:4]
    w, h = VIEW_W // cell, VIEW_H // cell
    # Bounds without supports, unless there is nothing else
    us, vs = [], []
    x0 = y0 = 1e9
    x1 = y1 = -1e9
    for i in range(0, len(points), 4):
        ax, ay, bx, by = points[i:i + 4]
        x0, x1 = min(x0, ax, bx), max(x1, ax, bx)
        y0, y1 = min(y0, ay, by), max(y1, ay, by)
    margin = max(3., .08 * max(x1 - x0, y1 - y0))
    x0, y0, x1, y1 = x0 - margin, y0 - margin, x1 + margin, y1 + margin
    top = heights[-1]

    def flat(x, y, z):
        return (x - y) * SX, -(x + y) * SY - z * SZ
    for x, y in ((x0, y0), (x1, y0), (x1, y1), (x0, y1)):
        for z in (0., top):
            u, v = flat(x, y, z)
            us.append(u)
            vs.append(v)
    zoom = min((VIEW_W - 4) / (max(us) - min(us)), (VIEW_H - 4) / (max(vs) - min(vs)),
               MAX_ZOOM) / cell
    ox = w / 2. - (max(us) + min(us)) / 2. * zoom
    oy = h / 2. - (max(vs) + min(vs)) / 2. * zoom
    layer = array.array("H", [0]) * (w * h)
    shade = bytearray(w * h)

    # The bed below the print
    corners = [(flat(x, y, 0.)[0] * zoom + ox, flat(x, y, 0.)[1] * zoom + oy)
               for x, y in ((x0, y0), (x1, y0), (x1, y1), (x0, y1))]
    for j in range(h):
        cross = []
        for (ax, ay), (bx, by) in zip(corners, corners[1:] + corners[:1]):
            if (ay <= j + .5) != (by <= j + .5):
                cross.append(ax + (j + .5 - ay) * (bx - ax) / (by - ay))
        if len(cross) == 2:
            a, b = max(0, int(min(cross))), min(w - 1, int(max(cross)))
            shade[j * w + a:j * w + b + 1] = bytes([BED]) * (b - a + 1)
            shade[j * w + a] = shade[j * w + b] = EDGE

    kx, ky = SX * zoom, SY * zoom
    bounds = list(starts) + [len(shades)]
    for n, z in enumerate(heights):
        lift = oy - z * SZ * zoom
        for s in range(bounds[n], bounds[n + 1]):
            ax, ay, bx, by = points[4 * s:4 * s + 4]
            u0, v0 = (ax - ay) * kx + ox, lift - (ax + ay) * ky
            u1, v1 = (bx - by) * kx + ox, lift - (bx + by) * ky
            tone = shades[s]
            if tone == 1:
                # Light from the right: how far the wall faces it
                dx, dy = bx - ax, by - ay
                size = math.hypot(dx, dy) or 1.
                facing = abs(dy) / size
                tone = 3 if facing > .8 else 2 if facing > .38 else 1
            steps = int(max(abs(u1 - u0), abs(v1 - v0))) + 1
            du, dv = (u1 - u0) / steps, (v1 - v0) / steps
            for _ in range(steps + 1):
                i, j = int(u0), int(v0)
                if 0 <= i < w and 0 <= j < h:
                    p = j * w + i
                    layer[p] = n + 1
                    shade[p] = tone
                u0 += du
                v0 += dv
    return w, h, layer, shade


def find_tops(w, h, layer, shade):
    """Several rows of one layer are a flat top, whatever the slicer calls it."""
    source = bytes(shade)
    for p in range(w, w * (h - 1)):
        if source[p] in (1, 2, 3, INSIDE) and layer[p - w] == layer[p] == layer[p + w]:
            shade[p] = TOP


def smooth(w, h, layer, shade):
    """Remove single odd cells; they cost time to draw and look like noise."""
    for _ in range(2):
        source, source_layer = bytes(shade), array.array("H", layer)
        for j in range(1, h - 1):
            for i in range(1, w - 1):
                p = j * w + i
                if source[p] == EDGE:
                    continue
                near = (p - 1, p + 1, p - w, p + w)
                values = [source[q] for q in near]
                if source[p] in values:
                    continue
                best = max(set(values), key=values.count)
                if values.count(best) >= 2 and best != EDGE:
                    shade[p] = best
                    layer[p] = next(source_layer[q] for q in near
                                    if source[q] == best)


def count_rects(w, h, shade):
    from_here = 0
    for y0 in range(0, h, 8):
        rows = [bytes(shade[y * w:(y + 1) * w]) for y in range(y0, min(h, y0 + 8))]
        above = set()
        for row in rows:
            runs, start = set(), 0
            for x in range(1, w + 1):
                if x == w or row[x] != row[start]:
                    if row[start]:
                        runs.add((start, x, row[start]))
                    start = x
            from_here += len(runs - above)
            above = runs
    return from_here


def convert(source, target):
    try:
        os.nice(19)
        with open("/proc/self/oom_score_adj", "w") as f:
            f.write("900")
    except (AttributeError, OSError):
        pass
    data = read(source)
    for cell in (2, 3, 4):
        w, h, layer, shade = rasterize(data, cell)
        find_tops(w, h, layer, shade)
        smooth(w, h, layer, shade)
        if count_rects(w, h, shade) <= MAX_RECTS:
            break
    if sys.byteorder == "big":
        layer.byteswap()
    _, _, _, heights, offsets, times, info = data
    result = dict(info, version=VERSION, w=w, h=h, cell=cell,
                  layer=base64.b64encode(layer.tobytes()).decode(),
                  shade=base64.b64encode(bytes(shade)).decode(),
                  heights=heights, offsets=offsets, times=times,
                  size=os.path.getsize(source))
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
        self.layer = array.array("H", base64.b64decode(d["layer"]))
        if sys.byteorder == "big":
            self.layer.byteswap()
        self.shade = base64.b64decode(d["shade"])
        self.offsets, self.times = d["offsets"], d["times"]
        self.count = len(self.offsets)
        self.estimate, self.filament = d["estimate"], d["filament"]
        self.grams, self.size = d["grams"], d["size"]
        self._cells = (None, None)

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
        """One byte per cell: 2 x shade, +1 if above layer `upto`."""
        if self._cells[0] != upto:
            self._cells = (upto, bytes(
                s * 2 + (n > upto) if s else 0
                for s, n in zip(self.shade, self.layer)))
        return self._cells[1]


if __name__ == "__main__":
    convert(sys.argv[1], sys.argv[2])
