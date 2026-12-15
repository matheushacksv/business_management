from django.http import FileResponse
from ninja import File, Form, Router
from ninja.files import UploadedFile
from ninja.pagination import PageNumberPagination, paginate

from api.schemas.automations_dto import (
    AutomationActiveIn, AutomationCatalogOut, AutomationIn, AutomationOut, AutomationRunDetailOut,
    AutomationRunOut, AutomationStickerOut, AutomationTestIn, PipedriveActivityTypeOut, PipedriveDealFieldOut,
    PipedriveItemOut, PipedrivePipelineOut, WhatsAppGroupOut, WhatsAppSessionOut,
)
from apps.automations import services
from apps.users.permissions import CHANGE, CREATE, DELETE, VIEW, require_permission


router = Router(tags=['Automations'])


@router.get('/automations', response=list[AutomationOut])
@require_permission('automations', VIEW)
def list_automations(request):
    return services.list_automations_service(user=request.user)


@router.post('/automations', response={201: AutomationOut})
@require_permission('automations', CREATE)
def create_automation(request, data: AutomationIn):
    return 201, services.create_automation_service(user=request.user, **data.model_dump())


@router.get('/automations/catalog', response=AutomationCatalogOut)
@require_permission('automations', VIEW)
def automation_catalog(request):
    return services.automation_catalog_service(user=request.user)


@router.get('/automations/pipedrive/stages', response=list[PipedrivePipelineOut])
@require_permission('automations', VIEW)
def pipedrive_stages(request):
    return services.pipedrive_lookup_service(user=request.user, lookup='stages')


@router.get('/automations/pipedrive/deal-fields', response=list[PipedriveDealFieldOut])
@require_permission('automations', VIEW)
def pipedrive_deal_fields(request):
    return services.pipedrive_lookup_service(user=request.user, lookup='deal-fields')


@router.get('/automations/pipedrive/activity-types', response=list[PipedriveActivityTypeOut])
@require_permission('automations', VIEW)
def pipedrive_activity_types(request):
    return services.pipedrive_lookup_service(user=request.user, lookup='activity-types')


@router.get('/automations/pipedrive/users', response=list[PipedriveItemOut])
@require_permission('automations', VIEW)
def pipedrive_users(request):
    return services.pipedrive_lookup_service(user=request.user, lookup='users')


@router.get('/automations/whatsapp/sessions', response=list[WhatsAppSessionOut])
@require_permission('automations', VIEW)
def whatsapp_sessions(request):
    return services.whatsapp_sessions_service(user=request.user)


@router.get('/automations/whatsapp/sessions/{session_id}/groups', response=list[WhatsAppGroupOut])
@require_permission('automations', VIEW)
def whatsapp_groups(request, session_id: str):
    return services.whatsapp_groups_service(user=request.user, session_id=session_id)


@router.get('/automations/stickers', response=list[AutomationStickerOut])
@require_permission('automations', VIEW)
def list_stickers(request):
    return services.list_stickers_service(user=request.user)


@router.post('/automations/stickers', response={201: AutomationStickerOut})
@require_permission('automations', CREATE)
def upload_sticker(request, name: Form[str], file: File[UploadedFile]):
    return 201, services.upload_sticker_service(user=request.user, name=name, file=file)


@router.delete('/automations/stickers/{sticker_id}', response={204: None})
@require_permission('automations', DELETE)
def delete_sticker(request, sticker_id: int):
    services.delete_sticker_service(user=request.user, sticker_id=sticker_id)
    return 204, None


@router.get('/automations/stickers/{sticker_id}/image')
@require_permission('automations', VIEW)
def sticker_image(request, sticker_id: int):
    sticker = services.get_sticker_service(user=request.user, sticker_id=sticker_id)
    return FileResponse(sticker.file.open('rb'), content_type='image/webp', headers={'Cache-Control': 'private, no-cache'})


@router.get('/automations/{automation_id}', response=AutomationOut)
@require_permission('automations', VIEW)
def get_automation(request, automation_id: int):
    return services.get_automation_service(user=request.user, automation_id=automation_id)


@router.put('/automations/{automation_id}', response=AutomationOut)
@require_permission('automations', CHANGE)
def update_automation(request, automation_id: int, data: AutomationIn):
    return services.update_automation_service(user=request.user, automation_id=automation_id, **data.model_dump())


@router.delete('/automations/{automation_id}', response={204: None})
@require_permission('automations', DELETE)
def delete_automation(request, automation_id: int):
    services.delete_automation_service(user=request.user, automation_id=automation_id)
    return 204, None


@router.post('/automations/{automation_id}/duplicate', response={201: AutomationOut})
@require_permission('automations', CREATE)
def duplicate_automation(request, automation_id: int):
    return 201, services.duplicate_automation_service(user=request.user, automation_id=automation_id)


@router.patch('/automations/{automation_id}/active', response=AutomationOut)
@require_permission('automations', CHANGE)
def set_automation_active(request, automation_id: int, data: AutomationActiveIn):
    return services.set_automation_active_service(user=request.user, automation_id=automation_id, active=data.active)


@router.post('/automations/{automation_id}/test', response=AutomationRunDetailOut)
@require_permission('automations', CHANGE)
def test_automation(request, automation_id: int, data: AutomationTestIn):
    return services.test_automation_service(user=request.user, automation_id=automation_id, sale_id=data.sale_id)


@router.get('/automations/{automation_id}/runs', response=list[AutomationRunOut])
@paginate(PageNumberPagination, page_size=50)
@require_permission('automations', VIEW)
def list_automation_runs(request, automation_id: int):
    return services.list_automation_runs_service(user=request.user, automation_id=automation_id)


@router.get('/automation-runs/{run_id}', response=AutomationRunDetailOut)
@require_permission('automations', VIEW)
def get_automation_run(request, run_id: int):
    return services.get_automation_run_service(user=request.user, run_id=run_id)
