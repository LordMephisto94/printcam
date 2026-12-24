import tomllib

import pytest

import autofocus
import config
import relay
import setup

BASE = """
[printer]
url = "http://192.168.1.50:7125"
[admin]
password = "long enough"
[[camera]]
name = "Front"
url = "rtsp://user:p%40ss@192.168.1.60/stream1"
"""


def parse(text):
    return config.parse(tomllib.loads(text))


def test_smallest_config():
    c = parse(BASE)
    assert c["bed"] == [220, 220] and c["public_port"] == 8090
    assert c["cameras"]["cam1"]["streams"] == {"cam1": "rtsp://user:p%40ss@192.168.1.60/stream1"}
    assert config.password_matches("long enough", c["password_hash"])
    assert parse(BASE)["password_hash"] == c["password_hash"], "a restart would sign the admin out"
    assert not config.password_matches("wrong", c["password_hash"])
    assert not config.password_matches("x", "rubbish")


def test_webcams_are_converted_and_go2rtc_stays_local():
    c = parse(BASE + '[[camera]]\nname = "Side camera"\nurl = "http://192.168.1.50/webcam/?action=stream"\n'
                     'hd_url = "rtsp://192.168.1.60/hd"\n')
    assert c["cameras"]["cam2"]["name"] == "Side"
    s = relay.settings(c["cameras"], 1984)
    assert s["streams"]["cam2_raw"] == "http://192.168.1.50/webcam/?action=stream"
    assert s["streams"]["cam2"].startswith("ffmpeg:cam2_raw#video=h264")
    assert s["streams"]["cam2_hd"] == "rtsp://192.168.1.60/hd"
    assert s["api"]["listen"] == "127.0.0.1:1984" and s["rtsp"]["listen"].startswith("127.0.0.1:")
    assert s["webrtc"]["listen"] == ""


@pytest.mark.parametrize("change,words", [
    (("http://192.168.1.50:7125", "192.168.1.50"), "[printer] url"),
    (("long enough", "short"), "at least 8"),
    (("rtsp://user:p%40ss@", "file://user:p%40ss@"), "should start with"),
    (("[[camera]]", "[other]"), "at least one [[camera]]"),
])
def test_mistakes_are_explained(change, words):
    with pytest.raises(config.ConfigError) as e:
        parse(BASE.replace(*change))
    assert words in str(e.value) and "p%40ss" not in str(e.value)


def test_same_name_twice():
    with pytest.raises(config.ConfigError):
        parse(BASE + '[[camera]]\nname = "front"\nurl = "rtsp://x/1"\n')


def test_networks():
    home = config._networks(config.HOME_NETWORKS, "x")
    for ip in ("192.168.1.5", "10.1.1.1", "::1", "::ffff:192.168.1.5", "fe80::1%eth0"):
        assert config.in_networks(ip, home), ip
    for ip in ("8.8.8.8", "2001:db8::1", "", None, "nonsense"):
        assert not config.in_networks(ip, home), ip


def test_wizard_output_reads_back(tmp_path):
    text = setup.config_text("http://10.0.0.2:7125", "key", [250, 210],
                             [{"name": 'Fr"önt', "url": "rtsp://u:p\\@h/1", "transcode": True}], "pass word 1")
    path = tmp_path / "config.toml"
    path.write_text(text, encoding="utf-8")
    c = config.load(str(path))
    assert c["bed"] == [250, 210] and c["printer_key"] == "key"
    assert c["cameras"]["cam1"]["name"] == 'Fr"önt'
    assert config.password_matches("pass word 1", c["password_hash"])


def test_printer_address():
    assert setup.printer_address("192.168.1.50") == "http://192.168.1.50:7125"
    assert setup.printer_address(" http://printer/ ") == "http://printer:7125"
    assert setup.printer_address("http://10.0.0.2:80") == "http://10.0.0.2:80"
    assert setup.printer_address("a:b") is None


def test_example_config_is_valid(root):
    config.load(str(root / "config.example.toml"))


def test_unreachable_camera_has_no_autofocus():
    assert autofocus.allowed("rtsp://u:p@127.0.0.1:1/x") is False
