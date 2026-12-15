import base64
import importlib
import json
from datetime import UTC, date, datetime
from decimal import Decimal
from unittest.mock import patch

from django.core.files.base import ContentFile
from django.test import override_settings
from django.contrib.contenttypes.models import ContentType

from api.tests.tests_attachment import MEMORY_STORAGES
from api.tests.tests_commissions import Base
from api.tests.tests_zapsign import FakeZapSign
from apps.attachments.models import Attachment
from apps.finance.models import Contact, SalePart, Transaction, TransactionStatus
from apps.finance.services import create_contact_service
from apps.integrations.models import ZapSignConfig
from apps.sales import services
from apps.sales.models import ContractSignature, Sale, SignatureStatus

PLANNED, REALIZED = TransactionStatus.PLANNED, TransactionStatus.REALIZED


class ReleaseDateTests(Base):
    """A commission is released when the contract is signed AND the down payment (or first installment) is paid."""

    def setUp(self):
        super().setUp()
        self.sale2 = Sale.objects.create(company=self.company, date=date(2026, 10, 1), amount=Decimal('1000'),
                                         contract_signed_at=datetime(2026, 10, 2, tzinfo=UTC))
        self.api('post', f'/sale/{self.sale2.pk}/commissions', {'salesperson_id': self.amanda.pk, 'kind': 'seller', 'percent': '10'})

    def part(self, day, part, status=REALIZED):
        tx = self.receive(self.sale2, day, status=status)
        Transaction.objects.filter(pk=tx.pk).update(sale_part=part)
        return tx

    def released(self):
        c = services.list_sale_commissions_service(user=self.admin, sale_id=self.sale2.pk).get()
        return c.first_payment

    def test_deposit_alone_never_releases(self):
        self.part(date(2026, 10, 5), SalePart.DEPOSIT)
        self.assertIsNone(self.released())

    def test_deposit_does_not_count_when_installments_exist(self):
        self.part(date(2026, 10, 5), SalePart.DEPOSIT)
        self.part(date(2026, 11, 5), SalePart.INSTALLMENT, PLANNED)
        self.assertIsNone(self.released())

    def test_split_down_payment_needs_every_part_paid(self):
        self.part(date(2026, 10, 5), SalePart.DOWN_PAYMENT)
        second = self.part(date(2026, 10, 25), SalePart.DOWN_PAYMENT, PLANNED)
        self.assertIsNone(self.released())
        Transaction.objects.filter(pk=second.pk).update(status=REALIZED)
        self.assertEqual(self.released(), date(2026, 10, 25))

    def test_other_kinds_release_on_the_first_part_paid(self):
        self.api('post', f'/sale/{self.sale2.pk}/commissions', {'salesperson_id': self.amanda.pk, 'kind': 'scheduling', 'fixed_amount': '50'})
        self.part(date(2026, 10, 3), SalePart.DEPOSIT)
        self.part(date(2026, 10, 5), SalePart.DOWN_PAYMENT)
        self.part(date(2026, 10, 25), SalePart.DOWN_PAYMENT, PLANNED)
        released = {c.kind: c.first_payment for c in services.list_sale_commissions_service(user=self.admin, sale_id=self.sale2.pk)}
        self.assertEqual(released, {'seller': None, 'scheduling': date(2026, 10, 5)})

    def test_other_kinds_wait_for_the_contract_and_ignore_deposits(self):
        self.api('post', f'/sale/{self.sale2.pk}/commissions', {'salesperson_id': self.amanda.pk, 'kind': 'crm', 'fixed_amount': '50'})
        self.part(date(2026, 10, 3), SalePart.DEPOSIT)
        crm = lambda: services.list_sale_commissions_service(user=self.admin, sale_id=self.sale2.pk).get(kind='crm').first_payment
        self.assertIsNone(crm())
        self.part(date(2026, 10, 8), SalePart.INSTALLMENT)
        Sale.objects.filter(pk=self.sale2.pk).update(contract_signed_at=None)
        self.assertIsNone(crm())

    def test_down_payment_paid_ignores_open_installments(self):
        self.part(date(2026, 10, 5), SalePart.DOWN_PAYMENT)
        self.part(date(2026, 11, 5), SalePart.INSTALLMENT, PLANNED)
        self.assertEqual(self.released(), date(2026, 10, 5))

    def test_without_down_payment_the_first_installment_releases(self):
        self.part(date(2026, 10, 8), SalePart.INSTALLMENT)
        self.assertEqual(self.released(), date(2026, 10, 8))

    def test_blank_part_counts_as_installment(self):
        self.part(date(2026, 10, 8), '')
        self.assertEqual(self.released(), date(2026, 10, 8))

    def test_later_installment_paid_before_the_first_does_not_release(self):
        self.part(date(2026, 10, 20), SalePart.INSTALLMENT, PLANNED)
        self.part(date(2026, 11, 20), SalePart.INSTALLMENT)
        self.assertIsNone(self.released())

    def test_unsigned_contract_blocks_release(self):
        self.part(date(2026, 10, 5), SalePart.DOWN_PAYMENT)
        Sale.objects.filter(pk=self.sale2.pk).update(contract_signed_at=None)
        self.assertIsNone(self.released())
        listed = self.api('get', '/commission?status=planned').json()
        self.assertEqual([c['sale_id'] for c in listed], [self.sale2.pk])

    def test_signature_after_payment_sets_the_release_date_and_due_month(self):
        self.part(date(2026, 10, 5), SalePart.DOWN_PAYMENT)
        Sale.objects.filter(pk=self.sale2.pk).update(contract_signed_at=datetime(2026, 11, 12, 15, 0, tzinfo=UTC))
        self.assertEqual(self.released(), date(2026, 11, 12))
        self.assertEqual([c['sale_id'] for c in self.api('get', '/commission?month=2026-12-01').json()], [self.sale2.pk])
        self.assertEqual([c['sale_id'] for c in self.api('get', '/commission?month=2026-11-01').json() if c['sale_id'] == self.sale2.pk], [])

    def test_paid_commission_keeps_its_old_release(self):
        self.part(date(2026, 10, 5), SalePart.DEPOSIT)
        c = services.list_sale_commissions_service(user=self.admin, sale_id=self.sale2.pk).get()
        pay = {'ids': [c.pk], 'date': '2026-11-10', 'subgroup_id': self.subgroup.pk}
        Sale.objects.filter(pk=self.sale2.pk).update(contract_signed_at=None)
        self.assertEqual(self.api('post', '/commission/pay', pay).status_code, 400)  # not released
        Transaction.objects.filter(sale=self.sale2).update(sale_part=SalePart.INSTALLMENT)
        Sale.objects.filter(pk=self.sale2.pk).update(contract_signed_at=datetime(2026, 10, 2, tzinfo=UTC))
        self.assertEqual(self.api('post', '/commission/pay', pay).status_code, 200)
        Transaction.objects.filter(sale=self.sale2).update(sale_part=SalePart.DEPOSIT)  # reclassified afterwards
        c = services.list_sale_commissions_service(user=self.admin, sale_id=self.sale2.pk).get()
        self.assertEqual(c.first_payment, date(2026, 10, 5))


class SalePartTests(Base):
    def test_backfill_mapping(self):
        migration = importlib.import_module('apps.finance.migrations.0031_commission_release')
        rows = {'Sinal': 'Sinal 10%', 'sinal2': 'sinal', 'Entrada': 'Entrada', 'entrada x': 'ENTRADA parte 2',
                'parcela': '3/10', 'blank': ''}
        txs = {k: self.receive(self.sale, date(2026, 10, 25)) for k in rows}
        for k, tx in txs.items():
            Transaction.objects.filter(pk=tx.pk).update(reference=rows[k], sale_part='')
        Transaction.objects.filter(pk=self.sale.receivables.exclude(pk__in=[t.pk for t in txs.values()]).first().pk).update(sale_part='')
        unlinked = self.receive(self.sale, date(2026, 10, 25))
        Transaction.objects.filter(pk=unlinked.pk).update(sale=None, reference='Entrada', sale_part='')
        migration.backfill_sale_part(Transaction)
        got = {k: Transaction.objects.get(pk=tx.pk).sale_part for k, tx in txs.items()}
        self.assertEqual(got, {'Sinal': 'deposit', 'sinal2': 'deposit', 'Entrada': 'down_payment',
                               'entrada x': 'down_payment', 'parcela': 'installment', 'blank': 'installment'})
        self.assertEqual(Transaction.objects.get(pk=unlinked.pk).sale_part, '')  # not a sale receivable

    def test_generated_receivables_get_their_part(self):
        sale = Sale.objects.create(company=self.company, date=date(2026, 10, 1), amount=Decimal('1000'))
        body = {'subgroup_id': self.revenue.pk, 'first_date': '2026-11-10', 'installments': 3,
                'down_payment': '100.00', 'down_payment_date': '2026-10-05'}
        r = self.api('post', f'/sale/{sale.pk}/receivables', body)
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual([(t['reference'], t['sale_part']) for t in r.json()][:1], [('Entrada', 'down_payment')])
        self.assertEqual([t['sale_part'] for t in r.json()], ['down_payment', 'installment', 'installment', 'installment'])

    def test_edit_part_of_a_sale_receivable(self):
        tx = self.sale.receivables.get()
        r = self.api('patch', f'/transaction/{tx.pk}', {'sale_part': 'deposit'})
        self.assertEqual((r.status_code, r.json()['sale_part']), (200, 'deposit'))
        loose = self.receive(self.sale, date(2026, 10, 25))
        Transaction.objects.filter(pk=loose.pk).update(sale=None)
        self.assertEqual(self.api('patch', f'/transaction/{loose.pk}', {'sale_part': 'deposit'}).status_code, 400)
        self.assertEqual(self.api('patch', f'/transaction/{tx.pk}', {'sale_part': None}).status_code, 422)

    def test_linking_sets_installment_and_unlinking_clears(self):
        loose = self.receive(self.sale, date(2026, 10, 25))
        Transaction.objects.filter(pk=loose.pk).update(sale=None, sale_part='')
        r = self.api('post', '/transaction/bulk-update', {'ids': [loose.pk], 'sale_id': self.sale.pk})
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(Transaction.objects.get(pk=loose.pk).sale_part, SalePart.INSTALLMENT)
        self.api('post', '/transaction/bulk-update', {'ids': [loose.pk], 'sale_id': None})
        self.assertEqual(Transaction.objects.get(pk=loose.pk).sale_part, '')


@override_settings(STORAGES=MEMORY_STORAGES)
class ContractSignatureTests(Base):
    def setUp(self):
        super().setUp()
        ZapSignConfig.objects.create(pk=1, api_token='t', webhook_token='s')
        self.contact = create_contact_service(name='Cliente', email='cli@test.com', phone='+55 (11) 91234-5678')
        Sale.objects.filter(pk=self.sale.pk).update(contact=self.contact, contract_signed_at=None)
        self.zapsign = FakeZapSign()
        patcher = patch('urllib.request.urlopen', self.zapsign)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.pdf = self.attach('contrato.pdf', b'%PDF-1.4 contract')

    def attach(self, name, content, sale=None):
        sale = sale or self.sale
        return Attachment.objects.create(
            content_type=ContentType.objects.get_for_model(Sale), object_id=sale.pk,
            file=ContentFile(content, name=name), name=name, size=len(content))

    def send(self, attachment=None):
        return self.api('post', f'/sale/{self.sale.pk}/contract/signature', {'attachment_id': (attachment or self.pdf).pk})

    def webhook(self, payload):
        return self.client.post('/api/webhooks/zapsign', data=json.dumps(payload), content_type='application/json',
                                headers={'X-Zapsign-Secret': 's'})

    def signed_at(self):
        return Sale.objects.get(pk=self.sale.pk).contract_signed_at

    def test_send_uploads_the_pdf_to_the_contact(self):
        r = self.send()
        self.assertEqual(r.status_code, 200, r.content)
        method, path, body = self.zapsign.calls[0]
        self.assertEqual((method, path, body['external_id']), ('POST', '/docs/', f'contract-{self.sale.pk}'))
        self.assertEqual(base64.b64decode(body['base64_pdf']), b'%PDF-1.4 contract')
        self.assertEqual(body['signers'], [{
            'name': 'Cliente', 'email': 'cli@test.com', 'lock_email': True, 'lock_name': True,
            'auth_mode': 'assinaturaTela', 'send_automatic_email': True, 'require_selfie_photo': False,  # the company's client options
            'send_automatic_whatsapp': False, 'qualification': 'Contratante', 'phone_country': '55', 'phone_number': '11912345678'}])
        sale = self.api('get', f'/sale/{self.sale.pk}').json()
        self.assertEqual(sale['contract_signature']['status'], 'pending')
        self.assertIsNone(sale['contract_signed_at'])

    def test_only_a_pdf_of_the_sale(self):
        image = self.attach('foto.png', b'png')
        other = Sale.objects.create(company=self.company, date=date(2026, 10, 1), amount=Decimal('10'))
        elsewhere = self.attach('outro.pdf', b'%PDF', sale=other)
        for attachment in (image, elsewhere):
            self.assertEqual(self.send(attachment).status_code, 400)
        self.assertEqual(self.zapsign.calls, [])

    def test_needs_a_contact_and_its_email(self):
        Sale.objects.filter(pk=self.sale.pk).update(contact=None)
        self.assertEqual(self.send().status_code, 400)
        Sale.objects.filter(pk=self.sale.pk).update(contact=self.contact)
        Contact.objects.filter(pk=self.contact.pk).update(email='')
        self.assertEqual(self.send().status_code, 400)
        self.assertEqual(self.zapsign.calls, [])

    def test_resend_replaces_the_pending_document(self):
        self.send()
        self.assertEqual(self.send().status_code, 200)
        self.assertEqual([c[:2] for c in self.zapsign.calls], [('POST', '/docs/'), ('DELETE', '/docs/doc1/'), ('POST', '/docs/')])
        self.assertEqual(ContractSignature.objects.get().doc_token, 'doc2')

    def test_webhook_signed_sets_the_contract_date(self):
        self.send()
        payload = {'event_type': 'doc_signed', 'token': 'doc1', 'status': 'signed',
                   'signers': [{'token': 'sig1', 'status': 'signed', 'signed_at': '2026-11-03T10:00:00-03:00'}]}
        self.assertEqual(self.webhook(payload).json()['status'], 'processed')
        sig = ContractSignature.objects.get()
        self.assertEqual(sig.status, SignatureStatus.SIGNED)
        self.assertEqual(self.signed_at(), sig.signed_at)
        self.assertEqual(self.signed_at().astimezone(UTC), datetime(2026, 11, 3, 13, 0, tzinfo=UTC))
        file = self.api('get', f'/sale/{self.sale.pk}/contract/signature/file')
        self.assertEqual((file.status_code, file.json()['url']), (200, 'https://files.zapsign.com.br/doc1.pdf'))

    def test_webhook_refused_leaves_the_sale_unsigned(self):
        self.send()
        self.webhook({'event_type': 'doc_refused', 'token': 'doc1'})
        self.assertEqual(ContractSignature.objects.get().status, SignatureStatus.REFUSED)
        self.assertIsNone(self.signed_at())

    def test_revoke_signed_unsigns_the_sale(self):
        self.send()
        self.webhook({'event_type': 'doc_signed', 'token': 'doc1', 'status': 'signed', 'signers': [
            {'token': 'sig1', 'status': 'signed', 'signed_at': '2026-11-03T10:00:00-03:00'}]})
        r = self.api('post', f'/sale/{self.sale.pk}/contract/signature/revoke')
        self.assertEqual((r.status_code, r.json()['status']), (200, 'revoked'))
        self.assertIsNone(self.signed_at())

    def test_revoke_pending_deletes_on_zapsign(self):
        self.send()
        self.assertEqual(self.api('post', f'/sale/{self.sale.pk}/contract/signature/revoke').status_code, 200)
        self.assertEqual([c[:2] for c in self.zapsign.calls], [('POST', '/docs/'), ('DELETE', '/docs/doc1/')])
        self.assertEqual(self.api('post', f'/sale/{self.sale.pk}/contract/signature/revoke').status_code, 400)

    def test_manual_set_and_clear(self):
        r = self.api('put', f'/sale/{self.sale.pk}/contract/signed', {'signed_on': '2026-11-03'})
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(self.signed_at().date(), date(2026, 11, 3))
        r = self.api('put', f'/sale/{self.sale.pk}/contract/signed', {'signed_on': None})
        self.assertEqual((r.status_code, r.json()['contract_signed_at']), (200, None))
        self.assertIsNone(self.signed_at())
