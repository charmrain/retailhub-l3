from apps.accounts.models import VillageAccess


def give_villages(user, villages=None):
    """Village access for a test user: None for every village, else the VillageIDs given (may be none)."""
    VillageAccess.objects.update_or_create(
        user=user, defaults={"all_villages": villages is None, "villages": sorted(villages or [])}
    )
    return user
