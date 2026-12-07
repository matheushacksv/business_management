from django.db import migrations

# CONTRATADO paragraph of the contract (`**x**` = bold) and the city of the signature line, by CNPJ
CONTRACT_TEXT = {
    '41385850000132': (
        '**CONTRATADO: O HENRIQUECEDOR LTDA**, pessoa jurídica de direito privado, inscrita no CNPJ sob o n. '
        '41.385.850/0001-32, com sede na Rua Manoel Pizzolati, 244 Cond Itaguacu; apto 14, Bloco A4, Edifício Itaguaçu, '
        'endereço eletrônico ohenriquecedor@gmail.com, neste ato representada por seu sócio administrador '
        '**HENRIQUE DA SILVA GOULARTE,** brasileiro, solteiro, inscrito no CPF sob o n. 118.317.879-46, residente e '
        'domiciliado(a) na Rua Vitor Fermino Marques, s/nº, Campo Duna, Garopaba/SC, CEP: 88495-000.',
        'Florianópolis',
    ),
    '66891934000179': (
        '**CONTRATADO: ENRIQUECEDOR LTDA**, pessoa jurídica de direito privado, inscrita no CNPJ sob o n. '
        '66.891.934/0001-79, com sede na Rua Vitor Fermino Marques, 95, Campo Duna, Garopaba/SC, CEP 88495-000, '
        'endereço eletrônico ohenriquecedor@gmail.com, neste ato representada por seu sócio administrador '
        '**HENRIQUE DA SILVA GOULARTE,** brasileiro, solteiro, inscrito no CPF sob o n. 118.317.879-46, residente e '
        'domiciliado(a) na Rua Vitor Fermino Marques, s/nº, Campo Duna, Garopaba/SC, CEP: 88495-000.',
        'Garopaba',
    ),
}


def seed_contract_text(Company) -> int:
    """Fills the contract text of the companies found by CNPJ; the others are left alone."""
    return sum(Company.objects.filter(cnpj=cnpj).update(contract_qualification=text, contract_city=city)
               for cnpj, (text, city) in CONTRACT_TEXT.items())


def seed(apps, schema_editor):
    seed_contract_text(apps.get_model('companies', 'Company'))


class Migration(migrations.Migration):

    dependencies = [('companies', '0006_contract_text')]

    operations = [migrations.RunPython(seed, migrations.RunPython.noop)]
