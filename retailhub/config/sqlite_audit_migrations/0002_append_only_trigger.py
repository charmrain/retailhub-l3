"""Offline SQLite tests only: PostgreSQL triggers require the real database suite."""
from django.db import migrations
class Migration(migrations.Migration):
    dependencies = [("audit", "0001_initial")]
    operations = []
