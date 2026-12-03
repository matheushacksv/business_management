import pghistory
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Q

from apps.assets.importer import parse_asset_file
from apps.assets.models import Asset
from apps.sales.models import Salesperson
from apps.users.models import User

TEXT_FIELDS = ('name', 'category', 'model', 'location', 'notes')


def _clean(fields: dict) -> dict:
    for field in TEXT_FIELDS:
        if field in fields and fields[field] is not None:
            fields[field] = fields[field].strip()
    if 'name' in fields and not fields['name']:
        raise ValidationError('Informe o Item')
    if fields.get('responsible_id') is not None:
        fields['responsible_id'] = Salesperson.objects.get(pk=fields['responsible_id']).pk
    return fields


def next_asset_code() -> str:
    codes = Asset.objects.filter(code__regex=r'^PAT [0-9]+$').values_list('code', flat=True)
    number = max((int(code[4:]) for code in codes), default=0) + 1
    return f'PAT {number:04d}'


def list_assets_service(*, q: str = '', category: str = '', responsible_id: int | None = None,
                        location: str = '', status: str | None = None):
    assets = Asset.objects.select_related('responsible')
    if q.strip():
        term = q.strip()
        assets = assets.filter(
            Q(code__icontains=term) | Q(name__icontains=term) | Q(model__icontains=term) | Q(notes__icontains=term),
        )
    if category:
        assets = assets.filter(category=category)
    if responsible_id is not None:
        assets = assets.filter(responsible_id=responsible_id)
    if location:
        assets = assets.filter(location=location)
    if status:
        assets = assets.filter(status=status)
    return assets


def get_asset_service(*, asset_id: int) -> Asset:
    return Asset.objects.select_related('responsible').get(pk=asset_id)


def create_asset_service(*, user: User, **fields) -> Asset:
    fields = _clean(fields)
    for attempt in range(2):
        try:
            with transaction.atomic(), pghistory.context(user=user.pk):
                asset = Asset.objects.create(code=next_asset_code(), **fields)
            return get_asset_service(asset_id=asset.pk)
        except IntegrityError as exc:
            if attempt:
                raise ValidationError('Não foi possível gerar o código patrimonial') from exc
    raise AssertionError('unreachable')


def update_asset_service(*, user: User, asset_id: int, **fields) -> Asset:
    asset = Asset.objects.get(pk=asset_id)
    for field, value in _clean(fields).items():
        setattr(asset, field, value)
    with transaction.atomic(), pghistory.context(user=user.pk):
        asset.save(update_fields=[*fields, 'updated_at'])
    return get_asset_service(asset_id=asset.pk)


def delete_asset_service(*, user: User, asset_id: int) -> None:
    with transaction.atomic(), pghistory.context(user=user.pk):
        Asset.objects.get(pk=asset_id).delete()


def asset_facets_service() -> dict:
    def values(field):
        return list(Asset.objects.exclude(**{field: ''}).order_by(field).values_list(field, flat=True).distinct())
    return {'categories': values('category'), 'locations': values('location')}


def import_assets_service(*, user: User, file) -> dict:
    parsed = parse_asset_file(file)
    result = {'created': 0, 'updated': 0, 'warnings': parsed['warnings'], 'errors': parsed['errors']}

    with pghistory.context(user=user.pk, source='assets_import'):
        for row in parsed['rows']:
            fields, code = row['fields'], row['code']
            for attempt in range(2):
                try:
                    with transaction.atomic():
                        asset = Asset.objects.filter(code=code).first() if code else None
                        if asset:
                            for field, value in fields.items():
                                setattr(asset, field, value)
                            asset.save(update_fields=[*fields, 'updated_at'])
                            result['updated'] += 1
                        else:
                            Asset.objects.create(code=code or next_asset_code(), **fields)
                            result['created'] += 1
                    break
                except IntegrityError:
                    if code or attempt:
                        result['errors'].append({'row': row['row'], 'message': 'Não foi possível salvar o código'})
                        break
    return result
