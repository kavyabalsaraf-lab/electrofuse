# Electrofuse

**Build. Learn. Innovate.**

Electrofuse is an electronics project marketplace built with **Python Flask**. Visitors can browse projects, explore folders, and go straight to **UPI QR checkout (INR ₹)** with **no login or signup required**.

---

## What It Can Do

- **Browse & Search Projects** — Filter by category, keyword, free/paid, and price.
- **Explorer-Style Folders** — View project files inside organized folders with previews for videos, images, code, and PDFs.
- **Direct Checkout (No Login)** — Free (`₹0`) projects unlock in one click. Paid projects show a static UPI QR code and screenshot upload.
- **Admin Portal (`/admin/login`)** — Protected separately with password + optional 2FA. Upload projects (video, code, simulations, circuit/PCB files, PDFs), manage prices, upload your UPI QR, and approve/reject payments.

---

## Run Locally (Windows)

Open **PowerShell** inside the project folder:

```powershell
# 1. Create and activate virtual environment
python -m venv .venv
.\.venv\Scripts\Activate.ps1

# 2. Install packages
pip install -r requirements.txt

# 3. Copy settings file (then add your SECRET_KEY & FERNET_KEY)
Copy-Item .env.example .env

# 4. Create database and your admin login
$env:FLASK_APP = "run.py"
.\.venv\Scripts\flask.exe init-db
.\.venv\Scripts\flask.exe create-admin

# 5. Start the website
.\.venv\Scripts\python.exe run.py
```

Open in your browser:
- **Website:** `http://127.0.0.1:5000`
- **Admin Portal:** `http://127.0.0.1:5000/admin/login`

---

## Run Tests

```powershell
.\.venv\Scripts\python.exe -m pytest -v
```

---

## Folder Overview

- `app/` — Website code (routes, database models, HTML templates, CSS, JS)
- `private_storage/` — Protected project files, UPI QR image, and payment screenshots
- `instance/` — Local SQLite database and backups
- `deploy/` — Production server config files (Gunicorn, Nginx, Systemd, backup script)
- `tests/` — Automated tests

---

## Putting It Online

- **Free (GitHub + Render):** [RENDER_DEPLOY.md](RENDER_DEPLOY.md)
- **Ubuntu VPS (Gunicorn + Nginx + HTTPS):** [DEPLOYMENT.md](DEPLOYMENT.md)

> **Security:** Never upload `.env`, `instance/*.db`, or `private_storage/` files to GitHub (already blocked by `.gitignore`).
