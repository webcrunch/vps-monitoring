# Infrastructure Observability Stack

[🇸🇪 Svenska](#-svenska) | [🇬🇧 English](#-english)

---

## 🇸🇪 Svenska

En centraliserad monitorerings- och loggningsstack byggd med **Docker Compose**, **Prometheus**, **cAdvisor**, **Grafana**, **Loki** och **Promtail**. Den ger full synlighet och prestandamätning (CPU, minne, nätverk och disk) och samlar loggarna från alla containers på en self-hosted VPS, utan kodändringar i de existerande applikationerna.

### 🏗️ Arkitektur
* **cAdvisor:** Läser resursanvändningen för alla containers på servern från Docker-demonen, i read-only-läge.
* **Prometheus:** En tidsdatabas som hämtar (skrapar) mätvärden var 5:e sekund: från sig själv, från cAdvisor och från predictor-appen (`predictor_api_prod:8000` via `traefik-net`).
* **Loki:** Lagrar loggarna. Som Prometheus fast för loggrader.
* **Promtail:** Läser varje containers loggfil och skickar raderna till Loki.
* **Grafana:** Ritar dashboards från Prometheus (mätvärden) och Loki (loggar).

### 🔒 Inget är öppet mot internet
Alla portar är bundna till `127.0.0.1`. Docker går förbi brandväggen (ufw) för publicerade portar, så en port utan `127.0.0.1:` är öppen för alla. Nå dem via en SSH-tunnel. CI stoppar en port som inte är bunden till `127.0.0.1`.

### 🚨 ops-watch: larm och omstart (`watchdog/`)
Vanlig Docker startar aldrig om en container som är *unhealthy*: restart-policyn gäller bara när processen avslutas. `ops-watch` är ett litet Python-skript som en systemd-timer kör varje minut, direkt på servern (ingen container, ingen `docker.sock` utåt). Tre larm till Discord, ett meddelande när det händer och ett när det är över:
* **Container unhealthy i 10 minuter:** startas om, högst 3 gånger per dygn och container, sedan bara larm. **Vault startas aldrig om** (den skulle låsas).
* **Vault låst i 15 minuter.**
* **Disken över 85 %** (friskförklaras under 80 %).

Installera/uppdatera: `sudo watchdog/install.sh` på servern. Webhook-adressen ligger utanför git i `/etc/ops-watch/discord-webhook` (läge 600). Pausa vid underhåll: `touch /etc/ops-watch/pause` (släpps automatiskt efter 2 timmar). Logg: `journalctl -u ops-watch`.

### 💾 Nattlig backup (`backup/`)
Varje natt kl. 03.15 sparar `nightly_backup.py` (systemd-timer på servern) en mapp `/root/backups/nightly/ÅÅÅÅ-MM-DD/`:
* **Databaser, som hittas av sig själva:** varje Postgres (`pg_dumpall`), MySQL (`mysqldump`) och MongoDB (`mongodump`) som svarar som server. En container med en databas-image som inte är en server (en backup-sidovagn, en städloop) hoppas över.
* **Mappar:** Vaults lagring, n8n (med krypteringsnyckeln för credentials), PocketBase, HeimState, Grafana, MLflow och Traefiks certifikat.
* `MANIFEST.json`, `SHA256SUMS` och sist `DONE`. De 7 senaste nätterna sparas. Fel larmar i Discord via ops-watch-webhooken.
* **Inte med:** InfluxDB (48 GB sensorhistorik), Redis, Prometheus och Loki.
* Kopian utanför servern: hemdatorn hämtar mappar med `DONE` över SSH.

Installera/uppdatera: `sudo backup/install.sh`. Kör nu: `systemctl start nightly-backup`. Logg: `journalctl -u nightly-backup`.

### 🔁 CI/CD
* **CI** (varje PR): ops-watch-testerna körs, compose-filen och Prometheus-configen kontrolleras, och ingen port får vara publik.
* **Deploy** (Actions → Deploy → Run workflow): kopierar filerna till `/home/vps-monitoring` med SSH-uppgifter från Vault, startar om stacken, kontrollerar att allt svarar (annars rullas den tillbaka) och att ingen port svarar utifrån.

### 🚀 Kom igång
1. Klona repot till din VPS (nätverket `traefik-net` måste finnas).
2. Kör `docker compose up -d`.
3. Öppna en SSH-tunnel (`ssh -L 3000:127.0.0.1:3000 user@server`) och logga in på Grafana på http://localhost:3000/grafana/. Vanligtvis behövs ingen tunnel: Grafana och Prometheus finns på https://jarllindquist.com/grafana/ och /prometheus/, bakom magic link-inloggningen (auth-gateway). Byt admin-lösenordet direkt (standard är admin/admin). Lägg till Prometheus (`http://prometheus:9090`) och Loki (`http://loki:3100`) som datakällor och importera dashboard ID `14282`.

---

## 🇬🇧 English

A centralized monitoring and logging stack built with **Docker Compose**, **Prometheus**, **cAdvisor**, **Grafana**, **Loki**, and **Promtail**. It provides resource visibility and performance metrics across all standalone containers on a self-hosted VPS, and collects their logs, without code changes to the existing applications.

### 🏗️ Architecture
* **cAdvisor (Container Advisor):** Reads resource usage of all running containers from the Docker daemon, read-only.
* **Prometheus:** A time-series database that scrapes metrics every 5 seconds: itself, cAdvisor, and the predictor app (`predictor_api_prod:8000` over `traefik-net`).
* **Loki:** Stores the logs. Like Prometheus, but for log lines.
* **Promtail:** Tails each container's log file and ships the lines to Loki.
* **Grafana:** Renders dashboards from Prometheus (metrics) and Loki (logs).

### 🔒 Nothing is open to the internet
All ports are bound to `127.0.0.1`. Docker bypasses the host firewall (ufw) for published ports, so a port without `127.0.0.1:` is open to everyone. Reach them through an SSH tunnel. CI refuses a port that is not bound to `127.0.0.1`.

### 🚨 ops-watch: alerts and restarts (`watchdog/`)
Plain Docker never restarts an *unhealthy* container: restart policies act only when the process exits. `ops-watch` is a small Python script that a systemd timer runs every minute, directly on the host (no container, no `docker.sock` exposed). Three alarms to Discord, one message when it happens and one when it clears:
* **A container unhealthy for 10 minutes:** restarted, at most 3 times a day per container, then alert only. **Vault is never restarted** (it would seal).
* **Vault sealed for 15 minutes.**
* **The disk over 85 %** (cleared below 80 %).

Install/update: `sudo watchdog/install.sh` on the server. The webhook URL stays out of git in `/etc/ops-watch/discord-webhook` (mode 600). Pause for maintenance: `touch /etc/ops-watch/pause` (released after 2 hours). Log: `journalctl -u ops-watch`.

### 💾 Nightly backup (`backup/`)
Every night at 03:15, `nightly_backup.py` (a systemd timer on the host) writes `/root/backups/nightly/YYYY-MM-DD/`:
* **Databases, found by themselves:** every Postgres (`pg_dumpall`), MySQL (`mysqldump`) and MongoDB (`mongodump`) that answers as a server. A container built from a database image that is not a server (a backup sidecar, a cleanup loop) is skipped.
* **Folders:** Vault's storage, n8n (with the credentials' encryption key), PocketBase, HeimState, Grafana, MLflow and Traefik's certificates.
* `MANIFEST.json`, `SHA256SUMS` and, last, `DONE`. The newest 7 nights are kept. Failures alert Discord through ops-watch's webhook.
* **Left out:** InfluxDB (48 GB of sensor history), Redis, Prometheus and Loki.
* The off-site copy: the home PC pulls folders that have `DONE` over SSH.

Install/update: `sudo backup/install.sh`. Run now: `systemctl start nightly-backup`. Log: `journalctl -u nightly-backup`.

### 🔁 CI/CD
* **CI** (every PR): the ops-watch tests run, the compose file and the Prometheus config are validated, and no port may be public.
* **Deploy** (Actions → Deploy → Run workflow): copies the files to `/home/vps-monitoring` with SSH credentials from Vault, restarts the stack, checks that everything answers (rolling back if not), and that no port answers from outside.

### 🚀 Quick Start
1. Clone the repository to your VPS (the `traefik-net` network must exist).
2. Run `docker compose up -d`.
3. Open an SSH tunnel (`ssh -L 3000:127.0.0.1:3000 user@server`) and log in to Grafana at http://localhost:3000/grafana/. Usually no tunnel is needed: Grafana and Prometheus are at https://jarllindquist.com/grafana/ and /prometheus/, behind the magic-link login (auth-gateway). Change the admin password at once (the default is admin/admin). Add Prometheus (`http://prometheus:9090`) and Loki (`http://loki:3100`) as data sources, and import dashboard ID `14282`.

---
