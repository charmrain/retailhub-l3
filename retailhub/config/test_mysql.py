"""MySQL deployment contract: managed database in production, same engine locally."""

import pytest
import yaml
from django.conf import settings


def test_default_database_uses_mysql():
    assert settings.DATABASES["default"]["ENGINE"] == "django.db.backends.mysql"


def test_mysql_config_uses_cloud_endpoint_without_postgres_fallback():
    from config.database import mysql_database_config

    config = mysql_database_config({
        "MYSQL_DATABASE": "retailhub_uat", "MYSQL_USER": "app", "MYSQL_PASSWORD": "secret",
        "MYSQL_HOST": "cdb.example.internal", "MYSQL_PORT": "3307",
        "POSTGRES_HOST": "old-db", "POSTGRES_PASSWORD": "old-secret",
    })
    assert (config["HOST"], config["PORT"], config["NAME"]) == ("cdb.example.internal", "3307", "retailhub_uat")
    assert config["PASSWORD"] == "secret"
    assert config["OPTIONS"]["charset"] == "utf8mb4"
    assert config["OPTIONS"]["isolation_level"] == "read committed"
    assert "ssl" not in config["OPTIONS"]


def test_mysql_config_supports_cloud_ca_when_supplied():
    from config.database import mysql_database_config

    options = mysql_database_config({"MYSQL_SSL_CA": "/certs/mysql-ca.pem"})["OPTIONS"]
    assert options["ssl"]["ca"] == "/certs/mysql-ca.pem"
    assert options["ssl"]["check_hostname"] is True


def test_production_uses_managed_database_not_local_db_or_backup():
    from pathlib import Path

    root = Path(settings.BASE_DIR)
    base = yaml.safe_load((root / "compose.yaml").read_text())
    production = yaml.safe_load((root / "compose.prod.yaml").read_text())
    assert set(base["services"]) == {"web"}
    assert set(production["services"]) == {"web", "scheduler", "nginx"}
    for name in ("web", "scheduler"):
        assert "db" not in production["services"][name].get("depends_on", {})
        assert "MYSQL_HOST" not in production["services"][name].get("environment", {})
    assert not (root / "deploy" / "backup.sh").exists()


def test_local_database_matches_cloud_mysql_series():
    from pathlib import Path

    development = yaml.safe_load((Path(settings.BASE_DIR) / "compose.override.yaml").read_text())
    db = development["services"]["db"]
    assert db["image"] == "mysql:8.0.30"
    assert "--collation-server=utf8mb4_0900_as_cs" in db["command"]
    assert development["services"]["web"]["environment"]["MYSQL_HOST"] == "db"

@pytest.mark.django_db
def test_check_mysql_reports_real_server_without_credentials(capsys):
    from django.core.management import call_command

    call_command("check_mysql")
    output = capsys.readouterr().out
    assert "version:" in output and "8.0." in output
    assert "utf8mb4_0900_as_cs" in output
    assert "isolation: READ-COMMITTED" in output
    password = settings.DATABASES["default"]["PASSWORD"]
    if password:
        assert password not in output

@pytest.mark.django_db
def test_mysql_preserves_case_sensitive_keys_and_unicode_json():
    from django.utils import timezone
    from apps.stores.models import Store
    from apps.ai.models import AICallLog

    for lease in ("CaseStore", "casestore"):
        Store.objects.create(lease_id=lease, village_id="SHV", lease_type="Retail", synced_at=timezone.now())
    assert Store.objects.filter(lease_id="CaseStore").count() == 1
    assert Store.objects.filter(lease_id="casestore").count() == 1
    value = {"中文": "优惠 😊", "nested": {"values": [1, True, None]}}
    record = AICallLog.objects.create(purpose="mysql_test", model="stub", request=value, attempt=1)
    record.refresh_from_db()
    assert record.request == value


@pytest.mark.django_db
def test_case_insensitive_lookups_do_not_change_exact_keys(django_user_model):
    from django.db.models import F
    from django.utils import timezone
    from apps.stores.models import Store

    user = django_user_model.objects.create_user(username="Employee@Offline.Invalid")
    assert django_user_model.objects.get(username__iexact="employee@offline.invalid") == user
    store = Store.objects.create(
        lease_id="CaseSearch", village_id="SHV", lease_type="Retail", brand_name="Goose 50%_Off",
        synced_at=timezone.now(),
    )
    for lookup, value in (("icontains", "GOOSE"), ("istartswith", "goose"), ("iendswith", "_OFF"), ("icontains", "50%_")):
        assert Store.objects.filter(**{f"brand_name__{lookup}": value}).get().pk == store.pk
    assert not Store.objects.filter(brand_name__icontains="50%X").exists()
    assert Store.objects.filter(brand_name__iexact=F("brand_name")).exists()
    assert not Store.objects.filter(lease_id="casesearch").exists()
    Store.objects.filter(pk=store.pk).update(contract_type="POP-UP")
    assert not Store.objects.listed().filter(pk=store.pk).exists()
