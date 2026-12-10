from decimal import Decimal

import pghistory
from django.contrib.contenttypes.fields import GenericRelation
from django.db import models

class Group(models.TextChoices):
    OPERATING_REVENUE = 'operating_revenue', 'Receitas Operacionais'
    NON_OPERATING_REVENUE = 'non_operating_revenue', 'Receitas Não Operacionais'
    VARIABLE_COSTS = 'variable_costs', 'Custos Variáveis'
    FIXED_COSTS = 'fixed_costs', 'Custos Fixos'
    NON_OPERATING_EXPENSES = 'non_operating_expenses', 'Despesas Não Operacionais'
    # Money moved between companies of the group or to/from investments: hits cash, never the DRE
    TRANSFER = 'transfer', 'Transferências e aplicações'

class TransactionType(models.TextChoices):
    INFLOW = 'inflow', 'Entrada'
    OUTFLOW = 'outflow', 'Saída'

class TransactionStatus(models.TextChoices):
    PLANNED = 'planned', 'Previsto'
    REALIZED = 'realized', 'Realizado'

NATURAL_TYPE: dict[str, str] = {
    Group.OPERATING_REVENUE: TransactionType.INFLOW,
    Group.NON_OPERATING_REVENUE: TransactionType.INFLOW,
    Group.VARIABLE_COSTS: TransactionType.OUTFLOW,
    Group.FIXED_COSTS: TransactionType.OUTFLOW,
    Group.NON_OPERATING_EXPENSES: TransactionType.OUTFLOW,
}  # TRANSFER has no natural type: each transfer has one leg of each

TRANSFER_SUBGROUP_NAME = 'Transferência entre empresas'
INVESTMENT_SUBGROUP_NAME = 'Aplicações e resgates'

@pghistory.track(pghistory.InsertEvent(), pghistory.UpdateEvent(), pghistory.DeleteEvent())
class SubGroup(models.Model):
    name = models.CharField(max_length=150)
    group = models.CharField(max_length=50, choices=Group.choices)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['group', 'name']
        constraints = [
            models.UniqueConstraint(fields=['group', 'name'], name='unique_subgroup_per_group')
        ]

    def __str__(self):
        return f'{self.get_group_display()} / {self.name}'  #type:ignore


class ContactKind(models.TextChoices):
    CUSTOMER = 'customer', 'Cliente'
    SUPPLIER = 'supplier', 'Fornecedor'


# A customer needs these (NFS-e taker / Asaas): field, label
CUSTOMER_REQUIRED = (('document', 'CPF/CNPJ'), ('email', 'e-mail'), ('postal_code', 'CEP'),
                     ('address_number', 'número'), ('address_district', 'bairro'))


@pghistory.track(pghistory.InsertEvent(), pghistory.UpdateEvent(), pghistory.DeleteEvent())
class Contact(models.Model):
    name = models.CharField(max_length=160)
    kind = models.CharField(max_length=10, choices=ContactKind.choices, default=ContactKind.SUPPLIER)
    company_name = models.CharField(max_length=160, blank=True)
    document = models.CharField(max_length=14, blank=True) # CPF or CNPJ
    state_registration = models.CharField(max_length=20, blank=True)
    no_state_registration = models.BooleanField(default=False)  # Empresa sem Inscrição Estadual
    email = models.EmailField(max_length=100, blank=True)
    phone = models.CharField(max_length=50, blank=True)
    notes = models.TextField(blank=True)
    pipedrive_id = models.PositiveBigIntegerField(null=True, blank=True, unique=True)  # person id
    # address of the NFS-e taker (Asaas fills street/city from the CEP)
    postal_code = models.CharField(max_length=8, blank=True)
    address_number = models.CharField(max_length=20, blank=True)
    address_complement = models.CharField(max_length=60, blank=True)
    address_district = models.CharField(max_length=60, blank=True)
    address_street = models.CharField(max_length=120, blank=True)
    address_city = models.CharField(max_length=80, blank=True)
    address_state = models.CharField(max_length=2, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    attachments = GenericRelation('attachments.Attachment')

    class Meta:
        ordering = ['name']
        constraints = [
            models.UniqueConstraint(
                fields=['document'],
                condition=~models.Q(document=''),
                name='unique_contact_document',
            ),
        ]

    def __str__(self):
        return self.name

@pghistory.track(pghistory.InsertEvent(), pghistory.UpdateEvent(), pghistory.DeleteEvent())
class ContactPartner(models.Model):
    """Partner (sócio) of a customer company: qualified in the contract and signs it."""

    contact = models.ForeignKey(Contact, on_delete=models.CASCADE, related_name='partners')
    name = models.CharField(max_length=160)
    cpf = models.CharField(max_length=11)
    nationality = models.CharField(max_length=60, blank=True)
    marital_status = models.CharField(max_length=60, blank=True)
    address = models.CharField(max_length=300, blank=True)  # residential, free text
    email = models.EmailField(max_length=100, blank=True)
    phone = models.CharField(max_length=50, blank=True)
    position = models.PositiveSmallIntegerField(default=0)  # order in the contract
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['position', 'id']


@pghistory.track(pghistory.InsertEvent(), pghistory.UpdateEvent(), pghistory.DeleteEvent())
class Account(models.Model):
    company = models.ForeignKey('companies.Company', on_delete=models.PROTECT, related_name='accounts')
    name = models.CharField(max_length=120)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['name']
        constraints = [
            models.UniqueConstraint(fields=['company', 'name'], name='unique_account_per_company')
        ]

    def __str__(self):
        return self.name

class SeriesKind(models.TextChoices):
    INSTALLMENT = 'installment', 'Parcelado'
    RECURRING = 'recurring', 'Recorrente'


class SeriesFrequency(models.TextChoices):
    MONTHLY = 'monthly', 'Mensal'


class TransactionSeries(models.Model):
    """Groups the occurrences of an installment plan or a recurring transaction."""

    company = models.ForeignKey('companies.Company', on_delete=models.PROTECT, related_name='series')
    kind = models.CharField(max_length=20, choices=SeriesKind.choices)
    frequency = models.CharField(max_length=20, choices=SeriesFrequency.choices, default=SeriesFrequency.MONTHLY)
    count = models.PositiveSmallIntegerField()
    total_amount = models.DecimalField(max_digits=14, decimal_places=2)  # sum at creation time
    # Recurring has no end: occurrences keep reaching 12 months ahead until cancelled (ended)
    ended = models.BooleanField(default=False)
    invoice_kinds = models.JSONField(default=list, blank=True)  # NFs (InvoiceKind) each occurrence requires
    created_by = models.ForeignKey('users.User', on_delete=models.SET_NULL, null=True, related_name='+')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at', '-id']

    def __str__(self):
        return f'{self.get_kind_display()} x{self.count}'  # type:ignore


class Transfer(models.Model):
    """Money moved from one company of the group to another.

    The data lives in its two transactions (outflow in the source company, inflow in the
    destination), so cash flow, lists and filters see it like any transaction; the
    TRANSFER group keeps it out of the DRE. Both legs only change together.
    """

    created_by = models.ForeignKey('users.User', on_delete=models.SET_NULL, null=True, related_name='+')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at', '-id']


# "Jurídico": defaulted installment suspended while a lawsuit claims its own amount. Not expected money:
# out of "Previsto", the DRE and the cash flow until received. Agreement installments are expected (Previsto).
LEGAL_SUSPENDED = models.Q(status=TransactionStatus.PLANNED, collection_case__isnull=False, agreement_installment=False)


class SalePart(models.TextChoices):
    DEPOSIT = 'deposit', 'Sinal'  # negotiation deposit: never releases a commission
    DOWN_PAYMENT = 'down_payment', 'Entrada'
    INSTALLMENT = 'installment', 'Parcela'


class TransactionQuerySet(models.QuerySet):
    def bulk_create(self, objs, *args, **kwargs):
        objs = list(objs)
        for tx in objs:
            tx.apply_competence_rule()  # bulk_create skips save()
        return super().bulk_create(objs, *args, **kwargs)


@pghistory.track(pghistory.InsertEvent(), pghistory.UpdateEvent(), pghistory.DeleteEvent())
class Transaction(models.Model):
    company = models.ForeignKey('companies.Company', on_delete=models.PROTECT, related_name='transactions')
    account = models.ForeignKey(Account, on_delete=models.PROTECT, null=True, blank=True, related_name='transactions')
    contact = models.ForeignKey(Contact, on_delete=models.PROTECT, null=True, blank=True, related_name='transactions')
    subgroup = models.ForeignKey(SubGroup, on_delete=models.PROTECT, related_name='transactions')
    date = models.DateField()  # cash: due date while planned, payment date once realized
    competence = models.DateField(db_index=True)  # result (DRE): always the 1st of a month; see apply_competence_rule
    amount = models.DecimalField(max_digits=14, decimal_places=2)
    type = models.CharField(max_length=20, choices=TransactionType.choices)
    status = models.CharField(max_length=10, choices=TransactionStatus.choices, default=TransactionStatus.PLANNED)
    reference = models.CharField(max_length=120, blank=True)
    notes = models.TextField(blank=True)
    series = models.ForeignKey(
        TransactionSeries, on_delete=models.SET_NULL, null=True, blank=True, related_name='transactions'
    )
    series_index = models.PositiveSmallIntegerField(null=True, blank=True)  # 1-based: "3/10"
    transfer = models.ForeignKey(  # one of the two legs of a transfer between companies
        Transfer, on_delete=models.CASCADE, null=True, blank=True, related_name='transactions'
    )
    sale = models.ForeignKey(  # receivable of a sale
        'sales.Sale', on_delete=models.PROTECT, null=True, blank=True, related_name='receivables'
    )
    sale_part = models.CharField(max_length=12, choices=SalePart.choices, blank=True)  # kind of receivable; blank = no sale
    collection_case = models.ForeignKey(  # planned + linked = out of DRE / cash flow (uncertain)
        'legal.CollectionCase', on_delete=models.SET_NULL, null=True, blank=True, related_name='transactions'
    )
    # Linked to a case: True = installment of the agreement/sentence (the case's money);
    # False = defaulted installment, suspended while the lawsuit claims its own amount
    agreement_installment = models.BooleanField(default=False)
    asaas_id = models.CharField(max_length=40, blank=True, db_index=True)  # charge (pay_...)
    asaas_url = models.URLField(max_length=300, blank=True)  # charge page for the customer (boleto / Pix)
    flex_due = models.DateField(null=True, blank=True)  # Asaas deadline temporarily moved by collection
    meta_charge_id = models.CharField(max_length=80, blank=True, db_index=True)  # Meta Ads card charge (transaction_id)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    attachments = GenericRelation('attachments.Attachment')
    objects = TransactionQuerySet.as_manager()

    class Meta:
        ordering = ['-date', '-id']
        indexes = [models.Index(fields=['company', 'date'])]
        constraints = [
            models.CheckConstraint(condition=models.Q(amount__gt=Decimal('0')), name='transaction_amount_positive'),
            models.UniqueConstraint(fields=['series', 'series_index'], name='unique_series_index'),
            models.UniqueConstraint(fields=['meta_charge_id'], condition=~models.Q(meta_charge_id=''),
                                    name='unique_meta_charge_id'),
        ]

    @classmethod
    def from_db(cls, db, field_names, values):
        tx = super().from_db(db, field_names, values)
        tx.keep_competence_baseline()
        return tx

    def keep_competence_baseline(self) -> None:
        """Remember what was loaded/saved, to tell a rescheduled planned date from any other change."""
        loaded = not self.get_deferred_fields() & {'date', 'competence', 'status'}
        self._baseline = (self.date, self.competence, self.status) if loaded else None

    def apply_competence_rule(self) -> None:
        """Competence = month of the date on creation, and follows the date while the transaction stays planned
        (rescheduling a due date). Realizing it, or moving a realized date, never touches it; an explicit new
        competence always wins. Used by save() and by writers that skip it (bulk_update)."""
        if self.competence is None:
            self.competence = self.date.replace(day=1)
            return
        self.competence = self.competence.replace(day=1)
        base = getattr(self, '_baseline', None)
        if (base and self.date != base[0] and self.competence == base[1]
                and base[2] == self.status == TransactionStatus.PLANNED):
            self.competence = self.date.replace(day=1)

    def save(self, *args, update_fields=None, **kwargs):
        before = self.competence
        self.apply_competence_rule()
        if update_fields is not None and self.competence != before:
            update_fields = [*update_fields, 'competence']
        super().save(*args, update_fields=update_fields, **kwargs)
        self.keep_competence_baseline()

    def refresh_from_db(self, *args, **kwargs):
        super().refresh_from_db(*args, **kwargs)
        self.keep_competence_baseline()

    @property
    def is_reversal(self) -> bool:
        natural = NATURAL_TYPE.get(self.subgroup.group)
        return natural is not None and self.type != natural


class InvoiceKind(models.TextChoices):
    SERVICE = 'service', 'NF de Serviço'
    PRODUCT = 'product', 'NF de Produto'


@pghistory.track(pghistory.InsertEvent(), pghistory.UpdateEvent(), pghistory.DeleteEvent())
class Invoice(models.Model):
    """A required NF for a transaction.

    The row existing means "this transaction requires this NF". Direction comes from the
    transaction type: outflow -> NF to receive from the supplier, inflow -> NF to issue.
    """

    transaction = models.ForeignKey(Transaction, on_delete=models.CASCADE, related_name='invoices')
    kind = models.CharField(max_length=10, choices=InvoiceKind.choices, default=InvoiceKind.SERVICE)
    done = models.BooleanField(default=False)  # received (expense) / issued (revenue)
    file_waived = models.BooleanField(default=False)  # done NF intentionally needs no attachment
    number = models.CharField(max_length=60, blank=True)
    issue_date = models.DateField(null=True, blank=True)
    notes = models.TextField(blank=True)
    asaas_id = models.CharField(max_length=40, blank=True, db_index=True)  # NFS-e issued by Asaas (inv_...)
    bling_id = models.CharField(max_length=40, blank=True, db_index=True)  # product NF-e issued by Bling
    error = models.TextField(blank=True)  # why the last issuing (Asaas/Bling) failed; cleared when it goes through
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    attachments = GenericRelation('attachments.Attachment')

    class Meta:
        ordering = ['transaction__date', 'id']
        constraints = [
            models.UniqueConstraint(fields=['transaction', 'kind'], name='unique_invoice_kind_per_transaction'),
            # A done NF must have its date
            models.CheckConstraint(
                condition=models.Q(done=False) | models.Q(issue_date__isnull=False),
                name='invoice_done_requires_issue_date',
            ),
        ]

    def __str__(self):
        return f'{self.get_kind_display()} #{self.number or "-"}'  # type:ignore

    @property
    def direction(self) -> str:
        return 'receive' if self.transaction.type == TransactionType.OUTFLOW else 'issue'


class InvoiceShare(models.Model):
    """Public link to a set of NFs (e.g. for the accountant), opened with a password shown once.
    Like the commission statement link: not history-tracked, scoped by its creator's access."""

    invoices = models.ManyToManyField(Invoice, related_name='+')
    token = models.CharField(max_length=64, unique=True)
    password = models.CharField(max_length=128)  # Django hash
    failed_attempts = models.PositiveSmallIntegerField(default=0)
    expires_at = models.DateTimeField()
    created_by = models.ForeignKey('users.User', on_delete=models.CASCADE, related_name='+')
    created_at = models.DateTimeField(auto_now_add=True)


class StatementRule(models.Model):
    """Learned on bank statement imports: a line with this description (normalized) and type gets this subgroup."""

    key = models.CharField(max_length=200)
    type = models.CharField(max_length=20, choices=TransactionType.choices)
    subgroup = models.ForeignKey(SubGroup, on_delete=models.CASCADE, related_name='+')
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['key', 'type'], name='unique_statement_rule')]



class SavedReport(models.Model):
    """A report generator setup (type + filters) saved by a user to run again."""

    user = models.ForeignKey('users.User', on_delete=models.CASCADE, related_name='saved_reports')
    name = models.CharField(max_length=80)
    kind = models.CharField(max_length=20)
    params = models.JSONField(default=dict)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['name', 'id']
