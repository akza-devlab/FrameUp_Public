# Frame Ambient

A Samsung Frame TV that shows art most of the day and switches to a calm,
glanceable briefing during the hours you choose: weather, what to wear, today's
events, what is coming up, and short messages from your agent.

![The briefing screen](docs/briefing.png)

It has four small parts:

| Part | Runs on | What it does |
| --- | --- | --- |
| `backend/` | Any server (VPS, NAS, Pi) | FastAPI service. Collects weather and calendars, stores messages, reminders and settings, and serves one JSON feed. |
| `dashboard/` | The TV | Tizen web app that draws the briefing from the feed. |
| `controller/` | An always-on device at home | Switches the TV between Art Mode and the dashboard on schedule, over the local network. |
| `control/` | Your phone's browser | Web app to manage schedule, content, messages and tokens. Served by the backend at `/control`. |

The TV and controller only ever call the backend, and the controller makes
outbound calls only, so nothing at home needs an open port.

Not affiliated with or endorsed by Samsung. The Frame is a trademark of Samsung Electronics.

## Try it in two minutes (no TV needed)

```bash
cd backend
pip install -r requirements.txt
FRAME_DEMO=1 FRAME_ADMIN_TOKEN=admin uvicorn app.main:app --port 8000
```

Open <http://localhost:8000/control/>, sign in with `admin`, and use **Preview**.
`FRAME_DEMO=1` fills in sample weather and events so every panel has content.

## Set it up for real

**What you need:**

- A Samsung Frame TV (tried on a 2025 model; the TV library targets 2021 and later).
- A server reachable over HTTPS for the backend: a small VPS, or a NAS or Pi at home behind
  Cloudflare Tunnel. Docker makes it one command.
- An always-on machine on the TV's home network for the controller (a Pi, NAS, home server,
  or a computer with Docker that stays on).
- Once, for installing the dashboard: a computer on the same network with Tizen Studio and a
  free Samsung account for the signing certificate.
- Optional: secret ICS links for your calendars, and a Discord bot for posting from Discord.

Then follow the three steps in order: the backend first (it hands out the tokens the other
two need), then the dashboard on the TV, then the controller.

### 1. Backend

```bash
mkdir -p data && cp config.example.yaml data/config.yaml   # edit location, language, windows
sudo chown -R 10001 data                  # Linux only: the container runs as user 10001
docker compose up -d --build
docker compose logs frame | grep token    # the admin token, printed once on first start
```

Put HTTPS in front of port 8000 (Cloudflare Tunnel, Caddy, nginx). The control
app signs in with the admin token; for extra protection put `/control` behind
Cloudflare Access or similar. Set `FRAME_ADMIN_TOKEN`, `FRAME_TV_TOKEN`,
`FRAME_CONTROLLER_TOKEN` and `FRAME_AGENT_TOKEN` in `.env` to choose the tokens
yourself; otherwise they are generated, and the control app shows them under
**Settings → Tokens**, where each can be rotated.

The backend limits request bodies to 256 KB and sends its own security headers
(a strict Content-Security-Policy, `nosniff`, no referrer, no framing by other
sites, and HSTS when it is reached over HTTPS), so it is protected behind any
proxy. Calendar links must point to public addresses: links to the server's own
network are refused.

| Setting | Meaning |
| --- | --- |
| `FRAME_ADMIN_TOKEN`, `FRAME_TV_TOKEN`, `FRAME_CONTROLLER_TOKEN`, `FRAME_AGENT_TOKEN` | Optional fixed tokens, one per role |
| `FRAME_DB` | Path of the SQLite database. `/data/frame.db` in Docker, `frame.db` otherwise |
| `FRAME_CONFIG` | Path of the first-start `config.yaml`. `/data/config.yaml` in Docker |
| `FRAME_DEMO` | `1` fills in sample weather and events, for trying it out |

Upgrading from a version before the containers ran as an ordinary user: on
Linux, run `sudo chown -R 10001 data` once before `docker compose up -d --build`.

**Backups, deploys and monitoring.** `scripts/backup.sh` takes a consistent copy
of the database while the app runs (keep 30; run it nightly from cron and include
`backups/` in an offsite backup, since it holds the tokens and calendar links);
`scripts/backup.sh restore <file>` checks a copy before it replaces anything.
`scripts/deploy.sh [commit]` (with `FRAME_HOST` and `FRAME_DIR` set, or in a
git-ignored `.deploy` file) backs up, ships the committed files, rebuilds and
waits for the health check; to roll back, run it with the commit it names. Point
an uptime monitor at `/healthz` (the backend) and `/healthz/controller`, which
fails once the controller at home has been quiet for ten minutes.

Calendars are read through secret ICS links (Google, iCloud, Microsoft 365 and
Nextcloud can all publish one), added under **Content → Calendars**. Each link
is checked when added: a green tick shows it works, with the calendar's own name
and how many events fall in the next 30 days. Google's secret ICS feed can take
from minutes to hours to include new events; **Check again** reads the link
afresh. Weather comes from Open-Meteo and needs no key.

### 2. Dashboard on the TV

You need a computer on the same network as the TV. Give the TV a fixed address
in your router first.

**Developer Mode on the TV**

1. Open **Apps** and enter `12345` (with the remote's **123** button, or the
   number pad in the SmartThings app). Switch **Developer Mode** on and enter your
   computer's IP address as **Host PC IP**.
2. Restart the TV properly: **pull the power plug for a minute**. Holding the
   remote's power button is not always enough, and a Frame that only goes to Art
   Mode does not restart at all. **Apps** then shows "Develop mode" at the top.
3. Check that the TV is listening (both should succeed):

```bash
curl -s http://<tv-ip>:8001/api/v2/ | grep -E 'developerMode|developerIP'   # "1" and your computer's IP
nc -z <tv-ip> 26101 && echo open
```

If port 26101 stays closed while `developerMode` is `"1"`, run the TV's
**Settings → Support → Software Update** and pull the plug again; 2025 models
needed both.

**Tizen Studio on the computer**

1. Install [Tizen Studio](https://developer.samsung.com/smarttv/develop/getting-started/setting-up-sdk/installing-tv-sdk.html).
   In its Package Manager, under **Extension SDK → Extras**, install only
   **TV Extensions Tools** and **Samsung Certificate Extension**. The platform
   SDKs on the Main SDK tab are not needed.
2. Put its tools on your PATH (macOS, default install folder):

```bash
echo 'export PATH="$HOME/tizen-studio/tools:$HOME/tizen-studio/tools/ide/bin:$PATH"' >> ~/.zshrc && source ~/.zshrc
```

3. Connect to the TV and check it is listed:

```bash
sdb connect <tv-ip>:26101
sdb devices
```

4. Create the certificate while the TV is connected: Tizen Studio →
   **Tools → Certificate Manager → +**, choose **Samsung**, then **TV**, sign in
   with a Samsung account, and create a new author certificate. On the
   distributor step keep **Public**; the TV's DUID fills in from the connected TV.
   Note the profile name and keep the passwords: reinstalling later needs the
   same certificate.

**Install**

```bash
scripts/install-tv.sh <tv-ip> https://frame.example.org <tv-token> <profile-name>
tizen run -p FrmAmbnt01.FrameAmbient -t <device name from sdb devices>   # start it once
```

Developer Mode must stay on, and some firmware updates remove sideloaded apps.
Running the script again puts it back; the controller reports when the app is missing.
The script writes the dashboard's `config.js` itself; to package the app another
way, copy `dashboard/config.example.js` to `dashboard/config.js` and fill it in.

### 3. Controller at home

The controller needs a machine that stays on and is on the TV's network: a
home server, NAS, Raspberry Pi, or a computer for a start. With Docker:

```bash
cd controller
cp config.example.yaml config.yaml                  # backend URL and the TV's address
echo "FRAME_CONTROLLER_TOKEN=<controller-token>" > .env
docker compose run --rm controller --state          # prints what the TV reports
docker compose run --rm controller --once --dry-run # what it would do now
docker compose up -d                                # keep it running
```

If the TV asks to **Allow** a connection, accept it once; the pairing is kept in
`controller/data/`. To move the controller to another machine, copy the
`controller/` folder with `config.yaml`, `.env` and `data/` and run
`docker compose up -d` there. On a Linux host, make the folder writable for the
container's user first (`sudo chown -R 10001 data`), and `network_mode: host`
lets `wake_on_lan` reach a fully-off TV.

Without Docker:

```bash
cd controller
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/python controller.py --state
.venv/bin/python controller.py --dry-run
```

and install `frame-controller.service` to keep it running. `--mock` runs it
against a simulated TV.

The control app's **Home** tab shows what the controller last saw ("TV is in
Art Mode", "TV is showing the dashboard"). Its buttons show the briefing for 15,
30 or 60 minutes or until you switch back, return to art, hide today, or turn
on guest mode; the TV follows within about a minute.

## How it behaves

- **Ambient**: art, outside briefing windows. By default the FrameUp app shows your own
  pictures full screen (Art tab, "Where art shows: In the FrameUp app"), so the TV stays
  in the app all day. Or Samsung's own Art Mode ("In Samsung's Art Mode"), with your
  pictures sent there; see Art rotation.
- **Briefing**: the dashboard, in each window you define. A window chooses its days, its panels, and whether it shows today or tomorrow.
- **Briefing as art** (optional, setting "Show the briefing as"): instead of the
  app, the backend draws the briefing to a 3840x2160 picture (`GET /v1/briefing.png`,
  needs Chromium on the server, or `FRAME_CHROMIUM`; `FRAME_RENDER_URL` if the backend
  is not at `http://127.0.0.1:8000`). The controller uploads it as art, shows it, and
  afterwards shows the earlier art again and deletes its pictures. It uploads only when
  the content changed and not more often than "least time between uploads" (default 30
  min). **Never run on a real TV**: only tested against a simulated one. Alerts still use the app.
- **Alert**: one high-priority message shown large. Off by default, limited to the alert hours.
- **Off**: quiet hours.

The controller never interrupts someone watching TV: if a streaming app or an
HDMI input is active when a window starts, that window is skipped. After a
power cut it puts the TV back in the right mode. If it cannot reach the backend
for an hour it returns to art; until then it follows the last schedule it saw.

On the remote: **Back** returns to art for the rest of the window, **OK**
dismisses the top message, and a long press of **OK** hides briefings until tomorrow.

## Post a message from an agent

```bash
curl -X POST https://frame.example.org/v1/messages \
  -H "Authorization: Bearer $FRAME_AGENT_TOKEN" -H "Content-Type: application/json" \
  -d '{"text": "Pick up the dry cleaning before 18:00.", "priority": "normal", "source": "Assistant"}'
```

Or from a shell: `FRAME_URL=https://frame.example.org FRAME_AGENT_TOKEN=... scripts/post-message.sh "Text" [low|normal|high]`.

`source` is the name shown with the message (up to 40 characters; "agent" if
left out). Messages written in the control app use the name typed in its
**From** field. Text is limited to 140 characters. Priority is `low`, `normal` or `high`. Without
`expires_at` a message lasts until the end of the day. `GET /v1/messages/{id}`
shows whether it was dismissed. The agent token can also manage reminders
(`/v1/reminders`) and switch guest mode. Interactive API docs are at `/docs`.

## Post from Discord

`bridges/discord/` is a small bot that turns Discord posts into messages on
the screen, shown with the source "Discord". Write in its channel, or use
`/frame post`, `/frame list` and `/frame dismiss` anywhere in the server.

```text
Dinner is in the oven                     → normal, until the end of the day
!high Leaving late, start without me      → high priority (!low for low)
Bins out tonight until 22:00              → hidden after 22:00 ("bis 22 Uhr" works too)
```

The bot reacts with ✅ once the backend has accepted the message and replies
with the reason otherwise (for example, longer than 140 characters). Only the
Discord users on its allow-list are accepted, because everything posted
appears on a screen anyone in the room can read; others get ⛔ and nothing is sent.

**Create the Discord app**

1. At <https://discord.com/developers/applications> choose **New Application**, open **Bot**, and **Reset Token** to copy the bot token.
2. Under **Bot → Privileged Gateway Intents** switch on **Message Content Intent**. It is needed only for the channel; the slash commands work without it.
3. Under **OAuth2 → URL Generator** tick the scopes `bot` and `applications.commands`, and the permissions **View Channels**, **Send Messages**, **Read Message History** and **Add Reactions**. Open the URL to add the bot to your server.
4. In Discord turn on **Settings → Advanced → Developer Mode**, then right-click to **Copy ID** of the channel, the server and each person allowed to post.

**Run it** with these in `.env` next to `docker-compose.yml`:

| Variable | Meaning |
| --- | --- |
| `DISCORD_TOKEN` | Bot token from step 1 |
| `DISCORD_ALLOWED_USERS` | Discord user IDs allowed to post, comma-separated |
| `DISCORD_CHANNEL_ID` | Channel where every post becomes a message. Leave out to use only `/frame` |
| `DISCORD_GUILD_ID` | Optional server ID: slash commands appear at once instead of within an hour |
| `FRAME_AGENT_TOKEN` | The backend's agent token |
| `FRAME_BACKEND` | Backend URL. Set to `http://frame:8000` by Docker Compose |
| `FRAME_TZ` | Timezone for `until`, default `Europe/Vienna` |

```bash
docker compose --profile discord up -d --build
```

Without Docker: `pip install -r bridges/discord/requirements.txt`, export the
variables, and run `python bridges/discord/bot.py`.

## API

| Method and path | Token | Purpose |
| --- | --- | --- |
| `GET /v1/feed` | tv | Everything the screen shows |
| `GET /v1/schedule` | controller | Flat timeline of modes for the next 48 hours |
| `GET /v1/briefing.png` | controller | The briefing as a picture (ETag; 304 when unchanged) |
| `POST /v1/heartbeat` | controller | TV state and last action |
| `POST /v1/messages`, `GET /v1/messages[/{id}]` | agent | Post and read back messages |
| `POST /v1/messages/{id}/dismiss` | tv, agent | Dismiss one |
| `GET POST PATCH DELETE /v1/reminders` | agent | Reminders |
| `POST /v1/override` | admin (tv: `art`, `hide_today`; agent: guest mode) | Show now (`show` for some minutes, `pin` until back to art), back to art, hide today, guest mode |
| `GET PUT /v1/settings`, `GET /v1/status`, `GET /v1/preview`, `/v1/tokens` | admin | Control app |
| `POST /v1/calendars/check` | admin | Whether an ICS link can be read (`fresh: true` skips the five-minute cache) |
| `POST /v1/art?name=…`, `GET /v1/art`, `PATCH DELETE /v1/art/{id}` | admin | Art images: upload (the request body is the JPEG or PNG itself, up to 12 MB), list, set `in_rotation` or the name, delete |
| `GET /v1/art/current`, `GET /v1/art/{id}/file` | controller | The picture that should show now (`id` is null if none) and its file |
| `GET /v1/art/{id}/file` | tv | The picture the feed names in `art` (when the app shows art) |
| `PUT GET /v1/art/{id}/thumb` | admin | The control app's small copy of a picture (a JPEG of at most 1024 pixels a side and 200 KB, made on the phone) |
| `GET /healthz`, `GET /healthz/controller` | none | The backend is up; the controller has checked in within ten minutes (503 if not) |

The admin token may call everything.

## Art rotation

In the control app's **Art** tab you add pictures from your phone (they are shrunk
to screen size there), tick which are **in rotation**, and set how often and in
which order (in turn or shuffled) they change. The backend stores them in `art/`
next to the database (`FRAME_ART_DIR` to move it), at most 100, rewritten
without camera or location data. Which picture is due depends only on the clock.

**Where art shows** is a choice in the same tab:

- **In the FrameUp app** (default): between briefings the dashboard shows the due
  picture full screen (the feed names it in `art`) and cross-fades to the next. The
  controller keeps the app open: when the TV sits in Samsung's Art Mode it opens the
  app; it leaves a TV in use or in standby alone. In quiet hours it switches to
  Samsung's Art Mode, as before. Back on the remote during a briefing returns to the
  pictures. The TV stays in normal mode, so it uses more power than Art Mode; if the
  TV switches itself off after some hours without the remote, turn off that eco setting.
- **In Samsung's Art Mode**: the controller switches the TV to its own Art Mode and,
  while it is there and the schedule wants art, uploads the due picture to the Frame
  once (it remembers what it sent in `art_state_file`, so keep that on the `data/`
  volume) and selects it. `manage_art: false` in the controller's `config.yaml` stops
  the uploads. It does nothing while another app or input is on, during a briefing,
  in quiet hours or with `--dry-run`. Pictures removed in the control app stay in the
  Frame's own art list; remove them on the TV. **This part has not been run on a real
  TV yet**; try `--once` with a single picture first.

## Privacy

The screen is treated as visible to anyone in the room. Events marked private
show as "Busy" with the time only; events containing a hide word are dropped;
places, descriptions, attendees and links never leave the server. Guest mode
shows only the time, weather and clothing, and holds back alerts.

**What leaves your server, and to whom:**

| Service | Receives |
| --- | --- |
| Open-Meteo | The location rounded to about a kilometre, for the forecast. The town search in the control app goes from your phone straight to Open-Meteo's geocoding. |
| Your calendar providers | A request for each ICS link every five minutes. |
| Discord (only if you run the bridge) | What allowed people post there. |
| Your host and any proxy in front (Cloudflare, for example) | All traffic to the backend, over HTTPS. |

No analytics, cookies or third-party scripts; the backend's CSP blocks them.

**How long things are kept:** messages 30 days after they expire, then deleted;
reminders until you delete them; calendar events five minutes in memory, never
on disk; the TV's state only as its latest reading. The database lives in
`data/` on your server: back it up if you want to keep settings and messages.

## Tests

```bash
(cd backend && pytest) && (cd controller && pytest) && (cd bridges/discord && pytest)
```

## Not built yet

Push notifications and the mobile app, and an LLM rewrite of the clothing line.

## Limits to know about

- TV control uses the unofficial local API through [samsungtvws](https://github.com/NickWaterton/samsung-tv-ws-api). It has been tried on a 2025 Frame; the library targets 2021 and later. Samsung does not support it and firmware updates can break it.
- The dashboard runs in normal TV mode, so the panel uses full power and Art Mode's light sensor does not apply while a briefing is showing.
- The dashboard is written for the Chromium 76 engine found in 2021 models; newer Frames have newer engines.

## License

MIT, see [LICENSE](LICENSE).
