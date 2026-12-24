#!/usr/bin/env python3
"""Shrink a G-code file to just the printed lines, for the 3D view.

  gcode_model.py <in.gcode> <out folder>

Runs as its own low-priority process so a 30 MB file can't stall the video.
Writes model.bin.gz (what browsers draw) and offsets.bin (which byte of the
G-code each point came from, used to follow the toolhead).

model.bin: "PCM1", uint32 length of the JSON header, the header, then
  paths:  12 bytes each: layer u16, z u16, kind u8, height u8, width u8, 0, points u32
  points: x i16, y i16
Lengths are in 1/100 mm.
"""
import gzip
import json
import math
import os
import re
import struct
import sys
from array import array

# How far (mm) a simplified line may stray from the real one, and the most points
# allowed at that detail. Big files move down the list so phones can cope. Inner
# walls and infill are most of a file and mostly hidden, so they give way first.
LEVELS = [  # visible lines, hidden lines, most points
    (0.03, 0.03, 600_000),
    (0.05, 0.10, 600_000),
    (0.075, 0.20, 900_000),
    (0.10, 0.30, 1_250_000),
    (0.20, 0.45, math.inf),
]
OTHER, OUTER, INNER, INFILL, SURFACE, SUPPORT = range(6)


def kind_of(name):
    n = name.lower()
    if n in ("custom", "skirt", "brim", "skirt/brim", "prime tower", "wipe tower"):
        return None if n == "custom" else SUPPORT
    if "support" in n:
        return SUPPORT
    if n in ("outer wall", "external perimeter", "overhang wall", "overhang perimeter", "wall-outer"):
        return OUTER
    if n in ("inner wall", "perimeter", "wall-inner"):
        return INNER
    if n in ("top surface", "bottom surface", "top solid infill", "ironing", "skin", "bridge"):
        return SURFACE
    if "infill" in n or "fill" in n or "bridge" in n:
        return INFILL
    return OTHER


def simplify(pts, tol):
    """Drop points the line passes within tol of, in one pass."""
    if len(pts) < 3:
        return pts
    out = [pts[0]]
    ax, ay = pts[0][0], pts[0][1]
    ref = lo = hi = None
    far = 0.0
    prev = pts[0]
    for p in pts[1:]:
        for _ in range(2):
            dx, dy = p[0] - ax, p[1] - ay
            d = math.hypot(dx, dy)
            if d > tol:
                a, half = math.atan2(dy, dx), math.asin(tol / d)
                if ref is None:
                    ref, lo, hi, far = a, -half, half, d
                    break
                rel = (a - ref + math.pi) % (2 * math.pi) - math.pi
                if lo <= rel <= hi and d >= far - tol:
                    lo, hi, far = max(lo, rel - half), min(hi, rel + half), max(far, d)
                    break
            elif ref is None:
                break
            # p doesn't fit: end the line at the previous point and try p from there
            out.append(prev)
            ax, ay, ref = prev[0], prev[1], None
        prev = p
    out.append(pts[-1])
    return out


def arc(x, y, nx, ny, i, j, clockwise):
    cx, cy, r = x + i, y + j, math.hypot(i, j)
    a0, a1 = math.atan2(y - cy, x - cx), math.atan2(ny - cy, nx - cx)
    sweep = (a0 - a1 if clockwise else a1 - a0) % (2 * math.pi) or 2 * math.pi
    n = max(1, math.ceil(sweep / 0.15))
    for k in range(1, n):
        a = a0 + (-sweep if clockwise else sweep) * k / n
        yield cx + r * math.cos(a), cy + r * math.sin(a)
    yield nx, ny


def read_paths(f):
    """Yield (layer, z, kind, height, width, [(x, y, offset), ...])."""
    x = y = z = e = 0.0
    absolute, e_absolute = True, True
    kind, height, width = OTHER, 0.2, 0.45
    layer, marked, layer_z = 0, False, None
    path, key, offset = [], None, 0
    for raw in f:
        offset += len(raw)
        c = raw[:1]
        if c == b";":
            if raw.startswith((b";LAYER_CHANGE", b";LAYER:")):
                if not marked:
                    # Everything before the first layer is the purge line and start-up moves.
                    marked, layer, path, key = True, 0, [], None
                    yield None
                layer += 1
            elif raw.startswith(b";TYPE:"):
                kind = kind_of(raw[6:].decode(errors="replace").strip())
            elif raw.startswith((b";WIDTH:", b";HEIGHT:")):
                try:
                    v = float(raw.split(b":")[1])
                except ValueError:
                    continue
                if raw[1:2] == b"W":
                    width = v
                else:
                    height = v
            continue
        if c not in b"GMgm" or not c:
            continue
        words = raw.split(b";", 1)[0].upper().split()
        if not words:
            continue
        cmd = words[0]
        if cmd in (b"G1", b"G0", b"G2", b"G3"):
            nx, ny, nz, de, i, j = x, y, z, 0.0, 0.0, 0.0
            try:
                for w in words[1:]:
                    k, v = w[:1], w[1:]
                    if k == b"X":
                        nx = float(v) if absolute else x + float(v)
                    elif k == b"Y":
                        ny = float(v) if absolute else y + float(v)
                    elif k == b"Z":
                        nz = float(v) if absolute else z + float(v)
                    elif k == b"E":
                        de = float(v) - e if absolute and e_absolute else float(v)
                    elif k == b"I":
                        i = float(v)
                    elif k == b"J":
                        j = float(v)
            except ValueError:
                continue
            e += de
            if de > 0 and kind is not None and (nx != x or ny != y):
                if not marked and (layer_z is None or nz > layer_z + 0.01):
                    layer, layer_z = layer + 1, nz
                now = (layer, round(nz, 2), kind, height, width)
                if now != key or not path or path[-1][0] != x or path[-1][1] != y:
                    if len(path) > 1:
                        yield (*key, path)
                    path, key = [(x, y, offset)], now
                if cmd in (b"G2", b"G3"):
                    path.extend((px, py, offset) for px, py in arc(x, y, nx, ny, i, j, cmd == b"G2"))
                else:
                    path.append((nx, ny, offset))
            x, y, z = nx, ny, nz
        elif cmd == b"G92":
            for w in words[1:]:
                m = re.fullmatch(rb"([XYZE])([-+.\d]+)", w)
                if m:
                    v = float(m[2])
                    x, y, z, e = (v if m[1] == k else o for k, o in ((b"X", x), (b"Y", y), (b"Z", z), (b"E", e)))
        elif cmd == b"G90":
            absolute = True  # like Klipper, this leaves M82/M83 alone
        elif cmd == b"G91":
            absolute = False  # E moves are relative too, until G90
        elif cmd == b"M82":
            e_absolute = True
        elif cmd == b"M83":
            e_absolute = False
    if len(path) > 1:
        yield (*key, path)


def build(source, visible, hidden):
    table, points, offsets = bytearray(), array("h"), array("I")
    n, layers = 0, 0
    box = [math.inf, math.inf, -math.inf, -math.inf, 0]
    u16 = lambda v: max(0, min(65535, round(v * 100)))
    i16 = lambda v: max(-32768, min(32767, round(v * 100)))
    u8 = lambda v: max(1, min(255, round(v * 100)))
    with open(source, "rb") as f:
        for p in read_paths(f):
            if p is None:
                table, points, offsets, n = bytearray(), array("h"), array("I"), 0
                box = [math.inf, math.inf, -math.inf, -math.inf, 0]
                continue
            layer, z, kind, height, width, raw = p
            pts = simplify(raw, hidden if kind in (INNER, INFILL) else visible)
            table += struct.pack("<HHBBBBI", min(layer, 65535), u16(z), kind, u8(height), u8(width), 0, len(pts))
            for px, py, off in pts:
                points.append(i16(px))
                points.append(i16(py))
                offsets.append(off)
                box = [min(box[0], px), min(box[1], py), max(box[2], px), max(box[3], py), max(box[4], z)]
            n, layers = n + 1, layer
    return n, layers, box, table, points, offsets


def main(source, out):
    for visible, hidden, most in LEVELS:
        n, layers, box, table, points, offsets = build(source, visible, hidden)
        if len(offsets) <= most:
            break
    if not n:
        sys.exit("no printed lines found")
    if sys.byteorder == "big":
        points.byteswap()
        offsets.byteswap()
    head = json.dumps({"paths": n, "points": len(offsets), "layers": layers, "box": [round(v, 2) for v in box]}).encode()
    head += b" " * (-len(head) % 4)
    blob = b"PCM1" + struct.pack("<I", len(head)) + head + bytes(table) + points.tobytes()
    with gzip.open(os.path.join(out, "model.bin.gz"), "wb", compresslevel=6) as f:
        f.write(blob)
    with open(os.path.join(out, "offsets.bin"), "wb") as f:
        f.write(offsets.tobytes())
    print(json.dumps({"paths": n, "points": len(offsets), "layers": layers, "tolerance": [visible, hidden], "bytes": len(blob)}))


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
