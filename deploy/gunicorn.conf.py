"""Gunicorn production configuration for Electrofuse (Ubuntu VPS + SQLite)."""

# Bind only to localhost — Nginx terminates HTTPS and proxies here.
bind = "127.0.0.1:8000"

# Use 1 worker initially while running SQLite to avoid write-lock contention.
# Increase workers + switch to threads/async only after migrating to PostgreSQL.
workers = 1
worker_class = "gthread"
threads = 4

# Allow large (up to 500 MB) video & simulation archive uploads without premature timeout.
timeout = 300
graceful_timeout = 30
keepalive = 5

# Logging
accesslog = "/var/log/electrofuse/access.log"
errorlog = "/var/log/electrofuse/error.log"
loglevel = "info"

# Security hardening
limit_request_line = 4094
limit_request_fields = 100
max_requests = 1000
max_requests_jitter = 100
