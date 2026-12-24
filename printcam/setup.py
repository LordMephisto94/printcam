#!/usr/bin/env python3
"""The setup questions, plus "check" and "password".

  setup.py setup      ask for the printer and cameras, test them, write config.toml
  setup.py check      test the printer and cameras already in config.toml
  setup.py password   set a new admin password
"""
import getpass
import json
import os
import re
import secrets
import subprocess
import sys
import time
import urllib.error
import urllib.request as rq
from urllib.parse import urljoin, urlsplit

from config import CONFIG_PATH, ConfigError, hash_password, hide_login, load


# ------------------------------------------------------------- questions
def ask(question, default=""):
    answer = input(f"{question}{f' [{default}]' if default else ''}: ").strip()
    return answer or default


def yes(question, default=True):
    while True:
        a = input(f"{question} [{'Y/n' if default else 'y/N'}]: ").strip().lower()
        if a in ("", "y", "yes", "n", "no"):
            return default if not a else a[0] == "y"
        print("  Please type y or n.")


# --------------------------------------------------------------- printer
def printer_address(text):
    """"192.168.1.50" is enough: the rest is filled in."""
    text = text.strip().rstrip("/")
    if not re.match(r"https?://", text):
        text = "http://" + text
    s = urlsplit(text)
    if not s.hostname:
        return None
    try:
        port = s.port
    except ValueError:
        return None
    # A page address like http://192.168.1.50/ is Mainsail or Fluidd. Moonraker answers on 7125.
    return f"{s.scheme}://{s.hostname}:{port or 7125}"


def moonraker(url, path, key=""):
    req = rq.Request(url + path, headers={"X-Api-Key": key} if key else {})
    with rq.urlopen(req, timeout=8) as r:
        return json.load(r)["result"]


def test_printer(url, key=""):
    """None when it works, or what's wrong in plain words."""
    try:
        moonraker(url, "/printer/objects/query?print_stats", key)
        return None
    except urllib.error.HTTPError as e:
        if e.code == 401:
            return "locked"
        if e.code == 503:
            return "Moonraker answered, but Klipper isn't ready. Is the printer switched on?"
        return f"Something answered, but it doesn't look like Moonraker (error {e.code})."
    except (OSError, ValueError, KeyError) as e:
        reason = getattr(e, "reason", e)
        hint = " Names ending in .local often don't work here: use the number address instead." if ".local" in url else ""
        return f"No answer ({reason}).{hint}"


def ask_printer():
    print("\nSTEP 1 OF 3: YOUR PRINTER\n"
          "Type the address you use to open Mainsail or Fluidd, like 192.168.1.50")
    while True:
        url = printer_address(ask("Printer address"))
        if not url:
            print("  That doesn't look like an address. It should look like 192.168.1.50")
            continue
        print(f"  Trying {url} ...")
        key, problem = "", test_printer(url)
        if problem and problem != "locked" and url.endswith(":7125"):  # some set-ups only answer where Mainsail does
            if test_printer(url[:-4] + "80") in (None, "locked"):
                url = url[:-4] + "80"
                problem = test_printer(url)
        if problem == "locked":
            print("  Found it, but Moonraker wants an API key from this computer.\n"
                  "  Copy it from Mainsail or Fluidd's settings (or press Enter to try another address).")
            key = ask("  API key")
            if not key:
                continue
            problem = test_printer(url, key)
            if problem == "locked":
                problem = "Moonraker didn't accept that key."
        if not problem:
            print("  Connected to your printer.")
            break
        print(f"  {problem}")
        if not yes("  Try again?"):
            print("  Keeping it. PrintCam will connect once the printer answers.")
            break
    size = [220, 220]
    try:
        top = moonraker(url, "/printer/objects/query?toolhead=axis_maximum", key)["status"]["toolhead"]["axis_maximum"]
        size = [int(top[0]), int(top[1])]
    except (OSError, ValueError, KeyError, IndexError, TypeError):
        pass
    print("\nHow big is the bed? This is for drawing the 3D view.")
    while True:
        m = re.findall(r"\d+", ask("Width x depth in mm", f"{size[0]} x {size[1]}"))
        if len(m) == 2 and all(20 <= int(v) <= 2000 for v in m):
            return url, key, [int(v) for v in m]
        print("  Two numbers please, like 220 x 220")


# --------------------------------------------------------------- cameras
def probe(url):
    """(codec, width, height), or a string saying what's wrong."""
    cmd = ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=codec_name,width,height", "-of", "json"]
    if url.startswith("rtsp"):
        cmd += ["-rtsp_transport", "tcp"]
    if url.startswith("/dev/"):
        cmd += ["-f", "v4l2"]
    try:
        r = subprocess.run([*cmd, url], capture_output=True, text=True, timeout=25)
        s = json.loads(r.stdout or "{}").get("streams")
        if s:
            return s[0]["codec_name"], s[0].get("width", 0), s[0].get("height", 0)
        lines = hide_login(r.stderr).strip().splitlines()
        text = lines[-1] if lines else "no picture"
        if "401" in r.stderr:
            return "the camera didn't accept the username or password"
        return text
    except subprocess.TimeoutExpired:
        return "no answer after 25 seconds"
    except FileNotFoundError:
        return "ffprobe isn't installed"


def test_camera(url):
    print(f"  Trying {hide_login(url)} ...")
    got = probe(url)
    if isinstance(got, str):
        print(f"  That didn't work: {got}")
        return None
    codec, w, h = got
    # Browsers play H.264. Webcams over http are always converted, other cameras only when they need it.
    convert = url.startswith("rtsp") and codec != "h264"
    print(f"  Picture found: {w}x{h}, {codec.upper()}.")
    if convert:
        print("  Browsers can't play that kind of video, so PrintCam will convert it.\n"
              "  That's a lot of work for a small computer. If the camera has an H.264 setting, use that instead.")
    return {"transcode": True} if convert else {}


def camera_name(taken, suggestion):
    while True:
        name = re.sub(r"\s+camera$", "", ask("  Name for this camera, like Front or Side", suggestion), flags=re.I)
        if name.lower() not in taken:
            return name
        print("  You already have a camera with that name.")


def found_webcams(url, key):
    """Webcams set up in Mainsail or Fluidd, as (name, addresses to try)."""
    try:
        cams = moonraker(url, "/server/webcams/list", key)["webcams"]
    except (OSError, ValueError, KeyError):
        return []
    site = f"http://{urlsplit(url).hostname}/"
    out = []
    for c in cams:
        if c.get("enabled", True):
            tries = [urljoin(site, c["stream_url"])] if c.get("stream_url") else []
            # Other kinds (WebRTC and so on) usually offer a plain webcam picture beside it.
            first = "/" + urlsplit(tries[0]).path.strip("/").split("/")[0] if tries else "/webcam"
            tries.append(urljoin(site, f"{first}/?action=stream"))
            out.append((c.get("name") or "Printer", list(dict.fromkeys(tries))))
    return out


def ask_cameras(url, key):
    print("\nSTEP 2 OF 3: YOUR CAMERAS")
    cameras = []

    def add(address, extra, suggestion):
        name = camera_name({c["name"].lower() for c in cameras}, suggestion)
        cameras.append({"name": name, "url": address, **extra})

    for label, tries in found_webcams(url, key):
        print(f"\nYour printer already has a webcam called {label!r}.")
        if not yes("Use it?"):
            continue
        for address in tries:
            extra = test_camera(address)
            if extra is not None:
                add(address, extra, label)
                break
        else:
            print("  Skipping it. You can type its address yourself below.")
    while True:
        if cameras and not yes(f"\nYou have {len(cameras)} camera{'s' if len(cameras) > 1 else ''}. Add another?", False):
            return cameras
        print("\nType the camera's video address. Examples:\n"
              "  Webcam on the printer's Raspberry Pi:  http://192.168.1.50/webcam/?action=stream\n"
              "  Security camera:                       rtsp://user:password@192.168.1.60:554/stream1\n"
              "Not sure what yours is? See docs/cameras.md")
        while True:
            address = ask("Camera address" + (" (or Enter to go back)" if cameras else ""))
            if not address and cameras:
                break
            if not re.match(r"(https?|rtsps?)://\S+$|/dev/video\d+$", address):
                print("  It should start with http:// or rtsp://")
                continue
            extra = test_camera(address)
            if extra is None:
                if not yes("  Add it anyway?", False):
                    continue
                extra = {}
            n = len(cameras)
            add(address, extra, ["Front", "Side", "Top"][n] if n < 3 else f"Camera {n + 1}")
            break


# -------------------------------------------------------------- password
def ask_password():
    print("The admin password protects the page where you make PINs. Use at least 8 characters.\n"
          "Nothing shows while you type. Press Enter on its own and I'll make one for you.")
    while True:
        first = getpass.getpass("Admin password: ")
        if not first:
            made = "-".join(secrets.token_hex(2) for _ in range(4))
            print(f"\n  Your admin password is:  {made}\n  Save it somewhere now. It won't be shown again.")
            return made
        if len(first) < 8:
            print("  Too short: use at least 8 characters.")
        elif getpass.getpass("Same again: ") != first:
            print("  Those didn't match. Try again.")
        else:
            return first


# ---------------------------------------------------------------- writing
def toml(value):
    if isinstance(value, bool):
        return str(value).lower()
    return json.dumps(value, ensure_ascii=False)


def config_text(url, key, bed, cameras, password):
    out = ["# PrintCam settings, written by the setup. You can edit this file by hand.",
           "# Every setting is explained in config.example.toml.",
           "# After a change: docker compose restart",
           "# This file holds passwords, so don't share it.", "",
           "[printer]", f"url = {toml(url)}"]
    if key:
        out.append(f"api_key = {toml(key)}")
    out += [f"bed = {toml(bed)}", "", "[admin]", f"password_hash = {toml(hash_password(password))}"]
    for c in cameras:
        out += ["", "[[camera]]", *(f"{k} = {toml(v)}" for k, v in c.items())]
    return "\n".join(out) + "\n"


def write(text):
    os.makedirs(os.path.dirname(CONFIG_PATH), exist_ok=True)
    fd = os.open(CONFIG_PATH + ".new", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(CONFIG_PATH + ".new", CONFIG_PATH)


def setup():
    print("Welcome to PrintCam. Three short steps: printer, cameras, password.\n"
          "Press Ctrl+C to stop at any time. Nothing is saved until the end.")
    if os.path.exists(CONFIG_PATH):
        if not yes("\nThere's already a config file. Start again? The old one is kept as a backup.", False):
            return
    url, key, bed = ask_printer()
    cameras = ask_cameras(url, key)
    print("\nSTEP 3 OF 3: YOUR PASSWORD")
    password = ask_password()
    if os.path.exists(CONFIG_PATH):
        os.rename(CONFIG_PATH, f"{CONFIG_PATH}.{time.strftime('%Y%m%d-%H%M%S')}.bak")
    write(config_text(url, key, bed, cameras, password))
    load()
    if os.environ.get("PRINTCAM_INSTALLER"):  # install.sh starts it and shows the addresses
        print("\nSaved.")
        return
    print("\nAll set. Start PrintCam with:\n\n    docker compose up -d\n\n"
          "Then open the admin page. On this computer:  http://localhost:8091\n"
          "From another one, use this computer's address instead of localhost.\n")


def password():
    with open(CONFIG_PATH, encoding="utf-8") as f:
        text = f.read()
    new = f"password_hash = {toml(hash_password(ask_password()))}"
    text, n = re.subn(r"(?m)^\s*password(_hash)?\s*=.*$", lambda m: new, text, count=1)
    if not n:
        text, n = re.subn(r"(?m)^\[admin\].*$", lambda m: m[0] + "\n" + new, text, count=1)
    if not n:
        text += f"\n[admin]\n{new}\n"
    write(text)
    load()
    print("\nSaved. To start using it:\n\n    docker compose restart\n")


def check():
    conf = load()
    print("The config file is fine.")
    bad = 0
    problem = test_printer(conf["printer_url"], conf["printer_key"])
    if problem == "locked":
        problem = "Moonraker wants an API key. Add api_key under [printer], or add this computer to Moonraker's trusted_clients."
    print(f"Printer ({conf['printer_url']}): {problem or 'connected'}")
    bad += bool(problem)
    for c in conf["cameras"].values():
        got = probe(c["url"])
        ok = not isinstance(got, str)
        print(f"{c['name']} camera: " + (f"working, {got[1]}x{got[2]} {got[0].upper()}" if ok else f"not working: {got}"))
        if ok and c["url"].startswith("rtsp") and got[0] != "h264" and not any(k.endswith("_raw") for k in c["streams"]):
            print("  Browsers can't play this kind of video. Add transcode = true to this camera.")
            ok = False
        bad += not ok
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    try:
        {"setup": setup, "check": check, "password": password}[sys.argv[1] if len(sys.argv) > 1 else "setup"]()
    except (KeyboardInterrupt, EOFError):
        sys.exit("\nStopped. Nothing was changed.")
    except KeyError:
        sys.exit(__doc__)
    except (ConfigError, OSError) as e:
        sys.exit(f"\n{e}")
