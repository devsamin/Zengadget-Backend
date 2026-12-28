# syntax=docker/dockerfile:1

# ---------------------------------------------------------------------------
# Base: Python runtime and an unprivileged user
# ---------------------------------------------------------------------------
FROM python:3.13-slim-bookworm AS base

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

RUN groupadd --system app && useradd --system --gid app --home-dir /app --no-create-home app

# ---------------------------------------------------------------------------
# Development: dev/test dependencies, code is bind-mounted by docker compose
# ---------------------------------------------------------------------------
FROM base AS development

COPY requirements/ requirements/
RUN pip install -r requirements/development.txt

COPY --chown=app:app . .
USER app

EXPOSE 8000
CMD ["python", "manage.py", "runserver", "0.0.0.0:8000"]

# ---------------------------------------------------------------------------
# Production: runtime dependencies only, static files collected at build time
# ---------------------------------------------------------------------------
FROM base AS production

COPY requirements/ requirements/
RUN pip install -r requirements/production.txt

COPY --chown=app:app . .

# Production settings refuse to load without real secrets, so collectstatic gets throwaway
# build-only values. They exist only for this RUN step and are not stored in the image.
RUN DJANGO_SETTINGS_MODULE=config.settings.production \
    DJANGO_SECRET_KEY="$(python -c 'import secrets; print(secrets.token_urlsafe(64))')" \
    DJANGO_ALLOWED_HOSTS=localhost \
    DATABASE_URL=postgresql://build:build@localhost/build \
    EMAIL_URL=smtp://localhost:25 \
    FRONTEND_URL=https://build.invalid BACKEND_URL=https://build.invalid \
    python manage.py collectstatic --noinput \
    && chown -R app:app /app/staticfiles \
    && chmod +x /app/docker/entrypoint.sh

USER app

ENV DJANGO_SETTINGS_MODULE=config.settings.production
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD ["python", "docker/healthcheck.py"]

ENTRYPOINT ["/app/docker/entrypoint.sh"]
CMD ["gunicorn", "config.wsgi:application", "-c", "gunicorn.conf.py"]
