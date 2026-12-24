"""Runs go2rtc, which fetches the cameras' video. It listens on this machine only."""
import asyncio
import json
import logging
import os
import tempfile

from config import hide_login

log = logging.getLogger("printcam")
BINARY = os.environ.get("PRINTCAM_GO2RTC", "go2rtc")
PATHS = ["/api/ws", "/api/frame.jpeg", "/api/streams", "/api/stream.m3u8", "/api/hls/playlist.m3u8",
         "/api/hls/segment.ts", "/api/hls/init.mp4", "/api/hls/segment.m4s"]


def settings(cameras, port):
    streams = {name: source for c in cameras.values() for name, source in c["streams"].items()}
    return {"api": {"listen": f"127.0.0.1:{port}", "allow_paths": PATHS},
            # RTSP stays on this machine: go2rtc uses it to hand video to and from ffmpeg.
            "rtsp": {"listen": f"127.0.0.1:{port + 1}"}, "webrtc": {"listen": ""}, "srtp": {"listen": ""},
            "log": {"level": "warn"}, "streams": streams}


async def run(cameras, port):
    """Keep go2rtc running until cancelled."""
    # The file holds the camera passwords, so only this user may read it.
    fd, path = tempfile.mkstemp(prefix="go2rtc-", suffix=".json")
    with os.fdopen(fd, "w") as f:
        json.dump(settings(cameras, port), f)
    proc = None
    try:
        while True:
            proc = await asyncio.create_subprocess_exec(BINARY, "-c", path, stdout=asyncio.subprocess.PIPE,
                                                        stderr=asyncio.subprocess.STDOUT)
            async for line in proc.stdout:  # people paste logs into bug reports, so keep logins out
                log.warning("go2rtc: %s", hide_login(line.decode(errors="replace").rstrip()))
            code = await proc.wait()
            log.error("go2rtc stopped (code %s); starting it again in 5 seconds", code)
            await asyncio.sleep(5)
    except FileNotFoundError:
        log.error("go2rtc isn't installed, so there will be no video")
    finally:
        if proc and proc.returncode is None:
            proc.terminate()
            await proc.wait()
        os.unlink(path)
