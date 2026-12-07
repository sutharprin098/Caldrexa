# Hosting Caldrexa 24/7 (Cloud & Self-Host Guide)

Deploy Caldrexa like **n8n** so your workflows, scheduled pipelines, live dashboards, and alerts run 24/7 even when your PC is turned off.

---

## Option 1: Self-Host on Any VPS / Server (1 Command)
Works on DigitalOcean, AWS EC2, Hetzner, Contabo, or any Linux server with Docker installed.

1. Copy `.env.example` to `.env` and add your keys (`OPENROUTER_API_KEY`, GEE credentials if needed):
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
2. In Render Dashboard, click **New -> Blueprint** and select this repository (`render.yaml` is auto-detected).
3. Add your `OPENROUTER_API_KEY` (and optional GEE variables) and click **Apply**.
4. Persistent disk (`/app/data`) is mounted automatically so pipelines and dashboards stay saved.

---

## Option 3: Railway (1-Click Repo Deploy)
1. Push this repo to GitHub.
2. In Railway, click **New Project -> Deploy from GitHub repo** (`railway.toml` and `Dockerfile` are auto-detected).
3. Add a **Volume** mounted at `/app/data` and set your environment variables (`OPENROUTER_API_KEY`, etc.).
4. Generate a public domain in Railway Settings -> Networking.

---

## Option 4: Fly.io (2 Commands)
1. Install `flyctl` and run:
   ```bash
   fly launch --no-deploy
   fly volumes create caldrexa_data --size 5 --region sin
   fly deploy
   ```
2. Set secrets if needed:
   ```bash
   fly secrets set OPENROUTER_API_KEY=your_key_here
   ```

---

## Alerts Setup (Gmail & Telegram — Free 24/7)
Set these in `.env` (Docker Compose) or your cloud dashboard's Environment Variables:
- **Gmail SMTP:** `GMAIL_USER`, `GMAIL_APP_PASSWORD` (Google Account -> Security -> App Passwords), and `ALERT_TO_EMAIL`.
- **Telegram Bot:** `TELEGRAM_BOT_TOKEN` (from `@BotFather`) and `TELEGRAM_CHAT_ID` (from `@userinfobot` or your group chat ID).
- **Webhook (Optional):** `ALERT_WEBHOOK_URL` for Discord / Slack / custom endpoints.
