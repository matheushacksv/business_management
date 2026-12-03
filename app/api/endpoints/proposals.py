from django.http import FileResponse
from ninja import File, Router
from ninja.files import UploadedFile

from api.schemas.proposals_dto import MediaOut, PresentationImportOut, PresentationIn, PresentationListOut, PresentationOut
from apps.proposals import services
from apps.users.permissions import CHANGE, CREATE, DELETE, VIEW, has_permission, require_permission

router = Router(tags=['Proposals'])


@router.get('/proposals', response=list[PresentationListOut])
@require_permission('proposals', VIEW)
def list_presentations_endpoint(request):
    return services.list_presentations_service()


# Fixed paths first: they must not be read as a presentation id
@router.post('/proposals/import', response=PresentationImportOut)
@require_permission('proposals', CREATE)
def import_presentation_endpoint(request, file: File[UploadedFile]):
    return services.import_presentation_service(user=request.user, file=file)


@router.post('/proposals/media', response=MediaOut)
@require_permission('proposals', CHANGE)
def upload_media_endpoint(request, file: File[UploadedFile]):
    return {'url': services.upload_media_service(file=file)}


@router.get('/proposals/media/{media_id}')
@require_permission('proposals', VIEW)
def download_media_endpoint(request, media_id: int):
    # ponytail: no HTTP Range support; Safari video seeking may need it later
    media = services.get_media_service(media_id=media_id)
    response = FileResponse(media.file.open('rb'), content_type=media.content_type)
    response['Cache-Control'] = 'private, max-age=86400'
    return response


@router.get('/proposals/{presentation_id}', response=PresentationOut)
@require_permission('proposals', VIEW)
def get_presentation_endpoint(request, presentation_id: int):
    presentation = services.get_presentation_service(presentation_id=presentation_id)
    return {
        'id': presentation.pk, 'title': presentation.title, 'state': presentation.state,
        'can_edit': has_permission(request.user, 'proposals', CHANGE),
    }


@router.post('/proposals/{presentation_id}/duplicate', response={201: PresentationListOut})
@require_permission('proposals', CREATE)
def duplicate_presentation_endpoint(request, presentation_id: int):
    return 201, services.duplicate_presentation_service(user=request.user, presentation_id=presentation_id)


@router.put('/proposals/{presentation_id}', response=PresentationListOut)
@require_permission('proposals', CHANGE)
def update_presentation_endpoint(request, presentation_id: int, data: PresentationIn):
    return services.update_presentation_service(
        user=request.user, presentation_id=presentation_id, title=data.title, state=data.state,
    )


@router.delete('/proposals/{presentation_id}', response={204: None})
@require_permission('proposals', DELETE)
def delete_presentation_endpoint(request, presentation_id: int):
    services.delete_presentation_service(presentation_id=presentation_id)
    return 204, None
