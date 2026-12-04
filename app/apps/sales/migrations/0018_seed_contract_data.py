import csv
from pathlib import Path

from django.db import migrations

DATA = Path(__file__).resolve().parent.parent / 'data'


def load_plan_texts(Plan, path: Path = DATA / 'plans.csv') -> int:
    """Deliverables and handouts of the plans found by name (exact match); names not found are skipped."""
    count = 0
    with open(path, encoding='utf-8', newline='') as f:
        for row in csv.DictReader(f):
            count += Plan.objects.filter(name=row['nome_plano']).update(
                deliverables=row['entregaveis'].strip(), handouts=row['apostilas'].strip())
    return count


def seed(apps, schema_editor):
    load_plan_texts(apps.get_model('sales', 'Plan'))
    config, _ = apps.get_model('sales', 'SalesConfig').objects.get_or_create(pk=1)
    config.contract_template = (DATA / 'contract_master.html').read_text(encoding='utf-8')
    config.save(update_fields=['contract_template'])


class Migration(migrations.Migration):

    dependencies = [('sales', '0017_sale_contract')]

    operations = [migrations.RunPython(seed, migrations.RunPython.noop)]
