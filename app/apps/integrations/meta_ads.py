"""Meta (Facebook) Ads, read only. Every charge on the ad account's card becomes a realized outflow (hourly cron
runs `sync_meta_ads`); the campaign insights feed the "Tráfego" page.
"""

import datetime as dt
import json
import logging
import re
import urllib.error
import urllib.parse
import urllib.request
from decimal import ROUND_HALF_UP, Decimal

from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.utils import timezone
import pghistory

from apps.finance.models import Transaction, TransactionStatus, TransactionType
from apps.integrations.models import MetaAdsConfig

logger = logging.getLogger(__name__)

BASE_URL = 'https://graph.facebook.com/v25.0'
NOT_CONFIGURED = 'Configure a integração com o Meta Ads'
CHARGE_EVENT = 'ad_account_billing_charge'
OVERLAP = dt.timedelta(days=3)  # re-reads the last syncs: safe, charges are deduped by transaction id

# The same event comes under different names depending on its origin (native form, pixel, Conversions API)
ACTION_MAP = {
    'leads': ('lead', 'offsite_conversion.fb_pixel_lead', 'onsite_conversion.lead_grouped'),
    'conversations': ('onsite_conversion.messaging_conversation_started_7d',),  # click-to-WhatsApp
}
ATTRIBUTION_WINDOWS = ('7d_click', '1d_view')
AD_CAMPAIGN_CACHE_SECONDS = 24 * 60 * 60  # an ad never changes campaign
AD_MISS_CACHE_SECONDS = 15 * 60  # a deleted ad may come back as a typo fixed in the UTM: look again later
AD_BATCH = 50  # ids per call (Graph API limit)

# The ads' UTM is `utm_content={{ad.name}}--{{ad.id}}`: people read the name, the machine takes the id after `--`
_UTM_ID = re.compile(r'--(\d{6,32})\s*$')
# A hand-typed UTM comes out in any order ("<id>-<name>"): a lone 15+ digit number is an ad id; the digits of an ad
# name ("Criativo 03", "2026") never get that long
_LOOSE_ID = re.compile(r'\d{15,32}')


def has_credentials(config: MetaAdsConfig) -> bool:
    return bool(config.access_token and config.ad_account_id)


def is_configured(config: MetaAdsConfig) -> bool:
    return bool(has_credentials(config) and config.company_id and config.account_id and config.subgroup_id
                and config.start_date)


def account_path(config: MetaAdsConfig) -> str:
    account_id = config.ad_account_id.strip()
    return account_id if account_id.startswith('act_') else f'act_{account_id}'


# HTTP

def request(path_or_url: str, params: dict | None = None, config: MetaAdsConfig | None = None) -> dict:
    """GET. A full URL (the `paging.next` of a previous answer) is requested as is; it already carries the token."""
    config = config or MetaAdsConfig.get()
    if not has_credentials(config):
        raise ValidationError(NOT_CONFIGURED)
    url = path_or_url
    if not url.startswith('https://'):
        query = urllib.parse.urlencode({**(params or {}), 'access_token': config.access_token})
        url = f'{BASE_URL}/{path_or_url.lstrip("/")}?{query}'
    req = urllib.request.Request(url, headers={'User-Agent': 'gestao-empresarial'})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return json.loads(r.read() or b'{}')
    except urllib.error.HTTPError as e:
        try:
            data = json.loads(e.read() or b'{}')
        except ValueError:
            data = {}
        error = data.get('error') if isinstance(data, dict) else None
        message = error.get('message') if isinstance(error, dict) else None
        raise ValidationError(f'Meta Ads: {message or f"HTTP {e.code}"}', code=e.code)
    except (urllib.error.URLError, TimeoutError) as e:
        raise ValidationError(f'Meta Ads indisponível: {getattr(e, "reason", e)}')


def _paged(path: str, params: dict, config: MetaAdsConfig):
    data = request(path, params, config)
    while True:
        yield from data.get('data') or []
        url = (data.get('paging') or {}).get('next')
        if not url:
            return
        data = request(url, config=config)


# Charges

def fetch_charges(since: dt.date, config: MetaAdsConfig | None = None) -> list[dict]:
    """Card charges since that day: `{id, at (aware), cents}`, the same charge can come twice in the feed."""
    config = config or MetaAdsConfig.get()
    params = {'fields': 'event_time,event_type,extra_data', 'since': since.isoformat(), 'limit': 500}
    charges = {}
    for item in _paged(f'{account_path(config)}/activities', params, config):
        if item.get('event_type') != CHARGE_EVENT:
            continue
        extra = item.get('extra_data')
        extra = json.loads(extra) if isinstance(extra, str) else extra or {}
        if extra.get('currency') != 'BRL':
            logger.warning('Meta Ads charge %s ignored: currency %s', extra.get('transaction_id'), extra.get('currency'))
            continue
        charges[extra['transaction_id']] = {
            'id': extra['transaction_id'], 'at': dt.datetime.fromisoformat(item['event_time']),
            'cents': int(extra['new_value']),
        }
    return list(charges.values())


def sync_meta_charges_service() -> dict:
    config = MetaAdsConfig.get()
    if not is_configured(config):
        raise ValidationError(NOT_CONFIGURED)
    since = config.start_date
    if config.last_sync_at:
        since = max(since, timezone.localtime(config.last_sync_at).date() - OVERLAP)
    try:
        charges = fetch_charges(since, config)
        known = set(Transaction.objects.filter(meta_charge_id__in=[c['id'] for c in charges])
                    .values_list('meta_charge_id', flat=True))
        created = 0
        with transaction.atomic(), pghistory.context(source='meta_ads_sync'):
            for charge in charges:
                day = timezone.localtime(charge['at']).date()
                if charge['id'] in known or day < config.start_date:
                    continue
                # Meta's taxes are charged "por dentro": the API value is the subtotal of the card total
                amount = (Decimal(charge['cents']) / 100 / (1 - config.tax_rate / 100)).quantize(
                    Decimal('0.01'), rounding=ROUND_HALF_UP)
                try:
                    with transaction.atomic():  # a concurrent run won the unique constraint: skip the row
                        Transaction.objects.create(
                            company_id=config.company_id, account_id=config.account_id, subgroup_id=config.subgroup_id,
                            contact_id=config.contact_id, date=day, amount=amount, type=TransactionType.OUTFLOW,
                            status=TransactionStatus.REALIZED, meta_charge_id=charge['id'], notes='Cobrança Meta Ads',
                        )
                except IntegrityError:
                    continue
                created += 1
    except Exception as e:
        config.last_error = ' '.join(e.messages) if isinstance(e, ValidationError) else str(e)
        config.save(update_fields=['last_error'])
        raise
    config.last_sync_at, config.last_error = timezone.now(), ''
    config.save(update_fields=['last_sync_at', 'last_error'])
    return {'created': created}


# Insights

def _pick(actions: list[dict], action_types: tuple[str, ...]) -> int:
    """Largest value among the aliases, not the sum: they always carry the same count."""
    return int(max((_value(a) for a in actions if a.get('action_type') in action_types), default=0))


def _value(action: dict) -> float:
    """`value` is the total already deduped by Meta; messaging actions come only with the attribution windows."""
    if 'value' in action:
        return float(action['value'])
    return sum(float(action[w]) for w in ATTRIBUTION_WINDOWS if w in action)


def fetch_insights(since: dt.date, until: dt.date, monthly: bool = False, config: MetaAdsConfig | None = None) -> list[dict]:
    """Per campaign (and per month when `monthly`): `{campaign_id, campaign_name, month, spend, impressions, clicks,
    leads, conversations}`."""
    config = config or MetaAdsConfig.get()
    params = {
        'level': 'campaign', 'fields': 'campaign_id,campaign_name,spend,impressions,clicks,actions', 'limit': 500,
        'time_range': json.dumps({'since': since.isoformat(), 'until': until.isoformat()}),
    }
    if monthly:
        params['time_increment'] = 'monthly'
    return [{
        'campaign_id': row.get('campaign_id', ''), 'campaign_name': row.get('campaign_name', ''),
        'month': (row.get('date_start') or '')[:7],
        'spend': Decimal(row.get('spend') or '0'), 'impressions': int(row.get('impressions') or 0),
        'clicks': int(row.get('clicks') or 0),
        **{key: _pick(row.get('actions') or [], types) for key, types in ACTION_MAP.items()},
    } for row in _paged(f'{account_path(config)}/insights', params, config)]


# Ads

def extract_ad_id(utm_content: str) -> str:
    """The ad id inside the `utm_content` ('' when there is none): the `--<id>` suffix, else a lone long number."""
    utm = urllib.parse.unquote_plus(utm_content or '').strip()
    if suffix := _UTM_ID.search(utm):
        return suffix.group(1)
    loose = _LOOSE_ID.search(utm)
    return loose.group(0) if loose else ''


def _read_ads(ids: list[str], config: MetaAdsConfig | None) -> dict:
    """`{ad_id: {campaign}}` of one call. Meta fails the whole call on an unknown id: a failed batch is asked one by
    one, and an ad that fails alone is missing."""
    try:
        return request('', {'ids': ','.join(ids), 'fields': 'campaign{id,name}'}, config)
    except ValidationError as e:
        if e.code is None:  # not an answer from Meta (network, not configured)
            raise
        if len(ids) == 1:
            logger.warning('Meta Ads ad %s not read: %s', ids[0], '; '.join(e.messages))
            return {}
        return {ad_id: ad for one in ids for ad_id, ad in _read_ads([one], config).items()}


def fetch_ad_campaigns(ad_ids, config: MetaAdsConfig | None = None) -> dict[str, dict]:
    """`{ad_id: {id, name}}` of the ads' campaigns. Ads Meta does not return (deleted, from another account) are
    missing from the answer."""
    keys = {ad_id: f'meta_ad_campaign:{ad_id}' for ad_id in set(ad_ids)}
    cached = cache.get_many(keys.values())
    found = {ad_id: cached[key] for ad_id, key in keys.items() if cached.get(key)}
    missing = sorted(ad_id for ad_id, key in keys.items() if key not in cached)  # {} = known to be missing
    for i in range(0, len(missing), AD_BATCH):
        for ad_id, ad in _read_ads(missing[i:i + AD_BATCH], config).items():
            campaign = ad.get('campaign') if isinstance(ad, dict) else None
            if ad_id in keys and campaign and campaign.get('id'):
                found[ad_id] = {'id': campaign['id'], 'name': campaign.get('name', '')}
                cache.set(keys[ad_id], found[ad_id], AD_CAMPAIGN_CACHE_SECONDS)
    for ad_id in set(missing) - set(found):
        cache.set(keys[ad_id], {}, AD_MISS_CACHE_SECONDS)
    return found
