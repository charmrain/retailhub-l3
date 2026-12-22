"""Explicit opt-in offline suite; never use for a deployed Retail Hub."""
import os
os.environ.setdefault("DJANGO_SECRET_KEY", "offline-tests-not-for-production")
from .settings import *
DATABASES = {"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": ":memory:"}}
MIGRATION_MODULES = {"audit": "config.sqlite_audit_migrations"}
PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]
AI_PROVIDER = "stub"
SECRET_KEY = "offline-tests-not-for-production"
ALLOWED_HOSTS = ["testserver", "localhost", "127.0.0.1"]
DEBUG = True
