import datetime as dt
from decimal import Decimal

import pghistory
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models import BooleanField, Case, Count, DecimalField, Exists, F, When, Max, Min, OuterRef, Q, Subquery, Sum, Value
from django.db.models.functions import Coalesce
from django.utils import timezone

from apps.companies.services import list_companies_service
from apps.dunning.models import (
    Activity, ActivityKind, Cadence, CadenceStep, Card, CardNote, Config, InteractionKind, Outcome, Severity, Stage,
)
from apps.finance.models import LEGAL_SUSPENDED, SalePart, Transaction, TransactionStatus, TransactionType
from apps.legal.models import CollectionCase
from apps.users.models import User
from apps.users.permissions import CHANGE, check_permission, has_permission

MONEY = DecimalField(max_digits=16, decimal_places=2)
ZERO = Decimal('0')


def _business_day(day: dt.date) -> bool:
    return day.weekday() < 5 and day not in _holidays(day.year)


def effective_due(day: dt.date) -> dt.date:
    """Due on a weekend or holiday = due on the next business day (days late count from it)."""
    while not _business_day(day):
        day += dt.timedelta(days=1)
    return day


def _late(today: dt.date):
    """Installments the customer should have paid already, except the ones suspended in a lawsuit (the case claims
    them); a court agreement's installments are collected here like any other. Late only after the due date moved
    to a business day: due on Sunday is due on Monday, late from Tuesday."""
    cutoff = today - dt.timedelta(days=1)
    while not _business_day(cutoff):  # due up to the last business day before today, or on the days off after it
        cutoff -= dt.timedelta(days=1)
    return Transaction.objects.filter(
        type=TransactionType.INFLOW, status=TransactionStatus.PLANNED, date__lte=cutoff, contact__isnull=False,
    ).exclude(LEGAL_SUSPENDED)


def _overdue(today: dt.date):
    """What opens cards automatically: late installments due from the configured start date on."""
    start = Config.get().start_date
    return _late(today).filter(date__gte=start) if start else _late(today)


def _overdue_of(card: Card, today: dt.date):
    # from the card's own start: a card sent by hand may hold installments older than the start date
    return _late(today).filter(company_id=card.company_id, contact_id=card.contact_id, date__gte=card.overdue_since)  # type:ignore


def _holidays(year: int) -> set[dt.date]:
    """National holidays (plus Carnival and Corpus Christi, off for the team): no cadence activity on them."""
    a, b, c = year % 19, year // 100, year % 100  # Easter: anonymous Gregorian algorithm
    d, e = b // 4, b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = c // 4, c % 4
    l = (32 + 2 * e + 2 * i - h - k) % 7  # noqa: E741
    m = (a + 11 * h + 22 * l) // 451
    easter = dt.date(year, (h + l - 7 * m + 114) // 31, (h + l - 7 * m + 114) % 31 + 1)
    fixed = [(1, 1), (4, 21), (5, 1), (9, 7), (10, 12), (11, 2), (11, 15), (11, 20), (12, 25)]
    return {dt.date(year, mo, day) for mo, day in fixed} | {easter + dt.timedelta(days=n) for n in (-48, -47, -2, 60)}


def _shift(day: dt.date, cadence: Cadence) -> dt.date:
    """The day itself, or the next one the cadence works on (weekends / holidays skipped if set so)."""
    while (cadence.skip_weekends and day.weekday() >= 5) or (cadence.skip_holidays and day in _holidays(day.year)):
        day += dt.timedelta(days=1)
    return day


def _due(base: dt.date, days: int, cadence: Cadence) -> dt.date:
    """`days` working days after `base` (0: base itself, moved to a working day)."""
    day = _shift(base, cadence)
    for _ in range(days):
        day = _shift(day + dt.timedelta(days=1), cadence)
    return day


def _advance(card: Card) -> None:
    """Creates the next step of the card's running cadence when nothing of it is pending: the 1st counts from today
    (the card just entered the stage), the next ones from the day the previous one was done (or deleted)."""
    cadence = card.cadence
    if card.closed_at or cadence is None or not cadence.active:
        return
    run = Activity.objects.filter(card=card, step__cadence=cadence, created_at__gte=card.cadence_started_at)
    if run.filter(done_at__isnull=True, skipped=False).exists():
        return
    steps = list(cadence.steps.filter(active=True))
    last = run.select_related('step').order_by('-step__position', '-step_id').first()
    if last is None:
        nxt, base = (steps[0] if steps else None), timezone.localdate()  # created when the card enters the stage
    else:
        later = [s for s in steps if (s.position, s.pk) > (last.step.position, last.step.pk)]  # type:ignore
        nxt, base = (later[0] if later else None), timezone.localtime(last.done_at or timezone.now()).date()
    if nxt:
        Activity.objects.create(card=card, step=nxt, kind=nxt.kind, title=nxt.title, message=nxt.template,
                                due_date=_due(base, nxt.interval_days, cadence))


def _start_cadence(card: Card) -> None:
    """Card entered its stage: the stage's cadence starts from step 1 (a previous run's pending step is dropped)."""
    Activity.objects.filter(card=card, step__isnull=False, done_at__isnull=True, skipped=False).update(skipped=True)
    card.cadence = Cadence.objects.filter(stage_id=card.stage_id, active=True).first()  # type:ignore
    card.cadence_started_at = timezone.now() if card.cadence else None
    card.save(update_fields=['cadence', 'cadence_started_at', 'updated_at'])
    _advance(card)


def _open_card(company_id: int, contact_id: int, since: dt.date, today: dt.date, stage: Stage) -> Card:
    card = Card.objects.create(company_id=company_id, contact_id=contact_id, stage=stage, overdue_since=since)
    renegotiated = (Card.objects.filter(company_id=company_id, contact_id=contact_id, outcome=Outcome.RENEGOTIATED)
                    .order_by('-closed_at').values_list('closed_at', flat=True).first())
    if renegotiated:  # late again after renegotiating: the assignee should know
        CardNote.objects.create(card=card, text=f'Cliente já renegociou em {renegotiated:%d/%m/%Y}')
    _start_cadence(card)
    return card


# Sync: open cards on the 1st day late, resolve the ones with nothing overdue

def sync_cards_service(*, today: dt.date | None = None) -> None:
    """Idempotent.
    ponytail: runs on each board load (no scheduler in the stack); move to a daily job if it gets slow."""
    today = today or timezone.localdate()
    overdue = {(r['company_id'], r['contact_id']): r['since']
               for r in _overdue(today).values('company_id', 'contact_id').annotate(since=Min('date'))}
    open_cards = {(c.company_id, c.contact_id): c for c in Card.objects.filter(closed_at__isnull=True)}  # type:ignore
    # dismissed customers come back only with an installment that fell due after they were dismissed
    dismissed = {(r['company_id'], r['contact_id']): r['on'] for r in Card.objects.filter(outcome=Outcome.DISMISSED)
                 .order_by().values('company_id', 'contact_id').annotate(on=Max('closed_at'))}
    first = Stage.objects.first()
    if first:
        for (company_id, contact_id), since in overdue.items():
            if (company_id, contact_id) in open_cards:
                continue
            if (company_id, contact_id) in dismissed:
                since = _overdue(today).filter(company_id=company_id, contact_id=contact_id,
                                               date__gte=dismissed[company_id, contact_id]).aggregate(m=Min('date'))['m']
                if since is None:
                    continue
            try:
                with transaction.atomic():
                    _open_card(company_id, contact_id, since, today, first)
            except IntegrityError:  # another request opened it meanwhile
                continue

    paid_off = [c for key, c in open_cards.items() if key not in overdue and not _overdue_of(c, today).exists()]
    for card in paid_off:
        card.outcome, card.closed_at, card.updated_at = Outcome.RESOLVED, today, timezone.now()
    Card.objects.bulk_update(paid_off, ['outcome', 'closed_at', 'updated_at'])
    CardNote.objects.bulk_create(CardNote(card=c, text=_paid_note(c)) for c in paid_off)

    # ponytail: one query per running card; fine for tens of cards, track "pending" on the card if it grows
    for card in Card.objects.filter(closed_at__isnull=True, cadence__isnull=False).select_related('cadence'):
        _advance(card)


def _brl(v: Decimal) -> str:
    return 'R$ ' + f'{v:,.2f}'.replace(',', '_').replace('.', ',').replace('_', '.')


def _paid_note(card: Card) -> str:
    """Why the card closed by itself: the installments settled while it was open."""
    paid = list(Transaction.objects.filter(
        company_id=card.company_id, contact_id=card.contact_id, type=TransactionType.INFLOW,  # type:ignore
        status=TransactionStatus.REALIZED, updated_at__gte=card.created_at,
    ).order_by('date', 'id')[:6])
    if not paid:
        return 'Resolvido automaticamente: nenhuma parcela em atraso'
    items = [f"{t.reference or 'parcela'} de {_brl(t.amount)} paga em {t.date:%d/%m/%Y}" for t in paid[:5]]
    return 'Resolvido automaticamente: ' + '; '.join(items) + ('; …' if len(paid) > 5 else '')



def send_to_dunning_service(*, user: User, contact_id: int) -> list[Card]:
    """From the customer page: one card per company where they have late installments,
    whatever the start date. Already open cards are returned as they are."""
    today = timezone.localdate()
    companies = list_companies_service(user=user)
    late = (_late(today).filter(contact_id=contact_id, company__in=companies)
            .values('company_id').annotate(since=Min('date')))
    if not late:
        raise ValidationError('This customer has no overdue installments')
    first = Stage.objects.first()
    ids = []
    with pghistory.context(user=user.pk):
        for r in late:
            card = Card.objects.filter(company_id=r['company_id'], contact_id=contact_id, closed_at__isnull=True).first() \
                or _open_card(r['company_id'], contact_id, r['since'], today, first)  # type:ignore
            ids.append(card.pk)
    return list(_cards_for(user, today).filter(pk__in=ids))


# Cards

def _cards_for(user: User, today: dt.date):
    critical_since = today - dt.timedelta(days=Config.get().critical_days)
    overdue = _late(today).filter(company_id=OuterRef('company_id'), contact_id=OuterRef('contact_id'),
                                  date__gte=OuterRef('overdue_since'))
    pending = Activity.objects.filter(card=OuterRef('pk'), done_at__isnull=True, skipped=False)
    return (Card.objects.filter(company__in=list_companies_service(user=user)).exclude(outcome=Outcome.DISMISSED)
            .select_related('company', 'contact', 'stage', 'assignee')
            .annotate(
                overdue_amount=Coalesce(Subquery(overdue.values('contact_id').annotate(s=Sum('amount')).values('s')),
                                        Value(ZERO), output_field=MONEY),
                overdue_count=Coalesce(Subquery(overdue.values('contact_id').annotate(n=Count('id')).values('n')), 0),
                oldest_overdue=Subquery(overdue.order_by('date').values('date')[:1]),
                agreement=Exists(overdue.filter(collection_case__isnull=False)),  # a court agreement installment is late
                next_activity=Subquery(pending.order_by('due_date', 'id').values('due_date')[:1]),
                next_activity_title=Subquery(pending.order_by('due_date', 'id').values('title')[:1]),
                late_activities=Coalesce(Subquery(pending.filter(due_date__lt=today).values('card')
                                                  .annotate(n=Count('id')).values('n')), 0),
                critical=Case(When(Q(stage__severity=Severity.CRITICAL) | Q(overdue_since__lte=critical_since), then=True),
                              default=False, output_field=BooleanField()),
            ))


def list_cards_service(*, user: User, outcome: str = Outcome.OPEN, assignee_id=None, company_id=None, contact_id=None,
                       search: str | None = None):
    """Open cards (the board) or the closed ones of an outcome, latest first."""
    sync_cards_service()
    qs = _cards_for(user, timezone.localdate())
    if outcome == 'all':
        qs = qs.order_by(F('closed_at').desc(nulls_first=True), '-id')
    else:
        qs = qs.filter(outcome=outcome)
        if outcome != Outcome.OPEN:
            qs = qs.order_by('-closed_at', '-id')
    if assignee_id:
        qs = qs.filter(assignee_id=assignee_id)
    if company_id:
        qs = qs.filter(company_id__in=company_id)
    if contact_id:
        qs = qs.filter(contact_id=contact_id)
    if search:
        qs = qs.filter(Q(contact__name__icontains=search) | Q(contact__company_name__icontains=search))
    return qs


def get_card_service(*, user: User, card_id: int) -> Card:
    return _cards_for(user, timezone.localdate()).get(pk=card_id)


def card_installments_service(*, user: User, card_id: int):
    from apps.integrations.asaas import charge_url, ensure_charge

    card = get_card_service(user=user, card_id=card_id)
    today = timezone.localdate()
    installments = list(_overdue_of(card, today).select_related('sale__product', 'series').order_by('date', 'id'))
    can_charge = has_permission(user, 'dunning', CHANGE)
    for tx in installments:  # {link} of the messages: missing charges are created due today
        try:
            tx.asaas_url = ensure_charge(tx, today) if can_charge else charge_url(tx)
        except ValidationError as e:
            tx.asaas_url, tx.asaas_error = '', '; '.join(e.messages)
    return installments


def assignees_service():
    """Users who can work the funnel."""
    return [u for u in User.objects.filter(is_active=True).order_by('name', 'email') if has_permission(u, 'dunning', CHANGE)]


def update_card_service(*, user: User, card_id: int, **fields) -> Card:
    card = get_card_service(user=user, card_id=card_id)
    if 'assignee_id' in fields and fields['assignee_id'] is not None:
        if fields['assignee_id'] not in {u.pk for u in assignees_service()}:
            raise ValidationError('This user cannot be responsible for collections')
    moved = False
    with transaction.atomic(), pghistory.context(user=user.pk):
        if 'stage_id' in fields:
            if card.closed_at:
                raise ValidationError('Este card já está fechado')
            new_stage = Stage.objects.get(pk=fields.pop('stage_id'))
            moved, card.stage = new_stage != card.stage, new_stage
        paid_on, paid_amounts = fields.pop('paid_on', None), fields.pop('paid_amounts', None)
        if 'outcome' in fields:
            _close(user, card, fields.pop('outcome'), fields.pop('legal_case_id', None), paid_on, paid_amounts)
        for field, value in fields.items():
            setattr(card, field, value)
        card.save()
        if moved and not card.closed_at:
            _start_cadence(card)
    return get_card_service(user=user, card_id=card_id)


def _close(user: User, card: Card, outcome: str, legal_case_id: int | None = None, paid_on=None,
           paid_amounts: dict[int, Decimal] | None = None) -> None:
    if card.closed_at:
        raise ValidationError('Este card já está fechado')
    today = timezone.localdate()
    if outcome == Outcome.RESOLVED:
        overdue = list(_overdue_of(card, today).order_by('date', 'id'))
        if overdue and paid_on is None:
            raise ValidationError('Ainda há parcelas em atraso: informe a data do pagamento para dar baixa')
        if overdue:  # resolved = paid: settles the late installments (same path as the transactions screen)
            from apps.finance.services import bulk_update_transactions_service
            check_permission(user, 'transactions', CHANGE)
            changed = [t for t in overdue if (paid_amounts or {}).get(t.pk) not in (None, t.amount)]
            if any(paid_amounts[t.pk] <= 0 for t in changed):  # type:ignore
                raise ValidationError('Valor pago deve ser maior que zero')
            for t in changed:  # paid with fine/interest: the installment takes the amount really paid (Asaas too)
                t.amount, t.updated_at = paid_amounts[t.pk], timezone.now()  # type:ignore
            Transaction.objects.bulk_update(changed, ['amount', 'updated_at'])
            bulk_update_transactions_service(user=user, ids=[t.pk for t in overdue], status=TransactionStatus.REALIZED, date=paid_on)
            CardNote.objects.create(card=card, author=user, text='Baixa ao resolver: ' + '; '.join(
                f"{t.reference or 'parcela'} de {_brl(t.amount)} paga em {paid_on:%d/%m/%Y}" for t in overdue))
    elif outcome == Outcome.LEGAL:
        # the case is opened first with the legal form (every field required); creating it already
        # linked the customer's open installments (they leave the funnel)
        card.legal_case = CollectionCase.objects.filter(
            pk=legal_case_id, company_id=card.company_id, contact_id=card.contact_id).first()  # type:ignore
        if card.legal_case is None:
            raise ValidationError('Preencha antes o formulário da ação no jurídico')
    else:
        raise ValidationError('Situação inválida')
    card.outcome, card.closed_at = outcome, today


def dismiss_card_service(*, user: User, card_id: int) -> None:
    """"Delete": leaves the funnel; the customer is back only when a newer installment falls due late."""
    card = get_card_service(user=user, card_id=card_id)
    with transaction.atomic(), pghistory.context(user=user.pk):
        card.outcome, card.closed_at = Outcome.DISMISSED, timezone.localdate()
        card.save()


# Activities

def _activity_for(user: User, activity_id: int) -> Activity:
    return Activity.objects.select_related('card').get(pk=activity_id, card__company__in=list_companies_service(user=user))


def list_activities_service(*, user: User, card_id: int):
    get_card_service(user=user, card_id=card_id)
    return Activity.objects.filter(card_id=card_id, skipped=False).select_related('done_by').order_by(F('done_at').desc(nulls_first=True), 'due_date', 'id')


def create_activity_service(*, user: User, card_id: int, **fields) -> Activity:
    card = get_card_service(user=user, card_id=card_id)
    with transaction.atomic(), pghistory.context(user=user.pk):
        return Activity.objects.create(card=card, **fields)


def update_activity_service(*, user: User, activity_id: int, done: bool | None = None, **fields) -> Activity:
    activity = _activity_for(user, activity_id)
    if done is True and not activity.done_at:
        activity.done_at, activity.done_by = timezone.now(), user
    elif done is False:
        activity.done_at, activity.done_by, activity.answered = None, None, None
    for field, value in fields.items():
        setattr(activity, field, value)
    with transaction.atomic(), pghistory.context(user=user.pk):
        activity.save()
        if done is False and activity.step_id:  # type:ignore  # reopened: the step created after it goes away
            Activity.objects.filter(card_id=activity.card_id, step__isnull=False, done_at__isnull=True, skipped=False,  # type:ignore
                                    created_at__gt=activity.created_at).update(skipped=True)
        _advance(activity.card)
    return activity


def delete_activity_service(*, user: User, activity_id: int) -> None:
    activity = _activity_for(user, activity_id)
    with transaction.atomic(), pghistory.context(user=user.pk):
        if activity.step_id:  # type:ignore  # cadence step: hidden (not created again); the cadence moves on
            activity.skipped, activity.done_at = True, timezone.now()
            activity.save(update_fields=['skipped', 'done_at'])
            _advance(activity.card)
        else:
            activity.delete()


def agenda_service(*, user: User, assignee_id=None, until: dt.date | None = None):
    """Pending activities of open cards up to a date (default today): the daily to-do list."""
    sync_cards_service()
    qs = (Activity.objects.filter(done_at__isnull=True, skipped=False, card__closed_at__isnull=True,
                                  card__company__in=list_companies_service(user=user),
                                  due_date__lte=until or timezone.localdate())
          .select_related('card__contact', 'card__company', 'card__assignee', 'card__stage'))
    return qs.filter(card__assignee_id=assignee_id) if assignee_id else qs


# Productivity (PDF 10.4)

def productivity_service(*, user: User, start: dt.date, end: dt.date) -> dict:
    today = timezone.localdate()
    companies = list_companies_service(user=user)
    acts = Activity.objects.filter(card__company__in=companies, skipped=False)
    done = acts.filter(done_at__date__range=(start, end))
    pending = acts.filter(done_at__isnull=True, card__closed_at__isnull=True)
    rows: dict[int | None, dict] = {}

    def row(uid, name):
        return rows.setdefault(uid, {'user_id': uid, 'name': name, 'done': 0, 'messages': 0, 'calls': 0,
                                     'no_answer': 0, 'pending': 0, 'late': 0})
    for r in done.values('done_by', 'done_by__name', 'done_by__email', 'kind', 'answered').annotate(n=Count('id')):
        x = row(r['done_by'], r['done_by__name'] or r['done_by__email'] or '—')
        x['done'] += r['n']
        if r['kind'] in ('message', 'call'):
            x[f"{r['kind']}s"] += r['n']
        if r['answered'] is False:
            x['no_answer'] += r['n']
    for r in pending.values('card__assignee', 'card__assignee__name', 'card__assignee__email').annotate(
            n=Count('id'), late=Count('id', filter=Q(due_date__lt=today))):
        x = row(r['card__assignee'], r['card__assignee__name'] or r['card__assignee__email'] or 'Sem responsável')
        x['pending'] += r['n']
        x['late'] += r['late']

    cards = Card.objects.filter(company__in=companies)
    closed = cards.filter(closed_at__range=(start, end))
    return {
        'open_cards': cards.filter(closed_at__isnull=True).count(),
        'overdue_amount': _overdue(today).filter(company__in=companies).aggregate(s=Coalesce(Sum('amount'), Value(ZERO), output_field=MONEY))['s'],
        'resolved': closed.filter(outcome__in=[Outcome.RESOLVED, Outcome.RENEGOTIATED]).count(),  # paid or renegotiated
        'to_legal': closed.filter(outcome=Outcome.LEGAL).count(),
        'people': sorted(rows.values(), key=lambda x: x['name']),
    }


# Settings: stages and cadence

def save_stage_service(*, user: User, stage_id: int | None = None, **fields) -> Stage:
    stage = Stage.objects.get(pk=stage_id) if stage_id else Stage()
    for field, value in fields.items():
        setattr(stage, field, value)
    with transaction.atomic(), pghistory.context(user=user.pk):
        stage.save()
    return stage


def delete_stage_service(*, user: User, stage_id: int) -> None:
    stage = Stage.objects.get(pk=stage_id)
    if stage.cards.filter(closed_at__isnull=True).exists():
        raise ValidationError('This stage has cards')
    other = Stage.objects.exclude(pk=stage_id).first()
    if other is None:
        raise ValidationError('The funnel needs at least one stage')
    with transaction.atomic(), pghistory.context(user=user.pk):
        stage.cards.update(stage=other)  # closed cards keep a stage
        stage.delete()


def save_cadence_service(*, user: User, cadence_id: int | None = None, steps: list[dict], **fields) -> Cadence:
    """Cadence + its steps in one go: steps keep their id (activities point to them), missing ones are removed."""
    cadence = Cadence.objects.get(pk=cadence_id) if cadence_id else Cadence()
    if Cadence.objects.filter(stage_id=fields['stage_id']).exclude(pk=cadence.pk).exists():
        raise ValidationError('Esta etapa já tem uma cadência')
    if not steps:
        raise ValidationError('A cadência precisa de pelo menos um passo')
    for field, value in fields.items():
        setattr(cadence, field, value)
    with transaction.atomic(), pghistory.context(user=user.pk):
        cadence.save()
        keep = []
        for position, data in enumerate(steps):
            step = cadence.steps.filter(pk=data.pop('id', None)).first() or CadenceStep(cadence=cadence)
            for field, value in data.items():
                setattr(step, field, value)
            step.position = position
            step.save()
            keep.append(step.pk)
        cadence.steps.exclude(pk__in=keep).delete()
    return cadence


def delete_cadence_service(*, user: User, cadence_id: int) -> None:
    with transaction.atomic(), pghistory.context(user=user.pk):
        Cadence.objects.get(pk=cadence_id).delete()


def update_config_service(*, start_date: dt.date | None, critical_days: int, attention_days: int,
                          legal_critical: bool) -> Config:
    if attention_days > critical_days:
        raise ValidationError('Attention days must not exceed critical days')
    config = Config.get()
    config.start_date, config.critical_days = start_date, critical_days
    config.attention_days, config.legal_critical = attention_days, legal_critical
    config.save()
    return config


# Customer situation (PDF 15): critical > attention > ok, worst case among the user's companies

def situations_service(*, user: User, contact_ids=None) -> dict[int, str]:
    """contact_id -> 'ok' | 'attention' | 'critical', for customers (contacts with inflows or sales).
    Red: open legal action (if `legal_critical`), late for `critical_days` or more, or card in a critical stage.
    Yellow: late for `attention_days` or more, open legal action otherwise, or an open card. Unrecoverable is a separate mark (legal) and changes nothing here."""
    from apps.legal.models import CollectionCase
    from apps.sales.models import Sale

    today = timezone.localdate()
    companies = list_companies_service(user=user)
    config = Config.get()
    critical_since = today - dt.timedelta(days=config.critical_days)
    attention_since = today - dt.timedelta(days=config.attention_days)

    def scoped(qs, field='contact_id'):
        qs = qs.filter(company__in=companies)
        return qs.filter(**{f'{field}__in': contact_ids}) if contact_ids is not None else qs

    customers = set(scoped(Transaction.objects.filter(type=TransactionType.INFLOW)).values_list('contact_id', flat=True)) \
        | set(scoped(Sale.objects.all()).values_list('contact_id', flat=True))
    result = {c: 'ok' for c in customers if c}
    rank = {'ok': 0, 'attention': 1, 'critical': 2}

    def mark(contact_id, level):
        if rank[level] > rank[result.get(contact_id, 'ok')]:
            result[contact_id] = level
    for contact_id, since in scoped(_overdue(today)).values('contact_id').annotate(since=Min('date')).values_list('contact_id', 'since'):
        if since <= attention_since:
            mark(contact_id, 'critical' if since <= critical_since else 'attention')
    for contact_id, severity in scoped(Card.objects.filter(closed_at__isnull=True)).values_list('contact_id', 'stage__severity'):
        mark(contact_id, 'critical' if severity == Severity.CRITICAL else 'attention')
    for contact_id in scoped(CollectionCase.objects.filter(closed_at__isnull=True)).values_list('contact_id', flat=True):
        mark(contact_id, 'critical' if config.legal_critical else 'attention')
    return result


# Team notes

def list_notes_service(*, user: User, card_id: int):
    return CardNote.objects.filter(card=get_card_service(user=user, card_id=card_id)).select_related('author')


def add_note_service(*, user: User, card_id: int, text: str, kind: str = InteractionKind.NOTE,
                     occurred_at: dt.datetime | None = None, promise_date: dt.date | None = None,
                     promise_amount: Decimal | None = None, follow_up_date: dt.date | None = None,
                     follow_up_title: str = '') -> CardNote:
    """Interaction with the customer, dated when it happened. A follow-up date creates the next activity
    (e.g. "Verificar pagamento" on the promised day) in the same step."""
    if not text.strip():
        raise ValidationError('Empty note')
    card = get_card_service(user=user, card_id=card_id)
    with transaction.atomic(), pghistory.context(user=user.pk):
        note = CardNote.objects.create(
            card=card, author=user, kind=kind, text=text.strip(), occurred_at=occurred_at or timezone.now(),
            promise_date=promise_date if kind == InteractionKind.PROMISE else None,
            promise_amount=promise_amount if kind == InteractionKind.PROMISE else None,
        )
        if follow_up_date:
            Activity.objects.create(card=card, kind=ActivityKind.TASK, title=(follow_up_title.strip() or 'Follow-up')[:120],
                                    due_date=follow_up_date)
    return note


def flex_card_service(*, user: User, card_id: int, due: dt.date | None = None,
                      transaction_ids: list[int] | None = None, installments: list[dict] | None = None) -> Card:
    """More time for a late customer: the installments keep their due dates (still late: the card stays as it is),
    only the Asaas charges move to `due`; a "Verificar pagamento" activity is set for that day. Default: every late
    installment of the card."""
    card = get_card_service(user=user, card_id=card_id)
    if card.closed_at:
        raise ValidationError('Este card já está fechado')
    late = _overdue_of(card, timezone.localdate()).select_related('contact', 'sale__product', 'series').order_by('date', 'id')
    ids = [item['transaction_id'] for item in installments] if installments is not None else transaction_ids
    if ids and len(ids) != len(set(ids)):
        raise ValidationError('Parcela repetida')
    txs = list(late.filter(pk__in=ids) if ids else late)
    if not txs or (ids and len(txs) != len(ids)):
        raise ValidationError('Selecione parcelas em atraso deste card')
    due_by_transaction = ({item['transaction_id']: item['due'] for item in installments}
                          if installments is not None else {tx.pk: due for tx in txs})
    flex(user, card, txs, due_by_transaction=due_by_transaction)
    return get_card_service(user=user, card_id=card_id)


def flex(user: User, card: Card, txs: list[Transaction], due: dt.date | None = None, *,
         due_by_transaction: dict[int, dt.date] | None = None) -> None:
    from apps.integrations.asaas import move_charge

    dates = due_by_transaction or {tx.pk: due for tx in txs}
    if any(dates.get(tx.pk) is None or dates[tx.pk] < timezone.localdate() for tx in txs):
        raise ValidationError('A nova data não pode ser anterior a hoje')

    moved = []

    def record_flex(items: list[Transaction]) -> None:
        for day in sorted({dates[tx.pk] for tx in items}):
            group = [tx for tx in items if dates[tx.pk] == day]
            with transaction.atomic(), pghistory.context(user=user.pk):
                Activity.objects.create(card=card, kind=ActivityKind.TASK, title='Verificar pagamento', due_date=day)
                CardNote.objects.create(card=card, author=user, text=f'Vencimento flexibilizado para {day:%d/%m/%Y}: ' + '; '.join(
                    f"{t.reference or 'parcela'} de {_brl(t.amount)} (venc. {t.date:%d/%m/%Y})" for t in group))

    try:
        for tx in txs:  # one Asaas call per installment, like create_charges_service
            move_charge(tx, dates[tx.pk])
            tx.flex_due = dates[tx.pk]
            with transaction.atomic(), pghistory.context(user=user.pk):
                tx.save(update_fields=['flex_due', 'updated_at'])
            moved.append(tx)
    except Exception:
        record_flex(moved)
        raise
    record_flex(moved)


def flex_card_of(tx: Transaction) -> Card | None:
    """Open card collecting this late installment: pushing its due date to today or later is a flex there."""
    card = Card.objects.filter(company_id=tx.company_id, contact_id=tx.contact_id, closed_at__isnull=True).first()  # type:ignore
    return card if card and _overdue_of(card, timezone.localdate()).filter(pk=tx.pk).exists() else None


def renegotiate_card_service(*, user: User, card_id: int, total: Decimal, count: int, first_due: dt.date,
                             down_payment: Decimal | None = None, down_payment_date: dt.date | None = None,
                             close_contract: bool = False) -> Card:
    """New terms: every open installment of the customer (late and future, not with legal) is replaced,
    in the transactions and on Asaas; the card closes as renegotiated."""
    from apps.finance.services import add_months, delete_transaction_service, split_amount
    from apps.integrations import asaas
    from apps.sales.models import Sale, SaleStatus

    check_permission(user, 'transactions', CHANGE)
    card = get_card_service(user=user, card_id=card_id)
    if card.closed_at:
        raise ValidationError('Este card já está fechado')
    if down_payment and not down_payment_date:
        raise ValidationError('Informe a data da entrada')
    rest = total - (down_payment or 0)
    if rest < Decimal('0.01') * count:
        raise ValidationError('O valor total precisa ser maior que a entrada')
    old = list(Transaction.objects.filter(company_id=card.company_id, contact_id=card.contact_id, type=TransactionType.INFLOW,  # type:ignore
                                          status=TransactionStatus.PLANNED, collection_case__isnull=True).order_by('date', 'id'))
    if not old:
        raise ValidationError('O cliente não tem parcelas em aberto para renegociar')
    sale_ids = {t.sale_id for t in old if t.sale_id}  # type:ignore
    sale_id = sale_ids.pop() if len(sale_ids) == 1 else None
    charged = any(t.asaas_id for t in old)
    subgroup_id = old[-1].subgroup_id  # type:ignore
    amounts = split_amount(rest, count)
    rows = [('Entrada', down_payment_date, down_payment)] if down_payment else []
    rows += [(f'{i + 1}/{count}', add_months(first_due, i), value) for i, value in enumerate(amounts)]
    terms = f'Renegociação de {_brl(total)}: ' \
        + (f'entrada de {_brl(down_payment)} em {down_payment_date:%d/%m/%Y} + ' if down_payment else '') \
        + f'{count}x de {_brl(amounts[-1])} a partir de {first_due:%d/%m/%Y}' \
        + f' (substituiu {len(old)} parcela(s) em aberto, {_brl(sum(t.amount for t in old))})' \
        + ('; contrato encerrado' if close_contract else '')
    for t in old:  # each one also cancels its open charge on Asaas
        delete_transaction_service(user=user, transaction_id=t.pk)
    with transaction.atomic(), pghistory.context(user=user.pk):
        Transaction.objects.bulk_create(
            Transaction(company_id=card.company_id, contact_id=card.contact_id, subgroup_id=subgroup_id, sale_id=sale_id,  # type:ignore
                        sale_part=(SalePart.DOWN_PAYMENT if ref == 'Entrada' else SalePart.INSTALLMENT) if sale_id else '',
                        type=TransactionType.INFLOW, status=TransactionStatus.PLANNED, date=date, amount=value, reference=ref)
            for ref, date, value in rows
        )
        if close_contract and sale_id:
            Sale.objects.filter(pk=sale_id).update(status=SaleStatus.CANCELED)
        card.outcome, card.closed_at = Outcome.RENEGOTIATED, timezone.localdate()
        card.save(update_fields=['outcome', 'closed_at', 'updated_at'])
        CardNote.objects.create(card=card, author=user, text=terms)
    if charged and sale_id:  # the old ones were charged on Asaas: the new ones are too
        asaas.create_charges_service(user=user, sale_id=sale_id)
    return get_card_service(user=user, card_id=card_id)
