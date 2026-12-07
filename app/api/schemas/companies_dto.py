from decimal import Decimal

from ninja import ModelSchema, Schema
from pydantic import Field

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

class CompanyOut(ModelSchema):
    class Meta:
        model = Company
        fields = ['id', 'name', 'cnpj', 'initial_balance', 'tax_rate', 'pipedrive_label', 'contract_qualification', 'contract_city']
