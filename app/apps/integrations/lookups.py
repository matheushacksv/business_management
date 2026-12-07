"""Public registries the customer form relies on: check digits, the Receita (BrasilAPI) and the CEP (ViaCEP)."""

import json
import re
import unicodedata
import urllib.error
import urllib.request

from django.core.exceptions import ValidationError

TIMEOUT = 8


def _check_digit(digits: str, weights: list[int]) -> str:
    rest = sum(int(d) * w for d, w in zip(digits, weights)) % 11
    return str(0 if rest < 2 else 11 - rest)


def valid_cpf(cpf: str) -> bool:
    if len(cpf) != 11 or not cpf.isdigit() or len(set(cpf)) == 1:
        return False
    first = _check_digit(cpf[:9], list(range(10, 1, -1)))
    return cpf[9] == first and cpf[10] == _check_digit(cpf[:9] + first, list(range(11, 1, -1)))


def valid_cnpj(cnpj: str) -> bool:
    if len(cnpj) != 14 or not cnpj.isdigit() or len(set(cnpj)) == 1:
        return False
    first = _check_digit(cnpj[:12], [5, 4, 3, 2, 9, 8, 7, 6, 5, 4, 3, 2])
    return cnpj[12] == first and cnpj[13] == _check_digit(cnpj[:12] + first, [6, 5, 4, 3, 2, 9, 8, 7, 6, 5, 4, 3, 2])


def plain(text: str) -> str:
    """Case and accent insensitive form of a name, for comparisons."""
    return ' '.join(unicodedata.normalize('NFKD', text).encode('ascii', 'ignore').decode().lower().split())


def _get(url: str) -> dict | None:
    """JSON of the URL; None when the service is down or answers nonsense; {} when it says 404."""
    req = urllib.request.Request(url, headers={'User-Agent': 'gestao-empresarial'})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            data = json.loads(r.read() or b'{}')
    except urllib.error.HTTPError as e:
        return {} if e.code in (400, 404) else None
    except (urllib.error.URLError, TimeoutError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def lookup_cnpj(cnpj: str) -> dict | None:
    """The company on the Receita: {name, address, partners: [{name, cpf_digits}]}, None when BrasilAPI is unavailable.
    Raises ValidationError when the CNPJ does not exist or is not active."""
    data = _get(f'https://brasilapi.com.br/api/cnpj/v1/{cnpj}')
    if data is None:
        return None
    if not data:
        raise ValidationError('CNPJ não encontrado na Receita')
    status = str(data.get('descricao_situacao_cadastral') or '').strip()
    if status.upper() != 'ATIVA':
        raise ValidationError(f'CNPJ com situação cadastral {status.lower() or "desconhecida"} na Receita')
    return {
        'name': data.get('razao_social') or '',
        'address': {'postal_code': re.sub(r'\D', '', str(data.get('cep') or '')), 'street': data.get('logradouro') or '',
                    'number': data.get('numero') or '', 'complement': data.get('complemento') or '',
                    'district': data.get('bairro') or '', 'city': data.get('municipio') or '', 'state': data.get('uf') or ''},
        # the Receita masks the CPF: "***123456**" keeps digits 4 to 9
        'partners': [{'name': p.get('nome_socio') or '', 'cpf_digits': re.sub(r'\D', '', str(p.get('cnpj_cpf_do_socio') or ''))}
                     for p in data.get('qsa') or [] if isinstance(p, dict)],
    }


def lookup_cep(cep: str) -> dict:
    found = _get(f'https://viacep.com.br/ws/{cep}/json/')
    if found is None:
        raise ValidationError('Não foi possível consultar o CEP: tente de novo')
    if found.get('erro') or not found.get('localidade'):
        raise ValidationError('CEP não encontrado')
    return {'street': found.get('logradouro', ''), 'district': found.get('bairro', ''),
            'city': found['localidade'], 'state': found.get('uf', '')}
