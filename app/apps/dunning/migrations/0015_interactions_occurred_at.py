from django.db import migrations
from django.db.models import F


def backfill(apps, schema_editor):
    # existing notes happened when they were written
    apps.get_model('dunning', 'CardNote').objects.update(occurred_at=F('created_at'))


class Migration(migrations.Migration):
    dependencies = [('dunning', '0014_interactions')]

    operations = [migrations.RunPython(backfill, migrations.RunPython.noop)]
