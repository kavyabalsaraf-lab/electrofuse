# Deploying Electrofuse to Ubuntu Linux VPS (`electrofuse.com`)

This guide takes Electrofuse from your Windows laptop (`d:\kavya\website`) to a live HTTPS website on an **Ubuntu 22.04 / 24.04 VPS** using **Gunicorn + Nginx + SQLite + Let's Encrypt**.

---

## 1. Prepare the VPS & Firewall

Connect to your VPS via SSH:
```bash
ssh root@YOUR_SERVER_IP
sudo apt update && sudo apt upgrade -y
sudo apt install -y python3 python3-venv python3-pip nginx certbot python3-certbot-nginx sqlite3 ufw git rsync

# Configure firewall
sudo ufw allow OpenSSH
sudo ufw allow 'Nginx Full'
sudo ufw --force enable
```

Create a dedicated non-root user and log/app directories:
```bash
sudo adduser --system --group --home /var/www/electrofuse electrofuse
sudo mkdir -p /var/www/electrofuse /var/log/electrofuse
sudo chown -R electrofuse:www-data /var/www/electrofuse /var/log/electrofuse
```

---

## 2. Upload the Project

From **PowerShell** on Windows (skip `.venv`, `.env`, and local test DB):
```powershell
scp -r app deploy migrations config.py requirements.txt run.py .env.example root@YOUR_SERVER_IP:/var/www/electrofuse/
```
*(Or clone your private Git repository into `/var/www/electrofuse` on the VPS.)*

Set ownership on the VPS:
```bash
sudo chown -R electrofuse:www-data /var/www/electrofuse
```

---

## 3. Install Python Virtual Environment & Dependencies

```bash
sudo -u electrofuse bash -c '
  cd /var/www/electrofuse
  python3 -m venv .venv
  source .venv/bin/activate
  pip install --upgrade pip
  pip install -r requirements.txt
'
```
*(Because `gunicorn` has `sys_platform != "win32"` in `requirements.txt`, it installs automatically on Linux.)*

---

## 4. Configure Production `.env`

```bash
sudo -u electrofuse cp /var/www/electrofuse/.env.example /var/www/electrofuse/.env
sudo -u electrofuse /var/www/electrofuse/.venv/bin/python -c "import secrets; print(secrets.token_hex(32))"
sudo -u electrofuse /var/www/electrofuse/.venv/bin/python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
sudo -u electrofuse nano /var/www/electrofuse/.env
```

Key production values:
```env
FLASK_ENV=production
FLASK_DEBUG=0
SECRET_KEY=<paste-64-char-random-hex>
FERNET_KEY=<paste-fernet-key>
SESSION_COOKIE_SECURE=1
SITE_DOMAIN=electrofuse.com
GOOGLE_REDIRECT_URI=https://electrofuse.com/auth/google/callback
```
Lock down `.env` permissions:
```bash
sudo chmod 600 /var/www/electrofuse/.env
```

---

## 5. Initialize Database & Create Admin Account

```bash
sudo -u electrofuse bash -c '
  cd /var/www/electrofuse
  export FLASK_APP=run.py
  export FLASK_ENV=production
  .venv/bin/flask init-db
  .venv/bin/flask create-admin
'
```

Ensure private storage permissions stay locked to `electrofuse`:
```bash
sudo chmod -R 750 /var/www/electrofuse/private_storage /var/www/electrofuse/instance
```

---

## 6. Start Gunicorn via Systemd

```bash
sudo cp /var/www/electrofuse/deploy/electrofuse.service /etc/systemd/system/electrofuse.service
sudo systemctl daemon-reload
sudo systemctl enable --now electrofuse
sudo systemctl status electrofuse
```

---

## 7. Configure Nginx & Domain DNS

In your domain registrar's DNS panel, create **A records**:
| Type | Name | Value |
|---|---|---|
| A | `@` | `YOUR_SERVER_IP` |
| A | `www` | `YOUR_SERVER_IP` |

Enable the Nginx site:
```bash
sudo cp /var/www/electrofuse/deploy/nginx.conf /etc/nginx/sites-available/electrofuse
sudo ln -sf /etc/nginx/sites-available/electrofuse /etc/nginx/sites-enabled/electrofuse
sudo rm -f /etc/nginx/sites-enabled/default
sudo nginx -t
sudo systemctl reload nginx
```

---

## 8. Enable HTTPS (SSL Certificate)

Once DNS resolves to your VPS IP:
```bash
sudo certbot --nginx -d electrofuse.com -d www.electrofuse.com
sudo certbot renew --dry-run
```

---

## 9. Automated Daily Backups

```bash
sudo chmod +x /var/www/electrofuse/deploy/backup.sh
sudo -u electrofuse crontab -e
```
Add this line to back up SQLite + `private_storage/` + public thumbnails daily at 03:00 AM (retaining 14 days):
```cron
0 3 * * * /var/www/electrofuse/deploy/backup.sh >> /var/log/electrofuse/backup.log 2>&1
```
*(Copy backups off-server regularly to S3/Backblaze/another machine.)*

---

## 10. Monitoring, Logs, Restart & Scaling

```bash
# View live Gunicorn logs
sudo tail -f /var/log/electrofuse/error.log /var/log/electrofuse/access.log

# View systemd status / restart after code updates
sudo systemctl status electrofuse
sudo systemctl restart electrofuse
sudo systemctl reload nginx
```

- **Health check endpoint:** `https://electrofuse.com/health`
- **Scaling later:** SQLite with `workers = 1, threads = 4` handles early traffic smoothly. When traffic grows, switch `DATABASE_URL` in `.env` to PostgreSQL and raise `workers` in `deploy/gunicorn.conf.py`.
