"""Join the source mirror and the business-period migration histories."""
from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [
        ("offers", "0010_shop_offer_ingestion"),
        ("offers", "0014_merge_actual_periods_mysql_comparison"),
    ]
    operations = []
