# Helping out

Bug reports, ideas and fixes are all welcome.

**Reporting a bug:** say what you did, what happened and what you expected. Paste the output of `docker compose run --rm printcam check`, and remove anything private.

**Changing the code:** you don't need a printer. The demo pretends to be one.

```bash
docker compose -f compose.demo.yaml up --build
```

Run the tests (Python 3.11 or newer):

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt -r requirements-dev.txt
.venv/bin/python -m pytest
```

| Where | What |
|---|---|
| `printcam/app.py` | The web server: PINs, viewers, print status, timelapses, the game |
| `printcam/config.py` | Reads and checks `config.toml` |
| `printcam/setup.py` | The setup questions, `check` and `password` |
| `printcam/relay.py` | Starts go2rtc, which fetches the video |
| `printcam/gcode_model.py` | Turns G-code into the 3D model |
| `printcam/static/` | The web pages. Plain HTML, CSS and JavaScript, with nothing to build |
| `demo/fake_printer.py` | The pretend printer and cameras |

Please keep messages to users in plain words, and add a test when you fix a bug.
