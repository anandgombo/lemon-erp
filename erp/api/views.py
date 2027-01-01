"""REST API for Lemon ERP.

All business collections are read-only and scoped to the caller's active legal entity.
Write operations stay in the ERP services so that posting, matching, approval and stock
rules cannot be bypassed through the API.
"""
from datetime import date

from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import permissions, serializers, viewsets
from rest_framework.decorators import api_view, permission_classes
from rest_framework.response import Response

from erp.models import (
    BOM, Customer, CustomerInvoice, InventoryReservation, InventoryTransaction, Journal,
    Product, ProductionOrder, ProductReceipt, PurchaseOrder, PurchaseRequisition, SalesOrder,
    Vendor, VendorInvoice, Warehouse,
)
from erp.services.analytics import build_dashboard


class ModulePermission(permissions.BasePermission):
    message = "You do not have permission to view this module."

    def has_permission(self, request, view):
        user = request.user
        if not user or not user.is_authenticated:
            return False
        module = getattr(view, "module", "")
        required = getattr(view, "module_perms", (f"{module}.view", f"{module}.manage"))
        return any(user.has_erp_perm(code) for code in required)


class CompanyScopedViewSet(viewsets.ReadOnlyModelViewSet):
    module = ""
    permission_classes = [permissions.IsAuthenticated, ModulePermission]

    def get_company(self):
        return getattr(self.request, "company", None)

    def get_queryset(self):
        queryset = super().get_queryset()
        company = self.get_company()
        if company is None:
            return queryset.none()
        return queryset.filter(company=company)


class ProductSerializer(serializers.ModelSerializer):
    class Meta:
        model = Product
        fields = "__all__"


class VendorSerializer(serializers.ModelSerializer):
    class Meta:
        model = Vendor
        fields = "__all__"


class CustomerSerializer(serializers.ModelSerializer):
    class Meta:
        model = Customer
        fields = "__all__"


class WarehouseSerializer(serializers.ModelSerializer):
    class Meta:
        model = Warehouse
        fields = "__all__"


class InventoryTransactionSerializer(serializers.ModelSerializer):
    class Meta:
        model = InventoryTransaction
        fields = "__all__"


class InventoryReservationSerializer(serializers.ModelSerializer):
    class Meta:
        model = InventoryReservation
        fields = "__all__"


class PurchaseRequisitionSerializer(serializers.ModelSerializer):
    class Meta:
        model = PurchaseRequisition
        fields = "__all__"


class PurchaseOrderSerializer(serializers.ModelSerializer):
    class Meta:
        model = PurchaseOrder
        fields = "__all__"


class ProductReceiptSerializer(serializers.ModelSerializer):
    class Meta:
        model = ProductReceipt
        fields = "__all__"


class VendorInvoiceSerializer(serializers.ModelSerializer):
    class Meta:
        model = VendorInvoice
        fields = "__all__"


class SalesOrderSerializer(serializers.ModelSerializer):
    class Meta:
        model = SalesOrder
        fields = "__all__"


class CustomerInvoiceSerializer(serializers.ModelSerializer):
    outstanding_amount = serializers.DecimalField(max_digits=18, decimal_places=2, read_only=True)

    class Meta:
        model = CustomerInvoice
        fields = "__all__"


class JournalSerializer(serializers.ModelSerializer):
    class Meta:
        model = Journal
        fields = "__all__"


class BOMSerializer(serializers.ModelSerializer):
    class Meta:
        model = BOM
        fields = "__all__"


class ProductionOrderSerializer(serializers.ModelSerializer):
    class Meta:
        model = ProductionOrder
        fields = "__all__"


class ProductViewSet(CompanyScopedViewSet):
    module = "inventory"
    queryset = Product.objects.select_related("category", "uom").order_by("code")
    serializer_class = ProductSerializer
    filterset_fields = ["is_released", "is_active", "product_type", "category"]
    search_fields = ["code", "name", "description"]
    ordering_fields = ["code", "name", "standard_cost", "sales_price"]


class VendorViewSet(CompanyScopedViewSet):
    module = "procurement"
    queryset = Vendor.objects.order_by("name")
    serializer_class = VendorSerializer
    filterset_fields = ["is_active", "on_hold", "vendor_group"]
    search_fields = ["vendor_code", "name", "email"]
    ordering_fields = ["name", "vendor_code", "created_at"]


class CustomerViewSet(CompanyScopedViewSet):
    module = "sales"
    queryset = Customer.objects.order_by("name")
    serializer_class = CustomerSerializer
    filterset_fields = ["is_active", "on_hold", "customer_group"]
    search_fields = ["customer_code", "name", "email"]
    ordering_fields = ["name", "customer_code", "created_at"]


class WarehouseViewSet(CompanyScopedViewSet):
    module = "inventory"
    queryset = Warehouse.objects.order_by("code")
    serializer_class = WarehouseSerializer
    filterset_fields = ["is_active", "allow_negative_stock"]
    search_fields = ["code", "name"]
    ordering_fields = ["code", "name"]


class InventoryTransactionViewSet(CompanyScopedViewSet):
    """Stock movements. Use ?product=&warehouse=&transaction_type= to filter."""
    module = "inventory"
    queryset = InventoryTransaction.objects.select_related("product", "warehouse", "location").order_by("-transaction_date", "-id")
    serializer_class = InventoryTransactionSerializer
    filterset_fields = ["product", "warehouse", "location", "transaction_type", "reference_type", "reference_number"]
    search_fields = ["reference_number", "notes", "product__code", "product__name"]
    ordering_fields = ["transaction_date", "created_at", "quantity_delta", "total_cost"]


class InventoryReservationViewSet(CompanyScopedViewSet):
    module = "inventory"
    queryset = InventoryReservation.objects.select_related("product", "warehouse").order_by("-created_at")
    serializer_class = InventoryReservationSerializer
    filterset_fields = ["product", "warehouse", "status", "source_type"]
    search_fields = ["source_number", "product__code", "product__name"]
    ordering_fields = ["created_at", "quantity", "status"]


class PurchaseRequisitionViewSet(CompanyScopedViewSet):
    module = "procurement"
    queryset = PurchaseRequisition.objects.select_related("requested_by").order_by("-created_at")
    serializer_class = PurchaseRequisitionSerializer
    filterset_fields = ["status", "department"]
    search_fields = ["number", "title", "department"]
    ordering_fields = ["created_at", "required_date", "number"]


class PurchaseOrderViewSet(CompanyScopedViewSet):
    module = "procurement"
    queryset = PurchaseOrder.objects.select_related("vendor").order_by("-created_at")
    serializer_class = PurchaseOrderSerializer
    filterset_fields = ["status", "vendor", "currency"]
    search_fields = ["number", "vendor__name", "vendor__vendor_code"]
    ordering_fields = ["order_date", "expected_date", "total_amount", "created_at"]


class ProductReceiptViewSet(CompanyScopedViewSet):
    module = "procurement"
    queryset = ProductReceipt.objects.select_related("purchase_order").order_by("-receipt_date", "-id")
    serializer_class = ProductReceiptSerializer
    filterset_fields = ["status", "purchase_order"]
    search_fields = ["number", "purchase_order__number"]
    ordering_fields = ["receipt_date", "created_at", "number"]


class VendorInvoiceViewSet(CompanyScopedViewSet):
    module = "procurement"
    queryset = VendorInvoice.objects.select_related("vendor", "purchase_order").order_by("-created_at")
    serializer_class = VendorInvoiceSerializer
    filterset_fields = ["status", "vendor", "purchase_order"]
    search_fields = ["number", "vendor_invoice_number", "vendor__name"]
    ordering_fields = ["invoice_date", "due_date", "total_amount", "created_at"]


class SalesOrderViewSet(CompanyScopedViewSet):
    module = "sales"
    queryset = SalesOrder.objects.select_related("customer", "warehouse").order_by("-created_at")
    serializer_class = SalesOrderSerializer
    filterset_fields = ["status", "customer", "warehouse"]
    search_fields = ["number", "customer__name", "customer__customer_code"]
    ordering_fields = ["order_date", "requested_date", "total_amount", "created_at"]


class CustomerInvoiceViewSet(CompanyScopedViewSet):
    module = "sales"
    queryset = CustomerInvoice.objects.select_related("customer", "sales_order").order_by("-created_at")
    serializer_class = CustomerInvoiceSerializer
    filterset_fields = ["status", "customer", "sales_order"]
    search_fields = ["number", "customer__name"]
    ordering_fields = ["invoice_date", "due_date", "total_amount", "paid_amount", "created_at"]


class JournalViewSet(CompanyScopedViewSet):
    """General ledger journals, including posted and reversed entries."""
    module = "finance"
    module_perms = ("finance.view", "finance.manage")
    queryset = Journal.objects.order_by("-date", "-id")
    serializer_class = JournalSerializer
    filterset_fields = ["status", "journal_type", "date"]
    search_fields = ["number", "name", "reference", "description"]
    ordering_fields = ["date", "number", "created_at", "posted_at"]


class BOMViewSet(CompanyScopedViewSet):
    module = "manufacturing"
    queryset = BOM.objects.select_related("product").order_by("product__code", "version")
    serializer_class = BOMSerializer
    filterset_fields = ["product", "is_active", "version"]
    search_fields = ["name", "version", "product__code", "product__name"]
    ordering_fields = ["name", "version", "created_at"]


class ProductionOrderViewSet(CompanyScopedViewSet):
    module = "manufacturing"
    queryset = ProductionOrder.objects.select_related("product", "bom", "warehouse").order_by("-created_at")
    serializer_class = ProductionOrderSerializer
    filterset_fields = ["status", "product", "warehouse"]
    search_fields = ["number", "product__code", "product__name"]
    ordering_fields = ["planned_start", "planned_end", "created_at", "total_cost"]


def _parse_date(value, fallback):
    try:
        return date.fromisoformat(value) if value else fallback
    except (TypeError, ValueError):
        return fallback


@extend_schema(
    methods=["GET"],
    parameters=[
        OpenApiParameter("start", str, description="Start date (YYYY-MM-DD)"),
        OpenApiParameter("end", str, description="End date (YYYY-MM-DD)"),
        OpenApiParameter("warehouse", int, description="Warehouse ID"),
        OpenApiParameter("vendor", int, description="Vendor ID"),
        OpenApiParameter("customer", int, description="Customer ID"),
    ],
    responses={200: dict},
)
@api_view(["GET"])
@permission_classes([permissions.IsAuthenticated])
def reports_summary(request):
    """Dashboard totals: purchase orders, inventory value, revenue and outstanding balances."""
    user = request.user
    if not (user.has_erp_perm("reports.view") or user.has_erp_perm("finance.view")):
        return Response({"detail": "You do not have permission to view reports."}, status=403)
    company = getattr(request, "company", None)
    if company is None:
        return Response({"detail": "No company is available for this user."}, status=403)
    today = date.today()
    start = _parse_date(request.query_params.get("start"), today.replace(month=1, day=1))
    end = _parse_date(request.query_params.get("end"), today)
    warehouse = Warehouse.objects.filter(pk=request.query_params.get("warehouse") or 0, company=company).first()
    vendor = Vendor.objects.filter(pk=request.query_params.get("vendor") or 0, company=company).first()
    customer = Customer.objects.filter(pk=request.query_params.get("customer") or 0, company=company).first()
    data = build_dashboard(company, start, end, warehouse=warehouse, vendor=vendor, customer=customer)

    def plain(value):
        if value is None or isinstance(value, (str, int, float, bool)):
            return value
        if isinstance(value, dict):
            return {str(k): plain(v) for k, v in value.items()}
        if isinstance(value, (list, tuple)):
            return [plain(v) for v in value]
        return str(value)

    return Response(plain(data))
