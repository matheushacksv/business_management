import base64
import binascii
import json
import re
import uuid
from pathlib import PurePath

from django.core.exceptions import ValidationError
from django.core.files.base import ContentFile
from django.core.files.uploadedfile import UploadedFile
from django.db import transaction

from apps.proposals.models import Presentation, PresentationMedia
from apps.users.models import User

MAX_STATE_BYTES = 3 * 1024 * 1024
MAX_MEDIA_BYTES = 50 * 1024 * 1024
MAX_IMPORT_BYTES = 60 * 1024 * 1024
MEDIA_TYPES = {
    'image/jpeg': '.jpg', 'image/png': '.png', 'image/webp': '.webp', 'image/gif': '.gif',
    'video/mp4': '.mp4', 'video/webm': '.webm',
}
MEDIA_URL = '/api/proposals/media/'

_STATE_SCRIPT = re.compile(r'<script\b[^>]*\bid=["\']state["\'][^>]*>(.*?)</script>', re.DOTALL | re.IGNORECASE)
_DATA_URL = re.compile(r'data:([\w.+-]+/[\w.+-]+)[^,]*;base64,(.*)', re.DOTALL | re.IGNORECASE)


def _is_data_url(value) -> bool:
    return isinstance(value, str) and value.lstrip()[:5].lower() == 'data:'


def validate_state(state) -> None:
    if not isinstance(state, dict) or not isinstance(state.get('tabs'), list) or not state['tabs']:
        raise ValidationError('A apresentação precisa ter ao menos uma aba')
    if not isinstance(state.get('pool'), dict):
        raise ValidationError('Estado inválido: pool ausente')
    if any(_is_data_url(v) for v in state['pool'].values()):
        raise ValidationError('Envie as mídias pelo upload')
    if len(json.dumps(state, ensure_ascii=False).encode()) > MAX_STATE_BYTES:
        raise ValidationError(f'Apresentação grande demais (máx. {MAX_STATE_BYTES // (1024 * 1024)} MB)')


def _store_media(content: bytes, content_type: str) -> PresentationMedia:
    # Random stored name: never trust the client's file name as a path
    name = f'{uuid.uuid4().hex}{MEDIA_TYPES[content_type]}'
    return PresentationMedia.objects.create(file=ContentFile(content, name=name), content_type=content_type)


def media_url(media: PresentationMedia) -> str:
    return f'{MEDIA_URL}{media.pk}'


def upload_media_service(*, file: UploadedFile) -> str:
    # ponytail: trusts the declared content type (allowlisted); sniff the bytes (python-magic) if untrusted users ever upload
    content_type = (file.content_type or '').lower()
    if content_type not in MEDIA_TYPES:
        raise ValidationError('Tipo de arquivo não permitido')
    if not file.size or file.size > MAX_MEDIA_BYTES:
        raise ValidationError(f'Arquivo vazio ou maior que {MAX_MEDIA_BYTES // (1024 * 1024)} MB')
    return media_url(_store_media(file.read(), content_type))


def list_presentations_service():
    return Presentation.objects.only('id', 'title', 'updated_at')


def get_presentation_service(*, presentation_id: int) -> Presentation:
    return Presentation.objects.get(pk=presentation_id)


def get_media_service(*, media_id: int) -> PresentationMedia:
    return PresentationMedia.objects.get(pk=media_id)


def duplicate_presentation_service(*, user: User, presentation_id: int) -> Presentation:
    source = get_presentation_service(presentation_id=presentation_id)
    return Presentation.objects.create(  # media is shared: same URLs
        title=f'{source.title[:110]} (cópia)', state=source.state, updated_by=user,
    )


def update_presentation_service(*, user: User, presentation_id: int, title: str | None, state: dict | None) -> Presentation:
    presentation = get_presentation_service(presentation_id=presentation_id)
    if title is not None:
        presentation.title = title
    if state is not None:
        validate_state(state)
        presentation.state = state
    presentation.updated_by = user
    presentation.save()
    return presentation


def delete_presentation_service(*, presentation_id: int) -> None:
    # ponytail: media files stay (duplicates may share them); add a sweep of unreferenced media if storage grows
    get_presentation_service(presentation_id=presentation_id).delete()


def _decode_pool_item(pool_id: str, value) -> tuple[bytes, str]:
    match = _DATA_URL.fullmatch(value.strip()) if isinstance(value, str) else None
    content_type = match.group(1).lower() if match else ''
    if content_type not in MEDIA_TYPES:
        raise ValidationError(f'Mídia "{pool_id}": tipo não permitido')
    try:
        content = base64.b64decode(match.group(2), validate=True)
    except (binascii.Error, ValueError):
        raise ValidationError(f'Mídia "{pool_id}": conteúdo inválido') from None
    if not content or len(content) > MAX_MEDIA_BYTES:
        raise ValidationError(f'Mídia "{pool_id}": vazia ou maior que {MAX_MEDIA_BYTES // (1024 * 1024)} MB')
    return content, content_type


def import_presentation_service(*, user: User, file: UploadedFile) -> Presentation:
    """Reads the `#state` JSON of a presentation HTML and moves its data-URL media to storage.

    The HTML is only parsed as text: its scripts are never stored or executed.
    """
    if not (file.name or '').lower().endswith(('.html', '.htm')):
        raise ValidationError('Envie um arquivo .html')
    if file.size > MAX_IMPORT_BYTES:
        raise ValidationError(f'Arquivo maior que {MAX_IMPORT_BYTES // (1024 * 1024)} MB')
    match = _STATE_SCRIPT.search(file.read().decode('utf-8', errors='replace'))
    try:
        state = json.loads(match.group(1)) if match else None
    except ValueError:
        state = None
    if not isinstance(state, dict) or not isinstance(state.get('pool'), dict):
        raise ValidationError('Arquivo sem apresentação reconhecível')

    decoded = {pool_id: _decode_pool_item(pool_id, value) for pool_id, value in state['pool'].items()}
    meta = state.get('meta') if isinstance(state.get('meta'), dict) else {}
    title = str(meta.get('title') or '').strip() or PurePath(file.name).stem
    with transaction.atomic():
        state['pool'] = {pool_id: media_url(_store_media(*item)) for pool_id, item in decoded.items()}
        validate_state(state)
        return Presentation.objects.create(title=title[:120], state=state, updated_by=user)
