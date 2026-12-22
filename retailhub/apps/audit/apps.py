from django.apps import AppConfig


class AuditConfig(AppConfig):
    name = "apps.audit"
    verbose_name = "操作审计"

    def ready(self):
        from apps.audit import signals  # noqa: F401  (connects the receivers)
