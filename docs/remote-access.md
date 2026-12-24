# Watching from anywhere

At first, PrintCam only works on your home network. Here are four ways to change that, easiest first.

| | Who can watch | What you need | Difficulty |
|---|---|---|---|
| [1. Tailscale](#1-tailscale-just-for-you) | You | A free account | Easy |
| [2. Tailscale Funnel](#2-tailscale-funnel-for-friends) | Anyone with the link and a PIN | A free account | Easy |
| [3. Cloudflare Tunnel](#3-cloudflare-tunnel) | Anyone with the link and a PIN | Your own domain name | Medium |
| [4. Your own server](#4-your-own-server) | Anyone with the link and a PIN | A rented server and a domain name | Hard |

**Whichever you choose:**

- Never share port **8091**. That's your admin page. Only ever share **8090**.
- You don't need to open any ports on your router.

## 1. Tailscale, just for you

Tailscale joins your devices into a private network, as if they were all at home.

1. Make an account at [tailscale.com](https://tailscale.com).
2. Install Tailscale on the computer running PrintCam and on your phone. Sign in to the same account on both.
3. On your phone, open `http://NAME:8090`, where NAME is that computer's name in the Tailscale app.

The admin page works this way too, at `http://NAME:8091`.

## 2. Tailscale Funnel, for friends

Funnel gives PrintCam a public `https://` address. Your friends don't need Tailscale, only the link and a PIN.

Set up Tailscale as above. Then, on the computer running PrintCam:

```bash
sudo tailscale funnel --bg 8090
```

The first time, it may give you a link to switch Funnel on. After that it shows your address, something like `https://my-computer.tail1234.ts.net`.

Add that address to `config/config.toml`, so it's included in the message you send with a PIN:

```toml
[viewers]
public_url = "https://my-computer.tail1234.ts.net"
```

Then run `docker compose restart`.

To stop sharing:

```bash
sudo tailscale funnel --bg 8090 off
```

Tailscale limits how fast Funnel can go, so it suits a few viewers rather than a crowd.

## 3. Cloudflare Tunnel

This gives you a tidy address like `printcam.example.com`. You need a domain name that uses Cloudflare.

> **Check the rules first.** Cloudflare's [terms](https://www.cloudflare.com/service-specific-terms-application-services/) limit sending video through its network on ordinary plans, and it may restrict accounts that send a lot. Read them and decide whether your use fits.

1. In Cloudflare's dashboard, create a tunnel and follow its steps to install `cloudflared` on the computer running PrintCam.
2. Add a public hostname to the tunnel, with the service `http://localhost:8090`.
3. Set `public_url` to your address, as in option 2, and run `docker compose restart`.

If you run `cloudflared` as a Docker container, `localhost` won't reach PrintCam. Use the computer's own address instead, and add the address `cloudflared` connects from to `trusted_proxies` (see below).

## 4. Your own server

For people who already run a server with nginx. Connect it to your home with a WireGuard tunnel, and let nginx pass visitors on. In this example, home is `10.0.0.2` inside the tunnel and the server is `10.0.0.1`.

```nginx
# This line goes outside any server block.
limit_req_zone $binary_remote_addr zone=printcam_login:1m rate=10r/m;

server {
    listen 443 ssl;
    server_name printcam.example.com;
    ssl_certificate     /etc/letsencrypt/live/printcam.example.com/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/printcam.example.com/privkey.pem;

    proxy_http_version 1.1;
    proxy_set_header Host $host;
    proxy_set_header X-Forwarded-For $remote_addr;
    proxy_set_header X-Forwarded-Proto https;
    proxy_set_header Upgrade $http_upgrade;
    proxy_set_header Connection "upgrade";
    proxy_buffering off;
    proxy_read_timeout 1h;

    location = /api/login {
        limit_req zone=printcam_login burst=5 nodelay;
        proxy_pass http://10.0.0.2:8090;
    }
    location / {
        proxy_pass http://10.0.0.2:8090;
    }
}
```

Then tell PrintCam to believe what the server says about visitors' addresses:

```toml
[advanced]
trusted_proxies = ["127.0.0.1", "::1", "172.31.255.1", "10.0.0.1"]
```

## Why "trusted proxies" matter

PrintCam locks out anyone who types five wrong PINs, going by their IP address. Behind a tunnel, every visitor seems to come from the tunnel itself, so one person's mistakes would lock out everybody. PrintCam therefore accepts the visitor's real address from the `X-Forwarded-For` header, but only when the tunnel is on its `trusted_proxies` list.

Tunnels running directly on the same computer (options 1 to 3) are on the list already. To check, sign in through the public address and look at **History** on the admin page: it should show the visitor's own address.
