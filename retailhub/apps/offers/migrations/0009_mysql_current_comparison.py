from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("offers", "0008_collection_period")]

    operations = [
        migrations.RemoveConstraint(
            model_name="offercomparison", name="one_current_comparison_per_offer",
        ),
        migrations.AddField(
            model_name="offercomparison", name="current_offer_key",
            field=models.GeneratedField(
                expression=models.Case(
                    models.When(is_current=True, then=models.F("offer_id")),
                    default=models.Value(None),
                ),
                output_field=models.BigIntegerField(), db_persist=True, null=True, unique=True,
            ),
        ),
    ]
