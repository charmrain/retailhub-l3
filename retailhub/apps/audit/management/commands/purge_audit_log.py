from django.conf import settings
from django.core.management.base import BaseCommand

from apps.audit.models import AuditLog
from apps.audit.retention import retention_cutoff


class Command(BaseCommand):
    help = "Delete audit records older than AUDIT_RETENTION_MONTHS. The database trigger refuses anything newer."

    def handle(self, *args, **options):
        cutoff = retention_cutoff()
        deleted, _ = AuditLog.objects.filter(occurred_at__lt=cutoff).delete()
        self.stdout.write(
            self.style.SUCCESS(
                f"已删除 {cutoff:%Y-%m-%d %H:%M} 之前的审计日志 {deleted} 条"
                f"（保留期 {settings.AUDIT_RETENTION_MONTHS} 个月）"
            )
        )
