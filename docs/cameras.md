# Finding your camera's address

PrintCam needs to know where to fetch the video. That's a web-style address, and it depends on the kind of camera.

## A webcam on the printer's Raspberry Pi

If you can already see it in Mainsail or Fluidd, **you don't have to do anything**. The setup finds it and asks if you want to use it.

If it isn't found, the address is almost always one of these (use your printer's own address):

```
http://192.168.1.50/webcam/?action=stream
http://192.168.1.50/webcam2/?action=stream
```

Paste it into your web browser. If you see moving video, it's right.

## A network or security camera

These use an address that starts with `rtsp://`:

```
rtsp://username:password@192.168.1.60:554/something
```

The username and password are the camera's own. The last part is different for every brand. Common ones:

| Brand | Address after `rtsp://username:password@CAMERA-IP` |
|---|---|
| Axis | `/axis-media/media.amp?videocodec=h264&resolution=1280x720&fps=15` |
| Hikvision | `:554/Streaming/Channels/101` (102 is the smaller picture) |
| Dahua, Amcrest | `:554/cam/realmonitor?channel=1&subtype=0` (`subtype=1` is the smaller picture) |
| Reolink | `:554/h264Preview_01_main` (`_sub` is the smaller picture) |
| TP-Link Tapo | `:554/stream1` (`stream2` is the smaller picture). Make a "camera account" in the Tapo app first |

These can change between models. If yours doesn't work, search the web for your model's name and "RTSP".

**Tips**

- Many cameras have RTSP switched off at first. Look for RTSP or ONVIF in the camera's settings.
- Choose **H.264** in the camera's settings, not H.265 or HEVC. Browsers can't play H.265, and converting it is hard work.
- Set the camera to send a full picture (called keyframe, I-frame or GOP) every one or two seconds. The video then appears faster.
- 1280x720 at 15 frames a second is plenty for watching a print.
- If you can, make a separate login on the camera that may only watch.

### Passwords with symbols

Some symbols have a special meaning in an address, so they need another spelling:

| Symbol | Write | Symbol | Write |
|---|---|---|---|
| `@` | `%40` | `/` | `%2F` |
| `#` | `%23` | `?` | `%3F` |
| `:` | `%3A` | `%` | `%25` |

So the password `print#1` becomes `print%231`.

## A webcam plugged into the PrintCam computer (Linux only)

1. Find it with `ls /dev/video*`. It's usually `/dev/video0`.
2. In `compose.yaml`, remove the `#` in front of `devices:` and the line under it.
3. Type `/dev/video0` when the setup asks for a camera address.

Docker Desktop on Windows and Mac can't pass webcams through.

## SD and HD from two streams

Many network cameras offer a big and a small stream. Put the small one in `url` and the big one in `hd_url` in `config/config.toml`:

```toml
[[camera]]
name = "Front"
url = "rtsp://viewer:password@192.168.1.60:554/stream2"
hd_url = "rtsp://viewer:password@192.168.1.60:554/stream1"
```

Viewers then get a **Quality** choice: Auto, SD or HD. Auto uses HD when the picture is large on their screen, and SD when it's small or HD keeps stopping. The big stream also makes the start, halfway and end pictures sharper.

HD uses more of your upload speed, so 1080p at about 4 Mbit/s is plenty. The big stream has to be H.264 too. If it isn't, viewers stay on SD.

## More than one camera

Run the setup again, or copy the `[[camera]]` block in `config/config.toml`. With exactly two cameras, PrintCam also keeps their pictures in step.

Every camera that's being watched uses upload speed for every viewer. Two 1.5 Mbit/s cameras and four viewers need about 12 Mbit/s.
