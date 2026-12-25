# Deploying & Continuously Updating Electrofuse on Render (Free Plan + GitHub)

This keeps your existing Electrofuse design, database structure, Admin Portal, checkout, and features intact—while making it run safely on **Render's Free Web Service** with **automatic deploys from GitHub**.

> **Important Persistence Warning (Render Free Plan):**
> Render's free web service uses an **ephemeral filesystem**. Every time you push an update or the service restarts, local files created at runtime (`instance/electrofuse.db`, `private_storage/`, and `app/static/uploads/`) are **wiped**.
> - **Database (Fix — Free & Persistent):** Create a free PostgreSQL database on **[Neon](https://neon.tech/)** or **[Supabase](https://supabase.com/)** (Render's free Postgres expires after 30 days) and paste its connection string into `DATABASE_URL` in Render. `config.py` automatically switches from SQLite to PostgreSQL and converts `postgres://` to `postgresql://`.
> - **Uploaded Files (Videos, Code, Simulations, QR, Screenshots, Thumbnails):** To prevent uploaded files from disappearing on redeploys, migrate file storage to external free object storage such as **Cloudflare R2** (10 GB free, S3-compatible, zero egress fees), **Backblaze B2** (10 GB free), or **Supabase Storage** (free tier). Until that storage adapter is enabled, keep your videos on **YouTube** and back up local uploads before redeploying.

---

## Step 1 — Push Your Project to GitHub (Windows PowerShell)

1. Go to [github.com](https://github.com) and create a new **Private** repository named `electrofuse` (do **not** initialize with README or `.gitignore`).
2. Open **PowerShell** inside `d:\kavya\website` and run:

```powershell
git init
git add .
git status
```

**Verify before committing:** `.env`, `instance/electrofuse.db`, and `private_storage/` contents must **NOT** appear in `git status` (`.gitignore` already excludes them!).

3. Commit and push:

```powershell
git commit -m "Initial Electrofuse deployment"
git branch -M main
git remote add origin https://github.com/YOUR_GITHUB_USERNAME/electrofuse.git
git push -u origin main
```

---

## Step 2 — Deploy on Render (Free Plan)

1. Sign up / sign in at [render.com](https://render.com) using **Continue with GitHub**.
2. Click **New + → Web Service** (or **Blueprint** to auto-read `render.yaml`).
3. Select your `electrofuse` GitHub repository and verify these exact settings:
   - **Runtime**: `Python 3` (auto-reads `.python-version`: `3.12.6`)
   - **Plan**: `Free`
   - **Build Command**:
     ```bash
     pip install --upgrade pip && pip install -r requirements.txt
     ```
   - **Start Command**:
     ```bash
     gunicorn run:app --bind 0.0.0.0:$PORT --workers 1 --threads 4 --timeout 300 --access-logfile - --error-logfile -
     ```
   - **Health Check Path**: `/health`
   - **Auto-Deploy**: `Yes` (automatically rebuilds on every `git push` to `main`)

---

## Step 3 — Set Environment Variables in Render

Go to your Render service → **Environment** and add:

| Key | Value |
|---|---|
| `FLASK_ENV` | `production` |
| `FLASK_DEBUG` | `0` |
| `AUTO_INIT_DB` | `1` *(auto-creates tables & 10 default categories on first boot)* |
| `SESSION_COOKIE_SECURE` | `1` |
| `SECRET_KEY` | Click **Generate** (or 64-char random hex) |
| `FERNET_KEY` | Output of `.\.venv\Scripts\python.exe -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"` |
| `DATABASE_URL` | Your **Neon / Supabase PostgreSQL** URL *(keeps all users, projects, and purchases permanently!)* |
| `ADMIN_BOOTSTRAP_USERNAME` | Your admin username *(creates admin once on first boot if none exists)* |
| `ADMIN_BOOTSTRAP_PASSWORD` | Strong password (10+ characters) — **remove after first login** |
| `SITE_DOMAIN` | `your-app-name.onrender.com` |
| `GOOGLE_CLIENT_ID` | *(Optional)* Google OAuth Client ID |
| `GOOGLE_CLIENT_SECRET` | *(Optional)* Google OAuth Client Secret |
| `GOOGLE_REDIRECT_URI` | `https://your-app-name.onrender.com/auth/google/callback` |

Click **Save Changes** — Render builds and launches your live HTTPS URL:
```text
https://your-app-name.onrender.com
```
*(This URL stays the exact same after every future update!)*

> **Security Tip:** After signing in at `/admin/login` once, **delete** `ADMIN_BOOTSTRAP_PASSWORD` from Render's Environment Variables and enable **2FA** inside `/admin/security/2fa`.

---

## Step 4 — How to Edit & Auto-Update Your Live Website Anytime (Windows)

Whenever you edit **HTML**, **CSS**, **JavaScript**, **Python**, routes, or templates in VS Code:

1. Test locally first:
   ```powershell
   .\.venv\Scripts\python.exe -m pytest -q
   .\.venv\Scripts\python.exe run.py
   ```
2. Push your edits to GitHub (PowerShell inside `d:\kavya\website`):
   ```powershell
   git add .
   git commit -m "Describe your change (e.g. update homepage banner)"
   git push
   ```
3. **Done!** Render automatically detects your push, rebuilds, passes the `/health` check, and updates **the exact same public URL** within ~1–2 minutes with zero manual server steps.

> **Rollback safety:** If a push breaks something, open Render → **Deploys**, pick the previous working deploy, and click **Rollback**—your live site reverts instantly.

---

## Step 5 — Render Free Tier Notes

- **Spin-down on idle:** Free services sleep after ~15 minutes without visitors; the first visit wakes it up in ~30–50 seconds.
- **Keep local `.env` private:** Never run `git add -f .env`. Change secrets only in Render's **Environment** tab.
- **Adding new Python packages:** Install locally in `.venv`, add the package to `requirements.txt`, then `git push`—Render installs it automatically on the next deploy.
