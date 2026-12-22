"""Create a new LOCAL .env; never replace an existing one. No external dependencies."""
from pathlib import Path
import secrets

app = Path(__file__).resolve().parents[1] / "retailhub"
settings = {
    "COMPOSE_PROJECT_NAME": "retailhub_handoff",
    "DJANGO_SECRET_KEY": secrets.token_hex(40),
    "MYSQL_PASSWORD": secrets.token_hex(24),
    "MYSQL_ROOT_PASSWORD": secrets.token_hex(32),
    "MYSQL_DATABASE": "retailhub_handoff",
    "MYSQL_USER": "retailhub",
    "MYSQL_HOST": "db",
    "MYSQL_LOCAL_PORT": "23306",
    "RETAILHUB_DEV_PORT": "127.0.0.1:18080",
    "DJANGO_DEBUG": "true",
    "DJANGO_ALLOWED_HOSTS": "localhost,127.0.0.1,testserver",
    "DJANGO_SECURE_COOKIES": "false",
    "AI_PROVIDER": "stub",
    "LDAP_ENABLED": "false",
    "DWH_HOST": "",
    "BRAND_SERVICE_API_URL": "",
}
with (app / ".env").open("x", encoding="utf-8", newline="\n") as handle:
    for key, value in settings.items():
        handle.write(f"{key}={value}\n")
print("Created retailhub/.env for local development only. Do not share or commit it.")
