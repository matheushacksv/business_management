"""Customer page, read side of collection: the timeline (what was done and what happened with the customer)
and the change log (who changed what and when). Both cover every company the user can see."""

import datetime as dt

import pghistory.models
from django.apps import apps as django_apps
from django.db.models import Q
from django.utils import timezone

from apps.companies.services import list_companies_service
from apps.dunning.models import Activity, Card, CardNote, InteractionKind, Outcome, Stage
from apps.finance.models import Contact
from apps.integrations.models import Call
from apps.legal.models import CaseComment
from apps.users.models import User
from apps.users.permissions import VIEW, has_permission


def _name(user: User | None) -> str | None:
    return (user.name or user.email) if user else None


def _call_text(c: Call) -> str:
    if not c.answered_at:
        return 'Não atendida'
    if c.duration is None:
        return 'Atendida'
    return f'Atendida · {c.duration // 60}min{c.duration % 60:02d}s'


def _start_of(day: dt.date) -> dt.datetime:
    return timezone.make_aware(dt.datetime.combine(day, dt.time()))


def customer_timeline_service(*, user: User, contact_id: int) -> list[dict]:
    """Newest first: activities done, calls (answered or not, recording), interactions (replies, promises,
    agreements), legal case notes; and the activities still to do (kind "scheduled", on their due date)."""
    Contact.objects.get(pk=contact_id)
    companies = list_companies_service(user=user)
    items = []
    if has_permission(user, 'dunning', VIEW):
        cards = Card.objects.filter(contact_id=contact_id, company__in=companies)
        for a in Activity.objects.filter(card__in=cards, skipped=False).select_related('done_by', 'card__company'):
            items.append({
                'at': a.done_at or _start_of(a.due_date), 'kind': 'activity' if a.done_at else 'scheduled',
                'title': a.title, 'text': a.message or a.notes, 'user_name': _name(a.done_by),
                'company_name': a.card.company.name, 'activity_kind': a.kind,
            })
        for n in CardNote.objects.filter(card__in=cards).select_related('author', 'card__company'):
            items.append({
                'at': n.occurred_at, 'kind': 'interaction', 'title': n.get_kind_display(), 'text': n.text,
                'user_name': _name(n.author), 'company_name': n.card.company.name, 'interaction_kind': n.kind,
                'promise_date': n.promise_date, 'promise_amount': n.promise_amount,
            })
        for c in Call.objects.filter(contact_id=contact_id).select_related('user', 'activity'):
            items.append({
                'at': c.created_at, 'kind': 'call', 'title': f'Ligação para {c.called}', 'text': _call_text(c),
                'user_name': _name(c.user), 'answered': bool(c.answered_at), 'duration': c.duration,
                'record_url': c.record_url or None,
            })
    if has_permission(user, 'legal', VIEW):
        comments = CaseComment.objects.filter(case__contact_id=contact_id, case__company__in=companies)
        for m in comments.select_related('author', 'case__company'):
            items.append({
                'at': m.created_at, 'kind': 'legal', 'title': 'Jurídico', 'text': m.text,
                'user_name': _name(m.author), 'company_name': m.case.company.name,
            })
    return sorted(items, key=lambda i: i['at'], reverse=True)


# Change log of one card

def _events(model, ids) -> list:
    event_model = django_apps.get_model(model._meta.app_label, f'{model.__name__}Event')
    return list(pghistory.models.Events.objects.across(event_model).filter(pgh_obj_id__in=[str(i) for i in ids]))


def _card_lines(e, stages: dict, users: dict) -> list[str]:
    data = e.pgh_data
    if e.pgh_label == 'insert':
        return [f'Entrou na cobrança · etapa {stages.get(data["stage_id"], "?")}']
    diff, lines = e.pgh_diff or {}, []
    if 'stage_id' in diff:
        old, new = diff['stage_id']
        lines.append(f'Etapa: {stages.get(old, "?")} → {stages.get(new, "?")}')
    if 'outcome' in diff and diff['outcome'][1] != Outcome.OPEN:
        lines.append(f'Card encerrado: {Outcome(diff["outcome"][1]).label}')
    if 'assignee_id' in diff:
        lines.append(f'Responsável: {users.get(diff["assignee_id"][1], "ninguém")}')
    return lines


def _activity_lines(e) -> list[str]:
    title, diff = e.pgh_data['title'], e.pgh_diff or {}
    if e.pgh_label == 'insert':
        return [] if e.pgh_data['step_id'] else [f'Criou a atividade "{title}" para {dt.date.fromisoformat(e.pgh_data["due_date"]):%d/%m/%Y}']
    if e.pgh_label == 'delete':
        return [f'Excluiu a atividade "{title}"']
    if 'done_at' in diff:
        return [f'Concluiu "{title}"' if diff['done_at'][1] else f'Desmarcou "{title}"']
    if 'skipped' in diff and diff['skipped'][1]:
        return [f'Excluiu a atividade "{title}"']
    return []


def card_log_service(*, user: User, card_id: int) -> list[dict]:
    """Newest first, this card only: stage/outcome/assignee changes, activities created, ticked and unticked
    (when and by whom), interactions registered and the calls made while it was open."""
    from apps.dunning.services import get_card_service
    card = get_card_service(user=user, card_id=card_id)
    stages = {s.pk: s.name for s in Stage.objects.all()}
    users = {u.pk: _name(u) for u in User.objects.all()}
    raw = []  # (at, pghistory context, text)
    for e in _events(Card, [card.pk]):
        raw += [(e.pgh_created_at, e.pgh_context, line) for line in _card_lines(e, stages, users)]
    for e in _events(Activity, Activity.objects.filter(card=card).values_list('pk', flat=True)):
        raw += [(e.pgh_created_at, e.pgh_context, line) for line in _activity_lines(e)]
    for n in card.notes.all():  # type:ignore
        raw.append((n.created_at, {'user': n.author_id}, f'Registrou: {InteractionKind(n.kind).label}'))
    # calls from its activities, or to the customer while the card was open
    end = timezone.make_aware(dt.datetime.combine(card.closed_at, dt.time.max)) if card.closed_at else None
    calls = Call.objects.filter(Q(activity__card=card) | Q(activity__isnull=True, contact_id=card.contact_id,
                                                         created_at__gte=card.created_at, **({'created_at__lte': end} if end else {})))
    for c in calls:
        raw.append((c.created_at, {'user': c.user_id}, f'Ligou para {c.called}: {_call_text(c).lower()}'))
    return [{'at': at, 'user_name': users.get((ctx or {}).get('user')), 'source': (ctx or {}).get('source'), 'text': text}
            for at, ctx, text in sorted(raw, key=lambda r: r[0], reverse=True)]
