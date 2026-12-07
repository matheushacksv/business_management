from decimal import Decimal

import pghistory
from django.db import models


@pghistory.track(pghistory.InsertEvent(), pghistory.UpdateEvent(), pghistory.DeleteEvent())
class Company(models.Model):
    name = models.CharField(max_length=120)
    cnpj = models.CharField(max_length=14, unique=True)
    pipedrive_label = models.CharField(max_length=120, blank=True)  # option text of the deal's company field
    initial_balance = models.DecimalField(
        max_digits=14, decimal_places=2, default=Decimal('0')
    )
    tax_rate = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal('10'))  # % on revenue, base of commissions
    # Contract (CONTRATADO): qualification paragraph (`**x**` = bold) and the city of the signature line
    contract_qualification = models.TextField(blank=True)
    contract_city = models.CharField(max_length=80, blank=True)
    # Authentication of the contract signers of the customer side (contact and partners)
    contract_client_selfie = models.BooleanField(default=False)
    contract_client_email_code = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f'{self.name} - {self.cnpj}'


@pghistory.track(pghistory.InsertEvent(), pghistory.UpdateEvent(), pghistory.DeleteEvent())
class MonthlyTax(models.Model):
    """Tax % of one month's sales; months without one use Company.tax_rate."""

    company = models.ForeignKey(Company, on_delete=models.CASCADE, related_name='monthly_taxes')
    month = models.DateField()  # 1st day
    rate = models.DecimalField(max_digits=5, decimal_places=2)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['company', 'month'], name='unique_monthly_tax')]


class SignerRole(models.TextChoices):
    CONTRACTOR = 'contractor', 'Contratado'
    WITNESS = 'witness', 'Testemunha'


@pghistory.track(pghistory.InsertEvent(), pghistory.UpdateEvent(), pghistory.DeleteEvent())
class ContractSigner(models.Model):
    """Who signs the company's sale contracts besides the customer: the contractor (one) and the witnesses."""

    company = models.ForeignKey(Company, on_delete=models.CASCADE, related_name='contract_signers')
    role = models.CharField(max_length=12, choices=SignerRole.choices)
    name = models.CharField(max_length=160)
    email = models.EmailField(blank=True)
    cpf = models.CharField(max_length=11, blank=True)
    phone = models.CharField(max_length=20, blank=True)
    require_selfie = models.BooleanField(default=False)
    email_code = models.BooleanField(default=False)
    order = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ['order', 'id']
        constraints = [models.UniqueConstraint(fields=['company'], condition=models.Q(role='contractor'),
                                               name='unique_contractor_signer_per_company')]
