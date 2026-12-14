from datetime import date
from decimal import Decimal
from unittest.mock import patch

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from ninja_jwt.tokens import AccessToken

from apps.companies.models import Company
from apps.finance import selectors as finance_selectors
from apps.finance import services as finance
from apps.finance.models import Group, Invoice, Transaction, TransactionSeries, TransactionStatus
from apps.integrations.models import AsaasConfig
from apps.legal.models import CollectionCase
from apps.sales import services
from apps.sales.models import Commission, CommissionKind, Product, Sale, SaleEvent, SalesConfig, Salesperson
from apps.users.models import Role, User

D = Decimal
MEMORY_STORAGES = {
    'default': {'BACKEND': 'django.core.files.storage.InMemoryStorage'},
    'staticfiles': {'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage'},
}


def auth_for(user):
    return {'Authorization': f'Bearer {AccessToken.for_user(user)}'}  # type:ignore


class RedoAsaas:
    """Small Asaas stand-in for redo: old charges have a status; new ones get unique ids."""
    def __init__(self, paid=()):
        self.paid, self.calls, self.n = set(paid), [], 0

    def __call__(self, config, method, path, body=None, **query):
        self.calls.append((method, path, body, query))
        if method == 'GET':
            if path.startswith('/payments/'):
                payment_id = path.rsplit('/', 1)[-1]
                return {'id': payment_id, 'status': 'RECEIVED' if payment_id in self.paid else 'PENDING'}
            return {'data': []}
        if method == 'DELETE':
            return {'deleted': True}
        self.n += 1
        if path == '/customers':
            return {'id': 'cus_redo'}
        if path == '/payments':
            return {'id': f'pay_new_{self.n}', 'invoiceUrl': f'https://www.asaas.com/i/new_{self.n}'}
        return {}

    def made(self, method, path=None):
        return [call for call in self.calls if call[0] == method and (path is None or call[1] == path)]


class SalesBase(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser(email='admin@test.com', password='Str@ngPassw8rd2026')
        self.finance = User.objects.create_user(email='fin@test.com', password='Str@ngPassw8rd2026', role=Role.FINANCE)
        self.manager = User.objects.create_user(email='man@test.com', password='Str@ngPassw8rd2026', role=Role.MANAGER)
        self.legal = User.objects.create_user(email='leg@test.com', password='Str@ngPassw8rd2026', role=Role.LEGAL)
        self.company = Company.objects.create(name='A', cnpj='81585365000127')
        self.other_company = Company.objects.create(name='B', cnpj='11222333000181')
        for user in (self.finance, self.manager, self.legal):
            user.companies.add(self.company)
        self.client_contact = finance.create_contact_service(name='Elos Eletrotécnica')
        self.advisory = services.create_product_service(name='Assessoria')
        self.amanda = services.create_salesperson_service(name='Amanda')
        self.revenue = finance.create_subgroup_service(name='Mentorias', group=Group.OPERATING_REVENUE)

    def sale(self, company=None, amount='30000.00', day=date(2026, 1, 15), **extra):
        return services.create_sale_service(
            user=self.admin, company_id=(company or self.company).pk, date=day, amount=D(amount), **extra
        )

    def req(self, method, url, data=None, user=None):
        kwargs = {'headers': auth_for(user or self.finance)}
        if data is not None:
            kwargs.update(data=data, content_type='application/json')
        return getattr(self.client, method)(url, **kwargs)


class ProductAndSalespersonTests(SalesBase):
    def test_sale_effective_sdr_uses_explicit_then_single_scheduling_commission(self):
        sdr = services.create_salesperson_service(name='SDR')
        other = services.create_salesperson_service(name='Other SDR')
        sale = self.sale()
        Commission.objects.create(sale=sale, salesperson=sdr, kind=CommissionKind.SCHEDULING, fixed_amount=D('300'))
        before = self.req('get', f'/api/sale/{sale.pk}').json()
        self.assertEqual((before['effective_scheduler_id'], before['effective_scheduler_name']), (sdr.pk, 'SDR'))
        self.assertIsNone(before['scheduler_id'])
        Commission.objects.create(sale=sale, salesperson=other, kind=CommissionKind.SCHEDULING, fixed_amount=D('300'))
        self.assertIsNone(self.req('get', f'/api/sale/{sale.pk}').json()['effective_scheduler_id'])
        sale.scheduler = other
        sale.save(update_fields=['scheduler'])
        got = self.req('get', f'/api/sale/{sale.pk}').json()
        self.assertEqual((got['effective_scheduler_id'], got['effective_scheduler_name']), (other.pk, 'Other SDR'))
        self.assertEqual(Commission.objects.filter(sale=sale).count(), 2)

    def test_product_crud(self):
        created = self.req('post', '/api/product', {'name': '  Low   Ticket '})
        self.assertEqual(created.status_code, 201)
        self.assertEqual(created.json()['name'], 'Low Ticket')
        pid = created.json()['id']

        self.assertEqual(self.req('patch', f'/api/product/{pid}', {'active': False}).json()['active'], False)
        names = [p['name'] for p in self.req('get', '/api/product?active=true').json()]
        self.assertEqual(names, ['Assessoria'])
        self.assertEqual(self.req('delete', f'/api/product/{pid}').status_code, 204)

    def test_product_name_unique_case_insensitive(self):
        self.assertEqual(self.req('post', '/api/product', {'name': 'ASSESSORIA'}).status_code, 400)

    def test_product_in_use_cannot_be_deleted(self):
        self.sale(product_id=self.advisory.pk)

        self.assertEqual(self.req('delete', f'/api/product/{self.advisory.pk}').status_code, 400)
        self.assertTrue(Product.objects.filter(pk=self.advisory.pk).exists())

    def test_empty_name_returns_422(self):
        self.assertEqual(self.req('post', '/api/product', {'name': ''}).status_code, 422)

    def test_salesperson_crud_with_user_link(self):
        created = self.req('post', '/api/salesperson', {'name': 'Henrique', 'user_id': self.finance.pk, 'email': 'henrique@test.com'})
        self.assertEqual(created.status_code, 201)
        self.assertEqual(created.json()['user_id'], self.finance.pk)
        self.assertEqual(created.json()['email'], 'henrique@test.com')
        sid = created.json()['id']
        self.assertEqual(Salesperson.objects.get(pk=sid).email, 'henrique@test.com')

        unlinked = self.req('patch', f'/api/salesperson/{sid}', {'user_id': None, 'name': None, 'email': ''})
        self.assertEqual(unlinked.json()['user_id'], None)
        self.assertEqual(unlinked.json()['name'], 'Henrique')
        self.assertEqual(unlinked.json()['email'], '')

    def test_salesperson_invalid_email_returns_422(self):
        self.assertEqual(self.req('post', '/api/salesperson', {'name': 'Henrique', 'email': 'nope'}).status_code, 422)

    def test_salesperson_name_unique(self):
        self.assertEqual(self.req('post', '/api/salesperson', {'name': 'amanda'}).status_code, 400)

    def test_manager_can_view_but_not_create(self):
        self.assertEqual(self.req('get', '/api/product', user=self.manager).status_code, 200)
        self.assertEqual(self.req('post', '/api/product', {'name': 'X'}, user=self.manager).status_code, 403)


class SaleCrudTests(SalesBase):
    def body(self, **overrides):
        data = {
            'company_id': self.company.pk, 'date': '2024-09-03', 'amount': '9138.80',
            'contact_id': self.client_contact.pk, 'product_id': self.advisory.pk,
            'salesperson_id': self.amanda.pk, 'payment_method': ' BOLETO - ASAAS ',
            'payment_terms': '4 parcelas', 'installments_count': 4,
        }
        data.update(overrides)
        return data

    def test_create_sale(self):
        response = self.req('post', '/api/sale', self.body())

        self.assertEqual(response.status_code, 201, response.content)
        data = response.json()
        self.assertEqual(D(data['amount']), D('9138.80'))
        self.assertEqual(data['contact_name'], 'Elos Eletrotécnica')
        self.assertEqual(data['product_name'], 'Assessoria')
        self.assertEqual(data['salesperson_name'], 'Amanda')
        self.assertEqual(data['payment_method'], 'BOLETO - ASAAS')
        self.assertEqual(data['status'], 'active')
        self.assertEqual(D(data['received_amount']), D('0'))
        self.assertEqual(D(data['pending_amount']), D('9138.80'))

    def test_is_traffic_marks_sales_from_ads(self):
        organic, clicked, from_ad = self.sale(), self.sale(fbclid='IwAR1'), self.sale(ad_id='120212345678901234')

        flags = {s.pk: self.req('get', f'/api/sale/{s.pk}').json()['is_traffic'] for s in (organic, clicked, from_ad)}

        self.assertEqual(flags, {organic.pk: False, clicked.pk: True, from_ad.pk: True})

    def test_roles_create_their_commissions(self):
        config = SalesConfig.get()
        config.scheduling_amount = D('300')
        config.save()
        vergo = services.create_salesperson_service(name='Vergo')
        luciana = services.create_salesperson_service(name='Luciana')
        owner = services.create_salesperson_service(name='Henrique', earns_commission=False)
        r = self.req('post', '/api/sale', {'company_id': self.company.pk, 'date': '2026-11-09', 'amount': '30000',
                                           'salesperson_id': self.amanda.pk, 'scheduler_id': vergo.pk,
                                           'delivery_responsible_id': owner.pk})
        self.assertEqual(r.status_code, 201, r.content)
        sale_id = r.json()['id']
        got = lambda: sorted((c.salesperson.name, c.kind, c.percent, c.fixed_amount)  # noqa: E731
                             for c in Commission.objects.filter(sale_id=sale_id))
        # owner as advisor: none; advisor % not set: none
        self.assertEqual(got(), [('Amanda', 'seller', D('10.00'), None), ('Vergo', 'scheduling', None, D('300.00'))])
        self.req('patch', f'/api/sale/{sale_id}', {'scheduler_id': luciana.pk, 'salesperson_id': None})
        self.assertEqual(got(), [('Luciana', 'scheduling', None, D('300.00'))])

        # owner added by hand at 0%: allowed, and owes nothing so it stays out of the commissions to pay
        r = self.req('post', f'/api/sale/{sale_id}/commissions', {'salesperson_id': owner.pk, 'kind': 'seller', 'percent': '0'})
        self.assertEqual(r.status_code, 201, r.content)
        zero = r.json()['id']
        self.assertEqual(self.req('patch', f'/api/commission/{zero}', {'percent': '0'}).status_code, 200)
        listed = [c.pk for c in services.list_commissions_service(user=self.admin, status='planned')]
        self.assertNotIn(zero, listed)
        self.assertTrue(listed)

    def test_create_validation(self):
        cases = {
            'zero amount': (self.body(amount='0'), 422),
            'invalid status': (self.body(status='lost'), 422),
            'non existing product': (self.body(product_id=999999), 400),
            'non existing salesperson': (self.body(salesperson_id=999999), 400),
            'non existing contact': (self.body(contact_id=999999), 400),
            'not linked company': (self.body(company_id=self.other_company.pk), 404),
        }
        for name, (body, status) in cases.items():
            with self.subTest(case=name):
                self.assertEqual(self.req('post', '/api/sale', body).status_code, status)
        self.assertFalse(Sale.objects.exists())

    def test_list_filters_and_scope(self):
        a = self.sale(product_id=self.advisory.pk, salesperson_id=self.amanda.pk, contact_id=self.client_contact.pk)
        low = services.create_product_service(name='Low Ticket')
        b = self.sale(product_id=low.pk, day=date(2026, 3, 1), status='canceled')
        self.sale(company=self.other_company)

        def ids(query):
            response = self.req('get', f'/api/sale?{query}')
            self.assertEqual(response.status_code, 200, response.content)
            return [s['id'] for s in response.json()['items']]

        self.assertCountEqual(ids(''), [a.pk, b.pk])
        self.assertEqual(ids(f'product_id={self.advisory.pk}'), [a.pk])
        self.assertEqual(ids(f'salesperson_id={self.amanda.pk}'), [a.pk])
        self.assertEqual(ids('status=canceled'), [b.pk])
        self.assertEqual(ids('date_from=2026-02-01'), [b.pk])
        self.assertEqual(ids('search=elos'), [a.pk])
        self.assertEqual(ids('ordering=date'), [a.pk, b.pk])

    def test_search_by_id(self):
        sale = self.sale()
        self.sale()

        for query in (f'search={sale.pk}', f'search=%23{sale.pk}'):
            with self.subTest(query=query):
                response = self.req('get', f'/api/sale?{query}')
                self.assertEqual(response.status_code, 200, response.content)
                self.assertEqual([s['id'] for s in response.json()['items']], [sale.pk])

    def test_get_update_delete(self):
        sale = self.sale()

        self.assertEqual(self.req('get', f'/api/sale/{sale.pk}').status_code, 200)
        updated = self.req('patch', f'/api/sale/{sale.pk}', {'status': 'canceled', 'notes': ' desistiu '})
        self.assertEqual(updated.json()['status'], 'canceled')
        self.assertEqual(updated.json()['notes'], 'desistiu')
        self.assertEqual(self.req('patch', f'/api/sale/{sale.pk}', {'amount': None}).status_code, 422)
        self.assertEqual(self.req('delete', f'/api/sale/{sale.pk}').status_code, 204)

    def test_other_company_sale_returns_404(self):
        sale = self.sale(company=self.other_company)

        for method, data in (('get', None), ('patch', {'notes': 'x'}), ('delete', None)):
            with self.subTest(method=method):
                self.assertEqual(self.req(method, f'/api/sale/{sale.pk}', data).status_code, 404)

    def test_legal_can_view_but_not_change(self):
        sale = self.sale()

        self.assertEqual(self.req('get', f'/api/sale/{sale.pk}', user=self.legal).status_code, 200)
        self.assertEqual(self.req('patch', f'/api/sale/{sale.pk}', {'notes': 'x'}, user=self.legal).status_code, 403)

    def test_list_query_count_constant(self):
        for _ in range(5):
            self.sale(product_id=self.advisory.pk, salesperson_id=self.amanda.pk, contact_id=self.client_contact.pk)

        with self.assertNumQueries(5):  # user + count + page with totals + add-ons + scheduling commissions
            self.req('get', '/api/sale')

    def test_history_records_user(self):
        sale = services.create_sale_service(user=self.finance, company_id=self.company.pk,
                                            date=date(2026, 1, 1), amount=D('10'))
        services.update_sale_service(user=self.finance, sale_id=sale.pk, notes='x')

        events = SaleEvent.objects.filter(pgh_obj_id=sale.pk).order_by('pgh_id')
        self.assertEqual([e.pgh_label for e in events], ['insert', 'update'])
        self.assertEqual({e.pgh_context.metadata['user'] for e in events}, {self.finance.pk})


class ReceivablesTests(SalesBase):
    def generate(self, sale, user=None, **data):
        body = {'subgroup_id': self.revenue.pk, 'first_date': '2026-02-10', 'installments': 10}
        body.update(data)
        return self.req('post', f'/api/sale/{sale.pk}/receivables', body, user=user)

    def redo(self, sale, user=None, **data):
        body = {'subgroup_id': self.revenue.pk, 'first_date': '2027-06-10', 'installments': 2}
        body.update(data)
        return self.req('post', f'/api/sale/{sale.pk}/receivables/redo', body, user=user)

    def test_installments_only(self):
        sale = self.sale(contact_id=self.client_contact.pk)

        response = self.generate(sale)

        self.assertEqual(response.status_code, 201, response.content)
        items = response.json()
        self.assertEqual(len(items), 10)
        self.assertEqual({D(t['amount']) for t in items}, {D('3000.00')})
        self.assertEqual({t['type'] for t in items}, {'inflow'})
        self.assertEqual({t['status'] for t in items}, {'planned'})
        self.assertEqual(items[0]['date'], '2026-02-10')
        self.assertEqual(set(Transaction.objects.values_list('sale_id', flat=True)), {sale.pk})
        self.assertEqual(set(Transaction.objects.values_list('contact_id', flat=True)), {self.client_contact.pk})

    def test_down_payment_plus_installments(self):
        sale = self.sale(amount='12000.00')

        items = self.generate(sale, down_payment='1000.00', down_payment_date='2026-01-15', installments=11).json()

        self.assertEqual(len(items), 12)
        self.assertEqual((items[0]['date'], D(items[0]['amount']), items[0]['reference']),
                         ('2026-01-15', D('1000.00'), 'Entrada'))
        self.assertEqual(sum(D(t['amount']) for t in items), D('12000.00'))

    def test_single_installment(self):
        sale = self.sale(amount='500')

        items = self.generate(sale, installments=1).json()

        self.assertEqual([D(t['amount']) for t in items], [D('500')])

    def test_generates_only_what_is_left(self):
        sale = self.sale(amount='1000')
        self.generate(sale, installments=1, down_payment='0')
        Transaction.objects.update(amount=D('400'))  # partially scheduled

        items = self.generate(sale, installments=2).json()

        self.assertEqual([D(t['amount']) for t in items], [D('300'), D('300')])

    def test_validation(self):
        sale = self.sale(amount='1000')
        cases = {
            'down payment too big': ({'down_payment': '1000'}, 400),
            'non existing subgroup': ({'subgroup_id': 999999}, 400),
            'zero installments': ({'installments': 0}, 422),
            'negative down payment': ({'down_payment': '-1'}, 422),
        }
        for name, (data, status) in cases.items():
            with self.subTest(case=name):
                self.assertEqual(self.generate(sale, **data).status_code, status)
        self.assertFalse(Transaction.objects.exists())

    def test_fully_scheduled_returns_400(self):
        sale = self.sale(amount='1000')
        self.generate(sale)

        self.assertEqual(self.generate(sale).status_code, 400)

    def test_received_scheduled_and_pending_totals(self):
        sale = self.sale(amount='1000')
        self.generate(sale, installments=4)
        Transaction.objects.filter(series_index__in=[1, 2]).update(status=TransactionStatus.REALIZED)

        data = self.req('get', f'/api/sale/{sale.pk}').json()

        self.assertEqual(D(data['received_amount']), D('500'))
        self.assertEqual(D(data['scheduled_amount']), D('500'))
        self.assertEqual(D(data['pending_amount']), D('500'))

    def test_list_receivables(self):
        sale = self.sale(amount='1000')
        self.generate(sale, installments=2)

        response = self.req('get', f'/api/sale/{sale.pk}/receivables')

        self.assertEqual([D(t['amount']) for t in response.json()], [D('500'), D('500')])

    def test_delete_sale_takes_receivables_along(self):
        sale = self.sale()
        self.generate(sale, installments=3)
        Transaction.objects.filter(sale=sale).update(status='realized')  # paid ones go too

        self.assertEqual(self.req('delete', f'/api/sale/{sale.pk}').status_code, 204)

        self.assertFalse(Sale.objects.filter(pk=sale.pk).exists())
        self.assertFalse(Transaction.objects.exists())
        self.assertFalse(TransactionSeries.objects.exists())

    def test_permissions(self):
        sale = self.sale()

        self.assertEqual(self.generate(sale, user=self.manager).status_code, 403)
        self.assertEqual(self.req('get', f'/api/sale/{sale.pk}/receivables', user=self.legal).status_code, 403)
        self.assertFalse(Transaction.objects.exists())

    def test_redo_replaces_open_receivables_and_their_empty_series_and_invoices(self):
        sale = self.sale(amount='3000')
        self.generate(sale, installments=3)
        old = list(Transaction.objects.filter(sale=sale).order_by('series_index'))
        old_series_id = old[0].series_id
        pending = Invoice.objects.create(transaction=old[0], kind='service')
        Sale.objects.filter(pk=sale.pk).update(amount='6000')

        response = self.redo(sale, installments=4)

        self.assertEqual(response.status_code, 200, response.content)
        data = response.json()
        self.assertEqual(data['warnings'], [])
        self.assertEqual(len(data['receivables']), 4)
        self.assertEqual({D(tx['amount']) for tx in data['receivables']}, {D('1500')})
        self.assertFalse(Transaction.objects.filter(pk__in=[tx.pk for tx in old]).exists())
        self.assertFalse(Invoice.objects.filter(pk=pending.pk).exists())
        self.assertFalse(TransactionSeries.objects.filter(pk=old_series_id).exists())
        self.assertEqual(Transaction.objects.get(sale=sale, series_index=1).date.isoformat(), '2027-06-10')

    def test_redo_keeps_realized_receivables_and_schedules_only_the_remaining_amount(self):
        sale = self.sale(amount='5000')
        self.generate(sale, installments=5)
        old = list(Transaction.objects.filter(sale=sale).order_by('series_index'))
        realized_ids = [tx.pk for tx in old[:2]]
        Transaction.objects.filter(pk__in=realized_ids).update(status=TransactionStatus.REALIZED)
        old_series_id = old[0].series_id
        Sale.objects.filter(pk=sale.pk).update(amount='6000')

        response = self.redo(sale, installments=2)

        self.assertEqual(response.status_code, 200, response.content)
        realized = Transaction.objects.filter(pk__in=realized_ids).order_by('series_index')
        self.assertEqual([(tx.status, tx.amount, tx.series_id) for tx in realized],
                         [(TransactionStatus.REALIZED, D('1000'), old_series_id)] * 2)
        planned = Transaction.objects.filter(sale=sale, status=TransactionStatus.PLANNED)
        self.assertEqual([tx.amount for tx in planned.order_by('series_index')], [D('2000'), D('2000')])
        self.assertEqual(sum(tx.amount for tx in Transaction.objects.filter(sale=sale)), D('6000'))
        self.assertTrue(TransactionSeries.objects.filter(pk=old_series_id).exists())

    def test_redo_deletes_old_asaas_charges_and_creates_the_new_ones(self):
        customer = finance.create_contact_service(
            name='Cliente Asaas', kind='customer', document='12345678000190', email='cliente@x.com',
            postal_code='90000000', address_number='10', address_district='Centro',
        )
        sale = self.sale(amount='3000', contact_id=customer.pk, payment_method='BOLETO - ASAAS')
        self.generate(sale, installments=3)
        old = list(Transaction.objects.filter(sale=sale).order_by('series_index'))
        for index, tx in enumerate(old, 1):
            Transaction.objects.filter(pk=tx.pk).update(
                asaas_id=f'pay_old_{index}', asaas_url=f'https://www.asaas.com/i/old_{index}')
        AsaasConfig.objects.create(company=self.company, api_key='k', webhook_token='redo', sandbox=True)
        fake = RedoAsaas()

        with patch('apps.integrations.asaas.request', fake):
            response = self.redo(sale, installments=2, down_payment='300', down_payment_date='2027-05-01')

        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()['warnings'], [])
        self.assertEqual({call[1] for call in fake.made('DELETE')},
                         {f'/payments/pay_old_{index}' for index in range(1, 4)})
        self.assertEqual(len(fake.made('POST', '/payments')), 3)
        new = Transaction.objects.filter(sale=sale)
        self.assertEqual(new.count(), 3)
        self.assertTrue(all(tx.asaas_id.startswith('pay_new_') for tx in new))
        self.assertEqual({tx.amount for tx in new}, {D('300'), D('1350')})

    def test_redo_refuses_receivables_with_issued_or_issuing_invoices(self):
        sale = self.sale()
        self.generate(sale, installments=2)
        old_ids = list(Transaction.objects.filter(sale=sale).values_list('pk', flat=True))
        invoice = Invoice.objects.create(transaction_id=old_ids[0], kind='service')

        for field, value in (('done', True), ('bling_id', 'bl_1'), ('asaas_id', 'inv_1')):
            with self.subTest(field=field):
                values = {'done': False, 'issue_date': date(2026, 2, 10) if field == 'done' else None,
                          'bling_id': '', 'asaas_id': '', field: value}
                Invoice.objects.filter(pk=invoice.pk).update(**values)
                response = self.redo(sale)
                self.assertEqual(response.status_code, 400, response.content)
                self.assertIn('nota fiscal', response.json()['detail'][0])
                self.assertCountEqual(Transaction.objects.filter(sale=sale).values_list('pk', flat=True), old_ids)

    def test_redo_refuses_legal_receivables(self):
        sale = self.sale(contact_id=self.client_contact.pk)
        self.generate(sale, installments=2)
        old_ids = list(Transaction.objects.filter(sale=sale).values_list('pk', flat=True))
        case = CollectionCase.objects.create(company=self.company, contact=self.client_contact)

        for values in ({'collection_case': case, 'agreement_installment': False},
                       {'collection_case': None, 'agreement_installment': True}):
            with self.subTest(values=values):
                Transaction.objects.filter(pk=old_ids[0]).update(**values)
                response = self.redo(sale)
                self.assertEqual(response.status_code, 400, response.content)
                self.assertIn('jurídico', response.json()['detail'][0])
                self.assertCountEqual(Transaction.objects.filter(sale=sale).values_list('pk', flat=True), old_ids)

    def test_redo_refuses_a_late_receivable_in_a_dunning_card(self):
        from apps.dunning.models import Card, Stage

        sale = self.sale(contact_id=self.client_contact.pk)
        self.generate(sale, installments=2)
        first = Transaction.objects.filter(sale=sale).order_by('date').first()
        Card.objects.create(company=self.company, contact=self.client_contact, stage=Stage.objects.first(),
                            overdue_since=first.date)

        response = self.redo(sale)

        self.assertEqual(response.status_code, 400, response.content)
        self.assertIn('card de cobrança', response.json()['detail'][0])
        self.assertEqual(Transaction.objects.filter(sale=sale).count(), 2)

    def test_redo_refuses_a_charge_paid_on_asaas_without_deleting_anything(self):
        sale = self.sale(contact_id=self.client_contact.pk)
        self.generate(sale, installments=2)
        old = list(Transaction.objects.filter(sale=sale).order_by('series_index'))
        for index, tx in enumerate(old, 1):
            Transaction.objects.filter(pk=tx.pk).update(asaas_id=f'pay_old_{index}', asaas_url='https://old')
        AsaasConfig.objects.create(company=self.company, api_key='k', webhook_token='paid-redo')
        fake = RedoAsaas(paid={'pay_old_2'})

        with patch('apps.integrations.asaas.request', fake):
            response = self.redo(sale)

        self.assertEqual(response.status_code, 400, response.content)
        self.assertIn('Aguarde a baixa automática ou registre o pagamento', response.json()['detail'][0])
        self.assertEqual(fake.made('DELETE'), [])
        self.assertEqual(fake.made('POST', '/payments'), [])
        self.assertEqual(set(Transaction.objects.filter(sale=sale).values_list('asaas_id', flat=True)),
                         {'pay_old_1', 'pay_old_2'})

    def test_redo_rejects_a_second_down_payment_when_one_is_already_realized(self):
        sale = self.sale(amount='3000')
        self.generate(sale, installments=2, down_payment='500', down_payment_date='2026-01-15')
        Transaction.objects.filter(sale=sale, sale_part='down_payment').update(status=TransactionStatus.REALIZED)

        response = self.redo(sale, down_payment='100')

        self.assertEqual(response.status_code, 400, response.content)
        self.assertIn('entrada recebida', response.json()['detail'][0])
        self.assertEqual(Transaction.objects.filter(sale=sale).count(), 3)

    def test_redo_permissions_and_company_scope(self):
        sale = self.sale()
        self.generate(sale, installments=2)
        self.assertEqual(self.redo(sale, user=self.manager).status_code, 403)
        self.assertEqual(Transaction.objects.filter(sale=sale).count(), 2)

        other = self.sale(company=self.other_company)
        services.generate_receivables_service(
            user=self.admin, sale_id=other.pk, subgroup_id=self.revenue.pk,
            first_date=date(2026, 2, 10), installments=2,
        )
        self.assertEqual(self.redo(other).status_code, 404)
        self.assertEqual(Transaction.objects.filter(sale=other).count(), 2)


class SaleInvoicesTests(SalesBase):
    def setUp(self):
        super().setUp()
        self.target = self.sale(contact_id=self.client_contact.pk)
        self.other_sale = self.sale(contact_id=self.client_contact.pk)

    def receivable(self, sale, *, day=date(2026, 1, 10), reference='1/12', status=TransactionStatus.PLANNED,
                   kinds=('service',), sale_part='installment', company=None):
        tx = finance.create_transaction_service(
            user=self.admin, company_id=(company or self.company).pk, subgroup_id=self.revenue.pk,
            date=day, amount=D('1000'), type='inflow', status=status, contact_id=self.client_contact.pk,
            reference=reference, invoice_kinds=list(kinds),
        )
        Transaction.objects.filter(pk=tx.pk).update(sale=sale, sale_part=sale_part)
        tx.refresh_from_db()
        return tx

    def test_returns_only_the_sales_invoices_ordered_by_date_and_kind(self):
        early = self.receivable(self.target, reference='Entrada', sale_part='down_payment')
        late = self.receivable(self.target, day=date(2026, 2, 10), reference='2/12', kinds=('service', 'product'))
        self.receivable(self.other_sale, reference='Outra venda')

        response = self.req('get', f'/api/sale/{self.target.pk}/invoices')

        self.assertEqual(response.status_code, 200, response.content)
        items = response.json()
        self.assertEqual(
            [row['id'] for row in items],
            [early.invoices.get(kind='service').pk, late.invoices.get(kind='product').pk, late.invoices.get(kind='service').pk],
        )
        self.assertEqual(items[0]['transaction_reference'], 'Entrada')
        self.assertEqual(items[0]['sale_part'], 'down_payment')
        self.assertTrue(all(row['sale_id'] == self.target.pk for row in items))

    def test_company_scope(self):
        other = self.sale(company=self.other_company)

        self.assertEqual(self.req('get', f'/api/sale/{other.pk}/invoices').status_code, 404)

    def test_requires_transactions_view_permission(self):
        self.assertEqual(self.req('get', f'/api/sale/{self.target.pk}/invoices', user=self.manager).status_code, 403)

    def test_invoice_situation_and_transaction_fields(self):
        customer = finance.create_contact_service(
            name='Cliente', kind='customer', document='11222333000181', email='c@x.com',
            postal_code='90000000', address_number='10', address_district='Centro',
        )
        sale = self.sale(contact_id=customer.pk)
        tx = finance.create_transaction_service(
            user=self.admin, company_id=self.company.pk, subgroup_id=self.revenue.pk,
            date=date(2026, 3, 10), amount=D('250.50'), type='inflow', status=TransactionStatus.REALIZED,
            contact_id=customer.pk, reference='1/12', invoice_kinds=['product', 'service'],
        )
        Transaction.objects.filter(pk=tx.pk).update(sale=sale, sale_part='installment')
        product = tx.invoices.get(kind='product')
        product.error = 'Cliente sem inscrição estadual'
        product.save(update_fields=['error'])
        service = tx.invoices.get(kind='service')
        finance.update_invoice_service(
            user=self.admin, invoice_id=service.pk, done=True, file_waived=True,
            issue_date=date(2026, 3, 10), number='123',
        )

        response = self.req('get', f'/api/sale/{sale.pk}/invoices')
        self.assertEqual(response.status_code, 200, response.content)
        rows = {row['id']: row for row in response.json()}
        pending = rows[product.pk]
        self.assertEqual(pending['pending_reason'], 'missing_invoice')
        self.assertEqual(pending['error'], 'Cliente sem inscrição estadual')
        self.assertTrue(pending['needs_customer_fix'])
        self.assertFalse(pending['has_attachment'])
        self.assertEqual(pending['transaction_date'], '2026-03-10')
        self.assertEqual(D(pending['transaction_amount']), D('250.50'))
        self.assertEqual(pending['transaction_reference'], '1/12')
        self.assertEqual(pending['transaction_status'], 'realized')
        self.assertEqual(pending['sale_part'], 'installment')
        complete = rows[service.pk]
        self.assertEqual(complete['pending_reason'], 'done')
        self.assertTrue(complete['file_waived'])


class LinkReceivablesTests(SalesBase):
    def inflow(self, *, contact=None, company=None, amount='1000.00', type='inflow', day=date(2026, 2, 10), reference=''):
        return finance.create_transaction_service(
            user=self.admin, company_id=(company or self.company).pk, subgroup_id=self.revenue.pk,
            date=day, amount=D(amount), type=type, contact_id=(contact or self.client_contact).pk, reference=reference,
        )

    def link(self, sale, ids, user=None):
        return self.req('post', f'/api/sale/{sale.pk}/receivables/link', {'transaction_ids': ids}, user=user)

    def test_links_imported_inflows_as_installments(self):
        sale = self.sale(contact_id=self.client_contact.pk)
        first = self.inflow(amount='1000.00', day=date(2026, 2, 10), reference='1/3')
        second = self.inflow(amount='1000.00', day=date(2026, 3, 10), reference='2/3')

        response = self.link(sale, [second.pk, first.pk])

        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual([t['id'] for t in response.json()], [first.pk, second.pk])
        self.assertEqual(set(Transaction.objects.filter(sale=sale).values_list('sale_part', flat=True)), {'installment'})

    def test_candidates_list_only_unlinked_inflows_of_the_customer(self):
        sale = self.sale(contact_id=self.client_contact.pk)
        mine = self.inflow()
        self.inflow(company=self.other_company)  # other company
        self.inflow(contact=finance.create_contact_service(name='Outro'))  # other customer
        self.inflow(type='outflow')  # not a receivable
        linked = self.inflow()
        Transaction.objects.filter(pk=linked.pk).update(sale=sale)

        response = self.req('get', f'/api/sale/{sale.pk}/receivables/candidates')

        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual([t['id'] for t in response.json()], [mine.pk])

    def test_rejects_outflows_and_other_company_but_allows_other_customer_and_relinking(self):
        sale = self.sale(contact_id=self.client_contact.pk)
        outflow = self.inflow(type='outflow')
        other_company = self.inflow(company=self.other_company)
        for pk, status in ((outflow.pk, 400), (other_company.pk, 404)):
            with self.subTest(transaction=pk):
                self.assertEqual(self.link(sale, [pk]).status_code, status)
        self.assertFalse(Transaction.objects.filter(sale=sale).exists())

        other = self.inflow(contact=finance.create_contact_service(name='Outro'))
        taken = self.inflow()
        Transaction.objects.filter(pk=taken.pk).update(sale=self.sale())
        self.assertEqual(self.link(sale, [other.pk, taken.pk]).status_code, 200)
        self.assertEqual(Transaction.objects.filter(sale=sale, pk__in=[other.pk, taken.pk]).count(), 2)

    def test_link_keeps_amount_status_and_invoice_requirements(self):
        sale = self.sale(contact_id=self.client_contact.pk)
        tx = self.inflow(type='inflow')
        tx.status = TransactionStatus.REALIZED
        tx.save(update_fields=['status'])
        self.assertEqual(self.link(sale, [tx.pk]).status_code, 200)

        tx.refresh_from_db()
        self.assertEqual(tx.status, TransactionStatus.REALIZED)
        self.assertEqual(tx.amount, D('1000.00'))
        self.assertEqual(tx.invoices.count(), 0)  # linking never creates NF requirements

    def test_sale_without_customer_cannot_link(self):
        sale = self.sale()

        self.assertEqual(self.link(sale, [self.inflow().pk]).status_code, 400)
        self.assertEqual(self.req('get', f'/api/sale/{sale.pk}/receivables/candidates').json(), [])

    def test_permissions(self):
        sale = self.sale(contact_id=self.client_contact.pk)
        tx = self.inflow()

        self.assertEqual(self.link(sale, [tx.pk], user=self.manager).status_code, 403)
        self.assertEqual(self.req('get', f'/api/sale/{sale.pk}/receivables/candidates', user=self.legal).status_code, 403)
        self.assertIsNone(Transaction.objects.get(pk=tx.pk).sale_id)


class SalesReportTests(SalesBase):
    def test_sold_vs_received(self):
        jan = self.sale(amount='1000', day=date(2026, 1, 10))
        self.sale(amount='500', day=date(2026, 3, 5))
        self.sale(amount='9999', day=date(2026, 1, 10), company=self.other_company)
        finance.create_series_service(
            user=self.admin, kind='installment', count=2, first_date=date(2026, 1, 20), company_id=self.company.pk,
            subgroup_id=self.revenue.pk, type='inflow', total_amount=D('1000'),
        )
        Transaction.objects.update(sale=jan)
        Transaction.objects.filter(series_index=1).update(status=TransactionStatus.REALIZED)

        response = self.req('get', '/api/reports/sales?start=2026-01-01&end=2026-03-31')

        self.assertEqual(response.status_code, 200, response.content)
        data = response.json()
        periods = {p['period']: p for p in data['periods']}
        self.assertEqual(list(periods), ['2026-01-01', '2026-02-01', '2026-03-01'])
        self.assertEqual((D(periods['2026-01-01']['sold']), D(periods['2026-01-01']['received'])), (D('1000'), D('500')))
        self.assertEqual(periods['2026-01-01']['sales_count'], 1)
        self.assertEqual(D(periods['2026-02-01']['received']), D('0'))  # Feb installment still planned
        self.assertEqual(D(data['total_sold']), D('1500'))
        self.assertEqual(D(data['total_received']), D('500'))
        # contracts of the period with what each one collected; revenue of the companies (unlinked too)
        self.assertEqual([(c['contact_name'], D(c['amount']), D(c['collected'])) for c in data['contracts']],
                         [(None, D('1000'), D('500')), (None, D('500'), D('0'))])
        self.assertEqual(D(data['total_collected']), D('500'))
        finance.create_transaction_service(user=self.admin, company_id=self.company.pk, subgroup_id=self.revenue.pk,
                                           date=date(2026, 3, 1), amount=D('200'), type='inflow', status='realized')
        data = self.req('get', '/api/reports/sales?start=2026-01-01&end=2026-03-31').json()
        self.assertEqual((D(data['revenue_realized']), D(data['revenue_planned'])), (D('700'), D('500')))

    def test_report_filters_by_product(self):
        self.sale(amount='1000', product_id=self.advisory.pk)
        self.sale(amount='300')

        data = self.req('get', f'/api/reports/sales?start=2026-01-01&end=2026-01-31&product_id={self.advisory.pk}').json()

        self.assertEqual(D(data['total_sold']), D('1000'))

    def test_report_requires_sales_and_reports_view(self):
        self.assertEqual(self.req('get', '/api/reports/sales?start=2026-01-01&end=2026-01-31', user=self.legal).status_code, 403)
        self.assertEqual(self.req('get', '/api/reports/sales?start=2026-01-01&end=2026-01-31', user=self.manager).status_code, 200)

    def test_invalid_range_returns_400(self):
        self.assertEqual(self.req('get', '/api/reports/sales?start=2026-02-01&end=2026-01-01').status_code, 400)

    def test_dre_gross_sales_line(self):
        self.sale(amount='1000', day=date(2026, 1, 10))
        self.sale(amount='500', day=date(2026, 1, 20))
        self.sale(amount='9999', day=date(2026, 1, 10), company=self.other_company)
        self.sale(amount='7777', day=date(2025, 1, 10))

        result = finance_selectors.dre_selector(user=self.finance, year=2026)
        line = result['lines'][0]

        self.assertEqual((line['key'], line['kind'], line['label']), ('gross_sales', 'info', 'Faturamento Bruto'))
        self.assertEqual(line['months'][0], D('1500'))
        self.assertEqual(line['total'], D('1500'))
        self.assertEqual(line['percents'], [None] * 12)

    def test_dre_gross_sales_respects_company_filter(self):
        self.sale(amount='1000')
        self.sale(amount='9999', company=self.other_company)

        result = finance_selectors.dre_selector(user=self.admin, year=2026, company_id=[self.other_company.pk])

        self.assertEqual(result['lines'][0]['total'], D('9999'))


@override_settings(STORAGES=MEMORY_STORAGES)
class SaleContractAttachmentTests(SalesBase):
    def test_attach_signed_contract(self):
        sale = self.sale()

        response = self.client.post('/api/attachment', data={
            'target': 'sale', 'target_id': sale.pk,
            'file': SimpleUploadedFile('contrato.pdf', b'%PDF', content_type='application/pdf'),
        }, headers=auth_for(self.finance))

        self.assertEqual(response.status_code, 201, response.content)
        self.assertEqual(sale.attachments.count(), 1)
        listed = self.client.get(f'/api/attachment?target=sale&target_id={sale.pk}', headers=auth_for(self.legal))
        self.assertEqual(len(listed.json()), 1)

    def test_other_company_contract_returns_404(self):
        sale = self.sale(company=self.other_company)

        response = self.client.post('/api/attachment', data={
            'target': 'sale', 'target_id': sale.pk, 'file': SimpleUploadedFile('c.pdf', b'%PDF'),
        }, headers=auth_for(self.finance))

        self.assertEqual(response.status_code, 404)

    def test_salesperson_model_has_no_login_requirement(self):
        self.assertIsNone(Salesperson.objects.get(name='Amanda').user)
