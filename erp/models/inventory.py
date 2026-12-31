from decimal import Decimal

from django.core.exceptions import ValidationError
from django.core.validators import MinValueValidator
from django.db import models
from django.db.models import F, Q
from django.utils import timezone

from .core import Company
from .finance import MainAccount


class UnitOfMeasure(models.Model):
    company = models.ForeignKey(Company, on_delete=models.CASCADE, related_name="uoms")
    code = models.CharField(max_length=12)
    name = models.CharField(max_length=60)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["code"]
        constraints = [models.UniqueConstraint(fields=["company", "code"], name="uniq_uom_company_code")]
        verbose_name_plural = "units of measure"

    def __str__(self):
        return f"{self.code} - {self.name}"


class ProductCategory(models.Model):
    company = models.ForeignKey(Company, on_delete=models.CASCADE, related_name="product_categories")
    code = models.CharField(max_length=20)
    name = models.CharField(max_length=100)
    parent = models.ForeignKey("self", null=True, blank=True, on_delete=models.SET_NULL, related_name="children")
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["name"]
        constraints = [models.UniqueConstraint(fields=["company", "code"], name="uniq_product_category_company_code")]
        verbose_name_plural = "product categories"

    def clean(self):
        if self.parent_id and self.parent.company_id != self.company_id:
            raise ValidationError("Parent category must belong to the same company.")
        if self.pk and self.parent_id == self.pk:
            raise ValidationError("A category cannot be its own parent.")

    def __str__(self):
        return self.name


class Product(models.Model):
    class ProductType(models.TextChoices):
        ITEM = "Item", "Inventory Item"
        SERVICE = "Service", "Service"

    company = models.ForeignKey(Company, on_delete=models.CASCADE, related_name="products")
    code = models.CharField(max_length=30)
    name = models.CharField(max_length=150)
    description = models.TextField(blank=True)
    category = models.ForeignKey(ProductCategory, null=True, blank=True, on_delete=models.SET_NULL, related_name="products")
    uom = models.ForeignKey(UnitOfMeasure, on_delete=models.PROTECT, related_name="products")
    product_type = models.CharField(max_length=10, choices=ProductType.choices, default=ProductType.ITEM)
    standard_cost = models.DecimalField(max_digits=18, decimal_places=4, default=0, validators=[MinValueValidator(0)])
    purchase_price = models.DecimalField(max_digits=18, decimal_places=4, default=0, validators=[MinValueValidator(0)])
    sales_price = models.DecimalField(max_digits=18, decimal_places=4, default=0, validators=[MinValueValidator(0)])
    tax_rate = models.DecimalField("Default tax rate (%)", max_digits=5, decimal_places=2, default=Decimal("18.00"), validators=[MinValueValidator(0)])
    reorder_point = models.DecimalField(max_digits=18, decimal_places=3, default=0, validators=[MinValueValidator(0)])
    is_released = models.BooleanField("Released to transactions", default=True)
    is_active = models.BooleanField(default=True)
    inventory_account = models.ForeignKey(MainAccount, null=True, blank=True, on_delete=models.SET_NULL, related_name="inventory_products", limit_choices_to={"system_role": "inventory"})
    expense_account = models.ForeignKey(MainAccount, null=True, blank=True, on_delete=models.SET_NULL, related_name="expense_products", limit_choices_to={"system_role": "expense"})
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["code"]
        constraints = [models.UniqueConstraint(fields=["company", "code"], name="uniq_product_company_code")]
        indexes = [models.Index(fields=["company", "is_released", "is_active"])]

    def clean(self):
        if self.category_id and self.category.company_id != self.company_id:
            raise ValidationError("Category must belong to the same company.")
        if self.uom_id and self.uom.company_id != self.company_id:
            raise ValidationError("Unit of measure must belong to the same company.")
        for account in (self.inventory_account, self.expense_account):
            if account and account.company_id != self.company_id:
                raise ValidationError("Product accounts must belong to the same company.")
        if self.product_type == self.ProductType.ITEM and self.is_released and not self.reorder_point:
            self.reorder_point = 0

    def __str__(self):
        return f"{self.code} - {self.name}"


class Warehouse(models.Model):
    company = models.ForeignKey(Company, on_delete=models.CASCADE, related_name="warehouses")
    code = models.CharField(max_length=20)
    name = models.CharField(max_length=120)
    address = models.TextField(blank=True)
    manager = models.ForeignKey("erp.User", null=True, blank=True, on_delete=models.SET_NULL, related_name="managed_warehouses")
    allow_negative_stock = models.BooleanField(default=False)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["code"]
        constraints = [models.UniqueConstraint(fields=["company", "code"], name="uniq_warehouse_company_code")]

    def __str__(self):
        return f"{self.code} - {self.name}"


class WarehouseLocation(models.Model):
    class LocationType(models.TextChoices):
        RECEIVING = "Receiving", "Receiving"
        STORAGE = "Storage", "Storage"
        PICKING = "Picking", "Picking"
        SHIPPING = "Shipping", "Shipping"
        QUARANTINE = "Quarantine", "Quarantine"

    warehouse = models.ForeignKey(Warehouse, on_delete=models.CASCADE, related_name="locations")
    code = models.CharField(max_length=20)
    name = models.CharField(max_length=100, blank=True)
    location_type = models.CharField(max_length=12, choices=LocationType.choices, default=LocationType.STORAGE)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["warehouse__code", "code"]
        constraints = [models.UniqueConstraint(fields=["warehouse", "code"], name="uniq_location_warehouse_code")]
        indexes = [models.Index(fields=["warehouse", "location_type"])]

    def __str__(self):
        return f"{self.warehouse.code}/{self.code}"


class InventoryTransaction(models.Model):
    class Type(models.TextChoices):
        OPENING = "Opening", "Opening Balance"
        PURCHASE_RECEIPT = "PurchaseReceipt", "Purchase Receipt"
        SALES_SHIPMENT = "SalesShipment", "Sales Shipment"
        TRANSFER_OUT = "TransferOut", "Transfer Out"
        TRANSFER_IN = "TransferIn", "Transfer In"
        ADJUSTMENT_IN = "AdjustmentIncrease", "Adjustment Increase"
        ADJUSTMENT_OUT = "AdjustmentDecrease", "Adjustment Decrease"
        PRODUCTION_CONSUMPTION = "ProductionConsumption", "Production Consumption"
        PRODUCTION_RECEIPT = "ProductionReceipt", "Production Receipt"

    company = models.ForeignKey(Company, on_delete=models.CASCADE, related_name="inventory_transactions")
    product = models.ForeignKey(Product, on_delete=models.PROTECT, related_name="inventory_transactions")
    warehouse = models.ForeignKey(Warehouse, on_delete=models.PROTECT, related_name="inventory_transactions")
    location = models.ForeignKey(WarehouseLocation, null=True, blank=True, on_delete=models.SET_NULL, related_name="inventory_transactions")
    transaction_type = models.CharField(max_length=24, choices=Type.choices)
    quantity_delta = models.DecimalField(max_digits=18, decimal_places=3)
    unit_cost = models.DecimalField(max_digits=18, decimal_places=4, default=0)
    total_cost = models.DecimalField(max_digits=18, decimal_places=2, default=0)
    reference_type = models.CharField(max_length=40, blank=True)
    reference_id = models.PositiveBigIntegerField(null=True, blank=True)
    reference_number = models.CharField(max_length=40, blank=True)
    transaction_date = models.DateField(default=timezone.localdate)
    notes = models.CharField(max_length=255, blank=True)
    created_by = models.ForeignKey("erp.User", null=True, blank=True, on_delete=models.SET_NULL, related_name="inventory_transactions")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-transaction_date", "-id"]
        indexes = [
            models.Index(fields=["company", "product", "warehouse"]),
            models.Index(fields=["company", "transaction_type", "transaction_date"]),
            models.Index(fields=["reference_type", "reference_id"]),
        ]

    def clean(self):
        if self.quantity_delta == 0:
            raise ValidationError("Transaction quantity cannot be zero.")
        if self.product_id and self.warehouse_id and self.product.company_id != self.warehouse.company_id:
            raise ValidationError("Product and warehouse must belong to the same company.")
        if self.product_id and self.company_id != self.product.company_id:
            raise ValidationError("Transaction company must match product company.")

    @property
    def quantity(self):
        return abs(self.quantity_delta)

    def __str__(self):
        return f"{self.reference_number or self.get_transaction_type_display()} ({self.quantity_delta})"


class InventoryReservation(models.Model):
    class SourceType(models.TextChoices):
        SALES_ORDER = "SalesOrder", "Sales Order"
        PRODUCTION_ORDER = "ProductionOrder", "Production Order"
        MANUAL = "Manual", "Manual"

    class Status(models.TextChoices):
        ACTIVE = "Active", "Active"
        RELEASED = "Released", "Released"
        CONSUMED = "Consumed", "Consumed"

    company = models.ForeignKey(Company, on_delete=models.CASCADE, related_name="inventory_reservations")
    product = models.ForeignKey(Product, on_delete=models.PROTECT, related_name="reservations")
    warehouse = models.ForeignKey(Warehouse, on_delete=models.PROTECT, related_name="reservations")
    quantity = models.DecimalField(max_digits=18, decimal_places=3, validators=[MinValueValidator(Decimal("0.001"))])
    consumed_quantity = models.DecimalField(max_digits=18, decimal_places=3, default=0)
    source_type = models.CharField(max_length=20, choices=SourceType.choices, default=SourceType.MANUAL)
    source_id = models.PositiveBigIntegerField(null=True, blank=True)
    source_number = models.CharField(max_length=40, blank=True)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.ACTIVE)
    created_by = models.ForeignKey("erp.User", null=True, blank=True, on_delete=models.SET_NULL, related_name="reservations")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["company", "product", "warehouse", "status"]),
            models.Index(fields=["source_type", "source_id"]),
        ]
        constraints = [
            models.CheckConstraint(condition=Q(quantity__gt=0), name="reservation_quantity_positive"),
            models.CheckConstraint(condition=Q(consumed_quantity__gte=0) & Q(consumed_quantity__lte=F("quantity")), name="reservation_consumed_valid"),
        ]

    @property
    def remaining_quantity(self):
        return self.quantity - self.consumed_quantity if self.status == self.Status.ACTIVE else Decimal("0")

    def __str__(self):
        return f"{self.source_number or 'Manual'} - {self.product.code} ({self.remaining_quantity})"


class StockTransfer(models.Model):
    class Status(models.TextChoices):
        DRAFT = "Draft", "Draft"
        COMPLETED = "Completed", "Completed"
        CANCELLED = "Cancelled", "Cancelled"

    company = models.ForeignKey(Company, on_delete=models.CASCADE, related_name="stock_transfers")
    number = models.CharField(max_length=30)
    product = models.ForeignKey(Product, on_delete=models.PROTECT, related_name="stock_transfers")
    from_warehouse = models.ForeignKey(Warehouse, on_delete=models.PROTECT, related_name="transfers_out")
    to_warehouse = models.ForeignKey(Warehouse, on_delete=models.PROTECT, related_name="transfers_in")
    from_location = models.ForeignKey(WarehouseLocation, null=True, blank=True, on_delete=models.SET_NULL, related_name="transfers_out")
    to_location = models.ForeignKey(WarehouseLocation, null=True, blank=True, on_delete=models.SET_NULL, related_name="transfers_in")
    quantity = models.DecimalField(max_digits=18, decimal_places=3, validators=[MinValueValidator(Decimal("0.001"))])
    unit_cost = models.DecimalField(max_digits=18, decimal_places=4, default=0)
    transfer_date = models.DateField(default=timezone.localdate)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.DRAFT)
    notes = models.CharField(max_length=255, blank=True)
    created_by = models.ForeignKey("erp.User", null=True, blank=True, on_delete=models.SET_NULL, related_name="stock_transfers")
    completed_by = models.ForeignKey("erp.User", null=True, blank=True, on_delete=models.SET_NULL, related_name="stock_transfers_completed")
    completed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(fields=["company", "number"], name="uniq_transfer_company_number"),
            models.CheckConstraint(condition=~Q(from_warehouse=F("to_warehouse")), name="transfer_warehouses_differ"),
            models.CheckConstraint(condition=Q(quantity__gt=0), name="transfer_quantity_positive"),
        ]

    def clean(self):
        if self.product_id and self.company_id != self.product.company_id:
            raise ValidationError("Product must belong to the transfer company.")
        if self.from_warehouse_id and self.from_warehouse.company_id != self.company_id:
            raise ValidationError("Source warehouse must belong to the transfer company.")
        if self.to_warehouse_id and self.to_warehouse.company_id != self.company_id:
            raise ValidationError("Destination warehouse must belong to the transfer company.")

    def __str__(self):
        return f"{self.number} - {self.product.code}"
