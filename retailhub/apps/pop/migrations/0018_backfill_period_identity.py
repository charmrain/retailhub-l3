from django.db import migrations

def backfill(apps, schema_editor):
    Period = apps.get_model("offers", "OfferPeriod")
    alias = schema_editor.connection.alias
    for model in ("PopJob", "PopEdit"):
        Model = apps.get_model("pop", model)
        for obj in Model.objects.using(alias).filter(period__isnull=True).iterator():
            groups = Period.objects.using(alias).filter(kind="collection", start_date=obj.week_start)
            if groups.count() == 1:
                group = groups.get()
                fields = {"period_id": group.pk}
                if model == "PopJob": fields["period_end"] = group.end_date
                Model.objects.using(alias).filter(pk=obj.pk).update(**fields)

class Migration(migrations.Migration):
    dependencies = [("pop", "0017_remove_popedit_one_pop_edit_per_store_and_period_and_more")]
    operations = [migrations.RunPython(backfill, migrations.RunPython.noop)]
