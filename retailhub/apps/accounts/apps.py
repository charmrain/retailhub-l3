from django.apps import AppConfig


class AccountsConfig(AppConfig):
    name = "apps.accounts"
    verbose_name = "用户与权限"

    def ready(self):
        from django.conf import settings

        if settings.LDAP_ENABLED:
            from apps.accounts.directory import get_directory
            get_directory()  # configuration only; never bind, search or preheat AD at startup
