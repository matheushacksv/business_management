from decimal import Decimal

from typing import Literal

from ninja import ModelSchema, Schema
from pydantic import EmailStr, Field

from apps.companies.models import Company


class CompanyCreateDTO(Schema):
    name: str
    cnpj: str
    initial_balance: Decimal
    tax_rate: Decimal = Field(Decimal('10'), ge=0, le=100, max_digits=5, decimal_places=2)
    pipedrive_label: str = Field('', max_length=120)
    contract_qualification: str = ''
    contract_city: str = Field('', max_length=80)

class CompanyUpdateDTO(Schema):
    name: str | None = None
    cnpj: str | None = None
    initial_balance: Decimal | None = None
    tax_rate: Decimal | None = Field(None, ge=0, le=100, max_digits=5, decimal_places=2)
    pipedrive_label: str | None = Field(None, max_length=120)
    contract_qualification: str | None = None
    contract_city: str | None = Field(None, max_length=80)
    contract_client_selfie: bool | None = None
    contract_client_email_code: bool | None = None

class CompanyOut(ModelSchema):
    class Meta:
        model = Company
        fields = ['id', 'name', 'cnpj', 'initial_balance', 'tax_rate', 'pipedrive_label', 'contract_qualification', 'contract_city',
                  'contract_client_selfie', 'contract_client_email_code']


class ContractSignerIn(Schema):
    name: str = Field(min_length=1, max_length=160)
    email: EmailStr | Literal[''] = ''
    cpf: str = ''
    phone: str = Field('', max_length=20)
    require_selfie: bool = False
    email_code: bool = False


class ContractSignerOut(ContractSignerIn):
    id: int


class ContractSignersIO(Schema):
    contractor: ContractSignerIn | None = None
    witnesses: list[ContractSignerIn] = []


class ContractSignersOut(Schema):
    contractor: ContractSignerOut | None
    witnesses: list[ContractSignerOut]
