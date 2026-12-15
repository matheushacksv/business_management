"""Inbound integrations. Pipedrive: an automation posts the signed deal (person + deal fields) as JSON."""

import secrets
from decimal import Decimal

import pghistory
from django.db import models


def zapsign_webhook_token() -> str:
    return secrets.token_hex(32)


class PipedriveConfig(models.Model):
    """Single row. The webhook authenticates with HTTP Basic (username + password, stored hashed)
    and acts as `user` (company access and audit history)."""

    username = models.CharField(max_length=60, blank=True)
    password = models.CharField(max_length=128, blank=True)  # Django hash
    api_token = models.CharField(max_length=200, blank=True)
    company_domain = models.CharField(max_length=63, blank=True)
    user = models.ForeignKey('users.User', on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    subgroup = models.ForeignKey('finance.SubGroup', on_delete=models.SET_NULL, null=True, blank=True, related_name='+')  # receivables

    @classmethod
    def get(cls) -> 'PipedriveConfig':
        return cls.objects.get_or_create(pk=1)[0]


class KiwifyConfig(models.Model):
    """Single row: paid training orders arrive signed by Kiwify and are booked as revenue plus its fee."""

    # ponytail: plain text like the other integration secrets, never returned by the API
    token = models.CharField(max_length=200, blank=True)
    user = models.ForeignKey('users.User', on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    company = models.ForeignKey('companies.Company', on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    account = models.ForeignKey('finance.Account', on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    revenue_subgroup = models.ForeignKey('finance.SubGroup', on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    fee_subgroup = models.ForeignKey('finance.SubGroup', on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    fee_contact = models.ForeignKey('finance.Contact', on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    product = models.ForeignKey('sales.Product', on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    plan = models.ForeignKey('sales.Plan', on_delete=models.SET_NULL, null=True, blank=True, related_name='+')

    @classmethod
    def get(cls) -> 'KiwifyConfig':
        return cls.objects.get_or_create(pk=1)[0]


class EventStatus(models.TextChoices):
    PROCESSED = 'processed', 'Processado'
    IGNORED = 'ignored', 'Ignorado'
    ERROR = 'error', 'Erro'


class WebhookEvent(models.Model):
    """Every authenticated delivery, raw: dedupe, debugging and reprocessing."""

    source = models.CharField(max_length=20, default='pipedrive')
    key = models.CharField(max_length=40, blank=True)  # deal id
    payload = models.JSONField()
    status = models.CharField(max_length=10, choices=EventStatus.choices, default=EventStatus.ERROR)
    message = models.TextField(blank=True)  # error, or warnings of a processed event
    sale = models.ForeignKey('sales.Sale', on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    received_at = models.DateTimeField(auto_now_add=True)
    processed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-received_at', '-id']


DESCRIPTION_TEMPLATE = ('{percent}% referente a {reference} de {description}, nos termos do contrato de '
                        'prestação de serviços firmado em {contract_date}.')


class AsaasConfig(models.Model):
    """One Asaas account per company: charges for the sale's receivables; on payment (webhook) the
    receivable is settled and the NFS-e for `invoice_percent` of it is issued."""

    company = models.OneToOneField('companies.Company', on_delete=models.CASCADE, related_name='asaas')
    # ponytail: plain text in the DB, never returned by the API; encrypt at rest if the DB is shared
    api_key = models.CharField(max_length=300, blank=True)
    sandbox = models.BooleanField(default=True)
    webhook_token = models.CharField(max_length=60, unique=True)  # header asaas-access-token
    account = models.ForeignKey('finance.Account', on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    fine_percent = models.DecimalField(max_digits=5, decimal_places=2, default=10)
    interest_percent = models.DecimalField(max_digits=5, decimal_places=2, default=0)  # monthly
    invoice_percent = models.DecimalField(max_digits=5, decimal_places=2, default=50)
    service_id = models.CharField(max_length=20, blank=True)  # national service code, sent as municipalServiceCode (e.g. 08.02.01)
    service_name = models.CharField(max_length=200, blank=True)
    iss_rate = models.DecimalField(max_digits=5, decimal_places=2, default=3)
    description_template = models.TextField(default=DESCRIPTION_TEMPLATE)


class ZapSignConfig(models.Model):
    """Single row: e-signature of the monthly commission statements."""

    # ponytail: plain text in the DB like the Asaas key, never returned by the API
    api_token = models.CharField(max_length=200, blank=True)
    sandbox = models.BooleanField(default=True)
    require_selfie = models.BooleanField(default=True)  # signer must take a selfie when signing
    send_email = models.BooleanField(default=True)      # ZapSign emails the signing link to the salesperson
    email_code = models.BooleanField(default=True)      # signer confirms with a code sent to the email
    webhook_token = models.CharField(max_length=64, default=zapsign_webhook_token)
    updated_at = models.DateTimeField(auto_now=True)

    @classmethod
    def get(cls) -> 'ZapSignConfig':
        return cls.objects.get_or_create(pk=1)[0]


class MetaAdsConfig(models.Model):
    """Single row: Meta (Facebook) Ads. Every charge on the ad account's card becomes a realized outflow."""

    # ponytail: plain text in the DB like the Asaas key, never returned by the API
    access_token = models.CharField(max_length=400, blank=True)
    ad_account_id = models.CharField(max_length=40, blank=True)  # act_<digits>
    company = models.ForeignKey('companies.Company', on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    account = models.ForeignKey('finance.Account', on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    subgroup = models.ForeignKey('finance.SubGroup', on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    contact = models.ForeignKey('finance.Contact', on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    tax_rate = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal('12.15'))  # % of the card total (grossed-up)
    start_date = models.DateField(null=True, blank=True)  # charges before it are never imported
    last_sync_at = models.DateTimeField(null=True, blank=True)
    last_error = models.TextField(blank=True)

    @classmethod
    def get(cls) -> 'MetaAdsConfig':
        return cls.objects.get_or_create(pk=1)[0]


class TrafficPlatform(models.TextChoices):
    META = 'meta', 'Meta Ads'
    GOOGLE = 'google', 'Google Ads'


@pghistory.track(pghistory.InsertEvent(), pghistory.UpdateEvent(), pghistory.DeleteEvent())
class TrafficBudget(models.Model):
    """The latest row up to a month stays effective until another row changes it."""

    platform = models.CharField(max_length=10, choices=TrafficPlatform.choices)
    month = models.DateField()  # always the first day of the month
    amount = models.DecimalField(max_digits=14, decimal_places=2)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['platform', '-month']
        constraints = [
            models.UniqueConstraint(fields=['platform', 'month'], name='unique_traffic_budget_platform_month'),
            models.CheckConstraint(condition=models.Q(amount__gte=Decimal('0')), name='traffic_budget_amount_not_negative'),
        ]


def default_traffic_thresholds() -> list[int]:
    return [50, 90, 100]


@pghistory.track(pghistory.InsertEvent(), pghistory.UpdateEvent(), pghistory.DeleteEvent())
class TrafficBudgetConfig(models.Model):
    """Single row, group-wide alert settings and the Google Ads chart-of-accounts subgroup."""

    thresholds = models.JSONField(default=default_traffic_thresholds)
    google_subgroup = models.ForeignKey(
        'finance.SubGroup', on_delete=models.SET_NULL, null=True, blank=True, related_name='+',
    )

    @classmethod
    def get(cls) -> 'TrafficBudgetConfig':
        return cls.objects.get_or_create(pk=1)[0]


class TrafficBudgetAlert(models.Model):
    """One row per crossed threshold dedupes notifications for the whole month."""

    platform = models.CharField(max_length=10, choices=TrafficPlatform.choices)
    month = models.DateField()
    threshold = models.IntegerField()
    spent = models.DecimalField(max_digits=14, decimal_places=2)
    budget = models.DecimalField(max_digits=14, decimal_places=2)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['platform', 'month', 'threshold'], name='unique_traffic_budget_alert'),
        ]


class PhoneLine(models.Model):
    """API4COM user of a system user: calls go out through their Webphone (Chrome extension).
    The token is created from their API4COM login (the password is not kept)."""

    user = models.OneToOneField('users.User', on_delete=models.CASCADE, related_name='phone_line')
    email = models.EmailField()  # API4COM login
    # ponytail: plain text in the DB like the Asaas key, never returned by the API
    token = models.CharField(max_length=300)
    extension = models.CharField(max_length=20)
    webhook_secret = models.CharField(max_length=60, unique=True)  # in the webhook URL: API4COM does not sign
    valid = models.BooleanField(default=True)  # False after a 401 (password changed / token removed)
    updated_at = models.DateTimeField(auto_now=True)


class Call(models.Model):
    """Click-to-call to a contact, optionally for a dunning activity; the webhook fills in the outcome."""

    contact = models.ForeignKey('finance.Contact', on_delete=models.SET_NULL, null=True, related_name='calls')
    activity = models.ForeignKey('dunning.Activity', on_delete=models.SET_NULL, null=True, blank=True, related_name='calls')
    user = models.ForeignKey('users.User', on_delete=models.SET_NULL, null=True, related_name='+')
    called = models.CharField(max_length=20)  # E.164
    external_id = models.CharField(max_length=60, blank=True)  # API4COM call id (webhook)
    answered_at = models.DateTimeField(null=True, blank=True)
    ended_at = models.DateTimeField(null=True, blank=True)
    duration = models.PositiveIntegerField(null=True, blank=True)  # seconds of conversation
    hangup_cause = models.CharField(max_length=40, blank=True)
    record_url = models.URLField(max_length=500, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at', '-id']


class BlingConfig(models.Model):
    """One Bling account (app + OAuth tokens) per company: issues the product NF-e of each paid receivable."""

    company = models.OneToOneField('companies.Company', on_delete=models.CASCADE, related_name='bling')
    client_id = models.CharField(max_length=100, blank=True)
    # ponytail: secrets in plain text like the Asaas key, never returned by the API
    client_secret = models.CharField(max_length=200, blank=True)
    access_token = models.TextField(blank=True)
    refresh_token = models.TextField(blank=True)
    expires_at = models.DateTimeField(null=True, blank=True)
    state = models.CharField(max_length=60, blank=True)  # OAuth round trip
    nature_id = models.PositiveBigIntegerField(null=True, blank=True)  # natureza de operação (contribuinte com IE)
    nature_name = models.CharField(max_length=200, blank=True)
    nature_no_ie_id = models.PositiveBigIntegerField(null=True, blank=True)  # não contribuinte / sem IE
    nature_no_ie_name = models.CharField(max_length=200, blank=True)
    percent = models.DecimalField(max_digits=5, decimal_places=2, default=50)  # of each paid receivable


FORM_MESSAGE = 'Olá, {cliente}! Para preparar o seu contrato, preencha os dados neste link: {link}'
REVIEW_MESSAGE = ('Contrato completo, verifique antes de enviar.\nCliente: {cliente}\nEmpresa: {empresa}\n'
                  'Plano: {plano}\n{link}\n{avisos}')
SIGNATURE_MESSAGE = 'Olá, {nome}! Seu contrato está pronto. Assine por este link: {link}'


class WhatsAppConfig(models.Model):
    """Single row: self-hosted OpenWA. Each message kind goes out from its own session (number): the form link, the
    signing link, and the review notice to a group. Nothing is sent while the config is incomplete or `auto_*` is off."""

    base_url = models.CharField(max_length=200, default='http://openwa:2785')
    # ponytail: plain text in the DB like the Asaas key, never returned by the API
    api_key = models.CharField(max_length=200, blank=True)
    form_session = models.CharField(max_length=100, blank=True)
    signature_session = models.CharField(max_length=100, blank=True)
    group_session = models.CharField(max_length=100, blank=True)
    review_group = models.CharField(max_length=100, blank=True)  # chat id: <id>@g.us
    auto_form = models.BooleanField(default=True)  # a new sale (any source) sends the form link to its contact
    auto_signature = models.BooleanField(default=True)  # sending the contract to ZapSign sends each signer's link
    form_message = models.TextField(default=FORM_MESSAGE)
    review_message = models.TextField(default=REVIEW_MESSAGE)
    signature_message = models.TextField(default=SIGNATURE_MESSAGE)
    updated_at = models.DateTimeField(auto_now=True)

    @classmethod
    def get(cls) -> 'WhatsAppConfig':
        return cls.objects.get_or_create(pk=1)[0]
