import base64
import importlib
import json
import tempfile
from datetime import date
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from django.contrib.contenttypes.models import ContentType
from django.core.files.base import ContentFile
from django.test import TestCase, override_settings

from api.tests.tests_attachment import MEMORY_STORAGES
from api.tests.tests_commissions import Base
from api.tests.tests_zapsign import FakeZapSign
from apps.attachments.models import Attachment
from apps.companies.models import Company
from apps.finance.models import Contact, ContactKind, ContactPartner, SalePart, Transaction, TransactionStatus, TransactionType
from apps.integrations.models import ZapSignConfig
from apps.sales.contract import PLACEHOLDERS, contract_pdf, generate_contract_service
from apps.sales.models import ContractSignature, Plan, Sale, SalesConfig, SignatureStatus
from apps.users.models import Role, User

PLANNED, REALIZED = TransactionStatus.PLANNED, TransactionStatus.REALIZED
DATA = Path(__file__).resolve().parents[2] / 'apps' / 'sales' / 'data'
MASTER = (DATA / 'contract_master.html').read_text(encoding='utf-8')
SEED = importlib.import_module('apps.sales.migrations.0019_seed_contract_data')
COMPANY_SEED = importlib.import_module('apps.companies.migrations.0007_seed_contract_text')


class ContractBase(Base):
    """A sale of R$ 12.000,00 of a company customer with one partner, plan, and the master loaded."""

    def setUp(self):
        super().setUp()
        Company.objects.filter(pk=self.company.pk).update(
            contract_qualification='**CONTRATADO: A LTDA**, pessoa jurídica, inscrita no CNPJ sob o n. 81.585.365/0001-27.',
            contract_city='Garopaba')
        SalesConfig.objects.update_or_create(pk=1, defaults={'contract_template': MASTER})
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
        self.assertNotIn('{{', html)
        self.assertIn('<b>Cliente Ltda</b>, pessoa jurídica de direito privado inscrita no CNPJ sob o n. '
                      '11.222.333/0001-81, com sede na Rua das Flores, 95, Campo Duna, Garopaba/SC, CEP 88495-000, '
                      'e endereço eletrônico: cli@test.com, neste ato representada por <b>MARIA SOUZA</b>, brasileira, '
                      'casada, residente em Rua A, 1, Centro, Garopaba/SC, inscrito no CPF sob o n. 123.456.789-09.', html)
        self.assertIn('<b>CONTRATADO: A LTDA</b>, pessoa jurídica', html)
        self.assertIn('<p class="plan">Starter</p>', html)
        self.assertIn('<ul><li>01 reunião</li><li>02 assessorias</li></ul>', html)  # blank lines dropped
        self.assertIn('<ul><li>Apostila A</li><li>Apostila B</li></ul>', html)
        self.assertIn('<ul><li>Bônus 1</li><li>Bônus 2</li></ul>', html)
        self.assertEqual(html.count('R$ 6.000,00'), 2)  # half of the sale, twice
        self.assertIn('Garopaba, ', html)
        self.assertIn('CNPJ 81.585.365/0001-27', html)
        self.assertIn('<p>CONTRATADO</p>\n  <p>A LTDA</p>', html)
        self.assertIn('<p>CONTRATANTE</p>\n  <p>Cliente Ltda</p>', html)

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
        self.assertIn('<p>CONTRATANTE</p>\n  <p>Fulano</p>', html)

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
        SalesConfig.objects.filter(pk=1).update(contract_template='')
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
        return self.generate().html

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

    def test_master_is_seeded_with_every_placeholder(self):
        template = SalesConfig.get().contract_template  # loaded by the migration
        self.assertEqual(template, MASTER)
        for name in PLACEHOLDERS:
            self.assertIn('{{' + name + '}}', template)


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
        self.assertEqual([s['name'] for s in body['signers']], ['Fulano', 'Maria Souza'])
        self.assertEqual(body['signers'][1]['email'], 'maria@test.com')
        self.assertNotIn('phone_number', body['signers'][1])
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

    def test_signed_only_when_the_document_is_signed_by_everyone(self):
        self.generate()
        self.send()
        # one signer signed: ZapSign reports the signer, the document is still pending
        self.assertEqual(self.webhook({'event_type': 'doc_signed', 'token': 'doc1', 'status': 'pending',
                                       'signers': [{'signed_at': '2026-11-03T10:00:00-03:00'}]}).json()['status'], 'ignored')
        self.assertEqual(ContractSignature.objects.get().status, SignatureStatus.PENDING)
        self.assertIsNone(Sale.objects.get(pk=self.sale2.pk).contract_signed_at)
        self.webhook({'event_type': 'doc_signed', 'token': 'doc1', 'status': 'signed',
                      'signers': [{'signed_at': '2026-11-03T10:00:00-03:00'}, {'signed_at': '2026-11-04T10:00:00-03:00'}]})
        self.assertEqual(ContractSignature.objects.get().status, SignatureStatus.SIGNED)
        self.assertEqual(Sale.objects.get(pk=self.sale2.pk).contract_signed_at.date(), date(2026, 11, 4))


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

    def test_template_endpoints(self):
        r = self.api('get', '/contract-template')
        self.assertEqual((r.status_code, r.json()['html']), (200, MASTER))
        self.assertEqual(r.json()['placeholders'], PLACEHOLDERS)
        self.assertEqual(self.api('put', '/contract-template', {'html': '<p>{{texto}}</p>'}).json()['html'], '<p>{{texto}}</p>')
        self.assertEqual(SalesConfig.get().contract_template, '<p>{{texto}}</p>')
        accountant = self.user(Role.ACCOUNTANT)
        self.assertEqual(self.api('get', '/contract-template', user=accountant).status_code, 200)
        self.assertEqual(self.api('put', '/contract-template', {'html': 'x'}, user=accountant).status_code, 403)

    def test_plan_and_company_texts_are_editable(self):
        r = self.api('patch', f'/plan/{self.plan.pk}', {'deliverables': ' a\nb ', 'handouts': 'c'})
        self.assertEqual((r.json()['deliverables'], r.json()['handouts']), ('a\nb', 'c'))
        r = self.api('patch', f'/company/{self.company.pk}', {'contract_city': ' Florianópolis ', 'contract_qualification': 'q'})
        self.assertEqual((r.json()['contract_city'], r.json()['contract_qualification']), ('Florianópolis', 'q'))
        r = self.api('patch', f'/sale/{self.sale2.pk}', {'contract_extras': ' x\ny '})
        self.assertEqual(r.json()['contract_extras'], 'x\ny')
        r = self.api('patch', f'/contact/{self.contact.pk}', {'address_street': 'Rua B', 'address_city': 'Palhoça', 'address_state': 'SC'})
        self.assertEqual((r.json()['address_street'], r.json()['address_city'], r.json()['address_state']), ('Rua B', 'Palhoça', 'SC'))
