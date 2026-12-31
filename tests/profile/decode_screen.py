"""Draw the screen commands of a parsedump.py listing (see check-screen.sh)."""

import ast
import re
import sys

import screen_sim

screen, texts = screen_sim.Screen(), []
with open(sys.argv[1], encoding="utf-8", errors="replace") as f:
    for line in f:
        for text in re.findall(r"serial_bridge_send .*?text=(b'(?:[^'\\]|\\.)*'|"
                               r'b"(?:[^"\\]|\\.)*")', line):
            data = ast.literal_eval(text)
            screen.feed(data)
            at = data.find(b"\xaa\x98")
            if at >= 0:
                texts.append(data[at + 13:-4].decode("ascii").strip())

colors = {pixel for row in screen.pixels for pixel in row}
print(f"{screen.frames} commands, {len(colors)} colors, texts: {texts}")
assert screen.brightness == 0x40, "no brightness command"
assert "Ready to print" in texts, "the first page is not complete"
assert "Test part" in texts, "the print file is not offered"
assert screen_sim.TITLE_BAR not in colors
print("Screen check passed")
