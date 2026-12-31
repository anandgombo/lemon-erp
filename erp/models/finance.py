from decimal import Decimal

from django.core.exceptions import ValidationError
from django.core.validators import MinValueValidator, RegexValidator
from django.db import models
from django.db.models import Q
from django.utils import timezone

from .core import Company, FinancialDimensionValue


class MainAccount(models.Model):
    class AccountType(models.TextChoices):
        ASSET = "Asset", "Asset"
        LIABILITY = "Liability", "Liability"
        EQUITY = "Equity", "Equity"
        REVENUE = "Revenue", "Revenue"
        EXPENSE = "Expense", "Expense"

    class SystemRole(models.TextChoices):
        CASH = "cash", "Cash"
        BANK = "bank", "Bank"
        AR = "ar", "Accounts Receivable"
        INVENTORY = "inventory", "Inventory"
        GRNI = "grni", "Goods Received Not Invoiced"
        INPUT_TAX = "input_tax", "Input Tax Recoverable"
        WIP = "wip", "Work in Process"
        AP = "ap", "Accounts Payable"
        TAX_PAYABLE = "tax_payable", "Tax Payable"
        SHARE_CAPITAL = "share_capital", "Share Capital"
        RETAINED_EARNINGS = "retained_earnings", "Retained Earnings"
        SALES = "sales", "Sales Revenue"
        COGS = "cogs", "Cost of Goods Sold"
        EXPENSE = "expense", "Operating Expense"
        PRICE_VARIANCE = "price_variance", "Purchase Price Variance"
        PRODUCTION_ABSORPTION = "production_absorption", "Production Cost Absorption"

    company = models.ForeignKey(Company, on_delete=models.CASCADE, related_name="main_accounts")
    number = models.CharField(max_length=20, validators=[RegexValidator(r"^[0-9A-Za-z._-]+$", "Invalid account number.")])
    name = models.CharField(max_length=150)
    account_type = models.CharField(max_length=12, choices=AccountType.choices)
    category = models.CharField(max_length=60, blank=True)
    system_role = models.CharField(max_length=30, choices=SystemRole.choices, blank=True)
    description = models.CharField(max_length=255, blank=True)
    is_active = models.BooleanField(default=True)
    allow_posting = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["number"]
        constraints = [
            models.UniqueConstraint(fields=["company", "number"], name="uniq_account_company_number"),
            models.UniqueConstraint(fields=["company", "system_role"], condition=~Q(system_role=""), name="uniq_account_system_role"),
        ]

    @property
    def normal_balance(self):
        return "Debit" if self.account_type in {self.AccountType.ASSET, self.AccountType.EXPENSE} else "Credit"

    def clean(self):
        if self.system_role:
            self.allow_posting = True

    def __str__(self):
        return f"{self.number} - {self.name}"


class Journal(models.Model):
    class Type(models.TextChoices):
        GENERAL = "General", "General Journal"
        SALES = "Sales", "Sales"
        PURCHASE = "Purchase", "Purchase"
        INVENTORY = "Inventory", "Inventory"
        PAYMENT = "Payment", "Payment"
        RECEIPT = "Receipt", "Receipt"
        PRODUCTION = "Production", "Production"
        OPENING = "Opening", "Opening"

    class Status(models.TextChoices):
        DRAFT = "Draft", "Draft"
        IN_REVIEW = "In Review", "In Review"
        APPROVED = "Approved", "Approved"
        POSTED = "Posted", "Posted"
        REVERSED = "Reversed", "Reversed"
        REJECTED = "Rejected", "Rejected"

    company = models.ForeignKey(Company, on_delete=models.CASCADE, related_name="journals")
    number = models.CharField(max_length=30)
    name = models.CharField(max_length=200)
    journal_type = models.CharField(max_length=14, choices=Type.choices, default=Type.GENERAL)
    date = models.DateField(default=timezone.localdate)
    reference = models.CharField(max_length=80, blank=True)
    description = models.TextField(blank=True)
    currency = models.CharField(max_length=3, blank=True)
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.DRAFT)
    reversal_of = models.ForeignKey("self", null=True, blank=True, on_delete=models.PROTECT, related_name="reversals")
    created_by = models.ForeignKey("erp.User", null=True, on_delete=models.SET_NULL, related_name="journals_created")
    submitted_at = models.DateTimeField(null=True, blank=True)
    approved_by = models.ForeignKey("erp.User", null=True, blank=True, on_delete=models.SET_NULL, related_name="journals_approved")
    approved_at = models.DateTimeField(null=True, blank=True)
    posted_by = models.ForeignKey("erp.User", null=True, blank=True, on_delete=models.SET_NULL, related_name="journals_posted")
    posted_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-date", "-id"]
        constraints = [models.UniqueConstraint(fields=["company", "number"], name="uniq_journal_company_number")]
        indexes = [
            models.Index(fields=["company", "status", "date"]),
            models.Index(fields=["company", "journal_type"]),
        ]

    @property
    def is_editable(self):
        return self.status in {self.Status.DRAFT, self.Status.REJECTED}

    @property
    def total_debit(self):
        return sum((line.debit for line in self.lines.all()), Decimal("0.00"))

    @property
    def total_credit(self):
        return sum((line.credit for line in self.lines.all()), Decimal("0.00"))

    @property
    def is_balanced(self):
        return self.total_debit == self.total_credit and self.total_debit > 0

    def save(self, *args, **kwargs):
        if self.pk:
            previous = Journal.objects.filter(pk=self.pk).values("status").first()
            if previous and previous["status"] in {self.Status.POSTED, self.Status.REVERSED}:
                raise ValidationError("Posted or reversed journals are locked. Create a reversal entry instead.")
        if not self.currency and self.company_id:
            self.currency = self.company.currency
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        if self.status in {self.Status.POSTED, self.Status.REVERSED}:
            raise ValidationError("Posted journals cannot be deleted. Use a reversal entry.")
        return super().delete(*args, **kwargs)

    def __str__(self):
        return f"{self.number} - {self.name}"


class JournalLine(models.Model):
    journal = models.ForeignKey(Journal, on_delete=models.CASCADE, related_name="lines")
    line_number = models.PositiveIntegerField(default=1)
    main_account = models.ForeignKey(MainAccount, on_delete=models.PROTECT, related_name="journal_lines")
    description = models.CharField(max_length=255, blank=True)
    debit = models.DecimalField(max_digits=18, decimal_places=2, default=Decimal("0.00"), validators=[MinValueValidator(Decimal("0"))])
    credit = models.DecimalField(max_digits=18, decimal_places=2, default=Decimal("0.00"), validators=[MinValueValidator(Decimal("0"))])
    dimension_values = models.ManyToManyField(FinancialDimensionValue, blank=True, related_name="journal_lines")

    class Meta:
        ordering = ["line_number", "id"]
        constraints = [
            models.UniqueConstraint(fields=["journal", "line_number"], name="uniq_journal_line_number"),
            models.CheckConstraint(condition=Q(debit__gte=0) & Q(credit__gte=0), name="journal_line_non_negative"),
            models.CheckConstraint(condition=Q(debit__gt=0, credit=0) | Q(credit__gt=0, debit=0), name="journal_line_one_sided"),
        ]
        indexes = [models.Index(fields=["main_account"])]

    def clean(self):
        if self.debit and self.credit:
            raise ValidationError("A journal line cannot have both debit and credit.")
        if not self.debit and not self.credit:
            raise ValidationError("Enter either a debit or a credit.")
        if self.main_account_id and self.journal_id and self.main_account.company_id != self.journal.company_id:
            raise ValidationError("Account must belong to the journal's company.")
        if self.main_account_id and not self.main_account.allow_posting:
            raise ValidationError("This main account does not allow posting.")

    def save(self, *args, **kwargs):
        if self.journal_id and not self.journal.is_editable:
            raise ValidationError("Lines of a submitted, approved, posted or reversed journal cannot be changed.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        if self.journal_id and not self.journal.is_editable:
            raise ValidationError("Lines of a submitted, approved, posted or reversed journal cannot be deleted.")
        return super().delete(*args, **kwargs)

    def __str__(self):
        return f"{self.journal.number} / {self.line_number}"
