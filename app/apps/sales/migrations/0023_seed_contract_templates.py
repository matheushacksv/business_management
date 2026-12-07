import re

from django.db import migrations

CTA = '<p>{{assinatura_contratada}}</p>\n<p>{{assinatura_contratante}}</p>\n<p>{{assinatura_testemunhas}}</p>\n'
BLOCK_KEYS = ('entregaveis', 'adicionais', 'apostilas')


def convert_master(html: str) -> str:
    """The first master (a full page with its own styles, footer and fixed signature lines) as editor-compatible body
    HTML: page, footer and signature lines now come from the print stylesheet and the {{assinatura_*}} keys."""
    body = re.search(r'<body[^>]*>(.*)</body>', html, re.S)
    html = body[1] if body else html
    html = re.sub(r'<style.*?</style>', '', html, flags=re.S)
    html = re.sub(r'<div class="foot">.*?</p>\s*</div>', '', html, flags=re.S)
    html = re.sub(r'<div class="sign">\s*<div class="rule"></div>.*?</div>', '', html, flags=re.S)
    html = re.sub(r'<span class="n">(.*?)</span>', r'\1', html, flags=re.S)
    html = re.sub(r'\s+class="[^"]*"', '', html)
    for key in BLOCK_KEYS:  # a block value cannot sit loose between paragraphs of the editor
        html = re.sub(r'^\s*\{\{%s\}\}\s*$' % key, '<p>{{%s}}</p>' % key, html, flags=re.M)
    html = html.strip() + '\n'
    return html if 'assinatura_' in html else html + CTA


def seed_templates(master: str, Company, Template, SaleContract) -> None:
    """One default template per company from the stored master (it may have been edited), and the saved drafts in
    the new format, linked to their company's template."""
    defaults = {}
    if master.strip():
        converted = convert_master(master)
        for company in Company.objects.all():
            defaults[company.pk] = Template.objects.create(
                company=company, name='Contrato padrão', is_default=True, html=converted)
    for contract in SaleContract.objects.select_related('sale'):
        if '<style' in contract.html or 'class="foot"' in contract.html:
            contract.html = convert_master(contract.html)
        contract.template = defaults.get(contract.sale.company_id)
        contract.save(update_fields=['html', 'template'])


def seed(apps, schema_editor):
    master = apps.get_model('sales', 'SalesConfig').objects.filter(pk=1).values_list('contract_template', flat=True).first()
    seed_templates(master or '', apps.get_model('companies', 'Company'), apps.get_model('sales', 'ContractTemplate'),
                   apps.get_model('sales', 'SaleContract'))


class Migration(migrations.Migration):

    dependencies = [('sales', '0022_contract_templates')]

    operations = [migrations.RunPython(seed, migrations.RunPython.noop)]
