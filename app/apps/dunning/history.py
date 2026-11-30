"""Customer page, read side of collection: the timeline (what was done and what happened with the customer)
and the change log (who changed what and when). Both cover every company the user can see."""

import datetime as dt

import pghistory.models
from django.apps import apps as django_apps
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


# Change log

CONTACT_FIELDS = {
    'name': 'nome', 'company_name': 'razão social', 'document': 'CPF/CNPJ', 'email': 'e-mail', 'phone': 'telefone',
    'kind': 'tipo', 'notes': 'observações', 'postal_code': 'CEP', 'address_number': 'número',
    'address_complement': 'complemento', 'address_district': 'bairro',
}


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


def customer_log_service(*, user: User, contact_id: int) -> list[dict]:
    """Newest first: customer data changes, collection stage/outcome/assignee, activities created, ticked and
    unticked (when and by whom), interactions registered and calls."""
    Contact.objects.get(pk=contact_id)
    raw = []  # (at, user id, text)
    for e in _events(Contact, [contact_id]):
        if e.pgh_label == 'insert':
            raw.append((e.pgh_created_at, e.pgh_context, 'Cliente cadastrado'))
        elif fields := [CONTACT_FIELDS[f] for f in (e.pgh_diff or {}) if f in CONTACT_FIELDS]:
            raw.append((e.pgh_created_at, e.pgh_context, f'Cadastro: {", ".join(fields)}'))
    if has_permission(user, 'dunning', VIEW):
        cards = list(Card.objects.filter(contact_id=contact_id, company__in=list_companies_service(user=user))
                     .values_list('pk', flat=True))
        stages = {s.pk: s.name for s in Stage.objects.all()}
        users = {u.pk: _name(u) for u in User.objects.all()}
        for e in _events(Card, cards):
            raw += [(e.pgh_created_at, e.pgh_context, line) for line in _card_lines(e, stages, users)]
        activity_ids = Activity.objects.filter(card_id__in=cards).values_list('pk', flat=True)
        for e in _events(Activity, activity_ids):
            raw += [(e.pgh_created_at, e.pgh_context, line) for line in _activity_lines(e)]
        for n in CardNote.objects.filter(card_id__in=cards):
            raw.append((n.created_at, {'user': n.author_id}, f'Registrou: {InteractionKind(n.kind).label}'))
        for c in Call.objects.filter(contact_id=contact_id):
            raw.append((c.created_at, {'user': c.user_id}, f'Ligou para {c.called}: {_call_text(c).lower()}'))
    names = {u.pk: _name(u) for u in User.objects.filter(pk__in={(ctx or {}).get('user') for _, ctx, _ in raw})}
    return [{'at': at, 'user_name': names.get((ctx or {}).get('user')), 'source': (ctx or {}).get('source'), 'text': text}
            for at, ctx, text in sorted(raw, key=lambda r: r[0], reverse=True)]

