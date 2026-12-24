"""Reads config.toml and checks it, with messages a person can act on."""
import base64
import hashlib
import hmac
import ipaddress
import os
import re
import secrets
import tomllib
from urllib.parse import urlsplit

CONFIG_PATH = os.environ.get("PRINTCAM_CONFIG", "/config/config.toml")
HOME_NETWORKS = ["127.0.0.0/8", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "100.64.0.0/10",
                 "::1/128", "fc00::/7", "fe80::/10"]


class ConfigError(Exception):
    pass


# ---------------------------------------------------------- admin password
def hash_password(password, salt=None):
    salt = salt or secrets.token_bytes(16)
    key = hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1)
    return "scrypt:" + base64.b64encode(salt).decode() + ":" + base64.b64encode(key).decode()


def password_matches(password, stored):
    try:
        _, salt, key = stored.split(":")
        got = hashlib.scrypt(password.encode(), salt=base64.b64decode(salt), n=2**14, r=8, p=1)
        return hmac.compare_digest(got, base64.b64decode(key))
    except ValueError:
        return False


# ---------------------------------------------------------------- cameras
def camera_streams(stream, url, transcode=None):
    """The go2rtc streams for one camera address. Browsers need H.264, so webcams get converted."""
    if re.fullmatch(r"/dev/video\d+", url):
        return {stream: f"ffmpeg:device?video={url}#video=h264"}
    scheme = urlsplit(url).scheme
    if scheme not in ("rtsp", "rtsps", "http", "https"):
        raise ConfigError(f"The camera address {hide_login(url)!r} should start with rtsp://, http:// or /dev/video")
    if transcode is None:
        transcode = scheme.startswith("http")
    if not transcode:
        return {stream: url}
    # go2rtc reads the camera and ffmpeg converts what it hands over. If ffmpeg read a
    # webcam itself it would guess the frame rate, and the video would keep stalling.
    return {f"{stream}_raw": url, stream: f"ffmpeg:{stream}_raw#video=h264#raw=-g 30"}


def hide_login(url):
    return re.sub(r"//[^/@]*@", "//***@", url)


def _networks(values, where):
    out = []
    for v in values:
        try:
            out.append(ipaddress.ip_network(v, strict=False))
        except ValueError:
            raise ConfigError(f"{where}: {v!r} isn't an IP address or a network like 192.168.1.0/24") from None
    return out


def in_networks(ip, networks):
    try:
        addr = ipaddress.ip_address((ip or "").split("%")[0])
    except ValueError:
        return False
    addr = getattr(addr, "ipv4_mapped", None) or addr
    return any(addr.version == n.version and addr in n for n in networks)


def _section(raw, name):
    value = raw.get(name, {})
    if not isinstance(value, dict):
        raise ConfigError(f"[{name}] should be a section heading on its own line")
    return value


def parse(raw):
    printer, admin = _section(raw, "printer"), _section(raw, "admin")
    viewers, features, advanced = _section(raw, "viewers"), _section(raw, "features"), _section(raw, "advanced")

    url = str(printer.get("url", "")).strip().rstrip("/")
    if urlsplit(url).scheme not in ("http", "https") or not urlsplit(url).hostname:
        raise ConfigError('[printer] url is missing or wrong. It should look like "http://192.168.1.50:7125"')
    bed = printer.get("bed", [220, 220])
    if not (isinstance(bed, list) and len(bed) == 2 and all(isinstance(v, (int, float)) and v > 0 for v in bed)):
        raise ConfigError("[printer] bed should be the width and depth in mm, like [220, 220]")

    stored = admin.get("password_hash", "")
    if not stored:
        plain = str(admin.get("password", ""))
        if len(plain) < 8:
            raise ConfigError("[admin] needs a password of at least 8 characters. The setup command makes one for you")
        # The same every time, so a restart doesn't sign the admin out.
        stored = hash_password(plain, hashlib.sha256(b"printcam" + plain.encode()).digest()[:16])

    entries = raw.get("camera", [])
    if not isinstance(entries, list) or not entries:
        raise ConfigError("Add at least one [[camera]] with a name and a url")
    cameras = {}
    for i, c in enumerate(entries, 1):
        # Pages say "<name> camera", so "Front camera" is stored as "Front".
        name = re.sub(r"\s+camera$", "", str(c.get("name", "")).strip(), flags=re.I) or f"Camera {i}"
        if not c.get("url"):
            raise ConfigError(f"The {name} camera has no url")
        if c.get("autofocus", "") not in ("", "axis"):
            raise ConfigError(f'{name} camera: autofocus can only be "axis" (or left out)')
        cameras[f"cam{i}"] = {
            "name": name, "url": c["url"], "hd": bool(c.get("hd_url")),
            "streams": {**camera_streams(f"cam{i}", c["url"], c.get("transcode")),
                        **(camera_streams(f"cam{i}_hd", c["hd_url"], c.get("transcode")) if c.get("hd_url") else {})},
            "autofocus": c.get("autofocus", ""), "power_url": c.get("power_url", "")}
    if len({c["name"].lower() for c in cameras.values()}) < len(cameras):
        raise ConfigError("Two cameras have the same name. Give each its own")

    data = advanced.get("data_dir", os.environ.get("PRINTCAM_DATA", "/data"))
    return {
        "printer_url": url, "printer_key": printer.get("api_key", ""), "bed": bed,
        "password_hash": stored, "admin_networks": _networks(admin.get("allow", HOME_NETWORKS), "[admin] allow"),
        "cameras": cameras,
        "public_url": str(viewers.get("public_url", "")).rstrip("/"), "session_hours": viewers.get("session_hours", 12),
        "ntfy_url": _section(raw, "alerts").get("ntfy_url", ""),
        "timelapse": features.get("timelapse", True), "timelapse_step": features.get("timelapse_seconds", 30),
        "model_3d": features.get("model_3d", True),
        "bind": advanced.get("bind", "0.0.0.0"), "public_port": advanced.get("public_port", 8090),
        "admin_port": advanced.get("admin_port", 8091), "go2rtc_port": advanced.get("go2rtc_port", 1984),
        # 172.31.255.1 is this computer as seen from inside the container (see compose.yaml).
        "trusted_proxies": _networks(advanced.get("trusted_proxies", ["127.0.0.1", "::1", "172.31.255.1"]),
                                     "[advanced] trusted_proxies"),
        "data_dir": data,
    }


def load(path=None):
    path = path or CONFIG_PATH
    try:
        with open(path, "rb") as f:
            return parse(tomllib.load(f))
    except FileNotFoundError:
        raise ConfigError(f"There's no config file yet ({path}). Run the setup first: docker compose run --rm printcam setup") from None
    except PermissionError:
        raise ConfigError(f"PrintCam isn't allowed to read {path}") from None
    except tomllib.TOMLDecodeError as e:
        raise ConfigError(f"There's a typing mistake in {path}: {e}") from None
