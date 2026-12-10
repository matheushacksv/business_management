from datetime import date
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.test import TestCase
from ninja_jwt.tokens import AccessToken

from apps.companies.models import Company
from apps.finance import services
from apps.finance.models import Contact, Group, Transaction, TransactionType
from apps.users.models import Role, User


class ContactEndpointTests(TestCase):
    def setUp(self):
        user = User.objects.create_user(email='john@doe.com', password='Str@ngPassw8rd2026', role=Role.FINANCE)
        self.auth = {'Authorization': f'Bearer {AccessToken.for_user(user)}'}  # type:ignore
        self.acme = services.create_contact_service(
            name='Acme', company_name='Acme Ltda', document='81585365000127'
        )

    def post(self, data):
        return self.client.post(
            '/api/contact', data=data, content_type='application/json', headers=self.auth
        )

    def patch(self, contact_id, data):
        return self.client.patch(
            f'/api/contact/{contact_id}', data=data, content_type='application/json', headers=self.auth
        )

    # Auth

    def test_requires_authentication(self):
        self.assertEqual(self.client.get('/api/contact').status_code, 401)

    # Create

    def test_customer_requires_document_email_and_address(self):
        r = self.post({'name': 'Cliente', 'kind': 'customer', 'email': 'c@x.com'})
        self.assertEqual(r.status_code, 400)
        self.assertIn('CPF/CNPJ', r.content.decode())
        r = self.post({'name': 'Cliente', 'kind': 'customer', 'document': '529.982.247-25', 'email': 'c@x.com',
                       'postal_code': '90000-000', 'address_number': '10', 'address_district': 'Centro'})
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(r.json()['postal_code'], '90000000')

    def test_create_contact_with_name_only(self):
        response = self.post({'name': 'John Doe'})

        self.assertEqual(response.status_code, 201)
        data = response.json()
        self.assertEqual(data['name'], 'John Doe')
        self.assertEqual(data['document'], '')
        self.assertTrue(Contact.objects.filter(pk=data['id']).exists())

    def test_create_contact_full(self):
        response = self.post({
            'name': 'Mary', 'company_name': 'Mary Co', 'document': '11.222.333/0001-81',
            'email': 'Mary@Co.com', 'phone': '11 98888-7777',
        })

        self.assertEqual(response.status_code, 201)
        data = response.json()
        self.assertEqual(data['document'], '11222333000181')
        self.assertEqual(data['email'], 'mary@co.com')

    def test_create_contact_with_state_registration(self):
        response = self.post({'name': 'Mary', 'document': '11.222.333/0001-81', 'state_registration': ' 123.abc/456-def '})

        self.assertEqual(response.status_code, 201, response.content)
        self.assertEqual(response.json()['state_registration'], '123ABC456DEF')
        self.assertFalse(response.json()['no_state_registration'])
        detail = self.client.get(f'/api/contact/{response.json()["id"]}', headers=self.auth).json()
        listed = self.client.get('/api/contact?search=mary', headers=self.auth).json()[0]
        self.assertEqual((detail['state_registration'], detail['no_state_registration']), ('123ABC456DEF', False))
        self.assertEqual((listed['state_registration'], listed['no_state_registration']), ('123ABC456DEF', False))

    def test_create_contact_without_name_returns_422(self):
        self.assertEqual(self.post({'company_name': 'No name'}).status_code, 422)

    def test_create_contact_with_invalid_email_returns_422(self):
        self.assertEqual(self.post({'name': 'John', 'email': 'not-an-email'}).status_code, 422)

    def test_create_duplicated_document_returns_400(self):
        response = self.post({'name': 'Acme 2', 'document': '81.585.365/0001-27'})

        self.assertEqual(response.status_code, 400)

    # List

    def test_list_contacts(self):
        mary = services.create_contact_service(name='Mary')

        response = self.client.get('/api/contact', headers=self.auth)

        self.assertEqual(response.status_code, 200)
        self.assertCountEqual([c['id'] for c in response.json()], [self.acme.pk, mary.pk])

    def test_search_contacts(self):
        services.create_contact_service(name='Mary')

        response = self.client.get('/api/contact?search=acme', headers=self.auth)

        self.assertEqual(response.status_code, 200)
        self.assertEqual([c['id'] for c in response.json()], [self.acme.pk])

    # Get

    def test_get_contact(self):
        response = self.client.get(f'/api/contact/{self.acme.pk}', headers=self.auth)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['company_name'], 'Acme Ltda')

    def test_get_non_existing_contact_returns_404(self):
        self.assertEqual(self.client.get('/api/contact/999999', headers=self.auth).status_code, 404)

    # Update

    def test_update_contact_keeps_other_fields(self):
        response = self.patch(self.acme.pk, {'phone': '11 97777-6666'})

        self.assertEqual(response.status_code, 200)
        self.acme.refresh_from_db()
        self.assertEqual(self.acme.phone, '11 97777-6666')
        self.assertEqual(self.acme.name, 'Acme')
        self.assertEqual(self.acme.document, '81585365000127')

    def test_update_contact_with_null_does_not_change_field(self):
        response = self.patch(self.acme.pk, {'name': None})

        self.assertEqual(response.status_code, 200)
        self.acme.refresh_from_db()
        self.assertEqual(self.acme.name, 'Acme')

    def test_update_contact_clear_document(self):
        response = self.patch(self.acme.pk, {'document': ''})

        self.assertEqual(response.status_code, 200)
        self.acme.refresh_from_db()
        self.assertEqual(self.acme.document, '')

    def test_incomplete_customer_can_be_updated_without_completing_the_form(self):
        contact = Contact.objects.create(name='Incomplete', kind='customer', email='c@x.com')

        services.update_contact_service(contact_id=contact.pk, phone='11999990000')

        contact.refresh_from_db()
        self.assertEqual(contact.phone, '11999990000')
        self.assertEqual(services.customer_missing(contact), ['CPF/CNPJ', 'CEP', 'número', 'bairro'])
        self.assertEqual(services.customer_missing(self.acme), [])  # suppliers have no required customer fields

    def test_customer_cannot_clear_a_required_field_that_was_filled(self):
        contact = services.create_contact_service(
            name='Complete', kind='customer', document='529.982.247-25', email='c@x.com',
            postal_code='90000-000', address_number='10', address_district='Centro')

        with self.assertRaisesMessage(ValidationError, 'Cliente sem CPF/CNPJ'):
            services.update_contact_service(contact_id=contact.pk, document='')

        contact.refresh_from_db()
        self.assertEqual(contact.document, '52998224725')

    def test_supplier_cannot_become_an_incomplete_customer(self):
        with self.assertRaisesMessage(ValidationError, 'Cliente sem e-mail, CEP, número, bairro'):
            services.update_contact_service(contact_id=self.acme.pk, kind='customer')

        self.acme.refresh_from_db()
        self.assertEqual(self.acme.kind, 'supplier')

    def test_update_state_registration_keeps_fields_consistent(self):
        response = self.patch(self.acme.pk, {'state_registration': ' abc.123 '})
        self.assertEqual((response.json()['state_registration'], response.json()['no_state_registration']), ('ABC123', False))

        response = self.patch(self.acme.pk, {'no_state_registration': True})
        self.assertEqual((response.json()['state_registration'], response.json()['no_state_registration']), ('', True))

        response = self.patch(self.acme.pk, {'state_registration': 'x-9'})
        self.assertEqual((response.json()['state_registration'], response.json()['no_state_registration']), ('X9', False))

        response = self.patch(self.acme.pk, {'state_registration': 'abc', 'no_state_registration': True})
        self.assertEqual((response.json()['state_registration'], response.json()['no_state_registration']), ('', True))

    def test_update_contact_to_existing_document_returns_400(self):
        other = services.create_contact_service(name='Other', document='11222333000181')

        response = self.patch(other.pk, {'document': '81585365000127'})

        self.assertEqual(response.status_code, 400)

    def test_update_contact_with_invalid_email_returns_422(self):
        self.assertEqual(self.patch(self.acme.pk, {'email': 'nope'}).status_code, 422)

    def test_update_non_existing_contact_returns_404(self):
        self.assertEqual(self.patch(999999, {'name': 'X'}).status_code, 404)

    # Delete

    def test_delete_contact(self):
        response = self.client.delete(f'/api/contact/{self.acme.pk}', headers=self.auth)

        self.assertEqual(response.status_code, 204)
        self.assertFalse(Contact.objects.filter(pk=self.acme.pk).exists())

    def test_delete_non_existing_contact_returns_404(self):
        self.assertEqual(self.client.delete('/api/contact/999999', headers=self.auth).status_code, 404)

    def test_delete_contact_in_use_returns_400(self):
        subgroup = services.create_subgroup_service(name='Rent', group=Group.FIXED_COSTS)
        company = Company.objects.create(name='Test Company', cnpj='81585365000127')
        Transaction.objects.create(
            company=company, subgroup=subgroup, contact=self.acme, date=date(2026, 1, 10),
            amount=Decimal('100.00'), type=TransactionType.OUTFLOW,
        )

        response = self.client.delete(f'/api/contact/{self.acme.pk}', headers=self.auth)

        self.assertEqual(response.status_code, 400)
        self.assertTrue(Contact.objects.filter(pk=self.acme.pk).exists())
