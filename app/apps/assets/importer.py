import csv
import datetime as dt
import io
import re
import unicodedata
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

from django.core.exceptions import ValidationError
from openpyxl import load_workbook

from apps.assets.models import AssetStatus
from apps.sales.models import Salesperson

MAX_UPLOAD_SIZE = 20 * 1024 * 1024
MAX_VALUE = Decimal('999999999999.99')
CENT = Decimal('0.01')
PLACEHOLDERS = {'', '-', '--', '---'}
HEADERS = {
    'codigo': 'code',
    'item': 'name',
    'categoria': 'category',
    'marca/modelo': 'model',
    'modelo': 'model',
    'datadecompra': 'purchase_date',
    'valor(r$)': 'value',
    'valor': 'value',
    'responsavel': 'responsible',
    'localizacao': 'location',
    'status': 'status',
    'observacoes': 'notes',
}
TEXT_FIELDS = ('name', 'category', 'model', 'location', 'notes')
RESPONSIBLE_SEPARATOR = re.compile(r'[,/;]|\s+e\s+', re.IGNORECASE)
FIELD_LIMITS = {'name': (120, 'Item'), 'category': (60, 'Categoria'), 'model': (200, 'Marca/Modelo'),
                'location': (80, 'Localização')}


def normalize(value) -> str:
    text = unicodedata.normalize('NFKD', str(value or ''))
    return ' '.join(''.join(c for c in text if not unicodedata.combining(c)).casefold().split())


def _header(value) -> str:
    return ''.join(normalize(value).split())


def _text(value) -> str:
    if value is None:
        return ''
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    text = str(value).strip()
    return '' if text in PLACEHOLDERS else text


def _read_rows(file) -> list[list]:
    name = (file.name or '').lower()
    if file.size and file.size > MAX_UPLOAD_SIZE:
        raise ValidationError('Arquivo maior que 20 MB')
    file.seek(0)
    if name.endswith('.xlsx'):
        try:
            workbook = load_workbook(file, read_only=True, data_only=True)
            sheet = workbook.worksheets[0]
            rows = [list(row) for row in sheet.iter_rows(values_only=True)]
            workbook.close()
            return rows
        except Exception as exc:
            raise ValidationError('Não foi possível ler a planilha') from exc
    if name.endswith('.csv'):
        try:
            text = file.read().decode('utf-8-sig')
        except UnicodeDecodeError as exc:
            raise ValidationError('O CSV deve estar em UTF-8') from exc
        try:
            dialect = csv.Sniffer().sniff(text[:5000], delimiters=',;')
            return list(csv.reader(io.StringIO(text), dialect))
        except csv.Error:
            delimiter = ';' if text[:5000].count(';') > text[:5000].count(',') else ','
            return list(csv.reader(io.StringIO(text), delimiter=delimiter))
    raise ValidationError('Envie um arquivo .xlsx ou .csv')


def _code(value) -> str | None:
    text = _text(value)
    if not text:
        return None
    match = re.fullmatch(r'pat\s*(\d+)', text, flags=re.IGNORECASE)
    if not match:
        raise ValueError
    code = f'PAT {int(match.group(1)):04d}'
    if len(code) > 12:
        raise ValueError
    return code


def _date(value) -> dt.date | None:
    if isinstance(value, dt.datetime):
        return value.date()
    if isinstance(value, dt.date):
        return value
    text = _text(value)
    for fmt in ('%d/%m/%Y', '%Y-%m-%d'):
        try:
            return dt.datetime.strptime(text, fmt).date()
        except ValueError:
            pass
    return None


def _value(value) -> Decimal | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        if isinstance(value, (int, float, Decimal)):
            number = Decimal(str(value))
        else:
            text = re.sub(r'R\$', '', _text(value), flags=re.IGNORECASE).replace('\xa0', '').replace(' ', '')
            if not text or not re.fullmatch(r'[+-]?[\d.,]+', text):
                return None
            if ',' in text and '.' in text:
                text = text.replace('.', '').replace(',', '.') if text.rfind(',') > text.rfind('.') else text.replace(',', '')
            elif ',' in text:
                text = text.replace('.', '').replace(',', '.')
            elif text.count('.') > 1 or re.fullmatch(r'[+-]?\d{1,3}\.\d{3}', text):
                text = text.replace('.', '')
            number = Decimal(text)
        if not number.is_finite() or number < 0 or number > MAX_VALUE:
            return None
        return number.quantize(CENT, rounding=ROUND_HALF_UP)
    except (InvalidOperation, ValueError):
        return None


def parse_asset_file(file) -> dict:
    rows = _read_rows(file)
    header = rows[0] if rows else []
    columns = {}
    for index, value in enumerate(header):
        field = HEADERS.get(_header(value))
        if field and field not in columns:
            columns[field] = index
    if 'name' not in columns:
        raise ValidationError('A planilha precisa da coluna "Item"')

    salespeople = {normalize(person.name): person for person in Salesperson.objects.all()}
    statuses = {normalize(label): value for value, label in AssetStatus.choices}
    parsed, warnings, errors = [], [], []
    seen_codes = set()

    def cell(row, field):
        index = columns.get(field)
        return row[index] if index is not None and index < len(row) else None

    for number, row in enumerate(rows[1:], start=2):
        if not any(_text(value) for value in row):
            continue
        raw_code = _text(cell(row, 'code'))
        try:
            code = _code(raw_code)
        except ValueError:
            errors.append({'row': number, 'message': f'Código "{raw_code}" inválido'})
            continue
        if code:
            if code in seen_codes:
                errors.append({'row': number, 'message': 'Código repetido na planilha'})
                continue
            seen_codes.add(code)

        fields = {field: _text(cell(row, field)) for field in TEXT_FIELDS}
        if not fields['name']:
            errors.append({'row': number, 'message': 'Informe o Item'})
            continue
        too_long = next((label for field, (limit, label) in FIELD_LIMITS.items() if len(fields[field]) > limit), None)
        if too_long:
            errors.append({'row': number, 'message': f'{too_long} excede o tamanho máximo'})
            continue

        raw_date, raw_value = cell(row, 'purchase_date'), cell(row, 'value')
        fields['purchase_date'] = _date(raw_date)
        if _text(raw_date) and fields['purchase_date'] is None:
            warnings.append({'row': number, 'message': 'Data de compra inválida; campo deixado vazio'})
        fields['value'] = _value(raw_value)
        if fields['value'] is None:
            if _text(raw_value):
                warnings.append({'row': number, 'message': 'Valor inválido; definido como zero'})
            fields['value'] = Decimal('0')

        responsible_cell = _text(cell(row, 'responsible'))
        # a full-cell match wins, so a name containing a separator still resolves
        names = [responsible_cell] if normalize(responsible_cell) in salespeople else RESPONSIBLE_SEPARATOR.split(responsible_cell)
        fields['responsible_ids'] = []
        for name in filter(None, (name.strip() for name in names)):
            responsible = salespeople.get(normalize(name))
            if responsible:
                if responsible.pk not in fields['responsible_ids']:
                    fields['responsible_ids'].append(responsible.pk)
            else:
                warnings.append({'row': number, 'message': f'Responsável "{name}" não está na equipe'})

        status_name = _text(cell(row, 'status'))
        fields['status'] = statuses.get(normalize(status_name), AssetStatus.ACTIVE)
        if status_name and normalize(status_name) not in statuses:
            warnings.append({'row': number, 'message': f'Status "{status_name}" desconhecido; definido como Ativo'})
        parsed.append({'row': number, 'code': code, 'fields': fields})

    return {'rows': parsed, 'warnings': warnings, 'errors': errors}
