"""One-shot autofocus for cameras that support it. So far that's Axis cameras.

The camera login needs Operator or PTZ rights for this. PrintCam checks, and
only offers autofocus once the camera allows it.
"""
import urllib.error
import urllib.request as rq
from urllib.parse import unquote, urlsplit


def _axis(url, query=""):
    s = urlsplit(url)
    host = f"[{s.hostname}]" if ":" in (s.hostname or "") else s.hostname
    base = f"http://{host}"
    logins = rq.HTTPPasswordMgrWithDefaultRealm()
    logins.add_password(None, base, unquote(s.username or ""), unquote(s.password or ""))
    with rq.build_opener(rq.HTTPDigestAuthHandler(logins)).open(f"{base}/axis-cgi/opticssetup.cgi{query}", timeout=10) as r:
        return r.status


def allowed(url):
    # Asking for nothing answers 400 when the login has the rights, 401 when it doesn't.
    try:
        return _axis(url) == 200
    except urllib.error.HTTPError as e:
        return e.code == 400
    except Exception:
        return False


def focus(url):
    return _axis(url, "?autofocus=perform") == 200
