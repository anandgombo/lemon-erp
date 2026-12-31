from decimal import Decimal

from django.core.exceptions import ValidationError
from django.core.validators import MinValueValidator, MaxValueValidator
from django.db import models
from django.db.models import F, Q
from django.utils import timezone

from .core import Company
from .inventory import Product, Warehouse


class BOM(models.Model):
    company = models.ForeignKey(Company, on_delete=models.CASCADE, related_name="boms")
    product = models.ForeignKey(Product, on_delete=models.PROTECT, related_name="boms")
    name = models.CharField(max_length=120)
    version = models.CharField(max_length=20, default="V1")
    base_quantity = models.DecimalField(max_digits=18, decimal_places=3, default=1, validators=[MinValueValidator(Decimal("0.001"))])
    is_active = models.BooleanField(default=True)
    notes = models.TextField(blank=True)
    created_by = models.ForeignKey("erp.User", null=True, blank=True, on_delete=models.SET_NULL, related_name="boms_created")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["product__code", "-version"]
        constraints = [
            models.UniqueConstraint(fields=["company", "product", "version"], name="uniq_bom_company_product_version"),
            models.CheckConstraint(condition=Q(base_quantity__gt=0), name="bom_base_quantity_positive"),
        ]
        verbose_name = "BOM"
        verbose_name_plural = "BOMs"

    def clean(self):
        if self.product_id and self.company_id != self.product.company_id:
            raise ValidationError("Finished product must belong to the same company.")
        if self.product_id and self.product.product_type != Product.ProductType.ITEM:
            raise ValidationError("A BOM can only be defined for an inventory item.")

    def __str__(self):
        return f"{self.product.code} {self.version} - {self.name}"


class BOMLine(models.Model):
    bom = models.ForeignKey(BOM, on_delete=models.CASCADE, related_name="lines")
    line_number = models.PositiveIntegerField(default=1)
    component = models.ForeignKey(Product, on_delete=models.PROTECT, related_name="bom_components")
    quantity = models.DecimalField(max_digits=18, decimal_places=4, validators=[MinValueValidator(Decimal("0.0001"))])
    scrap_percent = models.DecimalField(max_digits=5, decimal_places=2, default=0, validators=[MinValueValidator(0), MaxValueValidator(100)])

    class Meta:
        ordering = ["line_number"]
        constraints = [
            models.UniqueConstraint(fields=["bom", "line_number"], name="uniq_bom_line_number"),
            models.UniqueConstraint(fields=["bom", "component"], name="uniq_bom_component"),
            models.CheckConstraint(condition=Q(quantity__gt=0), name="bom_line_quantity_positive"),
        ]

    @property
    def effective_quantity(self):
        return self.quantity * (Decimal("1") + self.scrap_percent / Decimal("100"))

    def clean(self):
        if self.bom_id and self.component_id:
            if self.component.company_id != self.bom.company_id:
                raise ValidationError("Component must belong to the same company as the BOM.")
            if self.component_id == self.bom.product_id:
                raise ValidationError("A finished product cannot be its own component.")
            if self.pk is None and BOMLine.objects.filter(bom_id=self.bom_id, component_id=self.component_id).exists():
                raise ValidationError("This component is already on the BOM.")

    def __str__(self):
        return f"{self.bom.product.code}/{self.component.code}"


class Route(models.Model):
    company = models.ForeignKey(Company, on_delete=models.CASCADE, related_name="routes")
    product = models.ForeignKey(Product, on_delete=models.PROTECT, related_name="routes")
    name = models.CharField(max_length=120)
    is_active = models.BooleanField(default=True)
    notes = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["product__code", "name"]
        constraints = [models.UniqueConstraint(fields=["company", "product", "name"], name="uniq_route_company_product_name")]

    def clean(self):
        if self.product_id and self.company_id != self.product.company_id:
            raise ValidationError("Route product must belong to the same company.")

    def __str__(self):
        return f"{self.name} ({self.product.code})"


class RouteOperation(models.Model):
    route = models.ForeignKey(Route, on_delete=models.CASCADE, related_name="operations")
    sequence = models.PositiveIntegerField(default=10)
    code = models.CharField(max_length=20)
    name = models.CharField(max_length=120)
    work_center = models.CharField(max_length=80, blank=True)
    setup_time_minutes = models.DecimalField(max_digits=10, decimal_places=2, default=0, validators=[MinValueValidator(0)])
    run_time_per_unit_minutes = models.DecimalField(max_digits=10, decimal_places=3, default=0, validators=[MinValueValidator(0)])
    labor_rate_per_hour = models.DecimalField(max_digits=12, decimal_places=2, default=0, validators=[MinValueValidator(0)])
    overhead_rate_per_hour = models.DecimalField(max_digits=12, decimal_places=2, default=0, validators=[MinValueValidator(0)])

    class Meta:
        ordering = ["sequence"]
        constraints = [models.UniqueConstraint(fields=["route", "sequence"], name="uniq_route_operation_sequence")]

    def __str__(self):
        return f"{self.sequence} - {self.name}"


class ProductionOrder(models.Model):
    class Status(models.TextChoices):
        PLANNED = "Planned", "Planned"
        RELEASED = "Released", "Released"
        IN_PROGRESS = "In Progress", "In Progress"
        REPORTED = "Reported", "Reported"
        COMPLETED = "Completed", "Completed"
        CANCELLED = "Cancelled", "Cancelled"

    company = models.ForeignKey(Company, on_delete=models.CASCADE, related_name="production_orders")
    number = models.CharField(max_length=30)
    product = models.ForeignKey(Product, on_delete=models.PROTECT, related_name="production_orders")
    bom = models.ForeignKey(BOM, on_delete=models.PROTECT, related_name="production_orders")
    route = models.ForeignKey(Route, null=True, blank=True, on_delete=models.SET_NULL, related_name="production_orders")
    warehouse = models.ForeignKey(Warehouse, on_delete=models.PROTECT, related_name="production_orders")
    quantity = models.DecimalField(max_digits=18, decimal_places=3, validators=[MinValueValidator(Decimal("0.001"))])
    reported_quantity = models.DecimalField(max_digits=18, decimal_places=3, default=0)
    scrapped_quantity = models.DecimalField(max_digits=18, decimal_places=3, default=0)
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.PLANNED)
    planned_start = models.DateField(default=timezone.localdate)
    planned_end = models.DateField(default=timezone.localdate)
    actual_start = models.DateTimeField(null=True, blank=True)
    actual_end = models.DateTimeField(null=True, blank=True)
    planned_material_cost = models.DecimalField(max_digits=18, decimal_places=2, default=0)
    material_cost = models.DecimalField(max_digits=18, decimal_places=2, default=0)
    labor_cost = models.DecimalField(max_digits=18, decimal_places=2, default=0)
    overhead_cost = models.DecimalField(max_digits=18, decimal_places=2, default=0)
    total_cost = models.DecimalField(max_digits=18, decimal_places=2, default=0)
    notes = models.TextField(blank=True)
    created_by = models.ForeignKey("erp.User", null=True, on_delete=models.SET_NULL, related_name="production_orders_created")
    released_by = models.ForeignKey("erp.User", null=True, blank=True, on_delete=models.SET_NULL, related_name="production_orders_released")
    created_at = models.DateTimeField(auto_now_add=True)
    released_at = models.DateTimeField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(fields=["company", "number"], name="uniq_production_order_company_number"),
            models.CheckConstraint(condition=Q(quantity__gt=0), name="production_quantity_positive"),
            models.CheckConstraint(condition=Q(reported_quantity__gte=0) & Q(scrapped_quantity__gte=0), name="production_report_non_negative"),
        ]
        indexes = [models.Index(fields=["company", "status"])]

    def clean(self):
        if self.product_id and self.company_id != self.product.company_id:
            raise ValidationError("Product must belong to the production order company.")
        if self.bom_id and self.product_id and self.bom.product_id != self.product_id:
            raise ValidationError("The BOM must be for the production order's finished product.")
        if self.route_id and self.product_id and self.route.product_id != self.product_id:
            raise ValidationError("The route must be for the production order's finished product.")
        if self.warehouse_id and self.company_id != self.warehouse.company_id:
            raise ValidationError("Warehouse must belong to the production order company.")

    def __str__(self):
        return f"{self.number} - {self.product.name}"


class ProductionOrderMaterial(models.Model):
    production_order = models.ForeignKey(ProductionOrder, on_delete=models.CASCADE, related_name="materials")
    bom_line = models.ForeignKey(BOMLine, on_delete=models.PROTECT, related_name="production_materials")
    product = models.ForeignKey(Product, on_delete=models.PROTECT, related_name="production_materials")
    required_quantity = models.DecimalField(max_digits=18, decimal_places=3, validators=[MinValueValidator(Decimal("0.001"))])
    consumed_quantity = models.DecimalField(max_digits=18, decimal_places=3, default=0)
    unit_cost = models.DecimalField(max_digits=18, decimal_places=4, default=0)

    class Meta:
        ordering = ["bom_line__line_number"]
        constraints = [
            models.UniqueConstraint(fields=["production_order", "bom_line"], name="uniq_production_material"),
            models.CheckConstraint(condition=Q(consumed_quantity__gte=0) & Q(consumed_quantity__lte=F("required_quantity")), name="production_consumed_valid"),
        ]

    @property
    def remaining_quantity(self):
        return self.required_quantity - self.consumed_quantity

    @property
    def cost(self):
        return (self.required_quantity * self.unit_cost).quantize(Decimal("0.01"))

    def __str__(self):
        return f"{self.production_order.number}/{self.product.code}"
