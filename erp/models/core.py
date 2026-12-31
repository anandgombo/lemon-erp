from django.contrib.auth.models import AbstractUser
from django.core.validators import MinValueValidator, RegexValidator
from django.db import models
from django.db.models import Q
from django.utils import timezone


class Permission(models.Model):
    """Fine-grained ERP capability, e.g. finance.journal_create."""

    code = models.CharField(max_length=80, unique=True)
    name = models.CharField(max_length=150)
    module = models.CharField(max_length=40)

    class Meta:
        ordering = ["module", "code"]

    def __str__(self):
        return self.code


class Role(models.Model):
    code = models.SlugField(max_length=50, unique=True)
    name = models.CharField(max_length=100, unique=True)
    description = models.CharField(max_length=255, blank=True)
    permissions = models.ManyToManyField(Permission, related_name="roles", blank=True)
    is_system = models.BooleanField(default=False)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name


class Company(models.Model):
    code = models.CharField(max_length=12, unique=True, validators=[RegexValidator(r"^[A-Z0-9_-]+$", "Use uppercase letters, digits, - or _.")])
    name = models.CharField(max_length=150)
    legal_name = models.CharField(max_length=200, blank=True)
    tax_id = models.CharField("Tax / GSTIN", max_length=40, blank=True)
    currency = models.CharField(max_length=3, default="INR")
    email = models.EmailField(blank=True)
    phone = models.CharField(max_length=30, blank=True)
    address = models.TextField(blank=True)
    city = models.CharField(max_length=80, blank=True)
    country = models.CharField(max_length=80, default="India")
    fiscal_year_start_month = models.PositiveSmallIntegerField(default=1)
    allow_negative_stock = models.BooleanField(default=False)
    price_tolerance_percent = models.DecimalField(max_digits=6, decimal_places=3, default=0)
    default_labor_rate = models.DecimalField(max_digits=12, decimal_places=2, default=500)
    default_overhead_rate = models.DecimalField(max_digits=12, decimal_places=2, default=250)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["name"]
        verbose_name_plural = "companies"

    def __str__(self):
        return f"{self.code} - {self.name}"


class User(AbstractUser):
    class Theme(models.TextChoices):
        LIGHT = "light", "Light"
        DARK = "dark", "Dark"

    role = models.ForeignKey(Role, null=True, blank=True, on_delete=models.SET_NULL, related_name="users")
    companies = models.ManyToManyField(Company, related_name="users", blank=True)
    current_company = models.ForeignKey(Company, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    phone = models.CharField(max_length=30, blank=True)
    theme = models.CharField(max_length=8, choices=Theme.choices, default=Theme.LIGHT)

    def has_erp_perm(self, code: str) -> bool:
        if not self.is_authenticated:
            return False
        if self.is_superuser:
            return True
        return bool(self.role_id and self.role.permissions.filter(code=code).exists())

    def accessible_companies(self):
        if self.is_superuser:
            return Company.objects.filter(is_active=True)
        return self.companies.filter(is_active=True)

    def can_access_company(self, company_id) -> bool:
        if self.is_superuser:
            return True
        return self.companies.filter(pk=company_id, is_active=True).exists()


class FinancialDimension(models.Model):
    company = models.ForeignKey(Company, on_delete=models.CASCADE, related_name="dimensions")
    code = models.CharField(max_length=20)
    name = models.CharField(max_length=100)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["code"]
        constraints = [models.UniqueConstraint(fields=["company", "code"], name="uniq_dimension_company_code")]

    def __str__(self):
        return f"{self.code} - {self.name}"


class FinancialDimensionValue(models.Model):
    dimension = models.ForeignKey(FinancialDimension, on_delete=models.CASCADE, related_name="values")
    code = models.CharField(max_length=20)
    name = models.CharField(max_length=100)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["dimension__code", "code"]
        constraints = [models.UniqueConstraint(fields=["dimension", "code"], name="uniq_dimension_value")]

    def __str__(self):
        return f"{self.dimension.code}:{self.code}"


class FiscalYear(models.Model):
    class Status(models.TextChoices):
        OPEN = "Open", "Open"
        CLOSED = "Closed", "Closed"

    company = models.ForeignKey(Company, on_delete=models.CASCADE, related_name="fiscal_years")
    code = models.CharField(max_length=20)
    start_date = models.DateField()
    end_date = models.DateField()
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.OPEN)

    class Meta:
        ordering = ["-start_date"]
        constraints = [
            models.UniqueConstraint(fields=["company", "code"], name="uniq_fiscal_year_company_code"),
            models.CheckConstraint(condition=Q(end_date__gte=models.F("start_date")), name="fiscal_year_dates_valid"),
        ]

    def __str__(self):
        return f"{self.code} ({self.start_date} to {self.end_date})"


class AccountingPeriod(models.Model):
    class Status(models.TextChoices):
        OPEN = "Open", "Open"
        CLOSED = "Closed", "Closed"

    company = models.ForeignKey(Company, on_delete=models.CASCADE, related_name="periods")
    fiscal_year = models.ForeignKey(FiscalYear, on_delete=models.CASCADE, related_name="periods")
    number = models.PositiveSmallIntegerField(validators=[MinValueValidator(1)])
    name = models.CharField(max_length=50)
    start_date = models.DateField()
    end_date = models.DateField()
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.OPEN)

    class Meta:
        ordering = ["start_date"]
        constraints = [
            models.UniqueConstraint(fields=["fiscal_year", "number"], name="uniq_period_number"),
            models.UniqueConstraint(fields=["company", "start_date", "end_date"], name="uniq_period_dates"),
            models.CheckConstraint(condition=Q(end_date__gte=models.F("start_date")), name="period_dates_valid"),
        ]
        indexes = [models.Index(fields=["company", "start_date", "end_date"])]

    def clean(self):
        from django.core.exceptions import ValidationError

        if self.fiscal_year_id and self.company_id != self.fiscal_year.company_id:
            raise ValidationError("Period company must match its fiscal year company.")
        if self.fiscal_year_id and (self.start_date < self.fiscal_year.start_date or self.end_date > self.fiscal_year.end_date):
            raise ValidationError("Period dates must fall inside the fiscal year.")

    def __str__(self):
        return f"{self.name} ({self.status})"


class NumberSequence(models.Model):
    company = models.ForeignKey(Company, on_delete=models.CASCADE, related_name="number_sequences")
    code = models.CharField(max_length=20)
    description = models.CharField(max_length=120, blank=True)
    prefix = models.CharField(max_length=20, default="")
    next_number = models.PositiveIntegerField(default=1)
    padding = models.PositiveSmallIntegerField(default=4)
    reset_yearly = models.BooleanField(default=False)
    last_reset_year = models.PositiveIntegerField(null=True, blank=True)

    class Meta:
        ordering = ["code"]
        constraints = [models.UniqueConstraint(fields=["company", "code"], name="uniq_sequence_company_code")]
        verbose_name_plural = "number sequences"

    def preview(self):
        return f"{self.prefix}{self.next_number:0{self.padding}d}"

    def __str__(self):
        return f"{self.code} ({self.preview()})"


class AuditLog(models.Model):
    class Action(models.TextChoices):
        CREATE = "CREATE", "Create"
        UPDATE = "UPDATE", "Update"
        DELETE = "DELETE", "Delete"
        SUBMIT = "SUBMIT", "Submit"
        APPROVE = "APPROVE", "Approve"
        REJECT = "REJECT", "Reject"
        POST = "POST", "Post"
        REVERSE = "REVERSE", "Reverse"
        PAYMENT = "PAYMENT", "Payment"
        LOGIN = "LOGIN", "Login"
        LOGOUT = "LOGOUT", "Logout"
        OTHER = "OTHER", "Other"

    company = models.ForeignKey(Company, null=True, blank=True, on_delete=models.SET_NULL, related_name="audit_logs")
    user = models.ForeignKey("erp.User", null=True, blank=True, on_delete=models.SET_NULL, related_name="audit_logs")
    action = models.CharField(max_length=12, choices=Action.choices, default=Action.OTHER)
    entity_type = models.CharField(max_length=60)
    entity_id = models.CharField(max_length=40, blank=True)
    description = models.CharField(max_length=300)
    metadata = models.JSONField(default=dict, blank=True)
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["company", "-created_at"]),
            models.Index(fields=["entity_type", "entity_id"]),
        ]

    def __str__(self):
        return f"{self.created_at:%Y-%m-%d %H:%M} {self.action} {self.entity_type}"
