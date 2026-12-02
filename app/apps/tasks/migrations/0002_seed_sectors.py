from django.db import migrations

SECTORS = ['Adm', 'Financeiro', 'Mkt', 'RH']


def seed(apps, schema_editor):
    Sector = apps.get_model('tasks', 'Sector')
    for order, name in enumerate(SECTORS):
        Sector.objects.get_or_create(name=name, defaults={'order': order})


def unseed(apps, schema_editor):
    apps.get_model('tasks', 'Sector').objects.filter(name__in=SECTORS, tasks__isnull=True).delete()


class Migration(migrations.Migration):

    dependencies = [('tasks', '0001_initial')]

    operations = [migrations.RunPython(seed, unseed)]
