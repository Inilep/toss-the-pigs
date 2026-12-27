# Plex dashboard

One page that shows, at a glance, how your Plex server is doing:

- **Whether anything is wrong**, with Plex, qBittorrent, Ombi, Radarr, Sonarr, Jackett or the disks
- **Who's watching what**, on which device, and whether Plex has to convert it
- **What's downloading**, how long it will take, and who asked for it
- **New requests in Ombi**, who made them, and how the approved ones are getting on
- **How much space is left**

The band across the top is the status light: black when all is well, yellow when something is worth a look,
red when something is broken.

![The dashboard, with three things to check, four people watching, seven downloads and four new requests](docs/screenshot.png)

It runs on your own server, behind a password, and refreshes every 5 seconds while it's open. It only looks: it
can't approve, delete or start anything. You need only the services you have; leave the others out.

## Set it up

Do this on the server Plex runs on, or on any computer at home that's always on. You need
[Docker](https://docs.docker.com/get-started/get-docker/) or [Python](https://www.python.org/downloads/) 3.11 or newer.

To get the files, choose **Code > Download ZIP** at the top of this repository's page on GitHub and unpack it. Everything
below happens in the folder `plex-dashboard`.

**On Windows, a script does the four steps below for you**, if the dashboard runs on the same PC as Plex and the others.
Install Python, move the folder to `C:\plex-dashboard`, open PowerShell and run this:

```powershell
powershell -ExecutionPolicy Bypass -File C:\plex-dashboard\setup.ps1
```

It finds your programs and their keys, and takes qBittorrent's password from Radarr or Sonarr if they know it. It asks for what
it can't find and for a new password for the dashboard. Then it starts the dashboard and opens it. You can run it again at any
time. If it leaves something out or doesn't work, follow the steps by hand:

**1. Fill in the settings.** Copy `.env.example` to a new file called `.env` and open it in a text editor. If you can't
see it, your computer hides files that start with a dot: press **Cmd+Shift+.** on a Mac or **Ctrl+H** on Linux. Choose a
password for the dashboard itself, `DASHBOARD_PASSWORD`, with at least 10 characters. It doesn't start without one. Then
add the services you have:

| | Address, for example | Where to find the key |
|---|---|---|
| Plex | `http://192.168.1.10:32400` | Sign in to Plex in a browser with the account that owns the server. Open any movie, choose **⋯ > Get Info > View XML**, and copy what follows `X-Plex-Token=` at the end of the address. Don't sign out of Plex there afterwards, because that cancels the token. ([Plex's own instructions](https://support.plex.tv/articles/204059436-finding-an-authentication-token-x-plex-token/)) |
| qBittorrent | `http://192.168.1.10:8080` | The user name and password you sign in with |
| Ombi | `http://192.168.1.10:3579` | **Settings > Configuration > General**, in the field **Api Key** |
| Radarr | `http://192.168.1.10:7878` | **Settings > General**, in the field **API Key** |
| Sonarr | `http://192.168.1.10:8989` | **Settings > General**, in the field **API Key** |
| Jackett | `http://192.168.1.10:9117` | Nothing, unless you set an admin password for Jackett. On Windows, first tick **External access** on Jackett's page and press **Apply server settings** |

Use your server's own address instead of `192.168.1.10`. With Docker, don't use `localhost`: inside a container that
means the container itself. These keys give full control over the services, so keep `.env` to yourself.

**2. Start it,** in that folder.

With Docker:

```sh
docker compose up -d --build
```

With Python on Linux or a Mac:

```sh
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python -m dashboard
```

With Python on Windows:

```bat
py -m venv .venv
.venv\Scripts\pip install -r requirements.txt
.venv\Scripts\python -m dashboard
```

**3. Open it** at `http://192.168.1.10:8484`, again with your server's address. If something isn't right yet, the page
says what and which setting to check. Settings are read at the start, so after changing `.env` run
`docker compose up -d` again, or stop the Python program and start it again.

If the page doesn't open at all, the dashboard couldn't start. With Docker, the last line of
`docker compose logs --tail 5` says why. With Python, it's in the window where you started it.

**4. Let it start by itself.** Docker does that after a reboot. With Python on Windows, use the Startup folder:

1. Press **Windows+R**, type `shell:startup` and press Enter.
2. In the folder that opens, make a new shortcut to `"C:\plex-dashboard\.venv\Scripts\python.exe" -m dashboard`, but with your
   own folder.
3. Open the shortcut's **Properties**. Set **Start in** to `C:\plex-dashboard`, again your own folder, and **Run** to
   **Minimized**.

It then starts when you sign in to Windows, as Plex does. To restart it, close its window and open the shortcut. On Linux or
a Mac, use whatever your system starts programs with.

## Open it away from home

### On your own domain

This is the way to go if something else, such as Ombi, is already on your domain. The dashboard becomes its neighbour, for example
at `dash.example.com`.

**First, check that the address you have now starts with `https://`** and opens without a warning. If it starts with
`http://`, set up HTTPS in your reverse proxy before you go on. Without it, anyone along the way can read your password.

**1. Add the name to your domain.** With Squarespace: open the domain, then **DNS > DNS Settings > Custom Records > Add
record**. Choose type **CNAME**, name `dash`, and as data the address you use for Ombi now, such as `ombi.example.com`.
It can take a day or two before the new name works everywhere.

**2. Tell your reverse proxy about it.** That's the program that already answers for Ombi. Add an entry next to Ombi's:

<details><summary><b>Nginx Proxy Manager</b></summary>

**Hosts > Proxy Hosts > Add Proxy Host**

- Domain Names: `dash.example.com`
- Scheme: `http`
- Forward Hostname / IP: `192.168.1.10`
- Forward Port: `8484`
- On the **SSL** tab: **Request a new SSL Certificate** and **Force SSL**
</details>

<details><summary><b>Caddy</b></summary>

```caddy
dash.example.com {
	reverse_proxy 192.168.1.10:8484
}
```

Then run `sudo systemctl reload caddy`, or with Docker `docker restart` and the name of Caddy's container. If that shows an
error or Ombi doesn't open any more, take the entry out again and repeat it.
</details>

<details><summary><b>nginx</b></summary>

First get a certificate for the new name, with the program that made Ombi's. With certbot:
`sudo certbot certonly --nginx -d dash.example.com`. If that fails, the new name probably isn't known everywhere yet, so
try again later. Once you have the certificate, add this:

```nginx
server {
    listen 443 ssl;
    server_name dash.example.com;
    ssl_certificate     /etc/letsencrypt/live/dash.example.com/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/dash.example.com/privkey.pem;

    location / {
        proxy_pass http://192.168.1.10:8484;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
    }
}
```

Then run `sudo nginx -t && sudo systemctl reload nginx`. If that shows an error, take the entry out again. With a faulty
entry, nginx won't start after the next reboot, and Ombi would be gone too.
</details>

<details><summary><b>Another one</b></summary>

Send `dash.example.com` to `http://192.168.1.10:8484`, the way Ombi's name is sent to Ombi. The proxy should pass on the
headers `X-Forwarded-For` and `X-Forwarded-Proto`, which most do by themselves. The dashboard uses them to tell visitors
apart when someone guesses passwords, and to keep the sign-in cookie to HTTPS.

A path such as `example.com/dash/` works too, as long as the proxy removes `/dash` before passing the request on.
</details>

Don't open port 8484 in your router. The reverse proxy is the only thing that needs to reach it.

**3. Check the new address** before you type the password there. `https://dash.example.com` has to open without a warning.
If it doesn't, there's no certificate yet, and `http://` would send your password unprotected. Usually the new name isn't
known everywhere yet, so try again later. In Nginx Proxy Manager, choose **Edit** at the entry and request the certificate
again on the **SSL** tab.

**4. Point the links somewhere useful.** "Open Radarr" and the other links lead to the addresses in `.env`, which only work at
home. For Plex and Ombi there's a better place:

```sh
PLEX_LINK=https://app.plex.tv/desktop
OMBI_LINK=https://ombi.example.com
```

Leave Radarr, Sonarr, qBittorrent and Jackett off the internet, and use their links at home.

### Without a domain

[Tailscale](https://tailscale.com/) connects your phone to your server as if you were at home. Install it on both, and open
`http://` followed by the server's Tailscale name and `:8484`. Nothing is visible to the rest of the internet.

### About the password

Each device stays signed in for 90 days after its last visit. After 5 wrong passwords a visitor has to wait 15 minutes.
Changing `DASHBOARD_PASSWORD` signs out every device, and so does adding or changing a service's key.

If you're told to wait without having typed a wrong one, a stranger may be guessing from many places at once. Devices that
are signed in carry on, and at home you can still sign in at `http://192.168.1.10:8484`.

## More settings

| Setting | What it does |
|---|---|
| `RADARR_LINK` and so on | Where the page's links lead, if that isn't the address in `RADARR_URL` |
| `QBITTORRENT_API_KEY` | An API key instead of the user name and password (qBittorrent 5.2 or newer, **Options > WebUI**) |
| `LOW_SPACE_GB` | Warn when a disk has less than this left. Normally a tenth of the disk, but at most 100 GB |
| `DASHBOARD_PORT` | Another port than 8484, with Python. With Docker, change the first number under `ports` in `compose.yaml` |
| `VERIFY_TLS=no` | Accept certificates that can't be checked, for services with a home-made one |

## Good to know

- **Short hiccups aren't reported.** A service has to miss two answers in a row. An indexer has to fail for over an hour,
  since most recover by themselves.
- **Stuck** means that no data arrived for 10 minutes. After a day it's listed as something to check.
- **A library disk that drops out** is reported within about six minutes. In two cases everything looks fine to Radarr, so
  the dashboard can't tell either: when it's one of several disks pooled into one, and when it breaks while Radarr runs in
  Docker.
- **"Converting"** isn't a fault. Plex does it when a device can't play a file as it is, and it's hard work for the server.
- **Poster pictures** of requests come from themoviedb.org, just as they do in Ombi itself.
- **New requests** take up to a minute to appear, or longer if Ombi is slow. Ombi can't save a request while it's reading out
  its list, so the dashboard doesn't ask it more often than that.
- **It keeps no history** and sends no alerts. While the page is open, the other services are asked every 5 to 60
  seconds. When it isn't, everything is asked every 5 minutes.

## Changing the code

```
dashboard/services/   one file for each service: asks for news and returns plain facts
dashboard/snapshot.py joins the facts and chooses every word on the page
dashboard/watcher.py  keeps the facts fresh in the background
dashboard/signin.py   the sign-in page
dashboard/static/     the page itself, without a build step
```

The tests run without any of the services. They use answers recorded from real ones.

```sh
pip install -r requirements.txt pytest
python -m pytest
```
