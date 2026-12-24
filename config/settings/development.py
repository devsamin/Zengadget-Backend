"""Local development settings."""

from .base import *  # noqa: F403
from .base import MIDDLEWARE, REST_FRAMEWORK, env

DEBUG = env.bool("DJANGO_DEBUG", default=True)
# 0.0.0.0 is the address the dev server binds to inside the container.
ALLOWED_HOSTS = env.list(
    "DJANGO_ALLOWED_HOSTS",
    default=["localhost", "127.0.0.1", "0.0.0.0"],  # noqa: S104
)

# Allow any frontend dev server unless origins are listed explicitly.
CORS_ALLOW_ALL_ORIGINS = env.bool("CORS_ALLOW_ALL_ORIGINS", default=True)

# The browsable API is handy while developing.
REST_FRAMEWORK["DEFAULT_RENDERER_CLASSES"] = (
    "utils.camelcase.CamelCaseJSONRenderer",
    "utils.camelcase.CamelCaseBrowsableAPIRenderer",
)

# The dev container runs gunicorn (not runserver) so each worker thread keeps its database
# connection open (CONN_MAX_AGE). runserver opens a new thread, and so a new TLS connection to
# the remote database, for every request: about 2.5 s per uncached request from Dhaka to Neon.
# WhiteNoise serves the admin's static files straight from the app directories.
_security_index = MIDDLEWARE.index("django.middleware.security.SecurityMiddleware")
MIDDLEWARE = [
    *MIDDLEWARE[: _security_index + 1],
    "whitenoise.middleware.WhiteNoiseMiddleware",
    *MIDDLEWARE[_security_index + 1 :],
]
WHITENOISE_USE_FINDERS = True
WHITENOISE_AUTOREFRESH = True
