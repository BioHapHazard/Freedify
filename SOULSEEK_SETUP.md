# Soulseek Setup on a Mac (lossless via slskd + Google Drive library)

Freedify runs on an always-on Mac with [slskd](https://github.com/slskd/slskd), a
Soulseek client. When you play a track that isn't in your library, Freedify
searches Soulseek, picks the best FLAC, downloads it, tags it, and files it into
your Library, which lives in Google Drive. Later plays come straight from the
Library.

```
phone / browser ──Tailscale──▶ Freedify (Mac) ──▶ slskd ──▶ Soulseek peers
                                    │
                                    └──▶ ~/FreedifyLibrary = Google Drive folder (rclone)
                                         only ~15 GB of recent tracks kept on the Mac
```

## What to expect

- **First play is not instant.** Downloads come from other people's computers.
  A popular track from a fast peer takes seconds; others take minutes. Freedify
  waits ~28 s, then skips with *"still downloading from Soulseek, it will play
  instantly next time"* while the download finishes in the background.
- **Second play is instant**, with seeking.
- **Coverage** is very good for popular music, patchy for new or obscure releases.
- **Nothing is shared.** Some Soulseek users refuse uploads to accounts that share
  nothing; Freedify just moves on to the next peer.

## 1. Before you start

1. Install [Homebrew](https://brew.sh), then Python and ffmpeg:

   ```bash
   brew install python@3.13 ffmpeg
   ```

2. Put Freedify in your home folder (**not** in Documents, Desktop or Downloads:
   macOS blocks background services from those folders):

   ```bash
   git clone https://github.com/BioHapHazard/Freedify.git ~/Freedify
   ```

3. Install [Tailscale](https://tailscale.com/download) on the Mac and on your phone,
   signed in to the same account (for listening away from home).

## 2. Run the installer

```bash
bash ~/Freedify/macos/install.sh
```

It asks for two things:

- **A new Soulseek username and password.** Make them up; Soulseek creates the
  account on first login. If the name is already taken, login fails and the
  installer tells you how to change it.
- **Google sign-in.** A browser window opens; sign in to the account with your
  5 TB of storage. rclone only gets access to files it creates itself (the
  `drive.file` permission), not the rest of your Drive.

It then installs and starts three background services that also start at every
login and restart if they stop:

| Service | What it is | Where |
| --- | --- | --- |
| `com.freedify.slskd` | Soulseek client, nothing shared, web UI on `http://127.0.0.1:5030` (this Mac only) | `~/.freedify/slskd`, settings in `~/.local/share/slskd/slskd.yml` |
| `com.freedify.library` | Google Drive folder `Freedify` mounted at `~/FreedifyLibrary` with `rclone nfsmount` (uses macOS's built-in NFS, so no macFUSE or security changes) | `~/.freedify/bin/rclone` |
| `com.freedify.server` | Freedify on port 8000, started only once the library is mounted | `~/Freedify` |

Downloads are staged in `~/slskd-downloads` and moved into the Library as soon
as they finish. The installer fills in Freedify's `.env` (keeping anything you
already have there) and is safe to re-run.

When it finishes it checks that Freedify is up and slskd is logged in. Open
**http://localhost:8000** and play something.

If macOS asks whether **slskd** or **python** may accept incoming connections,
click **Allow**.

## 3. Keep the Mac awake

Background services only run while you're logged in and the Mac is awake.

- **System Settings → Battery → Options →** turn on *Prevent automatic sleeping
  on power adapter when the display is off*, and keep it plugged in.
- **Closing the lid puts a MacBook to sleep** unless an external display is
  connected. To keep it awake with the lid closed:

  ```bash
  sudo pmset -a disablesleep 1
  ```

  (`sudo pmset -a disablesleep 0` undoes it.) This setting isn't in Apple's
  documentation; it works on most recent MacBooks, but check that the Mac
  doesn't run hot with the lid shut.
- **After a restart (e.g. a macOS update), log in once.** The services start at
  login, and FileVault prevents automatic login.

## 4. Listening on your phone

With Tailscale on both devices, open `http://<mac-name>:8000` on the phone
(the Mac's name is shown in the Tailscale app). Add it to your home screen for
an app-like player. Nothing is exposed to the public internet.

Freedify also answers on your home Wi-Fi at `http://<mac-name>.local:8000`. It
has no login, so anyone on that network can use it.

## Day to day

| To… | Run |
| --- | --- |
| Check Soulseek is connected | `curl http://127.0.0.1:8000/api/soulseek/health` |
| See logs | `open ~/Library/Logs/Freedify` |
| Restart Freedify (e.g. after `git pull`) | `launchctl kickstart -k gui/$(id -u)/com.freedify.server` |
| Restart slskd (e.g. after editing `slskd.yml`) | `launchctl kickstart -k gui/$(id -u)/com.freedify.slskd` |
| Remove the services | `bash ~/Freedify/macos/uninstall.sh` (keeps your music and settings) |

The slskd web UI (`http://127.0.0.1:5030`, login `admin` with the password the
installer printed, also in `slskd.yml`) shows searches and downloads as they happen.

**Don't change the library folder in Freedify's Settings → Storage.** That
setting overrides `CACHE_DIR`, and the library would stop going to Google Drive.

Installer options (environment variables, e.g.
`FREEDIFY_CACHE_LIMIT=25G bash ~/Freedify/macos/install.sh`):
`FREEDIFY_CACHE_LIMIT` (local cache size, default `15G`),
`FREEDIFY_DRIVE_FOLDER` (default `Freedify`), `FREEDIFY_REMOTE` (default
`gdrive`), `FREEDIFY_LIBRARY` (default `~/FreedifyLibrary`).

## Troubleshooting

- **Health shows `"logged_in": false`.** The Soulseek username is probably taken
  or the password is wrong. Edit `soulseek:` in `~/.local/share/slskd/slskd.yml`,
  then restart slskd (see above).
- **"slskd can't be opened" or it keeps stopping.** Check
  `~/Library/Logs/Freedify/slskd.log`. If macOS killed it for not being signed,
  run `codesign --force -s - ~/.freedify/slskd/slskd` and restart it.
- **Freedify never starts** (`freedify.log` keeps saying *Waiting for … to be
  mounted*). Check `library.log`. If Google sign-in expired, run
  `~/.freedify/bin/rclone config reconnect gdrive:`.
- **Downloads from Drive get slow or fail under heavy use.** rclone shares one
  Google API key among all its users. Making your own (see rclone's
  [Google Drive client ID guide](https://rclone.org/drive/#making-your-own-client_id))
  removes that limit.
- **Few results or slow peers.** Forwarding TCP port **50300** on your router to
  the Mac lets more peers connect to you. It's optional.

## Settings

Set in `~/Freedify/.env`, then restart Freedify.

| Variable | Default | Meaning |
| --- | --- | --- |
| `SOULSEEK_MODE` | `only` | `only`: Soulseek is the sole source. `first`: Soulseek, then the old Tidal/Qobuz proxies. `fallback`: proxies first. |
| `SOULSEEK_WAIT_SECONDS` | `28` | How long a play waits before skipping (the player gives up at 35 s). |
| `SOULSEEK_MAX_FETCH_MINUTES` | `20` | Background downloads give up after this. |

## How a track is chosen

Freedify only considers FLAC files that:

- contain every word of the title in the file name, and the artist or album
  somewhere in the folder path;
- are within 3 s of the expected length (from Deezer's metadata);
- aren't a different version (live, remix, instrumental, edit…) unless you asked
  for one;
- have a plausible lossless bitrate (≥ 250 kbps).

Among those it prefers peers with a free upload slot, short queues and fast
uploads; 24-bit files when Hi-Res mode is on, 16-bit otherwise. If a peer doesn't
start within 20 s or stalls, it tries the next (up to 4 peers, then an artist +
album search). The finished file is checked to be a valid FLAC of the right
length before it's kept.

Fake FLACs (MP3s converted to FLAC) can't be detected from file size alone, so an
occasional one may slip through.

## Not on a Mac?

The same pieces work on Linux and Windows: run slskd (Docker or its native
release) with no shares, mount a Google Drive folder with `rclone mount` (Windows
needs [WinFsp](https://winfsp.dev/)), and set these in Freedify's `.env`:

```bash
SLSKD_URL=http://localhost:5030
SLSKD_API_KEY=your-slskd-api-key
SLSKD_DOWNLOADS_DIR=/path/to/slskd/downloads
CACHE_DIR=/path/to/mounted/library
LIBRARY_MODE=true
```
