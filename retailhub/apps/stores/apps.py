from django.apps import AppConfig


class StoresConfig(AppConfig):
    name = "apps.stores"
    verbose_name = "店铺"

    def ready(self):
        from config.mysql_lookups import register_mysql_lookups

        register_mysql_lookups()
