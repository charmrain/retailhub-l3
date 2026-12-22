from django.urls import reverse

from config.context_processors import allowed_nav


WORKSPACES = (
    ("weekly", "Weekly Performance Review", "Bring the week together, complete the commentary and generate the recap.",
     ("Village Performance", "Events & Pop-ups", "Customer Profile")),
    ("brands", "Brand 360", "One record per brand: performance, activities, meetings and Tier contacts.",
     ("Overview", "Events & Meetings", "Contacts")),
    ("merch", "Merchandise View", "Review confirmed inventory metrics, benchmarks and tracker-led alerts.",
     ("Inventory", "Week Cover", "Village Compare")),
    ("map", "Remerch Map", "Explore every unit by brand, lease expiry and quartile performance.",
     ("Unit Details", "New Stores", "Quartile Filters")),
    ("peak", "Campaign Preparation", "Prepare offers and stores before each campaign, then review CRM coupon results.",
     ("Offers", "Store Readiness", "CRM Coupons")),
    ("training", "Training", "Log brand trainings once and see whether the focused KPI improved afterwards.",
     ("Training Log", "KPI Before / After", "Feeds QBM")),
    ("market", "External Context", "Capture weekly intelligence once and retain a searchable history.",
     ("Market Updates", "History", "Controlled Data")),
)

MAINTAIN_CARDS = (
    ("meeting", "Brand Meeting Calendar"),
    ("trend", "Brand Internal Trend"),
    ("training", "Training Calendar"),
    ("peak", "Key Brands Big Player"),
    ("meeting", "WeChat Readership & Tags"),
    ("peak", "Brand Targets & Ranking"),
    ("meeting", "Brand Contacts"),
)


def portal_context(request, section, show_maintain):
    pages = allowed_nav(request.user)
    query = request.GET.urlencode() if section == "home" else ""
    campaign_url = reverse(pages[0]["url_name"]) + (f"?{query}" if query else "") if pages else None
    name = request.user.get_full_name() or request.user.get_username()
    initials = "".join(part[0] for part in name.split()[:2]) if len(name.split()) > 1 else name[:2]
    return {
        "section": section,
        "show_maintain": show_maintain,
        "campaign_url": campaign_url,
        "workspaces": WORKSPACES,
        "portal_name": name,
        "initials": initials.upper(),
    }
