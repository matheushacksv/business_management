import base64
import importlib
import io
import json
import re
import tempfile
import urllib.error
import zipfile
from datetime import date
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from django.contrib.contenttypes.models import ContentType
from django.core.files.base import ContentFile
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.utils import timezone

from api.tests.tests_attachment import MEMORY_STORAGES
from api.tests.tests_commissions import Base, auth_for
from api.tests.tests_zapsign import FakeZapSign, Response
from apps.attachments.models import Attachment
from apps.companies.models import Company, ContractSigner, SignerRole
from apps.finance.models import Contact, ContactKind, ContactPartner, SalePart, Transaction, TransactionStatus, TransactionType
from apps.integrations.models import ZapSignConfig
from apps.sales.contract import KEYS, SIGNATURE_BLOCKS, PLACEHOLDERS, clean_html, contract_pdf, generate_contract_service, render_contract, signers_of
from apps.sales.models import ContractSignature, ContractTemplate, Plan, Sale, SaleContract, SignatureStatus
from apps.users.models import Role, User

PLANNED, REALIZED = TransactionStatus.PLANNED, TransactionStatus.REALIZED
DATA = Path(__file__).resolve().parents[2] / 'apps' / 'sales' / 'data'
SEED = importlib.import_module('apps.sales.migrations.0019_seed_contract_data')
TEMPLATE_SEED = importlib.import_module('apps.sales.migrations.0023_seed_contract_templates')
OLD_MASTER = (DATA / 'contract_master.html').read_text(encoding='utf-8')  # the first master, as migration 0019 loaded it
RENAME = importlib.import_module('apps.sales.migrations.0025_contratado')
MASTER = RENAME.rename(TEMPLATE_SEED.convert_master(OLD_MASTER))
COMPANY_SEED = importlib.import_module('apps.companies.migrations.0007_seed_contract_text')


def AUTO(key, text):
    return f'<span data-type="auto" data-id="{key}">{text}</span>'


class ContractBase(Base):
    """A sale of R$ 12.000,00 of a company customer with one partner, plan, and the master loaded."""

    def setUp(self):
        super().setUp()
        Company.objects.filter(pk=self.company.pk).update(
            contract_qualification='**CONTRATADO: A LTDA**, pessoa jurídica, inscrita no CNPJ sob o n. 81.585.365/0001-27.',
            contract_city='Garopaba')
        self.template = ContractTemplate.objects.create(company=self.company, name='Padrão', is_default=True, html=MASTER)
        self.plan = Plan.objects.create(name='Starter', deliverables='01 reunião\n\n02 assessorias', handouts='Apostila A\nApostila B')
        self.contact = Contact.objects.create(
            name='Fulano', company_name='Cliente Ltda', kind=ContactKind.CUSTOMER, document='11222333000181',
            email='cli@test.com', phone='+55 (11) 91234-5678', postal_code='88495000', address_number='95',
            address_district='Campo Duna', address_street='Rua das Flores', address_city='Garopaba', address_state='SC')
        self.partner = ContactPartner.objects.create(
            contact=self.contact, name='Maria Souza', cpf='12345678909', nationality='brasileira',
            marital_status='casada', address='Rua A, 1, Centro, Garopaba/SC', email='maria@test.com')
        self.sale2 = Sale.objects.create(company=self.company, contact=self.contact, plan=self.plan,
                                         date=date(2026, 11, 3), amount=Decimal('12000'), contract_extras='Bônus 1\nBônus 2')

    def tx(self, amount, day, part=SalePart.INSTALLMENT, status=PLANNED):
        return Transaction.objects.create(
            company=self.company, subgroup=self.revenue, date=day, amount=Decimal(amount), type=TransactionType.INFLOW,
            status=status, sale=self.sale2, sale_part=part)

    def installments(self, count=3, amount='1000', first=date(2026, 12, 10), **kw):
        return [self.tx(amount, date(first.year + (first.month + i - 1) // 12, (first.month + i - 1) % 12 + 1, first.day), **kw)
                for i in range(count)]

    def method(self, name):
        Sale.objects.filter(pk=self.sale2.pk).update(payment_method=name)
        self.sale2.refresh_from_db()

    def generate(self):
        return generate_contract_service(user=self.admin, sale_id=self.sale2.pk)


class GenerationTests(ContractBase):
    def test_company_with_one_partner(self):
        self.installments(12, '1000')
        self.method('ASAAS')
        html = self.generate().html
        self.assertEqual(set(re.findall(r'\{\{(\w+)\}\}', html)), set(SIGNATURE_BLOCKS))  # all filled but the signatures
        self.assertIn('<span data-type="auto" data-id="texto"><b>Cliente Ltda</b>, pessoa jurídica de direito privado inscrita no CNPJ sob o n. '
                      '11.222.333/0001-81, com sede na Rua das Flores, 95, Campo Duna, Garopaba/SC, CEP 88495-000, '
                      'e endereço eletrônico: cli@test.com, neste ato representada por <b>MARIA SOUZA</b>, brasileira, '
                      'casada, residente em Rua A, 1, Centro, Garopaba/SC, inscrito no CPF sob o n. 123.456.789-09.</span>', html)
        self.assertIn('<b>CONTRATADO: A LTDA</b>, pessoa jurídica', html)
        self.assertIn('<p>'+AUTO('plano', 'Starter')+'</p>', html)
        self.assertIn('<ul><li>'+AUTO('entregaveis', '01 reunião')+'</li><li>'+AUTO('entregaveis', '02 assessorias')+'</li></ul>', html)  # blank lines dropped
        self.assertIn('<ul><li>'+AUTO('apostilas', 'Apostila A')+'</li><li>'+AUTO('apostilas', 'Apostila B')+'</li></ul>', html)
        self.assertIn('<ul><li>'+AUTO('adicionais', 'Bônus 1')+'</li><li>'+AUTO('adicionais', 'Bônus 2')+'</li></ul>', html)
        self.assertEqual(html.count(AUTO('metade', '6.000,00')), 2)  # half of the sale, twice
        self.assertIn(AUTO('cidade', 'Garopaba') + ', ', html)
        self.assertIn('{{assinatura_contratante}}', html)  # filled when the PDF is rendered

    def test_markers_survive_saving_and_empty_values_have_none(self):
        self.installments(1, '12000', status=REALIZED)
        Sale.objects.filter(pk=self.sale2.pk).update(contract_extras='')
        html = self.generate().html
        for key in ('texto', 'plano', 'entregaveis', 'forma_de_pagamento', 'data_extenso'):
            self.assertIn(f'data-type="auto" data-id="{key}"', html)
        self.assertIn('data-id="apostilas"', html)
        self.assertNotIn('data-id="adicionais"', html)
        saved = self.api('put', f'/sale/{self.sale2.pk}/contract', {'html': html}).json()['html']
        self.assertEqual(saved.count('data-type="auto"'), html.count('data-type="auto"'))
        self.assertIn(AUTO('plano', 'Starter'), saved)

    def test_two_partners(self):
        ContactPartner.objects.create(contact=self.contact, name='João Lima', cpf='98765432100', position=2)
        self.installments(1, '12000', status=REALIZED)
        html = self.generate().html
        self.assertIn('neste ato representada por <b>MARIA SOUZA</b>, brasileira, casada, residente em Rua A, 1, Centro, '
                      'Garopaba/SC, inscrito no CPF sob o n. 123.456.789-09 e <b>JOÃO LIMA</b>, inscrito no CPF sob o n. '
                      '987.654.321-00.', html)

    def test_person_client(self):
        Contact.objects.filter(pk=self.contact.pk).update(document='12345678909', company_name='')
        self.installments(1, '12000', status=REALIZED)
        html = self.generate().html
        self.assertIn('<b>FULANO</b>, inscrito no CPF sob o n. 123.456.789-09, residente e domiciliado(a) em Rua das Flores, '
                      '95, Campo Duna, Garopaba/SC, CEP 88495-000, e endereço eletrônico: cli@test.com.', html)

    def test_empty_extras_render_nothing(self):
        Sale.objects.filter(pk=self.sale2.pk).update(contract_extras='')
        self.installments(1, '12000', status=REALIZED)
        self.assertNotIn('Bônus', self.generate().html)

    def test_regenerating_overwrites_and_flags_edits(self):
        self.installments(1, '12000', status=REALIZED)
        self.assertEqual(self.api('get', f'/sale/{self.sale2.pk}/contract').json(), None)
        first = self.api('post', f'/sale/{self.sale2.pk}/contract/generate').json()
        self.assertFalse(first['edited'])
        r = self.api('put', f'/sale/{self.sale2.pk}/contract', {'html': '<p>mudado</p>'})
        self.assertEqual((r.status_code, r.json()['html']), (200, '<p>mudado</p>'))
        self.assertEqual(self.api('get', f'/sale/{self.sale2.pk}/contract').json()['html'], '<p>mudado</p>')
        self.assertTrue(self.api('get', f'/sale/{self.sale2.pk}/contract').json()['edited'])
        again = self.api('post', f'/sale/{self.sale2.pk}/contract/generate').json()
        self.assertFalse(again['edited'])
        self.assertIn('Cliente Ltda', again['html'])

    def test_missing_data_lists_everything(self):
        Company.objects.filter(pk=self.company.pk).update(contract_qualification='')
        Contact.objects.filter(pk=self.contact.pk).update(email='', address_street='', address_city='', address_state='')
        ContactPartner.objects.all().delete()
        Sale.objects.filter(pk=self.sale2.pk).update(plan=None)
        ContractTemplate.objects.all().delete()
        r = self.api('post', f'/sale/{self.sale2.pk}/contract/generate')
        self.assertEqual(r.status_code, 400)
        detail = ' '.join(r.json()['detail'])
        for part in ('modelo de contrato', 'e-mail do cliente', 'rua do cliente', 'cidade do cliente', 'estado do cliente',
                     'sócios do cliente', 'plano da venda', 'texto do contrato da empresa A', 'parcelas (recebíveis)'):
            self.assertIn(part, detail)

    def test_missing_contact_and_empty_deliverables(self):
        Sale.objects.filter(pk=self.sale2.pk).update(contact=None)
        Plan.objects.filter(pk=self.plan.pk).update(deliverables='')
        detail = ' '.join(self.api('post', f'/sale/{self.sale2.pk}/contract/generate').json()['detail'])
        self.assertIn('cliente da venda', detail)
        self.assertIn('entregáveis do plano Starter', detail)



class PaymentClauseTests(ContractBase):
    def clause(self):
        return re.sub(r'</?span[^>]*>', '', self.generate().html)  # without the review markers

    def test_1_pix_in_full(self):
        self.installments(1, '12000', status=REALIZED)
        self.assertIn('Se compromete a pagar ao CONTRATADO, por meio de transferência bancária (PIX) ou boleto, o valor '
                      'total de R$ 12.000,00, que foi pago integralmente no dia 10/12/2026, ou no primeiro dia útil', self.clause())

    def test_unknown_method_uses_pix_boleto_without_platform(self):
        self.method('GRUPO ENRIQUECEDOR')  # production sales often carry the company's name
        self.installments(3, '4000')
        html = self.clause()
        self.assertIn('por meio de transferência bancária (PIX) ou boleto, o valor total de R$ 12.000,00, em 3 parcelas de '
                      'R$ 4.000,00, com o primeiro pagamento no dia 10/12/2026', html)
        self.assertNotIn('ASAAS', html)

    def test_2_kiwify_in_full(self):
        self.method('Kiwify')
        self.installments(1, '12000', status=REALIZED)
        self.assertIn('Se compromete a pagar ao CONTRATADO, através da plataforma da Kiwify, o valor total de R$ 12.000,00. '
                      'O valor foi pago, à vista, no cartão no dia 10/12/2026, ou no primeiro', self.clause())

    def test_3_kiwify_installments(self):
        self.method('KIWIFY')
        self.installments(12, '1000', status=REALIZED)
        self.assertIn('através da plataforma da Kiwify, o valor total de R$ 12.000,00, em 12 parcelas de R$ 1.000,00. '
                      'O valor foi pago no cartão no dia 10/12/2026, ou no primeiro', self.clause())

    def test_4_asaas_installments(self):
        self.method('ASAAS')
        self.installments(12, '1000')
        self.assertIn('por meio de transferência bancária (PIX) ou boleto, através da plataforma ASAAS, o valor total de '
                      'R$ 12.000,00, em 12 parcelas de R$ 1.000,00, com o primeiro pagamento no dia 10/12/2026, e as demais '
                      'no mesmo dia dos meses subsequentes, até que finde a obrigação, ou no primeiro dia útil', self.clause())

    def test_5_down_payment_asaas(self):
        self.method('Boleto ASAAS')
        self.tx('2000', date(2026, 11, 5), part=SalePart.DOWN_PAYMENT, status=REALIZED)
        self.installments(10, '1000')
        self.assertIn('através da plataforma ASAAS, o valor total de R$ 12.000,00, com um sinal de R$ 2.000,00 pago no dia '
                      '05/11/2026, mais 10 parcelas de R$ 1.000,00, com o primeiro pagamento no dia 10/12/2026, e as demais '
                      'no mesmo dia dos meses subsequentes, ou no primeiro dia útil', self.clause())

    def test_6_deposit_kiwify(self):
        self.method('Kiwify')
        self.tx('2000', date(2026, 11, 5), part=SalePart.DEPOSIT, status=REALIZED)
        self.installments(1, '10000')
        self.assertIn('através da plataforma da Kiwify, o valor total de R$ 12.000,00, com um sinal de R$ 2.000,00, já pago '
                      'no dia 05/11/2026, mais 1 parcela de R$ 10.000,00, a ser pago no dia 10/12/2026 através do link de '
                      'pagamento da kiwify, ou no primeiro', self.clause())

    def test_different_installments_are_listed(self):
        self.method('ASAAS')
        self.tx('5000', date(2026, 12, 10))
        self.tx('4000', date(2027, 1, 10))
        self.tx('3000', date(2027, 2, 10))
        self.assertIn('em 3 parcelas, sendo R$ 5.000,00 em 10/12/2026, R$ 4.000,00 em 10/01/2027 e R$ 3.000,00 em 10/02/2027, '
                      'com o primeiro pagamento no dia 10/12/2026', self.clause())


class DataMigrationTests(TestCase):
    def test_plans_csv_maps_by_exact_name(self):
        pro = Plan.objects.create(name='Plano PRO')
        starter = Plan.objects.create(name='Starter')
        other = Plan.objects.create(name='Plano Pro Max')
        self.assertEqual(SEED.load_plan_texts(Plan), 2)  # the other plans of the file do not exist: skipped
        pro.refresh_from_db(), starter.refresh_from_db(), other.refresh_from_db()
        self.assertTrue(pro.deliverables.startswith('01 reunião de onboarding de até 1 hora.'))
        self.assertIn('12 Apostilas de apoio', pro.deliverables)
        self.assertTrue(pro.handouts.startswith('Apostila | O Guia Básico de Vendas'))
        self.assertEqual(len(pro.handouts.splitlines()), 12)
        self.assertIn('Apostila de Fechamento', starter.handouts)
        self.assertEqual((other.deliverables, other.handouts), ('', ''))

    def test_plans_csv_custom_file(self):
        plan = Plan.objects.create(name='X')
        with tempfile.NamedTemporaryFile('w', suffix='.csv', encoding='utf-8', delete=False) as f:
            f.write('nome_plano,entregaveis,apostilas\nX,"a\nb",c\nY,z,z\n')
        self.assertEqual(SEED.load_plan_texts(Plan, Path(f.name)), 1)
        plan.refresh_from_db()
        self.assertEqual((plan.deliverables, plan.handouts), ('a\nb', 'c'))

    def test_companies_are_seeded_by_cnpj(self):
        a = Company.objects.create(name='A', cnpj='41385850000132')
        b = Company.objects.create(name='B', cnpj='66891934000179')
        c = Company.objects.create(name='C', cnpj='81585365000127')
        self.assertEqual(COMPANY_SEED.seed_contract_text(Company), 2)
        a.refresh_from_db(), b.refresh_from_db(), c.refresh_from_db()
        self.assertEqual((a.contract_city, b.contract_city, c.contract_city), ('Florianópolis', 'Garopaba', ''))
        self.assertIn('**CONTRATADO: O HENRIQUECEDOR LTDA**', a.contract_qualification)
        self.assertIn('41.385.850/0001-32', a.contract_qualification)
        self.assertIn('**CONTRATADO: ENRIQUECEDOR LTDA**', b.contract_qualification)
        self.assertEqual(c.contract_qualification, '')


class PdfTests(ContractBase):
    def test_pdf_renders(self):
        self.installments(1, '12000', status=REALIZED)
        pdf = contract_pdf(self.generate())
        self.assertTrue(pdf.startswith(b'%PDF'))
        self.assertGreater(len(pdf), 10_000)

    def test_external_resources_are_not_loaded(self):
        self.installments(1, '12000', status=REALIZED)
        contract = self.generate()
        contract.html = '<html><body><p>x</p><img src="http://127.0.0.1:9/x.png"><img src="file:///etc/hostname"></body></html>'
        with patch('urllib.request.urlopen', side_effect=AssertionError('network')):
            self.assertTrue(contract_pdf(contract).startswith(b'%PDF'))

    def test_pdf_endpoint(self):
        self.assertEqual(self.api('get', f'/sale/{self.sale2.pk}/contract/pdf').status_code, 400)
        self.installments(1, '12000', status=REALIZED)
        self.generate()
        r = self.api('get', f'/sale/{self.sale2.pk}/contract/pdf')
        self.assertEqual((r.status_code, r['Content-Type']), (200, 'application/pdf'))
        self.assertTrue(r.content.startswith(b'%PDF'))


@override_settings(STORAGES=MEMORY_STORAGES)
class SendTests(ContractBase):
    def setUp(self):
        super().setUp()
        ZapSignConfig.objects.create(pk=1, api_token='t', webhook_token='s')
        self.installments(1, '12000', status=REALIZED)
        self.zapsign = FakeZapSign()
        patcher = patch('urllib.request.urlopen', self.zapsign)
        patcher.start()
        self.addCleanup(patcher.stop)

    def send(self, body=None):
        return self.api('post', f'/sale/{self.sale2.pk}/contract/signature', body if body is not None else {})

    def test_needs_a_generated_contract(self):
        self.assertEqual(self.send().status_code, 400)
        self.assertEqual(self.zapsign.calls, [])

    def test_sends_the_generated_pdf_and_keeps_it_as_attachment(self):
        self.generate()
        r = self.send()
        self.assertEqual(r.status_code, 200, r.content)
        body = self.zapsign.calls[0][2]
        pdf = base64.b64decode(body['base64_pdf'])
        self.assertTrue(pdf.startswith(b'%PDF'))
        self.assertEqual(body['name'], 'Contrato - Fulano - 03/11/2026')
        self.assertEqual([s['name'] for s in body['signers']], ['Maria Souza'])
        self.assertEqual(body['signers'][0]['email'], 'maria@test.com')
        self.assertNotIn('phone_number', body['signers'][0])
        attachment = Attachment.objects.get(content_type=ContentType.objects.get_for_model(Sale), object_id=self.sale2.pk)
        self.assertEqual(attachment.name, 'Contrato - Fulano - 03/11/2026.pdf')
        with attachment.file.open('rb') as f:
            self.assertEqual(f.read(), pdf)
        self.assertEqual(ContractSignature.objects.get().status, SignatureStatus.PENDING)

    def test_partner_without_email_is_not_a_signer(self):
        ContactPartner.objects.filter(pk=self.partner.pk).update(email='')
        self.generate()
        self.send()
        self.assertEqual([s['name'] for s in self.zapsign.calls[0][2]['signers']], ['Fulano'])

    def test_attachment_option_still_works(self):
        pdf = Attachment.objects.create(
            content_type=ContentType.objects.get_for_model(Sale), object_id=self.sale2.pk,
            file=ContentFile(b'%PDF-1.4 mine', name='meu.pdf'),
            name='meu.pdf', size=13)
        r = self.send({'attachment_id': pdf.pk})
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(base64.b64decode(self.zapsign.calls[0][2]['base64_pdf']), b'%PDF-1.4 mine')
        self.assertEqual(Attachment.objects.count(), 1)  # nothing extra stored

    def webhook(self, payload):
        return self.client.post('/api/webhooks/zapsign', data=json.dumps(payload), content_type='application/json',
                                headers={'X-Zapsign-Secret': 's'})

    def test_client_signature_signs_before_contractor_and_witnesses(self):
        self.generate()
        self.send()
        r = self.webhook({'event_type': 'doc_signed', 'token': 'doc1', 'status': 'pending', 'signers': [
            {'token': 'sig1', 'status': 'signed', 'signed_at': '2026-11-03T10:00:00-03:00'},
            {'token': 'contractor', 'status': 'new', 'signed_at': None},
            {'token': 'witness', 'status': 'new', 'signed_at': None},
        ]})
        self.assertEqual(r.json()['status'], 'processed')
        self.assertEqual(ContractSignature.objects.get().status, SignatureStatus.SIGNED)
        self.assertEqual(Sale.objects.get(pk=self.sale2.pk).contract_signed_at.date(), date(2026, 11, 3))


class PartnerAndTemplateEndpointTests(ContractBase):
    def user(self, role):
        user = User.objects.create_user(email=f'{role}@test.com', password='Str@ngPassw8rd2026', role=role)
        user.companies.add(self.company)
        return user

    def test_crud(self):
        base = f'/sale/{self.sale2.pk}/partners'
        r = self.api('post', base, {'name': ' João ', 'cpf': '987.654.321-00', 'email': 'JOAO@test.com'})
        self.assertEqual(r.status_code, 201, r.content)
        created = r.json()
        self.assertEqual((created['name'], created['cpf'], created['email']), ('João', '98765432100', 'joao@test.com'))
        self.assertEqual([p['name'] for p in self.api('get', base).json()], ['Maria Souza', 'João'])
        r = self.api('patch', f'{base}/{created["id"]}', {'marital_status': 'solteiro'})
        self.assertEqual(r.json()['marital_status'], 'solteiro')
        self.assertEqual(self.api('post', base, {'name': 'X', 'cpf': '123'}).status_code, 400)
        self.assertEqual(self.api('delete', f'{base}/{created["id"]}').status_code, 204)
        self.assertEqual(len(self.api('get', base).json()), 1)

    def test_partner_of_another_contact_is_not_reachable(self):
        other = Contact.objects.create(name='Outro')
        stranger = ContactPartner.objects.create(contact=other, name='Estranho', cpf='11111111111')
        r = self.api('patch', f'/sale/{self.sale2.pk}/partners/{stranger.pk}', {'name': 'Hack'})
        self.assertEqual(r.status_code, 404)
        self.assertEqual(self.api('delete', f'/sale/{self.sale2.pk}/partners/{stranger.pk}').status_code, 404)

    def test_needs_a_contact(self):
        Sale.objects.filter(pk=self.sale2.pk).update(contact=None)
        self.assertEqual(self.api('post', f'/sale/{self.sale2.pk}/partners', {'name': 'X', 'cpf': '12345678909'}).status_code, 400)

    def test_permissions(self):
        base = f'/sale/{self.sale2.pk}/partners'
        accountant, finance = self.user(Role.ACCOUNTANT), self.user(Role.FINANCE)  # sales: read only / all
        seller = User.objects.create_user(email='s@test.com', password='Str@ngPassw8rd2026', role=Role.SELLER)  # no sales
        body = {'name': 'Novo', 'cpf': '12345678909'}
        self.assertEqual(self.api('get', base, user=accountant).status_code, 200)
        self.assertEqual(self.api('post', base, body, user=accountant).status_code, 403)
        self.assertEqual(self.api('patch', f'{base}/{self.partner.pk}', {'name': 'Y'}, user=accountant).status_code, 403)
        self.assertEqual(self.api('delete', f'{base}/{self.partner.pk}', user=accountant).status_code, 403)
        self.assertEqual(self.api('post', f'/sale/{self.sale2.pk}/contract/generate', user=accountant).status_code, 403)
        self.assertEqual(self.api('get', base, user=seller).status_code, 403)
        self.assertEqual(self.api('post', base, body, user=finance).status_code, 201)

    def test_plan_and_company_texts_are_editable(self):
        r = self.api('patch', f'/plan/{self.plan.pk}', {'deliverables': ' a\nb ', 'handouts': 'c'})
        self.assertEqual((r.json()['deliverables'], r.json()['handouts']), ('a\nb', 'c'))
        r = self.api('patch', f'/company/{self.company.pk}', {'contract_city': ' Florianópolis ', 'contract_qualification': 'q'})
        self.assertEqual((r.json()['contract_city'], r.json()['contract_qualification']), ('Florianópolis', 'q'))
        r = self.api('patch', f'/sale/{self.sale2.pk}', {'contract_extras': ' x\ny '})
        self.assertEqual(r.json()['contract_extras'], 'x\ny')
        r = self.api('patch', f'/contact/{self.contact.pk}', {'address_street': 'Rua B', 'address_city': 'Palhoça', 'address_state': 'SC'})
        self.assertEqual((r.json()['address_street'], r.json()['address_city'], r.json()['address_state']), ('Rua B', 'Palhoça', 'SC'))


PNG = base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==')


def docx(*paragraphs: str) -> bytes:
    """A minimal Word file: the paragraphs (raw `<w:p>` content), plus relationships rId1 = image, rId2 = external link."""
    ns = ('xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
          'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
          'xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing" '
          'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
          'xmlns:pic="http://schemas.openxmlformats.org/drawingml/2006/picture"')
    rel = 'http://schemas.openxmlformats.org/officeDocument/2006/relationships'
    parts = {
        '[Content_Types].xml': '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/><Default Extension="png" ContentType="image/png"/>'
            '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/></Types>',
        '_rels/.rels': f'<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            f'<Relationship Id="rId1" Type="{rel}/officeDocument" Target="word/document.xml"/></Relationships>',
        'word/_rels/document.xml.rels': f'<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            f'<Relationship Id="rId1" Type="{rel}/image" Target="media/logo.png"/>'
            f'<Relationship Id="rId2" Type="{rel}/hyperlink" Target="http://evil.test/x" TargetMode="External"/></Relationships>',
        'word/document.xml': f'<w:document {ns}><w:body>' + ''.join(f'<w:p>{p}</w:p>' for p in paragraphs) + '</w:body></w:document>',
    }
    out = io.BytesIO()
    with zipfile.ZipFile(out, 'w') as z:
        for name, content in parts.items():
            z.writestr(name, content)
        z.writestr('word/media/logo.png', PNG)
    return out.getvalue()


IMAGE = ('<w:r><w:drawing><wp:inline><wp:extent cx="100" cy="100"/><wp:docPr id="1" name="x" descr="logo"/><a:graphic>'
         '<a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/picture"><pic:pic><pic:blipFill>'
         '<a:blip r:embed="rId1"/></pic:blipFill></pic:pic></a:graphicData></a:graphic></wp:inline></w:drawing></w:r>')


class UserMixin:
    def user(self, role):
        user = User.objects.create_user(email=f'{role}@test.com', password='Str@ngPassw8rd2026', role=role)
        user.companies.add(self.company)
        return user


class TemplateTests(UserMixin, ContractBase):
    def make(self, **body):
        return self.api('post', '/contract-template', {'name': 'Novo', 'company_id': self.company.pk, 'html': '<p>x</p>', **body})

    def test_crud_and_one_default_per_company(self):
        self.assertTrue(self.api('get', f'/contract-template/{self.template.pk}').json()['is_default'])
        r = self.make()
        self.assertEqual(r.status_code, 201, r.content)
        second = r.json()
        self.assertFalse(second['is_default'])  # the first one stays the default
        r = self.api('patch', f'/contract-template/{second["id"]}', {'is_default': True, 'name': ' Outro '})
        self.assertEqual((r.json()['is_default'], r.json()['name']), (True, 'Outro'))
        self.assertEqual(ContractTemplate.objects.filter(company=self.company, is_default=True).count(), 1)
        self.assertFalse(ContractTemplate.objects.get(pk=self.template.pk).is_default)
        self.assertEqual(self.api('patch', f'/contract-template/{second["id"]}', {'is_default': False}).status_code, 400)
        listed = self.api('get', '/contract-template').json()
        self.assertEqual(sorted(t['name'] for t in listed), ['Outro', 'Padrão'])
        self.assertNotIn('html', listed[0])
        # deleting the default promotes the remaining one
        self.assertEqual(self.api('delete', f'/contract-template/{second["id"]}').status_code, 204)
        self.assertTrue(ContractTemplate.objects.get(pk=self.template.pk).is_default)

    def test_new_default_takes_over(self):
        second = self.make(is_default=True).json()
        self.assertTrue(second['is_default'])
        self.assertFalse(ContractTemplate.objects.get(pk=self.template.pk).is_default)

    def test_the_first_template_of_a_company_is_the_default(self):
        other = Company.objects.create(name='B', cnpj='11222333000181')
        self.admin.companies.add(other)
        self.assertTrue(self.make(company_id=other.pk).json()['is_default'])

    def test_duplicate(self):
        r = self.api('post', f'/contract-template/{self.template.pk}/duplicate')
        self.assertEqual((r.status_code, r.json()['name'], r.json()['is_default']), (201, 'Padrão (cópia)', False))
        self.assertEqual(ContractTemplate.objects.get(pk=r.json()['id']).html, clean_html(MASTER))

    def test_saved_html_is_sanitized(self):
        evil = ('<p onclick="x()" style="color:red;text-align:justify">oi <script>alert(1)</script>{{texto}}</p>'
                '<img src="http://evil.test/a.png"><img src="javascript:alert(1)"><img src="data:image/png;base64,AAAA" onerror="x()">'
                '<a href="http://evil.test">link</a><iframe src="x"></iframe>')
        html = self.make(html=evil).json()['html']
        self.assertEqual(html, '<p style="text-align:justify">oi {{texto}}</p><img src="data:image/png;base64,AAAA">link')
        self.assertEqual(self.api('patch', f'/contract-template/{self.template.pk}', {'html': evil}).json()['html'], html)

    def test_editing_a_sale_contract_is_sanitized(self):
        self.installments(1, '12000', status=REALIZED)
        self.generate()
        r = self.api('put', f'/sale/{self.sale2.pk}/contract', {'html': '<p onmouseover="x()">ok</p><script>x()</script>'})
        self.assertEqual(r.json()['html'], '<p>ok</p>')

    def test_permissions_and_scope(self):
        accountant = self.user(Role.ACCOUNTANT)  # sales: read only
        self.assertEqual(self.api('get', '/contract-template', user=accountant).status_code, 200)
        self.assertEqual(self.api('post', '/contract-template', {'name': 'x', 'company_id': self.company.pk}, user=accountant).status_code, 403)
        self.assertEqual(self.api('patch', f'/contract-template/{self.template.pk}', {'name': 'x'}, user=accountant).status_code, 403)
        self.assertEqual(self.api('delete', f'/contract-template/{self.template.pk}', user=accountant).status_code, 403)
        outsider = User.objects.create_user(email='o@test.com', password='Str@ngPassw8rd2026', role=Role.FINANCE)
        self.assertEqual(self.api('get', '/contract-template', user=outsider).json(), [])  # another company's
        self.assertEqual(self.api('get', f'/contract-template/{self.template.pk}', user=outsider).status_code, 404)
        self.assertEqual(self.api('post', '/contract-template', {'name': 'x', 'company_id': self.company.pk}, user=outsider).status_code, 404)

    def test_keys(self):
        self.assertEqual(self.api('get', '/contract-key').json(), KEYS)
        self.assertEqual(KEYS[-3:], ['assinatura_contratante', 'assinatura_contratado', 'assinatura_testemunhas'])


class DocxImportTests(UserMixin, ContractBase):
    def upload(self, content, name='Meu contrato.docx', user=None):
        return self.client.post('/api/contract-template/import', headers=auth_for(user or self.admin), data={
            'company_id': self.company.pk, 'file': SimpleUploadedFile(name, content)})

    def test_converts_and_sanitizes(self):
        r = self.upload(docx('<w:r><w:rPr><w:b/></w:rPr><w:t>Olá {{texto}}</w:t></w:r>',
                             '<w:r><w:t>&lt;script&gt;alert(1)&lt;/script&gt;&lt;img src=x onerror=y&gt;</w:t></w:r>',
                             '<w:hyperlink r:id="rId2"><w:r><w:t>clique</w:t></w:r></w:hyperlink>', IMAGE))
        self.assertEqual(r.status_code, 201, r.content)
        html = r.json()['html']
        self.assertEqual(r.json()['name'], 'Meu contrato')
        self.assertIn('<strong>Olá {{texto}}</strong>', html)
        self.assertNotIn('<script', html)
        self.assertNotIn('<img src="x"', html)
        self.assertNotIn('evil.test', html)
        self.assertNotIn('<a ', html)
        self.assertIn('clique', html)
        self.assertRegex(html, r'<img[^>]* src="data:image/png;base64,[^"]+"')  # the embedded picture stays
        self.assertFalse(r.json()['is_default'])  # the company already has one

    def test_rejects_bad_files(self):
        self.assertEqual(self.upload(b'not a zip').status_code, 400)
        self.assertEqual(self.upload(docx('<w:r><w:t>x</w:t></w:r>'), name='x.pdf').status_code, 400)
        self.assertEqual(self.upload(docx('')).status_code, 400)  # empty document
        self.assertEqual(self.upload(docx('<w:r><w:t>x</w:t></w:r>'), user=self.user(Role.ACCOUNTANT)).status_code, 403)


class TemplateChoiceTests(ContractBase):
    def test_default_and_chosen_template(self):
        self.installments(1, '12000', status=REALIZED)
        other = ContractTemplate.objects.create(company=self.company, name='Curto', html='<p>Contrato de {{razao_social}}</p>')
        self.assertEqual(self.generate().template_id, self.template.pk)
        r = self.api('post', f'/sale/{self.sale2.pk}/contract/generate?template_id={other.pk}')
        self.assertEqual((r.json()['html'], r.json()['template_id']), ('<p>Contrato de '+AUTO('razao_social', 'Cliente Ltda')+'</p>', other.pk))
        self.assertEqual(self.api('post', f'/sale/{self.sale2.pk}/contract/generate?template_id=999999').status_code, 400)

    def test_template_of_another_company_of_the_user(self):
        self.installments(1, '12000', status=REALIZED)
        other = Company.objects.create(name='B', cnpj='11222333000181')
        special = ContractTemplate.objects.create(company=other, name='Especial', is_default=True, html='<p>Especial</p>')
        self.assertEqual(self.generate().template_id, self.template.pk)  # the default is still the sale's company's
        r = self.api('post', f'/sale/{self.sale2.pk}/contract/generate?template_id={special.pk}')
        self.assertEqual((r.json()['html'], r.json()['template_id']), ('<p>Especial</p>', special.pk))

    def test_template_out_of_the_user_companies_is_not_usable(self):
        self.installments(1, '12000', status=REALIZED)
        finance = User.objects.create_user(email='fin@test.com', password='Str@ngPassw8rd2026', role=Role.FINANCE)
        finance.companies.add(self.company)
        stranger = ContractTemplate.objects.create(company=Company.objects.create(name='B', cnpj='11222333000181'), html='<p>x</p>')
        self.assertEqual(self.api('post', f'/sale/{self.sale2.pk}/contract/generate?template_id={stranger.pk}', user=finance).status_code, 400)

    def test_company_without_template(self):
        self.installments(1, '12000', status=REALIZED)
        ContractTemplate.objects.all().delete()
        r = self.api('post', f'/sale/{self.sale2.pk}/contract/generate')
        self.assertEqual(r.status_code, 400)
        self.assertIn('modelo de contrato', ' '.join(r.json()['detail']))

    def test_template_without_signature_blocks_still_works(self):
        self.installments(1, '12000', status=REALIZED)
        ContractTemplate.objects.filter(pk=self.template.pk).update(html='<p>{{texto}}</p>')
        contract = self.generate()
        pdf, positions = render_contract(contract)
        self.assertTrue(pdf.startswith(b'%PDF'))
        self.assertEqual(positions, {})


class SignersBase(ContractBase):
    def setUp(self):
        super().setUp()
        self.partner2 = ContactPartner.objects.create(contact=self.contact, name='João Lima', cpf='98765432100',
                                                      email='joao@test.com', position=2)
        self.contractor = ContractSigner.objects.create(company=self.company, role=SignerRole.CONTRACTOR, name='Henrique',
                                                        email='h@test.com', cpf='11831787946', require_selfie=True)
        self.witness1 = ContractSigner.objects.create(company=self.company, role=SignerRole.WITNESS, name='Joelson',
                                                      email='j@test.com', cpf='65943074953', email_code=True, order=1)
        self.witness2 = ContractSigner.objects.create(company=self.company, role=SignerRole.WITNESS, name='Leonardo',
                                                      email='l@test.com', order=2)
        self.installments(1, '12000', status=REALIZED)


class SignaturePositionTests(SignersBase):
    def test_signer_order(self):
        sale = Sale.objects.select_related('company', 'contact').get(pk=self.sale2.pk)
        self.assertEqual([(s.role, s.name) for s in signers_of(sale)], [
            ('client', 'Maria Souza'), ('client', 'João Lima'),
            ('contractor', 'Henrique'), ('witness', 'Joelson'), ('witness', 'Leonardo')])
        self.assertEqual(signers_of(sale)[2].document, 'CPF 118.317.879-46')

    def test_person_client_signs_alone_even_with_partners(self):
        Contact.objects.filter(pk=self.sale2.contact_id).update(document='12345678909')
        sale = Sale.objects.select_related('company', 'contact').get(pk=self.sale2.pk)
        self.assertEqual([s.name for s in signers_of(sale) if s.role == 'client'], ['Fulano'])

    def test_rename_migration(self):
        html = '<p>{{contratada}} {{assinatura_contratada}} {{contratada_nome}} {{cnpj_contratada}} {{razao_social}}</p>' \
               '<p>distinto da CONTRATADA.</p><p>A <b>CONTRATADA</b> atuará, quando aplicável, apenas como intermediadora ou facilitadora da</p>'
        self.assertEqual(RENAME.rename(html),
                         '<p>{{contratado}} {{assinatura_contratado}} {{contratado_nome}} {{cnpj_contratado}} {{razao_social}}</p>'
                         '<p>distinto do CONTRATADO.</p><p>O <b>CONTRATADO</b> atuará, quando aplicável, apenas como intermediador ou facilitador da</p>')

    def test_every_box_is_found_in_the_layout(self):
        pdf, positions = render_contract(self.generate())
        self.assertTrue(pdf.startswith(b'%PDF'))
        self.assertEqual(set(positions), {f'client-{self.partner.pk}', f'client-{self.partner2.pk}',
                                          f'contractor-{self.contractor.pk}', f'witness-{self.witness1.pk}', f'witness-{self.witness2.pk}'})
        for at in positions.values():
            self.assertGreaterEqual(at['page'], 0)
            self.assertTrue(0 < at['left'] < 100 and 0 < at['bottom'] < 100)
            self.assertTrue(at['left'] + at['width'] <= 100 and at['bottom'] + at['height'] <= 100)
            self.assertGreater(at['width'], 5)
        # two boxes side by side share the row; a different row has another height or page
        first, second = positions[f'client-{self.partner.pk}'], positions[f'client-{self.partner2.pk}']
        self.assertTrue(second['left'] > first['left'] or second['page'] > first['page'] or second['bottom'] < first['bottom'])

    def test_the_pdf_shows_names_and_roles(self):
        from pypdf import PdfReader
        pdf, _ = render_contract(self.generate())
        text = ''.join(page.extract_text() for page in PdfReader(io.BytesIO(pdf)).pages)
        for part in ('CONTRATANTE', 'Maria Souza', 'CONTRATADO', 'Henrique', 'CPF 118.317.879-46', 'TESTEMUNHA', 'Leonardo', 'CNPJ 81.585.365/0001-27'):
            self.assertIn(part, text)

    def test_roles_without_signers_leave_no_box(self):
        ContractSigner.objects.filter(role=SignerRole.WITNESS).delete()
        _, positions = render_contract(self.generate())
        self.assertFalse([key for key in positions if key.startswith('witness')])


class SignersZapSign(FakeZapSign):
    """Answers the document creation with one token per requested signer."""

    def __call__(self, req, timeout=None):
        if req.get_method() == 'POST' and req.full_url.endswith('/docs/'):
            body = json.loads(req.data)
            self.calls.append(('POST', '/docs/', body))
            self.n += 1
            return Response({'token': f'doc{self.n}', 'status': 'pending', 'signers': [
                {'token': f'tok-{s["name"]}', 'sign_url': f'https://app.zapsign.com.br/verificar/{i}'} for i, s in enumerate(body['signers'])]})
        return super().__call__(req, timeout)


@override_settings(STORAGES=MEMORY_STORAGES)
class MultiSignerSendTests(SignersBase):
    def setUp(self):
        super().setUp()
        ZapSignConfig.objects.create(pk=1, api_token='t', webhook_token='s', send_email=True, require_selfie=False, email_code=False)
        self.zapsign = SignersZapSign()
        patcher = patch('urllib.request.urlopen', self.zapsign)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.generate()

    def send(self):
        return self.api('post', f'/sale/{self.sale2.pk}/contract/signature', {})

    def test_signers_qualifications_and_authentication(self):
        Company.objects.filter(pk=self.company.pk).update(contract_client_selfie=True, contract_client_email_code=True)
        self.assertEqual(self.send().status_code, 200)
        signers = self.zapsign.calls[0][2]['signers']
        self.assertEqual([(s['name'], s['qualification']) for s in signers], [
            ('Maria Souza', 'Contratante'), ('João Lima', 'Contratante'),
            ('Henrique', 'Contratado'), ('Joelson', 'Testemunha'), ('Leonardo', 'Testemunha')])
        self.assertEqual([s['auth_mode'] for s in signers], ['assinaturaTela-tokenEmail'] * 2 + ['assinaturaTela', 'assinaturaTela-tokenEmail', 'assinaturaTela'])
        self.assertEqual([s['require_selfie_photo'] for s in signers], [True] * 2 + [True, False, False])
        self.assertTrue(all(s['lock_name'] and 'order_group' not in s for s in signers))  # no signing order
        self.assertEqual(ContractSignature.objects.get().client_tokens, ['tok-Maria Souza', 'tok-João Lima'])

    def test_client_options_off_by_default(self):
        self.send()
        signers = self.zapsign.calls[0][2]['signers']
        self.assertEqual({(s['auth_mode'], s['require_selfie_photo']) for s in signers[:2]}, {('assinaturaTela', False)})

    def test_signatures_are_placed_where_the_blocks_are(self):
        self.send()
        place = [c for c in self.zapsign.calls if c[1].endswith('/place-signatures/')]
        self.assertEqual(len(place), 1)
        self.assertEqual(place[0][1], '/docs/doc1/place-signatures/')
        rubricas = place[0][2]['rubricas']
        self.assertEqual([r['signer_token'] for r in rubricas], [f'tok-{n}' for n in
                         ('Maria Souza', 'João Lima', 'Henrique', 'Joelson', 'Leonardo')])
        _, positions = render_contract(SaleContract.objects.get(sale=self.sale2))
        expected = positions[f'contractor-{self.contractor.pk}']
        sent = rubricas[2]
        self.assertEqual((sent['page'], sent['type']), (expected['page'], 'signature'))
        self.assertAlmostEqual(sent['relative_position_left'], expected['left'], places=1)
        self.assertAlmostEqual(sent['relative_position_bottom'], expected['bottom'], places=1)
        self.assertAlmostEqual(sent['relative_size_x'], expected['width'], places=1)
        self.assertAlmostEqual(sent['relative_size_y'], expected['height'], places=1)

    def test_no_block_no_placement(self):
        ContractTemplate.objects.filter(pk=self.template.pk).update(html='<p>{{texto}}</p>')
        self.generate()
        self.assertEqual(self.send().status_code, 200)
        self.assertEqual([c[1] for c in self.zapsign.calls], ['/docs/'])

    def test_placement_failure_removes_the_document(self):
        original = self.zapsign.__call__

        def failing(req, timeout=None):
            if req.full_url.endswith('/place-signatures/'):
                self.zapsign.calls.append((req.get_method(), req.full_url.split('/api/v1', 1)[1], None))
                raise urllib.error.HTTPError(req.full_url, 400, 'Bad', {}, io.BytesIO(b'{"detail": "bad position"}'))
            return original(req, timeout)
        with patch('urllib.request.urlopen', failing):
            r = self.send()
        self.assertEqual(r.status_code, 400)
        self.assertEqual(self.zapsign.calls[-1][:2], ('DELETE', '/docs/doc1/'))
        self.assertFalse(ContractSignature.objects.exists())

    def test_contractor_or_witness_without_email(self):
        ContractSigner.objects.filter(pk=self.contractor.pk).update(email='')
        r = self.send()
        self.assertEqual(r.status_code, 400)
        self.assertIn('Henrique', ' '.join(r.json()['detail']))
        ContractSigner.objects.filter(pk=self.contractor.pk).update(email='h@test.com')
        ContractSigner.objects.filter(pk=self.witness2.pk).update(email='')
        self.assertIn('Leonardo', ' '.join(self.send().json()['detail']))
        self.assertEqual(self.zapsign.calls, [])

    def webhook(self, payload):
        return self.client.post('/api/webhooks/zapsign', data=json.dumps(payload), content_type='application/json',
                                headers={'X-Zapsign-Secret': 's'})

    def test_company_client_signs_only_after_both_partners(self):
        self.send()
        others = [
            {'token': 'tok-Henrique', 'status': 'new', 'signed_at': None},
            {'token': 'tok-Joelson', 'status': 'new', 'signed_at': None},
            {'token': 'tok-Leonardo', 'status': 'new', 'signed_at': None},
        ]
        maria = {'token': 'tok-Maria Souza', 'status': 'signed', 'signed_at': '2026-11-03T10:00:00-03:00'}
        joao = {'token': 'tok-João Lima', 'status': 'new', 'signed_at': None}
        r = self.webhook({'event_type': 'doc_signed', 'token': 'doc1', 'status': 'pending',
                          'signers': [maria, joao, *others]})
        self.assertEqual(r.json()['status'], 'ignored')
        self.assertEqual(ContractSignature.objects.get().status, SignatureStatus.PENDING)
        self.assertIsNone(Sale.objects.get(pk=self.sale2.pk).contract_signed_at)
        joao.update(status='signed', signed_at='2026-11-05T10:00:00-03:00')
        r = self.webhook({'event_type': 'doc_signed', 'token': 'doc1', 'status': 'pending',
                          'signers': [maria, joao, *others]})
        self.assertEqual(r.json()['status'], 'processed')
        self.assertEqual(ContractSignature.objects.get().status, SignatureStatus.SIGNED)
        self.assertEqual(Sale.objects.get(pk=self.sale2.pk).contract_signed_at.date(), date(2026, 11, 5))


class CompanySignersEndpointTests(UserMixin, ContractBase):
    def put(self, body, user=None):
        return self.api('put', f'/company/{self.company.pk}/contract-signers', body, user=user)

    def test_replace_and_read(self):
        body = {'contractor': {'name': ' Henrique ', 'email': 'H@test.com', 'cpf': '118.317.879-46', 'require_selfie': True},
                'witnesses': [{'name': 'A', 'email': 'a@test.com'}, {'name': 'B', 'email_code': True}]}
        r = self.put(body)
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual((r.json()['contractor']['name'], r.json()['contractor']['email'], r.json()['contractor']['cpf']),
                         ('Henrique', 'h@test.com', '11831787946'))
        self.assertEqual([w['name'] for w in r.json()['witnesses']], ['A', 'B'])
        r = self.put({'contractor': None, 'witnesses': [{'name': 'C'}]})  # removing is replacing
        self.assertEqual((r.json()['contractor'], [w['name'] for w in r.json()['witnesses']]), (None, ['C']))
        self.assertEqual([w['name'] for w in self.api('get', f'/company/{self.company.pk}/contract-signers').json()['witnesses']], ['C'])
        self.assertEqual(ContractSigner.objects.count(), 1)

    def test_validation_and_permissions(self):
        self.assertEqual(self.put({'contractor': {'name': 'X', 'cpf': '123'}}).status_code, 400)
        self.assertEqual(self.put({'witnesses': [{'name': 'X', 'email': 'nope'}]}).status_code, 422)
        accountant = self.user(Role.ACCOUNTANT)
        self.assertEqual(self.put({'witnesses': []}, user=accountant).status_code, 403)
        self.assertEqual(self.api('get', f'/company/{self.company.pk}/contract-signers', user=accountant).status_code, 200)

    def test_client_options_on_the_company(self):
        r = self.api('patch', f'/company/{self.company.pk}', {'contract_client_selfie': True, 'contract_client_email_code': True})
        self.assertEqual((r.json()['contract_client_selfie'], r.json()['contract_client_email_code']), (True, True))


class ContractListTests(UserMixin, ContractBase):
    def setUp(self):
        super().setUp()
        self.installments(1, '12000', status=REALIZED)
        self.generate()

    def rows(self, query='', user=None):
        r = self.api('get', f'/contract{query}', user=user)
        self.assertEqual(r.status_code, 200, r.content)
        return r.json()['items']

    def test_row_and_statuses(self):
        row = self.rows()[0]
        self.assertEqual((row['sale_id'], row['status'], row['contact_name'], row['company_name'], row['template_name'], row['signed_at']),
                         (self.sale2.pk, 'draft', 'Fulano', self.company.name, 'Padrão', None))
        self.assertEqual(row['sale_date'], '2026-11-03')
        for status in ('pending', 'signed', 'refused', 'revoked'):
            ContractSignature.objects.update_or_create(sale=self.sale2, defaults={
                'doc_token': 'd', 'sign_url': 'https://x.test/s', 'status': status, 'created_by': self.admin})
            self.assertEqual(self.rows()[0]['status'], status)

    def test_filters(self):
        self.assertEqual(len(self.rows(f'?company_id={self.company.pk}')), 1)
        self.assertEqual(self.rows('?company_id=999999'), [])
        self.assertEqual(len(self.rows('?status=draft')), 1)
        self.assertEqual(self.rows('?status=signed&status=pending'), [])
        ContractSignature.objects.create(sale=self.sale2, doc_token='d', sign_url='https://x.test/s', created_by=self.admin)
        self.assertEqual(self.rows('?status=draft'), [])
        self.assertEqual(len(self.rows('?status=pending')), 1)
        self.assertEqual(len(self.rows('?search=fulan')), 1)
        self.assertEqual(len(self.rows('?search=cliente ltda')), 1)  # the customer's company name too
        self.assertEqual(self.rows('?search=zzz'), [])

    def test_scoping_and_permission(self):
        outsider = User.objects.create_user(email='o@test.com', password='Str@ngPassw8rd2026', role=Role.FINANCE)
        self.assertEqual(self.rows(user=outsider), [])
        seller = User.objects.create_user(email='s@test.com', password='Str@ngPassw8rd2026', role=Role.SELLER)  # no sales
        self.assertEqual(self.api('get', '/contract', user=seller).status_code, 403)
        self.assertEqual(len(self.rows(user=self.user(Role.ACCOUNTANT))), 1)


class TemplateSeedTests(TestCase):
    def test_master_conversion(self):
        for marker in ('<style', 'class=', '<img', 'class="foot"', '{{contratado_nome}}'):
            self.assertNotIn(marker, MASTER)
        for key in KEYS:
            if key not in ('contratado_nome', 'razao_social', 'cnpj_contratado'):  # old fixed signature lines and footer
                self.assertIn('{{' + key + '}}', MASTER)
        self.assertIn('<p>1.1. O presente Contrato', MASTER)
        self.assertEqual(MASTER.count('<p>{{entregaveis}}</p>'), 1)
        self.assertEqual(TEMPLATE_SEED.convert_master(MASTER), MASTER)  # already converted: unchanged

    def test_one_default_template_per_company_and_drafts_converted(self):
        a = Company.objects.create(name='A', cnpj='41385850000132')
        b = Company.objects.create(name='B', cnpj='66891934000179')
        user = User.objects.create_user(email='u@test.com', password='Str@ngPassw8rd2026', role=Role.ADMIN)
        sale = Sale.objects.create(company=a, date=date(2026, 11, 3), amount=Decimal('10'))
        now = timezone.now()
        old = SaleContract.objects.create(sale=sale, html=OLD_MASTER.replace('{{texto}}', 'FULANO'), generated_at=now,
                                          updated_at=now, generated_by=user)
        TEMPLATE_SEED.seed_templates(OLD_MASTER.replace('<h1>', '<h1>Edited in production ', 1), Company, ContractTemplate, SaleContract)
        templates = ContractTemplate.objects.all()
        self.assertEqual(sorted((t.company_id, t.name, t.is_default) for t in templates),
                         sorted([(a.pk, 'Contrato padrão', True), (b.pk, 'Contrato padrão', True)]))
        self.assertTrue(all(t.html.startswith('<h1>Edited in production ') for t in templates))
        old.refresh_from_db()
        self.assertEqual(old.template.company_id, a.pk)
        self.assertEqual(old.html, TEMPLATE_SEED.convert_master(OLD_MASTER).replace('{{texto}}', 'FULANO'))
        self.assertNotIn('<style', old.html)
        self.assertIn('{{assinatura_contratante}}', old.html)

    def test_blank_master_creates_nothing(self):
        Company.objects.create(name='A', cnpj='41385850000132')
        TEMPLATE_SEED.seed_templates('  ', Company, ContractTemplate, SaleContract)
        self.assertFalse(ContractTemplate.objects.exists())
