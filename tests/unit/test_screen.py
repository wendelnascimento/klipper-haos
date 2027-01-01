"""Tests for the [khaos_screen] module, against a simulated screen.

Klipper itself is replaced by small fakes, so these tests cover our logic and
the bytes we send. They prove nothing about the real screen.
"""

from __future__ import annotations

import http.server
import json
import random
import sys
import threading
import types
from collections import namedtuple
from pathlib import Path

import pytest
import screen_sim

ROOT = Path(__file__).resolve().parents[2]

extras = types.ModuleType("extras")
extras.__path__ = [str(ROOT / "klipper" / "screen")]
display = types.ModuleType("extras.e3v3se_display")


class FakeBridge:
    def __init__(self, config):
        self.sent = []

    def write(self, data):
        self.sent.append(data)


class FakeKeys:
    def __init__(self, config, callback):
        self.callback = callback


display.E3V3SEPrinterSerialBridge = FakeBridge
display.E3V3SEMenuKeys = FakeKeys
sys.modules.update({"extras": extras, "extras.e3v3se_display": display})

import extras.khaos_screen as screen  # noqa: E402
from extras.khaos_screen import draw, model, ui  # noqa: E402

GCODE = """; estimated printing time (normal mode) = 1h 2m 3s
; filament_type = PLA
M83
G92 E0
;TYPE:Custom
G1 X0 Y0 Z0.3 F6000
G1 X100 Y0 E9
"""


@pytest.fixture(scope="module")
def cube(tmp_path_factory):
    """A 20 mm cube of 100 layers, with a round hole made of an arc."""
    lines = [GCODE]
    for n in range(100):
        z = 0.2 * (n + 1)
        lines.append(f";LAYER_CHANGE\n;Z:{z:.2f}\nG1 Z{z:.2f} F600\n;TYPE:Outer wall\n"
                     "G1 X100 Y100 F9000\nG1 X120 Y100 E1 F1800\nG1 X120 Y120 E1\n"
                     "G1 X100 Y120 E1\nG1 X100 Y100 E1\nG1 X115 Y110\n"
                     "G3 X115 Y110 I-5 J0 E1\n")
        if n == 99:
            lines.append(";TYPE:Top surface\n" + "".join(
                f"G1 X100 Y{100 + i / 2}\nG1 X120 Y{100 + i / 2} E1\n" for i in range(40)))
    folder = tmp_path_factory.mktemp("model")
    source, target = folder / "cube.gcode", folder / "cube.json"
    source.write_text("".join(lines), encoding="utf-8")
    model.convert(str(source), str(target))
    return source, model.Model(str(target))


# --- 3D view -------------------------------------------------------------------
def test_model_reads_layers_and_slicer_notes(cube):
    source, m = cube
    assert (m.count, m.estimate, m.filament) == (100, 3723, "PLA")
    text = source.read_bytes()
    assert m.layer_at(0) == 0
    assert m.layer_at(text.index(b";Z:10.00") + 9) == 50
    assert m.layer_at(len(text)) == 100


def test_model_time_share_grows_from_start_to_end(cube):
    source, m = cube
    size = source.stat().st_size
    shares = [m.fraction(size * i // 50) for i in range(51)]
    assert shares == sorted(shares) and shares[0] == 0 and shares[-1] > .99


def shades(m):
    """Main shade, second shade and share of every cell."""
    return [m.mixes[v >> 2] for v in m.cells(m.count)]


def test_model_shows_top_and_leaves_out_the_purge_line(cube):
    _, m = cube
    found = shades(m)
    # With the 100 mm purge line the 20 mm cube would be much smaller
    solid = [s[0] for s in found if 0 < s[0] < model.BED]
    assert len(solid) * m.cell ** 2 > .15 * model.VIEW_W * model.VIEW_H
    # About a third of a cube seen from the corner is its top, in one piece
    assert .15 < solid.count(model.TOP) / len(solid) < .5
    assert found[m.w * (m.h // 2) + m.w // 2][0] != 0


def test_model_has_full_resolution_and_soft_edges(cube):
    _, m = cube
    assert (m.cell, m.w, m.h) == (1, model.VIEW_W, model.VIEW_H)
    soft = [s for s in shades(m) if s[2]]
    assert 50 < len(soft) < .1 * m.w * m.h
    assert {s[2] for s in soft} == {1, 2}


def test_model_walls_have_no_stray_tops(cube):
    """Seen from the side a wall must not get bright specks."""
    _, m = cube
    found = [s[0] for s in shades(m)]
    for x in range(m.w):
        column = [found[y * m.w + x] for y in range(m.h)]
        walls = [y for y, s in enumerate(column) if 0 < s <= model.WALL_TONES]
        if walls:
            lower = column[walls[len(walls) // 2]:walls[-1]]
            assert model.TOP not in lower, x


def test_model_printed_part_grows_and_can_go_back(cube):
    _, m = cube

    def waiting(upto):
        cells = m.cells(upto)
        return sum(1 for v in cells if v & 2), bytes(cells)
    steps = (0, 30, 60, 100)
    up = [waiting(n) for n in steps]
    gray = [n for n, _ in up]
    assert gray == sorted(gray, reverse=True) and gray[0] > 0 and gray[-1] == 0
    assert [waiting(n) for n in reversed(steps)] == up[::-1]
    assert waiting(-5) == up[0] and waiting(1000) == up[-1]


def test_model_gets_simpler_when_it_would_take_too_long(cube, tmp_path, monkeypatch):
    source, target = str(cube[0]), str(tmp_path / "a.json")
    full = model.Model(cube[0].with_suffix(".json"))
    assert any(part for _, _, part in full.mixes)
    w, h, layer, shade = model.rasterize(model.read(source), 1)
    w, h = w // model.SUB, h // model.SUB
    hard = model.reduce_dots(w * model.SUB, h * model.SUB, layer, shade, soft=False)
    model.smooth(w, h, hard)
    monkeypatch.setattr(model, "MAX_RECTS", model.count_rects(w, h, hard))
    model.convert(source, target)
    m = model.Model(target)
    assert m.cell == 1 and not any(part for _, _, part in m.mixes)
    monkeypatch.setattr(model, "MAX_RECTS", 1)
    model.convert(source, target)
    assert model.Model(target).cell == 2


def test_model_without_layer_marks_or_with_absolute_extrusion(tmp_path):
    lines, e = ["M82\n"], 0
    for n in range(10):
        lines.append(f"G1 Z{(n + 1) * .3:.1f}\n")
        for x, y in ((0, 0), (30, 0), (30, 30), (0, 30), (0, 0)):
            e += 1
            lines.append(f"G1 X{x + 50} Y{y + 50} E{e}\n")
    source, target = tmp_path / "a.gcode", tmp_path / "a.json"
    source.write_text("".join(lines), encoding="utf-8")
    model.convert(str(source), str(target))
    assert model.Model(str(target)).count == 10


def test_model_refuses_a_file_without_lines(tmp_path):
    source = tmp_path / "a.gcode"
    source.write_text("G28\nM104 S200\n", encoding="utf-8")
    with pytest.raises(ValueError):
        model.convert(str(source), str(tmp_path / "a.json"))
    assert not (tmp_path / "a.json").exists()


# --- drawing -------------------------------------------------------------------
def status(mode, m, rnd):
    s = ui.Status()
    s.mode, s.name, s.message = mode, "Caf\u00e9 holder v2.gcode", "Heater stopped"
    s.progress = rnd.random()
    s.model = m if mode != "idle" and rnd.random() < .7 else None
    s.reading = not s.model
    s.layers = m.count
    s.layer = int(s.progress * m.count)
    s.remaining = rnd.choice([None, 5000 * (1 - s.progress)])
    s.total = rnd.choice([40, 3988, 400000])
    s.nozzle, s.bed = rnd.uniform(0, 280), rnd.uniform(0, 100)
    s.nozzle_target = rnd.choice([0, 215])
    s.z_offset, s.homed = rnd.uniform(-.2, .2), rnd.random() < .8
    s.position = (rnd.uniform(-5, 220), 110., rnd.uniform(0, 240))
    s.spool = rnd.choice([None, {"name": "A very long spool name, really long",
                                 "color": "f0c02c", "grams": 1234.5}])
    s.spools = [{"id": i, "name": f"Spool {i}", "grams": i} for i in range(6)]
    s.files = [(f"sub/file number {i}.gcode", "1.2 MB, 01 Dec") for i in range(9)]
    s.mesh = rnd.choice([[[]], [[0, 0], [0, 0]], [[.1, .2, -.3]] * 5])
    s.history = [(rnd.uniform(-10, 300), 55) for _ in range(rnd.randrange(27))]
    return s


def settings(rnd):
    return ui.Settings(
        theme=rnd.choice(list(ui.THEMES)), print_layout=rnd.choice(ui.LAYOUTS),
        temperature_bar=rnd.random() < .8, page_change=rnd.choice(["sweep", "cut"]),
        model_color=rnd.choice(["accent", "spool"]))


@pytest.mark.parametrize("seed", range(60))
def test_updated_screen_equals_a_fresh_one(cube, seed):
    """Whatever the user does, partial updates must leave nothing behind."""
    rnd = random.Random(seed)
    now = [1.8e9]
    face = ui.Ui(settings(rnd), lambda *a: None, lambda: now[0])
    canvas, real = draw.Canvas(), screen_sim.Screen()
    mode = "idle"
    for step in range(140):
        now[0] += rnd.choice([0, 1, 60])
        if step % 10 == 0:
            mode = rnd.choice(["idle", "print", "print", "paused", "done", "error"])
        if step % 3 == 0:
            face.s = status(mode, cube[1], rnd)
        action = rnd.random()
        if action < .45:
            face.turn(rnd.choice([-1, 1]), rnd.random() < .2)
        elif action < .75:
            face.press()
        elif action < .8:
            face.hold()
        face.render(canvas)
        # Sometimes the next change comes before the last one is drawn
        if rnd.random() < .3:
            screen_sim.run(canvas, real, limit=.05)
            continue
        screen_sim.run(canvas, real)
        fresh, other = draw.Canvas(), screen_sim.Screen()
        fresh.show(face.build(), full=True)
        screen_sim.run(fresh, other)
        wrong = [(x, y) for y in range(320) for x in range(240)
                 if real.pixels[y][x] != other.pixels[y][x]]
        assert not wrong, (step, face.page, face.focus, face.c.layout, wrong[:3])


def test_title_bar_color_never_shows(cube):
    canvas, real = draw.Canvas(), screen_sim.Screen()
    page = draw.Page("ffffff")
    page.fill("a", 0, 0, 240, 20, "ff0000")
    canvas.show(page, full=True)
    screen_sim.run(canvas, real)
    assert not any(screen_sim.TITLE_BAR in row for row in real.pixels)


def test_an_unchanged_page_sends_nothing(cube):
    rnd = random.Random(1)
    face = ui.Ui(ui.Settings(), lambda *a: None, lambda: 1.8e9)
    face.s = status("print", cube[1], rnd)
    face.s.model = cube[1]
    canvas = draw.Canvas()
    face.render(canvas)
    first = screen_sim.run(canvas, screen_sim.Screen())
    face.render(canvas)
    assert canvas.pump() is None
    face.s.layer += 1
    face.render(canvas)
    assert 0 < screen_sim.run(canvas, screen_sim.Screen()) < first / 4


def test_3d_view_is_rough_first_and_exact_in_the_end(cube):
    face = ui.Ui(ui.Settings(), lambda *a: None, lambda: 1.8e9)
    face.s = status("print", cube[1], random.Random(1))
    face.s.model, face.s.layer = cube[1], 50
    canvas, real = draw.Canvas(), screen_sim.Screen()
    canvas.slow = True
    face.render(canvas)
    rough = 0.
    while canvas.art_coarse is not None or canvas.art_queue:
        data, wait = canvas.pump()
        real.feed(data)
        rough += wait
    art = canvas.art
    wanted = [draw.rgb565(art.colors[v]) for v in art.cells]

    def same():
        have = [real.pixels[art.y + y][art.x + x]
                for y in range(art.h) for x in range(art.w)]
        return sum(a == b for a, b in zip(have, wanted)) / len(wanted)
    assert .8 < same() < 1
    rest = screen_sim.run(canvas, real)
    assert same() == 1
    assert rough < 3 and rough < rest and rough + rest < 30


# --- pages ---------------------------------------------------------------------
def make(mode="print", **options):
    calls = []
    face = ui.Ui(ui.Settings(**options), lambda *a: calls.append(a), lambda: 1.8e9)
    face.s.mode, face.s.name = mode, "part.gcode"
    face.build()
    return face, calls


def texts(face):
    return " ".join(op.data[0].strip() for op in face.build().ops if op.kind == "text")


def test_finished_screen_shows_total_time():
    for layout in ui.LAYOUTS:
        face, _ = make("done", print_layout=layout)
        face.s.total = 3988
        assert "Finished" in texts(face) and "Total time" in texts(face)
        big = [op for op in face.build().ops if op.key.startswith("big")]
        assert len(big) == len("1h06m")


def test_stop_needs_two_steps_and_starts_on_the_safe_answer():
    face, calls = make()
    face.press()
    face.turn(1)
    face.press()
    assert "Stop this print?" in texts(face)
    face.press()
    assert not calls and "Stop this print?" not in texts(face)
    face.press()
    face.turn(1)
    face.press()
    face.turn(-1)
    face.press()
    assert calls == [("cancel", None)]


def test_question_disappears_when_the_print_ends():
    face, calls = make()
    face.press()
    face.turn(1)
    face.press()
    face.s.mode = "done"
    face.press()
    face.press()
    assert ("cancel", None) not in calls


def test_pages_follow_order_and_state():
    face, _ = make(pages=["temps", "tune", "files"])
    seen = []
    for _ in range(3):
        seen.append(face.page)
        face.turn(1)
    assert seen == ["home", "temps", "tune"] and face.page == "home"
    face.s.mode = "idle"
    face.build()
    assert face.visible() == ["home", "temps", "files"]


def test_values_stay_in_range_and_do_not_jump():
    face, calls = make()
    face.page = "tune"
    face.s.z_offset = -.8
    face.press()
    for _ in range(3):
        face.turn(1)
    face.press()
    for _ in range(40):
        face.turn(1, fast=True)
    assert calls[0][1] == pytest.approx(-.76) and calls[-1] == ("z_offset", .5)


def test_edit_ends_when_its_item_disappears(cube):
    face, calls = make()
    face.s.model, face.s.layer = cube[1], 50
    face.page = "layers"
    face.press()
    face.press()
    assert face.edit
    face.s.model = None
    face.turn(1)
    face.press()
    assert not face.edit and not calls


def test_filament_waits_for_a_pause():
    face, calls = make()
    face.page = "filament"
    face.press()
    face.press()
    assert not calls and "Pause the print first" in texts(face)


def test_text_is_reduced_to_what_the_screen_can_show():
    assert draw.ascii_text("Caf\u00e9 \u2013 \u4e2d") == "Cafe ? ?"


# --- the Klipper side ----------------------------------------------------------
class Error(Exception):
    pass


class FakeConfig:
    error = Error

    def __init__(self, printer, sections=(), **options):
        self.printer, self.sections, self.options = printer, sections, options

    def get_printer(self):
        return self.printer

    def get_name(self):
        return "khaos_screen"

    def has_section(self, name):
        return name in self.sections

    def get_prefix_sections(self, prefix):
        return [s for s in self.sections if s.startswith(prefix)]

    def get(self, name, default=None):
        return self.options.get(name, default)

    def getint(self, name, default, minval=None, maxval=None):
        return int(self.options.get(name, default))

    def getboolean(self, name, default):
        return self.options.get(name, default)

    def getlist(self, name, default):
        value = self.options.get(name)
        return tuple(v.strip() for v in value.split(",")) if value else default

    def getchoice(self, name, choices, default):
        value = self.options.get(name, default)
        if value not in choices:
            raise Error(value)
        return choices[value]


class Reactor:
    NOW, NEVER = 0., 9e15

    def __init__(self):
        self.now, self.timers = 100., []

    def monotonic(self):
        return self.now

    def register_timer(self, callback, when=NEVER):
        self.timers.append([when, callback])
        return self.timers[-1]

    def update_timer(self, timer, when):
        timer[0] = when

    def register_callback(self, callback):
        self.timers.append([self.now, lambda t: callback(t) or self.NEVER])

    def run(self, seconds):
        end = self.now + seconds
        while True:
            timer = min(self.timers, key=lambda t: t[0])
            if timer[0] > end:
                break
            self.now = max(self.now, timer[0])
            timer[0] = self.NEVER
            when = timer[1](self.now)
            if timer[0] == self.NEVER:
                timer[0] = when
        self.now = end


Coord = namedtuple("Coord", "x y z e")


class Thing:
    def __init__(self, **values):
        self.values = values

    def get_status(self, eventtime):
        return self.values


class Heater(Thing):
    max_temp = 300

    def get_temp(self, eventtime):
        return self.values["temp"], self.values["target"]


class Printer:
    def __init__(self, folder):
        self.reactor, self.handlers, self.scripts = Reactor(), {}, []
        gcode = types.SimpleNamespace(
            error=Error, run_script=self.scripts.append,
            ready_gcode_handlers={"LOAD_FILAMENT": None})
        card = Thing(progress=.5, file_position=0)
        card.sdcard_dirname, card.path = str(folder), None
        card.file_path = lambda: card.path
        self.objects = {
            "gcode": gcode, "virtual_sdcard": card,
            "print_stats": Thing(state="standby", filename="", message="",
                                 total_duration=0, print_duration=0,
                                 info={"current_layer": None, "total_layer": None}),
            "gcode_move": Thing(speed_factor=1., extrude_factor=1.,
                                homing_origin=Coord(0, 0, 0, 0),
                                gcode_position=Coord(10, 20, 30, 0)),
            "toolhead": Thing(homed_axes="xyz", axis_minimum=Coord(-5, -5, -2, 0),
                              axis_maximum=Coord(230, 230, 250, 0)),
            "fan": Thing(speed=.5), "bed_mesh": Thing(probed_matrix=[[]]),
            "heaters": types.SimpleNamespace(heaters={
                "extruder": Heater(temp=24., target=0.),
                "heater_bed": Heater(temp=23., target=0.)}),
        }

    def get_reactor(self):
        return self.reactor

    def lookup_object(self, name, default=None):
        return self.objects.get(name, default)

    def load_object(self, config, name):
        return self.objects[name]

    def register_event_handler(self, name, handler):
        self.handlers[name] = handler


@pytest.fixture
def running(tmp_path):
    printer = Printer(tmp_path)
    module = screen.load_config(FakeConfig(printer, moonraker_url="none"))
    printer.handlers["klippy:ready"]()
    printer.reactor.run(5)
    yield printer, module
    printer.handlers["klippy:disconnect"]()


def shown(module):
    real = screen_sim.Screen()
    for data in module.bridge.sent:
        real.feed(data)
    return real


def test_module_draws_after_start(running):
    _, module = running
    real = shown(module)
    assert real.brightness == 0x40
    assert len({p for row in real.pixels for p in row}) > 3
    assert module.faults == 0


def test_knob_turns_become_one_command(running):
    printer, module = running
    module.ui.page = "move"
    module.key("click", 0)
    module.key("down", 0)
    module.key("click", 0)
    for _ in range(3):
        module.key("down", 0)
    printer.reactor.run(3)
    assert len(printer.scripts) == 1 and "G1 X40.00 F6000" in printer.scripts[0]
    assert not module.ui.pending


def test_print_with_3d_view(running, cube):
    printer, module = running
    source = cube[0]
    card, stats = printer.objects["virtual_sdcard"], printer.objects["print_stats"]
    card.path = str(source)
    card.values["file_position"] = source.stat().st_size // 2
    stats.values.update(state="printing", filename="cube.gcode", print_duration=1800)
    printer.reactor.run(2)
    assert module.models.reading
    module.models.process.wait(60)
    printer.reactor.run(5)
    s = module.ui.s
    assert (s.model.count, s.layers) == (100, 100) and 40 < s.layer < 60
    assert 1000 < s.remaining < 2600
    card.path = None
    stats.values.update(state="complete", total_duration=3988)
    printer.reactor.run(5)
    assert s.model and "Finished" in texts(module.ui) and module.faults == 0


def test_a_fault_never_reaches_klipper(running, monkeypatch):
    printer, module = running

    def broken(*args):
        raise RuntimeError("test")
    monkeypatch.setattr(module, "update", broken)
    printer.reactor.run(60)
    assert module.faults == screen.MAX_FAULTS and not module.ready
    module.key("click", 0)


def test_errors_of_commands_are_shown(running):
    printer, module = running

    def refuse(script):
        raise Error("Must home axis first")
    printer.objects["gcode"].run_script = refuse
    module.act("home", None)
    printer.reactor.run(1)
    assert module.ui.note == "Must home axis first" and module.faults == 0


def test_unknown_macro_and_odd_file_name_send_nothing(running):
    printer, module = running
    module.act("purge", None)
    module.act("print", 'a"b.gcode')
    printer.reactor.run(1)
    assert not printer.scripts


@pytest.mark.parametrize("options", [
    {"accent": "#ff0000"}, {"pages": "home, clock"}, {"pages": "home, home"},
    {"preheat": "PLA, 220"}, {"theme": "pink"},
])
def test_wrong_options_are_refused(tmp_path, options):
    with pytest.raises(Error):
        screen.load_config(FakeConfig(Printer(tmp_path), **options))


def test_both_screen_modules_together_are_refused(tmp_path):
    for section in ("e3v3se_display", "e3v3se_display MACRO1"):
        with pytest.raises(Error, match="not both"):
            screen.load_config(FakeConfig(Printer(tmp_path), [section]))


def test_remaining_time():
    assert screen.remaining(0, 0, 3600) == 3600
    assert screen.remaining(0, 0, 0) is None
    assert screen.remaining(.5, 1800, 0) == 1800
    assert screen.remaining(.75, 5400, 3600) == 1800  # slower than promised
    assert screen.remaining(1, 3600, 3600) == 0


def test_spool_description():
    describe = screen.Spools.describe
    assert describe({"id": 3, "filament": {"name": "Velvet", "color_hex": "3F6FD8FF"},
                     "remaining_weight": 412.4}) == {
        "id": 3, "name": "Velvet", "color": "3f6fd8", "grams": 412.4}
    assert describe({"id": 1})["name"] == "Spool"


def test_spools_come_from_moonraker_and_can_be_chosen():
    seen = []

    class Moonraker(http.server.BaseHTTPRequestHandler):
        def reply(self, result):
            data = json.dumps({"result": result}).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            self.reply({"spoolman_connected": True, "spool_id": 2})

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            seen.append((self.path, body))
            self.reply([{"id": n, "filament": {"name": f"Spool {n}"}} for n in (1, 2)])

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Moonraker)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    spools = screen.Spools(f"http://127.0.0.1:{server.server_port}")
    spools.wanted.put(1)
    spools.wanted.put("stop")
    spools.start()
    spools.join(10)
    server.shutdown()
    server.server_close()
    assert not spools.is_alive() and spools.active["name"] == "Spool 2"
    assert ("/server/spoolman/spool_id", {"spool_id": 1}) in seen


@pytest.mark.parametrize("answer", [None, [], {}, "no", {"spoolman_connected": True}])
def test_odd_answers_about_spools_are_harmless(answer):
    spools = screen.Spools("http://127.0.0.1:9")
    spools.ask = lambda path, body=None: answer
    spools.active = {"name": "old"}
    spools.wanted.put("stop")
    spools.run()
    assert spools.active is None and not spools.spools


# --- packaging -----------------------------------------------------------------
PROFILE = ROOT / "klipper/rootfs/usr/share/klipper-haos/profiles/ender3-v3-se"


def test_profile_is_optional_and_lists_the_defaults(tmp_path):
    text = (PROFILE / "screen.cfg").read_text(encoding="utf-8")
    assert "screen.cfg" not in (PROFILE / "printer.cfg").read_text(encoding="utf-8")
    options = dict(line.split(": ", 1) for line in text.splitlines()
                   if ": " in line and not line.startswith("#"))
    for name in ("temperature_bar", "reverse_knob", "model"):
        options[name] = options[name] == "True"
    given = screen.load_config(FakeConfig(Printer(tmp_path), **options))
    plain = screen.load_config(FakeConfig(Printer(tmp_path)))
    assert vars(given.ui.c) == vars(plain.ui.c)
    assert (given.brightness, given.step, given.show_model, given.spools.url) == (
        plain.brightness, plain.step, plain.show_model, plain.spools.url)


def test_module_is_in_the_image():
    text = (ROOT / "klipper" / "Dockerfile").read_text(encoding="utf-8")
    copy = text.index("COPY screen/khaos_screen /opt/klipper/klippy/extras/khaos_screen")
    assert copy < text.index("compileall")
