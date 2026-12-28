"""Gunicorn configuration. Every value can be overridden with an environment variable."""

import os

bind = os.environ.get("GUNICORN_BIND", "0.0.0.0:8000")  # noqa: S104 (inside a container)
workers = int(os.environ.get("GUNICORN_WORKERS", "3"))
threads = int(os.environ.get("GUNICORN_THREADS", "1"))
timeout = int(os.environ.get("GUNICORN_TIMEOUT", "30"))
graceful_timeout = int(os.environ.get("GUNICORN_GRACEFUL_TIMEOUT", "30"))
keepalive = int(os.environ.get("GUNICORN_KEEPALIVE", "5"))
max_requests = int(os.environ.get("GUNICORN_MAX_REQUESTS", "1000"))
max_requests_jitter = int(os.environ.get("GUNICORN_MAX_REQUESTS_JITTER", "100"))

# Trust X-Forwarded-* only from these proxy IPs (comma-separated, "*" for any).
forwarded_allow_ips = os.environ.get("GUNICORN_FORWARDED_ALLOW_IPS", "127.0.0.1")

# Log to stdout/stderr so the container runtime collects the logs.
accesslog = "-"
errorlog = "-"
loglevel = os.environ.get("GUNICORN_LOG_LEVEL", "info")

# Gunicorn's control socket (`gunicornc`) is not used. It would be created under $HOME (/app),
# which the unprivileged user cannot write to, and log an error on every start.
control_socket_disable = True

# Use RAM for worker heartbeat files (avoids stalls on slow container filesystems).
worker_tmp_dir = "/dev/shm"  # noqa: S108
