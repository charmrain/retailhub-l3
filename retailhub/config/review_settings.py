"""Explicit local acceptance environment; synthetic data and offline AI, never production."""
from .settings import *
# This existing, synthetic acceptance environment has its own PostgreSQL container.
# Do not inherit the production MySQL default or point it at the live business DB.
DATABASES = {"default": {
    "ENGINE": "django.db.backends.postgresql",
    "NAME": env("POSTGRES_DB", "retailhub"),
    "USER": env("POSTGRES_USER", "retailhub"),
    "PASSWORD": env("POSTGRES_PASSWORD"),
    "HOST": env("POSTGRES_HOST", "db"),
    "PORT": env("POSTGRES_PORT", "5432"),
}}
REVIEW_ENVIRONMENT = True
DEBUG = True
ALLOWED_HOSTS = ["localhost", "127.0.0.1", "testserver", "host.docker.internal"]
AI_PROVIDER = "stub"
LDAP_ENABLED = False
DWH_HOST = ""
BRAND_SERVICE_API_URL = ""
BRAND_SERVICE_APP_KEY = ""
BRAND_SERVICE_SIGN_KEY = ""
POP_PREVIEWS = False
MEDIA_ROOT = BASE_DIR / "data" / "period_comparison_20261117" / "review-media"

# The review image predates LDAP dependencies; only this synthetic environment uses local auth.
AUTHENTICATION_BACKENDS = ["django.contrib.auth.backends.ModelBackend"]
