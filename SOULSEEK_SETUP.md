# Soulseek Setup (lossless via slskd + Google Drive library)

This runs Freedify on an always-on machine (e.g. a laptop) with
[slskd](https://github.com/slskd/slskd), a headless Soulseek client. When you
play a track that isn't in your library, Freedify searches Soulseek, picks the
best FLAC, downloads it, tags it, and files it into your Library. Every later
play comes straight from the Library.

```
phone / browser ──Tailscale──▶ Freedify (laptop) ──API──▶ slskd ──▶ Soulseek peers
                                    │
                                    └──▶ Library folder = rclone mount of Google Drive
                                         (small local cache, everything else in Drive)
```

## What to expect

- **First play is not instant.** Downloads come from other people's computers.
  A popular track with a fast peer takes a few seconds; others take minutes.
  Freedify waits ~28 s, then skips with *"still downloading from Soulseek — it
  will play instantly next time"* while the download finishes in the background.
- **Second play is instant** (served from the Library with seeking).
- **Coverage** is very good for popular music, patchy for new or obscure releases.
- **Not sharing:** slskd shares nothing unless you configure shares. Some
  Soulseek users refuse uploads to accounts that share nothing; Freedify just
  moves on to the next peer.

## 1. slskd

Run it with Docker (below) or the
[native release](https://github.com/slskd/slskd/releases) for your OS with the
same settings as environment variables.

Create a **new** Soulseek account by just picking a username/password here —
Soulseek registers it on first login. Generate a random API key of 16+ characters
(e.g. `openssl rand -hex 24`).

`docker-compose.yml` for slskd (in its own folder):

```yaml
services:
  slskd:
    image: slskd/slskd:latest
    container_name: slskd
    restart: unless-stopped
    user: 1000:1000                 # your user id, so Freedify can delete finished files
    ports:
      - "127.0.0.1:5030:5030"       # web UI / API — only reachable from this machine
      - "50300:50300"               # Soulseek peer connections
    environment:
      - SLSKD_SLSK_USERNAME=pick-a-username
      - SLSKD_SLSK_PASSWORD=pick-a-password
      - SLSKD_API_KEY=your-random-api-key
      - SLSKD_USERNAME=admin        # web UI login
      - SLSKD_PASSWORD=change-me
    volumes:
      - ./app:/app
      - /home/you/slskd-downloads:/app/downloads   # Freedify reads finished files here
```

Open http://localhost:5030, log in, and confirm it says connected. Leave
**Shares** empty.

`/home/you/slskd-downloads` is only a staging area: Freedify moves every finished
file into the Library and deletes it here, so it stays small. Keep it on the
laptop's own disk (not in Drive).

## 2. Google Drive as the library (rclone)

[rclone](https://rclone.org/) makes a Google Drive folder look like a local
folder, keeping only recently used files on the laptop.

1. Install rclone, plus the FUSE layer for your OS:
   - **Windows:** [WinFsp](https://winfsp.dev/)
   - **macOS:** [macFUSE](https://osxfuse.github.io/) or FUSE-T
   - **Linux:** `fuse3` from your package manager
2. `rclone config` → new remote → name it `gdrive` → type `drive` → follow the
   browser sign-in. Use scope `drive` (full) or `drive.file`.
3. Mount it (create the folder `Freedify` in Drive first):

```bash
rclone mount gdrive:Freedify ~/FreedifyLibrary --vfs-cache-mode full --vfs-cache-max-size 15G --vfs-cache-max-age 720h --dir-cache-time 72h --vfs-read-chunk-size 32M
```

   On Windows use a drive letter instead of `~/FreedifyLibrary`, e.g. `M:`.

`--vfs-cache-max-size 15G` caps the laptop's disk use at about 15 GB; older files
are evicted and streamed back from Drive when played (a short delay on first
byte, seeking works). New downloads upload to Drive in the background.

Run the mount at startup (Task Scheduler / launchd / systemd) so it is ready
before Freedify starts.

## 3. Freedify on the laptop

Run Freedify directly with Python (Docker Desktop on Mac/Windows often can't see
an rclone mount):

```bash
git clone https://github.com/BioHapHazard/Freedify.git
```

```bash
cd Freedify && pip install -r app/requirements.txt
```

Add to `.env`:

```bash
SLSKD_URL=http://localhost:5030
SLSKD_API_KEY=your-random-api-key
SLSKD_DOWNLOADS_DIR=/home/you/slskd-downloads
SOULSEEK_MODE=only
CACHE_DIR=/home/you/FreedifyLibrary
LIBRARY_MODE=true
```

Start it:

```bash
python -m uvicorn app.main:app --host 0.0.0.0 --port 8000
```

Check http://localhost:8000/api/soulseek/health — it should report
`"connected": true, "logged_in": true`.

Settings:

| Variable | Default | Meaning |
| --- | --- | --- |
| `SOULSEEK_MODE` | `only` | `only`: Soulseek is the sole source. `first`: try Soulseek, then the Tidal/Qobuz proxies. `fallback`: proxies first. |
| `SOULSEEK_WAIT_SECONDS` | `28` | How long a play waits before skipping (the player gives up at 35 s). |
| `SOULSEEK_MAX_FETCH_MINUTES` | `20` | Background downloads give up after this. |

## 4. Listening away from home

Install [Tailscale](https://tailscale.com/) on the laptop and your phone, then
open `http://<laptop-name>:8000` on the phone. Nothing is exposed to the public
internet.

Keep the laptop plugged in with sleep disabled.

## How a track is chosen

For each search, Freedify only considers FLAC files that:

- contain every word of the title in the file name, and the artist or album
  somewhere in the folder path;
- are within 3 s of the expected length (from Deezer's metadata);
- aren't a different version (live, remix, instrumental, edit…) unless you asked
  for one;
- have a plausible lossless bitrate (≥ 250 kbps).

Among those it prefers peers with a free upload slot, short queues and fast
uploads; 24-bit files when Hi-Res mode is on, 16-bit otherwise. If a peer
doesn't start within 20 s or stalls, it tries the next one (up to 4 peers, then
an artist + album search). The downloaded file is checked to be a valid FLAC of
the right length before it's kept.

Fake FLACs (MP3s converted to FLAC) can't be detected from file size alone, so
an occasional one may slip through.
