from django.db import migrations


def forwards(apps, schema_editor):
    Asset = apps.get_model('assets', 'Asset')
    through = Asset.responsibles.through
    through.objects.bulk_create(
        [through(asset_id=asset_id, salesperson_id=person_id)
         for asset_id, person_id in Asset.objects.filter(responsible__isnull=False).values_list('id', 'responsible_id')],
        ignore_conflicts=True,
    )


def backwards(apps, schema_editor):
    Asset = apps.get_model('assets', 'Asset')
    through = Asset.responsibles.through
    first = {}
    for asset_id, person_id in through.objects.order_by('-id').values_list('asset_id', 'salesperson_id'):
        first[asset_id] = person_id
    for asset_id, person_id in first.items():
        Asset.objects.filter(pk=asset_id).update(responsible_id=person_id)


class Migration(migrations.Migration):

    dependencies = [
        ('assets', '0002_asset_responsibles'),
    ]

    operations = [
        migrations.RunPython(forwards, backwards),
    ]
