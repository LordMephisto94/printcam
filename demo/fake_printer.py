#!/usr/bin/env python3
"""A pretend Klipper printer with two pretend webcams, for the demo and the tests.

It "prints" a twisted vase in ten minutes, pauses to show it off, and starts again.
  :7125  the parts of Moonraker's API that PrintCam uses
  /webcam/?action=stream and /webcam2/?action=stream  moving JPEG pictures
"""
import io
import json
import math
import os
import sys
import threading
import time
from bisect import bisect_right
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote, urlsplit

from PIL import Image, ImageDraw

FILE = "Twisted Vase_PLA_10m.gcode"
BED, LAYERS, HEIGHT, STEPS = 220, 150, 0.4, 96
PRINT_SECONDS = float(os.environ.get("DEMO_SECONDS", 600))
REST_SECONDS = 45


def ring(layer, inset):
    t = layer / LAYERS
    size = 30 + 11 * math.sin(t * 4.2 + 0.4) - inset
    for i in range(STEPS + 1):
        a = 2 * math.pi * i / STEPS
        r = size + 3.2 * math.cos(6 * (a + t * 1.6))
        yield BED / 2 + r * math.cos(a), BED / 2 + r * math.sin(a)


def make_print():
    """The G-code, and for every move: seconds from the start, file position, x, y, z, extruding, layer."""
    out, moves = io.BytesIO(), []
    clock, x, y = 0.0, 0.0, 0.0

    def go(nx, ny, z, layer, plastic):
        nonlocal clock, x, y
        d = math.hypot(nx - x, ny - y)
        out.write(b"G1 X%.3f Y%.3f" % (nx, ny) + (b" E%.5f\n" % (d * 0.04) if plastic else b" F9000\n"))
        clock += d / (90 if plastic else 150)
        x, y = nx, ny
        moves.append((clock, out.tell(), x, y, z, plastic, layer))

    out.write(b"; demo print\nM83\nG90\n")
    for layer in range(1, LAYERS + 1):
        z = layer * HEIGHT
        out.write(b";LAYER_CHANGE\n;Z:%.2f\n;HEIGHT:%.2f\n;WIDTH:0.45\nG1 Z%.2f\n" % (z, HEIGHT, z))
        if layer <= 3:
            out.write(b";TYPE:Bottom surface\n")
            r, row = 26, -26.0
            while row <= r:
                half = math.sqrt(max(0, r * r - row * row))
                ends = (-half, half) if int(row * 2) % 2 else (half, -half)
                go(BED / 2 + ends[0], BED / 2 + row, z, layer, False)
                go(BED / 2 + ends[1], BED / 2 + row, z, layer, True)
                row += 0.9
        for inset, name in ((0.45, b"Inner wall"), (0, b"Outer wall")):
            out.write(b";TYPE:" + name + b"\n")
            for i, (px, py) in enumerate(ring(layer, inset)):
                go(px, py, z, layer, i > 0)
    out.write(b"M84\n")
    return out.getvalue(), moves


GCODE, MOVES = make_print()
TIMES = [m[0] * PRINT_SECONDS / MOVES[-1][0] for m in MOVES]
START = time.time() - float(os.environ.get("DEMO_START", 0))


def now():
    """What the printer is doing this moment."""
    t = (time.time() - START) % (PRINT_SECONDS + REST_SECONDS)
    done = t >= PRINT_SECONDS
    i = len(MOVES) - 1 if done else bisect_right(TIMES, t)
    _, at, x, y, z, plastic, layer = MOVES[i]
    px, py = (MOVES[i - 1][2:4]) if i else (0, 0)
    before = TIMES[i - 1] if i else 0
    f = 1 if done else (t - before) / max(1e-6, TIMES[i] - before)
    return {"t": min(t, PRINT_SECONDS), "done": done, "i": i, "at": at, "x": px + (x - px) * f, "y": py + (y - py) * f,
            "z": z, "plastic": plastic and not done, "layer": layer}


def objects():
    n = now()
    warm = (round(24 + math.sin(time.time()), 1), 0) if n["done"] else (round(215 + math.sin(time.time()) / 2, 1), 215)
    return {
        "print_stats": {"state": "complete" if n["done"] else "printing", "filename": FILE, "total_duration": n["t"],
                        "print_duration": n["t"], "info": {"current_layer": n["layer"], "total_layer": LAYERS}},
        "virtual_sdcard": {"progress": n["at"] / len(GCODE) if not n["done"] else 1, "file_position": n["at"]},
        "display_status": {"progress": 1 if n["done"] else n["t"] / PRINT_SECONDS},
        "extruder": {"temperature": warm[0], "target": warm[1]},
        "heater_bed": {"temperature": 28 if n["done"] else 60, "target": 0 if n["done"] else 60},
        "motion_report": {"live_position": [n["x"], n["y"], n["z"], 0], "live_velocity": 90,
                          "live_extruder_velocity": 2.5 if n["plastic"] else 0},
        "gcode_move": {"homing_origin": [0, 0, 0, 0]},
        "toolhead": {"axis_maximum": [BED, BED, 250, 0]},
    }


# --------------------------------------------------------------- pictures
W, H = 1280, 720


class Camera:
    """Draws the print as seen from one side. Finished layers are kept, so each frame is quick."""

    def __init__(self, angle, distance):
        self.a, self.d = math.radians(angle), distance
        self.lock, self.base, self.layers = threading.Lock(), None, 0

    def spot(self, x, y, z):
        x, y, z = x - BED / 2, y - BED / 2, z - 26
        side = x * math.cos(self.a) + y * math.sin(self.a)
        deep = -x * math.sin(self.a) + y * math.cos(self.a)
        tilt = math.radians(20)
        depth = self.d + deep * math.cos(tilt) - z * math.sin(tilt)
        up = z * math.cos(tilt) + deep * math.sin(tilt)
        return W / 2 + 1250 * side / depth, H / 2 + 30 - 1250 * up / depth

    def background(self):
        img = Image.new("RGB", (W, H))
        d = ImageDraw.Draw(img)
        for y in range(H):
            d.line([(0, y), (W, y)], fill=(38 + y // 22, 42 + y // 24, 52 + y // 20))
        corners = [(-8, -8), (BED + 8, -8), (BED + 8, BED + 8), (-8, BED + 8)]
        d.polygon([self.spot(x, y, -3) for x, y in corners], fill=(14, 15, 19))
        d.polygon([self.spot(x, y, 0) for x, y in corners], fill=(33, 35, 42))
        for v in range(0, BED + 1, 20):
            d.line([self.spot(v, 0, 0), self.spot(v, BED, 0)], fill=(48, 51, 61))
            d.line([self.spot(0, v, 0), self.spot(BED, v, 0)], fill=(48, 51, 61))
        return img

    def wall(self, d, layer, upto=STEPS):
        pts, z, parts = list(ring(layer, 0)), layer * HEIGHT, []
        for i in range(min(upto, STEPS)):
            (x0, y0), (x1, y1) = pts[i], pts[i + 1]
            a = math.atan2((y0 + y1) / 2 - BED / 2, (x0 + x1) / 2 - BED / 2)
            size = math.hypot(x0 - BED / 2, y0 - BED / 2)
            deep = -math.cos(a) * math.sin(self.a) + math.sin(a) * math.cos(self.a)
            light = 0.62 + 0.3 * math.cos(a - self.a - 3.9) + 0.03 * (size - 30) * 0.5
            if deep > 0:  # the inside of the far wall
                light *= 0.45
            parts.append((deep, [self.spot(x0, y0, z), self.spot(x1, y1, z)],
                          tuple(int(max(0, min(255, c * max(0.15, light)))) for c in (235, 120, 60))))
        for _, line, colour in sorted(parts, key=lambda p: -p[0]):
            d.line(line, fill=colour, width=4)

    def frame(self, hd=False):
        n = now()
        with self.lock:
            if self.base is None or n["layer"] - 1 < self.layers:
                self.base, self.layers = self.background(), 0
            d = ImageDraw.Draw(self.base)
            whole = LAYERS if n["done"] else n["layer"] - 1
            while self.layers < whole:
                self.layers += 1
                self.wall(d, self.layers)
            img = self.base.copy()
        d = ImageDraw.Draw(img)
        x, y, z = (20, 200, 85) if n["done"] else (n["x"], n["y"], n["z"])
        beam = [self.spot(-25, y + 14, z + 34), self.spot(BED + 25, y + 14, z + 34)]
        d.line(beam, fill=(20, 21, 26), width=30)
        d.line([(p[0], p[1] - 10) for p in beam], fill=(74, 78, 92), width=3)
        tip, top = self.spot(x, y, z), self.spot(x, y, z + 34)
        s = (tip[1] - top[1]) / 34
        d.polygon([(tip[0] - 2, tip[1]), (tip[0] + 2, tip[1]), (tip[0] + 5 * s, tip[1] - 7 * s), (tip[0] - 5 * s, tip[1] - 7 * s)], fill=(205, 165, 90))
        d.rounded_rectangle([tip[0] - 19 * s, top[1] - 26 * s, tip[0] + 19 * s, tip[1] - 7 * s], 6 * s, fill=(28, 30, 37), outline=(74, 78, 92), width=2)
        d.ellipse([tip[0] - 11 * s, top[1] - 9 * s, tip[0] + 11 * s, top[1] + 13 * s], fill=(16, 17, 21), outline=(62, 66, 78), width=2)
        d.text((18, 16), "Demo camera  " + time.strftime("%H:%M:%S"), fill=(235, 235, 240), font_size=22)
        if hd:
            img = img.resize((1920, 1080))
        out = io.BytesIO()
        img.save(out, "JPEG", quality=85)
        return out.getvalue()


CAMERAS = {"/webcam/": Camera(12, 330), "/webcam2/": Camera(68, 300)}


class Handler(BaseHTTPRequestHandler):
    def reply(self, body, kind="application/json", code=200):
        self.send_response(code)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def stream(self, camera, hd=False):
        self.send_response(200)
        self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
        self.end_headers()
        try:
            while True:
                began, jpg = time.time(), camera.frame(hd)
                self.wfile.write(b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: %d\r\n\r\n" % len(jpg) + jpg + b"\r\n")
                time.sleep(max(0, 0.1 - (time.time() - began)))
        except OSError:
            pass

    def do_GET(self):
        path = unquote(urlsplit(self.path).path)
        if path in CAMERAS:
            return self.stream(CAMERAS[path], "hd=1" in self.path)
        if path == "/printer/objects/query":
            want = [p.split("=")[0] for p in urlsplit(self.path).query.split("&")]
            data = objects()
            return self.reply(json.dumps({"result": {"status": {k: data[k] for k in want if k in data}}}).encode())
        if path == "/server/webcams/list":
            port = self.server.server_port
            return self.reply(json.dumps({"result": {"webcams": [
                {"name": "Front", "enabled": True, "service": "mjpegstreamer", "stream_url": f"http://{self.headers['Host'].split(':')[0]}:{port}/webcam/?action=stream"},
                {"name": "Side", "enabled": True, "service": "mjpegstreamer", "stream_url": f"http://{self.headers['Host'].split(':')[0]}:{port}/webcam2/?action=stream"},
            ]}}).encode())
        if path == f"/server/files/gcodes/{FILE}":
            return self.reply(GCODE, "text/plain")
        self.reply(b'{"error": "not found"}', code=404)

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 7125
    ThreadingHTTPServer(("0.0.0.0", port), Handler).serve_forever()
