# Hosting Caldrexa 24/7 (Cloud & Self-Host Guide)

Deploy Caldrexa like **n8n** so your workflows, scheduled pipelines, live dashboards, and alerts run 24/7 even when your PC is turned off.

## Recommended: deploy the full app to Render

Use **Deploy on Render** on the website, or open the [Caldrexa Render Blueprint](https://render.com/deploy?repo=https%3A%2F%2Fgithub.com%2Fsutharprin098%2FCaldrexa). Render reads `render.yaml` to provision the Docker service and persistent disk. Choose the repository, review the Blueprint, and apply it. No API credentials are required for the initial deployment; add only the secrets required by integrations you enable in Render’s Environment settings. Render may charge for the service plan and persistent disk; check its current pricing before applying.

Vercel is not a supported full-app host for this deployment: Caldrexa needs a long-running Python API/worker and persistent disk for projects and workflow data. Vercel can host a static frontend, but that still requires a separately deployed backend; use Render for the complete one-click deployment.

## Build an offline Windows installer

On a Windows build machine with the project dependencies and .NET Framework C# compiler installed, run:

```powershell
python scripts/build_installer.py
```

This builds the standalone app and embeds it in `dist\CaldrexaStudioSetup.exe`; installation does not need to download the app separately.

---

## Option 1: Self-Host on Any VPS / Server (1 Command)
Works on DigitalOcean, AWS EC2, Hetzner, Contabo, or any Linux server with Docker installed.

1. Copy `.env.example` to `.env` and add your FreeLLMAPI key and any GEE credentials:
   ```bash
   cp .env.example .env
   ```
2. Start Caldrexa in the background (auto-restarts on reboot):
   ```bash
   docker compose up -d --build
   ```
3. Open `http://<YOUR_SERVER_IP>:8765` in any browser.
   - Your flows, schedules, alerts, and exports are persisted in `./data`, `./projects`, and `./exports`.

---

## Option 2: Render (1-Click Blueprint)
1. Push this repo to GitHub.
2. Click **Deploy on Render** on the Caldrexa website, or in Render Dashboard click **New -> Blueprint** and select this repository (`render.yaml` is auto-detected).
3. Review the services and persistent disk, then click **Apply**. Add optional API keys only for the integrations you plan to use.
4. Persistent disk (`/app/data`) stores projects and workflow data. Render supplies the service port; do not set a fixed `PORT`.

Remote package installs are off by default on cloud deployments. If they are
required, deploy `Dockerfile.package-worker` as a private service, set its
`CALDREXA_PACKAGE_WORKER_TOKEN`, then configure the web service with the same
token, its private `CALDREXA_PACKAGE_WORKER_URL`,
`CALDREXA_PACKAGE_INSTALL_ALLOW_REMOTE=true`, and a strong
`CALDREXA_API_TOKEN`. Do not expose the package worker publicly.

---

## Option 3: Railway (1-Click Repo Deploy)
1. Push this repo to GitHub.
2. In Railway, click **New Project -> Deploy from GitHub repo** (`railway.toml` and `Dockerfile` are auto-detected).
3. Add a **Volume** mounted at `/app/data` and set your environment variables. FreeLLMAPI is intended for local/self-hosted use; cloud deployments need a reachable compatible gateway.
4. Generate a public domain in Railway Settings -> Networking.

---

## Option 4: Fly.io (2 Commands)
1. Install `flyctl` and run:
   ```bash
   fly launch --no-deploy
   fly volumes create caldrexa_data --size 5 --region sin
   fly deploy
   ```

## Google Earth Engine
Place the service-account JSON key at `data/gee_credentials.json` (or set
`EE_SERVICE_ACCOUNT_KEY_PATH` in the server environment). Enter the service-account
email and Earth Engine project ID from the Studio's **GEE** settings, then choose
**Save & Test**. The account must have Earth Engine access enabled for that project.
2. Set secrets if needed:
   ```bash
   fly secrets set FREELLMAPI_API_KEY=your_key_here FREELLMAPI_BASE_URL=https://your-gateway.example/v1
   ```

---

## Alerts Setup (Gmail & Telegram — Free 24/7)
Set these in `.env` (Docker Compose) or your cloud dashboard's Environment Variables:
- **Gmail SMTP:** `GMAIL_USER`, `GMAIL_APP_PASSWORD` (Google Account -> Security -> App Passwords), and `ALERT_TO_EMAIL`.
- **Telegram Bot:** `TELEGRAM_BOT_TOKEN` (from `@BotFather`) and `TELEGRAM_CHAT_ID` (from `@userinfobot` or your group chat ID).
- **Webhook (Optional):** `ALERT_WEBHOOK_URL` for Discord / Slack / custom endpoints.
