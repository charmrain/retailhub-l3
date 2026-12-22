"""Join the deployed historical-copy branch and main copy tracing. No schema or data changes."""
from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [
        ("offers", "0018_lyoffer_standardized_copy"),
        ("offers", "0019_standardization_trace"),
    ]
    operations = []
