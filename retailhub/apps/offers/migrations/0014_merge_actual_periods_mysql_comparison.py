"""Join actual-period and MySQL comparison migrations without rewriting applied history."""
from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [
        ("offers", "0013_comparablecomparison_input_snapshot_and_more"),
        ("offers", "0009_mysql_current_comparison"),
    ]
    operations = []
