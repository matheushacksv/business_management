import re
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models import ProtectedError, QuerySet
from django.shortcuts import get_object_or_404

import pghistory

from apps.companies.models import Company, ContractSigner, SignerRole
from apps.users.models import User
from apps.users.permissions import CHANGE, CREATE, DELETE, check_permission


def normalize_cnpj(cnpj: str) -> str:
    return re.sub(r'[.\-/\s]', '', cnpj).upper()


def create_company_service(
    user: User, name: str, cnpj: str, initial_balance: Decimal, tax_rate: Decimal = Decimal('10'),
    pipedrive_label: str = '', contract_qualification: str = '', contract_city: str = '',
) -> Company:
    check_permission(user, 'companies', CREATE)
    cnpj = normalize_cnpj(cnpj)

    try:
        with transaction.atomic():
            return Company.objects.create(
                name=name.strip(), cnpj=cnpj, initial_balance=initial_balance, tax_rate=tax_rate,
                pipedrive_label=pipedrive_label.strip(), contract_qualification=contract_qualification.strip(),
                contract_city=contract_city.strip(),
            )
    except IntegrityError:
        raise ValidationError('Company with this CNPJ already exists')


def list_companies_service(user: User) -> QuerySet[Company]:
    if user.is_admin:
        return Company.objects.all()
    return user.companies.all()


def get_company_service(user: User, company_id: int) -> Company:
    return list_companies_service(user=user).get(pk=company_id)


def update_company_service(user: User, company_id: int, **fields) -> Company:
    check_permission(user, 'companies', CHANGE)
    company = get_object_or_404(Company, pk=company_id)
    if 'name' in fields:
        fields['name'] = fields['name'].strip()
    if 'cnpj' in fields:
        fields['cnpj'] = normalize_cnpj(fields['cnpj'])
    for field in ('pipedrive_label', 'contract_qualification', 'contract_city'):
        if field in fields:
            fields[field] = (fields[field] or '').strip()

    for field, value in fields.items():
        setattr(company, field, value)

    try:
        with transaction.atomic():
            company.save(update_fields=list(fields))
    except IntegrityError:
        raise ValidationError('Company with this CNPJ already exists')
    return company


def delete_company_service(user: User, company_id: int) -> None:
    check_permission(user, 'companies', DELETE)
    try:
        Company.objects.get(pk=company_id).delete()
    except ProtectedError:
        raise ValidationError('Company has linked records and cannot be deleted')
    except Company.DoesNotExist:
        raise Company.DoesNotExist

def get_contract_signers_service(user: User, company_id: int) -> dict:
    company = get_company_service(user=user, company_id=company_id)
    signers = list(company.contract_signers.all())
    return {'contractor': next((s for s in signers if s.role == SignerRole.CONTRACTOR), None),
            'witnesses': [s for s in signers if s.role == SignerRole.WITNESS]}


def set_contract_signers_service(user: User, company_id: int, contractor: dict | None, witnesses: list[dict]) -> dict:
    """Replaces the company's contract signers (contractor and witnesses) with the given ones."""
    check_permission(user, 'companies', CHANGE)
    company = get_company_service(user=user, company_id=company_id)
    rows = [(SignerRole.CONTRACTOR, contractor)] * bool(contractor) + [(SignerRole.WITNESS, w) for w in witnesses]
    signers = []
    for order, (role, fields) in enumerate(rows):
        fields = {**fields, 'name': fields['name'].strip(), 'email': fields['email'].strip().lower(),
                  'cpf': re.sub(r'\D', '', fields['cpf'])}
        if fields['cpf'] and len(fields['cpf']) != 11:
            raise ValidationError('CPF inválido')
        signers.append(ContractSigner(company=company, role=role, order=order, **fields))
    with transaction.atomic(), pghistory.context(user=user.pk):
        company.contract_signers.all().delete()
        ContractSigner.objects.bulk_create(signers)
    return get_contract_signers_service(user=user, company_id=company_id)
