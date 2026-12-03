from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('assets', '0001_initial'),
        ('sales', '0014_signature_revoked'),
    ]

    operations = [
        migrations.AddField(
            model_name='asset',
            name='responsibles',
            field=models.ManyToManyField(blank=True, related_name='assets_tmp', to='sales.salesperson'),
        ),
    ]
