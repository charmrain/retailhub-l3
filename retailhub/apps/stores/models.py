from django.db import models
from django.db.models import Q

from apps.stores.weeks import week_end, week_start

RETAIL_LEASE_TYPE = "Retail"
POPUP_CONTRACT = "Pop-up"  # ContractType of pop-up stores: not in Retail Hub's store lists (design 4.2)


class StoreQuerySet(models.QuerySet):
    def active(self):
        return self.filter(is_deleted=False)

    def listed(self):
        """Retail stores Retail Hub lists: not deleted, not on a pop-up contract."""
        return self.active().filter(lease_type=RETAIL_LEASE_TYPE).exclude(contract_type__iexact=POPUP_CONTRACT)

    def expected_for_range(self, start, end):
        return self.listed().filter(open_date__lte=end).filter(Q(close_date__gte=start) | Q(close_date__isnull=True))

    def expected_for_week(self, day):
        """Retail stores open at any point in the week that contains `day`, pop-up contracts left out (design 4.2)."""
        return (
            self.listed()
            .filter(open_date__lte=week_end(day))
            .filter(Q(close_date__gte=week_start(day)) | Q(close_date__isnull=True))
        )


class Store(models.Model):
    """Copy of the DWH store master, refreshed daily by `sync_stores`. Read-only in Retail Hub."""

    lease_id = models.CharField("LeaseID", max_length=32, primary_key=True)
    village_id = models.CharField("园区", max_length=16, db_index=True)
    lease_type = models.CharField("租约类型", max_length=32)
    unit_no = models.CharField("铺位", max_length=64, blank=True)
    brand_name = models.CharField("品牌", max_length=200)
    brand_key = models.CharField("品牌匹配键", max_length=200, db_index=True)
    brand_identity = models.CharField("品牌 identity", max_length=64, blank=True, db_index=True)  # links the DWH brand table
    is_popup = models.BooleanField("快闪店", default=False)
    contract_type = models.CharField("合同类型", max_length=32, blank=True)  # ContractType: "Pop-up" for pop-up contracts
    segment = models.CharField("Segment", max_length=64, blank=True)
    retail_manager = models.CharField("RM", max_length=100, blank=True)
    open_date = models.DateField("开店日期", null=True, blank=True)
    close_date = models.DateField("关店日期", null=True, blank=True)
    is_deleted = models.BooleanField("DWH 中已删除", default=False)
    synced_at = models.DateTimeField("最后同步时间")

    objects = StoreQuerySet.as_manager()

    class Meta:
        verbose_name = "店铺"
        verbose_name_plural = "店铺"
        ordering = ["village_id", "brand_name"]
        indexes = [models.Index(fields=["village_id", "brand_key"])]

    def __str__(self):
        return f"{self.brand_name} {self.unit_no} ({self.lease_id})"

    @property
    def rm_display(self):
        return self.retail_manager or "未分配"


class BusinessCalendarWeek(models.Model):
    """One complete Monday–Sunday row validated against the DWH date dimension."""

    monday = models.DateField(primary_key=True)
    week_year = models.PositiveSmallIntegerField()
    week_number = models.PositiveSmallIntegerField()
