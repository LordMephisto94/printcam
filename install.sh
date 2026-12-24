#!/bin/sh
# Installs PrintCam, or updates it if it's already here. Linux, Raspberry Pi and Mac.
#
#   curl -fsSL https://raw.githubusercontent.com/LordMephisto94/printcam/main/install.sh | sh
#
# What it does, in order:
#   1. Checks for Docker and git. If one is missing it asks before installing it.
#   2. Downloads PrintCam into a "printcam" folder in your home folder.
#   3. Asks about your printer and cameras (only the first time).
#   4. Starts PrintCam and shows you the addresses to open.
#
# To put it somewhere else, set PRINTCAM_DIR:  curl ... | PRINTCAM_DIR=/srv/printcam sh
set -eu

REPO=${PRINTCAM_REPO:-https://github.com/LordMephisto94/printcam.git}
DIR=${PRINTCAM_DIR:-$HOME/printcam}

say() { printf '\n%s\n' "$*"; }
stop() { printf '\nStopped: %s\n' "$*" >&2; exit 1; }
have() { command -v "$1" >/dev/null 2>&1; }

# The script itself arrives on standard input, so questions go to the terminal directly.
yes() {
  [ "$TTY" = 1 ] || return 1
  printf '%s [Y/n]: ' "$1" >/dev/tty
  read -r answer </dev/tty || return 1
  case "$answer" in '' | [Yy]*) return 0 ;; *) return 1 ;; esac
}

as_root() {
  if [ "$(id -u)" = 0 ]; then "$@"
  elif have sudo; then sudo "$@"
  else stop "this needs administrator rights, and sudo isn't installed. Run it again as root."
  fi
}

check_computer() {
  case "$(uname -s)" in
    Linux) OS=linux ;;
    Darwin) OS=mac ;;
    *) stop "this script is for Linux and Mac. On Windows, follow the steps in the README." ;;
  esac
  case "$(uname -m)" in
    x86_64 | amd64 | aarch64 | arm64) ;;
    *) stop "PrintCam needs a 64-bit system, and this one is $(uname -m)." ;;
  esac
  # A Raspberry Pi can run a 32-bit system on a 64-bit core.
  if [ "$OS" = linux ] && [ "$(getconf LONG_BIT 2>/dev/null || echo 64)" = 32 ]; then
    stop "this is a 32-bit system. PrintCam needs the 64-bit version of Raspberry Pi OS."
  fi
}

need_git() {
  # On a Mac without developer tools, git exists but only opens an installer.
  if [ "$OS" = mac ]; then
    xcode-select -p >/dev/null 2>&1 || stop "git is missing. Run  xcode-select --install  and then this again."
    return
  fi
  have git && return
  yes "git is needed to download PrintCam. Install it?" || stop "git is needed. Install it and run this again."
  if have apt-get; then as_root apt-get update -q && as_root apt-get install -yq git
  elif have dnf; then as_root dnf install -y git
  elif have pacman; then as_root pacman -S --needed --noconfirm git
  elif have zypper; then as_root zypper --non-interactive install git
  fi
  have git || stop "git couldn't be installed. Install it yourself and run this again."
}

need_docker() {
  if ! have docker; then
    if [ "$OS" = mac ] || grep -qi microsoft /proc/version 2>/dev/null; then
      stop "Docker is missing. Install Docker Desktop from https://www.docker.com/products/docker-desktop/ , start it, and run this again."
    fi
    say "Docker runs PrintCam, and it isn't on this computer yet."
    yes "Install it with Docker's own script (get.docker.com)? It may ask for your password." ||
      stop "Docker is needed. See step 1 in the README, then run this again."
    script=$(mktemp)
    curl -fsSL https://get.docker.com -o "$script" || stop "couldn't download Docker's script. Is the internet working?"
    as_root sh "$script" || stop "Docker's script couldn't install it here. See https://docs.docker.com/engine/install/ and then run this again."
    rm -f "$script"
    if [ "$(id -u)" != 0 ]; then
      as_root usermod -aG docker "$(id -un)"
      NEW_GROUP=1
    fi
  fi
  # $DOCKER is left unquoted on purpose further down: it can be two words.
  if docker info >/dev/null 2>&1; then DOCKER=docker
  elif [ "$OS" = mac ]; then stop "Docker isn't running. Start Docker Desktop and run this again."
  else
    say "Your user can't use Docker directly yet, so I'll use sudo. It may ask for your password."
    as_root docker info >/dev/null 2>&1 || {
      if have systemctl; then as_root systemctl start docker || true; fi
      as_root docker info >/dev/null 2>&1 || stop "Docker is installed but isn't running. Start it (or restart the computer) and run this again."
    }
    DOCKER=docker
    [ "$(id -u)" = 0 ] || DOCKER="sudo docker"
  fi
  $DOCKER compose version >/dev/null 2>&1 ||
    stop "this Docker is missing its 'compose' part. See https://docs.docker.com/compose/install/linux/ and then run this again."
}

download() {
  if [ -d "$DIR/.git" ] && [ -f "$DIR/printcam/app.py" ]; then
    say "PrintCam is already in $DIR. Getting the newest version."
    git -C "$DIR" pull --ff-only ||
      stop "the update didn't go in. If you changed files other than config/config.toml, see what git says above."
  elif [ -e "$DIR" ] && [ -n "$(ls -A "$DIR" 2>/dev/null)" ]; then
    stop "$DIR already exists and I didn't put it there. Move it, or choose another folder with PRINTCAM_DIR."
  else
    say "Downloading PrintCam into $DIR"
    git clone --quiet "$REPO" "$DIR" || stop "the download didn't work. Is the internet working?"
  fi
  cd "$DIR"
}

my_address() {
  if [ "$OS" = mac ]; then ipconfig getifaddr en0 2>/dev/null || ipconfig getifaddr en1 2>/dev/null || true
  else hostname -I 2>/dev/null | cut -d' ' -f1
  fi
}

main() {
  # Opening it is the only sure test: the file exists even with no terminal attached.
  if (: </dev/tty) 2>/dev/null; then TTY=1; else TTY=0; fi
  NEW_GROUP=0
  check_computer
  need_git
  need_docker
  download

  say "Building PrintCam. The first time takes a few minutes."
  $DOCKER compose build || stop "the build didn't work. The reason is just above."

  if [ ! -f config/config.toml ]; then
    [ "$TTY" = 1 ] || stop "there's no terminal to ask questions in. Run this to finish:  cd $DIR && $DOCKER compose run --rm printcam setup && $DOCKER compose up -d"
    echo
    $DOCKER compose run --rm -e PRINTCAM_INSTALLER=1 printcam setup </dev/tty ||
      stop "the setup didn't finish. Run the same line again to carry on from here."
    [ -f config/config.toml ] || stop "the setup didn't save anything. Run the same line again to try once more."
  fi

  say "Starting PrintCam"
  $DOCKER compose up -d ||
    stop "it couldn't start. If it says a port is already in use, change the number on the left in $DIR/compose.yaml and run the same line again."
  i=0
  until [ "$($DOCKER inspect -f '{{.State.Health.Status}}' printcam 2>/dev/null)" = healthy ]; do
    i=$((i + 1))
    [ "$i" -lt 60 ] || stop "PrintCam started but isn't answering. See why with:  cd $DIR && $DOCKER compose logs --tail 50"
    sleep 1
  done

  # The ports in use, in case compose.yaml was changed.
  watch=$($DOCKER compose port printcam 8090 | sed 's/.*://')
  admin=$($DOCKER compose port printcam 8091 | sed 's/.*://')
  ip=$(my_address)
  say "PrintCam is running."
  echo
  echo "  Admin page, to make PINs:   http://localhost:$admin"
  echo "  Watch page, for friends:    http://localhost:$watch"
  if [ -n "$ip" ]; then
    echo
    echo "  From another device at home:"
    echo "  Admin page:                 http://$ip:$admin"
    echo "  Watch page:                 http://$ip:$watch"
  fi
  echo
  echo "Sign in to the admin page with your admin password and make your first PIN."
  echo "PrintCam lives in $DIR. To update it later, run the same line again."
  if [ "$NEW_GROUP" = 1 ]; then
    echo "Before you use docker commands yourself, log out and back in once."
  elif [ "$DOCKER" != docker ]; then
    echo "When the README shows a docker command, put sudo in front of it."
  fi
}

# Last line on purpose: if the download is cut short, nothing runs.
main
