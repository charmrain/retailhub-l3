"""One logo per brand instead of per DWH brand identity (system design 5.12).

An identity is a brand in one village, pop-up or not, and the store master sometimes gives a store
another brand's identity (Fila's new Suzhou store has Fila Fusion's), so logos are kept by brand name
now. Each brand keeps the picture most of its stores' identities had (then one uploaded by hand, then
the newest), with that picture's display size. Logos are no longer downloaded from the DWH, so the
download fields go. Files no logo uses any more stay in media/logos/ and can be removed by hand.
"""

from collections import Counter, defaultdict

from django.db import migrations, models

from apps.stores.brands import brand_group_key, brand_group_name


def by_brand(apps, schema_editor):
    BrandLogo = apps.get_model("pop", "BrandLogo")
    Store = apps.get_model("stores", "Store")
    logos = {logo.identity: logo for logo in BrandLogo.objects.exclude(image="")}
    identities, names = defaultdict(set), defaultdict(Counter)
    for name, identity in Store.objects.filter(is_deleted=False).values_list("brand_name", "brand_identity"):
        key = brand_group_key(name)
        if not key:
            continue
        names[key][brand_group_name(name)] += 1
        if identity:
            identities[key].add(identity)
    chosen = {}
    for key, owned in identities.items():
        candidates = [logos[identity] for identity in sorted(owned) if identity in logos]
        if not candidates:
            continue
        counts = Counter(logo.digest or logo.image.name for logo in candidates)
        chosen[key] = max(candidates, key=lambda logo: (
            counts[logo.digest or logo.image.name], logo.manual, logo.updated_at.timestamp() if logo.updated_at else 0,
        ))
    BrandLogo.objects.all().delete()
    BrandLogo.objects.bulk_create([
        BrandLogo(
            identity=key, name=max(names[key], key=lambda name: (names[key][name], name)), image=logo.image.name,
            manual=logo.manual, display_scale=logo.display_scale, suspect=logo.suspect, digest=logo.digest,
            width_px=logo.width_px, height_px=logo.height_px, updated_at=logo.updated_at,
        )
        for key, logo in chosen.items()
    ])


class Migration(migrations.Migration):

    dependencies = [
        ("pop", "0011_retail_maintains_brand_logos"),
        ("stores", "0002_store_brand_identity"),
    ]

    operations = [
        migrations.AlterField(
            model_name="brandlogo", name="identity",
            field=models.CharField(max_length=200, primary_key=True, serialize=False, verbose_name="品牌 identity"),
        ),
        migrations.AddField(
            model_name="brandlogo", name="name",
            field=models.CharField(blank=True, max_length=200, verbose_name="品牌"),
        ),
        migrations.RunPython(by_brand),  # there is no way back to one logo per identity
        migrations.RenameField(model_name="brandlogo", old_name="identity", new_name="brand"),
        migrations.AlterField(
            model_name="brandlogo", name="brand",
            field=models.CharField(max_length=200, primary_key=True, serialize=False, verbose_name="品牌键"),
        ),
        migrations.AlterField(
            model_name="brandlogo", name="manual",
            field=models.BooleanField(default=False, verbose_name="手动上传"),
        ),
        migrations.RemoveField(model_name="brandlogo", name="source_url"),
        migrations.RemoveField(model_name="brandlogo", name="fetched_url"),
        migrations.RemoveField(model_name="brandlogo", name="error"),
        migrations.RemoveField(model_name="brandlogo", name="synced_at"),
        migrations.AlterModelOptions(
            name="brandlogo",
            options={"default_permissions": ("add", "change", "view"), "ordering": ["brand"],
                     "verbose_name": "品牌 Logo", "verbose_name_plural": "品牌 Logo"},
        ),
    ]
