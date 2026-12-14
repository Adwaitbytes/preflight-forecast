"""One-off: move every scene's cue times from the Kokoro scratch narration to the Gemini Despina lines.

Each scene gets piecewise-linear anchors (old local time -> new local time) taken from the
two transcriptions' word times; positions, clip starts and clip ends are mapped through them.
"""

import re
import sys
from itertools import pairwise
from pathlib import Path

ANCHORS = {
    "hook": [(0, 0), (4.53, 5.77), (5.68, 7.69), (7.19, 9.30), (8.22, 9.73), (9.43, 11.45), (11.14, 13.63), (11.59, 14.21), (13.0, 15.6)],
    "reveal": [(0, 0), (0.46, 0.43), (1.07, 1.23), (1.9, 1.96), (2.64, 2.65), (3.02, 3.02), (3.84, 4.36), (4.9, 5.64), (5.74, 6.2), (6.22, 6.66), (6.41, 7.06), (6.97, 7.62), (8.6, 9.2)],
    "round": [(0, 0), (0.95, 1.12), (1.7, 1.73), (1.99, 2.08), (3.52, 3.64), (3.92, 4.22), (5.55, 6.22), (6.58, 7.36), (7.22, 8.21), (8.47, 9.61), (9.4, 10.5), (9.71, 10.86), (10.96, 12.3), (11.58, 12.98), (12.95, 14.24), (13.53, 14.78), (15.24, 16.35), (16.4, 17.6), (16.7, 17.92), (17.07, 18.35), (19.04, 20.52), (19.7, 21.37), (21.3, 22.73), (21.83, 23.34), (22.8, 24.27), (23.78, 25.74), (24.8, 26.8)],
    "score": [(0, 0), (1.69, 1.8), (2.28, 2.4), (3.44, 3.43), (4.47, 4.94), (5.77, 5.91), (6.64, 7.05), (7.12, 7.62), (8.6, 9.2)],
    "backtest": [(0, 0), (1.24, 1.47), (1.7, 2.04), (2.72, 3.2), (3.35, 3.92), (4.56, 5.0), (5.36, 6.22), (6.12, 7.06), (7.3, 8.2), (7.44, 8.37), (9.9, 11.32), (10.62, 12.24), (11.66, 13.55), (13.19, 15.04), (14.77, 16.43), (16.07, 17.66), (17.54, 19.35), (18.59, 20.6), (19.74, 21.9), (21.2, 23.6)],
    "sim": [(0, 0), (1.25, 1.52), (2.18, 2.65), (3.57, 3.88), (4.24, 4.72), (6.03, 6.33), (7.01, 7.15), (7.3, 8.2), (7.52, 8.45), (8.7, 9.77), (9.82, 11.02), (11.12, 12.49), (11.99, 13.52), (13.2, 15.04), (14.27, 16.35), (15.26, 17.64), (15.85, 18.38), (16.41, 18.84), (17.1, 19.7), (19.14, 21.9), (20.37, 23.55), (20.62, 23.84), (21.23, 24.45), (22.8, 26.0)],
    "localnet": [(0, 0), (2.44, 2.95), (2.77, 3.35), (4.06, 4.65), (4.41, 5.09), (5.72, 6.41), (10.0, 11.0)],
    "market": [(0, 0), (0.61, 0.73), (1.67, 2.05), (2.86, 3.27), (3.46, 4.23), (4.09, 5.03), (5.22, 5.99), (5.79, 6.31), (6.37, 7.83), (7.5, 8.9), (8.27, 9.7), (9.19, 10.58), (10.71, 12.3), (11.78, 13.45), (12.7, 14.54), (14.1, 16.35), (15.0, 16.95), (15.84, 18.31), (17.75, 20.07), (19.06, 21.28), (20.2, 22.5), (20.29, 22.69), (21.53, 23.98), (23.16, 25.84), (24.04, 26.8), (25.25, 27.57), (26.71, 29.7), (27.79, 31.17), (29.0, 32.5)],
    "end": [(0, 0), (0.66, 0.6), (1.36, 1.41), (2.1, 2.26), (3.11, 3.92), (7.5, 8.0)],
}


def mapper(anchors):
    def t(x: float) -> float:
        if x <= anchors[0][0]:
            return x
        for (a0, b0), (a1, b1) in pairwise(anchors):
            if x <= a1:
                return round(b0 + (x - a0) * (b1 - b0) / (a1 - a0), 2)
        a, b = anchors[-1]
        return round(b + (x - a), 2)
    return t


def fmt(x: float) -> str:
    return f"{x:.2f}".rstrip("0").rstrip(".") if x != int(x) else f"{int(x)}.0" if False else (f"{x:.2f}".rstrip("0").rstrip("."))


def retime(path: Path, t) -> None:
    s = path.read_text()
    head, script = s.split("<script>", 1)

    def clip(m: re.Match) -> str:
        start, dur = float(m.group(1)), float(m.group(2))
        ns = t(start)
        return f'data-start="{fmt(ns)}" data-duration="{fmt(round(t(start + dur) - ns, 2))}"'

    head = re.sub(r'data-start="([\d.]+)" data-duration="([\d.]+)"', clip, head)
    total = ANCHORS[path.stem][-1][1]
    head = re.sub(r'(<div id="root"[^>]*data-duration=")([\d.]+)(")', lambda m: f"{m.group(1)}{fmt(total)}{m.group(3)}", head)

    out = []
    for line in script.split("\n"):
        if ("tl." in line or "zero(" in line) and "const " not in line:
            line = re.sub(r", (\d+(?:\.\d+)?)\);(\s*)$", lambda m: f", {fmt(t(float(m.group(1))))});{m.group(2)}", line)
        m = re.match(r'(\s*row\("[^"]+", )([\d.]+), ([\d.]+)\);', line)
        if m:
            line = f"{m.group(1)}{fmt(t(float(m.group(2))))}, {fmt(t(float(m.group(3))))});"
        out.append(line)
    path.write_text(head + "<script>" + "\n".join(out))


if __name__ == "__main__":
    root = Path(sys.argv[1])
    for name, anchors in ANCHORS.items():
        retime(root / "compositions" / f"{name}.html", mapper(anchors))
        print("retimed", name)
