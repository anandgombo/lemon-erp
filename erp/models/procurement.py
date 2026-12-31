from decimal import Decimal

from django.core.exceptions import ValidationError
from django.core.validators import MinValueValidator
from django.db import models
from django.db.models import F, Q
from django.utils import timezone

from .core import Company
from .finance import MainAccount
from .inventory import Product, Warehouse, WarehouseLocation


class VendorGroup(models.Model):
    company = models.ForeignKey(Company, on_delete=models.CASCADE, related_name="vendor_groups")
    code = models.CharField(max_length=20)
    name = models.CharField(max_length=100)
    payment_terms_days = models.PositiveSmallIntegerField(default=30)
    default_expense_account = models.ForeignKey(MainAccount, null=True, blank=True, on_delete=models.SET_NULL, related_name="vendor_groups")
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["code"]
        constraints = [models.UniqueConstraint(fields=["company", "code"], name="uniq_vendor_group_company_code")]

    def __str__(self):
        return f"{self.code} - {self.name}"


class Vendor(models.Model):
    company = models.ForeignKey(Company, on_delete=models.CASCADE, related_name="vendors")
    vendor_code = models.CharField(max_length=20)
    name = models.CharField(max_length=150)
    vendor_group = models.ForeignKey(VendorGroup, null=True, blank=True, on_delete=models.SET_NULL, related_name="vendors")
    contact_person = models.CharField(max_length=100, blank=True)
    email = models.EmailField(blank=True)
    phone = models.CharField(max_length=30, blank=True)
    address = models.TextField(blank=True)
    tax_id = models.CharField("Tax / GSTIN", max_length=40, blank=True)
    currency = models.CharField(max_length=3, default="INR")
    payment_terms_days = models.PositiveSmallIntegerField(default=30)
    bank_account = models.CharField(max_length=80, blank=True)
    is_active = models.BooleanField(default=True)
    on_hold = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["name"]
        constraints = [models.UniqueConstraint(fields=["company", "vendor_code"], name="uniq_vendor_company_code")]
        indexes = [models.Index(fields=["company", "is_active", "on_hold"])]

    def clean(self):
        if self.vendor_group_id and self.vendor_group.company_id != self.company_id:
            raise ValidationError("Vendor group must belong to the same company.")

    def __str__(self):
        return f"{self.vendor_code} - {self.name}"


class PurchaseRequisition(models.Model):
    class Status(models.TextChoices):
        DRAFT = "Draft", "Draft"
        IN_REVIEW = "In Review", "In Review"
        APPROVED = "Approved", "Approved"
        REJECTED = "Rejected", "Rejected"
        CANCELLED = "Cancelled", "Cancelled"
        CONVERTED = "Converted", "Converted to PO"

    company = models.ForeignKey(Company, on_delete=models.CASCADE, related_name="purchase_requisitions")
    number = models.CharField(max_length=30)
    title = models.CharField(max_length=150)
    department = models.CharField(max_length=80, blank=True)
    justification = models.TextField(blank=True)
    required_date = models.DateField(default=timezone.localdate)
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.DRAFT)
    requested_by = models.ForeignKey("erp.User", null=True, on_delete=models.SET_NULL, related_name="requisitions")
    created_at = models.DateTimeField(auto_now_add=True)
    submitted_at = models.DateTimeField(null=True, blank=True)
    approved_at = models.DateTimeField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [models.UniqueConstraint(fields=["company", "number"], name="uniq_pr_company_number")]
        indexes = [models.Index(fields=["company", "status"])]

    @property
    def total_estimated(self):
        return sum((line.line_total for line in self.lines.all()), Decimal("0.00"))

    @property
    def is_editable(self):
        return self.status in {self.Status.DRAFT, self.Status.REJECTED}

    def __str__(self):
        return f"{self.number} - {self.title}"


class PurchaseRequisitionLine(models.Model):
    requisition = models.ForeignKey(PurchaseRequisition, on_delete=models.CASCADE, related_name="lines")
    line_number = models.PositiveIntegerField(default=1)
    product = models.ForeignKey(Product, on_delete=models.PROTECT, related_name="requisition_lines")
    description = models.CharField(max_length=255, blank=True)
    quantity = models.DecimalField(max_digits=18, decimal_places=3, validators=[MinValueValidator(Decimal("0.001"))])
    estimated_unit_price = models.DecimalField(max_digits=18, decimal_places=4, default=0, validators=[MinValueValidator(0)])

    class Meta:
        ordering = ["line_number"]
        constraints = [
            models.UniqueConstraint(fields=["requisition", "line_number"], name="uniq_pr_line_number"),
            models.CheckConstraint(condition=Q(quantity__gt=0), name="pr_line_quantity_positive"),
        ]

    @property
    def line_total(self):
        return self.quantity * self.estimated_unit_price

    def clean(self):
        if self.product_id and self.requisition_id and self.product.company_id != self.requisition.company_id:
            raise ValidationError("Product must belong to the requisition company.")

    def __str__(self):
        return f"{self.requisition.number}/{self.line_number}"


class RFQ(models.Model):
    class Status(models.TextChoices):
        DRAFT = "Draft", "Draft"
        OPEN = "Open", "Open"
        CLOSED = "Closed", "Closed"
        AWARDED = "Awarded", "Awarded"
        CANCELLED = "Cancelled", "Cancelled"

    company = models.ForeignKey(Company, on_delete=models.CASCADE, related_name="rfqs")
    number = models.CharField(max_length=30)
    title = models.CharField(max_length=150)
    requisition = models.ForeignKey(PurchaseRequisition, on_delete=models.PROTECT, related_name="rfqs")
    vendors = models.ManyToManyField(Vendor, related_name="rfqs", blank=True)
    deadline = models.DateField()
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.OPEN)
    notes = models.TextField(blank=True)
    created_by = models.ForeignKey("erp.User", null=True, on_delete=models.SET_NULL, related_name="rfqs")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [models.UniqueConstraint(fields=["company", "number"], name="uniq_rfq_company_number")]
        verbose_name = "RFQ"
        verbose_name_plural = "RFQs"

    @property
    def is_open(self):
        return self.status == self.Status.OPEN

    def __str__(self):
        return f"{self.number} - {self.title}"


class VendorQuotation(models.Model):
    class Status(models.TextChoices):
        RECEIVED = "Received", "Received"
        SHORTLISTED = "Shortlisted", "Shortlisted"
        AWARDED = "Awarded", "Awarded"
        REJECTED = "Rejected", "Rejected"

    company = models.ForeignKey(Company, on_delete=models.CASCADE, related_name="vendor_quotations")
    rfq = models.ForeignKey(RFQ, on_delete=models.CASCADE, related_name="quotations")
    vendor = models.ForeignKey(Vendor, on_delete=models.PROTECT, related_name="quotations")
    quote_number = models.CharField(max_length=40)
    quote_date = models.DateField(default=timezone.localdate)
    valid_until = models.DateField(null=True, blank=True)
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.RECEIVED)
    notes = models.TextField(blank=True)
    created_by = models.ForeignKey("erp.User", null=True, on_delete=models.SET_NULL, related_name="quotations_entered")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(fields=["rfq", "vendor"], name="uniq_quotation_rfq_vendor"),
            models.UniqueConstraint(fields=["company", "quote_number"], name="uniq_quotation_company_number"),
        ]

    @property
    def total_amount(self):
        return sum((line.line_total for line in self.lines.all()), Decimal("0.00"))

    def __str__(self):
        return f"{self.quote_number} - {self.vendor.name}"


class VendorQuotationLine(models.Model):
    quotation = models.ForeignKey(VendorQuotation, on_delete=models.CASCADE, related_name="lines")
    requisition_line = models.ForeignKey(PurchaseRequisitionLine, on_delete=models.PROTECT, related_name="quotation_lines")
    product = models.ForeignKey(Product, on_delete=models.PROTECT, related_name="quotation_lines")
    description = models.CharField(max_length=255, blank=True)
    quantity = models.DecimalField(max_digits=18, decimal_places=3, validators=[MinValueValidator(Decimal("0.001"))])
    unit_price = models.DecimalField(max_digits=18, decimal_places=4, validators=[MinValueValidator(0)])

    class Meta:
        ordering = ["requisition_line__line_number"]
        constraints = [models.UniqueConstraint(fields=["quotation", "requisition_line"], name="uniq_quotation_line")]

    @property
    def line_total(self):
        return self.quantity * self.unit_price

    def __str__(self):
        return f"{self.quotation.quote_number}/{self.product.code}"


class PurchaseOrder(models.Model):
    class Status(models.TextChoices):
        DRAFT = "Draft", "Draft"
        IN_REVIEW = "In Review", "In Review"
        APPROVED = "Approved", "Approved"
        REJECTED = "Rejected", "Rejected"
        CONFIRMED = "Confirmed", "Confirmed"
        PARTIALLY_RECEIVED = "Partially Received", "Partially Received"
        RECEIVED = "Received", "Received"
        INVOICED = "Invoiced", "Invoiced"
        CANCELLED = "Cancelled", "Cancelled"

    company = models.ForeignKey(Company, on_delete=models.CASCADE, related_name="purchase_orders")
    number = models.CharField(max_length=30)
    vendor = models.ForeignKey(Vendor, on_delete=models.PROTECT, related_name="purchase_orders")
    requisition = models.ForeignKey(PurchaseRequisition, null=True, blank=True, on_delete=models.SET_NULL, related_name="purchase_orders")
    rfq = models.ForeignKey(RFQ, null=True, blank=True, on_delete=models.SET_NULL, related_name="purchase_orders")
    order_date = models.DateField(default=timezone.localdate)
    expected_date = models.DateField(default=timezone.localdate)
    delivery_terms = models.CharField(max_length=120, blank=True)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.DRAFT)
    currency = models.CharField(max_length=3, blank=True)
    subtotal = models.DecimalField(max_digits=18, decimal_places=2, default=0)
    tax_amount = models.DecimalField(max_digits=18, decimal_places=2, default=0)
    total_amount = models.DecimalField(max_digits=18, decimal_places=2, default=0)
    notes = models.TextField(blank=True)
    requested_by = models.ForeignKey("erp.User", null=True, on_delete=models.SET_NULL, related_name="purchase_orders")
    approved_by = models.ForeignKey("erp.User", null=True, blank=True, on_delete=models.SET_NULL, related_name="purchase_orders_approved")
    confirmed_by = models.ForeignKey("erp.User", null=True, blank=True, on_delete=models.SET_NULL, related_name="purchase_orders_confirmed")
    created_at = models.DateTimeField(auto_now_add=True)
    submitted_at = models.DateTimeField(null=True, blank=True)
    approved_at = models.DateTimeField(null=True, blank=True)
    confirmed_at = models.DateTimeField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [models.UniqueConstraint(fields=["company", "number"], name="uniq_po_company_number")]
        indexes = [models.Index(fields=["company", "status", "order_date"])]

    @property
    def is_editable(self):
        return self.status in {self.Status.DRAFT, self.Status.REJECTED}

    @property
    def is_receivable(self):
        return self.status in {self.Status.CONFIRMED, self.Status.PARTIALLY_RECEIVED}

    @property
    def is_invoiceable(self):
        return self.status in {self.Status.CONFIRMED, self.Status.PARTIALLY_RECEIVED, self.Status.RECEIVED, self.Status.INVOICED}

    def __str__(self):
        return f"{self.number} - {self.vendor.name}"


class PurchaseOrderLine(models.Model):
    purchase_order = models.ForeignKey(PurchaseOrder, on_delete=models.CASCADE, related_name="lines")
    line_number = models.PositiveIntegerField(default=1)
    product = models.ForeignKey(Product, on_delete=models.PROTECT, related_name="purchase_order_lines")
    description = models.CharField(max_length=255, blank=True)
    quantity = models.DecimalField(max_digits=18, decimal_places=3, validators=[MinValueValidator(Decimal("0.001"))])
    received_quantity = models.DecimalField(max_digits=18, decimal_places=3, default=0)
    invoiced_quantity = models.DecimalField(max_digits=18, decimal_places=3, default=0)
    unit_price = models.DecimalField(max_digits=18, decimal_places=4, validators=[MinValueValidator(0)])
    tax_rate = models.DecimalField(max_digits=5, decimal_places=2, default=0, validators=[MinValueValidator(0)])
    warehouse = models.ForeignKey(Warehouse, on_delete=models.PROTECT, related_name="purchase_order_lines")

    class Meta:
        ordering = ["line_number"]
        constraints = [
            models.UniqueConstraint(fields=["purchase_order", "line_number"], name="uniq_po_line_number"),
            models.CheckConstraint(condition=Q(quantity__gt=0), name="po_line_quantity_positive"),
            models.CheckConstraint(condition=Q(received_quantity__gte=0) & Q(received_quantity__lte=F("quantity")), name="po_line_received_within_ordered"),
            models.CheckConstraint(condition=Q(invoiced_quantity__gte=0) & Q(invoiced_quantity__lte=F("received_quantity")), name="po_line_invoiced_within_received"),
        ]

    @property
    def line_total(self):
        return (self.quantity * self.unit_price).quantize(Decimal("0.01"))

    @property
    def tax_amount(self):
        return (self.line_total * self.tax_rate / Decimal("100")).quantize(Decimal("0.01"))

    @property
    def remaining_receipt_quantity(self):
        return self.quantity - self.received_quantity

    @property
    def remaining_invoice_quantity(self):
        return self.received_quantity - self.invoiced_quantity

    def __str__(self):
        return f"{self.purchase_order.number}/{self.line_number}"


class ProductReceipt(models.Model):
    class Status(models.TextChoices):
        DRAFT = "Draft", "Draft"
        POSTED = "Posted", "Posted"

    company = models.ForeignKey(Company, on_delete=models.CASCADE, related_name="product_receipts")
    number = models.CharField(max_length=30)
    purchase_order = models.ForeignKey(PurchaseOrder, on_delete=models.PROTECT, related_name="receipts")
    receipt_date = models.DateField(default=timezone.localdate)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.POSTED)
    notes = models.CharField(max_length=255, blank=True)
    created_by = models.ForeignKey("erp.User", null=True, on_delete=models.SET_NULL, related_name="receipts_created")
    posted_by = models.ForeignKey("erp.User", null=True, blank=True, on_delete=models.SET_NULL, related_name="receipts_posted")
    posted_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [models.UniqueConstraint(fields=["company", "number"], name="uniq_receipt_company_number")]

    @property
    def total_quantity(self):
        return sum((line.quantity for line in self.lines.all()), Decimal("0.000"))

    def __str__(self):
        return f"{self.number} - {self.purchase_order.number}"


class ProductReceiptLine(models.Model):
    receipt = models.ForeignKey(ProductReceipt, on_delete=models.CASCADE, related_name="lines")
    purchase_order_line = models.ForeignKey(PurchaseOrderLine, on_delete=models.PROTECT, related_name="receipt_lines")
    product = models.ForeignKey(Product, on_delete=models.PROTECT, related_name="receipt_lines")
    warehouse = models.ForeignKey(Warehouse, on_delete=models.PROTECT, related_name="receipt_lines")
    location = models.ForeignKey(WarehouseLocation, null=True, blank=True, on_delete=models.SET_NULL, related_name="receipt_lines")
    quantity = models.DecimalField(max_digits=18, decimal_places=3, validators=[MinValueValidator(Decimal("0.001"))])
    unit_cost = models.DecimalField(max_digits=18, decimal_places=4, validators=[MinValueValidator(0)])

    class Meta:
        constraints = [models.CheckConstraint(condition=Q(quantity__gt=0), name="receipt_line_quantity_positive")]

    @property
    def line_total(self):
        return self.quantity * self.unit_cost

    def __str__(self):
        return f"{self.receipt.number}/{self.product.code}"


class VendorInvoice(models.Model):
    class Status(models.TextChoices):
        DRAFT = "Draft", "Draft"
        MATCHED = "Matched", "Matched"
        DISCREPANCY = "Discrepancy", "Discrepancy"
        PENDING_APPROVAL = "Pending Approval", "Pending Approval"
        APPROVED = "Approved", "Approved"
        REJECTED = "Rejected", "Rejected"
        POSTED = "Posted", "Posted"
        PARTIALLY_PAID = "Partially Paid", "Partially Paid"
        PAID = "Paid", "Paid"

    company = models.ForeignKey(Company, on_delete=models.CASCADE, related_name="vendor_invoices")
    number = models.CharField(max_length=30)
    vendor = models.ForeignKey(Vendor, on_delete=models.PROTECT, related_name="invoices")
    purchase_order = models.ForeignKey(PurchaseOrder, on_delete=models.PROTECT, related_name="vendor_invoices")
    vendor_invoice_number = models.CharField(max_length=60)
    invoice_date = models.DateField(default=timezone.localdate)
    due_date = models.DateField()
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.DRAFT)
    subtotal = models.DecimalField(max_digits=18, decimal_places=2, default=0)
    tax_amount = models.DecimalField(max_digits=18, decimal_places=2, default=0)
    total_amount = models.DecimalField(max_digits=18, decimal_places=2, default=0)
    paid_amount = models.DecimalField(max_digits=18, decimal_places=2, default=0)
    match_notes = models.TextField(blank=True)
    notes = models.TextField(blank=True)
    created_by = models.ForeignKey("erp.User", null=True, on_delete=models.SET_NULL, related_name="vendor_invoices_created")
    approved_by = models.ForeignKey("erp.User", null=True, blank=True, on_delete=models.SET_NULL, related_name="vendor_invoices_approved")
    posted_by = models.ForeignKey("erp.User", null=True, blank=True, on_delete=models.SET_NULL, related_name="vendor_invoices_posted")
    created_at = models.DateTimeField(auto_now_add=True)
    submitted_at = models.DateTimeField(null=True, blank=True)
    approved_at = models.DateTimeField(null=True, blank=True)
    posted_at = models.DateTimeField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(fields=["company", "number"], name="uniq_vendor_invoice_company_number"),
            models.UniqueConstraint(fields=["company", "vendor", "vendor_invoice_number"], name="uniq_vendor_invoice_reference"),
            models.CheckConstraint(condition=Q(total_amount__gte=0) & Q(paid_amount__gte=0), name="vendor_invoice_amounts_non_negative"),
        ]
        indexes = [models.Index(fields=["company", "status", "due_date"])]

    @property
    def outstanding_amount(self):
        return max(self.total_amount - self.paid_amount, Decimal("0.00"))

    @property
    def is_overdue(self):
        return self.status in {self.Status.POSTED, self.Status.PARTIALLY_PAID} and self.due_date < timezone.localdate() and self.outstanding_amount > 0

    def __str__(self):
        return f"{self.number} - {self.vendor_invoice_number}"


class VendorInvoiceLine(models.Model):
    invoice = models.ForeignKey(VendorInvoice, on_delete=models.CASCADE, related_name="lines")
    purchase_order_line = models.ForeignKey(PurchaseOrderLine, on_delete=models.PROTECT, related_name="invoice_lines")
    product = models.ForeignKey(Product, on_delete=models.PROTECT, related_name="vendor_invoice_lines")
    description = models.CharField(max_length=255, blank=True)
    quantity = models.DecimalField(max_digits=18, decimal_places=3, validators=[MinValueValidator(Decimal("0.001"))])
    unit_price = models.DecimalField(max_digits=18, decimal_places=4, validators=[MinValueValidator(0)])
    tax_rate = models.DecimalField(max_digits=5, decimal_places=2, default=0, validators=[MinValueValidator(0)])

    class Meta:
        ordering = ["purchase_order_line__line_number"]
        constraints = [models.UniqueConstraint(fields=["invoice", "purchase_order_line"], name="uniq_vendor_invoice_line")]

    @property
    def line_total(self):
        return (self.quantity * self.unit_price).quantize(Decimal("0.01"))

    @property
    def tax_amount(self):
        return (self.line_total * self.tax_rate / Decimal("100")).quantize(Decimal("0.01"))

    def __str__(self):
        return f"{self.invoice.number}/{self.product.code}"


class Payment(models.Model):
    class Method(models.TextChoices):
        BANK_TRANSFER = "Bank Transfer", "Bank Transfer"
        NEFT = "NEFT", "NEFT"
        RTGS = "RTGS", "RTGS"
        CHEQUE = "Cheque", "Cheque"
        CASH = "Cash", "Cash"

    company = models.ForeignKey(Company, on_delete=models.CASCADE, related_name="vendor_payments")
    number = models.CharField(max_length=30)
    vendor = models.ForeignKey(Vendor, on_delete=models.PROTECT, related_name="payments")
    invoice = models.ForeignKey(VendorInvoice, on_delete=models.PROTECT, related_name="payments")
    payment_date = models.DateField(default=timezone.localdate)
    amount = models.DecimalField(max_digits=18, decimal_places=2, validators=[MinValueValidator(Decimal("0.01"))])
    method = models.CharField(max_length=20, choices=Method.choices, default=Method.BANK_TRANSFER)
    reference = models.CharField(max_length=80, blank=True)
    bank_account = models.ForeignKey(MainAccount, null=True, blank=True, on_delete=models.PROTECT, related_name="vendor_payments")
    created_by = models.ForeignKey("erp.User", null=True, on_delete=models.SET_NULL, related_name="vendor_payments_created")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-payment_date", "-id"]
        constraints = [
            models.UniqueConstraint(fields=["company", "number"], name="uniq_payment_company_number"),
            models.CheckConstraint(condition=Q(amount__gt=0), name="payment_amount_positive"),
        ]

    def __str__(self):
        return f"{self.number} - {self.vendor.name} ({self.amount})"
