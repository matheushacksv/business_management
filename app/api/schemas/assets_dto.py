import datetime as dt
from decimal import Decimal

from ninja import ModelSchema, Schema
from pydantic import Field

from apps.assets.models import Asset, AssetStatus


class AssetFilters(Schema):
    q: str = ''
    category: str = ''
    responsible_id: int | None = None
    location: str = ''
    status: AssetStatus | None = None


class AssetIn(Schema):
    name: str = Field(min_length=1, max_length=120)
    category: str = Field('', max_length=60)
    model: str = Field('', max_length=200)
    purchase_date: dt.date | None = None
    value: Decimal = Field(Decimal('0'), ge=0, max_digits=14, decimal_places=2)
    responsible_id: int | None = None
    location: str = Field('', max_length=80)
    status: AssetStatus = AssetStatus.ACTIVE
    notes: str = ''


class AssetOut(ModelSchema):
    responsible_id: int | None
    responsible_name: str | None = Field(None, alias='responsible.name')

    class Meta:
        model = Asset
        fields = [
            'id', 'code', 'name', 'category', 'model', 'purchase_date', 'value', 'location', 'status', 'notes',
            'created_at', 'updated_at',
        ]


class AssetFacetsOut(Schema):
    categories: list[str]
    locations: list[str]


class AssetImportMessage(Schema):
    row: int
    message: str


class AssetImportOut(Schema):
    created: int
    updated: int
    warnings: list[AssetImportMessage]
    errors: list[AssetImportMessage]
