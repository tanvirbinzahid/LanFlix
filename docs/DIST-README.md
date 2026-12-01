# LANflix — first-run guide

LANflix mounts your cloud media library locally with rclone and runs a Plex
Media Server against it, with a desktop dashboard for health, libraries,
logs, and mount links.

## What this folder needs

1. **Python runtime** — one of:
   - `pythonw.exe` at the top of this folder (release builds ship the
     portable runtime here), **or**
   - `runtime\python\` (alternative portable layout), **or**
   - any installed `pythonw.exe` (Miniconda / python.org 3.12–3.13).
     The launcher probes all three in that order.

2. **rclone** — resolved automatically, first hit wins:
   - `rclone\rclone.exe` inside this folder (release builds bundle it; a
     copy can also be dropped here by hand),
   - `rclone` on PATH,
   - WinGet / Program Files / chocolatey install locations.

   **Your rclone configuration is NOT included.** LANflix never reads or
   moves `rclone.conf` — run `rclone config` yourself once (or copy your
   existing config to `%APPDATA%\rclone\rclone.conf`). Remotes configured
   there appear on the LINKS page.

3. **Plex Media Server** — installed from https://www.plex.tv/ (LANflix
   detects the standard install locations; it never downloads anything).
   The dashboard talks to Plex on `http://127.0.0.1:32400` (override with
   the optional `plex_base_url` setting).

   **rclone is the one component LANflix can fetch for you.** The first-run
   wizard offers a Download button when no rclone is found. It fetches the
   official build over HTTPS, verifies it against the SHA-256 that rclone
   publishes for that release, and installs it only if the check passes — a
   mismatch discards the download and offers the manual page instead. Nothing
   is ever downloaded without you pressing that button.

## Upgrading from an earlier version

Replace the program files in this folder (`app\`, `pyside6_deps\`,
`LANflix.exe`, the launcher scripts) with the new ones. **Keep your
`settings.json` and `mount-links.json`** — they hold your mount folder, remote,
Plex address and preferences, and the new version reads them as-is. Backups from
Plex are never touched by an upgrade.

## First run

- **Double-click `LANflix.exe`.** It mounts rclone, waits for the mount to
  answer, then opens the dashboard — no console window appears.
  (`launch-controller.vbs` is the same chain, for a boot-time shortcut: put one
  to it, or to `LANflix.exe`, in your `shell:startup` folder to autostart.)
- **Only one copy runs at a time.** If you double-click `LANflix.exe` while it
  is already running, the existing window is brought back to the front (it may
  have been sitting in the notification area) — the second copy exits rather
  than starting a duplicate. Closing the window keeps LANflix running in the
  tray; use the tray icon's Quit to exit fully.
- First boot creates `settings.json` with safe defaults. Nothing on your
  disk is deleted by mounting, switching mount links, or remounting.

### Windows may warn you the first time

This build is **not code-signed**, so the first launch shows a Windows
SmartScreen or "unknown publisher" prompt ("Windows protected your PC"). That is
expected for an unsigned app; choose **More info → Run anyway**. The prompt
appears once per machine. If you would rather not click through it, sign the
build with a code-signing certificate before distributing it.

## Optional settings overrides

`settings.json` is managed by the app's Settings page. Four optional
keys are honored if you add them with the app closed:

| Key | Meaning | Default |
|---|---|---|
| `rclone_exe` | explicit path to rclone.exe | auto-detected |
| `plex_exe` | explicit path to Plex Media Server.exe | auto-detected |
| `plex_base_url` | Plex API base | `http://127.0.0.1:32400` |
| `plex_trash_guard` | turn off Plex's automatic trash emptying on start | `true` |

## Library protection (important)

Plex ships with **"Empty trash automatically after every scan"** switched on.
That is dangerous when the library lives on a network mount: if a folder's
listing fails part-way through a scan (a remote server blips, a Wi-Fi drop, an
I/O timeout), Plex reads the folder as *empty*, removes those items, and then
permanently empties the trash. When the mount recovers, the items are re-added
as brand-new entries — new IDs, so watch history, collections, and share
filters attached to the old ones are gone. The files themselves are never
deleted; only the library records are rebuilt.

LANflix turns that setting off every time it starts, once Plex is reachable,
and tells you when it does. Removed items then sit in the Plex trash and are
restored automatically if they reappear. A genuinely deleted file still leaves
the library as soon as you empty the trash yourself.

To keep Plex's default instead, set `"plex_trash_guard": false` in
`settings.json`. The first-run check reports the current state either way.

**Scans are also refused while the mount is unhealthy.** If the dashboard's
mount health check fails, pressing "Scan" will not scan a library whose folders
live on the network mount — instead it says why and asks you to recover the
mount first. This is the other half of the protection: a scan that runs against
a dying mount removes and re-adds items even when the trash survives, and the
new IDs cost you watch history. Local folders (a library pointed at a real
disk) are unaffected.



## Startup order (boot chain)

On sign-in the launcher runs `start-rclone-mount.ps1`, which:

1. mounts the remote (waiting up to 60 s for the folder to appear);
2. **waits for your ISP / remote hosts** — up to 3 minutes — before starting
   Plex, so Plex never scans while the upstream is unreachable. It resolves
   the real host list through union/combine remotes, so it probes the actual
   servers rather than the remote name. If they never answer, Plex still
   starts (local content keeps working) and the log says why remote playback
   will fail;
3. starts Plex and **checks that its API answers** on `127.0.0.1:32400` — a
   running process is not the same as a working server.

While LANflix is running it also watches Plex: if the process is alive but its
API stops answering for ~90 s, Plex is restarted (max 3 times, 5-minute
cooldown, never while the mount is unhealthy). This catches the failure where
Plex appears fine in Task Manager but every client shows "Plex offline".

## Safety notes

- LANflix refuses to (re)start Plex unless the media mount is verified
  healthy. Plex is never restarted automatically.
- The Plex database, its WAL/SHM journals, and any backups are never
  touched by this app.
- The only Plex server preference LANflix ever changes is
  `autoEmptyTrash` (described above). No library content, media file, or
  other server setting is modified.
- No component of LANflix downloads or executes anything on its own.
