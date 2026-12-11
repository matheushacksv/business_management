"""Write actions of the admin assistant (phase 2). The model calls a `propose_*` tool: the arguments are checked now
and stored as a pending Action, shown to the user as a card. Only when the user confirms does the change run, through
the same services the screens use, and it is checked again then (the data may have changed in between)."""

import datetime as dt
from decimal import Decimal, InvalidOperation

import pghistory
from django.core.exceptions import ObjectDoesNotExist, PermissionDenied, ValidationError
from django.db import transaction
from django.utils import timezone

from apps.assistant.models import Action, ActionStatus, Conversation
from apps.dunning.models import ActivityKind
from apps.dunning.services import _brl, create_activity_service, get_card_service
from apps.finance.models import Account, Invoice, TransactionStatus, TransactionType
from apps.finance.services import (
    check_customer, get_contact_service, get_transaction_service, split_transaction_service, update_contact_service,
    update_transaction_service,
)
from apps.integrations.asaas import _config, _label, ensure_charge
from apps.integrations.invoices import MAX as MAX_INVOICES, issuable, issue_invoices_service
from apps.tasks.models import Priority, Sector
from apps.tasks.services import create_task_service
from apps.users.models import User

PREFIX = 'propose_'
ERRORS = (ValidationError, ObjectDoesNotExist, LookupError, ValueError)  # bad data: the action fails, nothing changes


def _date(value, field: str) -> dt.date:
    try:
        return dt.date.fromisoformat(str(value))
    except ValueError:
        raise ValueError(f'{field}: data inválida, use AAAA-MM-DD')


def _br(day) -> str:
    return dt.date.fromisoformat(str(day)).strftime('%d/%m/%Y')


def _planned(user: User, transaction_id: int):
    tx = get_transaction_service(user=user, transaction_id=int(transaction_id))
    if tx.status != TransactionStatus.PLANNED:
        raise ValidationError('Este lançamento já está realizado: só lançamentos previstos podem ser alterados aqui')
    if tx.transfer_id:  # type:ignore
        raise ValidationError('Transferências se alteram na tela de lançamentos')
    return tx


def _tx_lines(tx) -> list[str]:
    label = _label(tx)
    return [*([f'Cliente: {tx.contact.name}'] if tx.contact else []),
            f'{label[:1].upper()}{label[1:]} · vencimento {tx.date:%d/%m/%Y}', f'Valor: {_brl(tx.amount)}']


# Each kind: check(user, args) -> (params, title, lines, link), run at propose and again at confirm with the stored
# params; apply(user, params) -> result text (or (text, failed) when what it did must be kept even if it failed),
# run only on confirm.

def _check_settle(user, args):
    tx = _planned(user, args['transaction_id'])
    paid_on = _date(args.get('paid_on') or timezone.localdate(), 'paid_on')
    if paid_on > timezone.localdate():
        raise ValidationError('A data do pagamento não pode ser no futuro')
    try:
        amount = Decimal(str(args.get('amount') or tx.amount)).quantize(Decimal('0.01'))
    except InvalidOperation:
        raise ValueError('amount: valor inválido')
    if amount <= 0:
        raise ValidationError('O valor pago precisa ser maior que zero')
    account = Account.objects.get(pk=args['account_id'], company_id=tx.company_id) if args.get('account_id') else tx.account  # type:ignore
    lines = [*_tx_lines(tx), f'Pago: {_brl(amount)} em {paid_on:%d/%m/%Y}']
    if amount < tx.amount:
        lines.append(f'Pagamento parcial: {_brl(tx.amount - amount)} continua em aberto')
    if account:
        lines.append(f'Forma de pagamento: {account.name}')
    params = {'transaction_id': tx.pk, 'paid_on': paid_on.isoformat(), 'amount': str(amount),
              'account_id': account.pk if account else None}
    return params, 'Dar baixa', lines, f'/transactions?transaction={tx.pk}'


def _apply_settle(user, p):
    tx = get_transaction_service(user=user, transaction_id=p['transaction_id'])
    amount, paid_on = Decimal(p['amount']), dt.date.fromisoformat(p['paid_on'])
    fields = {'status': TransactionStatus.REALIZED, 'date': paid_on, 'account_id': p['account_id']}
    if amount < tx.amount:  # partial payment: split like the drawer, the rest stays planned on its due date
        part, _rest = split_transaction_service(user=user, transaction_id=tx.pk, amount=amount, date=paid_on, paid=False,
                                                rest_date=tx.date)
        update_transaction_service(user=user, transaction_id=part.pk, **fields)
        return f'Baixa parcial de {_brl(amount)}; {_brl(tx.amount - amount)} continua em aberto'
    if amount != tx.amount:
        fields['amount'] = amount
    update_transaction_service(user=user, transaction_id=tx.pk, **fields)
    return f'Baixa de {_brl(amount)} em {paid_on:%d/%m/%Y}'


def _check_due_date(user, args):
    tx = _planned(user, args['transaction_id'])
    new_date = _date(args['new_date'], 'new_date')
    if new_date == tx.date:
        raise ValidationError('O lançamento já vence nessa data')
    lines = [*_tx_lines(tx), f'Novo vencimento: {new_date:%d/%m/%Y}']
    return ({'transaction_id': tx.pk, 'new_date': new_date.isoformat()}, 'Mudar vencimento', lines,
            f'/transactions?transaction={tx.pk}')


def _apply_due_date(user, p):
    update_transaction_service(user=user, transaction_id=p['transaction_id'], date=dt.date.fromisoformat(p['new_date']))
    return f'Vencimento alterado para {_br(p["new_date"])}'


def _check_activity(user, args):
    card = get_card_service(user=user, card_id=int(args['card_id']))
    if card.closed_at:
        raise ValidationError('Este card de cobrança já foi encerrado')
    title, notes = str(args.get('title') or '').strip(), str(args.get('notes') or '').strip()
    if not title or len(title) > 120:
        raise ValidationError('Título da atividade: de 1 a 120 caracteres')
    due = _date(args['due_date'], 'due_date')
    lines = [f'Cliente: {card.contact.name}', f'Atividade: {title}', f'Para: {due:%d/%m/%Y}', *([f'Obs.: {notes}'] if notes else [])]
    return ({'card_id': card.pk, 'title': title, 'due_date': due.isoformat(), 'notes': notes},
            'Nova atividade de cobrança', lines, f'/dunning?card={card.pk}')


def _apply_activity(user, p):
    create_activity_service(user=user, card_id=p['card_id'], kind=ActivityKind.TASK, title=p['title'],
                            due_date=dt.date.fromisoformat(p['due_date']), notes=p['notes'])
    return 'Atividade criada'


def _check_note(user, args):
    contact = get_contact_service(contact_id=int(args['contact_id']))
    text = str(args.get('text') or '').strip()
    if not text or len(text) > 2000:
        raise ValidationError('Nota: de 1 a 2000 caracteres')
    return ({'contact_id': contact.pk, 'text': text}, 'Nota no cliente', [f'Cliente: {contact.name}', f'Nota: {text}'],
            f'/registers/contacts/{contact.pk}')


def _apply_note(user, p):
    notes = get_contact_service(contact_id=p['contact_id']).notes.strip()
    line = f'{timezone.localdate():%d/%m/%Y}: {p["text"]}'
    update_contact_service(contact_id=p['contact_id'], notes=f'{notes}\n\n{line}' if notes else line)
    return 'Nota salva nas observações do cliente'


def _check_charge(user, args):
    tx = _planned(user, args['transaction_id'])
    if tx.type != TransactionType.INFLOW or not tx.contact:
        raise ValidationError('Só recebimentos com cliente podem ser cobrados no Asaas')
    if tx.asaas_id:
        raise ValidationError(f'Este lançamento já tem cobrança no Asaas: {tx.asaas_url or tx.asaas_id}')
    _config(tx.company_id)  # type:ignore  # company without Asaas: refused now
    check_customer(tx.contact)
    return ({'transaction_id': tx.pk}, 'Gerar cobrança no Asaas',
            [*_tx_lines(tx), f'Cobrança com vencimento em {timezone.localdate():%d/%m/%Y}'], f'/transactions?transaction={tx.pk}')


def _apply_charge(user, p):
    return ensure_charge(get_transaction_service(user=user, transaction_id=p['transaction_id']), timezone.localdate())


def _check_invoices(user, args):
    ids = args['invoice_ids']
    if not isinstance(ids, list) or not 1 <= len(ids) <= MAX_INVOICES:
        raise ValidationError(f'invoice_ids: de 1 a {MAX_INVOICES} notas por vez')
    rows = issuable(user, [int(i) for i in ids])
    ok = [inv for _, inv, why in rows if not why]
    if not ok:
        raise ValidationError('Nenhuma nota pode ser emitida: ' + '; '.join(f'NF #{pk}: {why}' for pk, _, why in rows))

    def line(pk, inv, why):
        if inv is None:
            return f'NF #{pk} — {why}'
        tx = inv.transaction
        text = f'{inv.get_kind_display()} · {tx.contact.name if tx.contact else "sem cliente"} · {_brl(tx.amount)} · {_label(tx)}'
        return f'{text} — não será emitida: {why}' if why else text

    lines = [line(*r) for r in sorted(rows, key=lambda r: not r[2])]  # the ones that would fail first
    if len(lines) > 15:
        lines = [*lines[:15], f'e mais {len(lines) - 15}']
    lines.append(f'Total: {_brl(sum(i.transaction.amount for i in ok))} em {len(ok)} nota(s)')
    kinds = {i.kind for i in ok}
    link = '/invoices?direction=issue&reason=missing_invoice&transaction_status=realized' \
        + (f'&kind={kinds.pop()}' if len(kinds) == 1 else '')
    return {'invoice_ids': [pk for pk, _, _ in rows]}, f'Emitir {len(ok)} nota(s)', lines, link


def _apply_invoices(user, p):
    results = issue_invoices_service(user=user, invoice_ids=p['invoice_ids'], source='assistant')
    names = dict(Invoice.objects.filter(pk__in=p['invoice_ids']).values_list('pk', 'transaction__contact__name'))
    errors = [f'{names.get(r["invoice_id"]) or "NF #" + str(r["invoice_id"])}: {r["message"]}' for r in results if not r['ok']]
    sent = len(results) - len(errors)
    return f'{sent} enviada(s) para emissão' + (f'; {len(errors)} com erro: ' + '; '.join(errors) if errors else ''), not sent


def _check_task(user, args):
    title, description = str(args.get('title') or '').strip(), str(args.get('description') or '').strip()
    if not title or len(title) > 200:
        raise ValidationError('Título da tarefa: de 1 a 200 caracteres')
    priority = Priority(args.get('priority') or Priority.MEDIUM)
    due = _date(args['due_date'], 'due_date') if args.get('due_date') else None
    sector = Sector.objects.get(name__iexact=str(args['sector']).strip()) if args.get('sector') else None
    lines = [f'Tarefa: {title}', f'Prioridade: {priority.label}', *([f'Setor: {sector.name}'] if sector else []),
             *([f'Prazo: {due:%d/%m/%Y}'] if due else []), *([f'Descrição: {description}'] if description else [])]
    return ({'title': title, 'description': description, 'priority': priority.value,
             'due_date': due.isoformat() if due else None, 'sector': sector.name if sector else None},
            'Nova tarefa', lines, '/tasks')


def _apply_task(user, p):
    task = create_task_service(user=user, title=p['title'], description=p['description'], priority=p['priority'],
                               due_date=dt.date.fromisoformat(p['due_date']) if p['due_date'] else None,
                               sector=Sector.objects.get(name=p['sector']) if p['sector'] else None)
    return f'Tarefa #{task.pk} criada'


KINDS = {
    'settle_transaction': (_check_settle, _apply_settle),
    'change_due_date': (_check_due_date, _apply_due_date),
    'dunning_activity': (_check_activity, _apply_activity),
    'contact_note': (_check_note, _apply_note),
    'asaas_charge': (_check_charge, _apply_charge),
    'issue_invoices': (_check_invoices, _apply_invoices),
    'create_task': (_check_task, _apply_task),
}

_CONFIRM = ' Só PROPÕE: nada muda até o usuário clicar em Confirmar no card que aparece no chat.'
DEFINITIONS = [
    {'name': 'propose_settle_transaction', 'description': 'Propõe dar baixa (marcar como realizado/pago) em um lançamento '
     'previsto. paid_on = data do pagamento (AAAA-MM-DD, padrão hoje); amount = valor pago (padrão o valor da parcela; menor '
     'que a parcela vira pagamento parcial e o resto continua em aberto); account_id = forma de pagamento.' + _CONFIRM,
     'input_schema': {'type': 'object', 'properties': {
         'transaction_id': {'type': 'integer'}, 'paid_on': {'type': 'string'}, 'amount': {'type': 'string'},
         'account_id': {'type': 'integer'}}, 'required': ['transaction_id']}},
    {'name': 'propose_change_due_date', 'description': 'Propõe mudar o vencimento de um lançamento previsto (a cobrança '
     'no Asaas, se houver, é atualizada junto). new_date no formato AAAA-MM-DD.' + _CONFIRM,
     'input_schema': {'type': 'object', 'properties': {'transaction_id': {'type': 'integer'}, 'new_date': {'type': 'string'}},
                      'required': ['transaction_id', 'new_date']}},
    {'name': 'propose_dunning_activity', 'description': 'Propõe criar uma atividade (tarefa) em um card do funil de '
     'cobrança. due_date no formato AAAA-MM-DD.' + _CONFIRM,
     'input_schema': {'type': 'object', 'properties': {
         'card_id': {'type': 'integer'}, 'title': {'type': 'string'}, 'due_date': {'type': 'string'},
         'notes': {'type': 'string'}}, 'required': ['card_id', 'title', 'due_date']}},
    {'name': 'propose_contact_note', 'description': 'Propõe acrescentar uma nota (datada) nas observações da ficha do '
     'cliente.' + _CONFIRM,
     'input_schema': {'type': 'object', 'properties': {'contact_id': {'type': 'integer'}, 'text': {'type': 'string'}},
                      'required': ['contact_id', 'text']}},
    {'name': 'propose_asaas_charge', 'description': 'Propõe gerar a cobrança (boleto + Pix) no Asaas de um recebimento '
     'previsto, com vencimento hoje; ao confirmar, o resultado traz o link de pagamento.' + _CONFIRM,
     'input_schema': {'type': 'object', 'properties': {'transaction_id': {'type': 'integer'}}, 'required': ['transaction_id']}},
    {'name': 'propose_issue_invoices', 'description': 'Propõe emitir notas fiscais a clientes, uma ou várias (até 50): '
     'NF de produto pelo Bling; NF de serviço (NFS-e) pelo Asaas, vinculada à cobrança quando o lançamento tem uma, senão '
     'avulsa para o cliente. Só emita notas cujo lançamento esteja Realizado. invoice_ids = campo id de '
     'invoices_pending (direction=issue, transaction_status=realized). O card mostra as que não podem ser emitidas e por quê.' + _CONFIRM,
     'input_schema': {'type': 'object', 'properties': {'invoice_ids': {
         'type': 'array', 'items': {'type': 'integer'}, 'minItems': 1, 'maxItems': MAX_INVOICES}}, 'required': ['invoice_ids']}},
    {'name': 'propose_create_task', 'description': 'Propõe criar uma tarefa avulsa da equipe (aba Tarefas). priority: '
     'low|medium|high (padrão medium); due_date = prazo AAAA-MM-DD; sector = nome de um setor existente (Adm, '
     'Financeiro, Mkt, RH...).' + _CONFIRM,
     'input_schema': {'type': 'object', 'properties': {
         'title': {'type': 'string'}, 'description': {'type': 'string'},
         'priority': {'type': 'string', 'enum': list(Priority.values)}, 'due_date': {'type': 'string'},
         'sector': {'type': 'string'}}, 'required': ['title']}},
]


def is_proposal(name: str) -> bool:
    return name.startswith(PREFIX)


def payload(action: Action) -> dict:
    return {'id': action.pk, 'kind': action.kind, 'title': action.title, 'lines': action.lines, 'link': action.link,
            'status': action.status, 'result': action.result}


def _check(user: User, kind: str, args: dict):
    if kind not in KINDS:
        raise LookupError(f'Ação desconhecida: {kind}')
    try:
        return KINDS[kind][0](user, args)
    except ObjectDoesNotExist:
        raise LookupError('Registro não encontrado (ou de uma empresa sem acesso)')
    except KeyError as e:
        raise ValueError(f'Falta o argumento {e}')
    except (TypeError, InvalidOperation):
        raise ValueError('Argumentos inválidos')


def propose(*, user: User, conversation: Conversation, tool_use_id: str, name: str, args: dict) -> dict:
    if not user.is_admin:
        raise PermissionDenied('Assistente disponível só para administradores')
    kind = name.removeprefix(PREFIX)
    params, title, lines, link = _check(user, kind, args)
    action = Action.objects.create(conversation=conversation, tool_use_id=tool_use_id, kind=kind, params=params,
                                   title=title, lines=lines, link=link)
    return payload(action)


def _message(e: Exception) -> str:
    return '; '.join(e.messages) if isinstance(e, ValidationError) else str(e)


def _resolve(user: User, action_id: int, run: bool) -> Action:
    if not user.is_admin:
        raise PermissionDenied('Assistente disponível só para administradores')
    with transaction.atomic():
        action = Action.objects.select_for_update().select_related('conversation').get(pk=action_id)
        if action.conversation.user_id != user.pk:  # type:ignore
            raise PermissionDenied('Esta ação é de outro usuário')
        if action.status != ActionStatus.PENDING:  # double click / already resolved: nothing runs again
            return action
        action.status = ActionStatus.CANCELLED
        if run:
            try:
                with transaction.atomic(), pghistory.context(user=user.pk, source='assistant'):
                    params = _check(user, action.kind, action.params)[0]  # data may have changed since the proposal
                    result = KINDS[action.kind][1](user, params) or ''
                action.result, failed = result if isinstance(result, tuple) else (result, False)
                action.status = ActionStatus.FAILED if failed else ActionStatus.CONFIRMED
            except ERRORS as e:
                action.status, action.result = ActionStatus.FAILED, _message(e)
        action.resolved_at = timezone.now()
        action.save(update_fields=['status', 'result', 'resolved_at'])
    return action


def confirm_action_service(*, user: User, action_id: int) -> Action:
    return _resolve(user, action_id, run=True)


def cancel_action_service(*, user: User, action_id: int) -> Action:
    return _resolve(user, action_id, run=False)


STATUS_NOTE = {ActionStatus.CONFIRMED: 'confirmada', ActionStatus.CANCELLED: 'cancelada', ActionStatus.FAILED: 'falhou'}


def resolved_note(conversation: Conversation) -> str:
    """What the user did with the cards since the last turn, for the next message to the model; '' if nothing."""
    actions = list(conversation.actions.exclude(status=ActionStatus.PENDING).filter(reported=False).order_by('pk'))
    if not actions:
        return ''
    Action.objects.filter(pk__in=[a.pk for a in actions]).update(reported=True)
    items = '; '.join(f'#{a.pk} {a.title} — {STATUS_NOTE[a.status]}' + (f' ({a.result})' if a.result else '')  # type:ignore
                      for a in actions)
    return f'[Ações resolvidas pelo usuário: {items}]'
