"""Retail Hub settings.

Everything environment-specific comes from environment variables (the .env
file next to compose.yaml). See .env.example for the full list.
"""

import os
from datetime import date
from pathlib import Path

from django.core.exceptions import ImproperlyConfigured

from config.database import mysql_database_config

BASE_DIR = Path(__file__).resolve().parent.parent


def env(name, default=""):
    return os.environ.get(name, default)


def env_bool(name, default=False):
    value = os.environ.get(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def env_list(name, default=""):
    return [item.strip() for item in env(name, default).split(",") if item.strip()]


def env_map(name, default=""):
    """'SH1:SHV,SZ1:SZV' -> {'SH1': 'SHV', 'SZ1': 'SZV'}"""
    pairs = (item.split(":", 1) for item in env_list(name, default) if ":" in item)
    return {key.strip(): value.strip() for key, value in pairs}


SECRET_KEY = os.environ["DJANGO_SECRET_KEY"]
DEBUG = env_bool("DJANGO_DEBUG")
ALLOWED_HOSTS = env_list("DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1")
CSRF_TRUSTED_ORIGINS = env_list("DJANGO_CSRF_TRUSTED_ORIGINS")

INSTALLED_APPS = [
    "unfold",  # admin theme; must come before django.contrib.admin
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "apps.stores",
    "apps.offers",
    "apps.ai",
    "apps.reports",
    "apps.pop",
    "apps.audit",
    "apps.accounts",
    "apps.events",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "config.middleware.LanguageMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "apps.audit.middleware.AuditMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "config.urls"
WSGI_APPLICATION = "config.wsgi.application"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "config.context_processors.navigation",
            ],
            "libraries": {"assets": "config.assets"},  # {% asset %}: static links that change with the file
        },
    },
]

DATABASES = {"default": mysql_database_config(os.environ)}

# The only backend: LDAP failures never fall through to ordinary local passwords.
AUTHENTICATION_BACKENDS = ["apps.accounts.backends.RetailHubBackend"]
LDAP_ENABLED = env_bool("LDAP_ENABLED")
LDAP_URI = env("LDAP_URI")
LDAP_DOMAIN = env("LDAP_DOMAIN", "VRCHINA")
LDAP_UPN_SUFFIX = env("LDAP_UPN_SUFFIX", "valueretailchina.com")
LDAP_BASE_DN = env("LDAP_BASE_DN")
LDAP_DOMAIN_SID = env("LDAP_DOMAIN_SID")
LDAP_TIMEOUT_SECONDS = int(env("LDAP_TIMEOUT_SECONDS", "5"))
LDAP_CA_FILE = env("LDAP_CA_FILE")
# Verified ordinary AD distribution groups. Read memberOf only for users needing access.
LDAP_RETAIL_GROUP_VILLAGES = {
    env("LDAP_RETAIL_SHV_GROUP_DN", "CN=SHV-Retail Operation,OU=Distrbution Lists,OU=Users and Groups,OU=SHV,OU=Valueretailchina,DC=valueretailchina,DC=com"): "SHV",
    env("LDAP_RETAIL_SZV_GROUP_DN", "CN=SZV-Retail Operation,OU=Distribution Lists,OU=Users and Groups,OU=SZV,OU=Valueretailchina,DC=valueretailchina,DC=com"): "SZV",
}
LDAP_RETAIL_GROUP_VILLAGES = {dn: village for dn, village in LDAP_RETAIL_GROUP_VILLAGES.items() if dn}


AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator", "OPTIONS": {"min_length": 10}},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

LANGUAGE_CODE = "zh-hans"
# Retail's pages switch between English and Chinese (EN / 中文 in the top bar, kept in a cookie), English
# until the user picks; the admin stays Chinese (config/middleware.py). Texts are written in English and
# translated in locale/zh_Hans (django.po for pages, djangojs.po for page scripts, with the admin theme's
# own texts); `manage.py compile_translations` rebuilds the .mo files, which are committed.
LANGUAGES = [("en", "English"), ("zh-hans", "中文")]
RETAIL_DEFAULT_LANGUAGE = env("RETAIL_DEFAULT_LANGUAGE", "en")
ADMIN_LANGUAGE = "zh-hans"
LANGUAGE_COOKIE_NAME = "retailhub_language"
LANGUAGE_COOKIE_AGE = 365 * 24 * 3600
LOCALE_PATHS = [BASE_DIR / "locale"]
TIME_ZONE = "Asia/Shanghai"
USE_I18N = True
USE_TZ = True

STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
STATICFILES_DIRS = [BASE_DIR / "static"]
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "whitenoise.storage.CompressedStaticFilesStorage"},
}
MEDIA_URL = "media/"
MEDIA_ROOT = Path(env("RETAILHUB_MEDIA_ROOT", str(BASE_DIR / "media")))

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

LOGIN_URL = "login"
LOGIN_REDIRECT_URL = "home"
LOGOUT_REDIRECT_URL = "login"
SESSION_COOKIE_AGE = 8 * 60 * 60

# Admin theme (django-unfold): the workbench's palette and sidebar groups. config/admin_ui.py builds
# the sidebar per user and the admin home page counts.
_ZINC = {
    "50": "oklch(98.5% 0 0)", "100": "oklch(96.7% .001 286.375)", "200": "oklch(92% .004 286.32)",
    "300": "oklch(87.1% .006 286.286)", "400": "oklch(70.5% .015 286.067)", "500": "oklch(55.2% .016 285.938)",
    "600": "oklch(44.2% .017 285.786)", "700": "oklch(37% .013 285.805)", "800": "oklch(27.4% .006 286.033)",
    "900": "oklch(21% .006 285.885)", "950": "oklch(14.1% .005 285.823)",
}
UNFOLD = {
    "SITE_TITLE": "Retail Hub 后台",
    "SITE_HEADER": "Retail Hub",
    "STYLES": ["config.admin_ui.wordmark_style"],
    "SITE_FAVICONS": [{"rel": "icon", "type": "image/png", "href": "config.admin_ui.favicon"}],
    "SITE_SUBHEADER": "后台管理",
    "SITE_URL": "/",
    "SITE_SYMBOL": "storefront",
    "SHOW_VIEW_ON_SITE": False,
    "THEME": "light",  # the workbench is light only
    "BORDER_RADIUS": "10px",
    # Black primary like the workbench's buttons: 600 is what buttons, links and the active menu use.
    "COLORS": {"base": _ZINC, "primary": {**_ZINC, "600": _ZINC["900"], "700": _ZINC["950"]}},
    "DASHBOARD_CALLBACK": "config.admin_ui.dashboard",
    "SIDEBAR": {"show_search": True, "show_all_applications": False, "navigation": "config.admin_ui.sidebar"},
}

# Shopping villages and their names: Store.village_id, i.e. the DWH's VillageID after DWH_VILLAGE_CODES below.
# Users see only the villages they are given (apps/accounts); a code the store master brings that isn't
# listed here shows as it is.
VILLAGES = {"SHV": "上海购物村", "SZV": "苏州购物村"}

# Store master (system design 5.1): sync_stores reads the DWH store table with a read-only account
# (apps/stores/dwh.py). With no DWH_HOST it reads a CSV export of the same query instead
# (STORE_CSV_PATH; in production inbox/stores.csv). --csv always wins.
DWH_HOST = env("DWH_HOST")
DWH_PORT = int(env("DWH_PORT", "1433"))
DWH_DATABASE = env("DWH_DATABASE")
DWH_USER = env("DWH_USER")
DWH_PASSWORD = env("DWH_PASSWORD")
DWH_TDS_VERSION = env("DWH_TDS_VERSION", "7.4")  # SQL Server 2012 and later; 7.3 for 2008
DWH_LOGIN_TIMEOUT_SECONDS = int(env("DWH_LOGIN_TIMEOUT_SECONDS", "15"))
DWH_QUERY_TIMEOUT_SECONDS = int(env("DWH_QUERY_TIMEOUT_SECONDS", "300"))
# The DWH's VillageID -> the village codes Retail Hub uses (VILLAGES). Codes not listed are kept as they are.
DWH_VILLAGE_CODES = env_map("DWH_VILLAGE_CODES", "SH1:SHV,SZ1:SZV")
STORE_CSV_PATH = env("STORE_CSV_PATH")
STORE_CSV_ENCODING = env("STORE_CSV_ENCODING", "utf-8-sig")

# Brand Service offer API (system design 6)
BRAND_SERVICE_API_URL = env("BRAND_SERVICE_API_URL")
BRAND_SERVICE_API_KEY = env("BRAND_SERVICE_API_KEY")
BRAND_SERVICE_API_KEY_HEADER = env("BRAND_SERVICE_API_KEY_HEADER", "X-API-Key")
BRAND_SERVICE_TIMEOUT_SECONDS = float(env("BRAND_SERVICE_TIMEOUT_SECONDS", "20"))
# Signed v1.1 source ingestion. API-key settings above are legacy/mock only.
BRAND_SERVICE_APP_KEY = env("BRAND_SERVICE_APP_KEY")
BRAND_SERVICE_SIGN_KEY = env("BRAND_SERVICE_SIGN_KEY")
BRAND_SERVICE_METHOD_VERSION = env("BRAND_SERVICE_METHOD_VERSION", "1.0")
# Required only for first source ingestion; later runs use the persisted successful checkpoint.
BRAND_SERVICE_SYNC_START_TIME = env("BRAND_SERVICE_SYNC_START_TIME")

# Collection period (system design 4.1, apps/stores/weeks.py): Brand Service collects offers every two weeks.
# A period is OFFER_PERIOD_WEEKS weeks, counted from OFFER_PERIOD_ANCHOR, a Monday that starts a period.
OFFER_PERIOD_WEEKS = int(env("OFFER_PERIOD_WEEKS", "2"))
OFFER_PERIOD_ANCHOR = date.fromisoformat(env("OFFER_PERIOD_ANCHOR", "2026-11-02"))
if OFFER_PERIOD_ANCHOR.weekday() != 0:
    raise ImproperlyConfigured(f"OFFER_PERIOD_ANCHOR {OFFER_PERIOD_ANCHOR} 不是周一")
if OFFER_PERIOD_WEEKS < 1:
    raise ImproperlyConfigured("OFFER_PERIOD_WEEKS 必须为正整数")

# YoY comparison (system design 4.2): compare a pop-up store with the brand's main store's last year.
POPUP_COMPARE_WITH_MAIN_STORE = env_bool("POPUP_COMPARE_WITH_MAIN_STORE")

# AI service (system design 7.1). AI_PROVIDER: "openai" for any OpenAI-compatible API,
# or "stub" for the offline stand-in used in local development and tests.
AI_PROVIDER = env("AI_PROVIDER")
AI_BASE_URL = env("AI_BASE_URL")
AI_API_KEY = env("AI_API_KEY")
AI_MODEL = env("AI_MODEL")
AI_TIMEOUT_SECONDS = float(env("AI_TIMEOUT_SECONDS", "60"))
AI_RETRIES = int(env("AI_RETRIES", "1"))
AI_RETRY_BACKOFF_SECONDS = float(env("AI_RETRY_BACKOFF_SECONDS", "2"))
AI_JSON_MODE = env_bool("AI_JSON_MODE", True)

# POP generation (system design 8)
POP_TEMPLATE_MAX_MB = 50
# Brand logos are downloaded from the DWH brand table's brand_logo URLs, from these hosts only.
POP_LOGO_HOSTS = env_list("POP_LOGO_HOSTS", "static.thebicestercollection.cn")
POP_LOGO_MAX_MB = 5
POP_LOGO_BATCH_MAX_MB = 200  # one upload on the Brand LOGO box: a zip of Retail's logo files
# A logo file below this resolution at the size it prints is flagged (most DWH logos print at 40-80 dpi).
POP_LOGO_MIN_DPI = int(env("POP_LOGO_MIN_DPI", "50"))
# Fonts that measure POP text: Noto Sans CJK SC for Chinese; DejaVu Sans for English, which runs
# wider than the template's BrownStd. (path, face index in the font collection)
POP_MEASURE_FONTS = {
    "cn": ("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc", 2),
    "cn_bold": ("/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc", 2),
    "latin": ("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", 0),
    "latin_bold": ("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 0),
}
# Generating POPs and reading uploaded templates run in the background (apps/pop/tasks.py): a
# thread in the web process, its progress in the database. A task that hasn't reported for this
# long is taken as interrupted (the process restarted). Inline: run in the request (tests).
POP_TASK_STALE_SECONDS = int(env("POP_TASK_STALE_SECONDS", "30"))
POP_TASKS_INLINE = env_bool("POP_TASKS_INLINE", False)
# Page previews (apps/pop/render.py): LibreOffice draws the PPT as PDF, poppler one picture per
# page. At most POP_RENDER_SLOTS LibreOffice at a time, each stopped after POP_RENDER_TIMEOUT s.
POP_PREVIEWS = env_bool("POP_PREVIEWS", True)
POP_RENDER_SLOTS = int(env("POP_RENDER_SLOTS", "2"))
POP_RENDER_TIMEOUT = int(env("POP_RENDER_TIMEOUT", "300"))
POP_PREVIEW_WIDTH_PX = 1240
# A single offer alone on a POP (全场2折起, 7折) grows to fill the copy width, up to this: the largest
# size on Retail's finished POPs (2.5折起, 115 pt). A template whose own pages show a single offer
# uses that offer's size instead.
POP_SINGLE_OFFER_MAX_PT = int(env("POP_SINGLE_OFFER_MAX_PT", "115"))  # A4 at 150 dpi: sharp when zoomed to full size

# Audit log (system design 13.1)
AUDIT_RETENTION_MONTHS = int(env("AUDIT_RETENTION_MONTHS", "12"))
AUDIT_EXPORT_DIR = Path(env("AUDIT_EXPORT_DIR", str(BASE_DIR / "audit_exports")))
# True only behind our nginx, which sets X-Real-IP; otherwise clients could forge their IP.
AUDIT_TRUST_PROXY_HEADERS = env_bool("AUDIT_TRUST_PROXY_HEADERS")
AUDIT_EXCLUDED_PATH_PREFIXES = ("/static/", "/media/", "/healthz", "/favicon.ico")

# Behind nginx in production: trust its X-Forwarded-Proto and send cookies over HTTPS only.
if not DEBUG:
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
    SESSION_COOKIE_SECURE = env_bool("DJANGO_SECURE_COOKIES", True)
    CSRF_COOKIE_SECURE = env_bool("DJANGO_SECURE_COOKIES", True)

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {
        "plain": {"format": "{asctime} {levelname} {name} {message}", "style": "{"},
    },
    "handlers": {
        "console": {"class": "logging.StreamHandler", "formatter": "plain"},
    },
    "root": {"handlers": ["console"], "level": env("DJANGO_LOG_LEVEL", "INFO")},
}
