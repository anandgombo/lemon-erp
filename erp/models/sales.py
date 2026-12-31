from decimal import Decimal

from django.core.exceptions import ValidationError
from django.core.validators import MinValueValidator
from django.db import models
from django.db.models import F, Q
from django.utils import timezone

from .core import Company
from .finance import MainAccount
from .inventory import Product, Warehouse, WarehouseLocation


class CustomerGroup(models.Model):
    company = models.ForeignKey(Company, on_delete=models.CASCADE, related_name="customer_groups")
    code = models.CharField(max_length=20)
    name = models.CharField(max_length=100)
    payment_terms_days = models.PositiveSmallIntegerField(default=30)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["code"]
        constraints = [models.UniqueConstraint(fields=["company", "code"], name="uniq_customer_group_company_code")]

    def __str__(self):
        return f"{self.code} - {self.name}"


class Customer(models.Model):
    company = models.ForeignKey(Company, on_delete=models.CASCADE, related_name="customers")
    customer_code = models.CharField(max_length=20)
    name = models.CharField(max_length=150)
    customer_group = models.ForeignKey(CustomerGroup, null=True, blank=True, on_delete=models.SET_NULL, related_name="customers")
    contact_person = models.CharField(max_length=100, blank=True)
    email = models.EmailField(blank=True)
    phone = models.CharField(max_length=30, blank=True)
    billing_address = models.TextField(blank=True)
    shipping_address = models.TextField(blank=True)
    tax_id = models.CharField("Tax / GSTIN", max_length=40, blank=True)
    currency = models.CharField(max_length=3, default="INR")
    payment_terms_days = models.PositiveSmallIntegerField(default=30)
    credit_limit = models.DecimalField(max_digits=18, decimal_places=2, default=0, validators=[MinValueValidator(0)])
    is_active = models.BooleanField(default=True)
    on_hold = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["name"]
        constraints = [models.UniqueConstraint(fields=["company", "customer_code"], name="uniq_customer_company_code")]
        indexes = [models.Index(fields=["company", "is_active", "on_hold"])]

    def clean(self):
        if self.customer_group_id and self.customer_group.company_id != self.company_id:
            raise ValidationError("Customer group must belong to the same company.")

    def __str__(self):
        return f"{self.customer_code} - {self.name}"


class SalesQuotation(models.Model):
    class Status(models.TextChoices):
        DRAFT = "Draft", "Draft"
        SENT = "Sent", "Sent"
        ACCEPTED = "Accepted", "Accepted"
        REJECTED = "Rejected", "Rejected"
        EXPIRED = "Expired", "Expired"
        CONVERTED = "Converted", "Converted to Order"

    company = models.ForeignKey(Company, on_delete=models.CASCADE, related_name="sales_quotations")
    number = models.CharField(max_length=30)
    customer = models.ForeignKey(Customer, on_delete=models.PROTECT, related_name="quotations")
    quote_date = models.DateField(default=timezone.localdate)
    valid_until = models.DateField(default=timezone.localdate)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.DRAFT)
    notes = models.TextField(blank=True)
    created_by = models.ForeignKey("erp.User", null=True, on_delete=models.SET_NULL, related_name="sales_quotations")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [models.UniqueConstraint(fields=["company", "number"], name="uniq_sales_quote_company_number")]
        indexes = [models.Index(fields=["company", "status"])]

    @property
    def subtotal(self):
        return sum((line.line_total for line in self.lines.all()), Decimal("0.00"))

    @property
    def tax_amount(self):
        return sum((line.tax_amount for line in self.lines.all()), Decimal("0.00"))

    @property
    def total_amount(self):
        return self.subtotal + self.tax_amount

    @property
    def is_editable(self):
        return self.status == self.Status.DRAFT

    def __str__(self):
        return f"{self.number} - {self.customer.name}"


class SalesQuotationLine(models.Model):
    quotation = models.ForeignKey(SalesQuotation, on_delete=models.CASCADE, related_name="lines")
    line_number = models.PositiveIntegerField(default=1)
    product = models.ForeignKey(Product, on_delete=models.PROTECT, related_name="sales_quotation_lines")
    description = models.CharField(max_length=255, blank=True)
    quantity = models.DecimalField(max_digits=18, decimal_places=3, validators=[MinValueValidator(Decimal("0.001"))])
    unit_price = models.DecimalField(max_digits=18, decimal_places=4, validators=[MinValueValidator(0)])
    tax_rate = models.DecimalField(max_digits=5, decimal_places=2, default=0, validators=[MinValueValidator(0)])

    class Meta:
        ordering = ["line_number"]
        constraints = [models.UniqueConstraint(fields=["quotation", "line_number"], name="uniq_sales_quote_line_number")]

    @property
    def line_total(self):
        return (self.quantity * self.unit_price).quantize(Decimal("0.01"))

    @property
    def tax_amount(self):
        return (self.line_total * self.tax_rate / Decimal("100")).quantize(Decimal("0.01"))

    def clean(self):
        if self.product_id and self.quotation_id and self.product.company_id != self.quotation.company_id:
            raise ValidationError("Product must belong to the quotation company.")

    def __str__(self):
        return f"{self.quotation.number}/{self.line_number}"


class SalesOrder(models.Model):
    class Status(models.TextChoices):
        DRAFT = "Draft", "Draft"
        CONFIRMED = "Confirmed", "Confirmed"
        PICKING = "Picking", "Picking"
        PICKED = "Picked", "Picked"
        PACKED = "Packed", "Packed"
        SHIPPED = "Shipped", "Shipped"
        INVOICED = "Invoiced", "Invoiced"
        CLOSED = "Closed", "Closed"
        CANCELLED = "Cancelled", "Cancelled"

    company = models.ForeignKey(Company, on_delete=models.CASCADE, related_name="sales_orders")
    number = models.CharField(max_length=30)
    customer = models.ForeignKey(Customer, on_delete=models.PROTECT, related_name="sales_orders")
    quotation = models.ForeignKey(SalesQuotation, null=True, blank=True, on_delete=models.SET_NULL, related_name="sales_orders")
    warehouse = models.ForeignKey(Warehouse, on_delete=models.PROTECT, related_name="sales_orders")
    order_date = models.DateField(default=timezone.localdate)
    requested_date = models.DateField(default=timezone.localdate)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.DRAFT)
    currency = models.CharField(max_length=3, blank=True)
    subtotal = models.DecimalField(max_digits=18, decimal_places=2, default=0)
    tax_amount = models.DecimalField(max_digits=18, decimal_places=2, default=0)
    total_amount = models.DecimalField(max_digits=18, decimal_places=2, default=0)
    notes = models.TextField(blank=True)
    created_by = models.ForeignKey("erp.User", null=True, on_delete=models.SET_NULL, related_name="sales_orders_created")
    confirmed_by = models.ForeignKey("erp.User", null=True, blank=True, on_delete=models.SET_NULL, related_name="sales_orders_confirmed")
    created_at = models.DateTimeField(auto_now_add=True)
    confirmed_at = models.DateTimeField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [models.UniqueConstraint(fields=["company", "number"], name="uniq_sales_order_company_number")]
        indexes = [models.Index(fields=["company", "status", "order_date"])]

    @property
    def is_editable(self):
        return self.status == self.Status.DRAFT

    def __str__(self):
        return f"{self.number} - {self.customer.name}"


class SalesOrderLine(models.Model):
    sales_order = models.ForeignKey(SalesOrder, on_delete=models.CASCADE, related_name="lines")
    line_number = models.PositiveIntegerField(default=1)
    product = models.ForeignKey(Product, on_delete=models.PROTECT, related_name="sales_order_lines")
    description = models.CharField(max_length=255, blank=True)
    quantity = models.DecimalField(max_digits=18, decimal_places=3, validators=[MinValueValidator(Decimal("0.001"))])
    unit_price = models.DecimalField(max_digits=18, decimal_places=4, validators=[MinValueValidator(0)])
    tax_rate = models.DecimalField(max_digits=5, decimal_places=2, default=0, validators=[MinValueValidator(0)])

    class Meta:
        ordering = ["line_number"]
        constraints = [models.UniqueConstraint(fields=["sales_order", "line_number"], name="uniq_sales_order_line_number")]

    @property
    def line_total(self):
        return (self.quantity * self.unit_price).quantize(Decimal("0.01"))

    @property
    def tax_amount(self):
        return (self.line_total * self.tax_rate / Decimal("100")).quantize(Decimal("0.01"))

    def clean(self):
        if self.product_id and self.sales_order_id and self.product.company_id != self.sales_order.company_id:
            raise ValidationError("Product must belong to the sales order company.")

    def __str__(self):
        return f"{self.sales_order.number}/{self.line_number}"


class PickList(models.Model):
    class Status(models.TextChoices):
        OPEN = "Open", "Open"
        PICKED = "Picked", "Picked"
        PACKED = "Packed", "Packed"
        SHIPPED = "Shipped", "Shipped"

    company = models.ForeignKey(Company, on_delete=models.CASCADE, related_name="pick_lists")
    number = models.CharField(max_length=30)
    sales_order = models.OneToOneField(SalesOrder, on_delete=models.CASCADE, related_name="pick_list")
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.OPEN)
    notes = models.TextField(blank=True)
    created_by = models.ForeignKey("erp.User", null=True, on_delete=models.SET_NULL, related_name="pick_lists_created")
    picked_by = models.ForeignKey("erp.User", null=True, blank=True, on_delete=models.SET_NULL, related_name="pick_lists_picked")
    packed_by = models.ForeignKey("erp.User", null=True, blank=True, on_delete=models.SET_NULL, related_name="pick_lists_packed")
    created_at = models.DateTimeField(auto_now_add=True)
    picked_at = models.DateTimeField(null=True, blank=True)
    packed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [models.UniqueConstraint(fields=["company", "number"], name="uniq_pick_list_company_number")]

    def __str__(self):
        return f"{self.number} - {self.sales_order.number}"


class PickListLine(models.Model):
    pick_list = models.ForeignKey(PickList, on_delete=models.CASCADE, related_name="lines")
    sales_order_line = models.ForeignKey(SalesOrderLine, on_delete=models.PROTECT, related_name="pick_lines")
    product = models.ForeignKey(Product, on_delete=models.PROTECT, related_name="pick_lines")
    location = models.ForeignKey(WarehouseLocation, on_delete=models.PROTECT, related_name="pick_lines")
    quantity = models.DecimalField(max_digits=18, decimal_places=3, validators=[MinValueValidator(Decimal("0.001"))])
    picked_quantity = models.DecimalField(max_digits=18, decimal_places=3, default=0)

    class Meta:
        ordering = ["location__code", "id"]
        constraints = [
            models.UniqueConstraint(fields=["pick_list", "sales_order_line", "location"], name="uniq_pick_list_line_location"),
            models.CheckConstraint(condition=Q(picked_quantity__gte=0) & Q(picked_quantity__lte=F("quantity")), name="pick_quantity_valid"),
        ]

    def __str__(self):
        return f"{self.pick_list.number}/{self.product.code}"


class Shipment(models.Model):
    class Status(models.TextChoices):
        SHIPPED = "Shipped", "Shipped"
        DELIVERED = "Delivered", "Delivered"

    company = models.ForeignKey(Company, on_delete=models.CASCADE, related_name="shipments")
    number = models.CharField(max_length=30)
    sales_order = models.OneToOneField(SalesOrder, on_delete=models.CASCADE, related_name="shipment")
    pick_list = models.OneToOneField(PickList, on_delete=models.CASCADE, related_name="shipment")
    shipment_date = models.DateField(default=timezone.localdate)
    carrier = models.CharField(max_length=100, blank=True)
    tracking_number = models.CharField(max_length=100, blank=True)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.SHIPPED)
    shipped_by = models.ForeignKey("erp.User", null=True, on_delete=models.SET_NULL, related_name="shipments_confirmed")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [models.UniqueConstraint(fields=["company", "number"], name="uniq_shipment_company_number")]

    def __str__(self):
        return f"{self.number} - {self.sales_order.number}"


class CustomerInvoice(models.Model):
    class Status(models.TextChoices):
        DRAFT = "Draft", "Draft"
        POSTED = "Posted", "Posted"
        PARTIALLY_PAID = "Partially Paid", "Partially Paid"
        PAID = "Paid", "Paid"
        CANCELLED = "Cancelled", "Cancelled"

    company = models.ForeignKey(Company, on_delete=models.CASCADE, related_name="customer_invoices")
    number = models.CharField(max_length=30)
    customer = models.ForeignKey(Customer, on_delete=models.PROTECT, related_name="invoices")
    sales_order = models.OneToOneField(SalesOrder, on_delete=models.PROTECT, related_name="invoice")
    invoice_date = models.DateField(default=timezone.localdate)
    due_date = models.DateField()
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.DRAFT)
    subtotal = models.DecimalField(max_digits=18, decimal_places=2, default=0)
    tax_amount = models.DecimalField(max_digits=18, decimal_places=2, default=0)
    total_amount = models.DecimalField(max_digits=18, decimal_places=2, default=0)
    paid_amount = models.DecimalField(max_digits=18, decimal_places=2, default=0)
    notes = models.TextField(blank=True)
    created_by = models.ForeignKey("erp.User", null=True, on_delete=models.SET_NULL, related_name="customer_invoices_created")
    posted_by = models.ForeignKey("erp.User", null=True, blank=True, on_delete=models.SET_NULL, related_name="customer_invoices_posted")
    created_at = models.DateTimeField(auto_now_add=True)
    posted_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(fields=["company", "number"], name="uniq_customer_invoice_company_number"),
            models.CheckConstraint(condition=Q(total_amount__gte=0) & Q(paid_amount__gte=0), name="customer_invoice_amounts_non_negative"),
        ]
        indexes = [models.Index(fields=["company", "status", "due_date"])]

    @property
    def outstanding_amount(self):
        return max(self.total_amount - self.paid_amount, Decimal("0.00"))

    @property
    def is_overdue(self):
        return self.status in {self.Status.POSTED, self.Status.PARTIALLY_PAID} and self.due_date < timezone.localdate() and self.outstanding_amount > 0

    def __str__(self):
        return f"{self.number} - {self.customer.name}"


class CustomerInvoiceLine(models.Model):
    invoice = models.ForeignKey(CustomerInvoice, on_delete=models.CASCADE, related_name="lines")
    sales_order_line = models.ForeignKey(SalesOrderLine, on_delete=models.PROTECT, related_name="invoice_lines")
    product = models.ForeignKey(Product, on_delete=models.PROTECT, related_name="customer_invoice_lines")
    description = models.CharField(max_length=255, blank=True)
    quantity = models.DecimalField(max_digits=18, decimal_places=3, validators=[MinValueValidator(Decimal("0.001"))])
    unit_price = models.DecimalField(max_digits=18, decimal_places=4, validators=[MinValueValidator(0)])
    tax_rate = models.DecimalField(max_digits=5, decimal_places=2, default=0, validators=[MinValueValidator(0)])

    class Meta:
        ordering = ["sales_order_line__line_number"]
        constraints = [models.UniqueConstraint(fields=["invoice", "sales_order_line"], name="uniq_customer_invoice_line")]

    @property
    def line_total(self):
        return (self.quantity * self.unit_price).quantize(Decimal("0.01"))

    @property
    def tax_amount(self):
        return (self.line_total * self.tax_rate / Decimal("100")).quantize(Decimal("0.01"))

    def __str__(self):
        return f"{self.invoice.number}/{self.product.code}"


class CustomerPayment(models.Model):
    class Method(models.TextChoices):
        BANK_TRANSFER = "Bank Transfer", "Bank Transfer"
        NEFT = "NEFT", "NEFT"
        RTGS = "RTGS", "RTGS"
        UPI = "UPI", "UPI"
        CHEQUE = "Cheque", "Cheque"
        CASH = "Cash", "Cash"

    company = models.ForeignKey(Company, on_delete=models.CASCADE, related_name="customer_payments")
    number = models.CharField(max_length=30)
    customer = models.ForeignKey(Customer, on_delete=models.PROTECT, related_name="payments")
    invoice = models.ForeignKey(CustomerInvoice, on_delete=models.PROTECT, related_name="payments")
    payment_date = models.DateField(default=timezone.localdate)
    amount = models.DecimalField(max_digits=18, decimal_places=2, validators=[MinValueValidator(Decimal("0.01"))])
    method = models.CharField(max_length=20, choices=Method.choices, default=Method.BANK_TRANSFER)
    reference = models.CharField(max_length=80, blank=True)
    bank_account = models.ForeignKey(MainAccount, null=True, blank=True, on_delete=models.PROTECT, related_name="customer_payments")
    created_by = models.ForeignKey("erp.User", null=True, on_delete=models.SET_NULL, related_name="customer_payments_created")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-payment_date", "-id"]
        constraints = [
            models.UniqueConstraint(fields=["company", "number"], name="uniq_customer_payment_company_number"),
            models.CheckConstraint(condition=Q(amount__gt=0), name="customer_payment_amount_positive"),
        ]

    def __str__(self):
        return f"{self.number} - {self.customer.name} ({self.amount})"
