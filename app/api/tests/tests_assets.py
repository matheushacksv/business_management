import csv
import datetime as dt
import io
from decimal import Decimal

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from openpyxl import Workbook

from api.tests.tests_attachment import auth_for
from apps.assets.models import Asset, AssetEvent
from apps.sales.models import Salesperson
from apps.users.models import Role, User

PASSWORD = 'Str@ngPassw8rd2026'
HEADER = ['Código', 'Item', 'Categoria', 'Marca/Modelo', 'Data de Compra', 'Valor (R$)', 'Responsável', 'Localização', 'Status', 'Observações']


def csv_file(rows):
    output = io.StringIO()
    writer = csv.writer(output, lineterminator='\n')
    writer.writerow(HEADER)
    writer.writerows(rows)
    return SimpleUploadedFile('patrimonio.csv', ('\ufeff' + output.getvalue()).encode('utf-8'), content_type='text/csv')


class AssetTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser(email='assets-admin@test.com', password=PASSWORD)
        self.auth = auth_for(self.admin)
        self.person = Salesperson.objects.create(name='Pessoa Fictícia')

    def api(self, method, path, body=None, user=None):
        return getattr(self.client, method)(f'/api{path}', data=body, content_type='application/json',
                                            headers=auth_for(user) if user else self.auth)

    def create(self, **extra):
        response = self.api('post', '/assets', {'name': 'Item Teste', **extra})
        self.assertEqual(response.status_code, 201, response.content)
        return response.json()

    def test_crud_and_permissions(self):
        first = self.create(name='Cadeira Teste', category='Mobiliário', responsible_id=self.person.pk, value='1099.00')
        second = self.create(name='Mesa Teste')
        self.assertEqual((first['code'], second['code']), ('PAT 0001', 'PAT 0002'))
        self.assertEqual(first['responsible_name'], 'Pessoa Fictícia')
        self.assertTrue(AssetEvent.objects.filter(pgh_obj_id=first['id'], pgh_label='insert').exists())

        response = self.api('put', f'/assets/{first["id"]}', {
            'name': 'Cadeira Editada', 'category': 'Mobiliário', 'value': '1200.50', 'status': 'inactive',
            'responsible_id': None,
        })
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual((response.json()['code'], response.json()['name'], response.json()['responsible_id']),
                         ('PAT 0001', 'Cadeira Editada', None))
        self.assertEqual(self.api('delete', f'/assets/{second["id"]}').status_code, 204)
        self.assertEqual(Asset.objects.count(), 1)

        accountant = User.objects.create_user(email='assets-accountant@test.com', password=PASSWORD, role=Role.ACCOUNTANT)
        manager = User.objects.create_user(email='assets-manager@test.com', password=PASSWORD, role=Role.MANAGER)
        self.assertEqual(self.api('get', '/assets', user=accountant).status_code, 403)
        self.assertEqual(self.api('get', '/assets', user=manager).status_code, 200)
        self.assertEqual(self.api('post', '/assets', {'name': 'Negado'}, user=manager).status_code, 403)

    def test_filters_and_facets(self):
        first = self.create(name='Cadeira Alfa', category='Mobiliário', model='Modelo Alfa', notes='Nota interna',
                            responsible_id=self.person.pk, location='Sede')
        second = self.create(name='Notebook Beta', category='Informática', model='Equipamento Beta',
                             location='Filial', status='inactive')
        third = self.create(name='Mesa Gamma', category='Mobiliário', location='Sede', status='discarded')

        cases = [
            ('q=PAT 0002', [second]), ('q=notebook', [second]), ('q=equipamento', [second]), ('q=nota interna', [first]),
            ('category=Mobiliário', [first, third]), (f'responsible_id={self.person.pk}', [first]),
            ('location=Sede', [first, third]), ('status=discarded', [third]),
        ]
        for query, expected in cases:
            with self.subTest(query=query):
                response = self.api('get', f'/assets?{query}')
                self.assertEqual(response.status_code, 200, response.content)
                self.assertEqual(response.json()['count'], len(expected))
                self.assertEqual([row['id'] for row in response.json()['items']], [row['id'] for row in expected])

        facets = self.api('get', '/assets/facets').json()
        self.assertEqual(facets, {'categories': ['Informática', 'Mobiliário'], 'locations': ['Filial', 'Sede']})

    def import_rows(self):
        return [
            ['PAT 0001', 'Cadeira Teste', 'Mobiliário', 'Modelo X', '---', 'R$ 1.099,00', self.person.name, 'Marketing ', 'Ativo', ''],
            ['PAT 0085', 'Ar Teste', 'Infraestrutura', 'Modelo Frio', '2026-01-02', '2500.00', '', 'Sede', 'Inativo', ''],
            ['pat 5', 'Notebook Teste', 'Informática', 'Modelo Portátil', '03/01/2026', '1099.00', 'Time X', 'Sede', 'DESCARTADO', ''],
            ['', 'Monitor Teste', 'Informática', 'Modelo Tela', '', '899,00', '', 'Marketing', 'Ativo', ''],
            ['PAT 0002', '', 'Mobiliário', '', '', '', '', '', '', ''],
            ['PAT 0001', 'Cadeira Repetida', '', '', '', '', '', '', '', ''],
            ['PAT 0007', 'Projetor Teste', 'Informática', '', 'data errada', 'valor errado', '', '', 'Em uso', ''],
            ['---', '--', '-', '', '', '', '', '', '', ''],
        ]

    def test_csv_import_and_reimport(self):
        response = self.client.post('/api/assets/import', {'file': csv_file(self.import_rows())}, headers=self.auth)
        self.assertEqual(response.status_code, 200, response.content)
        result = response.json()
        self.assertEqual((result['created'], result['updated']), (5, 0))
        self.assertEqual([(error['row'], error['message']) for error in result['errors']],
                         [(6, 'Informe o Item'), (7, 'Código repetido na planilha')])
        self.assertIn({'row': 4, 'message': 'Responsável "Time X" não está na equipe'}, result['warnings'])
        self.assertEqual(Asset.objects.count(), 5)
        self.assertEqual(Asset.objects.get(name='Monitor Teste').code, 'PAT 0086')
        self.assertEqual(Asset.objects.get(name='Notebook Teste').code, 'PAT 0005')
        self.assertEqual(Asset.objects.get(name='Notebook Teste').status, 'discarded')
        self.assertEqual(Asset.objects.get(name='Cadeira Teste').location, 'Marketing')
        self.assertEqual(Asset.objects.get(name='Cadeira Teste').value, Decimal('1099.00'))
        projector = Asset.objects.get(name='Projetor Teste')
        self.assertEqual((projector.purchase_date, projector.value, projector.status), (None, Decimal('0'), 'active'))
        self.assertEqual({warning['row'] for warning in result['warnings']}, {4, 8})
        event = AssetEvent.objects.filter(pgh_obj_id=projector.pk, pgh_label='insert').first()
        self.assertEqual(event.pgh_context.metadata['source'], 'assets_import')

        again = self.client.post('/api/assets/import', {'file': csv_file(self.import_rows())}, headers=self.auth)
        self.assertEqual(again.status_code, 200, again.content)
        # coded rows are updated; a row without code is always a new item (a name is not an identity)
        self.assertEqual((again.json()['created'], again.json()['updated']), (1, 4))
        self.assertEqual(Asset.objects.filter(name='Monitor Teste').count(), 2)

    def test_xlsx_import_with_real_date_and_number(self):
        workbook = Workbook()
        sheet = workbook.active
        sheet.append(['Código', 'Item', 'Modelo', 'Data de Compra', 'Valor'])
        sheet.append(['PAT 0010', 'Mesa Teste', 'Marca X', dt.datetime(2026, 2, 3), 2499.9])
        workbook.create_sheet('Ignorada').append(['Item'])
        buffer = io.BytesIO()
        workbook.save(buffer)

        def upload():
            file = SimpleUploadedFile('patrimonio.xlsx', buffer.getvalue())
            return self.client.post('/api/assets/import', {'file': file}, headers=self.auth)

        response = upload()
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual((response.json()['created'], response.json()['updated']), (1, 0))
        asset = Asset.objects.get()
        self.assertEqual((asset.code, asset.purchase_date, asset.value),
                         ('PAT 0010', dt.date(2026, 2, 3), Decimal('2499.90')))
        self.assertEqual((upload().json()['created'], upload().json()['updated']), (0, 1))
        self.assertEqual(Asset.objects.count(), 1)

    def test_import_requires_item_column(self):
        file = SimpleUploadedFile('patrimonio.csv', 'Código,Categoria\nPAT 0001,Mobiliário\n'.encode('utf-8'))
        response = self.client.post('/api/assets/import', {'file': file}, headers=self.auth)
        self.assertEqual(response.status_code, 400)
        self.assertFalse(Asset.objects.exists())
