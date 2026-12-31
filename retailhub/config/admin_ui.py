"""The admin's navigation and home page (django-unfold, settings.UNFOLD).

The sidebar has the same groups as the workbench's (工作台 first), so moving
between the two feels like one product. Each entry shows only to users who may
open it.
"""

from django.contrib.auth import get_user_model
from django.db.models import Count, Q
from django.urls import reverse
from django.utils import timezone

from apps.audit.events import is_auditor
from apps.events.admin import can_monitor_events
from apps.events.models import Booking
from config.assets import asset


def wordmark_style(request):
    return asset("css/wordmark.css")


def favicon(request):
    return asset("favicon.png")


def _items(entries, *, outside=False):
    # Workbench pages are never the current page inside the admin; without this, "/" would match every path.
    items = []
    for title, icon, target, allowed in entries:
        if allowed:
            url_name, _, fragment = target.partition("#")
            item = {"title": title, "icon": icon, "link": reverse(url_name, fragment=fragment or None)}
            if outside or fragment:
                item["active"] = False
            items.append(item)
    return items


def sidebar(request):
    user = request.user
    monitor_events = can_monitor_events(user)
    groups = [
        ("工作台", [
            # Retail's pages under their v11 names; the admin itself stays in Chinese.
            ("Offer Overview", "fact_check", "offers:review", user.has_perm("offers.view_offer")),
            ("Offer Strength Review", "bar_chart", "reports:overview", user.has_perm("offers.view_offer")),
            ("POP Generator", "print", "pop:index", user.has_perm("pop.generate_pop")),
            ("品牌 Logo", "image", "logos:index", user.has_perm("pop.view_brandlogo")),
        ]),
        ("运维", [
            ("后台首页", "home", "admin:index", True),
            ("同步与 AI 处理", "sync", "admin:offers_syncrun_changelist", user.has_perm("offers.view_syncrun")),
            ("Brand Service 源 Offer", "cloud_download", "admin:offers_shopoffer_changelist", user.has_perm("offers.view_shopoffer")),
            ("Offer 处理结果", "smart_toy", "admin:offers_offer_changelist", user.has_perm("offers.view_offer")),
            ("Offer 提交", "inbox", "admin:offers_offersubmission_changelist", user.has_perm("offers.view_offersubmission")),
            ("同比结果", "compare_arrows", "admin:offers_offercomparison_changelist", user.has_perm("offers.view_offercomparison")),
            ("历史 Offer", "history", "admin:offers_lyoffer_changelist", user.has_perm("offers.view_lyoffer")),
            ("Offer 标准化规则", "menu_book", "admin:copy_rules", user.has_perm("offers.view_offer")),
            ("AI 调用记录", "memory", "admin:ai_aicalllog_changelist", user.has_perm("ai.view_aicalllog")),
            ("POP 生成记录", "description", "admin:pop_popjob_changelist", user.has_perm("pop.view_popjob")),
            ("POP 模板", "dashboard_customize", "admin:pop_poptemplate_changelist", user.has_perm("pop.view_poptemplate")),
            ("店铺", "storefront", "admin:stores_store_changelist", user.has_perm("stores.view_store")),
        ]),
        ("Event Management", [
            ("Overview", "dashboard", "admin:index#event-management", monitor_events),
            ("Booking List", "event", "admin:events_booking_changelist", monitor_events),
            ("Activity Log", "history", "admin:events_booking_activity", monitor_events),
        ]),
        ("用户与权限", [
            ("权限申请", "how_to_reg", "admin:accounts_accessrequest_changelist", user.has_perm("accounts.view_accessrequest")),
            ("用户", "person", "admin:auth_user_changelist", user.has_perm("auth.view_user")),
            ("角色", "group", "admin:auth_group_changelist", user.has_perm("auth.view_group")),
        ]),
        ("审计", [
            ("审计日志", "shield", "admin:audit_auditlog_changelist", is_auditor(user)),
        ]),
    ]
    navigation = []
    for title, entries in groups:
        items = _items(entries, outside=title == "工作台")
        if items:
            navigation.append({"title": title, "separator": bool(navigation), "items": items})
    return navigation


def dashboard(request, context):
    """Counts for the admin home page: what is waiting for an admin right now."""
    from apps.offers import operations
    from apps.offers.models import Offer, SyncRun
    from apps.offers.processing import MAX_ATTEMPTS

    user = request.user
    cards = []
    if user.has_perm("offers.view_syncrun"):
        last = SyncRun.objects.first()
        stuck = Offer.objects.filter(review_status=Offer.ReviewStatus.AI_FAILED, retry_count__gte=MAX_ATTEMPTS).count()
        runs = reverse("admin:offers_syncrun_changelist")
        cards += [
            {"title": "等待 AI 处理", "value": operations.due_count(), "note": "定时任务每 15 分钟处理一次", "url": runs},
            {"title": "AI 失败、不再重试", "value": stuck, "note": "选中后重新处理" if stuck else "没有",
             "url": f"{reverse('admin:offers_offer_changelist')}?review_status__exact=ai_failed", "warn": bool(stuck)},
            {"title": "最近一次同步",
             "value": last.get_status_display() if last else "—",
             "note": f"{last.get_kind_display()} · {timezone.localtime(last.started_at):%m/%d %H:%M}" if last else "还没有同步过",
             "url": runs, "warn": bool(last and last.status == SyncRun.Status.FAILED)},
        ]
    if user.has_perm("auth.view_user"):
        from apps.accounts.admin import missing_village

        users = get_user_model().objects
        waiting = users.filter(groups__isnull=True, is_superuser=False, is_active=True).count()
        no_village = missing_village(users.all()).count()
        cards += [
            {"title": "未分配角色的用户", "value": waiting, "note": "分配角色后才能使用" if waiting else "没有",
             "url": f"{reverse('admin:auth_user_changelist')}?role=none", "warn": bool(waiting)},
            {"title": "未分配购物村的用户", "value": no_village, "note": "有角色，但看不到任何购物村的数据" if no_village else "没有",
             "url": f"{reverse('admin:auth_user_changelist')}?village=none", "warn": bool(no_village)},
        ]
    if user.has_perm("accounts.view_accessrequest"):
        from apps.accounts.models import AccessRequest
        pending = AccessRequest.objects.filter(status=AccessRequest.Status.PENDING).count()
        cards.append({"title": "待审批权限申请", "value": pending, "note": "选择角色和购物村后批准，或填写原因拒绝",
                      "url": reverse("admin:accounts_accessrequest_changelist") + "?status__exact=pending", "warn": bool(pending)})
    context["rh_cards"] = cards
    if can_monitor_events(user):
        pending = Q(status=Booking.Status.PENDING)
        waitlist = Q(status=Booking.Status.WAITLIST)
        unsigned = Q(status=Booking.Status.CONFIRMED, contract_signed=False)
        counts = Booking.objects.aggregate(pending=Count("pk", filter=pending), waitlist=Count("pk", filter=waitlist),
                                           unsigned=Count("pk", filter=unsigned))
        bookings = reverse("admin:events_booking_changelist")
        context["rh_event_cards"] = [
            {"title": "Awaiting Approval", "value": counts["pending"], "url": f"{bookings}?status__exact=tbc"},
            {"title": "Waitlisted Bookings", "value": counts["waitlist"], "url": f"{bookings}?status__exact=waitlist"},
            {"title": "Confirmed, Contract Unsigned", "value": counts["unsigned"],
             "url": f"{bookings}?status__exact=confirmed&contract_signed__exact=0"},
        ]
    return context
