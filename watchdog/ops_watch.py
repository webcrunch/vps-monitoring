#!/usr/bin/env python3
"""ops-watch: a small watchdog for this server, run every minute by a systemd timer.

Three alarms, each sent once to Discord and once more when it clears:
- a container unhealthy for 10 minutes: restarted (at most 3 times a day per container, never
  Vault, which would seal), and an alert when restarting is not allowed or did not help;
- Vault sealed for 15 minutes;
- the root disk 85 % full (cleared below 80 %).

Plain Docker never restarts an unhealthy container (restart policies act only when the process
exits), hence the restarts here. Everything that decides is in decide(), which has no side effects,
so it is tested without Docker (test_ops_watch.py).

Files: /etc/ops-watch/discord-webhook (the webhook URL, mode 600; without it messages only go to the
journal), /etc/ops-watch/pause (touch it to pause during maintenance; ignored after 2 hours),
/var/lib/ops-watch/state.json.
"""
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.request

CONF_DIR = "/etc/ops-watch"
WEBHOOK_FILE = os.path.join(CONF_DIR, "discord-webhook")
PAUSE_FILE = os.path.join(CONF_DIR, "pause")
STATE_FILE = "/var/lib/ops-watch/state.json"

UNHEALTHY_AFTER = 10 * 60
SEALED_AFTER = 15 * 60
DISK_ALERT, DISK_CLEAR = 85.0, 80.0
MAX_RESTARTS, RESTART_WINDOW = 3, 24 * 3600
PAUSE_MAX = 2 * 3600
NEVER_RESTART = {"vault"}


def hhmm(ts):
    return time.strftime("%H:%M", time.localtime(ts))


def decide(state, obs, now):
    """Return (new_state, actions). Actions are ("restart", name) or ("message", text).

    obs: {"health": {name: (container_id, "healthy" | "unhealthy" | "starting")},
          "vault_sealed": True | False | None (unknown), "disk_pct": float}
    Only containers with a healthcheck are in obs["health"].
    """
    state = json.loads(json.dumps(state or {}))  # a copy: decide() never changes its input
    containers = state.setdefault("containers", {})
    actions = []

    for name, (cid, health) in obs["health"].items():
        c = containers.setdefault(name, {"id": cid, "since": None, "restarts": [], "noted": False})
        if c["id"] != cid:  # recreated by a deploy: a new container, so a new 10 minutes
            c.update(id=cid, since=None, noted=False)
        c["restarts"] = [r for r in c["restarts"] if now - r < RESTART_WINDOW]

        if health == "unhealthy":
            if c["since"] is None:
                c["since"] = now
            if now - c["since"] >= UNHEALTHY_AFTER and not c.get("gave_up"):
                if name in NEVER_RESTART:
                    actions.append(("message", f"🚨 **{name}** har varit unhealthy sedan {hhmm(c['since'])}. "
                                               "Den startas aldrig om automatiskt (Vault låses då)."))
                    c["gave_up"] = True
                elif len(c["restarts"]) < MAX_RESTARTS:
                    c["restarts"].append(now)
                    actions.append(("restart", name))
                    actions.append(("message", f"🔁 **{name}** har varit unhealthy sedan {hhmm(c['since'])}: "
                                               f"startar om ({len(c['restarts'])}/{MAX_RESTARTS} senaste dygnet)."))
                    c["since"] = None  # a fresh 10 minutes after the restart
                    c["noted"] = True
                else:
                    actions.append(("message", f"🚨 **{name}** har varit unhealthy sedan {hhmm(c['since'])} och har "
                                               f"redan startats om {MAX_RESTARTS} gånger senaste dygnet. "
                                               "Inga fler automatiska omstarter, den behöver en titt."))
                    c["gave_up"] = True
                    c["noted"] = True
        elif health == "healthy":
            if c["noted"] or c.get("gave_up"):
                actions.append(("message", f"✅ **{name}** är frisk igen."))
            c.update(since=None, noted=False, gave_up=False)
        # "starting": wait and see; the 10 minutes keep counting only while it is unhealthy

    for name in list(containers):
        c = containers[name]
        if name not in obs["health"]:  # gone (stopped or removed): forget the episode, keep the restart count
            c.update(since=None, gave_up=False, noted=False)
            c["restarts"] = [r for r in c["restarts"] if now - r < RESTART_WINDOW]
        if c["since"] is None and not c["noted"] and not c["restarts"] and not c.get("gave_up"):
            del containers[name]

    v = state.setdefault("vault", {"since": None, "alerted": False})
    if obs["vault_sealed"] is True:
        if v["since"] is None:
            v["since"] = now
        if now - v["since"] >= SEALED_AFTER and not v["alerted"]:
            actions.append(("message", f"🔒 **Vault** har varit låst sedan {hhmm(v['since'])}. "
                                       "Lås upp den: https://vault.jarllindquist.com/ui/"))
            v["alerted"] = True
    elif obs["vault_sealed"] is False:
        if v["alerted"]:
            actions.append(("message", "🔓 **Vault** är upplåst igen."))
        v.update(since=None, alerted=False)

    d = state.setdefault("disk", {"alerted": False})
    pct = obs["disk_pct"]
    if pct >= DISK_ALERT and not d["alerted"]:
        actions.append(("message", f"💾 Disken är **{pct:.0f} %** full (larmgräns {DISK_ALERT:.0f} %)."))
        d["alerted"] = True
    elif pct < DISK_CLEAR and d["alerted"]:
        actions.append(("message", f"✅ Disken är nere på {pct:.0f} % igen."))
        d["alerted"] = False

    return state, actions


# ---- side effects below: Docker, disk, Discord, the state file ----

def run(cmd, timeout=30):
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)


def observe():
    health = {}
    out = run(["docker", "ps", "--format", "{{.Names}}\t{{.ID}}\t{{.Status}}"]).stdout
    for line in out.splitlines():
        name, cid, status = line.split("\t", 2)
        if "(unhealthy)" in status:
            health[name] = (cid, "unhealthy")
        elif "(healthy)" in status:
            health[name] = (cid, "healthy")
        elif "(health: starting)" in status:
            health[name] = (cid, "starting")
    sealed = None
    if "vault" in health:
        try:
            code = run(["docker", "exec", "vault", "vault", "status", "-format=json"], timeout=15).returncode
            sealed = {0: False, 2: True}.get(code)  # 2 = sealed; anything else = unknown
        except subprocess.TimeoutExpired:
            pass
    du = shutil.disk_usage("/")
    return {"health": health, "vault_sealed": sealed, "disk_pct": 100.0 * du.used / du.total}


def send(text):
    print(text, flush=True)
    try:
        url = open(WEBHOOK_FILE, encoding="utf-8").read().strip()
    except FileNotFoundError:
        return
    body = json.dumps({"content": text, "allowed_mentions": {"parse": []}}).encode()
    req = urllib.request.Request(url, data=body, method="POST",
                                 headers={"Content-Type": "application/json", "User-Agent": "ops-watch/1.0"})
    try:
        urllib.request.urlopen(req, timeout=10).read()
    except Exception as e:  # never let a Discord hiccup stop the watch; the journal has the text
        print(f"discord send failed: {e}", file=sys.stderr, flush=True)


def paused(now):
    try:
        age = now - os.path.getmtime(PAUSE_FILE)
    except FileNotFoundError:
        return False
    if age < PAUSE_MAX:
        return True
    os.remove(PAUSE_FILE)
    send("⏯️ ops-watch-pausen var äldre än 2 timmar och är borttagen: vakten är igång igen.")
    return False


def main():
    now = time.time()
    if paused(now):
        return
    try:
        state = json.load(open(STATE_FILE, encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        state = {}
    state, actions = decide(state, observe(), now)
    for kind, arg in actions:
        if kind == "restart":
            r = run(["docker", "restart", arg], timeout=180)
            if r.returncode != 0:
                send(f"⚠️ Kunde inte starta om **{arg}**: {r.stderr.strip()[:300]}")
        else:
            send(arg)
    os.makedirs(os.path.dirname(STATE_FILE), exist_ok=True)
    tmp = STATE_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f)
    os.replace(tmp, STATE_FILE)


if __name__ == "__main__":
    main()
