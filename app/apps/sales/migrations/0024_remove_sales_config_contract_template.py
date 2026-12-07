from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [('sales', '0023_seed_contract_templates')]

    operations = [migrations.RemoveField(model_name='salesconfig', name='contract_template')]
