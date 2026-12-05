#!/usr/bin/env python3
"""Web switch for the walking pad bridge.

  python3 ui.py            ->  http://<this machine>:8080

Starts and stops bridge.py, restarts it if it dies, and remembers the last
setting across reboots. No login: anyone on your network can flip the switch,
which only turns the bridge on or off (it cannot move the pad).
"""
import argparse
import json
import os
import shutil
import signal
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
SETTINGS = HERE / "settings.json"
STATUS = HERE / "status.json"
LOG = HERE / "bridge.log"

lock = threading.RLock()
proc: subprocess.Popen | None = None
settings = {"on": False, "adjust": False, "unit": "percent"}


def uv() -> str:
    found = shutil.which("uv")
    for p in (found, Path.home() / ".local/bin/uv", "/opt/homebrew/bin/uv", "/usr/local/bin/uv"):
        if p and Path(p).exists():
            return str(p)
    raise RuntimeError("uv not found")


def running() -> bool:
    return proc is not None and proc.poll() is None


def stop() -> None:
    global proc
    with lock:
        if running():
            os.killpg(proc.pid, signal.SIGTERM)
            try:
                proc.wait(5)
            except subprocess.TimeoutExpired:
                os.killpg(proc.pid, signal.SIGKILL)
        proc = None
        STATUS.unlink(missing_ok=True)


def start() -> None:
    global proc
    with lock:
        stop()
        cmd = [uv(), "run", str(HERE / "bridge.py"), "--status-file", str(STATUS),
               "--incline-unit", settings["unit"]]
        if settings["adjust"]:
            cmd.append("--grade-adjust")
        env = dict(os.environ, PYTHONUNBUFFERED="1")
        proc = subprocess.Popen(cmd, cwd=HERE, env=env, stdout=open(LOG, "w"),
                                stderr=subprocess.STDOUT, start_new_session=True)


def apply(changes: dict) -> None:
    with lock:
        before = dict(settings)
        if isinstance(changes.get("on"), bool):
            settings["on"] = changes["on"]
        if isinstance(changes.get("adjust"), bool):
            settings["adjust"] = changes["adjust"]
        if changes.get("unit") in ("percent", "degrees"):
            settings["unit"] = changes["unit"]
        SETTINGS.write_text(json.dumps(settings))
        if not settings["on"]:
            stop()
        elif settings != before or not running():
            start()


def state() -> dict:
    pad = None
    try:
        pad = json.loads(STATUS.read_text())
        if time.time() - pad["ts"] > 5:
            pad = None
    except (OSError, ValueError, KeyError):
        pass
    return {**settings, "running": running(), "pad": pad}


def watchdog() -> None:
    while True:
        time.sleep(5)
        with lock:
            if settings["on"] and not running():
                start()


PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Walking Pad</title>
<style>
:root { --bg:#f4f5f2; --card:#fff; --ink:#1c211d; --mute:#6b736c; --line:#dfe3dc; --on:#1f7a4d; --off:#8a918b; }
@media (prefers-color-scheme: dark) {
  :root { --bg:#141714; --card:#1e221e; --ink:#eef1ec; --mute:#98a199; --line:#2e342e; --on:#4cc38a; --off:#6d756e; }
}
* { box-sizing:border-box; }
body { margin:0; background:var(--bg); color:var(--ink); font:16px/1.4 system-ui,sans-serif; }
main { max-width:420px; margin:0 auto; padding:24px 16px 40px; }
h1 { font-size:20px; margin:0 0 16px; }
.card { background:var(--card); border:1px solid var(--line); border-radius:14px; padding:18px; margin-bottom:14px; }
#power { width:100%; border:0; border-radius:12px; padding:18px; font:600 20px system-ui; color:#fff;
  background:var(--off); cursor:pointer; }
#power.on { background:var(--on); }
#power:disabled { opacity:.6; }
#sub { color:var(--mute); margin:12px 0 0; font-size:14px; min-height:20px; }
.big { font-size:44px; font-weight:650; font-variant-numeric:tabular-nums; line-height:1.1; }
.big small { font-size:18px; font-weight:500; color:var(--mute); }
.row { display:flex; justify-content:space-between; gap:12px; padding:9px 0; border-top:1px solid var(--line);
  font-variant-numeric:tabular-nums; }
.row:first-of-type { margin-top:14px; }
.row span:first-child { color:var(--mute); }
label.opt { display:flex; align-items:center; justify-content:space-between; gap:12px; padding:6px 0; }
label.opt small { display:block; color:var(--mute); font-size:13px; }
input[type=checkbox] { width:22px; height:22px; accent-color:var(--on); flex:none; }
select { font:inherit; padding:6px 8px; border-radius:8px; border:1px solid var(--line);
  background:var(--card); color:var(--ink); }
</style></head><body><main>
<h1>Walking Pad</h1>
<div class="card">
  <button id="power">…</button>
  <p id="sub"></p>
</div>
<div class="card">
  <div class="big"><span id="mph">–</span> <small>mph</small></div>
  <div class="row"><span>Sent to Zwift</span><span id="sent">–</span></div>
  <div class="row"><span>Distance</span><span id="dist">–</span></div>
  <div class="row"><span>Incline</span><span id="inc">–</span></div>
</div>
<div class="card">
  <label class="opt"><span>Credit incline as extra speed
    <small>Zwift sees a faster flat speed when the pad is tilted</small></span>
    <input type="checkbox" id="adjust"></label>
  <label class="opt"><span>Incline number means</span>
    <select id="unit"><option value="percent">percent grade</option><option value="degrees">degrees</option></select></label>
</div>
<script>
const $ = id => document.getElementById(id);
const mph = k => (k / 1.609344).toFixed(1);
let busy = false;
function show(s) {
  const p = s.pad;
  $('power').textContent = s.on ? 'Bridge is ON' : 'Bridge is OFF';
  $('power').className = s.on ? 'on' : '';
  $('power').dataset.on = s.on;
  $('adjust').checked = s.adjust;
  $('unit').value = s.unit;
  let sub = 'Tap to start sending the pad to Zwift.';
  if (s.on && !p) sub = 'Starting…';
  else if (s.on && !p.pad_connected) sub = 'Looking for the pad. Is it switched on?';
  else if (s.on) sub = 'Pad connected' + (p.listening === true ? ', Zwift is listening.'
      : p.listening === false ? ', waiting for Zwift to pair.' : '.');
  $('sub').textContent = sub;
  const live = s.on && p && p.pad_connected;
  $('mph').textContent = live ? mph(p.speed_kmh) : '–';
  $('sent').textContent = live ? mph(p.sent_kmh) + ' mph' : '–';
  $('dist').textContent = live ? (p.distance_m / 1609.344).toFixed(2) + ' mi' : '–';
  $('inc').textContent = live ? p.incline : '–';
}
async function refresh() {
  if (busy) return;
  try { show(await (await fetch('api/status')).json()); }
  catch { $('sub').textContent = 'Cannot reach the bridge computer.'; }
}
async function set(change) {
  busy = true; $('power').disabled = true;
  try {
    const r = await fetch('api/set', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(change)});
    show(await r.json());
  } catch { $('sub').textContent = 'That did not go through. Try again.'; }
  busy = false; $('power').disabled = false;
}
$('power').onclick = () => set({on: $('power').dataset.on !== 'true'});
$('adjust').onchange = e => set({adjust: e.target.checked});
$('unit').onchange = e => set({unit: e.target.value});
refresh(); setInterval(refresh, 1000);
</script></main></body></html>
"""


class Handler(BaseHTTPRequestHandler):
    def send(self, body: bytes, ctype: str, code: int = 200) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        if self.path in ("/", "/index.html"):
            self.send(PAGE.encode(), "text/html; charset=utf-8")
        elif self.path == "/api/status":
            self.send(json.dumps(state()).encode(), "application/json")
        else:
            self.send(b"not found", "text/plain", 404)

    def do_POST(self) -> None:
        if self.path != "/api/set":
            return self.send(b"not found", "text/plain", 404)
        try:
            changes = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
            assert isinstance(changes, dict)
        except Exception:
            return self.send(b"bad request", "text/plain", 400)
        apply(changes)
        self.send(json.dumps(state()).encode(), "application/json")

    def log_message(self, *_) -> None:
        pass


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--port", type=int, nargs="+", default=[8080], help="one or more ports to serve on")
    a = p.parse_args()
    try:
        settings.update(json.loads(SETTINGS.read_text()))
    except (OSError, ValueError):
        pass
    servers = []
    for port in a.port:
        try:
            servers.append(ThreadingHTTPServer(("0.0.0.0", port), Handler))
            print(f"Walking pad switch on http://localhost:{port}")
        except OSError as e:  # e.g. no permission for port 80; keep serving the others
            print(f"Could not serve on port {port}: {e}")
    if not servers:
        raise SystemExit("No port available")
    if settings["on"]:
        start()
    threading.Thread(target=watchdog, daemon=True).start()
    for srv in servers[1:]:
        threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        servers[0].serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        stop()


if __name__ == "__main__":
    main()
