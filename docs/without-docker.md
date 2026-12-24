# Running it without Docker

Docker is easier, and it's what the README describes. This page is for people who are comfortable with Linux and would rather not use it. The commands are for Debian, Ubuntu and Raspberry Pi OS, and need Python 3.11 or newer.

**1. Install what it needs**

```bash
sudo apt install -y git python3-venv ffmpeg curl
```

```bash
sudo git clone https://github.com/LordMephisto94/printcam.git /opt/printcam
```

```bash
sudo python3 -m venv /opt/printcam/.venv
```

```bash
sudo /opt/printcam/.venv/bin/pip install -r /opt/printcam/requirements.txt
```

**2. Install go2rtc**

Use `go2rtc_linux_amd64` on a normal PC and `go2rtc_linux_arm64` on a 64-bit Raspberry Pi.

```bash
sudo curl -fL -o /usr/local/bin/go2rtc https://github.com/AlexxIT/go2rtc/releases/download/v1.10.0/go2rtc_linux_amd64
```

```bash
sudo chmod +x /usr/local/bin/go2rtc
```

**3. Give it its own user, and answer the setup questions**

```bash
sudo useradd --system --home-dir /var/lib/printcam --create-home printcam
```

```bash
sudo install -d -o printcam -g printcam -m 700 /etc/printcam
```

```bash
sudo -u printcam env PRINTCAM_CONFIG=/etc/printcam/config.toml /opt/printcam/.venv/bin/python /opt/printcam/printcam/setup.py setup
```

Ignore the `docker` commands it mentions at the end.

**4. Start it, now and after every restart**

```bash
sudo cp /opt/printcam/docs/printcam.service /etc/systemd/system/
```

```bash
sudo systemctl enable --now printcam
```

After changing `/etc/printcam/config.toml`, run `sudo systemctl restart printcam`. To see its messages, run `journalctl -u printcam -n 50`.
