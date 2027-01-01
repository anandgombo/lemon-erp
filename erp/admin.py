from django.contrib import admin
from django.contrib.auth.admin import UserAdmin as BaseUserAdmin

from .models import (
    AccountingPeriod, AuditLog, BOM, BOMLine, Company, Customer, CustomerGroup, CustomerInvoice,
    CustomerInvoiceLine, CustomerPayment, FinancialDimension, FinancialDimensionValue, FiscalYear,
    InventoryReservation, InventoryTransaction, Journal, JournalLine, MainAccount, NumberSequence,
    Payment, Permission, PickList, PickListLine, Product, ProductCategory, ProductReceipt,
    ProductReceiptLine, ProductionOrder, ProductionOrderMaterial, PurchaseOrder, PurchaseOrderLine,
    PurchaseRequisition, PurchaseRequisitionLine, RFQ, Role, Route, RouteOperation, SalesOrder,
    SalesOrderLine, SalesQuotation, SalesQuotationLine, Shipment, StockTransfer, UnitOfMeasure,
    User, Vendor, VendorGroup, VendorInvoice, VendorInvoiceLine, VendorQuotation, VendorQuotationLine,
    Warehouse, WarehouseLocation, Workflow, WorkflowApproval, WorkflowLevel,
)

admin.site.site_header = "Lemon ERP Administration"
admin.site.site_title = "Lemon ERP Admin"
admin.site.index_title = "Master data and configuration"


class ReadOnlyAdmin(admin.ModelAdmin):
    """System-generated records that must only be reviewed in Django admin."""

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(User)
class ERPUserAdmin(BaseUserAdmin):
    list_display = ("username", "email", "first_name", "last_name", "role", "current_company", "is_staff", "is_active")
    list_filter = BaseUserAdmin.list_filter + ("role", "companies", "current_company")
    search_fields = ("username", "first_name", "last_name", "email", "phone")
    filter_horizontal = ("groups", "user_permissions", "companies")
    fieldsets = BaseUserAdmin.fieldsets + (
        ("Lemon ERP", {"fields": ("role", "companies", "current_company", "phone", "theme")}),
    )
    add_fieldsets = BaseUserAdmin.add_fieldsets + (
        ("Lemon ERP", {"fields": ("role", "companies", "current_company", "phone")}),
    )


@admin.register(Permission)
class PermissionAdmin(admin.ModelAdmin):
    list_display = ("code", "name", "module")
    list_filter = ("module",)
    search_fields = ("code", "name")


@admin.register(Role)
class RoleAdmin(admin.ModelAdmin):
    list_display = ("name", "code", "is_system")
    list_filter = ("is_system",)
    search_fields = ("name", "code")
    filter_horizontal = ("permissions",)


@admin.register(Company)
class CompanyAdmin(admin.ModelAdmin):
    list_display = ("code", "name", "currency", "fiscal_year_start_month", "is_active")
    list_filter = ("is_active", "currency")
    search_fields = ("code", "name", "legal_name", "tax_id")
    readonly_fields = ("created_at", "updated_at")


class FinancialDimensionValueInline(admin.TabularInline):
    model = FinancialDimensionValue
    extra = 0


@admin.register(FinancialDimension)
class FinancialDimensionAdmin(admin.ModelAdmin):
    list_display = ("code", "name", "company", "is_active")
    list_filter = ("company", "is_active")
    search_fields = ("code", "name")
    inlines = (FinancialDimensionValueInline,)


@admin.register(FinancialDimensionValue)
class FinancialDimensionValueAdmin(admin.ModelAdmin):
    list_display = ("code", "name", "dimension", "is_active")
    list_filter = ("dimension", "is_active")
    search_fields = ("code", "name")


class AccountingPeriodInline(admin.TabularInline):
    model = AccountingPeriod
    extra = 0
    fields = ("number", "name", "start_date", "end_date", "status")


@admin.register(FiscalYear)
class FiscalYearAdmin(admin.ModelAdmin):
    list_display = ("code", "company", "start_date", "end_date", "status")
    list_filter = ("company", "status")
    search_fields = ("code",)
    inlines = (AccountingPeriodInline,)


@admin.register(AccountingPeriod)
class AccountingPeriodAdmin(admin.ModelAdmin):
    list_display = ("name", "company", "fiscal_year", "number", "start_date", "end_date", "status")
    list_filter = ("company", "fiscal_year", "status")
    search_fields = ("name", "number")


@admin.register(NumberSequence)
class NumberSequenceAdmin(admin.ModelAdmin):
    list_display = ("code", "company", "prefix", "next_number", "padding", "reset_yearly")
    list_filter = ("company", "reset_yearly")
    search_fields = ("code", "description")


@admin.register(AuditLog)
class AuditLogAdmin(ReadOnlyAdmin):
    list_display = ("created_at", "company", "user", "action", "entity_type", "entity_id", "description")
    list_filter = ("company", "action", "entity_type", "created_at")
    search_fields = ("description", "entity_type", "entity_id", "user__username")
    date_hierarchy = "created_at"


@admin.register(MainAccount)
class MainAccountAdmin(admin.ModelAdmin):
    list_display = ("number", "name", "company", "account_type", "category", "is_active", "allow_posting")
    list_filter = ("company", "account_type", "category", "is_active", "allow_posting")
    search_fields = ("number", "name")


class JournalLineInline(admin.TabularInline):
    model = JournalLine
    extra = 0
    fields = ("line_number", "main_account", "description", "debit", "credit")

    def get_readonly_fields(self, request, obj=None):
        if obj and obj.status == Journal.Status.POSTED:
            return self.fields
        return ()


@admin.register(Journal)
class JournalAdmin(admin.ModelAdmin):
    list_display = ("number", "company", "journal_type", "date", "status", "currency", "posted_at")
    list_filter = ("company", "journal_type", "status", "date")
    search_fields = ("number", "name", "reference", "description")
    date_hierarchy = "date"
    readonly_fields = ("created_by", "submitted_at", "approved_by", "approved_at", "posted_by", "posted_at", "created_at", "updated_at")
    inlines = (JournalLineInline,)

    def get_readonly_fields(self, request, obj=None):
        fields = super().get_readonly_fields(request, obj)
        if obj and obj.status == Journal.Status.POSTED:
            return fields + ("company", "number", "name", "journal_type", "date", "reference", "description", "currency", "status", "reversal_of")
        return fields

    def has_delete_permission(self, request, obj=None):
        if obj and obj.status == Journal.Status.POSTED:
            return False
        return super().has_delete_permission(request, obj)


@admin.register(JournalLine)
class JournalLineAdmin(admin.ModelAdmin):
    list_display = ("journal", "line_number", "main_account", "debit", "credit")
    list_filter = ("main_account__company", "main_account__account_type")
    search_fields = ("journal__number", "description", "main_account__number")


# --- Procurement / Source-to-Pay ---


@admin.register(VendorGroup)
class VendorGroupAdmin(admin.ModelAdmin):
    list_display = ("code", "name", "company", "payment_terms_days", "is_active")
    list_filter = ("company", "is_active")
    search_fields = ("code", "name")


@admin.register(Vendor)
class VendorAdmin(admin.ModelAdmin):
    list_display = ("vendor_code", "name", "company", "vendor_group", "currency", "is_active", "on_hold")
    list_filter = ("company", "vendor_group", "is_active", "on_hold")
    search_fields = ("vendor_code", "name", "tax_id", "email", "phone")
    readonly_fields = ("created_at",)


class PurchaseRequisitionLineInline(admin.TabularInline):
    model = PurchaseRequisitionLine
    extra = 0


@admin.register(PurchaseRequisition)
class PurchaseRequisitionAdmin(admin.ModelAdmin):
    list_display = ("number", "title", "company", "department", "status", "requested_by", "created_at")
    list_filter = ("company", "status", "department")
    search_fields = ("number", "title", "department")
    readonly_fields = ("requested_by", "created_at", "submitted_at", "approved_at", "updated_at")
    inlines = (PurchaseRequisitionLineInline,)


@admin.register(RFQ)
class RFQAdmin(admin.ModelAdmin):
    list_display = ("number", "title", "company", "requisition", "deadline", "status")
    list_filter = ("company", "status", "deadline")
    search_fields = ("number", "title")
    readonly_fields = ("created_by", "created_at")


class VendorQuotationLineInline(admin.TabularInline):
    model = VendorQuotationLine
    extra = 0


@admin.register(VendorQuotation)
class VendorQuotationAdmin(admin.ModelAdmin):
    list_display = ("quote_number", "rfq", "vendor", "quote_date", "valid_until", "status")
    list_filter = ("status", "vendor", "rfq__company")
    search_fields = ("quote_number", "vendor__name", "rfq__number")
    readonly_fields = ("created_by", "created_at")
    inlines = (VendorQuotationLineInline,)


class PurchaseOrderLineInline(admin.TabularInline):
    model = PurchaseOrderLine
    extra = 0


@admin.register(PurchaseOrder)
class PurchaseOrderAdmin(admin.ModelAdmin):
    list_display = ("number", "vendor", "company", "order_date", "expected_date", "status", "total_amount")
    list_filter = ("company", "status", "order_date", "vendor")
    search_fields = ("number", "vendor__name", "requisition__number")
    date_hierarchy = "order_date"
    readonly_fields = ("requested_by", "approved_by", "confirmed_by", "created_at", "submitted_at", "approved_at", "confirmed_at", "updated_at")
    inlines = (PurchaseOrderLineInline,)

    def has_delete_permission(self, request, obj=None):
        if obj and obj.status not in ("DRAFT", "CANCELLED"):
            return False
        return super().has_delete_permission(request, obj)


class ProductReceiptLineInline(admin.TabularInline):
    model = ProductReceiptLine
    extra = 0
    can_delete = False
    readonly_fields = ("purchase_order_line", "product", "warehouse", "location", "quantity", "unit_cost")

    def has_add_permission(self, request, obj=None):
        return False


@admin.register(ProductReceipt)
class ProductReceiptAdmin(ReadOnlyAdmin):
    list_display = ("number", "purchase_order", "company", "receipt_date", "status", "posted_by", "posted_at")
    list_filter = ("company", "status", "receipt_date")
    search_fields = ("number", "purchase_order__number", "purchase_order__vendor__name")
    date_hierarchy = "receipt_date"
    inlines = (ProductReceiptLineInline,)


class VendorInvoiceLineInline(admin.TabularInline):
    model = VendorInvoiceLine
    extra = 0


@admin.register(VendorInvoice)
class VendorInvoiceAdmin(admin.ModelAdmin):
    list_display = ("number", "vendor", "vendor_invoice_number", "company", "invoice_date", "due_date", "status", "total_amount", "paid_amount")
    list_filter = ("company", "status", "invoice_date", "due_date")
    search_fields = ("number", "vendor_invoice_number", "vendor__name", "purchase_order__number")
    date_hierarchy = "invoice_date"
    readonly_fields = ("created_by", "approved_by", "posted_by", "created_at", "submitted_at", "approved_at", "posted_at", "updated_at")
    inlines = (VendorInvoiceLineInline,)

    def get_readonly_fields(self, request, obj=None):
        fields = super().get_readonly_fields(request, obj)
        if obj and obj.status != "DRAFT":
            return fields + ("company", "number", "vendor", "purchase_order", "vendor_invoice_number", "invoice_date", "due_date", "status", "subtotal", "tax_amount", "total_amount", "paid_amount", "match_notes")
        return fields

    def has_delete_permission(self, request, obj=None):
        if obj and obj.status != "DRAFT":
            return False
        return super().has_delete_permission(request, obj)


@admin.register(Payment)
class PaymentAdmin(ReadOnlyAdmin):
    list_display = ("number", "vendor", "invoice", "company", "payment_date", "amount", "method", "reference")
    list_filter = ("company", "method", "payment_date")
    search_fields = ("number", "vendor__name", "reference", "invoice__number")
    date_hierarchy = "payment_date"


# --- Inventory and Warehouse ---


@admin.register(UnitOfMeasure)
class UnitOfMeasureAdmin(admin.ModelAdmin):
    list_display = ("code", "name", "company", "is_active")
    list_filter = ("company", "is_active")
    search_fields = ("code", "name")


@admin.register(ProductCategory)
class ProductCategoryAdmin(admin.ModelAdmin):
    list_display = ("code", "name", "company", "parent", "is_active")
    list_filter = ("company", "is_active")
    search_fields = ("code", "name")


@admin.register(Product)
class ProductAdmin(admin.ModelAdmin):
    list_display = ("code", "name", "company", "product_type", "category", "standard_cost", "sales_price", "is_released", "is_active")
    list_filter = ("company", "product_type", "category", "is_released", "is_active")
    search_fields = ("code", "name", "description")
    readonly_fields = ("created_at", "updated_at")


class WarehouseLocationInline(admin.TabularInline):
    model = WarehouseLocation
    extra = 0
    fields = ("code", "name", "location_type", "is_active")


@admin.register(Warehouse)
class WarehouseAdmin(admin.ModelAdmin):
    list_display = ("code", "name", "company", "allow_negative_stock", "is_active")
    list_filter = ("company", "is_active", "allow_negative_stock")
    search_fields = ("code", "name", "address")
    inlines = (WarehouseLocationInline,)


@admin.register(WarehouseLocation)
class WarehouseLocationAdmin(admin.ModelAdmin):
    list_display = ("code", "name", "warehouse", "location_type", "is_active")
    list_filter = ("warehouse__company", "warehouse", "location_type", "is_active")
    search_fields = ("code", "name")


@admin.register(InventoryTransaction)
class InventoryTransactionAdmin(ReadOnlyAdmin):
    list_display = ("transaction_date", "company", "product", "warehouse", "location", "transaction_type", "quantity_delta", "total_cost", "reference_number")
    list_filter = ("company", "transaction_type", "warehouse", "transaction_date")
    search_fields = ("reference_number", "product__code", "product__name", "notes")
    date_hierarchy = "transaction_date"


@admin.register(InventoryReservation)
class InventoryReservationAdmin(ReadOnlyAdmin):
    list_display = ("product", "warehouse", "company", "quantity", "consumed_quantity", "source_type", "source_number", "status")
    list_filter = ("company", "warehouse", "source_type", "status")
    search_fields = ("source_number", "product__code", "product__name")


@admin.register(StockTransfer)
class StockTransferAdmin(ReadOnlyAdmin):
    list_display = ("number", "product", "company", "from_warehouse", "to_warehouse", "quantity", "transfer_date", "status")
    list_filter = ("company", "status", "from_warehouse", "to_warehouse", "transfer_date")
    search_fields = ("number", "product__code", "product__name")
    date_hierarchy = "transfer_date"


# --- Sales / Order-to-Cash ---


@admin.register(CustomerGroup)
class CustomerGroupAdmin(admin.ModelAdmin):
    list_display = ("code", "name", "company", "payment_terms_days", "is_active")
    list_filter = ("company", "is_active")
    search_fields = ("code", "name")


@admin.register(Customer)
class CustomerAdmin(admin.ModelAdmin):
    list_display = ("customer_code", "name", "company", "customer_group", "currency", "credit_limit", "is_active", "on_hold")
    list_filter = ("company", "customer_group", "is_active", "on_hold")
    search_fields = ("customer_code", "name", "tax_id", "email", "phone")
    readonly_fields = ("created_at",)


class SalesQuotationLineInline(admin.TabularInline):
    model = SalesQuotationLine
    extra = 0


@admin.register(SalesQuotation)
class SalesQuotationAdmin(admin.ModelAdmin):
    list_display = ("number", "customer", "company", "quote_date", "valid_until", "status")
    list_filter = ("company", "status", "quote_date")
    search_fields = ("number", "customer__name")
    readonly_fields = ("created_by", "created_at", "updated_at")
    inlines = (SalesQuotationLineInline,)


class SalesOrderLineInline(admin.TabularInline):
    model = SalesOrderLine
    extra = 0


@admin.register(SalesOrder)
class SalesOrderAdmin(admin.ModelAdmin):
    list_display = ("number", "customer", "company", "warehouse", "order_date", "status", "total_amount")
    list_filter = ("company", "status", "warehouse", "order_date")
    search_fields = ("number", "customer__name")
    date_hierarchy = "order_date"
    readonly_fields = ("created_by", "confirmed_by", "created_at", "confirmed_at", "updated_at")
    inlines = (SalesOrderLineInline,)

    def has_delete_permission(self, request, obj=None):
        if obj and obj.status not in ("DRAFT", "CANCELLED"):
            return False
        return super().has_delete_permission(request, obj)


class PickListLineInline(admin.TabularInline):
    model = PickListLine
    extra = 0


@admin.register(PickList)
class PickListAdmin(admin.ModelAdmin):
    list_display = ("number", "sales_order", "company", "status", "picked_at", "packed_at")
    list_filter = ("company", "status")
    search_fields = ("number", "sales_order__number")
    readonly_fields = ("created_by", "picked_by", "packed_by", "created_at", "picked_at", "packed_at")
    inlines = (PickListLineInline,)


@admin.register(Shipment)
class ShipmentAdmin(admin.ModelAdmin):
    list_display = ("number", "sales_order", "company", "shipment_date", "carrier", "tracking_number", "status")
    list_filter = ("company", "status", "shipment_date")
    search_fields = ("number", "sales_order__number", "carrier", "tracking_number")
    readonly_fields = ("shipped_by", "created_at")
    date_hierarchy = "shipment_date"


class CustomerInvoiceLineInline(admin.TabularInline):
    model = CustomerInvoiceLine
    extra = 0


@admin.register(CustomerInvoice)
class CustomerInvoiceAdmin(admin.ModelAdmin):
    list_display = ("number", "customer", "company", "invoice_date", "due_date", "status", "total_amount", "paid_amount")
    list_filter = ("company", "status", "invoice_date", "due_date")
    search_fields = ("number", "customer__name", "sales_order__number")
    date_hierarchy = "invoice_date"
    readonly_fields = ("created_by", "posted_by", "created_at", "posted_at")
    inlines = (CustomerInvoiceLineInline,)

    def get_readonly_fields(self, request, obj=None):
        fields = super().get_readonly_fields(request, obj)
        if obj and obj.status != "DRAFT":
            return fields + ("company", "number", "customer", "sales_order", "invoice_date", "due_date", "status", "subtotal", "tax_amount", "total_amount", "paid_amount")
        return fields

    def has_delete_permission(self, request, obj=None):
        if obj and obj.status != "DRAFT":
            return False
        return super().has_delete_permission(request, obj)


@admin.register(CustomerPayment)
class CustomerPaymentAdmin(ReadOnlyAdmin):
    list_display = ("number", "customer", "invoice", "company", "payment_date", "amount", "method", "reference")
    list_filter = ("company", "method", "payment_date")
    search_fields = ("number", "customer__name", "reference", "invoice__number")
    date_hierarchy = "payment_date"


# --- Manufacturing ---


class BOMLineInline(admin.TabularInline):
    model = BOMLine
    extra = 0


@admin.register(BOM)
class BOMAdmin(admin.ModelAdmin):
    list_display = ("product", "version", "name", "company", "base_quantity", "is_active")
    list_filter = ("company", "is_active")
    search_fields = ("name", "version", "product__code", "product__name")
    readonly_fields = ("created_by", "created_at", "updated_at")
    inlines = (BOMLineInline,)


@admin.register(BOMLine)
class BOMLineAdmin(admin.ModelAdmin):
    list_display = ("bom", "line_number", "component", "quantity", "scrap_percent")
    search_fields = ("bom__product__code", "component__code", "component__name")


class RouteOperationInline(admin.TabularInline):
    model = RouteOperation
    extra = 0
    fields = ("sequence", "code", "name", "work_center", "setup_time_minutes", "run_time_per_unit_minutes")


@admin.register(Route)
class RouteAdmin(admin.ModelAdmin):
    list_display = ("name", "product", "company", "is_active")
    list_filter = ("company", "is_active")
    search_fields = ("name", "product__code", "product__name")
    readonly_fields = ("created_at",)
    inlines = (RouteOperationInline,)


@admin.register(RouteOperation)
class RouteOperationAdmin(admin.ModelAdmin):
    list_display = ("route", "sequence", "code", "name", "work_center", "run_time_per_unit_minutes")
    search_fields = ("route__name", "code", "name", "work_center")


class ProductionOrderMaterialInline(admin.TabularInline):
    model = ProductionOrderMaterial
    extra = 0


@admin.register(ProductionOrder)
class ProductionOrderAdmin(admin.ModelAdmin):
    list_display = ("number", "product", "company", "warehouse", "quantity", "reported_quantity", "status", "total_cost")
    list_filter = ("company", "status", "warehouse")
    search_fields = ("number", "product__code", "product__name")
    readonly_fields = ("created_by", "released_by", "created_at", "released_at", "updated_at")
    inlines = (ProductionOrderMaterialInline,)

    def has_delete_permission(self, request, obj=None):
        if obj and obj.status not in ("DRAFT", "CANCELLED"):
            return False
        return super().has_delete_permission(request, obj)


@admin.register(ProductionOrderMaterial)
class ProductionOrderMaterialAdmin(admin.ModelAdmin):
    list_display = ("production_order", "product", "required_quantity", "consumed_quantity", "unit_cost")
    search_fields = ("production_order__number", "product__code", "product__name")


# --- Workflow and approvals ---


class WorkflowLevelInline(admin.TabularInline):
    model = WorkflowLevel
    extra = 0
    fields = ("level_number", "name", "role", "specific_user")


@admin.register(Workflow)
class WorkflowAdmin(admin.ModelAdmin):
    list_display = ("name", "company", "transaction_type", "is_active")
    list_filter = ("company", "transaction_type", "is_active")
    search_fields = ("name", "description")
    readonly_fields = ("created_at", "updated_at")
    inlines = (WorkflowLevelInline,)


@admin.register(WorkflowLevel)
class WorkflowLevelAdmin(admin.ModelAdmin):
    list_display = ("workflow", "level_number", "name", "role", "specific_user")
    list_filter = ("workflow__company", "role")
    search_fields = ("workflow__name", "name")


@admin.register(WorkflowApproval)
class WorkflowApprovalAdmin(ReadOnlyAdmin):
    list_display = ("object_number", "transaction_type", "company", "cycle", "level_number", "level_name", "status", "assigned_role", "assigned_to", "acted_by", "acted_at")
    list_filter = ("company", "transaction_type", "status", "assigned_role", "cycle")
    search_fields = ("object_number", "level_name", "requested_by__username", "assigned_to__username")
    date_hierarchy = "created_at"


# --- Procurement line models ---


@admin.register(PurchaseRequisitionLine)
class PurchaseRequisitionLineAdmin(admin.ModelAdmin):
    list_display = ("requisition", "line_number", "product", "quantity", "estimated_unit_price")
    search_fields = ("requisition__number", "product__code", "product__name", "description")


@admin.register(PurchaseOrderLine)
class PurchaseOrderLineAdmin(admin.ModelAdmin):
    list_display = ("purchase_order", "line_number", "product", "quantity", "received_quantity", "invoiced_quantity", "unit_price", "warehouse")
    search_fields = ("purchase_order__number", "product__code", "product__name", "description")


@admin.register(ProductReceiptLine)
class ProductReceiptLineAdmin(ReadOnlyAdmin):
    list_display = ("receipt", "product", "warehouse", "location", "quantity", "unit_cost")
    search_fields = ("receipt__number", "product__code", "product__name")


@admin.register(VendorInvoiceLine)
class VendorInvoiceLineAdmin(admin.ModelAdmin):
    list_display = ("invoice", "product", "quantity", "unit_price", "tax_rate")
    search_fields = ("invoice__number", "product__code", "product__name", "description")


@admin.register(VendorQuotationLine)
class VendorQuotationLineAdmin(admin.ModelAdmin):
    list_display = ("quotation", "product", "quantity", "unit_price")
    search_fields = ("quotation__quote_number", "product__code", "product__name", "description")


# --- Sales line models ---


@admin.register(SalesQuotationLine)
class SalesQuotationLineAdmin(admin.ModelAdmin):
    list_display = ("quotation", "line_number", "product", "quantity", "unit_price", "tax_rate")
    search_fields = ("quotation__number", "product__code", "product__name", "description")


@admin.register(SalesOrderLine)
class SalesOrderLineAdmin(admin.ModelAdmin):
    list_display = ("sales_order", "line_number", "product", "quantity", "unit_price", "tax_rate")
    search_fields = ("sales_order__number", "product__code", "product__name", "description")


@admin.register(PickListLine)
class PickListLineAdmin(admin.ModelAdmin):
    list_display = ("pick_list", "product", "location", "quantity", "picked_quantity")
    search_fields = ("pick_list__number", "product__code", "product__name")


@admin.register(CustomerInvoiceLine)
class CustomerInvoiceLineAdmin(admin.ModelAdmin):
    list_display = ("invoice", "product", "quantity", "unit_price", "tax_rate")
    search_fields = ("invoice__number", "product__code", "product__name", "description")
