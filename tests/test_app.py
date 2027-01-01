"""Runs the real app against the demo printer. Video isn't covered here: CI checks it with Docker."""
import gzip
import http.cookiejar
import json
import os
import pathlib
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request as rq

import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Browser:
    def __init__(self, port, **headers):
        self.base, self.headers = f"http://127.0.0.1:{port}", headers
        self.opener = rq.build_opener(rq.HTTPCookieProcessor(http.cookiejar.CookieJar()))

    def __call__(self, path, body=None, raw=False, **headers):
        req = rq.Request(self.base + path, None if body is None else json.dumps(body).encode(),
                         {"Content-Type": "application/json", **self.headers, **headers})
        try:
            with self.opener.open(req, timeout=10) as r:
                data = r.read()
                return r.status, data if raw else json.loads(data or b"null")
        except urllib.error.HTTPError as e:
            data = e.read()
            try:
                return e.code, json.loads(data)
            except ValueError:
                return e.code, data


@pytest.fixture(scope="module")
def ports(tmp_path_factory):
    folder = tmp_path_factory.mktemp("printcam")
    printer, viewers, admin = free_port(), free_port(), free_port()
    (folder / "config.toml").write_text(f"""
[printer]
url = "http://127.0.0.1:{printer}"
[admin]
password = "test-password"
[[camera]]
name = "Front"
url = "rtsp://127.0.0.1:1/none"
[advanced]
bind = "127.0.0.1"
public_port = {viewers}
admin_port = {admin}
data_dir = "{folder}/data"
""")
    env = {**os.environ, "PRINTCAM_CONFIG": str(folder / "config.toml"), "DEMO_START": "60", "PRINTCAM_GO2RTC": "/nonexistent"}
    procs = [subprocess.Popen([sys.executable, str(ROOT / "demo/fake_printer.py"), str(printer)], env=env),
             subprocess.Popen([sys.executable, str(ROOT / "printcam/app.py")], env=env)]
    for port in (printer, viewers, admin):
        for _ in range(100):
            with socket.socket() as s:
                if s.connect_ex(("127.0.0.1", port)) == 0:
                    break
            time.sleep(0.1)
        else:
            pytest.fail(f"port {port} never opened")
    yield viewers, admin
    for p in procs:
        p.terminate()
    assert procs[1].wait(15) == 0, "the app didn't stop cleanly"
    procs[0].wait(15)


@pytest.fixture(scope="module")
def admin(ports):
    b = Browser(ports[1])
    assert b("/api/login", {"password": "test-password"})[0] == 200
    return b


@pytest.fixture(scope="module")
def viewer(ports, admin):
    pin = admin("/api/pins", {"label": "Alice", "length": 6, "expires_in": 3600})[1]["pin"]
    b = Browser(ports[0])
    assert b("/api/login", {"pin": pin})[0] == 200
    assert b("/api/heartbeat", {"cameras": ["cam1"]})[0] == 200
    return b


def test_admin_needs_the_password(ports):
    b = Browser(ports[1])
    assert b"admin sign-in" in b("/", raw=True)[1]
    for path in ("/api/overview", "/api/log", "/api/prints", "/api/inbox", "/api/snapshot/cam1"):
        assert b(path)[0] == 401, path
    assert b("/api/pins", {"label": "x"})[0] == 401
    assert b("/api/login", {"password": "nope"})[0] == 401
    assert b("/api/login", {"password": "test-password"}, Origin="http://evil.example")[0] == 403


def test_viewers_need_a_pin(ports):
    b = Browser(ports[0])
    for path in ("/api/me", "/api/status", "/api/extras", "/api/print", "/api/snapshot/cam1", "/api/ws?src=cam1"):
        assert b(path)[0] in (401, 403), path
    assert b("/api/overview")[0] == 404, "admin pages must not exist on the viewers' port"


def test_status_and_model(viewer):
    assert viewer("/api/me")[1] == {"label": "Alice", "cameras": {"cam1": "Front"}, "hd": [], "model": True}
    for _ in range(40):  # refused for the first few seconds of a print
        if viewer("/api/game", {"playing": False})[0] == 200:
            break
        time.sleep(0.5)
    st = viewer("/api/status")[1]
    assert st["state"] == "printing" and st["file"] == "Twisted Vase_PLA_10m" and st["nozzle"][1] == 215
    for _ in range(40):  # the print is noticed within 10 s, its model a little later
        model = viewer("/api/extras")[1]["model"]
        if model and model["state"] == "ready":
            break
        time.sleep(0.5)
    assert model["state"] == "ready" and model["bed"] == [220, 220]
    code, blob = viewer(f"/api/model/{model['id']}", raw=True)
    assert code == 200 and gzip.decompress(blob)[:4] == b"PCM1"


def test_requests_reach_the_owner(viewer, admin):
    assert viewer("/api/requests", {"title": "A boat", "link": "javascript:alert(1)"})[0] == 400
    assert viewer("/api/requests", {"title": "A boat", "link": "https://example.com/boat"})[0] == 200
    r = admin("/api/inbox")[1]["requests"][0]
    assert (r["title"], r["label"], r["state"]) == ("A boat", "Alice", "new")
    assert admin(f"/api/requests/{r['id']}", {"state": "approved", "reply": "Sure"})[0] == 200
    assert viewer("/api/extras")[1]["requests"][0]["reply"] == "Sure"


def test_cameras_off_switch(viewer, admin):
    admin("/api/access", {"off": True})
    assert viewer("/api/status")[0] == 503 and viewer("/api/snapshot/cam1")[0] == 401
    admin("/api/access", {"off": False})
    assert viewer("/api/status")[0] == 200


def test_maintenance_closes_the_viewer_site(ports, viewer, admin):
    assert viewer("/api/heartbeat", {"cameras": ["cam1"]})[0] == 200
    assert admin("/api/maintenance", {"on": "yes"})[0] == 400
    assert admin("/api/maintenance", {"on": True})[1]["maintenance"] is True
    try:
        for path in ("/", "/public", "/anything"):
            code, body = viewer(path, raw=True)
            assert code == 503 and b"Under maintenance" in body, path
        for path in ("me", "status", "public", "extras", "events", "print", "model/1", "snapshot/cam1", "ws?src=cam1",
                     "hls/playlist.m3u8?src=cam1", "shots/1", "timelapse/1"):
            assert viewer("/api/" + path) == (503, {"error": "maintenance"}), path
        for path in ("heartbeat", "login", "public", "ask", "react", "guess", "game", "requests", "report", "leave"):
            assert viewer("/api/" + path, {"pin": "123456"}) == (503, {"error": "maintenance"}), path
        for name in ("app.css", "maintenance.css", "maintenance.js"):
            assert viewer("/static/" + name, raw=True)[0] == 200, "the notice needs its own files"
        overview = admin("/api/overview")[1]
        assert overview["maintenance"] is True and overview["live"] == []
        assert admin("/api/log")[1]["views"][0]["end_reason"] == "maintenance started"
    finally:
        assert admin("/api/maintenance", {"on": False})[0] == 200
    assert viewer("/api/heartbeat", {"cameras": ["cam1"]})[0] == 200, "they're still signed in"


def test_pausing_an_idle_page_frees_its_spot(viewer, admin):
    assert viewer("/api/heartbeat", {"cameras": ["cam1"]})[0] == 200
    try:
        assert viewer("/api/leave?why=idle", {}, raw=True)[0] == 204
        assert admin("/api/overview")[1]["live"] == []
        assert admin("/api/log")[1]["views"][0]["end_reason"] == "paused, nobody answered"
    finally:
        assert viewer("/api/heartbeat", {"cameras": ["cam1"]})[0] == 200, "they can come back without the PIN"


def test_public_page(ports, admin):
    guest = Browser(ports[0])
    assert guest("/api/public")[1]["on"] is False
    assert guest("/api/public", {})[0] == 403 and guest("/api/ask", {"name": "Zed"})[0] == 403, "off until the owner turns it on"
    assert admin("/api/public", {"spots": 0})[0] == 400
    assert admin("/api/public", {"on": True, "spots": 1})[1] == {"ok": True, "on": True, "spots": 1}
    try:
        assert guest("/api/status")[0] == 401, "a visit has to be started first"
        assert guest("/api/public", {})[0] == 200
        assert b'<body class="guest">' in guest("/public", raw=True)[1] and b'id="login"' in guest("/", raw=True)[1]
        assert 590 < guest("/api/heartbeat", {"cameras": ["cam1"]})[1]["left"] <= 600
        st = guest("/api/status")[1]
        assert st["file"] == "" and st["secret"] is True and st["state"] == "printing"
        extras = guest("/api/extras")[1]
        assert extras["guess"] is None and extras["timelapse"] is None and extras["requests"] == []
        assert "file" not in (extras["model"] or {})
        assert guest("/api/me")[1]["hd"] == []
        for path in ("/api/print", "/api/shots/1", "/api/timelapse/1", "/api/snapshot/cam1"):
            assert guest(path)[0] == 401, path
        for path, body in (("/api/guess", {"name": "x", "guess": "y"}), ("/api/game", {"playing": True}),
                           ("/api/requests", {"title": "x"}), ("/api/report", {"cam": "cam1", "problem": "blurry"})):
            assert guest(path, body)[0] == 401, path
        assert guest("/api/react", {"kind": "fire"})[0] == 200
        assert Browser(ports[0])("/api/public", {})[0] == 429, "one spot, and it's taken"
        assert Browser(ports[0])("/api/login", {"pin": "public"})[0] == 401
        assert all(p["label"] != "Public visitor" for p in admin("/api/overview")[1]["pins"])
        assert admin("/api/pins/0/revoke", {})[0] == 404

        assert guest("/api/ask", {"name": " "})[0] == 400
        assert guest("/api/ask", {"name": "Zed", "contact": "zed@example.com"})[0] == 200
        assert guest("/api/ask", {"name": "Zed"})[0] == 409
        asked = admin("/api/inbox")[1]["asks"][0]
        assert asked["name"] == "Zed" and asked["state"] == "new" and "token_hash" not in asked
        pin = admin(f"/api/ask/{asked['id']}", {"state": "approved", "expires_in": 3600})[1]["pin"]
        assert guest("/api/public")[1]["ask"]["pin"] == pin
        assert Browser(ports[0])("/api/public")[1]["ask"] is None, "only the browser that asked sees the answer"
        friend = Browser(ports[0])
        assert friend("/api/login", {"pin": pin})[0] == 200 and friend("/api/print")[0] == 200

        assert guest("/api/leave", {}, raw=True)[0] == 204
        assert Browser(ports[0])("/api/public", {})[0] == 200 and Browser(ports[0])("/api/public", {})[0] == 200
        fourth = Browser(ports[0])
        assert fourth("/api/public", {}) == (429, {"error": "wait"}) and fourth("/api/public")[1]["wait"] > 4000
    finally:
        assert admin("/api/public", {"on": False, "spots": 5})[0] == 200
    assert guest("/api/status")[0] == 401, "turning it off ends every visit"


def test_progress_bar_place(viewer, admin):
    place = {"x1": 0.3, "y1": 0.5, "x2": 0.29, "y2": 0.2, "w": 0.03}
    assert viewer("/api/status")[1]["gauges"] == {}
    assert admin("/api/gauge/cam1", {"place": place})[0] == 200
    assert viewer("/api/status")[1]["gauges"] == {"cam1": place} == admin("/api/gauges")[1]
    for bad in ({}, {**place, "x1": 1.5}, {**place, "w": 0}, {**place, "y1": 0.2, "x1": 0.29}, {**place, "x1": float("nan")}, "x"):
        assert admin("/api/gauge/cam1", {"place": bad})[0] == 400, bad
    assert admin("/api/gauge/cam9", {"place": place})[0] == 404
    assert viewer("/api/gauge/cam1", {"place": None})[0] == 404, "viewers can't move it"
    assert admin("/api/gauge/cam1", {"place": None})[0] == 200
    assert viewer("/api/status")[1]["gauges"] == {}


def test_revoked_pin_stops_working(ports, admin):
    pin = admin("/api/pins", {"label": "Bob", "length": 8})[1]["pin"]
    b = Browser(ports[0])
    assert b("/api/login", {"pin": pin})[0] == 200
    row = next(p for p in admin("/api/overview")[1]["pins"] if p["label"] == "Bob")
    admin(f"/api/pins/{row['id']}/revoke", {})
    assert b("/api/me")[0] == 401
    assert Browser(ports[0])("/api/login", {"pin": pin})[0] == 401


def test_revoked_pin_can_be_reenabled(ports, admin):
    def row(label):
        return next(p for p in admin("/api/overview")[1]["pins"] if p["label"] == label)

    pin = admin("/api/pins", {"label": "Cara", "length": 6})[1]["pin"]
    old = Browser(ports[0])
    assert old("/api/login", {"pin": pin})[0] == 200
    pid = row("Cara")["id"]
    admin(f"/api/pins/{pid}/revoke", {})
    assert Browser(ports[1])(f"/api/pins/{pid}/enable", {})[0] == 401, "only the admin may do this"
    assert admin(f"/api/pins/{pid}/enable", {})[0] == 200
    assert row("Cara")["state"] == "active"
    assert old("/api/me")[0] == 401, "the session that was cut off stays closed"
    assert Browser(ports[0])("/api/login", {"pin": pin})[0] == 200

    admin(f"/api/pins/{pid}/revoke", {})
    admin(f"/api/pins/{pid}/delete", {})
    assert admin(f"/api/pins/{pid}/enable", {})[0] == 404, "removed is for good"

    admin("/api/pins", {"label": "Dan", "length": 6, "expires_in": 1})
    pid = row("Dan")["id"]
    admin(f"/api/pins/{pid}/revoke", {})
    time.sleep(1.1)
    assert admin(f"/api/pins/{pid}/enable", {})[0] == 400


def test_guessing_pins_gets_locked_out(ports):
    """Each visitor is counted by the address the proxy saw, not one they made up."""
    codes = [Browser(ports[0])("/api/login", {"pin": "000000"}, **{"X-Forwarded-For": f"1.1.1.{i}, 203.0.113.7"})[0] for i in range(6)]
    assert codes == [401] * 5 + [429]
    assert Browser(ports[0])("/api/login", {"pin": "000000"}, **{"X-Forwarded-For": "203.0.113.8"})[0] == 401


def test_guessing_the_admin_password_gets_locked_out(ports):
    # Last on purpose: it locks this computer out of the admin sign-in.
    codes = [Browser(ports[1])("/api/login", {"password": "guess"})[0] for _ in range(6)]
    assert codes[-1] == 429
