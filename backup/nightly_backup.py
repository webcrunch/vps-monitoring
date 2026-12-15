#!/usr/bin/env python3
"""nightly-backup: one folder per night with every database and the small data folders that matter.

Run by a systemd timer at night. Writes /root/backups/nightly/YYYY-MM-DD/:
- databases, found by themselves: every running Postgres (pg_dumpall), MySQL (mysqldump) and
  MongoDB (mongodump) container that answers as a server. A container built from a database image
  that is not a server (a backup sidecar, a cleanup loop) is skipped, not failed.
- folders: the mounts listed in FOLDERS (Vault's storage, n8n's folder with its encryption key,
  PocketBase, HeimState, Grafana, MLflow, Traefik's certificates), as .tar.gz.
- MANIFEST.json (what was saved, sizes, what failed), SHA256SUMS, and DONE, written last: a folder
  without DONE is not finished (the home PC only pulls folders that have it).
Keeps the newest KEEP nights. Any failure goes to Discord through ops-watch's webhook
(/etc/ops-watch/discord-webhook); a good night only goes to the journal.

Left out on purpose: InfluxDB (48 GB of sensor history), Redis (a cache), Prometheus and Loki.
Decisions with no side effects (what to back up, what to prune) are functions tested without
Docker (test_nightly_backup.py).
"""
import datetime
import gzip
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.request

# Both can be overridden for a trial run: another folder, and no Discord message
ROOT = os.environ.get("NIGHTLY_BACKUP_ROOT", "/root/backups/nightly")
KEEP = 7
WEBHOOK_FILE = "" if os.environ.get("NIGHTLY_BACKUP_NO_ALERT") else "/etc/ops-watch/discord-webhook"
MIN_FREE_GB = 5
STEP_TIMEOUT = 30 * 60
SKIP_IMAGES = ("influxdb", "redis")
# (container, path inside it): the mount at that path is archived from the host side
FOLDERS = [
    ("vault", "/vault/file"),
    ("mailflowagent-n8n", "/home/node/.n8n"),
    ("mailflowagent-pocketbase", "/pb_data"),
    ("heimstate", "/data"),
    ("grafana", "/var/lib/grafana"),
    ("sentinel_mlflow", "/mlflow"),
    ("traefik", "/acme.json"),
]


def kind_of(image):
    """Which dump a database image needs, or None. The image name is enough to choose; whether the
    container really is a server is asked later (is_server)."""
    name = image.split("/")[-1].split(":")[0].lower()
    if any(s in name for s in SKIP_IMAGES):
        return None
    if "postgres" in name or name == "pgvector":
        return "postgres"
    if name in ("mysql", "mariadb"):
        return "mysql"
    if name == "mongo":
        return "mongo"
    return None


def prune_plan(names, keep=KEEP):
    """Folders to delete: finished nights beyond the newest `keep`. Partial folders are left to
    stale_partials, and anything not named like a date is never touched."""
    nights = sorted(n for n in names if _is_day(n))
    return nights[:-keep] if keep and len(nights) > keep else []


def stale_partials(names, today):
    """Partial folders from earlier days (a night that crashed half-way)."""
    return [n for n in names if n.startswith(".") and n.endswith(".partial") and n[1:11] != today]


def _is_day(name):
    try:
        datetime.date.fromisoformat(name)
        return len(name) == 10
    except ValueError:
        return False


def sha256sums(folder):
    lines = []
    for name in sorted(os.listdir(folder)):
        path = os.path.join(folder, name)
        if os.path.isfile(path) and name not in ("SHA256SUMS", "DONE"):
            h = hashlib.sha256()
            with open(path, "rb") as f:
                for chunk in iter(lambda: f.read(1 << 20), b""):
                    h.update(chunk)
            lines.append(f"{h.hexdigest()}  {name}")
    return "\n".join(lines) + "\n"


# ---- side effects below: Docker, files, Discord ----

def run(cmd, timeout=60):
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)


def containers():
    out = run(["docker", "ps", "--format", "{{.Names}}\t{{.Image}}"]).stdout
    return [tuple(line.split("\t", 1)) for line in out.splitlines() if "\t" in line]


def is_server(name, kind):
    probe = {
        # The container's own server only: a backup sidecar has PGHOST pointing at the real database
        "postgres": "unset PGHOST PGPORT; pg_isready -q -h 127.0.0.1 -U \"${POSTGRES_USER:-postgres}\"",
        "mysql": "MYSQL_PWD=\"$MYSQL_ROOT_PASSWORD\" mysqladmin -uroot ping --silent",
        "mongo": "mongosh --quiet --eval 'db.runCommand({ping:1}).ok' -u \"$MONGO_INITDB_ROOT_USERNAME\" "
                 "-p \"$MONGO_INITDB_ROOT_PASSWORD\" --authenticationDatabase admin",
    }[kind]
    try:
        return run(["docker", "exec", name, "sh", "-c", probe], timeout=30).returncode == 0
    except subprocess.TimeoutExpired:
        return False


# The passwords stay inside the container: read from its own environment, never on this host's
# command line.
DUMP = {
    "postgres": ("unset PGHOST PGPORT; pg_dumpall -U \"${POSTGRES_USER:-postgres}\"", ".sql.gz", True),
    "mysql": ("MYSQL_PWD=\"$MYSQL_ROOT_PASSWORD\" mysqldump -uroot --all-databases --single-transaction "
              "--routines --events --triggers", ".sql.gz", True),
    "mongo": ("mongodump --archive --gzip -u \"$MONGO_INITDB_ROOT_USERNAME\" -p \"$MONGO_INITDB_ROOT_PASSWORD\" "
              "--authenticationDatabase admin", ".archive.gz", False),
}


def dump(name, kind, folder):
    command, ext, compress = DUMP[kind]
    target = os.path.join(folder, f"{kind}-{name}{ext}")
    proc = subprocess.Popen(["docker", "exec", name, "sh", "-c", command],
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    with (gzip.open(target, "wb", compresslevel=6) if compress else open(target, "wb")) as out:
        shutil.copyfileobj(proc.stdout, out, 1 << 20)
    err = proc.stderr.read().decode(errors="replace")
    if proc.wait(timeout=STEP_TIMEOUT) != 0:
        os.remove(target)  # half a dump is not a backup; keep it out of SHA256SUMS
        raise RuntimeError(err.strip()[-300:] or f"exit {proc.returncode}")
    return target


def mount_source(container, path):
    mounts = json.loads(run(["docker", "inspect", container, "--format", "{{json .Mounts}}"]).stdout or "[]")
    for m in mounts:
        if m.get("Destination") == path:
            return m["Source"]
    raise RuntimeError(f"no mount at {path}")


def archive(container, path, folder):
    source = mount_source(container, path)
    target = os.path.join(folder, f"files-{container}.tar.gz")
    parent, base = os.path.split(source.rstrip("/"))
    r = run(["tar", "-C", parent, "-czf", target, base], timeout=STEP_TIMEOUT)
    # tar exit 1 = a file changed while it was read: the archive is still good
    if r.returncode not in (0, 1):
        if os.path.exists(target):
            os.remove(target)
        raise RuntimeError(r.stderr.strip()[-300:])
    return target


def send(text):
    print(text, flush=True)
    if not WEBHOOK_FILE:
        return
    try:
        url = open(WEBHOOK_FILE, encoding="utf-8").read().strip()
    except FileNotFoundError:
        return
    body = json.dumps({"content": text, "allowed_mentions": {"parse": []}}).encode()
    req = urllib.request.Request(url, data=body, method="POST",
                                 headers={"Content-Type": "application/json", "User-Agent": "nightly-backup/1.0"})
    try:
        urllib.request.urlopen(req, timeout=10).read()
    except Exception as e:
        print(f"discord send failed: {e}", file=sys.stderr, flush=True)


def main():
    force = "--force" in sys.argv
    today = datetime.datetime.now().strftime("%Y-%m-%d")
    final = os.path.join(ROOT, today)
    if os.path.exists(os.path.join(final, "DONE")) and not force:
        print(f"{today} already done")
        return
    os.makedirs(ROOT, mode=0o700, exist_ok=True)
    free_gb = shutil.disk_usage(ROOT).free / 1e9
    if free_gb < MIN_FREE_GB:
        send(f"💾 **Nattlig backup** hoppades över: bara {free_gb:.1f} GB ledigt på disken.")
        return

    work = os.path.join(ROOT, f".{today}.partial")
    shutil.rmtree(work, ignore_errors=True)
    os.makedirs(work, mode=0o700)
    started = time.time()
    saved, failed, skipped = [], [], []

    for name, image in containers():
        kind = kind_of(image)
        if not kind:
            continue
        if not is_server(name, kind):
            skipped.append(name)
            continue
        t = time.time()
        try:
            path = dump(name, kind, work)
            saved.append({"what": f"{kind} {name}", "file": os.path.basename(path),
                          "bytes": os.path.getsize(path), "seconds": round(time.time() - t, 1)})
        except Exception as e:
            failed.append({"what": f"{kind} {name}", "error": str(e)[:300]})

    for container, path in FOLDERS:
        t = time.time()
        try:
            target = archive(container, path, work)
            saved.append({"what": f"files {container}:{path}", "file": os.path.basename(target),
                          "bytes": os.path.getsize(target), "seconds": round(time.time() - t, 1)})
        except Exception as e:
            failed.append({"what": f"files {container}:{path}", "error": str(e)[:300]})

    manifest = {"day": today, "seconds": round(time.time() - started, 1), "saved": saved,
                "failed": failed, "skipped_not_servers": skipped,
                "bytes": sum(s["bytes"] for s in saved)}
    with open(os.path.join(work, "MANIFEST.json"), "w", encoding="utf-8") as f:
        json.dump(manifest, f, indent=1)
    with open(os.path.join(work, "SHA256SUMS"), "w", encoding="utf-8") as f:
        f.write(sha256sums(work))
    open(os.path.join(work, "DONE"), "w").close()  # last: the folder is finished

    shutil.rmtree(final, ignore_errors=True)
    os.rename(work, final)
    names = os.listdir(ROOT)
    for old in prune_plan(names) + stale_partials(names, today):
        shutil.rmtree(os.path.join(ROOT, old), ignore_errors=True)

    summary = f"{len(saved)} saved, {manifest['bytes'] / 1e6:.0f} MB, {manifest['seconds']:.0f} s"
    print(f"{today}: {summary}; skipped (not servers): {', '.join(skipped) or 'none'}", flush=True)
    if failed:
        lines = "\n".join(f"• {x['what']}: {x['error'][:150]}" for x in failed)
        send(f"🚨 **Nattlig backup {today}**: {len(failed)} delar misslyckades ({summary}).\n{lines}")


if __name__ == "__main__":
    try:
        main()
    except Exception as e:  # anything unexpected still reaches Discord
        send(f"🚨 **Nattlig backup** avbröts: {str(e)[:300]}")
        raise
