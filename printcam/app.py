#!/usr/bin/env python3
"""PrintCam: watch your Klipper 3D printer live, and share it with a PIN.

Two web pages on two ports:
  viewers (8090): friends sign in with a PIN you made.
  admin   (8091): yours. Needs the admin password, and a home-network address.

go2rtc fetches the camera video and listens on this machine only. This app is
the only way in, and every stream request needs a live, unrevoked session.
"""
import asyncio
import gzip
import hashlib
import ipaddress
import json
import logging
import os
import re
import secrets
import shutil
import signal
import sqlite3
import struct
import sys
import time
import unicodedata
from array import array
from bisect import bisect_right
from urllib.parse import quote, urlsplit

from aiohttp import ClientConnectionResetError, ClientError, ClientSession, ClientTimeout, WSMsgType, web
from yarl import URL

import autofocus as camera_focus
import relay
from config import ConfigError, in_networks, load, password_matches

try:
    CONF = load()
except ConfigError as e:
    sys.exit(f"PrintCam can't start. {e}")
STATIC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
DATA = CONF["data_dir"]
CAMERAS = {cam: c["name"] for cam, c in CONF["cameras"].items()}  # {"cam1": "Front", "cam2": "Side"}
HD = {cam: f"{cam}_hd" for cam, c in CONF["cameras"].items() if c["hd"]}  # cameras with a sharper stream to watch
GO2RTC = f"http://127.0.0.1:{CONF['go2rtc_port']}"
PRINTER = CONF["printer_url"]
PRINTER_HEADERS = {"X-Api-Key": CONF["printer_key"]} if CONF["printer_key"] else {}
SESSION_HOURS = CONF["session_hours"]
COOKIE = "pc_session"
ASK_COOKIE = "pc_ask"
ADMIN_COOKIE = "pc_admin"  # browsers share cookies between ports, so the names must differ
ADMIN_DAYS = 30

HEARTBEAT_STALE = 35      # seconds without a heartbeat before a view ends
LOCK_FAILS, LOCK_WINDOW = 5, 15 * 60
GLOBAL_FAILS, GLOBAL_WINDOW = 40, 10 * 60
LOG_RETENTION_DAYS = 90

# The public page: no PIN, a short visit, then a wait.
PUBLIC_PIN = 0            # the row in pins that every public visit belongs to
GUEST_SECONDS = 10 * 60
GUEST_WAIT = 60 * 60      # after a visit, before the next one
GUESTS_PER_IP = 3         # visits from one address in that time, so a household can share it
GUEST_STREAMS = 4         # open at once per visit: two cameras, and room for a reconnect
ASK_DAYS = 30             # how long a browser remembers its request for access

log = logging.getLogger("printcam")


# --------------------------------------------------------------------- db
def db_connect():
    con = sqlite3.connect(os.path.join(DATA, "printcam.db"), isolation_level=None, check_same_thread=False)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    con.executescript("""
    CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT);
    CREATE TABLE IF NOT EXISTS pins(
        id INTEGER PRIMARY KEY, pin TEXT UNIQUE NOT NULL, label TEXT NOT NULL,
        created_at REAL NOT NULL, expires_at REAL, revoked_at REAL, deleted INTEGER DEFAULT 0);
    CREATE TABLE IF NOT EXISTS sessions(
        token_hash TEXT PRIMARY KEY, pin_id INTEGER NOT NULL, created_at REAL NOT NULL,
        expires_at REAL NOT NULL, ip TEXT, ua TEXT, ended_at REAL, end_reason TEXT);
    CREATE TABLE IF NOT EXISTS views(
        id INTEGER PRIMARY KEY, token_hash TEXT, pin_id INTEGER, label TEXT, ip TEXT,
        device TEXT, started_at REAL NOT NULL, last_seen REAL NOT NULL, ended_at REAL,
        bytes INTEGER DEFAULT 0, cameras TEXT DEFAULT '', end_reason TEXT);
    CREATE TABLE IF NOT EXISTS events(
        id INTEGER PRIMARY KEY, ts REAL NOT NULL, kind TEXT NOT NULL, ip TEXT, label TEXT, detail TEXT);
    CREATE TABLE IF NOT EXISTS prints(
        id INTEGER PRIMARY KEY, file TEXT NOT NULL, started_at REAL NOT NULL, ended_at REAL, outcome TEXT);
    CREATE TABLE IF NOT EXISTS shots(
        id INTEGER PRIMARY KEY, print_id INTEGER NOT NULL, stage TEXT NOT NULL, cam TEXT NOT NULL,
        ts REAL NOT NULL, progress REAL, file TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS timelapses(
        id INTEGER PRIMARY KEY, print_id INTEGER NOT NULL, cam TEXT NOT NULL, file TEXT NOT NULL,
        frames INTEGER NOT NULL, seconds REAL NOT NULL, bytes INTEGER NOT NULL, created_at REAL NOT NULL,
        UNIQUE(print_id, cam));
    CREATE TABLE IF NOT EXISTS reactions(
        print_id INTEGER NOT NULL, kind TEXT NOT NULL, n INTEGER NOT NULL, PRIMARY KEY(print_id, kind));
    CREATE TABLE IF NOT EXISTS admin_sessions(token_hash TEXT PRIMARY KEY, password TEXT NOT NULL, expires_at REAL NOT NULL);
    CREATE TABLE IF NOT EXISTS model_guesses(
        print_id INTEGER NOT NULL, pin_id INTEGER NOT NULL, name TEXT NOT NULL, guess TEXT NOT NULL,
        created_at REAL NOT NULL, marked INTEGER, PRIMARY KEY(print_id, pin_id));
    CREATE TABLE IF NOT EXISTS answers(print_id INTEGER PRIMARY KEY, extra TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS players(
        pin_id INTEGER PRIMARY KEY, playing INTEGER NOT NULL, changed_at REAL NOT NULL);
    CREATE TABLE IF NOT EXISTS sat_out(
        print_id INTEGER NOT NULL, pin_id INTEGER NOT NULL, PRIMARY KEY(print_id, pin_id));
    CREATE TABLE IF NOT EXISTS requests(
        id INTEGER PRIMARY KEY, pin_id INTEGER NOT NULL, label TEXT NOT NULL, title TEXT NOT NULL,
        link TEXT, note TEXT, state TEXT NOT NULL DEFAULT 'new', reply TEXT, created_at REAL NOT NULL, updated_at REAL);
    CREATE TABLE IF NOT EXISTS reports(
        id INTEGER PRIMARY KEY, cam TEXT NOT NULL, problem TEXT NOT NULL, label TEXT NOT NULL, times INTEGER DEFAULT 1,
        created_at REAL NOT NULL, last_at REAL NOT NULL, action TEXT, resolved_at REAL);
    CREATE TABLE IF NOT EXISTS asks(
        id INTEGER PRIMARY KEY, token_hash TEXT UNIQUE NOT NULL, name TEXT NOT NULL, contact TEXT, message TEXT, ip TEXT,
        state TEXT NOT NULL DEFAULT 'new', pin_id INTEGER, created_at REAL NOT NULL, updated_at REAL);
    CREATE INDEX IF NOT EXISTS views_started ON views(started_at);
    CREATE INDEX IF NOT EXISTS events_ts ON events(ts);
    """)
    # Public visitors share this entry. Its "PIN" has letters in it, so nobody can sign in with it.
    con.execute("INSERT OR IGNORE INTO pins(id,pin,label,created_at) VALUES(?,'public','Public visitor',0)", (PUBLIC_PIN,))
    return con


DB = None


def setting(key, default):
    row = DB.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    return json.loads(row["value"]) if row else default


def set_setting(key, value):
    DB.execute("INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
               (key, json.dumps(value)))


def event(kind, ip=None, label=None, detail=None):
    DB.execute("INSERT INTO events(ts,kind,ip,label,detail) VALUES(?,?,?,?,?)",
               (time.time(), kind, ip, label, detail))


def h(token):
    return hashlib.sha256(token.encode()).hexdigest()


# ------------------------------------------------------------- helpers
def client_ip(request):
    peer = request.remote or ""
    if in_networks(peer, CONF["trusted_proxies"]):
        # The last address is the one the proxy itself saw. Earlier ones can be made up by the visitor.
        seen = request.headers.get("X-Forwarded-For", "").split(",")[-1].strip()
        return seen[:60] or peer
    return peer


def device_of(ua):
    ua = ua or ""
    os_ = next((n for p, n in ((r"iPhone", "iPhone"), (r"iPad", "iPad"), (r"Android", "Android"),
                                (r"Windows", "Windows"), (r"Mac OS X|Macintosh", "Mac"),
                                (r"CrOS", "ChromeOS"), (r"Linux", "Linux")) if re.search(p, ua)), "Unknown")
    br = next((n for p, n in ((r"Edg/", "Edge"), (r"SamsungBrowser", "Samsung Internet"), (r"OPR/", "Opera"),
                               (r"Firefox/|FxiOS", "Firefox"), (r"Chrome/|CriOS", "Chrome"),
                               (r"Safari/", "Safari")) if re.search(p, ua)), "browser")
    return f"{br} on {os_}"


def same_origin(request):
    origin = request.headers.get("Origin")
    if not origin:
        return True
    return urlsplit(origin).netloc == request.host


def pin_state(pin, now=None):
    now = now or time.time()
    if pin["deleted"] or pin["revoked_at"]:
        return "revoked"
    if pin["expires_at"] and pin["expires_at"] <= now:
        return "expired"
    return "active"


# ------------------------------------------------------- live viewers
class Viewer:
    def __init__(self, view_id, token_hash, pin_id, label, ip, device):
        self.view_id, self.token_hash, self.pin_id = view_id, token_hash, pin_id
        self.label, self.ip, self.device = label, ip, device
        self.started = self.last_seen = time.time()
        self.cameras = set()
        self.bytes = 0
        self.flushed = 0
        self.sockets = set()
        self.until = None  # public visits end by themselves


LIVE = {}  # token_hash -> Viewer


def end_view(v, reason):
    LIVE.pop(v.token_hash, None)
    DB.execute("UPDATE views SET ended_at=?, last_seen=?, bytes=?, cameras=?, end_reason=? WHERE id=?",
               (v.last_seen, v.last_seen, v.bytes, ",".join(sorted(v.cameras)), reason, v.view_id))
    for ws in list(v.sockets):
        asyncio.ensure_future(ws.close(code=4001, message=b"session ended"))


def end_session(token_hash, reason):
    DB.execute("UPDATE sessions SET ended_at=?, end_reason=? WHERE token_hash=? AND ended_at IS NULL",
               (time.time(), reason, token_hash))
    v = LIVE.get(token_hash)
    if v:
        end_view(v, reason)


def public_on():
    return bool(setting("public_on", False))


def current_session(request, guest=False):
    """The signed-in viewer. Public visitors only count where the caller asks for guest=True."""
    token = request.cookies.get(COOKIE)
    if not token or len(token) > 100:
        return None
    th = h(token)
    row = DB.execute("""SELECT s.*, p.label, p.expires_at AS pin_expires, p.revoked_at, p.deleted
                        FROM sessions s JOIN pins p ON p.id = s.pin_id
                        WHERE s.token_hash=?""", (th,)).fetchone()
    now = time.time()
    if not row or row["ended_at"] or row["expires_at"] <= now:
        return None
    if row["deleted"] or row["revoked_at"] or (row["pin_expires"] and row["pin_expires"] <= now):
        end_session(th, "PIN no longer valid")
        return None
    if row["pin_id"] == PUBLIC_PIN and not (guest and public_on()):
        return None
    return row


# --------------------------------------------------------- middleware
CSP = ("default-src 'self'; img-src 'self' blob: data:; media-src 'self' blob:; "
       "connect-src 'self' ws: wss:; style-src 'self'; script-src 'self'; "
       "frame-ancestors 'none'; base-uri 'none'; form-action 'self'; object-src 'none'")


@web.middleware
async def headers_mw(request, handler):
    resp = await handler(request)
    if not resp.prepared:
        resp.headers.setdefault("Content-Security-Policy", CSP)
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("Referrer-Policy", "no-referrer")
        resp.headers.setdefault("X-Frame-Options", "DENY")
        resp.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
        if request.path.endswith(".html") or request.path in ("/", ""):
            resp.headers["Cache-Control"] = "no-store"
        elif request.path.startswith("/static/"):
            # Revalidate each load (cheap 304s) so player fixes reach phones at once.
            resp.headers["Cache-Control"] = "no-cache"
    return resp


def admin_session(request):
    token = request.cookies.get(ADMIN_COOKIE)
    if not token or len(token) > 100:
        return None
    # A new password signs every admin browser out.
    return DB.execute("SELECT 1 FROM admin_sessions WHERE token_hash=? AND password=? AND expires_at>?",
                      (h(token), h(CONF["password_hash"]), time.time())).fetchone()


def maintenance():
    return bool(setting("maintenance", False))


@web.middleware
async def maintenance_mw(request, handler):
    """During maintenance viewers get the notice and nothing else. The admin page isn't affected."""
    if not maintenance() or request.path.startswith("/static/"):
        return await handler(request)
    retry = {"Retry-After": "300", "Cache-Control": "no-store"}
    if request.path.startswith("/api/"):
        return web.json_response({"error": "maintenance"}, status=503, headers=retry)
    with open(os.path.join(STATIC, "maintenance.html"), encoding="utf-8") as f:
        return web.Response(text=f.read(), status=503, content_type="text/html", headers=retry)


@web.middleware
async def admin_only_mw(request, handler):
    if not in_networks(request.remote, CONF["admin_networks"]):
        return web.Response(status=403, text="The admin page is only available on the home network.")
    if request.method == "POST" and not same_origin(request):
        return web.json_response({"error": "bad origin"}, status=403)
    if request.path.startswith("/api/") and request.path != "/api/login" and not admin_session(request):
        return web.json_response({"error": "Signed out. Reload the page to sign in."}, status=401)
    return await handler(request)


def page(name, cls=""):
    if cls:
        with open(os.path.join(STATIC, name), encoding="utf-8") as f:
            return web.Response(text=f.read().replace("<body>", f'<body class="{cls}">', 1), content_type="text/html",
                                headers={"Cache-Control": "no-store"})
    return web.FileResponse(os.path.join(STATIC, name), headers={"Cache-Control": "no-store"})


# ------------------------------------------------------- public: pages
async def index(request):
    if current_session(request):
        return page("watch.html")
    return page("login.html", "open" if public_on() else "")


async def public_page(request):
    if current_session(request):
        raise web.HTTPFound("/")
    if current_session(request, guest=True):
        return page("watch.html", "guest")
    return page("public.html")


def network_of(ip):
    """One home: a single IPv4 address, or the /64 that IPv6 homes get."""
    try:
        if ipaddress.ip_address(ip).version == 6:
            return str(ipaddress.ip_network(f"{ip}/64", strict=False))
    except ValueError:
        pass
    return ip


def guest_wait(request):
    """Seconds until this browser, or this home, can start another public visit."""
    now, window = time.time(), GUEST_SECONDS + GUEST_WAIT
    until = [now]
    mine = DB.execute("SELECT created_at FROM sessions WHERE token_hash=? AND pin_id=?",
                      (h(request.cookies.get(COOKIE, "")[:100]), PUBLIC_PIN)).fetchone()
    if mine:
        until.append(mine["created_at"] + window)
    home = network_of(client_ip(request))
    visits = [r["created_at"] for r in DB.execute(
        "SELECT created_at, ip FROM sessions WHERE pin_id=? AND created_at>? ORDER BY created_at", (PUBLIC_PIN, now - window))
        if network_of(r["ip"]) == home]
    if len(visits) >= GUESTS_PER_IP:
        until.append(visits[-GUESTS_PER_IP] + window)
    return round(max(until) - now)


def guests_full():
    return sum(v.pin_id == PUBLIC_PIN for v in LIVE.values()) >= setting("public_spots", 5)


def asked(request):
    return DB.execute("SELECT * FROM asks WHERE token_hash=?", (h(request.cookies.get(ASK_COOKIE, "")[:100]),)).fetchone()


def ask_state(row):
    if not row:
        return None
    if row["state"] != "approved":
        return {"state": row["state"]}
    pin = DB.execute("SELECT * FROM pins WHERE id=?", (row["pin_id"],)).fetchone()
    if not pin or pin_state(pin) != "active":
        return {"state": "ended"}
    return {"state": "approved", "pin": pin["pin"], "expires_at": pin["expires_at"]}


async def public_state(request):
    return web.json_response({
        "on": public_on(), "member": bool(current_session(request)), "watching": bool(current_session(request, guest=True)),
        "minutes": GUEST_SECONDS // 60, "wait": guest_wait(request), "ask": ask_state(asked(request))})


def give_cookie(request, resp, name, token, seconds):
    resp.set_cookie(name, token, max_age=seconds, httponly=True, samesite="Strict", path="/",
                    secure=request.headers.get("X-Forwarded-Proto") == "https")
    return resp


async def public_start(request):
    if not same_origin(request):
        return web.json_response({"error": "That didn't work. Reload the page and try again."}, status=403)
    if current_session(request, guest=True):
        return web.json_response({"ok": True})
    if not public_on():
        return web.json_response({"error": "The public page is closed right now."}, status=403)
    if cameras_off():
        return web.json_response({"error": "The cameras are off right now. Try again later."}, status=503)
    if guest_wait(request) > 0:
        return web.json_response({"error": "wait"}, status=429)
    if guests_full():
        return web.json_response({"error": "All the public viewing spots are taken. Try again in a few minutes."}, status=429)
    now, token = time.time(), secrets.token_urlsafe(32)
    DB.execute("INSERT INTO sessions(token_hash,pin_id,created_at,expires_at,ip,ua) VALUES(?,?,?,?,?,?)",
               (h(token), PUBLIC_PIN, now, now + GUEST_SECONDS, client_ip(request), request.headers.get("User-Agent", "")[:400]))
    # The cookie outlives the visit, so this browser's wait can be told apart from a neighbour's.
    return give_cookie(request, web.json_response({"ok": True}), COOKIE, token, GUEST_SECONDS + GUEST_WAIT)


async def ask_access(request):
    """Someone on the public page would like a PIN. The answer shows up in the same browser."""
    if not same_origin(request) or not public_on():
        return web.json_response({"error": "Requests are closed right now."}, status=403)
    try:
        body = await request.json()
    except Exception:
        body = None
    if not isinstance(body, dict):
        raise web.HTTPBadRequest()
    name, contact, message = clean(body.get("name"), 60), clean(body.get("contact"), 120), clean(body.get("message"), 300)
    if not name:
        return web.json_response({"error": "Add your name, so the owner knows who's asking."}, status=400)
    before = asked(request)
    if before and before["state"] in ("new", "declined"):
        return web.json_response({"error": "You've already asked."}, status=409)
    if DB.execute("SELECT COUNT(*) FROM asks WHERE state='new'").fetchone()[0] >= 50:
        return web.json_response({"error": "There are too many requests waiting right now. Try again another day."}, status=429)
    if too_fast("ask", network_of(client_ip(request)), 3, 86400):
        return web.json_response({"error": "That's a lot of requests for one day. Try again tomorrow."}, status=429)
    token = secrets.token_urlsafe(32)
    DB.execute("INSERT INTO asks(token_hash,name,contact,message,ip,created_at) VALUES(?,?,?,?,?,?)",
               (h(token), name, contact or None, message or None, client_ip(request), time.time()))
    event("access_asked", client_ip(request), name)
    if not too_fast("ask alert", "everyone", 6, 3600):
        notify(request.app, "Access request", "Someone on the public page asked for a PIN. Open PrintCam admin to answer.")
    return give_cookie(request, web.json_response({"ask": {"state": "new"}}), ASK_COOKIE, token, ASK_DAYS * 86400)


class Limiter:
    """Slows down guessing: a few tries per address, and a cap for everyone together."""

    def __init__(self):
        self.fails, self.everyone = {}, []

    def refusal(self, ip):
        now = time.time()
        recent = [t for t in self.fails.get(ip, []) if t > now - LOCK_WINDOW]
        self.fails[ip] = recent
        self.everyone = [t for t in self.everyone if t > now - GLOBAL_WINDOW]
        if len(recent) >= LOCK_FAILS:
            return web.json_response({"error": "locked", "retry_after": int(recent[0] + LOCK_WINDOW - now)}, status=429)
        if len(self.everyone) >= GLOBAL_FAILS:
            return web.json_response({"error": "busy"}, status=429)
        if not recent:
            del self.fails[ip]
        return None

    def failed(self, ip):
        now = time.time()
        self.fails.setdefault(ip, []).append(now)
        self.everyone.append(now)
        return len(self.fails[ip])

    def passed(self, ip):
        self.fails.pop(ip, None)


PIN_LIMIT, ADMIN_LIMIT = Limiter(), Limiter()


async def admin_login(request):
    refused = ADMIN_LIMIT.refusal(request.remote)
    if refused:
        return refused
    n = ADMIN_LIMIT.failed(request.remote)  # counted first, so parallel tries can't slip through
    try:
        password = str((await request.json())["password"])[:200]
    except Exception:
        password = ""
    if not await asyncio.to_thread(password_matches, password, CONF["password_hash"]):
        event("admin_login_failed", request.remote, None, f"attempt {n} of {LOCK_FAILS}")
        await asyncio.sleep(0.8)
        return web.json_response({"error": "wrong_password"}, status=401)
    ADMIN_LIMIT.passed(request.remote)
    token = secrets.token_urlsafe(32)
    DB.execute("INSERT INTO admin_sessions(token_hash,password,expires_at) VALUES(?,?,?)",
               (h(token), h(CONF["password_hash"]), time.time() + ADMIN_DAYS * 86400))
    event("admin_login", request.remote, None, device_of(request.headers.get("User-Agent")))
    resp = web.json_response({"ok": True})
    resp.set_cookie(ADMIN_COOKIE, token, max_age=ADMIN_DAYS * 86400, httponly=True, samesite="Strict", path="/",
                    secure=request.headers.get("X-Forwarded-Proto") == "https")
    return resp


async def admin_logout(request):
    DB.execute("DELETE FROM admin_sessions WHERE token_hash=?", (h(request.cookies.get(ADMIN_COOKIE, "")),))
    resp = web.json_response({"ok": True})
    resp.del_cookie(ADMIN_COOKIE, path="/")
    return resp


async def login(request):
    if not same_origin(request):
        return web.json_response({"error": "bad_origin"}, status=403)
    ip = client_ip(request)
    now = time.time()
    refused = PIN_LIMIT.refusal(ip)
    if refused:
        return refused
    try:
        body = await request.json()
        pin = str(body.get("pin", "")).strip()
    except Exception:
        pin = ""

    row = None
    if re.fullmatch(r"\d{6,8}", pin):
        row = DB.execute("SELECT * FROM pins WHERE pin=? AND deleted=0", (pin,)).fetchone()
    state = pin_state(row, now) if row else "invalid"
    if state != "active":
        n = PIN_LIMIT.failed(ip)
        kind = "login_expired" if state == "expired" else "login_failed"
        event(kind, ip, row["label"] if row else None,
              f"attempt {n} of {LOCK_FAILS}" if state != "expired" else None)
        if n >= LOCK_FAILS:
            event("ip_locked", ip, None, f"{LOCK_FAILS} wrong PINs, locked for {LOCK_WINDOW // 60} minutes")
        await asyncio.sleep(0.8)
        return web.json_response({"error": "expired" if state == "expired" else "wrong_pin"}, status=401)

    PIN_LIMIT.passed(ip)
    token = secrets.token_urlsafe(32)
    expires = now + SESSION_HOURS * 3600
    if row["expires_at"]:
        expires = min(expires, row["expires_at"])
    ua = request.headers.get("User-Agent", "")[:400]
    DB.execute("INSERT INTO sessions(token_hash,pin_id,created_at,expires_at,ip,ua) VALUES(?,?,?,?,?,?)",
               (h(token), row["id"], now, expires, ip, ua))
    event("login_ok", ip, row["label"], device_of(ua))
    resp = web.json_response({"ok": True})
    secure = request.headers.get("X-Forwarded-Proto") == "https"
    resp.set_cookie(COOKIE, token, max_age=int(expires - now), httponly=True, secure=secure,
                    samesite="Strict", path="/")
    return resp


async def logout(request):
    s = current_session(request)
    if s:
        end_session(s["token_hash"], "left")
    resp = web.json_response({"ok": True})
    resp.del_cookie(COOKIE, path="/")
    return resp


async def me(request):
    s = current_session(request, guest=True)
    if not s:
        return web.json_response({"error": "signed_out"}, status=401)
    return web.json_response({"label": s["label"], "cameras": CAMERAS, "hd": [] if s["pin_id"] == PUBLIC_PIN else list(HD), "model": CONF["model_3d"]})


async def heartbeat(request):
    """Every 10 s from the watch page. Registers the viewer, enforces the limit."""
    if not same_origin(request):
        return web.json_response({"error": "bad_origin"}, status=403)
    s = current_session(request, guest=True)
    if not s:
        return web.json_response({"error": "signed_out"}, status=401)
    guest = s["pin_id"] == PUBLIC_PIN
    try:
        body = await request.json()
    except Exception:
        body = {}
    if cameras_off():
        # Session stays valid: the page waits and resumes when the owner turns them back on.
        return web.json_response({"error": "off"}, status=503)
    cams = {c for c in body.get("cameras", []) if c in CAMERAS}
    th = s["token_hash"]
    v = LIVE.get(th)
    if not v:
        # Public visitors have their own spots, so they never take a friend's.
        if guest and guests_full():
            return web.json_response({"error": "full", "limit": setting("public_spots", 5)}, status=429)
        limit = setting("max_viewers", 4)
        if not guest and sum(v.pin_id != PUBLIC_PIN for v in LIVE.values()) >= limit:
            event("viewer_limit", client_ip(request), s["label"], f"{limit} of {limit} spots in use")
            return web.json_response({"error": "full", "limit": limit}, status=429)
        ip, ua = client_ip(request), request.headers.get("User-Agent", "")
        now = time.time()
        cur = DB.execute("INSERT INTO views(token_hash,pin_id,label,ip,device,started_at,last_seen) "
                         "VALUES(?,?,?,?,?,?,?)", (th, s["pin_id"], s["label"], ip, device_of(ua), now, now))
        v = LIVE[th] = Viewer(cur.lastrowid, th, s["pin_id"], s["label"], ip, device_of(ua))
        v.until = s["expires_at"] if guest else None
    v.last_seen = time.time()
    v.cameras |= cams
    pb = body.get("playback")
    if isinstance(pb, dict) and pb:
        parts = []
        for cam, st in list(pb.items())[:8]:
            if cam in CAMERAS and isinstance(st, dict):
                parts.append(f"{CAMERAS[cam]} {'HD' if st.get('hd') else 'SD'} {st.get('state')} fps={st.get('fps')} behind={st.get('behind')}s "
                             f"dropped+{st.get('new_dropped')} stalls+{st.get('new_stalls')} reconnects+{st.get('new_reconnects')} "
                             f"FREEZES+{st.get('new_freezes')} backwards+{st.get('new_backwards')} apart={st.get('apart')}ms")
        if parts:
            log.info("playback %s (%s): %s", v.label, v.device, " | ".join(parts))
    return web.json_response({"ok": True, "viewers": len(LIVE), "left": round(v.until - time.time()) if v.until else None})


async def leave(request):
    """sendBeacon on page close, so the log shows when they really left."""
    s = current_session(request, guest=True)
    if s and s["token_hash"] in LIVE:
        end_view(LIVE[s["token_hash"]], "paused, nobody answered" if request.query.get("why") == "idle" else "closed the page")
    return web.Response(status=204)


def cameras_off():
    return bool(setting("cameras_off", False))


def live_viewer(request):
    if cameras_off():
        return None
    s = current_session(request, guest=True)
    if not s:
        return None
    return LIVE.get(s["token_hash"])


# ----------------------------------------------------- public: streams
async def stream_ws(request):
    src = request.query.get("src", "")
    if src not in CAMERAS or not same_origin(request):
        raise web.HTTPForbidden()
    v = live_viewer(request)
    if not v:
        raise web.HTTPUnauthorized()
    guest = v.pin_id == PUBLIC_PIN
    if guest and len(v.sockets) >= GUEST_STREAMS:
        raise web.HTTPTooManyRequests()
    # No WebSocket ping: on a slow phone the ping queues behind video and the
    # stream gets cut for nothing. The page's 10 s heartbeat detects real
    # departures, and housekeeping closes these sockets when it stops.
    ws = web.WebSocketResponse(heartbeat=None, max_msg_size=4 * 1024 * 1024)
    await ws.prepare(request)
    v.sockets.add(ws)
    v.cameras.add(src)
    opened, start_bytes, who = time.time(), v.bytes, "viewer"
    hd = request.query.get("q") == "hd" and src in HD and not guest
    upstream_url = GO2RTC.replace("http", "ws", 1) + f"/api/ws?src={HD[src] if hd else src}"
    try:
        async with request.app["http"].ws_connect(upstream_url, max_msg_size=0) as up:
            async def down():
                async for msg in up:
                    if msg.type == WSMsgType.BINARY:
                        v.bytes += len(msg.data)
                        await ws.send_bytes(msg.data)
                    elif msg.type == WSMsgType.TEXT:
                        await ws.send_str(msg.data)
                    else:
                        nonlocal who
                        who = "camera relay"
                        break

            async def upward():
                async for msg in ws:
                    if msg.type == WSMsgType.TEXT and len(msg.data) < 4096:
                        await up.send_str(msg.data)
                    elif msg.type in (WSMsgType.CLOSE, WSMsgType.ERROR):
                        break

            tasks = [asyncio.ensure_future(down()), asyncio.ensure_future(upward())]
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for t in tasks:
                t.cancel()
    except Exception as e:
        who = f"error: {e}"
    finally:
        v.sockets.discard(ws)
        await ws.close()
        secs = time.time() - opened
        log.info("stream %s for %s (%s) closed by %s after %.0fs, %.1f MB, ws code %s, exc %s",
                 src + (" HD" if hd else ""), v.label, v.device, who, secs, (v.bytes - start_bytes) / 1e6, ws.close_code, ws.exception())
        # Changing the view or the quality closes a stream normally: that isn't a problem worth listing.
        chosen = who == "viewer" and ws.close_code in (0, 1000, 1005)
        if secs < 120 and not chosen and v.token_hash in LIVE:
            event("stream_drop", v.ip, v.label, f"{CAMERAS[src]}: closed by {who} after {secs:.0f}s (code {ws.close_code})")
    return ws


CLIENT_REPORTS = {}  # token_hash -> count


async def client_log(request):
    """Player errors from viewers' browsers, so problems on their phones show up in the log."""
    if not same_origin(request):
        raise web.HTTPForbidden()
    s = current_session(request, guest=True)
    if not s:
        raise web.HTTPUnauthorized()
    n = CLIENT_REPORTS.get(s["token_hash"], 0)
    if n < (5 if s["pin_id"] == PUBLIC_PIN else 30):
        CLIENT_REPORTS[s["token_hash"]] = n + 1
        try:
            body = await request.json()
        except Exception:
            body = {}
        msg = str(body.get("msg", ""))[:300]
        cam = CAMERAS.get(body.get("cam"), "?")
        event("player_error", client_ip(request), s["label"], f"{cam}: {msg}")
        log.info("player error from %s: %s: %s", s["label"], cam, msg)
    return web.Response(status=204)


HLS_FILES = {"playlist.m3u8", "segment.ts", "init.mp4", "segment.m4s"}


async def stream_hls(request):
    name = request.match_info["name"]
    if name not in HLS_FILES:
        raise web.HTTPNotFound()
    v = live_viewer(request)
    if not v:
        raise web.HTTPUnauthorized()
    sid = request.query.get("id", "")
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", sid):
        raise web.HTTPBadRequest()
    async with request.app["http"].get(f"{GO2RTC}/api/hls/{name}", params={"id": sid}) as up:
        resp = web.StreamResponse(status=up.status, headers={
            "Content-Type": up.headers.get("Content-Type", "application/octet-stream"),
            "Cache-Control": "no-store"})
        await resp.prepare(request)
        async for chunk in up.content.iter_chunked(64 * 1024):
            v.bytes += len(chunk)
            await resp.write(chunk)
        await resp.write_eof()
        return resp


SNAP = {}  # cam -> (ts, bytes)


async def snapshot(request, require_viewer=True):
    cam = request.match_info["cam"]
    if cam not in CAMERAS:
        raise web.HTTPNotFound()
    if require_viewer and (cameras_off() or not current_session(request)):
        raise web.HTTPUnauthorized()
    ts, data = SNAP.get(cam, (0, b""))
    if time.time() - ts > 5:
        try:
            async with request.app["http"].get(f"{GO2RTC}/api/frame.jpeg", params={"src": cam},
                                               timeout=ClientTimeout(total=20)) as r:
                if r.status != 200:
                    raise web.HTTPServiceUnavailable()
                data = await r.read()
                SNAP[cam] = (time.time(), data)
        except (asyncio.TimeoutError, OSError):
            raise web.HTTPServiceUnavailable()
    return web.Response(body=data, content_type="image/jpeg", headers={"Cache-Control": "no-store"})


# ------------------------------------------------------ print status
STATUS = {"ts": 0, "data": None}
QUERY = "print_stats&virtual_sdcard&display_status&extruder&heater_bed"


async def fetch_status(app):
    now = time.time()
    if now - STATUS["ts"] < 2 and STATUS["data"]:
        return STATUS["data"]
    try:
        async with app["http"].get(f"{PRINTER}/printer/objects/query?{QUERY}", headers=PRINTER_HEADERS,
                                   timeout=ClientTimeout(total=5)) as r:
            st = (await r.json())["result"]["status"]
    except Exception as e:
        if STATUS["data"] is None or STATUS["data"]["available"]:  # say it once, not every two seconds
            log.warning("can't read the printer's status from %s: %r", PRINTER, e)
        data = {"available": False}
        STATUS.update(ts=now, data=data)
        return data
    ps, sd = st.get("print_stats", {}), st.get("virtual_sdcard", {})
    progress = st.get("display_status", {}).get("progress") or sd.get("progress") or 0
    dur = ps.get("print_duration") or 0
    eta = dur / progress - dur if ps.get("state") == "printing" and progress > 0.02 and dur > 60 else None
    name = os.path.basename(ps.get("filename") or "")
    name = re.sub(r"\.gcode$", "", name, flags=re.I)
    info = ps.get("info") or {}
    data = {
        "available": True,
        "state": ps.get("state", "standby"),
        "file": name,
        "progress": round(progress, 4),
        "elapsed": round(ps.get("total_duration") or 0),
        "eta": round(eta) if eta else None,
        "layer": info.get("current_layer"),
        "layers": info.get("total_layer"),
        "nozzle": [round(st.get("extruder", {}).get("temperature", 0)), round(st.get("extruder", {}).get("target", 0))],
        "bed": [round(st.get("heater_bed", {}).get("temperature", 0)), round(st.get("heater_bed", {}).get("target", 0))],
    }
    STATUS.update(ts=now, data=data)
    return data


# ---------------------------------------------------- print snapshots
# One picture per camera near the start, halfway, and when the print ends.
# Stills come from the camera's hd_url if it has one, or else the viewers'
# stream. Nothing is captured while the cameras are switched off.
SHOT_DIR = os.path.join(DATA, "shots")
# stage, progress at which to take it, and the point past which it is too late to call it that
SHOT_STAGES = (("start", 0.03, 0.30), ("middle", 0.50, 0.75))
FINISH_DELAY = 20    # let the print head park before the last picture
FINISH_WINDOW = 600  # a print that ended longer ago than this gets no "finished" picture
OUTCOMES = {"complete": "finished", "cancelled": "cancelled", "error": "error"}


async def grab(app, cam):
    for src in (f"{cam}_hd", cam) if CONF["cameras"][cam]["hd"] else (cam,):
        try:
            async with app["http"].get(f"{GO2RTC}/api/frame.jpeg", params={"src": src},
                                       timeout=ClientTimeout(total=30)) as r:
                if r.status == 200:
                    data = await r.read()
                    if data[:2] == b"\xff\xd8":
                        return data
                log.warning("snapshot %s: HTTP %s", src, r.status)
        except (asyncio.TimeoutError, OSError) as e:
            log.warning("snapshot %s: %s", src, e)
    return None


async def capture(app, pid, stage, progress):
    """Take the stage's picture from every camera that doesn't have one yet."""
    if cameras_off():
        return
    have = stage_cams(pid, stage)
    folder = os.path.join(SHOT_DIR, str(pid))
    os.makedirs(folder, exist_ok=True)
    for cam in CAMERAS:
        if cam in have:
            continue
        data = await grab(app, cam)
        if not data:
            continue
        name = f"{stage}-{cam}.jpg"
        with open(os.path.join(folder, name), "wb") as f:
            f.write(data)
        DB.execute("INSERT INTO shots(print_id,stage,cam,ts,progress,file) VALUES(?,?,?,?,?,?)",
                   (pid, stage, cam, time.time(), progress, name))
        log.info("print %s: %s picture from %s at %.0f%%", pid, stage, CAMERAS[cam], progress * 100)


def stage_cams(pid, stage):
    return {r["cam"] for r in DB.execute("SELECT cam FROM shots WHERE print_id=? AND stage=?", (pid, stage))}


async def track_print(app, finish_due):
    st = await fetch_status(app)
    if not st.get("available"):
        return
    now = time.time()
    state, file, progress = st["state"], st["file"], st["progress"]
    started = now - st["elapsed"]
    cur = DB.execute("SELECT * FROM prints WHERE ended_at IS NULL ORDER BY id DESC LIMIT 1").fetchone()

    if state in ("printing", "paused") and file:
        if cur and (cur["file"] != file or abs(cur["started_at"] - started) > 600):
            DB.execute("UPDATE prints SET ended_at=?, outcome='interrupted' WHERE id=?", (now, cur["id"]))
            cur = None
        if not cur:
            pid = DB.execute("INSERT INTO prints(file,started_at) VALUES(?,?)", (file, started)).lastrowid
            log.info("print %s started: %s", pid, file)
        else:
            pid = cur["id"]
        if state == "printing":
            for stage, at, too_late in SHOT_STAGES:
                if at <= progress < too_late and len(stage_cams(pid, stage)) < len(CAMERAS):
                    await capture(app, pid, stage, progress)
        return

    if not cur:
        return
    outcome = OUTCOMES.get(state) if file == cur["file"] else None
    # Klipper's print clock stops when the print ends, so start + duration is the real end time.
    ended = cur["started_at"] + st["elapsed"] if outcome else now
    if outcome and now - ended < FINISH_WINDOW:
        due = finish_due.setdefault(cur["id"], now + FINISH_DELAY)
        if now < due:
            return
        await capture(app, cur["id"], "finish" if outcome == "finished" else "stopped", progress)
    finish_due.pop(cur["id"], None)
    DB.execute("UPDATE prints SET ended_at=?, outcome=? WHERE id=?", (ended, outcome or "ended", cur["id"]))
    log.info("print %s %s: %s", cur["id"], outcome or "ended", cur["file"])


async def print_tracker(app):
    finish_due = {}
    while True:
        await asyncio.sleep(10)
        try:
            await track_print(app, finish_due)
        except Exception:
            log.exception("print tracker")


def latest_print():
    """The print viewers may see pictures of: the one running now, or else the last one."""
    return DB.execute("SELECT * FROM prints WHERE EXISTS (SELECT 1 FROM shots WHERE print_id=prints.id) "
                      "OR ended_at IS NULL ORDER BY started_at DESC LIMIT 1").fetchone()


async def public_print(request):
    s = current_session(request)
    if not s:
        raise web.HTTPUnauthorized()
    if cameras_off():
        return web.json_response({"error": "off"}, status=503)
    secrecy = game_state(s["pin_id"], await fetch_status(request.app))
    p = latest_print()
    if not p:
        return web.json_response({"print": None})
    shots = [{"id": s["id"], "stage": s["stage"], "cam": CAMERAS.get(s["cam"], s["cam"]), "ts": s["ts"],
              "progress": s["progress"]}
             for s in DB.execute("SELECT * FROM shots WHERE print_id=? ORDER BY ts", (p["id"],))]
    secret = p["ended_at"] is None and secrecy["locked"]
    return web.json_response({"print": {"id": p["id"], "file": None if secret else p["file"], "running": p["ended_at"] is None,
                                        "outcome": p["outcome"], "ended_at": p["ended_at"], "shots": shots}})


async def public_shot(request):
    if cameras_off() or not current_session(request):
        raise web.HTTPUnauthorized()
    p = latest_print()
    row = DB.execute("SELECT * FROM shots WHERE id=?", (int(request.match_info["id"]),)).fetchone()
    # Friends only get the current (or last) print's pictures, not the whole archive.
    if not row or not p or row["print_id"] != p["id"]:
        raise web.HTTPNotFound()
    path = os.path.join(SHOT_DIR, str(row["print_id"]), row["file"])
    if not os.path.isfile(path):
        raise web.HTTPNotFound()
    return web.FileResponse(path, headers={"Cache-Control": "private, max-age=3600"})


# --------------------------------------------------------- timelapses
# A still from each camera every TL_STEP seconds while printing, turned into
# an MP4 when the print ends. Very long prints are thinned: past TL_MAX_FRAMES
# every other frame goes and the step doubles, so disk use stays bounded.
TL_DIR = os.path.join(DATA, "timelapse")
TL_STEP = CONF["timelapse_step"]
TL_MAX_FRAMES = 2000
TL_MIN_FRAMES = 40
TL_KEEP = 10                 # prints whose timelapses are kept
TL_MIN_FREE = 800 * 1000**2  # stop collecting when the disk is this full
TL_HOLD = 2                  # seconds the last frame stays on screen
GRAB_FAILS = {}              # cam -> stills missed in a row


def frame_dir(pid, cam):
    return os.path.join(TL_DIR, "frames", str(pid), cam)


def frames_in(folder):
    try:
        return sorted(f for f in os.listdir(folder) if f.endswith(".jpg"))
    except FileNotFoundError:
        return []


def tl_step(folder):
    try:
        return int(open(os.path.join(folder, "step")).read())
    except (FileNotFoundError, ValueError):
        return TL_STEP


async def grab_frame(app, cam):
    try:
        async with app["http"].get(f"{GO2RTC}/api/frame.jpeg", params={"src": cam},
                                   timeout=ClientTimeout(total=15)) as r:
            data = await r.read() if r.status == 200 else b""
    except (asyncio.TimeoutError, OSError, ClientError):
        return None
    return data if data[:2] == b"\xff\xd8" and data.rstrip(b"\0")[-2:] == b"\xff\xd9" else None


async def timelapse_frame(app, pid, cam):
    folder = frame_dir(pid, cam)
    names, step, now = frames_in(folder), tl_step(folder), time.time()
    if names and now - int(names[-1][:-4]) / 1000 < step - 1:
        return
    os.makedirs(folder, exist_ok=True)
    if shutil.disk_usage(folder).free < TL_MIN_FREE:
        log.warning("timelapse: disk nearly full, skipping frames")
        return
    data = await grab_frame(app, cam)
    if not data:
        GRAB_FAILS[cam] = GRAB_FAILS.get(cam, 0) + 1
        if GRAB_FAILS[cam] == 5:
            await add_report(app, cam, "nopicture", "PrintCam (automatic)")
        return
    GRAB_FAILS[cam] = 0
    # The name is the time in ms, so a restart carries on where it left off.
    path = os.path.join(folder, f"{int(now * 1000):015d}.jpg")
    with open(path + ".part", "wb") as f:
        f.write(data)
    os.replace(path + ".part", path)
    if len(names) + 1 >= TL_MAX_FRAMES:
        for n in frames_in(folder)[1::2]:
            os.remove(os.path.join(folder, n))
        with open(os.path.join(folder, "step"), "w") as f:
            f.write(str(step * 2))


async def timelapse_collector(app):
    while True:
        await asyncio.sleep(min(5, TL_STEP))
        try:
            if cameras_off() or not CONF["timelapse"]:
                continue
            st = await fetch_status(app)
            if st.get("state") != "printing":
                continue
            cur = DB.execute("SELECT id, file FROM prints WHERE ended_at IS NULL ORDER BY id DESC LIMIT 1").fetchone()
            if cur and cur["file"] == st["file"]:
                await asyncio.gather(*(timelapse_frame(app, cur["id"], c) for c in CAMERAS))
        except Exception:
            log.exception("timelapse frames")


async def render_timelapse(pid, cam):
    folder, names = frame_dir(pid, cam), frames_in(frame_dir(pid, cam))
    if len(names) < TL_MIN_FRAMES:
        shutil.rmtree(folder, ignore_errors=True)
        return
    # About half a minute of video for most prints, never slower than 10 fps or faster than 30.
    fps = max(10, min(30, round(len(names) / 25)))
    out = os.path.join(TL_DIR, f"{pid}-{cam}.mp4")
    listing = os.path.join(folder, "frames.txt")
    with open(listing, "w") as f:
        f.writelines(f"file '{n}'\nduration {1 / fps:.6f}\n" for n in names)
    proc = await asyncio.create_subprocess_exec(
        "nice", "-n", "19", "ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
        "-f", "concat", "-safe", "0", "-i", listing,
        "-vf", f"scale=1280:720:force_original_aspect_ratio=decrease:in_range=full:out_range=tv,"
               f"pad=1280:720:-1:-1,fps={fps},tpad=stop_mode=clone:stop_duration={TL_HOLD},format=yuv420p",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "24", "-maxrate", "5M", "-bufsize", "10M",
        "-threads", "1", "-an", "-movflags", "+faststart", "-f", "mp4", out + ".part",
        stderr=asyncio.subprocess.PIPE)
    try:
        _, err = await asyncio.wait_for(proc.communicate(), 1800)
    except BaseException:
        if proc.returncode is None:
            proc.kill()
        raise
    if proc.returncode:
        raise RuntimeError(err.decode(errors="replace")[-400:])
    shutil.copyfile(os.path.join(folder, names[-1]), out + ".jpg")
    os.replace(out + ".part", out)
    DB.execute("INSERT OR REPLACE INTO timelapses(print_id,cam,file,frames,seconds,bytes,created_at) VALUES(?,?,?,?,?,?,?)",
               (pid, cam, os.path.basename(out), len(names), len(names) / fps + TL_HOLD, os.path.getsize(out), time.time()))
    shutil.rmtree(folder, ignore_errors=True)
    log.info("print %s: timelapse from %s, %d frames", pid, CAMERAS[cam], len(names))


def drop_timelapses(pid):
    for t in DB.execute("SELECT file FROM timelapses WHERE print_id=?", (pid,)).fetchall():
        for name in (t["file"], t["file"] + ".jpg"):
            try:
                os.remove(os.path.join(TL_DIR, name))
            except FileNotFoundError:
                pass
    DB.execute("DELETE FROM timelapses WHERE print_id=?", (pid,))
    shutil.rmtree(os.path.join(TL_DIR, "frames", str(pid)), ignore_errors=True)


async def timelapse_renderer(app):
    tries = {}
    while True:
        await asyncio.sleep(30)
        root = os.path.join(TL_DIR, "frames")
        for name in (os.listdir(root) if os.path.isdir(root) else []):
            row = DB.execute("SELECT ended_at FROM prints WHERE id=?", (name,)).fetchone()
            if row and row["ended_at"] is None:
                continue
            for cam in CAMERAS:
                key = (name, cam)
                if not row or not os.path.isdir(frame_dir(name, cam)) or tries.get(key, 0) >= 3:
                    continue
                try:
                    await render_timelapse(int(name), cam)
                    tries.pop(key, None)
                except Exception as e:
                    tries[key] = tries.get(key, 0) + 1
                    log.error("timelapse %s %s, try %d: %s", name, cam, tries[key], e)
                    if tries[key] == 3:
                        event("timelapse_failed", None, None, f"{CAMERAS[cam]} camera, print {name}")
            if not any(os.path.isdir(frame_dir(name, c)) for c in CAMERAS):
                shutil.rmtree(os.path.join(root, name), ignore_errors=True)
        old = DB.execute("SELECT DISTINCT print_id FROM timelapses ORDER BY print_id DESC LIMIT -1 OFFSET ?", (TL_KEEP,)).fetchall()
        for r in old:
            drop_timelapses(r["print_id"])


def timelapse_rows(pid):
    return [{"id": t["id"], "cam": CAMERAS.get(t["cam"], t["cam"]), "seconds": t["seconds"], "bytes": t["bytes"]}
            for t in DB.execute("SELECT * FROM timelapses WHERE print_id=? ORDER BY cam", (pid,))]


def newest_timelapse_print():
    r = DB.execute("SELECT MAX(print_id) AS p FROM timelapses").fetchone()
    return r["p"]


def timelapse_file(row, request):
    poster = request.path.endswith("/poster")
    path = os.path.join(TL_DIR, row["file"] + (".jpg" if poster else "")) if row else ""
    if not row or not os.path.isfile(path):
        raise web.HTTPNotFound()
    if poster:
        return web.FileResponse(path, headers={"Cache-Control": "private, max-age=3600", "Content-Type": "image/jpeg"})
    headers = {"Cache-Control": "private, max-age=3600", "Content-Type": "video/mp4"}
    if "download" in request.query:
        name = DB.execute("SELECT file FROM prints WHERE id=?", (row["print_id"],)).fetchone()
        safe = re.sub(r"[^A-Za-z0-9 ._-]+", "_", name["file"] if name else "print")[:80]
        headers["Content-Disposition"] = f'attachment; filename="{safe} - {CAMERAS.get(row["cam"], "camera")}.mp4"'
    return web.FileResponse(path, headers=headers)


async def public_timelapse(request):
    if cameras_off() or not current_session(request):
        raise web.HTTPUnauthorized()
    row = DB.execute("SELECT * FROM timelapses WHERE id=?", (int(request.match_info["id"]),)).fetchone()
    if not row or row["print_id"] != newest_timelapse_print():
        raise web.HTTPNotFound()
    return timelapse_file(row, request)


async def admin_timelapse(request):
    return timelapse_file(DB.execute("SELECT * FROM timelapses WHERE id=?",
                                     (int(request.match_info["id"]),)).fetchone(), request)


# ------------------------------------------------- friends' extras
async def friend(request, viewing=False, guest=False):
    """Session and JSON body for a friend's POST, or the matching HTTP error."""
    if not same_origin(request):
        raise web.HTTPForbidden()
    s = current_session(request, guest=guest)
    if not s:
        raise web.HTTPUnauthorized()
    if cameras_off():
        raise web.HTTPServiceUnavailable()
    if viewing and s["token_hash"] not in LIVE:
        raise web.HTTPConflict()
    try:
        body = await request.json()
    except Exception:
        body = None
    if not isinstance(body, dict):
        raise web.HTTPBadRequest()
    return s, body


def clean(value, limit):
    """One line of visible text, no control characters."""
    return " ".join("".join(c if c.isprintable() else " " for c in str(value or "")).split())[:limit]


RATE = {}  # (what, who) -> [timestamps]


def too_fast(what, who, limit, window):
    now = time.time()
    hits = RATE[(what, who)] = [t for t in RATE.get((what, who), []) if t > now - window]
    if len(hits) >= limit:
        return True
    hits.append(now)
    return False


def open_print():
    return DB.execute("SELECT * FROM prints WHERE ended_at IS NULL ORDER BY id DESC LIMIT 1").fetchone()


# Reactions reach every open page at once over server-sent events.
REACTIONS = ("fire", "love", "wow", "clap", "laugh", "scream")
LISTENERS = {}  # token_hash -> asyncio.Queue


async def live_events(request):
    v = live_viewer(request)
    if not v:
        raise web.HTTPUnauthorized()
    q = asyncio.Queue(maxsize=50)
    old = LISTENERS.get(v.token_hash)
    LISTENERS[v.token_hash] = q  # one stream per viewer; the newest page wins
    if old:
        push(old, None)
    resp = web.StreamResponse(headers={"Content-Type": "text/event-stream", "Cache-Control": "no-store",
                                       "X-Accel-Buffering": "no"})
    try:
        await resp.prepare(request)
        await resp.write(b"retry: 5000\n\n")
        while LIVE.get(v.token_hash) is v:
            try:
                item = await asyncio.wait_for(q.get(), 20)
            except asyncio.TimeoutError:
                await resp.write(b": still here\n\n")
                continue
            if item is None:
                break
            await resp.write(f"data: {json.dumps(item)}\n\n".encode())
    except (ConnectionResetError, ClientConnectionResetError):
        pass
    finally:
        if LISTENERS.get(v.token_hash) is q:
            del LISTENERS[v.token_hash]
    return resp


def push(q, item):
    try:
        q.put_nowait(item)
    except asyncio.QueueFull:
        pass  # a page this far behind can miss a reaction


# ---------------------------------------------------------- 3D model
# The G-code of the running print, shrunk by gcode_model.py to the printed
# lines. Browsers draw it; this side only says which point the nozzle is at.
# One model is kept: the current print's, or the last one's.
MODEL_DIR = os.path.join(DATA, "model")
MODEL_TOOL = os.path.join(os.path.dirname(os.path.abspath(__file__)), "gcode_model.py")
MODEL_MAX = 300 * 1000**2
HEAD_EVERY = 0.25    # Klipper refreshes its live position four times a second
HEAD_BEHIND = 400    # mm of line to look back: Klipper reads a few seconds ahead of the nozzle
MODEL = {"pid": None, "state": None, "tries": 0, "next_try": 0, "track": None, "done": None}


def model_hidden():
    return bool(setting("model_hidden", False))


class Track:
    """Finds where on the printed path the nozzle is."""

    def __init__(self, folder):
        with gzip.open(os.path.join(folder, "model.bin.gz")) as f:
            blob = f.read()
        n = int.from_bytes(blob[4:8], "little")
        head = json.loads(blob[8:8 + n])
        paths, at = head["paths"], 8 + n
        self.count, self.layers = head["points"], head["layers"]
        self.xy = array("h", blob[at + 12 * paths:])
        self.offsets = array("I")
        with open(os.path.join(folder, "offsets.bin"), "rb") as f:
            self.offsets.frombytes(f.read())
        self.ends = bytearray(self.count)  # 1 where a line stops, so there is no segment to the next point
        self.starts = [0] * (self.layers + 2)
        point, seen = 0, 0
        for i in range(paths):
            layer, _, _, _, _, _, size = struct.unpack_from("<HHBBBBI", blob, at + 12 * i)
            while seen < layer:
                seen += 1
                self.starts[seen] = point
            point += size
            self.ends[point - 1] = 1
        self.starts[seen + 1:] = [self.count] * (len(self.starts) - seen - 1)
        self.at = 0.0

    def layer(self):
        return max(1, min(self.layers, bisect_right(self.starts, int(self.at), 1, self.layers + 1) - 1))

    def follow(self, file_position, x, y, printing):
        """Point index (with a fraction) of the nozzle. Only moves on while plastic is coming out."""
        top = min(self.count - 1, bisect_right(self.offsets, file_position))
        if self.at > top:
            self.at = 0.0
        # Further back than this would match the same spot one layer down.
        low, room, xy = top, HEAD_BEHIND * 100, self.xy
        while low > self.at and room > 0:
            low -= 1
            room -= abs(xy[2 * low + 2] - xy[2 * low]) + abs(xy[2 * low + 3] - xy[2 * low + 1])
        self.at = max(self.at, float(low))
        if not printing:
            return self.at
        x, y, ends = x * 100, y * 100, self.ends
        best, found = 60.0, None  # within 0.6 mm
        for k in range(int(self.at), top):
            if ends[k]:
                continue
            ax, ay = xy[2 * k], xy[2 * k + 1]
            dx, dy = xy[2 * k + 2] - ax, xy[2 * k + 3] - ay
            size = dx * dx + dy * dy
            t = max(0.0, min(1.0, ((x - ax) * dx + (y - ay) * dy) / size)) if size else 0.0
            d = ((ax + t * dx - x) ** 2 + (ay + t * dy - y) ** 2) ** 0.5
            if d < best - 2:  # clearly closer; otherwise the earlier line wins
                best, found = d, k + t
        if found is not None:
            self.at = max(self.at, found)
        return self.at


def running_print(st):
    """The database row of the print Klipper reports, once the tracker has made it."""
    if st.get("state") not in ("printing", "paused"):
        return None
    cur = DB.execute("SELECT id, file FROM prints WHERE ended_at IS NULL ORDER BY id DESC LIMIT 1").fetchone()
    return cur if cur and cur["file"] == st["file"] else None


async def build_model(app, pid):
    work = os.path.join(MODEL_DIR, "new")
    shutil.rmtree(work, ignore_errors=True)
    os.makedirs(work)
    source, size = os.path.join(work, "print.gcode"), 0
    try:
        async with app["http"].get(f"{PRINTER}/printer/objects/query?print_stats=filename", headers=PRINTER_HEADERS,
                                   timeout=ClientTimeout(total=5)) as r:
            name = (await r.json())["result"]["status"]["print_stats"]["filename"]
        async with app["http"].get(URL(f"{PRINTER}/server/files/gcodes/{quote(name)}", encoded=True), headers=PRINTER_HEADERS,
                                   timeout=ClientTimeout(total=300, sock_read=30)) as r:
            if r.status != 200:
                raise RuntimeError(f"G-code: HTTP {r.status}")
            with open(source, "wb") as f:
                async for chunk in r.content.iter_chunked(256 * 1024):
                    size += len(chunk)
                    if size > MODEL_MAX or shutil.disk_usage(work).free < TL_MIN_FREE:
                        raise RuntimeError("G-code too big, or the disk is nearly full")
                    f.write(chunk)
        proc = await asyncio.create_subprocess_exec(
            "nice", "-n", "19", sys.executable, "-I", MODEL_TOOL, source, work,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        try:
            out, err = await asyncio.wait_for(proc.communicate(), 600)
        except BaseException:
            proc.kill()
            raise
        if proc.returncode:
            raise RuntimeError(err.decode(errors="replace").strip()[-200:])
        os.remove(source)
        track = await asyncio.to_thread(Track, work)
        with open(os.path.join(work, "pid"), "w") as f:
            f.write(str(pid))
        final = os.path.join(MODEL_DIR, "current")
        shutil.rmtree(final, ignore_errors=True)
        os.replace(work, final)
        log.info("3D model for print %s: %.1f MB of G-code, %s", pid, size / 1e6, out.decode().strip())
        return track
    finally:
        shutil.rmtree(work, ignore_errors=True)


def load_model():
    folder = os.path.join(MODEL_DIR, "current")
    try:
        pid = int(open(os.path.join(folder, "pid")).read())
        MODEL.update(pid=pid, track=Track(folder), state="ready")
    except FileNotFoundError:
        return
    except Exception:
        log.exception("saved 3D model")
        return
    try:
        MODEL["done"] = float(open(os.path.join(folder, "done")).read())
    except (FileNotFoundError, ValueError):
        pass


async def model_keeper(app):
    """Fetches the model when a print starts, and notes how far it got when it ends."""
    if not CONF["model_3d"]:
        return
    await asyncio.to_thread(load_model)
    while True:
        await asyncio.sleep(5)
        try:
            st = await fetch_status(app)
            cur = running_print(st)
            if cur and MODEL["pid"] != cur["id"]:
                MODEL.update(pid=cur["id"], state=None, tries=0, next_try=0, track=None, done=None)
            if cur and MODEL["state"] != "ready" and time.time() >= MODEL["next_try"] and MODEL["tries"] < 5:
                MODEL["state"] = "preparing"
                try:
                    MODEL["track"] = await build_model(app, cur["id"])
                    MODEL["state"] = "ready"
                except (RuntimeError, OSError, ClientError, asyncio.TimeoutError, KeyError, ValueError) as e:
                    MODEL["tries"] += 1
                    MODEL.update(state="failed", next_try=time.time() + 60 * MODEL["tries"])
                    log.warning("3D model for print %s: %r", cur["id"], e)
            if MODEL["state"] == "ready" and MODEL["done"] is None and not cur:
                row = DB.execute("SELECT ended_at, outcome FROM prints WHERE id=?", (MODEL["pid"],)).fetchone()
                if row and row["ended_at"]:
                    t = MODEL["track"]
                    MODEL["done"] = float(t.count - 1) if row["outcome"] == "finished" else t.at
                    with open(os.path.join(MODEL_DIR, "current", "done"), "w") as f:
                        f.write(str(MODEL["done"]))
        except Exception:
            log.exception("3D model")


HEAD_QUERY = "motion_report=live_position,live_velocity,live_extruder_velocity&virtual_sdcard=file_position&gcode_move=homing_origin&print_stats=state"


async def head_follower(app):
    """Sends the nozzle position to everyone watching."""
    fails = looked = 0
    started = time.monotonic()
    while True:
        # Klipper holds each answer until its next refresh, so ask again early enough not to miss one.
        await asyncio.sleep(max(0.03, HEAD_EVERY - 0.05 - (time.monotonic() - started)) if fails < 5 else 5)
        started = time.monotonic()
        t, now = MODEL["track"], time.time()
        if not t or MODEL["done"] is not None:
            continue
        # With nobody watching, a look now and then is enough to know how far a cancelled print got.
        if (not LISTENERS or model_hidden() or cameras_off()) and now - looked < 15:
            continue
        looked = now
        # Asked together, so both answers come with the same refresh.
        status = asyncio.create_task(fetch_status(app))
        try:
            async with app["http"].get(f"{PRINTER}/printer/objects/query?{HEAD_QUERY}", headers=PRINTER_HEADERS,
                                       timeout=ClientTimeout(total=3)) as r:
                st = (await r.json())["result"]["status"]
            if st["print_stats"]["state"] not in ("printing", "paused"):
                continue
            m, origin = st["motion_report"], st["gcode_move"]["homing_origin"]
            x, y, z = (m["live_position"][i] - origin[i] for i in range(3))
            out = m["live_extruder_velocity"] > 0.02 and m["live_velocity"] > 0.5
            u = t.follow(st["virtual_sdcard"]["file_position"], x, y, out)
            item = {"head": [round(x, 2), round(y, 2), round(z, 2), round(u, 2), int(out)], "m": MODEL["pid"]}
            now_printing = await status
            for token, q in () if model_hidden() else list(LISTENERS.items()):
                v = LIVE.get(token)
                if not v or game_state(v.pin_id, now_printing)["locked"]:
                    continue
                if q.qsize() < 5:  # leave room for reactions on a slow phone
                    push(q, item)
            fails = 0
        except (asyncio.TimeoutError, OSError, ClientError, KeyError, TypeError, IndexError, ValueError) as e:
            fails += 1
            if fails == 5:
                log.warning("toolhead position: %r", e)


def model_state(locked):
    if not CONF["model_3d"]:
        return None
    if model_hidden():
        return {"state": "hidden"}
    if locked:
        return {"state": "locked"}
    if not MODEL["state"]:
        return None
    row = DB.execute("SELECT file FROM prints WHERE id=?", (MODEL["pid"],)).fetchone()
    if not row:
        return None
    try:  # changes when the model is rebuilt, so browsers don't reuse an old copy
        built = int(os.path.getmtime(os.path.join(MODEL_DIR, "current", "model.bin.gz")))
    except OSError:
        built = 0
    return {"state": MODEL["state"], "id": MODEL["pid"], "v": built, "file": row["file"], "done": MODEL["done"],
            "bed": CONF["bed"]}


async def public_model(request):
    s = current_session(request, guest=True)
    if not s:
        raise web.HTTPUnauthorized()
    if cameras_off():
        return web.json_response({"error": "off"}, status=503)
    if game_state(s["pin_id"], await fetch_status(request.app))["locked"]:
        raise web.HTTPForbidden()
    path = os.path.join(MODEL_DIR, "current", "model.bin.gz")
    if model_hidden() or MODEL["state"] != "ready" or int(request.match_info["id"]) != MODEL["pid"] or not os.path.isfile(path):
        raise web.HTTPNotFound()
    # The browser unpacks the gzip itself, so nothing between here and there re-packs it.
    return web.FileResponse(path, headers={
        "Content-Type": "application/octet-stream", "Content-Encoding": "gzip", "Cache-Control": "private, max-age=86400"})


async def admin_model(request):
    hidden = bool((await request.json()).get("hidden"))
    if hidden != model_hidden():
        set_setting("model_hidden", hidden)
        event("setting_changed", request.remote, None, f"3D view {'hidden' if hidden else 'shown'}")
    return web.json_response({"ok": True, "model_hidden": hidden})


async def react(request):
    s, body = await friend(request, viewing=True, guest=True)
    kind = body.get("kind")
    if kind not in REACTIONS:
        raise web.HTTPBadRequest()
    if too_fast("react", s["token_hash"], 12, 10):
        return web.json_response({"error": "Slow down a little."}, status=429)
    p = latest_print()
    if p:
        DB.execute("INSERT INTO reactions(print_id,kind,n) VALUES(?,?,1) "
                   "ON CONFLICT(print_id,kind) DO UPDATE SET n=n+1", (p["id"], kind))
    for q in LISTENERS.values():
        push(q, {"react": kind})
    return web.json_response({"ok": True})


# Guess the model: one final guess per PIN, until halfway. Other people's
# guesses stay hidden until then. The earliest right one wins, checked against
# the words in the file name plus any answers the owner added.
# Players don't get the print's name or model until they've guessed or guessing
# has closed. Anyone who saw them without guessing sits that print out.
GUESS_CLOSES = 0.5
CLOSED = set()  # prints seen past halfway, for when Klipper doesn't answer


def game_state(pin_id, st):
    """choice: True, False or None (not asked yet). locked: hide the name and model. wait: in from the next print."""
    if pin_id == PUBLIC_PIN:  # the public page has no game: the name is always hidden there, the model isn't
        return {"choice": False, "starting": False, "print": None, "locked": False, "wait": False}
    row = DB.execute("SELECT playing FROM players WHERE pin_id=?", (pin_id,)).fetchone()
    choice = bool(row["playing"]) if row else None
    p, starting = open_print(), False
    if st.get("available"):
        live = st["state"] in ("printing", "paused")
        if live and (not p or p["file"] != st["file"]):
            p, starting = None, True  # the tracker notes a new print within 10 seconds
        if live and st["progress"] >= GUESS_CLOSES:
            live = False
            if p:
                CLOSED.add(p["id"])
    else:
        live = bool(p) and p["id"] not in CLOSED
    ids = (p["id"], pin_id) if p else (None, None)
    guessed = bool(DB.execute("SELECT 1 FROM model_guesses WHERE print_id=? AND pin_id=?", ids).fetchone())
    seen = bool(DB.execute("SELECT 1 FROM sat_out WHERE print_id=? AND pin_id=?", ids).fetchone())
    return {"choice": choice, "starting": starting, "print": p["id"] if p and live else None,
            "locked": live and choice is not False and not guessed and not seen,
            "wait": live and choice is True and seen and not guessed}


def game_public(g):
    return {k: g[k] for k in ("choice", "locked", "wait")}


async def set_game(request):
    s, body = await friend(request)
    playing = body.get("playing")
    if not isinstance(playing, bool):
        raise web.HTTPBadRequest()
    st = await fetch_status(request.app)
    g = game_state(s["pin_id"], st)
    if playing != g["choice"]:
        if playing is False or g["choice"] is False:
            if g["starting"]:
                return web.json_response({"error": "A print is just starting. Try again in a few seconds."}, status=409)
            if g["print"]:
                DB.execute("INSERT OR IGNORE INTO sat_out(print_id,pin_id) VALUES(?,?)", (g["print"], s["pin_id"]))
        DB.execute("INSERT INTO players(pin_id,playing,changed_at) VALUES(?,?,?) ON CONFLICT(pin_id) DO UPDATE SET "
                   "playing=excluded.playing, changed_at=excluded.changed_at", (s["pin_id"], int(playing), time.time()))
    return web.json_response(game_public(game_state(s["pin_id"], st)))


# Words in file names that say how something is printed, not what it is.
NOISE = set("""
    a an and the with without for of in on to my is it its by or
    pla petg abs asa tpu nylon pc pva hips resin silk matte filament gcode stl obj mf step file model print prints printed printing
    tuned final fixed fix new old test copy version ver rev remix edit easy fast slow draft fine quality strong hollow solid
    support supports supported infill layer layers nozzle plate bed part parts piece pieces set full multi single
    small smaller medium large larger big bigger mini tiny giant scaled scale left right top bottom
    red orange yellow green blue purple violet pink black white grey gray brown gold silver colour color coloured colored
    mm cm hr hrs hour hours min mins ender klipper orca cura prusa bambu slicer
""".split())
GUESS_WORDS = 4  # a guess can't be a list of everything it might be


def words(text):
    """Lower-case words, also split where a file name runs them together (LaptopStand, PLA14h)."""
    text = "".join(c for c in unicodedata.normalize("NFKD", str(text)) if not unicodedata.combining(c))
    out = []
    for run in re.findall(r"[^\W\d_]+", text):
        out += [w.lower() for w in re.findall(r"[A-Z]+(?=[A-Z][a-z])|[A-Z]?[^\WA-Z]+|[A-Z]+", run)]
    return out


def meaning(text):
    return [w for w in words(text) if len(w) > 2 and w not in NOISE]


def same_word(a, b):
    """The same word, give or take a plural or one missing, extra or swapped letter in a longer word."""
    forms = lambda w: {w, *(w[:-n] for n, end in ((1, "s"), (2, "es")) if w.endswith(end) and len(w) - n > 2),
                       *([w[:-3] + "y"] if w.endswith("ies") else [])}
    if forms(a) & forms(b):
        return True
    a, b = sorted((a, b), key=len)
    if len(b) < 6 or a[0] != b[0]:
        return False
    if len(a) == len(b):
        d = [i for i in range(len(a)) if a[i] != b[i]]
        return len(d) == 2 and d[1] == d[0] + 1 and a[d[0]] == b[d[1]] and a[d[1]] == b[d[0]]
    return len(b) == len(a) + 1 and any(b[:i] + b[i + 1:] == a for i in range(len(b)))


def joined(ws):
    return ws + [x + y for x, y in zip(ws, ws[1:])]  # "head phone" and "headphone"


def is_right(text, file, extra):
    """True or False, or None when neither the file name nor the owner says what the print is."""
    said, names = words(text), meaning(file)
    phrases = [p for p in (words(x) for x in (extra or "").split(",")) if p]
    if not names and not phrases:
        return None
    if any(same_word(x, y) for x in joined(meaning(text)) for y in joined(names)):
        return True
    return any(all(any(same_word(x, y) for y in joined(said)) for x in p) or "".join(p) in joined(said) for p in phrases)


def judged(p):
    """This print's guesses in order, each marked. The owner's own mark beats the automatic one."""
    row = DB.execute("SELECT extra FROM answers WHERE print_id=?", (p["id"],)).fetchone()
    out, winner = [], False
    for g in DB.execute("SELECT * FROM model_guesses WHERE print_id=? ORDER BY created_at, rowid", (p["id"],)):
        right = bool(g["marked"]) if g["marked"] is not None else is_right(g["guess"], p["file"], row and row["extra"])
        won = right is True and not winner
        winner = winner or won
        out.append({"pin_id": g["pin_id"], "name": g["name"], "guess": g["guess"], "at": g["created_at"],
                    "right": right, "won": won, "marked": g["marked"] is not None})
    return out


def guess_state(pin_id, status_now):
    p = latest_print()
    if not p:
        return None
    rows = judged(p)
    running = p["ended_at"] is None
    fresh = running and status_now.get("available") and status_now.get("file") == p["file"]
    open_ = bool(fresh and status_now.get("state") in ("printing", "paused") and status_now["progress"] < GUESS_CLOSES)
    mine = next(({"guess": g["guess"], "right": g["right"]} for g in rows if g["pin_id"] == pin_id), None)
    out = {"open": open_, "running": running, "mine": mine, "count": len(rows), "file": None, "board": []}
    if not open_ and (fresh or not running):
        wins = {}
        for past in DB.execute("SELECT * FROM prints WHERE id IN (SELECT print_id FROM model_guesses)").fetchall():
            for g in judged(past):
                wins[g["pin_id"]] = wins.get(g["pin_id"], 0) + g["won"]
        out["file"] = p["file"]
        out["board"] = [{"name": g["name"], "guess": g["guess"], "right": g["right"], "won": g["won"],
                         "me": g["pin_id"] == pin_id, "wins": wins.get(g["pin_id"], 0)} for g in rows]
    return out


async def guess(request):
    s, body = await friend(request)
    name, text = clean(body.get("name"), 20), clean(body.get("guess"), 60)
    if not name:
        return web.json_response({"error": "Add a name for the board."}, status=400)
    if not words(text):
        return web.json_response({"error": "Say what you think it is."}, status=400)
    if len(meaning(text)) > GUESS_WORDS:
        return web.json_response({"error": "Keep it to one thing, in a few words."}, status=400)
    st = await fetch_status(request.app)
    state, game, p = guess_state(s["pin_id"], st), game_state(s["pin_id"], st), open_print()
    if not p or not state or not state["open"]:
        return web.json_response({"error": "Guessing has closed for this print."}, status=409)
    if state["mine"]:
        return web.json_response({"error": "You've already guessed on this print."}, status=409)
    if not game["choice"]:
        return web.json_response({"error": "Turn the guessing game on in Settings first."}, status=409)
    if game["wait"]:
        return web.json_response({"error": "You've already seen this print. You can guess on the next one."}, status=409)
    DB.execute("INSERT INTO model_guesses(print_id,pin_id,name,guess,created_at) VALUES(?,?,?,?,?) "
               "ON CONFLICT(print_id,pin_id) DO NOTHING", (p["id"], s["pin_id"], name, text, time.time()))
    return web.json_response(guess_state(s["pin_id"], st)["mine"])


def admin_guesses():
    p = latest_print()
    if not p:
        return None
    row = DB.execute("SELECT extra FROM answers WHERE print_id=?", (p["id"],)).fetchone()
    return {"print": p["id"], "file": p["file"], "words": list(dict.fromkeys(meaning(p["file"]))),
            "extra": row["extra"] if row else "", "rows": judged(p)}


async def admin_answers(request):
    """Other answers that count for a print, separated by commas."""
    pid = int(request.match_info["id"])
    if not DB.execute("SELECT 1 FROM prints WHERE id=?", (pid,)).fetchone():
        raise web.HTTPNotFound()
    DB.execute("INSERT INTO answers(print_id,extra) VALUES(?,?) ON CONFLICT(print_id) DO UPDATE SET extra=excluded.extra",
               (pid, clean((await request.json()).get("extra"), 200)))
    return web.json_response({"ok": True})


async def admin_mark(request):
    right = (await request.json()).get("right")
    if right not in (True, False, None):
        raise web.HTTPBadRequest()
    n = DB.execute("UPDATE model_guesses SET marked=? WHERE print_id=? AND pin_id=?",
                   (right, int(request.match_info["id"]), int(request.match_info["pin"]))).rowcount
    if not n:
        raise web.HTTPNotFound()
    return web.json_response({"ok": True})


# Print requests
REQUEST_STATES = ("new", "approved", "declined", "printed")
OPEN_REQUESTS = 5  # per PIN


def good_link(link):
    try:
        u = urlsplit(link)
        return u.scheme in ("http", "https") and bool(u.hostname) and not u.username
    except ValueError:
        return False


async def add_request(request):
    s, body = await friend(request)
    title, note = clean(body.get("title"), 80), clean(body.get("note"), 300)
    link = clean(body.get("link"), 500)
    if not title:
        return web.json_response({"error": "Say what you'd like printed."}, status=400)
    if link and not good_link(link):
        return web.json_response({"error": "That link doesn't look right. It should start with https://"}, status=400)
    n = DB.execute("SELECT COUNT(*) FROM requests WHERE pin_id=? AND state='new'", (s["pin_id"],)).fetchone()[0]
    if n >= OPEN_REQUESTS:
        return web.json_response({"error": f"You already have {n} requests waiting for an answer."}, status=429)
    if too_fast("request", s["pin_id"], 10, 86400):
        return web.json_response({"error": "That's a lot of requests for one day. Try again tomorrow."}, status=429)
    DB.execute("INSERT INTO requests(pin_id,label,title,link,note,created_at) VALUES(?,?,?,?,?,?)",
               (s["pin_id"], s["label"], title, link or None, note or None, time.time()))
    event("request_new", client_ip(request), s["label"], title)
    notify(request.app, "New print request", "Someone asked for a print. Open PrintCam admin to answer.")
    return web.json_response({"ok": True})


# Camera problems. A blurry report also refocuses the camera when that is set up.
PROBLEMS = {"blurry": "blurry", "frozen": "stuck or frozen", "nopicture": "showing no picture", "aim": "pointing the wrong way"}
FOCUS_CAMS = {cam: c["url"] for cam, c in CONF["cameras"].items() if c["autofocus"]}
FOCUS_GAP = 300                    # friends can refocus a camera this often
FOCUSED = {}                       # cam -> last autofocus
FOCUS_READY = {}                   # cam -> the camera login is allowed to autofocus


async def focus_checker(app):
    """Autofocus appears by itself once the camera login has the rights for it."""
    while FOCUS_CAMS:
        for cam, url in FOCUS_CAMS.items():
            FOCUS_READY[cam] = await asyncio.to_thread(camera_focus.allowed, url)
        await asyncio.sleep(240)


async def autofocus(app, cam):
    if not FOCUS_READY.get(cam):
        return False
    try:
        ok = await asyncio.to_thread(camera_focus.focus, FOCUS_CAMS[cam])
    except (OSError, ValueError) as e:
        log.warning("autofocus %s: %s", cam, e)
        return False
    if ok:
        FOCUSED[cam] = time.time()
        SNAP.pop(cam, None)
    return ok


async def add_report(app, cam, problem, label, ip=None, action=None):
    now = time.time()
    row = DB.execute("SELECT * FROM reports WHERE cam=? AND problem=? AND resolved_at IS NULL", (cam, problem)).fetchone()
    if row:
        DB.execute("UPDATE reports SET times=times+1, last_at=?, label=?, action=COALESCE(?,action) WHERE id=?",
                   (now, label, action, row["id"]))
    else:
        DB.execute("INSERT INTO reports(cam,problem,label,created_at,last_at,action) VALUES(?,?,?,?,?,?)",
                   (cam, problem, label, now, now, action))
    event("camera_report", ip, label, f"{CAMERAS[cam]} camera is {PROBLEMS[problem]}" + (f"; {action}" if action else ""))
    if not row or now - row["last_at"] > 1800:
        notify(app, f"{CAMERAS[cam]} camera problem", f"The {CAMERAS[cam].lower()} camera is {PROBLEMS[problem]}."
               + (f" {action}." if action else ""), urgent=True)


async def report(request):
    s, body = await friend(request)
    cam, problem = body.get("cam"), body.get("problem")
    if cam not in CAMERAS or problem not in PROBLEMS:
        raise web.HTTPBadRequest()
    if too_fast("report", s["token_hash"], 4, 600):
        return web.json_response({"error": "Thanks, the owner already knows. Give it a few minutes."}, status=429)
    focused, action = False, None
    if problem == "blurry" and FOCUS_READY.get(cam):
        if time.time() - FOCUSED.get(cam, 0) < FOCUS_GAP:
            action = "refocused a few minutes ago"
        else:
            FOCUSED[cam] = time.time()  # claim it before waiting, so two reports refocus once
            focused = await autofocus(request.app, cam)
            action = "refocused automatically" if focused else "autofocus failed"
            if not focused:
                FOCUSED.pop(cam, None)
    await add_report(request.app, cam, problem, s["label"], client_ip(request), action)
    return web.json_response({"ok": True, "focused": focused})


TASKS = set()


def notify(app, title, text, urgent=False):
    """Phone push through ntfy, if ntfy_url is set. Names and PINs are left out on purpose."""
    url = CONF["ntfy_url"]
    if not url:
        return

    async def send():
        try:
            async with app["http"].post(url, data=text.encode(), timeout=ClientTimeout(total=15),
                                        headers={"Title": title, "Priority": "high" if urgent else "default"}) as r:
                if r.status >= 300:
                    log.warning("ntfy: HTTP %s", r.status)
        except (asyncio.TimeoutError, OSError, ClientError) as e:
            log.warning("ntfy: %s", e)
    t = asyncio.ensure_future(send())
    TASKS.add(t)
    t.add_done_callback(TASKS.discard)


async def extras(request):
    """Everything below the video that isn't print status, in one poll."""
    s = current_session(request, guest=True)
    if not s:
        raise web.HTTPUnauthorized()
    if cameras_off():
        return web.json_response({"error": "off"}, status=503)
    st = await fetch_status(request.app)
    game = game_state(s["pin_id"], st)
    if s["pin_id"] == PUBLIC_PIN:
        p, model = latest_print(), model_state(False)
        return web.json_response({
            "reactions": dict(DB.execute("SELECT kind,n FROM reactions WHERE print_id=?", (p["id"],)).fetchall()) if p else {},
            "guess": None, "game": game_public(game), "timelapse": None, "requests": [], "autofocus": [],
            "model": {k: v for k, v in model.items() if k != "file"} if model else None})
    p, tl = latest_print(), newest_timelapse_print()
    tl_print = DB.execute("SELECT file FROM prints WHERE id=?", (tl,)).fetchone() if tl else None
    return web.json_response({
        "reactions": dict(DB.execute("SELECT kind,n FROM reactions WHERE print_id=?", (p["id"],)).fetchall()) if p else {},
        "guess": guess_state(s["pin_id"], st),
        "game": game_public(game),
        "timelapse": {"file": tl_print["file"], "videos": timelapse_rows(tl)} if tl_print else None,
        "requests": [dict(r) for r in DB.execute(
            "SELECT id,title,state,reply,created_at FROM requests WHERE pin_id=? ORDER BY id DESC LIMIT 10", (s["pin_id"],))],
        "autofocus": [c for c in CAMERAS if FOCUS_READY.get(c)],
        "model": model_state(game["locked"]),
    })


# Admin side of the extras
async def admin_inbox(request):
    return web.json_response({
        "reports": [dict(r, cam_name=CAMERAS.get(r["cam"], r["cam"]), text=PROBLEMS.get(r["problem"], r["problem"]))
                    for r in DB.execute("SELECT * FROM reports WHERE resolved_at IS NULL ORDER BY last_at DESC")],
        "requests": [dict(r) for r in DB.execute(
            "SELECT * FROM requests ORDER BY CASE state WHEN 'new' THEN 0 WHEN 'approved' THEN 1 ELSE 2 END, id DESC LIMIT 60")],
        "asks": [dict(r) for r in DB.execute(
            "SELECT a.id,a.name,a.contact,a.message,a.state,a.created_at,p.pin,p.expires_at FROM asks a "
            "LEFT JOIN pins p ON p.id=a.pin_id AND p.deleted=0 AND p.revoked_at IS NULL "
            "ORDER BY a.state='new' DESC, a.id DESC LIMIT 60")],
        "guess": admin_guesses(),
        "cameras": [{"id": c, "name": n, "power": CONF["cameras"][c]["power_url"],
                     "autofocus": bool(FOCUS_READY.get(c))} for c, n in CAMERAS.items()],
        "alerts": bool(CONF["ntfy_url"]),
    })


async def admin_focus(request):
    cam = request.match_info["cam"]
    if cam not in CAMERAS:
        raise web.HTTPNotFound()
    if not FOCUS_READY.get(cam):
        return web.json_response({"error": "This camera can't autofocus, or its login needs Operator rights first."}, status=409)
    if not await autofocus(request.app, cam):
        return web.json_response({"error": "The camera didn't accept the autofocus command."}, status=502)
    event("camera_focus", request.remote, None, f"{CAMERAS[cam]} camera")
    return web.json_response({"ok": True})


async def admin_resolve_report(request):
    DB.execute("UPDATE reports SET resolved_at=? WHERE id=? AND resolved_at IS NULL",
               (time.time(), int(request.match_info["id"])))
    return web.json_response({"ok": True})


async def admin_request(request):
    rid, body = int(request.match_info["id"]), await request.json()
    row = DB.execute("SELECT * FROM requests WHERE id=?", (rid,)).fetchone()
    if not row:
        raise web.HTTPNotFound()
    state = body.get("state")
    if state == "deleted":
        DB.execute("DELETE FROM requests WHERE id=?", (rid,))
    elif state in REQUEST_STATES:
        DB.execute("UPDATE requests SET state=?, reply=COALESCE(?,reply), updated_at=? WHERE id=?",
                   (state, clean(body.get("reply"), 200) or None, time.time(), rid))
    else:
        raise web.HTTPBadRequest()
    event("request_answered", request.remote, row["label"], f"{row['title']}: {state}")
    return web.json_response({"ok": True})


async def status(request):
    s = current_session(request, guest=True)
    if not s:
        raise web.HTTPUnauthorized()
    if cameras_off():
        return web.json_response({"error": "off"}, status=503)
    st = dict(await fetch_status(request.app), gauges=setting("gauges", {}))
    if game_state(s["pin_id"], st)["locked"]:
        st.update(file="", layer=None, layers=None, secret=True)
        return web.json_response(st)
    t = MODEL["track"]
    if not st.get("layer") and t and MODEL["done"] is None and t.at and running_print(st):
        st.update(layer=t.layer(), layers=t.layers)  # the slicer doesn't tell Klipper, the model knows
    if s["pin_id"] == PUBLIC_PIN:
        st.update(secret=bool(st.get("file")), file="")
    return web.json_response(st)


# ------------------------------------------------------------- admin
def pin_rows():
    now = time.time()
    rows = DB.execute("""
        SELECT p.*,
          (SELECT COUNT(*) FROM views v WHERE v.pin_id=p.id) AS view_count,
          (SELECT COALESCE(SUM(COALESCE(v.ended_at, v.last_seen) - v.started_at),0) FROM views v WHERE v.pin_id=p.id) AS watch_seconds,
          (SELECT MAX(v.last_seen) FROM views v WHERE v.pin_id=p.id) AS last_watched
        FROM pins p WHERE p.deleted=0 AND p.id>0 ORDER BY p.created_at DESC""").fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["state"] = pin_state(r, now)
        d["watching"] = sum(1 for v in LIVE.values() if v.pin_id == r["id"])
        out.append(d)
    return out


def live_rows():
    now = time.time()
    return [{"id": v.view_id, "label": v.label, "ip": v.ip, "device": v.device, "started_at": v.started,
             "seconds": round(now - v.started), "bytes": v.bytes, "guest": v.pin_id == PUBLIC_PIN,
             "cameras": [CAMERAS[c] for c in sorted(v.cameras)]} for v in LIVE.values()]


async def admin_index(request):
    return page("admin.html" if admin_session(request) else "admin-login.html")


async def admin_overview(request):
    return web.json_response({
        "public_url": CONF["public_url"],
        "cameras": CAMERAS,
        "max_viewers": setting("max_viewers", 4),
        "cameras_off": cameras_off(),
        "maintenance": maintenance(),
        "model_hidden": model_hidden() if CONF["model_3d"] else None,
        "public": {"on": public_on(), "spots": setting("public_spots", 5), "minutes": GUEST_SECONDS // 60},
        "pins": pin_rows(),
        "live": live_rows(),
        "status": await fetch_status(request.app),
    })


def new_pin(label, length, expires_at):
    for _ in range(50):
        pin = "".join(secrets.choice("0123456789") for _ in range(length))
        if len(set(pin)) > 2 and not DB.execute("SELECT 1 FROM pins WHERE pin=?", (pin,)).fetchone():
            break
    pid = DB.execute("INSERT INTO pins(pin,label,created_at,expires_at) VALUES(?,?,?,?)",
                     (pin, label, time.time(), expires_at)).lastrowid
    return pid, pin


async def admin_public(request):
    """The page anyone can watch for a few minutes: on or off, and how many at once."""
    body = await request.json()
    on, spots = body.get("on", public_on()), body.get("spots", setting("public_spots", 5))
    if not isinstance(on, bool) or type(spots) is not int or not 1 <= spots <= 20:
        return web.json_response({"error": "Choose between 1 and 20 public spots."}, status=400)
    if spots != setting("public_spots", 5):
        set_setting("public_spots", spots)
        event("setting_changed", request.remote, None, f"public spots {spots}")
    if on != public_on():
        set_setting("public_on", on)
        event("setting_changed", request.remote, None, f"public page {'on' if on else 'off'}")
        if not on:
            for s in DB.execute("SELECT token_hash FROM sessions WHERE pin_id=? AND ended_at IS NULL", (PUBLIC_PIN,)).fetchall():
                end_session(s["token_hash"], "public page turned off")
    return web.json_response({"ok": True, "on": on, "spots": spots})


async def admin_ask(request):
    aid, body = int(request.match_info["id"]), await request.json()
    row = DB.execute("SELECT * FROM asks WHERE id=?", (aid,)).fetchone()
    if not row:
        raise web.HTTPNotFound()
    state, pin = body.get("state"), None
    if state == "deleted":
        DB.execute("DELETE FROM asks WHERE id=?", (aid,))
    elif state not in ("approved", "declined"):
        raise web.HTTPBadRequest()
    elif row["state"] != "new":
        return web.json_response({"error": "This request already has an answer."}, status=409)
    else:
        pid = None
        if state == "approved":
            expires_in = body.get("expires_in")
            pid, pin = new_pin(row["name"], 6, time.time() + int(expires_in) if expires_in else None)
        DB.execute("UPDATE asks SET state=?, pin_id=?, updated_at=? WHERE id=?", (state, pid, time.time(), aid))
    event("access_answered", request.remote, row["name"], state)
    return web.json_response({"ok": True, "pin": pin})


async def admin_create_pin(request):
    body = await request.json()
    label = str(body.get("label", "")).strip()[:60]
    if not label:
        return web.json_response({"error": "Give the PIN a name so you know who it's for."}, status=400)
    length = int(body.get("length", 6))
    if length not in (6, 7, 8):
        return web.json_response({"error": "PIN length must be 6, 7 or 8 digits."}, status=400)
    expires_in = body.get("expires_in")
    expires_at = time.time() + int(expires_in) if expires_in else None
    _, pin = new_pin(label, length, expires_at)
    event("pin_created", request.remote, label, f"{length} digits" + (", expires" if expires_at else ", no expiry"))
    return web.json_response({"pin": pin, "label": label, "expires_at": expires_at})


async def admin_revoke_pin(request):
    pid = int(request.match_info["id"])
    row = DB.execute("SELECT * FROM pins WHERE id=? AND id>0", (pid,)).fetchone()
    if not row:
        raise web.HTTPNotFound()
    DB.execute("UPDATE pins SET revoked_at=? WHERE id=? AND revoked_at IS NULL", (time.time(), pid))
    for s in DB.execute("SELECT token_hash FROM sessions WHERE pin_id=? AND ended_at IS NULL", (pid,)).fetchall():
        end_session(s["token_hash"], "PIN revoked")
    event("pin_revoked", request.remote, row["label"])
    return web.json_response({"ok": True})


async def admin_enable_pin(request):
    """Undo a revoke. The PIN and its expiry stay as they were; the viewer signs in again."""
    pid = int(request.match_info["id"])
    row = DB.execute("SELECT * FROM pins WHERE id=? AND deleted=0", (pid,)).fetchone()
    if not row:
        raise web.HTTPNotFound()
    if row["expires_at"] and row["expires_at"] <= time.time():
        return web.json_response({"error": "This PIN has expired, so it can't be re-enabled. Create a new one."}, status=400)
    if row["revoked_at"]:
        DB.execute("UPDATE pins SET revoked_at=NULL WHERE id=?", (pid,))
        event("pin_enabled", request.remote, row["label"])
    return web.json_response({"ok": True})


async def admin_delete_pin(request):
    pid = int(request.match_info["id"])
    row = DB.execute("SELECT * FROM pins WHERE id=? AND id>0", (pid,)).fetchone()
    if not row:
        raise web.HTTPNotFound()
    if pin_state(row) == "active":
        return web.json_response({"error": "Revoke the PIN before removing it."}, status=400)
    DB.execute("UPDATE pins SET deleted=1 WHERE id=?", (pid,))
    event("pin_removed", request.remote, row["label"])
    return web.json_response({"ok": True})


async def admin_kick(request):
    vid = int(request.match_info["id"])
    v = next((v for v in LIVE.values() if v.view_id == vid), None)
    if not v:
        return web.json_response({"error": "That viewer has already left."}, status=404)
    end_session(v.token_hash, "removed by owner")
    event("viewer_removed", request.remote, v.label, v.ip)
    return web.json_response({"ok": True})


async def admin_settings(request):
    body = await request.json()
    n = int(body.get("max_viewers", 0))
    if not 1 <= n <= 20:
        return web.json_response({"error": "Choose between 1 and 20 viewers."}, status=400)
    set_setting("max_viewers", n)
    event("setting_changed", request.remote, None, f"viewer limit {n}")
    return web.json_response({"ok": True, "max_viewers": n})


async def admin_gauges(request):
    return web.json_response(setting("gauges", {}))


async def admin_set_gauge(request):
    """Where the progress bar sits on a camera's picture (static/gauge.js), or null for no bar."""
    cam = request.match_info["cam"]
    if cam not in CAMERAS:
        raise web.HTTPNotFound()
    place = (await request.json()).get("place")
    gauges = setting("gauges", {})
    if place is None:
        gauges.pop(cam, None)
    else:
        try:
            place = {k: round(float(place[k]), 4) for k in ("x1", "y1", "x2", "y2", "w")}
        except (KeyError, TypeError, ValueError):
            return web.json_response({"error": "That isn't a place for the bar."}, status=400)
        if not all(0 <= v <= 1 for v in place.values()) or not 0 < place["w"] <= 0.2:
            return web.json_response({"error": "The bar has to be inside the picture."}, status=400)
        if abs(place["x1"] - place["x2"]) + abs(place["y1"] - place["y2"]) < 0.05:
            return web.json_response({"error": "The two ends are too close together."}, status=400)
        gauges[cam] = place
    set_setting("gauges", gauges)
    return web.json_response({"ok": True})


async def admin_access(request):
    body = await request.json()
    off = bool(body.get("off"))
    if off == cameras_off():
        return web.json_response({"ok": True, "cameras_off": off})
    set_setting("cameras_off", off)
    if off:
        n = len(LIVE)
        for v in list(LIVE.values()):
            end_view(v, "cameras turned off")
        event("cameras_off", request.remote, None, f"{n} viewer{'s' if n != 1 else ''} disconnected")
    else:
        event("cameras_on", request.remote)
    return web.json_response({"ok": True, "cameras_off": off})


async def admin_maintenance(request):
    on = (await request.json()).get("on")
    if not isinstance(on, bool):
        raise web.HTTPBadRequest()
    if on != maintenance():
        set_setting("maintenance", on)
        n = len(LIVE)
        if on:
            for v in list(LIVE.values()):
                if v.token_hash in LISTENERS:
                    push(LISTENERS[v.token_hash], None)
                end_view(v, "maintenance started")
        event("maintenance_on" if on else "maintenance_off", request.remote, None,
              f"{n} viewer{'s' if n != 1 else ''} disconnected" if on else None)
    return web.json_response({"ok": True, "maintenance": on})


async def admin_log(request):
    limit = min(int(request.query.get("limit", 100)), 500)
    views = [dict(r) for r in DB.execute(
        "SELECT * FROM views ORDER BY started_at DESC LIMIT ?", (limit,)).fetchall()]
    for v in views:
        v.pop("token_hash", None)
        lv = next((x for x in LIVE.values() if x.view_id == v["id"]), None)
        if lv:
            v["bytes"], v["last_seen"], v["live"] = lv.bytes, lv.last_seen, True
        v["cameras"] = [CAMERAS.get(c, c) for c in (v["cameras"].split(",") if v["cameras"] else [])] \
            if not lv else [CAMERAS[c] for c in sorted(lv.cameras)]
    events = [dict(r) for r in DB.execute(
        "SELECT * FROM events ORDER BY ts DESC LIMIT ?", (limit,)).fetchall()]
    return web.json_response({"views": views, "events": events})


async def admin_snapshot(request):
    return await snapshot(request, require_viewer=False)


async def admin_prints(request):
    prints = [dict(r) for r in DB.execute("SELECT * FROM prints ORDER BY started_at DESC LIMIT 40")]
    for p in prints:
        p["shots"] = [{"id": s["id"], "stage": s["stage"], "cam": CAMERAS.get(s["cam"], s["cam"]),
                       "ts": s["ts"], "progress": s["progress"]}
                      for s in DB.execute("SELECT * FROM shots WHERE print_id=? ORDER BY ts", (p["id"],))]
        p["timelapses"] = timelapse_rows(p["id"])
    return web.json_response({"prints": prints, "cameras": list(CAMERAS.values())})


async def admin_shot(request):
    row = DB.execute("SELECT * FROM shots WHERE id=?", (int(request.match_info["id"]),)).fetchone()
    if not row:
        raise web.HTTPNotFound()
    path = os.path.join(SHOT_DIR, str(row["print_id"]), row["file"])
    if not os.path.isfile(path):
        raise web.HTTPNotFound()
    return web.FileResponse(path, headers={"Cache-Control": "private, max-age=86400"})


async def admin_delete_print(request):
    pid = int(request.match_info["id"])
    row = DB.execute("SELECT * FROM prints WHERE id=?", (pid,)).fetchone()
    if not row:
        raise web.HTTPNotFound()
    if row["ended_at"] is None:
        return web.json_response({"error": "This print is still running. Delete its pictures once it ends."}, status=400)
    shutil.rmtree(os.path.join(SHOT_DIR, str(pid)), ignore_errors=True)
    drop_timelapses(pid)
    DB.execute("DELETE FROM shots WHERE print_id=?", (pid,))
    DB.execute("DELETE FROM reactions WHERE print_id=?", (pid,))
    DB.execute("DELETE FROM model_guesses WHERE print_id=?", (pid,))
    DB.execute("DELETE FROM answers WHERE print_id=?", (pid,))
    DB.execute("DELETE FROM sat_out WHERE print_id=?", (pid,))
    DB.execute("DELETE FROM prints WHERE id=?", (pid,))
    event("print_deleted", request.remote, None, row["file"])
    return web.json_response({"ok": True})


# ---------------------------------------------------------- lifecycle
async def housekeeping(app):
    last_prune = 0
    while True:
        await asyncio.sleep(5)
        now = time.time()
        for v in list(LIVE.values()):
            if v.until and now >= v.until:
                end_session(v.token_hash, "time was up")
            elif now - v.last_seen > HEARTBEAT_STALE:
                end_view(v, "connection lost")
            elif v.bytes != v.flushed:
                DB.execute("UPDATE views SET last_seen=?, bytes=?, cameras=? WHERE id=?",
                           (v.last_seen, v.bytes, ",".join(sorted(v.cameras)), v.view_id))
                v.flushed = v.bytes
        if now - last_prune > 86400:
            cut = now - LOG_RETENTION_DAYS * 86400
            DB.execute("DELETE FROM events WHERE ts < ?", (cut,))
            DB.execute("DELETE FROM views WHERE started_at < ?", (cut,))
            DB.execute("DELETE FROM asks WHERE created_at < ?", (cut,))
            DB.execute("DELETE FROM sessions WHERE expires_at < ?", (cut,))
            DB.execute("DELETE FROM admin_sessions WHERE expires_at < ?", (now,))
            DB.execute("DELETE FROM reports WHERE resolved_at < ?", (cut,))
            RATE.clear()
            last_prune = now


async def on_startup(app):
    app["http"] = ClientSession(timeout=ClientTimeout(total=None, sock_connect=5))
    app["hk"] = asyncio.ensure_future(housekeeping(app))
    app["prints"] = asyncio.ensure_future(print_tracker(app))
    app["extras"] = [asyncio.ensure_future(work) for work in (
        relay.run(CONF["cameras"], CONF["go2rtc_port"]), timelapse_collector(app), timelapse_renderer(app),
        focus_checker(app), model_keeper(app), head_follower(app))]
    # Views left open by a restart are closed at their last heartbeat.
    DB.execute("UPDATE views SET ended_at=last_seen, end_reason='app restarted' WHERE ended_at IS NULL")


async def on_cleanup(app):
    app["hk"].cancel()
    app["prints"].cancel()
    for t in app["extras"]:
        t.cancel()
    await asyncio.gather(*app["extras"], return_exceptions=True)
    for q in LISTENERS.values():
        push(q, None)
    for v in list(LIVE.values()):
        end_view(v, "app restarted")
    await app["http"].close()


def static_routes(app):
    app.router.add_static("/static/", STATIC, show_index=False, append_version=False)


def build_public():
    app = web.Application(middlewares=[headers_mw, maintenance_mw], client_max_size=64 * 1024)
    app.router.add_get("/", index)
    app.router.add_get("/public", public_page)
    app.router.add_get("/api/public", public_state)
    app.router.add_post("/api/public", public_start)
    app.router.add_post("/api/ask", ask_access)
    app.router.add_post("/api/login", login)
    app.router.add_post("/api/logout", logout)
    app.router.add_get("/api/me", me)
    app.router.add_post("/api/heartbeat", heartbeat)
    app.router.add_post("/api/leave", leave)
    app.router.add_post("/api/clientlog", client_log)
    app.router.add_get("/api/status", status)
    app.router.add_get("/api/ws", stream_ws)
    app.router.add_get("/api/hls/{name}", stream_hls)
    app.router.add_get("/api/snapshot/{cam}", snapshot)
    app.router.add_get("/api/print", public_print)
    app.router.add_get("/api/shots/{id:\\d+}", public_shot)
    app.router.add_get("/api/extras", extras)
    app.router.add_get("/api/events", live_events)
    app.router.add_get("/api/model/{id:\\d+}", public_model)
    app.router.add_post("/api/react", react)
    app.router.add_post("/api/guess", guess)
    app.router.add_post("/api/game", set_game)
    app.router.add_post("/api/requests", add_request)
    app.router.add_post("/api/report", report)
    app.router.add_get("/api/timelapse/{id:\\d+}", public_timelapse)
    app.router.add_get("/api/timelapse/{id:\\d+}/poster", public_timelapse)
    static_routes(app)
    app.on_startup.append(on_startup)
    app.on_cleanup.append(on_cleanup)
    return app


def build_admin(public):
    app = web.Application(middlewares=[admin_only_mw, headers_mw], client_max_size=64 * 1024)
    app.router.add_get("/", admin_index)
    app.router.add_post("/api/login", admin_login)
    app.router.add_post("/api/logout", admin_logout)
    app.router.add_get("/api/overview", admin_overview)
    app.router.add_post("/api/pins", admin_create_pin)
    app.router.add_post("/api/pins/{id:\\d+}/revoke", admin_revoke_pin)
    app.router.add_post("/api/pins/{id:\\d+}/enable", admin_enable_pin)
    app.router.add_post("/api/pins/{id:\\d+}/delete", admin_delete_pin)
    app.router.add_post("/api/live/{id:\\d+}/kick", admin_kick)
    app.router.add_post("/api/settings", admin_settings)
    app.router.add_post("/api/access", admin_access)
    app.router.add_post("/api/maintenance", admin_maintenance)
    app.router.add_post("/api/public", admin_public)
    app.router.add_post("/api/ask/{id:\\d+}", admin_ask)
    app.router.add_get("/api/gauges", admin_gauges)
    app.router.add_post("/api/gauge/{cam}", admin_set_gauge)
    app.router.add_post("/api/model", admin_model)
    app.router.add_get("/api/prints", admin_prints)
    app.router.add_get("/api/shots/{id:\\d+}", admin_shot)
    app.router.add_post("/api/prints/{id:\\d+}/delete", admin_delete_print)
    app.router.add_get("/api/inbox", admin_inbox)
    app.router.add_post("/api/prints/{id:\\d+}/answers", admin_answers)
    app.router.add_post("/api/prints/{id:\\d+}/guesses/{pin:\\d+}", admin_mark)
    app.router.add_post("/api/focus/{cam}", admin_focus)
    app.router.add_post("/api/reports/{id:\\d+}/resolve", admin_resolve_report)
    app.router.add_post("/api/requests/{id:\\d+}", admin_request)
    app.router.add_get("/api/timelapse/{id:\\d+}", admin_timelapse)
    app.router.add_get("/api/timelapse/{id:\\d+}/poster", admin_timelapse)
    app.router.add_get("/api/log", admin_log)
    app.router.add_get("/api/snapshot/{cam}", admin_snapshot)
    static_routes(app)

    async def share_http(a):
        a["http"] = public["http"]
    app.on_startup.append(share_http)
    return app


async def main():
    global DB
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    os.makedirs(DATA, exist_ok=True)
    DB = db_connect()
    public = build_public()
    admin = build_admin(public)
    r1, r2 = web.AppRunner(public, access_log=None), web.AppRunner(admin, access_log=None)
    await r1.setup()
    await r2.setup()
    bind = CONF["bind"]
    await web.TCPSite(r1, bind, CONF["public_port"]).start()
    await web.TCPSite(r2, bind, CONF["admin_port"]).start()
    log.info("PrintCam is running. Viewers: port %s. Admin: port %s.", CONF["public_port"], CONF["admin_port"])
    stop = asyncio.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        asyncio.get_running_loop().add_signal_handler(sig, stop.set)
    try:
        await stop.wait()
    finally:
        await r2.cleanup()
        await r1.cleanup()


if __name__ == "__main__":
    asyncio.run(main())
