import csv
import datetime as dt
import io
from decimal import Decimal

from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TestCase, TransactionTestCase
from django.test.utils import CaptureQueriesContext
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
        self.other = Salesperson.objects.create(name='Ana Teste')
        self.third = Salesperson.objects.create(name='Bruno Teste')

    def api(self, method, path, body=None, user=None):
        return getattr(self.client, method)(f'/api{path}', data=body, content_type='application/json',
                                            headers=auth_for(user) if user else self.auth)

    def create(self, **extra):
        response = self.api('post', '/assets', {'name': 'Item Teste', **extra})
        self.assertEqual(response.status_code, 201, response.content)
        return response.json()

    def test_crud_and_permissions(self):
        first = self.create(name='Cadeira Teste', category='Mobiliário', responsible_ids=[self.person.pk], value='1099.00')
        second = self.create(name='Mesa Teste')
        self.assertEqual((first['code'], second['code']), ('PAT 0001', 'PAT 0002'))
        self.assertEqual(first['responsibles'], [{'id': self.person.pk, 'name': 'Pessoa Fictícia'}])
        self.assertTrue(AssetEvent.objects.filter(pgh_obj_id=first['id'], pgh_label='insert').exists())

        response = self.api('put', f'/assets/{first["id"]}', {
            'name': 'Cadeira Editada', 'category': 'Mobiliário', 'value': '1200.50', 'status': 'inactive',
            'responsible_ids': [],
        })
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual((response.json()['code'], response.json()['name'], response.json()['responsibles']),
                         ('PAT 0001', 'Cadeira Editada', []))
        self.assertEqual(self.api('delete', f'/assets/{second["id"]}').status_code, 204)
        self.assertEqual(Asset.objects.count(), 1)

        accountant = User.objects.create_user(email='assets-accountant@test.com', password=PASSWORD, role=Role.ACCOUNTANT)
        manager = User.objects.create_user(email='assets-manager@test.com', password=PASSWORD, role=Role.MANAGER)
        self.assertEqual(self.api('get', '/assets', user=accountant).status_code, 403)
        self.assertEqual(self.api('get', '/assets', user=manager).status_code, 200)
        self.assertEqual(self.api('post', '/assets', {'name': 'Negado'}, user=manager).status_code, 403)

    def test_filters_and_facets(self):
        first = self.create(name='Cadeira Alfa', category='Mobiliário', model='Modelo Alfa', notes='Nota interna',
                            responsible_ids=[self.person.pk, self.other.pk], location='Sede')
        second = self.create(name='Notebook Beta', category='Informática', model='Equipamento Beta',
                             location='Filial', status='inactive')
        third = self.create(name='Mesa Gamma', category='Mobiliário', location='Sede', status='discarded')

        cases = [
            ('q=PAT 0002', [second]), ('q=notebook', [second]), ('q=equipamento', [second]), ('q=nota interna', [first]),
            ('category=Mobiliário', [first, third]), (f'responsible_id={self.person.pk}', [first]),
            (f'responsible_id={self.other.pk}', [first]), (f'responsible_id={self.third.pk}', []),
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

    def test_several_responsibles(self):
        asset = self.create(responsible_ids=[self.third.pk, self.other.pk, self.other.pk])
        self.assertEqual([person['name'] for person in asset['responsibles']], ['Ana Teste', 'Bruno Teste'])
        listed = self.api('get', '/assets').json()['items'][0]
        self.assertEqual(listed['responsibles'], asset['responsibles'])

        response = self.api('put', f'/assets/{asset["id"]}', {'name': 'Item Teste', 'responsible_ids': [self.person.pk]})
        self.assertEqual([person['id'] for person in response.json()['responsibles']], [self.person.pk])
        for method, path in (('post', '/assets'), ('put', f'/assets/{asset["id"]}')):
            response = self.api(method, path, {'name': 'Item Teste', 'responsible_ids': [self.person.pk, 999999]})
            self.assertEqual(response.status_code, 400, response.content)
        self.assertEqual(Asset.objects.count(), 1)
        self.assertEqual(list(Asset.objects.get().responsibles.all()), [self.person])

    def test_list_has_no_n_plus_one(self):
        self.create(responsible_ids=[self.person.pk, self.other.pk])
        with CaptureQueriesContext(connection) as one:
            self.api('get', '/assets')
        for _ in range(3):
            self.create(responsible_ids=[self.other.pk, self.third.pk])
        with CaptureQueriesContext(connection) as several:
            self.api('get', '/assets')
        self.assertEqual(len(one), len(several))

    def test_summary(self):
        self.assertEqual(self.api('get', '/assets/summary').json(), {'count': 0, 'total': '0'})
        self.create(value='1000.50', responsible_ids=[self.person.pk, self.other.pk], location='Sede')
        self.create(value='200.25', responsible_ids=[self.other.pk], location='Filial')
        self.create(value='10.00', location='Sede', status='inactive')
        cases = [('', 3, '1210.75'), ('location=Sede', 2, '1010.50'), (f'responsible_id={self.other.pk}', 2, '1200.75'),
                 (f'responsible_id={self.person.pk}', 1, '1000.50'), ('status=discarded', 0, '0')]
        for query, count, total in cases:
            with self.subTest(query=query):
                response = self.api('get', f'/assets/summary?{query}')
                self.assertEqual(response.status_code, 200, response.content)
                self.assertEqual((response.json()['count'], Decimal(response.json()['total'])), (count, Decimal(total)))
        accountant = User.objects.create_user(email='assets-accountant@test.com', password=PASSWORD, role=Role.ACCOUNTANT)
        self.assertEqual(self.api('get', '/assets/summary', user=accountant).status_code, 403)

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

    def test_import_several_responsibles(self):
        def upload(rows):
            response = self.client.post('/api/assets/import', {'file': csv_file(rows)}, headers=self.auth)
            self.assertEqual(response.status_code, 200, response.content)
            return response.json()

        def blank(code, item, responsible):
            return [code, item, '', '', '', '', responsible, '', '', '']

        result = upload([
            blank('PAT 0001', 'Item A', 'Ana Teste / Bruno Teste'),
            blank('PAT 0002', 'Item B', 'ana teste E Time X'),
            blank('PAT 0003', 'Item C', 'Ana Teste, Bruno Teste; Ana Teste'),
        ])
        self.assertEqual((result['created'], result['errors']), (3, []))
        self.assertEqual(result['warnings'], [{'row': 3, 'message': 'Responsável "Time X" não está na equipe'}])
        names = lambda code: sorted(Asset.objects.get(code=code).responsibles.values_list('name', flat=True))
        self.assertEqual(names('PAT 0001'), ['Ana Teste', 'Bruno Teste'])
        self.assertEqual(names('PAT 0002'), ['Ana Teste'])
        self.assertEqual(names('PAT 0003'), ['Ana Teste', 'Bruno Teste'])

        result = upload([blank('PAT 0001', 'Item A', 'Bruno Teste'), blank('PAT 0002', 'Item B', '')])
        self.assertEqual((result['created'], result['updated']), (0, 2))
        self.assertEqual(names('PAT 0001'), ['Bruno Teste'])
        self.assertEqual(names('PAT 0002'), [])


class ResponsiblesMigrationTests(TransactionTestCase):
    before = [('assets', '0001_initial'), ('sales', '0014_signature_revoked')]
    after = [('assets', '0004_remove_responsible'), ('sales', '0014_signature_revoked')]

    def migrate(self, targets):
        executor = MigrationExecutor(connection)
        executor.migrate(targets)
        return executor.loader.project_state(targets).apps

    def tearDown(self):
        MigrationExecutor(connection).migrate(MigrationExecutor(connection).loader.graph.leaf_nodes())

    def test_responsible_copied_forward_and_back(self):
        apps = self.migrate(self.before)
        person = apps.get_model('sales', 'Salesperson').objects.create(name='Ana Teste')
        Asset = apps.get_model('assets', 'Asset')
        with_person = Asset.objects.create(code='PAT 0001', name='Item A', responsible_id=person.pk)
        without = Asset.objects.create(code='PAT 0002', name='Item B')

        apps = self.migrate(self.after)
        Asset = apps.get_model('assets', 'Asset')
        self.assertEqual(list(Asset.objects.get(pk=with_person.pk).responsibles.values_list('pk', flat=True)), [person.pk])
        self.assertEqual(Asset.objects.get(pk=without.pk).responsibles.count(), 0)

        apps = self.migrate(self.before)
        Asset = apps.get_model('assets', 'Asset')
        self.assertEqual(Asset.objects.get(pk=with_person.pk).responsible_id, person.pk)
        self.assertIsNone(Asset.objects.get(pk=without.pk).responsible_id)
