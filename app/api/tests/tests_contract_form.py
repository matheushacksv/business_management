import base64
import io
import json
import urllib.error
from datetime import date
from decimal import Decimal
from unittest.mock import patch

from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.test import TestCase, override_settings

from api.tests.tests_asaas import FakeAsaas
from api.tests.tests_attachment import MEMORY_STORAGES
from api.tests.tests_contract import ContractBase, SignersBase, SignersZapSign
from api.tests.tests_integrations import DEAL
from api.tests.tests_zapsign import Response
from apps.companies.models import Company
from apps.finance import services as finance
from apps.finance.models import Contact, ContactPartner, Group, SalePart
from apps.integrations import openwa
from apps.integrations.models import AsaasConfig, PipedriveConfig, WebhookEvent, WhatsAppConfig, ZapSignConfig
from apps.sales.models import ContractForm, ContractSignature, ContractTemplate, Sale, SaleContract, SignatureStatus

CNPJ = '11222333000181'
RECEITA = {
    'razao_social': 'CLIENTE DA RECEITA LTDA', 'descricao_situacao_cadastral': 'ATIVA', 'cep': '88495000',
    'logradouro': 'RUA DA RECEITA', 'numero': '10', 'complemento': '', 'bairro': 'CENTRO', 'municipio': 'GAROPABA', 'uf': 'SC',
    'qsa': [{'nome_socio': 'MARIA SOUZA', 'cnpj_cpf_do_socio': '***456789**'}],
}


def http_error(url, code, body):
    return urllib.error.HTTPError(url, code, 'Error', {}, io.BytesIO(json.dumps(body).encode()))


class FakeNet(SignersZapSign):
    """ZapSign (one signer per request), OpenWA, BrasilAPI and ViaCEP: nothing leaves the machine."""

    def __init__(self):
        super().__init__()
        self.sent, self.checks = [], []  # OpenWA: (session, chatId, text, headers); checked numbers
        self.cnpj = RECEITA  # dict, 404 / 'down'
        self.registered = None  # None: every number exists; else the set of numbers that do
        self.openwa_error = None  # (status, body)

    def __call__(self, req, timeout=None):
        url = req.full_url
        if 'brasilapi.com.br' in url:
            if self.cnpj == 'down':
                raise urllib.error.URLError('down')
            if self.cnpj == 404:
                raise http_error(url, 404, {'message': 'CNPJ não encontrado'})
            return Response(self.cnpj)
        if 'viacep.com.br' in url:
            return Response({'logradouro': 'Rua das Flores', 'bairro': 'Centro', 'localidade': 'Garopaba', 'uf': 'SC'})
        if 'openwa:2785' in url:
            if self.openwa_error:
                raise http_error(url, *self.openwa_error)
            path = url.split('/api/sessions/', 1)[1]
            session, rest = path.split('/', 1)
            if rest.startswith('contacts/check/'):
                number = rest.rsplit('/', 1)[1]
                self.checks.append(number)
                exists = self.registered is None or number in self.registered
                return Response({'number': number, 'exists': exists, 'whatsappId': f'{number}@c.us' if exists else None})
            body = json.loads(req.data)
            self.sent.append((session, body['chatId'], body['text'], dict(req.header_items())))
            return Response({'id': 'm1'})
        return super().__call__(req, timeout)


def configure_whatsapp(**fields):
    defaults = {'api_key': 'secret-key', 'form_session': 'suporte', 'signature_session': 'assinatura', 'group_session': 'grupo',
                'review_group': '120363@g.us'}
    WhatsAppConfig.objects.update_or_create(pk=1, defaults={**defaults, **fields})


@override_settings(STORAGES=MEMORY_STORAGES)
class FormBase(SignersBase):
    """The sale of a company with two partners (Maria with phone, João without) and a ready contract."""

    def setUp(self):
        super().setUp()
        cache.clear()
        self.net = FakeNet()
        patcher = patch('urllib.request.urlopen', self.net)
        patcher.start()
        self.addCleanup(patcher.stop)
        ContactPartner.objects.filter(pk=self.partner.pk).update(phone='(11) 99888-7777')
        ZapSignConfig.objects.create(pk=1, api_token='t', webhook_token='s', send_email=True, require_selfie=False, email_code=False)
        configure_whatsapp()

    def form(self):
        return ContractForm.objects.get_or_create(sale=self.sale2, defaults={'created_by': self.admin})[0]

    def post_form(self, token, **over):
        return self.client.post(f'/api/public/contract-form/{token}', data=json.dumps(self.payload(**over)), content_type='application/json')

    def payload(self, **over):
        data = {
            'kind': 'company', 'name': 'Cliente da Receita Ltda', 'document': CNPJ, 'email': 'novo@cliente.com', 'phone': '11912345678',
            'postal_code': '88495000', 'address_street': 'Rua Nova', 'address_number': '20', 'address_complement': 'Sala 1',
            'address_district': 'Centro', 'address_city': 'Garopaba', 'address_state': 'sc',
            'state_registration': '123.456.789-0', 'no_state_registration': False,
            'partners': [{'name': 'Maria Souza', 'cpf': '12345678909', 'nationality': 'brasileira', 'marital_status': 'casado(a)',
                          'address': 'Rua A, 1', 'email': 'maria@test.com', 'phone': '11998887777'}],
        }
        return {**data, **over}

    def errors(self, response):
        self.assertEqual(response.status_code, 422, response.content)
        return response.json()['errors']

    def notices(self):
        return [s for s in self.net.sent if s[1] == '120363@g.us']


class ConfigTests(FormBase):
    def test_defaults_are_on_and_the_key_is_never_returned(self):
        WhatsAppConfig.objects.all().delete()
        body = self.api('get', '/integrations/whatsapp').json()
        self.assertTrue(body['auto_form'] and body['auto_signature'])
        self.assertEqual(body['base_url'], 'http://openwa:2785')
        r = self.api('put', '/integrations/whatsapp', {**{k: v for k, v in body.items() if k != 'has_key'}, 'api_key': 'top-secret'})
        self.assertEqual(r.status_code, 200, r.content)
        self.assertTrue(r.json()['has_key'])
        self.assertNotIn('top-secret', r.content.decode())
        self.assertNotIn('top-secret', self.api('get', '/integrations/whatsapp').content.decode())
        self.assertEqual(WhatsAppConfig.get().api_key, 'top-secret')
        self.api('put', '/integrations/whatsapp', {**{k: v for k, v in body.items() if k != 'has_key'}, 'api_key': None})
        self.assertEqual(WhatsAppConfig.get().api_key, 'top-secret')  # empty keeps it

    def test_send_test_shows_the_openwa_error(self):
        body = {'session': 'form', 'phone': '(11) 91234-5678'}
        self.assertEqual(self.api('post', '/integrations/whatsapp/test', body).status_code, 204)
        self.assertEqual(self.net.sent[-1][:2], ('suporte', '5511912345678@c.us'))
        self.net.openwa_error = (400, {'message': ['Session not active'], 'statusCode': 400})
        r = self.api('post', '/integrations/whatsapp/test', body)
        self.assertEqual(r.status_code, 400)
        self.assertIn('WhatsApp: Session not active', r.json()['detail'])


class FirstNameTests(TestCase):
    def test_first_name(self):
        from apps.sales.contract_form import first_name
        for name, expected in [('MATHEUS', 'Matheus'), ('Dr. Matheus Silva', 'Matheus'), ('M A T H E U S', 'Matheus'),
                               ('dra joão', 'João'), ('ANA-CLARA souza', 'Ana-Clara'), ('', '')]:
            self.assertEqual(first_name(name), expected, name)


class OpenWATests(FormBase):
    def test_send_text_request(self):
        openwa.send_text('suporte', '5511912345678@c.us', 'oi')
        session, chat, text, headers = self.net.sent[0]
        self.assertEqual((session, chat, text), ('suporte', '5511912345678@c.us', 'oi'))
        self.assertEqual(headers['X-api-key'], 'secret-key')

    def test_resolves_the_ninth_digit_both_ways(self):
        self.net.registered = {'551191234567'}  # old number: no 9 at WhatsApp
        self.assertEqual(openwa.chat_id_for_phone('suporte', '(11) 99123-4567'), '551191234567@c.us')
        self.assertEqual(self.net.checks, ['5511991234567', '551191234567'])
        self.net.registered, self.net.checks = {'5511991234567'}, []
        self.assertEqual(openwa.chat_id_for_phone('suporte', '1191234567'), '5511991234567@c.us')
        self.assertEqual(self.net.checks, ['551191234567', '5511991234567'])

    def test_unregistered_number_and_errors(self):
        self.net.registered = set()
        with self.assertRaisesMessage(ValidationError, 'não tem WhatsApp'):
            openwa.chat_id_for_phone('suporte', '11912345678')
        self.net.openwa_error = (401, {'message': 'Unauthorized'})
        with self.assertRaisesMessage(ValidationError, 'WhatsApp: Unauthorized'):
            openwa.send_text('suporte', 'x@c.us', 'oi')
        WhatsAppConfig.objects.filter(pk=1).update(api_key='')
        with self.assertRaisesMessage(ValidationError, 'WhatsApp não configurado'):
            openwa.send_text('suporte', 'x@c.us', 'oi')


class PublicAccessTests(FormBase):
    def test_unknown_token_is_404(self):
        self.assertEqual(self.client.get('/api/public/contract-form/nope').status_code, 404)
        self.assertEqual(self.post_form('nope').status_code, 404)

    def test_exposes_only_what_the_customer_needs(self):
        Contact.objects.filter(pk=self.contact.pk).update(state_registration='ABC123')
        r = self.client.get(f'/api/public/contract-form/{self.form().token}')
        self.assertEqual(r.status_code, 200)
        body = r.json()
        self.assertEqual(set(body), {'closed', 'company_name', 'plan_name', 'submitted', 'due_days', 'asks_due_day', 'kind', 'name', 'document', 'email', 'phone',
                                     'postal_code', 'address_street', 'address_number', 'address_complement', 'address_district',
                                     'address_city', 'address_state', 'state_registration', 'no_state_registration', 'partners'})
        self.assertEqual((body['company_name'], body['plan_name'], body['kind'], body['name']), ('A', 'Starter', 'company', 'Cliente Ltda'))
        self.assertEqual((body['state_registration'], body['no_state_registration']), ('ABC123', False))
        self.assertEqual({p['name'] for p in body['partners']}, {'Maria Souza', 'João Lima'})
        text = r.content.decode()
        for private in ('12000', 'Bônus', 'amount', 'commission'):
            self.assertNotIn(private, text)

    def test_closes_when_the_contract_goes_out_for_signature(self):
        token = self.form().token
        self.generate()
        self.assertEqual(self.api('post', f'/sale/{self.sale2.pk}/contract/signature', {}).status_code, 200)
        r = self.client.get(f'/api/public/contract-form/{token}')
        self.assertEqual((r.status_code, r.json()['closed'], r.json()['company_name']), (200, True, 'A'))
        self.assertEqual(self.post_form(token).status_code, 400)
        ContractSignature.objects.update(status=SignatureStatus.REVOKED)  # revoked: open again
        self.assertFalse(self.client.get(f'/api/public/contract-form/{token}').json()['closed'])

    def test_throttled(self):
        token = self.form().token
        codes = [self.client.get(f'/api/public/contract-form/{token}').status_code for _ in range(62)]
        self.assertEqual(codes[:60], [200] * 60)
        self.assertIn(429, codes[60:])

    def test_cnpj_and_cep_lookups(self):
        token = self.form().token
        r = self.client.post(f'/api/public/contract-form/{token}/cnpj', data={'document': CNPJ}, content_type='application/json')
        self.assertEqual((r.json()['checked'], r.json()['name'], r.json()['address']['street']), (True, 'CLIENTE DA RECEITA LTDA', 'RUA DA RECEITA'))
        self.net.cnpj = 404
        r = self.client.post(f'/api/public/contract-form/{token}/cnpj', data={'document': CNPJ}, content_type='application/json')
        self.assertEqual(r.status_code, 422)
        self.assertEqual(r.json()['errors']['document'], 'CNPJ não encontrado na Receita')
        r = self.client.get(f'/api/public/contract-form/{token}/cep/88495000')
        self.assertEqual(r.json(), {'street': 'Rua das Flores', 'district': 'Centro', 'city': 'Garopaba', 'state': 'SC'})


class SubmitTests(FormBase):
    def test_all_errors_come_at_once(self):
        bad = self.payload(document='11222333000182', email='sem-arroba', phone='123', partners=[
            {**self.payload()['partners'][0], 'cpf': '12345678900', 'email': 'x', 'marital_status': 'outro'}])
        errors = self.errors(self.post_form(self.form().token, **bad))
        self.assertEqual(errors['document'], 'CNPJ inválido')
        self.assertEqual(errors['email'], 'E-mail inválido')
        self.assertEqual(errors['phone'], 'Telefone inválido')
        self.assertEqual({k for k in errors if k.startswith('partners')},
                         {'partners.0.cpf', 'partners.0.email', 'partners.0.marital_status'})
        self.assertFalse(self.form().submitted_at)

    def test_person_cpf_digits(self):
        errors = self.errors(self.post_form(self.form().token, kind='person', document='12345678900', partners=[]))
        self.assertEqual(errors, {'document': 'CPF inválido'})

    def test_company_requires_ie_or_the_no_ie_flag(self):
        response = self.post_form(self.form().token, state_registration='', no_state_registration=False)

        self.assertEqual(self.errors(response)['state_registration'],
                         'Informe a inscrição estadual ou marque "Empresa sem Inscrição Estadual"')
        self.contact.refresh_from_db()
        self.assertEqual((self.contact.state_registration, self.contact.no_state_registration), ('', False))

    def test_company_ie_is_saved_uppercase_and_clean(self):
        response = self.post_form(self.form().token, state_registration=' 123.abc/456-def ')

        self.assertEqual(response.status_code, 204, response.content)
        self.contact.refresh_from_db()
        self.assertEqual((self.contact.state_registration, self.contact.no_state_registration), ('123ABC456DEF', False))

    def test_company_no_ie_flag_clears_the_ie(self):
        response = self.post_form(self.form().token, state_registration='123.456', no_state_registration=True)

        self.assertEqual(response.status_code, 204, response.content)
        self.contact.refresh_from_db()
        self.assertEqual((self.contact.state_registration, self.contact.no_state_registration), ('', True))

    def test_person_clears_both_state_registration_fields(self):
        response = self.post_form(self.form().token, kind='person', name='Fulano da Silva', document='12345678909',
                                  partners=[], state_registration='ABC123', no_state_registration=True)

        self.assertEqual(response.status_code, 204, response.content)
        self.contact.refresh_from_db()
        self.assertEqual((self.contact.state_registration, self.contact.no_state_registration), ('', False))

    def test_markup_and_letters_are_rejected(self):
        token = self.form().token
        self.assertEqual(self.post_form(token, name='<b>x</b>').status_code, 422)
        self.assertEqual(self.post_form(token, document='11.222.333/0001-81').status_code, 422)

    def test_cnpj_not_on_the_receita(self):
        self.net.cnpj = 404
        self.assertEqual(self.errors(self.post_form(self.form().token))['document'], 'CNPJ não encontrado na Receita')

    def test_inactive_cnpj(self):
        self.net.cnpj = {**RECEITA, 'descricao_situacao_cadastral': 'BAIXADA'}
        self.assertEqual(self.errors(self.post_form(self.form().token))['document'], 'CNPJ com situação cadastral baixada na Receita')

    def test_partner_cpf_that_contradicts_the_receita(self):
        partner = {**self.payload()['partners'][0], 'name': 'maria  souza', 'cpf': '98765432100'}
        errors = self.errors(self.post_form(self.form().token, partners=[partner]))  # visible digits 456789 vs 543210
        self.assertEqual(errors, {'partners.0.cpf': 'CPF não confere com o sócio na Receita'})

    def test_receita_down_accepts_with_a_warning(self):
        self.net.cnpj = 'down'
        form = self.form()
        self.assertEqual(self.post_form(form.token).status_code, 204)
        form.refresh_from_db()
        self.assertFalse(form.cnpj_checked)
        self.assertIn('CNPJ não verificado na Receita', form.notes)
        self.assertIn('⚠️ CNPJ não verificado na Receita', self.notices()[0][2])

    def test_submit_updates_the_customer_generates_the_contract_and_warns_the_group(self):
        form = self.form()
        partners = [*self.payload()['partners'], {**self.payload()['partners'][0], 'name': 'Pedro Novo', 'cpf': '52998224725', 'email': 'p@test.com'}]
        r = self.post_form(form.token, partners=partners)
        self.assertEqual(r.status_code, 204, r.content)
        contact = Contact.objects.get(pk=self.contact.pk)
        self.assertEqual((contact.company_name, contact.email, contact.phone, contact.address_street, contact.address_state),
                         ('Cliente da Receita Ltda', 'novo@cliente.com', '11912345678', 'Rua Nova', 'SC'))
        self.assertEqual(list(contact.partners.values_list('name', 'position')), [('Maria Souza', 1), ('Pedro Novo', 2)])  # João replaced
        form.refresh_from_db()
        self.assertTrue(form.submitted_at and form.cnpj_checked)
        self.assertIn('Rua Nova', SaleContract.objects.get(sale=self.sale2).html)
        (session, chat, text, _), = self.notices()
        self.assertEqual(session, 'grupo')
        self.assertTrue(text.startswith('Contrato completo, verifique antes de enviar.'))
        for part in ('Cliente da Receita Ltda', 'Starter', f'/sales?sale={self.sale2.pk}', '⚠️ Sócio Pedro Novo não consta no quadro societário'):
            self.assertIn(part, text)
        self.assertNotIn('Contrato não gerado', text)

    @patch('django.utils.timezone.localdate', lambda *a: date(2026, 12, 1))
    def test_submit_completed_customer_data_creates_pending_asaas_charges(self):
        self.method('PARCELADO NO ASAAS')
        Contact.objects.filter(pk=self.contact.pk).update(
            document='', postal_code='', address_number='', address_district='')  # as imported from Pipedrive
        self.tx('500', date(2026, 11, 20), part=SalePart.DOWN_PAYMENT)  # overdue: its warning goes to the review
        tx = self.tx('12000', date(2026, 12, 10))
        AsaasConfig.objects.create(company=self.company, api_key='k', webhook_token='form-charges')
        fake = FakeAsaas(self.company.cnpj)
        form = self.form()

        with patch('apps.integrations.asaas.request', fake):
            response = self.post_form(form.token, due_day=15)

        self.assertEqual(response.status_code, 204, response.content)
        tx.refresh_from_db()
        self.assertTrue(tx.asaas_id and tx.asaas_url)
        payments = fake.made('POST', '/payments')
        self.assertEqual(len(payments), 1)
        self.assertEqual(payments[0][2]['dueDate'], '2026-12-15')  # the day chosen on the form
        self.assertEqual(fake.made('POST', '/customers')[0][2]['cpfCnpj'], CNPJ)
        self.assertIn('⚠️ 1 parcela(s) vencida(s) sem cobrança no Asaas', self.notices()[0][2])

    def test_submit_with_all_receivables_charged_skips_asaas_and_adds_no_warning(self):
        self.method('PARCELADO NO ASAAS')
        self.sale2.receivables.all().delete()
        tx = self.tx('12000', date(2026, 12, 10))
        tx.asaas_id, tx.asaas_url = 'pay_existing', 'https://www.asaas.com/i/existing'
        tx.save(update_fields=['asaas_id', 'asaas_url'])
        AsaasConfig.objects.create(company=self.company, api_key='k', webhook_token='already-charged')
        fake = FakeAsaas(self.company.cnpj)
        form = self.form()

        with patch('apps.integrations.asaas.request', fake):
            response = self.post_form(form.token)

        self.assertEqual(response.status_code, 204, response.content)
        self.assertEqual(fake.calls, [])
        notice = self.notices()[0][2]
        self.assertNotIn('Nenhuma parcela a vencer sem cobrança', notice)
        self.assertNotIn('Cobranças no Asaas', notice)

    def test_generation_failure_goes_to_the_notice_not_to_the_customer(self):
        ContractTemplate.objects.all().delete()
        form = self.form()
        self.assertEqual(self.post_form(form.token).status_code, 204)
        self.assertFalse(SaleContract.objects.exists())
        self.assertIn('⚠️ Contrato não gerado: Faltam dados para gerar o contrato: modelo de contrato', self.notices()[0][2])

    def test_notice_failure_is_not_shown_to_the_customer(self):
        self.net.openwa_error = (500, {'message': 'boom'})
        self.assertEqual(self.post_form(self.form().token).status_code, 204)
        WhatsAppConfig.objects.filter(pk=1).update(review_group='')
        self.net.openwa_error = None
        self.assertEqual(self.post_form(self.form().token).status_code, 204)
        self.assertFalse(self.notices())


class DeferredInstallmentsTests(FormBase):
    def setUp(self):
        super().setUp()
        self.sale2.receivables.all().delete()
        Sale.objects.filter(pk=self.sale2.pk).update(pipedrive_id=4321, installments_count=2)
        self.sale2.refresh_from_db()
        PipedriveConfig.objects.update_or_create(pk=1, defaults={'subgroup': self.revenue})
        patcher = patch('django.utils.timezone.localdate', lambda *a: date(2026, 12, 1))
        patcher.start()
        self.addCleanup(patcher.stop)

    def get(self):
        return self.client.get(f'/api/public/contract-form/{self.form().token}').json()

    def submit(self, **over):
        return self.post_form(self.form().token, **over)

    def test_submit_generates_and_charges_the_deferred_installments(self):
        down = self.tx('2000', date(2026, 12, 20), part=SalePart.DOWN_PAYMENT)
        down.asaas_id, down.asaas_url = 'pay_down', 'https://www.asaas.com/i/down'
        down.save(update_fields=['asaas_id', 'asaas_url'])
        self.method('PARCELADO NO ASAAS')
        AsaasConfig.objects.create(company=self.company, api_key='k', webhook_token='deferred-installments')
        fake = FakeAsaas(self.company.cnpj)
        self.assertTrue(self.get()['asks_due_day'])

        with patch('apps.integrations.asaas.request', fake):
            response = self.submit(due_day=15)

        self.assertEqual(response.status_code, 204, response.content)
        parcels = list(self.sale2.receivables.filter(sale_part=SalePart.INSTALLMENT).order_by('date', 'id'))
        self.assertEqual([(tx.amount, tx.date) for tx in parcels],
                         [(Decimal('5000'), date(2027, 1, 15)), (Decimal('5000'), date(2027, 2, 15))])
        self.assertTrue(all(tx.asaas_id for tx in parcels))
        payments = fake.made('POST', '/payments')
        self.assertEqual([c[2]['dueDate'] for c in payments], ['2027-01-15', '2027-02-15'])
        self.assertEqual([c[2]['value'] for c in payments], [5000.0, 5000.0])
        self.assertEqual(sum(tx.amount for tx in self.sale2.receivables.all()), Decimal('12000'))
        self.assertEqual(self.form().due_day, 15)

    def test_missing_due_day_does_not_generate_or_submit(self):
        response = self.submit()

        self.assertEqual(self.errors(response)['due_day'], 'Escolha um dos dias')
        self.assertFalse(self.sale2.receivables.exists())
        self.assertIsNone(self.form().submitted_at)

    def test_non_pipedrive_sale_without_receivables_does_not_await_installments(self):
        Sale.objects.filter(pk=self.sale2.pk).update(pipedrive_id=None)

        self.assertFalse(self.get()['asks_due_day'])

    def test_generation_failure_keeps_the_customer_data_and_warns_the_review(self):
        with patch('apps.sales.contract_form.generate_receivables_service',
                   side_effect=ValidationError('valor restante inválido')):
            response = self.submit(due_day=10)

        self.assertEqual(response.status_code, 204, response.content)
        self.contact.refresh_from_db()
        self.assertEqual((self.contact.company_name, self.contact.address_street), ('Cliente da Receita Ltda', 'Rua Nova'))
        form = self.form()
        self.assertEqual(form.due_day, 10)
        self.assertTrue(form.submitted_at)
        self.assertIn('Parcelas não geradas: valor restante inválido', form.notes)
        self.assertIn('⚠️ Parcelas não geradas: valor restante inválido', self.notices()[0][2])
        self.assertFalse(self.sale2.receivables.exists())


class SendFormTests(FormBase):
    def test_manual_send_creates_the_form_and_sends_the_link(self):
        r = self.api('post', f'/sale/{self.sale2.pk}/contract/form/send')
        self.assertEqual(r.status_code, 200, r.content)
        form = ContractForm.objects.get(sale=self.sale2)
        self.assertTrue(r.json()['sent_at'] and form.sent_at)
        session, chat, text, _ = self.net.sent[0]
        self.assertEqual((session, chat), ('suporte', '5511912345678@c.us'))
        self.assertIn(f'/c/{form.token}', text)
        self.assertIn('Fulano', text)

    def test_missing_phone_or_config(self):
        Contact.objects.filter(pk=self.contact.pk).update(phone='')
        self.assertIn('telefone', self.api('post', f'/sale/{self.sale2.pk}/contract/form/send').json()['detail'][0])
        Contact.objects.filter(pk=self.contact.pk).update(phone='11912345678')
        WhatsAppConfig.objects.filter(pk=1).update(api_key='')
        self.assertEqual(self.api('post', f'/sale/{self.sale2.pk}/contract/form/send').status_code, 400)
        self.assertFalse(self.net.sent)

    def test_status_and_copy_link(self):
        self.assertIsNone(self.api('get', f'/sale/{self.sale2.pk}/contract/form').json())
        token = self.api('post', f'/sale/{self.sale2.pk}/contract/form').json()['token']
        self.assertEqual(self.api('get', f'/sale/{self.sale2.pk}/contract/form').json()['token'], token)
        self.assertFalse(self.net.sent)

    def test_closed_form_is_not_sent_again(self):
        self.generate()
        self.api('post', f'/sale/{self.sale2.pk}/contract/signature', {})
        self.assertEqual(self.api('post', f'/sale/{self.sale2.pk}/contract/form/send').status_code, 400)


class AutoSendTests(FormBase):
    def create_sale(self, **over):
        body = {'company_id': self.company.pk, 'date': '2026-12-01', 'amount': '1000', 'contact_id': self.contact.pk, **over}
        r = self.api('post', '/sale', body)
        self.assertEqual(r.status_code, 201, r.content)
        return r.json()['id']

    def test_a_sale_created_in_the_system_sends_the_form(self):
        sale_id = self.create_sale()
        self.assertEqual([s[0] for s in self.net.sent], ['suporte'])
        self.assertTrue(ContractForm.objects.get(sale_id=sale_id).sent_at)

    def test_off_or_unconfigured_sends_nothing_and_never_fails(self):
        WhatsAppConfig.objects.filter(pk=1).update(auto_form=False)
        self.create_sale()
        WhatsAppConfig.objects.filter(pk=1).update(auto_form=True, api_key='')
        self.create_sale()
        WhatsAppConfig.objects.filter(pk=1).update(api_key='k', form_session='')
        self.create_sale()
        self.assertFalse(self.net.sent)

    def test_openwa_failure_does_not_break_the_sale(self):
        self.net.openwa_error = (500, {'message': 'down'})
        self.create_sale()
        self.assertEqual(Sale.objects.filter(amount=1000).count(), 1)

    def test_contact_set_later_sends_once(self):
        sale_id = self.create_sale(contact_id=None)
        self.assertFalse(self.net.sent)
        no_phone = Contact.objects.create(name='Sem telefone', document='')
        self.assertEqual(self.api('patch', f'/sale/{sale_id}', {'contact_id': no_phone.pk}).status_code, 200)
        self.assertFalse(self.net.sent)
        self.api('patch', f'/sale/{sale_id}', {'contact_id': self.contact.pk})
        self.api('patch', f'/sale/{sale_id}', {'contact_id': self.contact.pk, 'notes': 'x'})
        self.assertEqual(len(self.net.sent), 1)


    def test_editing_an_old_sale_without_changing_its_contact_sends_nothing(self):
        WhatsAppConfig.objects.filter(pk=1).update(auto_form=False)
        sale_id = self.create_sale()  # e.g. imported: no form ever went out
        WhatsAppConfig.objects.filter(pk=1).update(auto_form=True)
        r = self.api('patch', f'/sale/{sale_id}', {'contact_id': self.contact.pk, 'notes': 'plano preenchido'})
        self.assertEqual(r.status_code, 200, r.content)
        self.assertFalse(self.net.sent)
        self.assertFalse(ContractForm.objects.filter(sale_id=sale_id).exists())

    def test_contract_signed_outside_the_system_never_gets_the_form(self):
        sale_id = self.create_sale(contact_id=None)
        Sale.objects.filter(pk=sale_id).update(contract_signed_at='2026-07-10T13:00:00Z')  # signed before the system
        self.api('patch', f'/sale/{sale_id}', {'contact_id': self.contact.pk})
        self.assertFalse(self.net.sent)

        WhatsAppConfig.objects.filter(pk=1).update(auto_form=False)
        open_id = self.create_sale()
        from django.utils import timezone
        from apps.sales.contract_form import is_open
        form = ContractForm.objects.create(sale_id=open_id, token='tok-signed-later', created_by=self.admin)
        self.assertTrue(is_open(form))
        Sale.objects.filter(pk=open_id).update(contract_signed_at=timezone.now())
        self.assertFalse(is_open(form))  # a link sent by mistake stops working

class PipedriveSendTests(TestCase):
    def setUp(self):
        from apps.users.models import User
        self.admin = User.objects.create_superuser(email='admin@test.com', password='Str@ngPassw8rd2026')
        self.company = Company.objects.create(name='A', cnpj='81585365000127')
        self.subgroup = finance.create_subgroup_service(name='Assessorias', group=Group.OPERATING_REVENUE)
        from ninja_jwt.tokens import AccessToken
        creds = self.client.post('/api/integrations/pipedrive/credentials', headers={'Authorization': f'Bearer {AccessToken.for_user(self.admin)}'}).json()  # type:ignore
        self.basic = 'Basic ' + base64.b64encode(f'{creds["username"]}:{creds["password"]}'.encode()).decode()
        self.net = FakeNet()
        patcher = patch('urllib.request.urlopen', self.net)
        patcher.start()
        self.addCleanup(patcher.stop)
        configure_whatsapp()

    def post(self, **over):
        return self.client.post('/api/webhooks/pipedrive/deal', data={**DEAL, **over}, content_type='application/json',
                                headers={'Authorization': self.basic})

    def test_import_sends_the_form_once(self):
        self.assertEqual(self.post().json()['status'], 'processed')
        self.assertEqual([(s[0], s[1]) for s in self.net.sent], [('suporte', '5551999990000@c.us')])
        self.post()  # the same deal again: ignored
        self.assertEqual(len(self.net.sent), 1)

    def test_incomplete_customer_waits_for_the_form_before_asaas_charges(self):
        PipedriveConfig.objects.update(subgroup=self.subgroup)
        AsaasConfig.objects.create(company=self.company, api_key='k', webhook_token='pipedrive-incomplete')

        with patch('apps.integrations.asaas.request') as request:
            result = self.post(
                client_document='', client_postal_code='', client_address_number='', client_district='',
                first_installment_date='2027-01-10').json()

        self.assertEqual(result['status'], 'processed', result)
        self.assertIn('Cobranças no Asaas aguardando o formulário do cliente', result['message'])
        sale = Sale.objects.get()
        self.assertEqual(finance.customer_missing(sale.contact), ['CPF/CNPJ', 'CEP', 'número', 'bairro'])
        self.assertEqual(sale.receivables.count(), 10)
        self.assertTrue(ContractForm.objects.get(sale=sale).sent_at)
        self.assertEqual([(s[0], s[1]) for s in self.net.sent], [('suporte', '5551999990000@c.us')])
        request.assert_not_called()

    def test_import_never_fails_because_of_whatsapp(self):
        self.net.openwa_error = (500, {'message': 'down'})
        event = self.post().json()
        self.assertEqual(event['status'], 'processed')
        self.assertIn('Formulário do contrato não enviado', WebhookEvent.objects.get().message)
        self.assertEqual(Sale.objects.count(), 1)

    def test_switch_off_sends_nothing(self):
        WhatsAppConfig.objects.filter(pk=1).update(auto_form=False)
        self.assertEqual(self.post().json()['status'], 'processed')
        self.assertFalse(self.net.sent)


class SigningLinksTests(FormBase):
    def setUp(self):
        super().setUp()
        self.generate()

    def send(self):
        r = self.api('post', f'/sale/{self.sale2.pk}/contract/signature', {})
        self.assertEqual(r.status_code, 200, r.content)
        return r.json()

    def test_each_client_signer_gets_their_own_link(self):
        ContactPartner.objects.filter(pk=self.partner2.pk).update(phone='11977776666')
        body = self.send()
        self.assertEqual(body['warnings'], [])
        self.assertEqual([(s[0], s[1]) for s in self.net.sent], [('assinatura', '5511998887777@c.us'), ('assinatura', '5511977776666@c.us')])
        self.assertIn('Olá, Maria!', self.net.sent[0][2])
        self.assertIn('https://app.zapsign.com.br/verificar/0', self.net.sent[0][2])
        self.assertIn('https://app.zapsign.com.br/verificar/1', self.net.sent[1][2])  # João: the second signer

    def test_signer_without_phone_is_skipped_and_listed(self):
        body = self.send()  # João has no phone
        self.assertEqual(len(self.net.sent), 1)
        self.assertEqual(body['warnings'], ['Sem telefone, link não enviado a: João Lima'])

    def test_person_client_uses_the_contact_phone(self):
        Contact.objects.filter(pk=self.contact.pk).update(document='12345678909')
        self.generate()
        self.send()
        self.assertEqual([s[1] for s in self.net.sent], ['5511912345678@c.us'])

    def test_failure_is_a_warning_and_the_document_stands(self):
        self.net.openwa_error = (500, {'message': 'down'})
        body = self.send()
        self.assertEqual(body['status'], 'pending')
        self.assertTrue(ContractSignature.objects.filter(sale=self.sale2).exists())
        self.assertTrue(any('Maria Souza' in w and 'WhatsApp: down' in w for w in body['warnings']))

    def test_switch_off_sends_nothing(self):
        WhatsAppConfig.objects.filter(pk=1).update(auto_signature=False)
        self.assertEqual(self.send()['warnings'], [])
        self.assertFalse(self.net.sent)


class PartnerPhoneTests(ContractBase):
    def test_phone_is_saved_and_listed(self):
        r = self.api('post', f'/sale/{self.sale2.pk}/partners', {'name': 'Novo', 'cpf': '52998224725', 'phone': '11999990000'})
        self.assertEqual((r.status_code, r.json()['phone']), (201, '11999990000'))
        r = self.api('patch', f'/sale/{self.sale2.pk}/partners/{r.json()["id"]}', {'phone': '11988880000'})
        self.assertEqual(r.json()['phone'], '11988880000')
        self.assertIn('11988880000', [p['phone'] for p in self.api('get', f'/sale/{self.sale2.pk}/partners').json()])
