# Dashboard screenshots

Real screens of `lanflix dashboard` (taken on the phone server; the Plex
account name is replaced), drawn from the dashboard's own screen data - no
terminal needed.

Regenerate:

1. On the server, capture the screens as JSON (read-only: with a watcher
   running, the dashboard only watches):

   ```python
   import json, threading, time
   from app import tui
   d = tui.Dashboard(heal=None, interval=2.5)
   threading.Thread(target=d.poll, daemon=True).start()
   time.sleep(10)
   shots = {}
   for name, key in (("overview", "1"), ("services", "2"), ("plex", "5")):
       d.key(key); time.sleep(3)
       shots[name] = {"w": 104, "h": 40, "rows": d.screen(104, 40)}
   json.dump(shots, open("shots.json", "w"), ensure_ascii=False)
   ```

2. Render them (Pillow + fontTools are only needed for this, not by LANflix):

   ```bash
   uv run --no-project --with pillow --with fonttools python tools/render_tui_shots.py shots.json docs/screenshots
   ```
