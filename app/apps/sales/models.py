import secrets
from decimal import Decimal

import pghistory
from django.contrib.contenttypes.fields import GenericRelation
from django.db import models
from django.db.models.functions import Lower


@pghistory.track(pghistory.InsertEvent(), pghistory.UpdateEvent(), pghistory.DeleteEvent())
class Product(models.Model):
    """Product/service sold (e.g. Assessoria, Low Ticket). Configurable list."""

    name = models.CharField(max_length=120)
    active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['name']
        constraints = [models.UniqueConstraint(Lower('name'), name='unique_product_name_ci')]

    def __str__(self):
        return self.name


@pghistory.track(pghistory.InsertEvent(), pghistory.UpdateEvent(), pghistory.DeleteEvent())
class Plan(models.Model):
    """Plan sold (Pipedrive "plano", e.g. Starter, Plano PRO). `nfe_skus`: Bling SKUs of the product NF-e items
    (the handouts); the NF-e value is split equally among them."""

    name = models.CharField(max_length=120)
    active = models.BooleanField(default=True)
    requires_contract = models.BooleanField(default=True)
    nfe_skus = models.JSONField(default=list, blank=True)
    deliverables = models.TextField(blank=True)  # contract: one item per line
    handouts = models.TextField(blank=True)  # contract: one apostila per line
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['name']
        constraints = [models.UniqueConstraint(Lower('name'), name='unique_plan_name_ci')]

    def __str__(self):
        return self.name


@pghistory.track(pghistory.InsertEvent(), pghistory.UpdateEvent(), pghistory.DeleteEvent())
class AddOn(models.Model):
    """Extra delivery sold with a plan (e.g. Landing Page), with its contract text."""

    name = models.CharField(max_length=120)
    active = models.BooleanField(default=True)
    deliverables = models.TextField(blank=True)  # contract: one item per line
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['name']
        constraints = [models.UniqueConstraint(Lower('name'), name='unique_addon_name_ci')]

    def __str__(self):
        return self.name


@pghistory.track(pghistory.InsertEvent(), pghistory.UpdateEvent(), pghistory.DeleteEvent())
class Salesperson(models.Model):
    """Seller or delivery/advisory professional. May or may not have a login (user)."""

    name = models.CharField(max_length=120)
    email = models.EmailField(blank=True)  # receives the statement signing link (ZapSign)
    user = models.OneToOneField(
        'users.User', on_delete=models.SET_NULL, null=True, blank=True, related_name='salesperson'
    )
    active = models.BooleanField(default=True)
    monthly_salary = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal('0'))
    crm_amount = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True)  # CRM commission of each deal with CRM
    earns_commission = models.BooleanField(default=True)  # off for owners: their roles on a sale create no commission
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['name']
        constraints = [models.UniqueConstraint(Lower('name'), name='unique_salesperson_name_ci')]

    def __str__(self):
        return self.name


class InvoiceMode(models.TextChoices):
    SPLIT = 'split', 'Serviço + produto'  # NFS-e for the configured % (Asaas), product NF-e for the rest (Bling)
    SERVICE = 'service', 'Só serviço'      # older contracts: one NFS-e for the whole installment
    PRODUCT = 'product', 'Só produto'      # one product NF-e for the whole installment, no NFS-e


class SaleStatus(models.TextChoices):
    ACTIVE = 'active', 'Ativa'
    COMPLETED = 'completed', 'Concluída'
    CANCELED = 'canceled', 'Cancelada'


TRAFFIC_SALE = ~models.Q(fbclid='') | ~models.Q(ad_id='')  # came from a Meta ad click


@pghistory.track(pghistory.InsertEvent(), pghistory.UpdateEvent(), pghistory.DeleteEvent())
class Sale(models.Model):
    """A closed deal/contract. Selling is not receiving: receivables are linked Transactions."""

    company = models.ForeignKey('companies.Company', on_delete=models.PROTECT, related_name='sales')
    contact = models.ForeignKey(
        'finance.Contact', on_delete=models.PROTECT, null=True, blank=True, related_name='sales'
    )
    product = models.ForeignKey(Product, on_delete=models.PROTECT, null=True, blank=True, related_name='sales')
    plan = models.ForeignKey(Plan, on_delete=models.PROTECT, null=True, blank=True, related_name='sales')
    salesperson = models.ForeignKey(
        Salesperson, on_delete=models.PROTECT, null=True, blank=True, related_name='sales'
    )
    delivery_responsible = models.ForeignKey(  # the advisor ("Assessor")
        Salesperson, on_delete=models.PROTECT, null=True, blank=True, related_name='deliveries'
    )
    scheduler = models.ForeignKey(  # SDR who booked the meeting
        Salesperson, on_delete=models.PROTECT, null=True, blank=True, related_name='scheduled_sales'
    )
    date = models.DateField()
    amount = models.DecimalField(max_digits=14, decimal_places=2)
    payment_method = models.CharField(max_length=60, blank=True)
    payment_terms = models.CharField(max_length=120, blank=True)  # free text, e.g. "Entrada + 11 parcelas"
    installments_count = models.PositiveSmallIntegerField(null=True, blank=True)
    invoice_mode = models.CharField(max_length=10, choices=InvoiceMode.choices, default=InvoiceMode.SPLIT)
    status = models.CharField(max_length=10, choices=SaleStatus.choices, default=SaleStatus.ACTIVE)
    notes = models.TextField(blank=True)
    add_ons = models.ManyToManyField(AddOn, blank=True, related_name='sales')
    contract_extras = models.TextField(blank=True)  # bonuses / additional items of the contract, one per line
    contract_signed_at = models.DateTimeField(null=True, blank=True)  # signed contract: required to release commissions
    pipedrive_id = models.PositiveBigIntegerField(null=True, blank=True, unique=True)  # deal id (import dedupe)
    kiwify_order_id = models.CharField(max_length=64, blank=True)  # Kiwify order id (import dedupe)
    # Meta ad click that generated the lead (sent by the deal webhook); `ad_id` comes from the utm_content
    fbclid = models.CharField(max_length=500, blank=True)
    utm_content = models.CharField(max_length=255, blank=True)
    ad_id = models.CharField(max_length=32, blank=True, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    attachments = GenericRelation('attachments.Attachment')  # signed contract, etc.

    class Meta:
        ordering = ['-date', '-id']
        indexes = [models.Index(fields=['company', 'date'])]
        constraints = [
            models.CheckConstraint(condition=models.Q(amount__gt=Decimal('0')), name='sale_amount_positive'),
            models.UniqueConstraint(fields=['kiwify_order_id'], condition=~models.Q(kiwify_order_id=''),
                                    name='unique_sale_kiwify_order_id'),
        ]

    def __str__(self):
        return f'{self.date} - {self.amount}'


class CommissionKind(models.TextChoices):
    SELLER = 'seller', 'Venda'
    ADVISOR = 'advisor', 'Assessoria'
    SCHEDULING = 'scheduling', 'Agendamento'
    CRM = 'crm', 'Implementação de CRM'
    TRAFFIC = 'traffic', 'Tráfego Pago'
    PROJECTS = 'projects', 'Projetos e Desenvolvimento'
    CUSTOMER_SUCCESS = 'customer_success', 'Sucesso ao Cliente'
    OTHER = 'other', 'Outros'


# % of the sale after tax (percent required) / fixed value (fixed_amount required); the other kinds take exactly one
PERCENT_KINDS = {CommissionKind.SELLER, CommissionKind.ADVISOR}
FIXED_KINDS = {CommissionKind.SCHEDULING, CommissionKind.CRM}
# Released only when the down payment is fully paid; every other kind on the first part paid
FULL_RELEASE_KINDS = {CommissionKind.SELLER, CommissionKind.ADVISOR}
# Kinds that can also be added with no sale (an internal project): then a fixed value on a company and a date
STANDALONE_KINDS = {CommissionKind.CRM, CommissionKind.TRAFFIC, CommissionKind.PROJECTS,
                    CommissionKind.CUSTOMER_SUCCESS, CommissionKind.OTHER}


@pghistory.track(pghistory.InsertEvent(), pghistory.UpdateEvent(), pghistory.DeleteEvent())
class Commission(models.Model):
    """Who earns what on a sale. Released once the contract is signed and the customer paid the down payment
    (or the first installment when there is none); due the month after that payment or after the sale (SalesConfig)."""

    sale = models.ForeignKey(Sale, on_delete=models.CASCADE, null=True, blank=True, related_name='commissions')
    # Without a sale: the company that pays it and the date it is released and due (as if sold that day)
    company = models.ForeignKey('companies.Company', on_delete=models.PROTECT, null=True, blank=True, related_name='+')
    date = models.DateField(null=True, blank=True)
    salesperson = models.ForeignKey(Salesperson, on_delete=models.PROTECT, related_name='commissions')
    kind = models.CharField(max_length=20, choices=CommissionKind.choices)
    percent = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True)
    fixed_amount = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True)
    description = models.CharField(max_length=120, blank=True)
    # Paid = linked to the outflow that paid it; the amount is frozen then (deleting the outflow reopens it)
    payment = models.ForeignKey(
        'finance.Transaction', on_delete=models.SET_NULL, null=True, blank=True, related_name='commissions_paid'
    )
    paid_amount = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['sale__date', 'id']
        constraints = [
            models.CheckConstraint(name='commission_sale_or_company_date', condition=(
                models.Q(sale__isnull=False, company__isnull=True, date__isnull=True)
                | models.Q(sale__isnull=True, company__isnull=False, date__isnull=False, percent__isnull=True))),
        ]

    @property
    def owner(self):
        """Company the commission belongs to."""
        return self.sale.company if self.sale_id else self.company  # type:ignore


class CommissionDue(models.TextChoices):
    PAYMENT = 'payment', 'Mês seguinte ao 1º pagamento'
    SALE = 'sale', 'Mês seguinte à venda'


class SalesConfig(models.Model):
    """Single row."""

    commission_due = models.CharField(max_length=10, choices=CommissionDue.choices, default=CommissionDue.PAYMENT)
    # Commission of each role set on a sale (empty = none created)
    seller_percent = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True, default=Decimal('10'))
    advisor_percent = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True)
    scheduling_amount = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True)

    @classmethod
    def get(cls) -> 'SalesConfig':
        return cls.objects.get_or_create(pk=1)[0]


@pghistory.track(pghistory.InsertEvent(), pghistory.UpdateEvent(), pghistory.DeleteEvent())
class SalaryPayment(models.Model):
    """Fixed pay of one month. Amount frozen at payment; deleting the outflow reopens the month."""

    salesperson = models.ForeignKey(Salesperson, on_delete=models.PROTECT, related_name='salary_payments')
    month = models.DateField()  # due month (1st day), same as the commissions paid with it
    amount = models.DecimalField(max_digits=14, decimal_places=2)
    payment = models.OneToOneField('finance.Transaction', on_delete=models.CASCADE, related_name='salary_payment')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint('salesperson', 'month', name='unique_salary_payment_month')]


class StatementShare(models.Model):
    """Public link to one monthly statement, opened with a password handed to the professional.
    Not history-tracked: it only holds a token and a password hash."""

    salesperson = models.ForeignKey(Salesperson, on_delete=models.CASCADE, related_name='statement_shares')
    month = models.DateField()  # due month (1st day)
    token = models.CharField(max_length=64, unique=True)
    password = models.CharField(max_length=128)  # Django hash, the plain one is shown once
    failed_attempts = models.PositiveSmallIntegerField(default=0)
    expires_at = models.DateTimeField()
    created_by = models.ForeignKey('users.User', on_delete=models.CASCADE, related_name='+')  # its access scopes the link
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint('salesperson', 'month', name='unique_statement_share_month')]


class SignatureStatus(models.TextChoices):
    PENDING = 'pending', 'Aguardando assinatura'
    SIGNED = 'signed', 'Assinado'
    REFUSED = 'refused', 'Recusado'
    REVOKED = 'revoked', 'Revogado'


@pghistory.track(pghistory.InsertEvent(), pghistory.UpdateEvent(), pghistory.DeleteEvent())
class StatementSignature(models.Model):
    """E-signature of one monthly statement on ZapSign; the salesperson signs the link. Resending replaces it."""

    salesperson = models.ForeignKey(Salesperson, on_delete=models.CASCADE, related_name='statement_signatures')
    month = models.DateField()  # due month (1st day)
    doc_token = models.CharField(max_length=64, unique=True)
    sign_url = models.URLField(max_length=500)
    status = models.CharField(max_length=10, choices=SignatureStatus.choices, default=SignatureStatus.PENDING)
    signed_at = models.DateTimeField(null=True, blank=True)
    created_by = models.ForeignKey('users.User', on_delete=models.PROTECT, related_name='+')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint('salesperson', 'month', name='unique_statement_signature_month')]


# checked_at (automatic ZapSign polling) is not audited: it would add an event per check
@pghistory.track(
    pghistory.InsertEvent(), pghistory.UpdateEvent(condition=pghistory.AnyChange(exclude=['checked_at'])),
    pghistory.DeleteEvent(), exclude=['checked_at'],
)
class ContractSignature(models.Model):
    """E-signature of a sale's contract on ZapSign; the customer signs the link. Resending replaces it."""

    sale = models.OneToOneField(Sale, on_delete=models.CASCADE, related_name='contract_signature')
    doc_token = models.CharField(max_length=64, unique=True)
    sign_url = models.URLField(max_length=500)
    client_tokens = models.JSONField(default=list, blank=True)  # ZapSign signer tokens of the CONTRATANTE people
    status = models.CharField(max_length=10, choices=SignatureStatus.choices, default=SignatureStatus.PENDING)
    signed_at = models.DateTimeField(null=True, blank=True)
    checked_at = models.DateTimeField(null=True, blank=True)  # last automatic status check on ZapSign
    created_by = models.ForeignKey('users.User', on_delete=models.PROTECT, related_name='+')
    created_at = models.DateTimeField(auto_now_add=True)


@pghistory.track(pghistory.InsertEvent(), pghistory.UpdateEvent(), pghistory.DeleteEvent())
class ContractForm(models.Model):
    """Public form the customer fills in (company and partners) before the contract is generated. Open until the
    contract goes out for signature."""

    sale = models.OneToOneField(Sale, on_delete=models.CASCADE, related_name='contract_form')
    token = models.CharField(max_length=64, unique=True, default=secrets.token_urlsafe)
    created_by = models.ForeignKey('users.User', on_delete=models.PROTECT, related_name='+')
    created_at = models.DateTimeField(auto_now_add=True)
    sent_at = models.DateTimeField(null=True, blank=True)  # last WhatsApp send
    submitted_at = models.DateTimeField(null=True, blank=True)
    cnpj_checked = models.BooleanField(default=False)  # confirmed on the Receita (BrasilAPI) at the last submit
    notes = models.TextField(blank=True)  # warnings of the last submit, for the review group
    due_day = models.PositiveSmallIntegerField(null=True, blank=True)  # installments' due day chosen by the customer


class AdjustmentKind(models.TextChoices):
    BONUS = 'bonus', 'Bônus'
    DEDUCTION = 'deduction', 'Desconto'
    OTHER = 'other', 'Outros'


@pghistory.track(pghistory.InsertEvent(), pghistory.UpdateEvent(), pghistory.DeleteEvent())
class ContractTemplate(models.Model):
    """HTML master of a company's sale contracts ({{key}} placeholders); one per company is the default."""

    name = models.CharField(max_length=120)
    company = models.ForeignKey('companies.Company', on_delete=models.CASCADE, related_name='contract_templates')
    is_default = models.BooleanField(default=False)
    html = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    created_by = models.ForeignKey('users.User', on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    updated_at = models.DateTimeField(auto_now=True)
    updated_by = models.ForeignKey('users.User', on_delete=models.SET_NULL, null=True, blank=True, related_name='+')

    class Meta:
        ordering = ['name', 'id']
        constraints = [models.UniqueConstraint(fields=['company'], condition=models.Q(is_default=True),
                                               name='unique_default_contract_template_per_company')]


@pghistory.track(pghistory.InsertEvent(), pghistory.UpdateEvent(), pghistory.DeleteEvent())
class SaleContract(models.Model):
    """Draft of a sale's contract: a template filled with the sale's data, then edited by hand. Regenerating overwrites."""

    sale = models.OneToOneField(Sale, on_delete=models.CASCADE, related_name='contract')
    template = models.ForeignKey('ContractTemplate', on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    html = models.TextField()
    generated_at = models.DateTimeField()
    generated_by = models.ForeignKey('users.User', on_delete=models.PROTECT, related_name='+')
    updated_at = models.DateTimeField()  # = generated_at until someone edits the draft

    @property
    def edited(self) -> bool:
        return self.updated_at > self.generated_at


@pghistory.track(pghistory.InsertEvent(), pghistory.UpdateEvent(), pghistory.DeleteEvent())
class Adjustment(models.Model):
    """Bonus/other credit (+) or deduction (−) of one month outside the sales.
    Paid with the statement: credits as an outflow; deductions netted in the fixed pay outflow, or a reversal (inflow)
    when the fixed pay was already paid."""

    salesperson = models.ForeignKey(Salesperson, on_delete=models.PROTECT, related_name='adjustments')
    month = models.DateField()  # due month (1st day)
    kind = models.CharField(max_length=12, choices=AdjustmentKind.choices, default=AdjustmentKind.BONUS)
    description = models.CharField(max_length=200)
    amount = models.DecimalField(max_digits=14, decimal_places=2)  # signed, never zero
    payment = models.ForeignKey(
        'finance.Transaction', on_delete=models.SET_NULL, null=True, blank=True, related_name='adjustments_paid'
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['created_at', 'id']
