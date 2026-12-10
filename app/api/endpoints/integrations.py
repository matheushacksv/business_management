import json
from urllib.parse import urlencode

from django.core.exceptions import ValidationError
from django.shortcuts import redirect
from ninja import Query, Router
from ninja.pagination import PageNumberPagination, paginate
from ninja.throttling import AnonRateThrottle

from api.schemas.integrations_dto import (
    AsaasConfigIn, AsaasConfigOut, BlingConfigIn, BlingConfigOut, BlingNatureOut, CallOut, ChargesOut, CredentialsOut,
    EventOut, WhatsAppConfigIn, WhatsAppConfigOut, WhatsAppTestIn, PhoneLineIn, PhoneLineOut, PipedriveConfigIn, PipedriveConfigOut, ReconcileApplyIn, ReconcileApplyOut,
    MapCustomerIn, MetaAdsConfigIn, MetaAdsConfigOut, ReconcileParams, EventIn, ReconcileRowOut, UrlOut, WebhookResult, ZapSignConfigIn, ZapSignConfigOut,
    KiwifyConfigIn, KiwifyConfigOut,
)
from apps.companies.models import Company
from apps.finance.models import SubGroup
from apps.finance.services import _check_refs
from apps.integrations import api4com, asaas, asaas_reconcile, bling, kiwify, meta_ads, openwa, services, zapsign
from apps.integrations.models import AsaasConfig, BlingConfig, Call, KiwifyConfig, MetaAdsConfig, PhoneLine, PipedriveConfig, WebhookEvent, WhatsAppConfig, ZapSignConfig
from apps.users.permissions import CHANGE, VIEW, check_permission, require_permission

router = Router(tags=['Integrations'])


# Webhook: no session; HTTP Basic credentials set on the Pipedrive automation

@router.post('/webhooks/pipedrive/deal', auth=None, response={200: WebhookResult, 400: dict, 401: dict})
# Pipedrive only accepts endpoint URLs ending in '/': same view on both paths
@router.post('/webhooks/pipedrive/deal/', auth=None, response={200: WebhookResult, 400: dict, 401: dict},
             include_in_schema=False, operation_id='pipedrive_deal_webhook_slash')
def pipedrive_deal_webhook(request):
    if not services.authenticate(request.headers.get('Authorization')):
        return 401, {'detail': 'Invalid credentials'}
    try:
        payload = json.loads(request.body or b'{}')
    except ValueError:
        return 400, {'detail': 'Body must be JSON'}
    if not isinstance(payload, dict):
        return 400, {'detail': 'Body must be a JSON object'}
    # 200 even when the import fails: the error stays on the event for review / reprocessing
    return services.receive_deal_service(payload=payload)


# Admin: settings and event log ("users" module = admins only)

@router.get('/integrations/pipedrive', response=PipedriveConfigOut)
@require_permission('users', VIEW)
def get_pipedrive_config(request):
    return PipedriveConfig.get()


@router.put('/integrations/pipedrive', response=PipedriveConfigOut)
@require_permission('users', CHANGE)
def update_pipedrive_config(request, data: PipedriveConfigIn):
    config = PipedriveConfig.get()
    if data.subgroup_id is not None:
        SubGroup.objects.get(pk=data.subgroup_id)
    config.subgroup_id = data.subgroup_id
    config.save()
    return config


# Kiwify: HMAC-SHA1 of the raw body in ?signature=; processing errors stay on the event and still return 200

@router.post('/webhooks/kiwify', auth=None, throttle=[AnonRateThrottle('60/m')],
             response={200: WebhookResult, 401: dict})
def kiwify_webhook(request):
    if reason := kiwify.authenticate(request.body, request.GET.get('signature')):
        kiwify.reject_event_service(reason=reason, body=request.body, query_keys=sorted(request.GET.keys()))
        return 401, {'detail': 'Invalid signature'}
    try:
        payload = json.loads(request.body or b'{}')
    except ValueError:
        return kiwify.receive_event_service(payload={}, payload_error='Corpo deve ser um JSON válido')
    if not isinstance(payload, dict):
        return kiwify.receive_event_service(payload={}, payload_error='Corpo deve ser um objeto JSON')
    return kiwify.receive_event_service(payload=payload)


def _kiwify_out(request, config: KiwifyConfig) -> dict:
    return {
        'has_token': bool(config.token), 'webhook_url': request.build_absolute_uri('/api/webhooks/kiwify'),
        **{f'{field}_id': getattr(config, f'{field}_id') for field in (
            'user', 'company', 'account', 'revenue_subgroup', 'fee_subgroup', 'fee_contact', 'product', 'plan')},
        'user_email': config.user.email if config.user else None,
        **{f'{field}_name': getattr(getattr(config, field), 'name', None) for field in (
            'company', 'account', 'revenue_subgroup', 'fee_subgroup', 'fee_contact', 'product', 'plan')},
    }


@router.get('/integrations/kiwify', response=KiwifyConfigOut)
@require_permission('users', VIEW)
def get_kiwify_config(request):
    return _kiwify_out(request, KiwifyConfig.get())


@router.put('/integrations/kiwify', response=KiwifyConfigOut)
@require_permission('users', CHANGE)
def update_kiwify_config(request, data: KiwifyConfigIn):
    config = kiwify.save_config_service(**data.dict())
    return _kiwify_out(request, config)


@router.post('/integrations/pipedrive/credentials', response=CredentialsOut)
@require_permission('users', CHANGE)
def generate_pipedrive_credentials(request):
    username, password = services.generate_credentials_service(user=request.user)
    return {'username': username, 'password': password}


@router.get('/integrations/events', response=list[EventOut])
@paginate(PageNumberPagination, page_size=50)
@require_permission('users', VIEW)
def list_events(request, status: str | None = None, source: str | None = None):
    qs = WebhookEvent.objects.all()
    if source:
        qs = qs.filter(source=source)
    return qs.filter(status=status) if status else qs


@router.post('/integrations/events/{event_id}/reprocess', response=EventOut)
@require_permission('users', CHANGE)
def reprocess_event(request, event_id: int):
    return services.reprocess_event_service(event_id=event_id)


@router.put('/integrations/events/{event_id}', response=EventOut)
@require_permission('users', CHANGE)
def edit_event(request, event_id: int, data: EventIn):
    """Fixes a failed Pipedrive deal by hand and reprocesses it."""
    return services.reprocess_event_service(event_id=event_id, payload=data.payload)


# Asaas

@router.post('/webhooks/asaas', auth=None, response={200: WebhookResult, 400: dict, 401: dict})
def asaas_webhook(request):
    if not asaas.authenticate(request.headers.get('asaas-access-token')):
        return 401, {'detail': 'Invalid token'}
    try:
        payload = json.loads(request.body or b'{}')
    except ValueError:
        return 400, {'detail': 'Body must be JSON'}
    if not isinstance(payload, dict):
        return 400, {'detail': 'Body must be a JSON object'}
    return asaas.receive_event_service(payload=payload)  # 200 even on error: Asaas pauses the queue otherwise


@router.post('/webhooks/zapsign', auth=None, response={200: dict, 400: dict, 401: dict})
def zapsign_webhook(request):
    # ZapSign's panel has no custom headers: the secret also comes as ?token= (the API-created webhook can send the header)
    if not zapsign.authenticate(request.headers.get('X-Zapsign-Secret') or request.GET.get('token')):
        return 401, {'detail': 'Invalid token'}
    try:
        payload = json.loads(request.body or b'{}')
    except ValueError:
        return 400, {'detail': 'Body must be JSON'}
    if not isinstance(payload, dict):
        return 400, {'detail': 'Body must be a JSON object'}
    return zapsign.receive_event_service(payload=payload)


def _zapsign_out(request, config: ZapSignConfig) -> dict:
    return {
        'has_token': bool(config.api_token), 'sandbox': config.sandbox,
        'require_selfie': config.require_selfie, 'send_email': config.send_email, 'email_code': config.email_code,
        'webhook_url': request.build_absolute_uri('/api/webhooks/zapsign') + '?token=' + config.webhook_token,
    }


@router.get('/integrations/zapsign', response=ZapSignConfigOut)
@require_permission('users', VIEW)
def get_zapsign_config(request):
    return _zapsign_out(request, ZapSignConfig.get())


@router.put('/integrations/zapsign', response=ZapSignConfigOut)
@require_permission('users', CHANGE)
def update_zapsign_config(request, data: ZapSignConfigIn):
    config = ZapSignConfig.get()
    api_token = (data.api_token or '').strip()
    config.sandbox = data.sandbox
    config.require_selfie = data.require_selfie
    config.send_email = data.send_email
    config.email_code = data.email_code
    if api_token:
        config.api_token = api_token
        try:
            zapsign.request('GET', '/docs/', config=config)
        except ValidationError as e:
            if e.code in (401, 403):
                raise ValidationError('Token do ZapSign inválido') from e
            raise
    config.save()
    return _zapsign_out(request, config)


WHATSAPP_FIELDS = ('base_url', 'form_session', 'signature_session', 'group_session', 'review_group', 'auto_form',
                   'auto_signature', 'form_message', 'review_message', 'signature_message')


def _whatsapp_out(config: WhatsAppConfig) -> dict:
    return {'has_key': bool(config.api_key), **{f: getattr(config, f) for f in WHATSAPP_FIELDS}}


@router.get('/integrations/whatsapp', response=WhatsAppConfigOut)
@require_permission('users', VIEW)
def get_whatsapp_config(request):
    return _whatsapp_out(WhatsAppConfig.get())


@router.put('/integrations/whatsapp', response=WhatsAppConfigOut)
@require_permission('users', CHANGE)
def update_whatsapp_config(request, data: WhatsAppConfigIn):
    config = WhatsAppConfig.get()
    api_key = (data.api_key or '').strip()
    if api_key:
        config.api_key = api_key
    for field in WHATSAPP_FIELDS:
        value = getattr(data, field)
        setattr(config, field, value.strip() if isinstance(value, str) and field.endswith(('url', 'session', 'group')) else value)
    config.save()
    return _whatsapp_out(config)


@router.post('/integrations/whatsapp/test', response={204: None})
@require_permission('users', CHANGE)
def test_whatsapp(request, data: WhatsAppTestIn):
    session = getattr(WhatsAppConfig.get(), f'{data.session}_session')
    openwa.send_text(session, openwa.chat_id_for_phone(session, data.phone), 'Teste de envio do sistema de gestão.')
    return 204, None


def _meta_ads_out(config: MetaAdsConfig) -> dict:
    return {
        'has_token': bool(config.access_token), 'ad_account_id': config.ad_account_id,
        **{f'{f}_id': getattr(config, f'{f}_id') for f in ('company', 'account', 'subgroup', 'contact')},
        **{f'{f}_name': getattr(getattr(config, f), 'name', None) for f in ('company', 'account', 'subgroup', 'contact')},
        'tax_rate': config.tax_rate, 'start_date': config.start_date,
        'last_sync_at': config.last_sync_at, 'last_error': config.last_error,
    }


@router.get('/integrations/meta-ads', response=MetaAdsConfigOut)
@require_permission('users', VIEW)
def get_meta_ads_config(request):
    return _meta_ads_out(MetaAdsConfig.get())


@router.put('/integrations/meta-ads', response=MetaAdsConfigOut)
@require_permission('users', CHANGE)
def update_meta_ads_config(request, data: MetaAdsConfigIn):
    config = MetaAdsConfig.get()
    if not 0 <= data.tax_rate < 100:
        raise ValidationError('Imposto inválido')
    if data.company_id and not Company.objects.filter(pk=data.company_id).exists():
        raise ValidationError('Company does not exist')
    _check_refs(company_id=data.company_id, subgroup_id=data.subgroup_id, account_id=data.account_id,
                contact_id=data.contact_id)
    access_token = (data.access_token or '').strip()
    if access_token:
        config.access_token = access_token
    config.ad_account_id = data.ad_account_id.strip()
    config.company_id, config.account_id = data.company_id, data.account_id
    config.subgroup_id, config.contact_id = data.subgroup_id, data.contact_id
    config.tax_rate, config.start_date = data.tax_rate, data.start_date
    config.save()
    return _meta_ads_out(config)


@router.post('/integrations/meta-ads/sync', response=ChargesOut)
@require_permission('users', CHANGE)
def sync_meta_ads(request):
    return meta_ads.sync_meta_charges_service()


def _asaas_out(company: Company) -> dict:
    config = AsaasConfig.objects.filter(company=company).first() or AsaasConfig(company=company)
    return {
        'company_id': company.pk, 'company_name': company.name, 'has_key': bool(config.api_key),
        'sandbox': config.sandbox, 'webhook_token': config.webhook_token, 'account_id': config.account_id,
        **{f: getattr(config, f) for f in ('fine_percent', 'interest_percent', 'invoice_percent', 'service_id',
                                           'service_name', 'iss_rate', 'description_template')},
    }


@router.get('/integrations/asaas', response=list[AsaasConfigOut])
@require_permission('users', VIEW)
def list_asaas_configs(request):
    return [_asaas_out(c) for c in Company.objects.order_by('name')]


@router.put('/integrations/asaas/{company_id}', response=AsaasConfigOut)
@require_permission('users', CHANGE)
def update_asaas_config(request, company_id: int, data: AsaasConfigIn):
    config = asaas.save_config_service(company_id=company_id, **data.dict())
    return _asaas_out(config.company)


# Reconciliation: paid on Asaas, still "Previsto" here. Preview, then settle the lines confirmed

@router.get('/integrations/asaas/{company_id}/reconcile', response=list[ReconcileRowOut], tags=['Transactions'])
@require_permission('transactions', CHANGE)
def asaas_reconcile_preview(request, company_id: int, params: Query[ReconcileParams]):
    return asaas_reconcile.reconcile_preview_service(user=request.user, company_id=company_id, **params.dict())


@router.post('/integrations/asaas/{company_id}/reconcile', response=ReconcileApplyOut, tags=['Transactions'])
@require_permission('transactions', CHANGE)
def asaas_reconcile_apply(request, company_id: int, data: ReconcileApplyIn):
    items = [i.dict() for i in data.items]
    return {'settled': asaas_reconcile.reconcile_apply_service(user=request.user, company_id=company_id, items=items)}


@router.post('/integrations/asaas/{company_id}/map-customer', response={204: None}, tags=['Transactions'])
@require_permission('transactions', CHANGE)
def asaas_map_customer(request, company_id: int, data: MapCustomerIn):
    check_permission(request.user, 'contacts', CHANGE)
    asaas_reconcile.map_customer_service(user=request.user, company_id=company_id, **data.dict())
    return 204, None


@router.post('/sale/{sale_id}/asaas-charges', response=ChargesOut, tags=['Sales'])
@require_permission('sales', CHANGE)
def create_asaas_charges(request, sale_id: int):
    check_permission(request.user, 'transactions', CHANGE)
    return {'created': asaas.create_charges_service(user=request.user, sale_id=sale_id)}


# API4COM (telephony)

@router.post('/webhooks/api4com/{secret}', auth=None, response={200: WebhookResult, 400: dict, 401: dict})
def api4com_webhook(request, secret: str):
    line = api4com.line_for(secret)
    if line is None:
        return 401, {'detail': 'Invalid token'}
    try:
        payload = json.loads(request.body or b'{}')
    except ValueError:
        return 400, {'detail': 'Body must be JSON'}
    if not isinstance(payload, dict):
        return 400, {'detail': 'Body must be a JSON object'}
    return api4com.receive_event_service(line=line, payload=payload)


def _line_out(line: PhoneLine) -> dict:
    return {'user_id': line.user_id, 'name': line.user.name or line.user.email, 'email': line.email,  # type:ignore
            'extension': line.extension, 'valid': line.valid, 'updated_at': line.updated_at}


@router.get('/integrations/api4com', response=list[PhoneLineOut])
@require_permission('users', VIEW)
def list_phone_lines(request):
    return [_line_out(x) for x in PhoneLine.objects.select_related('user').order_by('user__name', 'user__email')]


@router.put('/integrations/api4com/{user_id}', response=PhoneLineOut)
@require_permission('users', CHANGE)
def connect_phone_line(request, user_id: int, data: PhoneLineIn):
    base = request.build_absolute_uri('/api/webhooks/api4com/')
    return _line_out(api4com.connect_line_service(user_id=user_id, webhook_base=base, **data.dict()))


@router.delete('/integrations/api4com/{user_id}', response={204: None})
@require_permission('users', CHANGE)
def disconnect_phone_line(request, user_id: int):
    PhoneLine.objects.filter(user_id=user_id).delete()
    return 204, None


@router.post('/dunning/activity/{activity_id}/call', response={201: CallOut}, tags=['Dunning'])
@require_permission('dunning', CHANGE)
def place_activity_call(request, activity_id: int):
    return 201, api4com.place_call_service(user=request.user, activity_id=activity_id)


@router.post('/contact/{contact_id}/call', response={201: CallOut}, tags=['Contacts'])
@require_permission('contacts', VIEW)
def place_contact_call(request, contact_id: int):
    return 201, api4com.place_call_service(user=request.user, contact_id=contact_id)


@router.get('/contact/{contact_id}/calls', response=list[CallOut], tags=['Contacts'])
@require_permission('contacts', VIEW)
def list_contact_calls(request, contact_id: int):
    return Call.objects.filter(contact_id=contact_id).select_related('activity', 'user')


@router.get('/call/{call_id}', response=CallOut, tags=['Contacts'])
def get_call(request, call_id: int):
    """Own calls only: the "Ligar" button polls it until the call ends."""
    return Call.objects.select_related('activity', 'user').get(pk=call_id, user=request.user)


# Bling (product NF-e)

@router.api_operation(['GET', 'HEAD'], '/webhooks/bling/{company_id}', auth=None, include_in_schema=False)
def bling_webhook_check(request, company_id: int):
    return {}  # Bling probes the URL before saving the webhook; events come by POST


@router.post('/webhooks/bling/{company_id}', auth=None, response={200: WebhookResult, 400: dict, 401: dict})
def bling_webhook(request, company_id: int):
    if not bling.authenticate(company_id, request.body, request.headers.get('X-Bling-Signature-256')):
        return 401, {'detail': 'Invalid signature'}
    try:
        payload = json.loads(request.body or b'{}')
    except ValueError:
        return 400, {'detail': 'Body must be JSON'}
    if not isinstance(payload, dict):
        return 400, {'detail': 'Body must be a JSON object'}
    # ponytail: synced inline; Bling wants a 2xx within 5 s, queue it if the NF-e download gets slow
    return bling.receive_event_service(company_id=company_id, payload=payload)


@router.get('/integrations/bling/callback', auth=None, include_in_schema=False)
def bling_callback(request, code: str = '', state: str = ''):
    """Bling's redirect after the user authorizes the app: back to the settings screen."""
    try:
        bling.callback_service(code=code, state=state)
        result = 'ok'
    except ValidationError as e:
        result = '; '.join(e.messages)
    return redirect('/admin/integrations?' + urlencode({'tab': 'bling', 'bling': result}))


def _bling_out(company: Company) -> dict:
    c = BlingConfig.objects.filter(company=company).first() or BlingConfig(company=company)
    return {'company_id': company.pk, 'company_name': company.name, 'client_id': c.client_id, 'has_secret': bool(c.client_secret),
            'connected': bool(c.refresh_token), 'nature_id': c.nature_id, 'nature_name': c.nature_name,
            'nature_no_ie_id': c.nature_no_ie_id, 'nature_no_ie_name': c.nature_no_ie_name, 'percent': c.percent}


@router.get('/integrations/bling', response=list[BlingConfigOut])
@require_permission('users', VIEW)
def list_bling_configs(request):
    return [_bling_out(c) for c in Company.objects.order_by('name')]


@router.put('/integrations/bling/{company_id}', response=BlingConfigOut)
@require_permission('users', CHANGE)
def update_bling_config(request, company_id: int, data: BlingConfigIn):
    return _bling_out(bling.save_config_service(company_id=company_id, **data.dict()).company)


@router.post('/integrations/bling/{company_id}/authorize', response=UrlOut)
@require_permission('users', CHANGE)
def authorize_bling(request, company_id: int):
    return {'url': bling.authorize_url_service(company_id=company_id)}


@router.get('/integrations/bling/{company_id}/natures', response=list[BlingNatureOut])
@require_permission('users', VIEW)
def bling_natures(request, company_id: int):
    return bling.natures_service(company_id=company_id)
