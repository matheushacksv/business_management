import re

from django.db import migrations

KEYS = {'assinatura_contratada': 'assinatura_contratado', 'cnpj_contratada': 'cnpj_contratado',
        'contratada_nome': 'contratado_nome', 'contratada': 'contratado'}
TEXT = [  # clause 13.7 of the original docx, the only feminine "CONTRATADA" left
    (r'distinto da (<(?:b|strong)>)?CONTRATADA', r'distinto do \1CONTRATADO'),
    (r'A (<(?:b|strong)>)?CONTRATADA(</(?:b|strong)>)? atuará, quando aplicável, apenas como intermediadora ou facilitadora',
     r'O \1CONTRATADO\2 atuará, quando aplicável, apenas como intermediador ou facilitador'),
    (r'CONTRATADA', 'CONTRATADO'),
]


def rename(html: str) -> str:
    html = re.sub(r'\{\{(\w+)\}\}', lambda m: '{{%s}}' % KEYS.get(m[1], m[1]), html)
    for pattern, repl in TEXT:
        html = re.sub(pattern, repl, html)
    return html


def forwards(apps, schema_editor):
    for model in ('ContractTemplate', 'SaleContract'):
        for obj in apps.get_model('sales', model).objects.all():
            html = rename(obj.html)
            if html != obj.html:
                obj.html = html
                obj.save(update_fields=['html'])


class Migration(migrations.Migration):

    dependencies = [('sales', '0024_remove_sales_config_contract_template')]

    operations = [migrations.RunPython(forwards, migrations.RunPython.noop)]
