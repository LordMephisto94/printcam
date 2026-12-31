# PrintCam

**Watch your 3D printer live from any phone or computer, and share it with friends using a PIN.**

![The watch page: two cameras on the left, a live 3D model of the print on the right](docs/images/watch.jpg)

*The pictures on this page come from the built-in demo, which pretends to be a printer. You can [try it yourself](#try-the-demo-first) before setting anything up.*

## What it does

<img src="docs/images/phone.jpg" alt="The watch page on a phone" width="210" align="right">

- **Live video** from one or more cameras, on one page, in SD or HD if your camera has two streams
- **A live 3D view** of the print that grows as the real one does, with the nozzle in the right place. Turn it, move it and zoom in on any edge
- **Progress, time left, layer and temperatures**
- **A progress bar on the camera picture** that you can drag onto your printer's upright, so it fills up as the print goes
- **PINs for friends.** You choose who can watch and for how long, and you can switch a PIN off, and back on, at any time
- **"Are you still watching?"** pauses forgotten pages after 2 hours, so they don't use up your internet. Viewers can turn it off in Settings
- **A public page, if you want one.** Anyone can watch for 10 minutes without a PIN, and ask you for one. It's off until you turn it on
- **Timelapses and pictures** of every print, made automatically
- **Extras for friends:** reactions, print requests, and a "guess what's being printed" game
- **An admin page** showing who's watching, with one button that turns the cameras off for everyone, and a maintenance mode that closes the whole site while you work on the printer

PrintCam only *watches*. It can't start, stop or change a print, and neither can your friends.

## Will it work for me?

You need three things:

1. **A printer that runs Klipper.** If you control your printer from a web page called **Mainsail** or **Fluidd**, you have Klipper.
2. **A camera.** A USB webcam plugged into your printer's Raspberry Pi is fine, and so are most network security cameras.
3. **A computer that stays on while you print.** A Raspberry Pi 4 or 5 (64-bit system), an old laptop, a home server or a NAS that runs Docker will all do. It can be the same Raspberry Pi that runs your printer, but a separate computer is safer: converting webcam video is hard work, and a busy Pi can disturb a print.

| Your printer uses | Works? |
|---|---|
| Klipper with Mainsail or Fluidd | Yes |
| Klipper with only a touchscreen | Yes, as long as Moonraker is installed (KlipperScreen needs it, so it usually is) |
| OctoPrint, or Marlin with no Klipper | No |
| Bambu Lab, or Prusa printers on their original firmware | No |

### Words you'll see

| Word | What it means |
|---|---|
| **Klipper** | Software that runs your printer |
| **Moonraker** | The part of Klipper that other programs talk to. PrintCam asks it how the print is going |
| **Mainsail / Fluidd** | The web page you use to control the printer |
| **IP address** | A device's number on your home network, like `192.168.1.50` |
| **Docker** | A program that runs other programs in a tidy box, with everything they need already inside |
| **Terminal** | The window where you type commands. On Windows it's called PowerShell |

## Try the demo first

It takes a few minutes and doesn't touch your printer. Do [steps 1 and 2](#step-by-step) below, then run:

```bash
docker compose -f compose.demo.yaml up --build
```

Wait until you see `PrintCam is running`, then:

1. Open <http://localhost:8091> and sign in with the password `demo-password`.
2. Under **Give someone access**, type a name and press **Create PIN**.
3. Open <http://localhost:8090> and type that PIN.

The demo only opens on the computer it's running on. To stop it, press `Ctrl+C` and run:

```bash
docker compose -f compose.demo.yaml down -v
```

## Set it up

### The quick way: one line

For a Raspberry Pi, other Linux computers and Macs. **On a Mac**, install and start [Docker Desktop](https://www.docker.com/products/docker-desktop/) first. **On Windows**, use the [step by step](#step-by-step) way.

Open a terminal on the computer that will run PrintCam, paste this and press Enter:

```bash
curl -fsSL https://raw.githubusercontent.com/LordMephisto94/printcam/main/install.sh | sh
```

It installs Docker if you don't have it (it asks first), downloads PrintCam into a `printcam` folder in your home folder, asks you [a few questions](#step-3-answer-a-few-questions) and starts it. The first time takes a few minutes. When it's done it shows the addresses to open, so go straight to [making your first PIN](#step-5-make-your-first-pin).

Stopped halfway? Run the same line again. It carries on, and never replaces your settings.

It's sensible to look at a script before you run it: [here's this one](install.sh).

### Step by step

The same thing by hand.

#### Step 1: Install Docker

**Raspberry Pi or other Linux.** Open a terminal and run these one at a time:

```bash
curl -fsSL https://get.docker.com | sudo sh
```

```bash
sudo usermod -aG docker $USER
```

Now **log out and back in** (or restart), or the next steps will say "permission denied".

**Windows or Mac.** Install [Docker Desktop](https://www.docker.com/products/docker-desktop/) and start it.

#### Step 2: Download PrintCam

```bash
git clone https://github.com/LordMephisto94/printcam.git
```

```bash
cd printcam
```

No `git`? Press the green **Code** button at the top of this page, choose **Download ZIP**, unzip it, and open a terminal in that folder.

#### Step 3: Answer a few questions

```bash
docker compose run --rm printcam setup
```

The first time takes a few minutes, because it builds PrintCam. Then it asks for:

1. **Your printer's address.** It's what you type to open Mainsail or Fluidd, like `192.168.1.50`.
2. **Your cameras.** If your webcam already shows up in Mainsail or Fluidd, PrintCam finds it by itself. For anything else, see [Finding your camera's address](docs/cameras.md).
3. **An admin password.** Press Enter to have one made for you, and save it somewhere.

It tests the printer and every camera as you go, so you'll know straight away if something's wrong.

#### Step 4: Start it

```bash
docker compose up -d
```

PrintCam now runs in the background, and starts again by itself when the computer restarts.

#### Step 5: Make your first PIN

1. On the same computer, open <http://localhost:8091> and sign in with your admin password.
2. Under **Give someone access**, type a name and press **Create PIN**.
3. Open <http://localhost:8090> and type the PIN. That's what your friends will see.

To open it from **another device at home**, swap `localhost` for the address of the computer running PrintCam, for example `http://192.168.1.20:8090`. On Linux, `hostname -I` shows that address (use the first one).

![The admin page: a camera switch, who's watching, and the list of PINs](docs/images/admin.jpg)

| Page | Address | Who it's for |
|---|---|---|
| Watch page | port **8090** | Friends with a PIN |
| Admin page | port **8091** | You. It needs your password and only opens on your home network |

## Watch when you're away from home

Right now PrintCam only works at home. **Don't open ports on your router to change that.** There are safer ways, and the easiest is free: see [Watching from anywhere](docs/remote-access.md).

## Let anyone watch for a few minutes

PrintCam has a public page for people without a PIN. It's **off** until you press **Turn public page on** on the admin page. Its address is your watch page's address with `/public` on the end.

- **Visitors get 10 minutes.** After that they wait an hour. A home can have three visits in about that time.
- **They see** the cameras in SD, the progress and temperatures, the 3D view and reactions.
- **They don't see** the print's name, pictures, timelapses, print requests or the guessing game.
- **They have their own spots,** so they never take a friend's. You choose how many.
- **They can ask for a PIN** with **Request unlimited access**. Answer under **Access requests** on the admin page. If you approve, the PIN appears in the browser they asked from.

Before you turn it on, look at what your cameras show. Anyone with the link will see it. The 3D view can also be copied by someone determined, so use **Hide 3D view** if a model is private.

If you use a tunnel or proxy, check that [visitors' real addresses reach PrintCam](docs/remote-access.md#why-trusted-proxies-matter). Otherwise all visitors look like one home and share its three visits.

## Close the site while you work on the printer

Press **Start maintenance** at the top of the admin page. Everyone then sees a page saying the 3D printer is under maintenance, instead of the sign-in page, the cameras and everything else. The admin page keeps working.

Press **End maintenance** when you're done. Pages people left open come back by themselves.

## Everyday jobs

Run these in the `printcam` folder (`cd ~/printcam` if you used the one line).

| I want to... | Command |
|---|---|
| Test the printer and cameras | `docker compose run --rm printcam check` |
| Set a new admin password | `docker compose run --rm printcam password` and then `docker compose restart` |
| Run the setup again | `docker compose run --rm printcam setup` and then `docker compose restart` |
| Change a setting | Edit `config/config.toml`, then `docker compose restart` |
| See what PrintCam is doing | `docker compose logs --tail 50` |
| Stop it | `docker compose down` |
| Update to the newest version | Run the [one line](#the-quick-way-one-line) again, or `git pull` and then `docker compose up -d --build` |
| Copy out all pictures, timelapses and PINs | `docker compose cp printcam:/data ./my-backup` |
| Remove it with everything it saved | `docker compose down -v` |

Every setting is explained in [config.example.toml](config.example.toml): timelapse speed, phone alerts, more cameras and so on.

## Something's not working

Start with this. It tests everything and says what's wrong:

```bash
docker compose run --rm printcam check
```

<details>
<summary><b>"permission denied" when I use docker</b></summary>

Log out and back in after installing Docker. If it still happens, put `sudo` in front of the command.
</details>

<details>
<summary><b>"port is already allocated" or "address already in use"</b></summary>

Another program is using that number. Open `compose.yaml` and change the number on the **left**, for example `"9090:8090"`. Then run `docker compose up -d` and use 9090 in the address.
</details>

<details>
<summary><b>It can't find my printer</b></summary>

- Is the printer switched on, and does Mainsail or Fluidd open?
- Use the number address (`192.168.1.50`), not a name ending in `.local`.
- If it says Moonraker wants an API key, you can add this computer to Moonraker instead. In Mainsail or Fluidd, open `moonraker.conf`, find `trusted_clients:` under `[authorization]`, and add the address of the computer running PrintCam on its own line, with a space or two in front. Save and restart Moonraker.
</details>

<details>
<summary><b>A camera says "Camera unavailable"</b></summary>

- Run the `check` command above. It tells you what the camera answered.
- Wrong password? If it contains symbols like `@` or `#`, they need [special spelling](docs/cameras.md#passwords-with-symbols).
- Does the camera send H.265 (also called HEVC)? Browsers can't play it. Switch the camera to H.264, or add `transcode = true` to that camera in `config/config.toml`.
</details>

<details>
<summary><b>The video is slow or jerky</b></summary>

- Webcam video has to be converted for browsers. On an older Raspberry Pi, lower the webcam's size and frame rate, or run PrintCam on a stronger computer.
- Away from home, everyone who's watching uses your **upload** speed. Lower the viewer limit on the admin page.
</details>

<details>
<summary><b>There's no 3D view</b></summary>

It appears shortly after a print starts. Big files can take a minute. It's drawn from the file on the printer, so it won't show for prints run from the printer's own SD card slot.
</details>

<details>
<summary><b>There's no timelapse</b></summary>

Timelapses are made when a print ends, and only if it ran for about 20 minutes or more.
</details>

<details>
<summary><b>I forgot the admin password</b></summary>

Set a new one:

```bash
docker compose run --rm printcam password
```

```bash
docker compose restart
```
</details>

Still stuck? [Open an issue](https://github.com/LordMephisto94/printcam/issues) and paste what `check` says. PrintCam hides camera passwords in its messages, but have a quick look before you post.

## Is it safe?

- **Nobody gets in without a PIN,** unless you turn on the [public page](#let-anyone-watch-for-a-few-minutes). After five wrong tries, that visitor has to wait 15 minutes.
- **PrintCam only reads from your printer.** It has no buttons that control it.
- **Your cameras are never exposed.** Viewers only ever talk to PrintCam.
- **The admin page** needs your password and refuses anyone from outside your home network. Never forward port 8091 on your router or put it behind a public address.
- **Your settings file holds passwords.** `config/config.toml` stays on your computer and git ignores it. Don't share it.
- **PrintCam keeps a visitor log** (name, time, IP address and device) for 90 days, so you can see who watched. The sign-in page tells visitors this.

Found a security problem? Please report it [privately](https://github.com/LordMephisto94/printcam/security/advisories/new), not in a public issue.

## How it works

```mermaid
flowchart LR
    C[Cameras] -->|video| P
    K[Printer<br>Klipper + Moonraker] -->|progress and G-code| P
    P[PrintCam] -->|port 8090, needs a PIN| F[Friends]
    P -->|port 8091, needs your password| Y[You]
```

PrintCam is a small Python program. [go2rtc](https://github.com/AlexxIT/go2rtc) fetches the video and [FFmpeg](https://ffmpeg.org) converts it and makes the timelapses. All three run inside one Docker container.

More guides: [cameras](docs/cameras.md), [watching from anywhere](docs/remote-access.md), [running it without Docker](docs/without-docker.md), [helping out](CONTRIBUTING.md).

## Licence

[MIT](LICENSE): use it, change it and share it freely. The video player in `printcam/static/video-rtc.js` comes from go2rtc, also under the [MIT licence](printcam/static/LICENSE-video-rtc.txt).

PrintCam isn't connected to the Klipper, Moonraker, Mainsail or Fluidd projects.
