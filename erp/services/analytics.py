from collections import OrderedDict
from decimal import Decimal

from django.db.models import Count, F, Sum
from django.db.models.functions import TruncMonth

from erp.models import (
    CustomerInvoice, InventoryTransaction, ProductionOrder, PurchaseOrder, PurchaseOrderLine, VendorInvoice, Warehouse,
    WorkflowApproval,
)
from erp.services.finance import monthly_activity
from erp.services.inventory import total_inventory_value

ZERO = Decimal("0.00")
SALES_STATUSES = [CustomerInvoice.Status.POSTED, CustomerInvoice.Status.PARTIALLY_PAID, CustomerInvoice.Status.PAID]
OPEN_INVOICE_STATUSES = [CustomerInvoice.Status.POSTED, CustomerInvoice.Status.PARTIALLY_PAID]


def _month_key(value):
    return value.strftime("%Y-%m") if value else None


def build_dashboard(company, start, end, *, warehouse=None, vendor=None, customer=None):
    po_qs = PurchaseOrder.objects.filter(company=company, order_date__gte=start, order_date__lte=end).exclude(status=PurchaseOrder.Status.CANCELLED)
    if vendor:
        po_qs = po_qs.filter(vendor=vendor)
    if warehouse:
        po_qs = po_qs.filter(pk__in=PurchaseOrderLine.objects.filter(warehouse=warehouse, purchase_order__company=company).values("purchase_order_id"))
    po_count = po_qs.count()
    po_total = po_qs.aggregate(total=Sum("total_amount"))["total"] or ZERO

    invoice_qs = CustomerInvoice.objects.filter(company=company, invoice_date__gte=start, invoice_date__lte=end, status__in=SALES_STATUSES)
    if customer:
        invoice_qs = invoice_qs.filter(customer=customer)
    if warehouse:
        invoice_qs = invoice_qs.filter(sales_order__warehouse=warehouse)
    revenue = invoice_qs.aggregate(total=Sum("subtotal"))["total"] or ZERO

    outstanding_customer = CustomerInvoice.objects.filter(company=company, status__in=OPEN_INVOICE_STATUSES)
    if customer:
        outstanding_customer = outstanding_customer.filter(customer=customer)
    if warehouse:
        outstanding_customer = outstanding_customer.filter(sales_order__warehouse=warehouse)
    customer_outstanding = outstanding_customer.aggregate(total=Sum(F("total_amount") - F("paid_amount")))["total"] or ZERO

    outstanding_vendor = VendorInvoice.objects.filter(company=company, status__in=[VendorInvoice.Status.POSTED, VendorInvoice.Status.PARTIALLY_PAID])
    if vendor:
        outstanding_vendor = outstanding_vendor.filter(vendor=vendor)
    if warehouse:
        outstanding_vendor = outstanding_vendor.filter(pk__in=VendorInvoice.objects.filter(company=company, purchase_order__lines__warehouse=warehouse).values("pk"))
    vendor_outstanding = sum((inv.outstanding_amount for inv in outstanding_vendor), ZERO)

    pending_approvals = WorkflowApproval.objects.filter(company=company, status=WorkflowApproval.Status.PENDING).count()
    inventory_value = total_inventory_value(company, warehouse=warehouse)

    stock = InventoryTransaction.objects.filter(company=company, product__reorder_point__gt=0)
    if warehouse:
        stock = stock.filter(warehouse=warehouse)
    low_stock = list(
        stock.values("product__code", "product__name", "product__reorder_point")
        .annotate(on_hand=Sum("quantity_delta")).filter(on_hand__lte=F("product__reorder_point")).order_by("product__code")
    )

    activity = monthly_activity(company, start, end)
    month_labels, revenue_series, expense_series = [], [], []
    for key, values in activity.items():
        month_labels.append(key)
        revenue_series.append(float(values["revenue"]))
        expense_series.append(float(values["expense"]))

    po_by_month = {_month_key(row["month"]): row["total"] or ZERO for row in po_qs.annotate(month=TruncMonth("order_date")).values("month").annotate(total=Sum("total_amount"))}
    inv_by_month = {_month_key(row["month"]): row["total"] or ZERO for row in invoice_qs.annotate(month=TruncMonth("invoice_date")).values("month").annotate(total=Sum("subtotal"))}
    months = sorted(set(po_by_month) | set(inv_by_month))
    purchase_series = [float(po_by_month.get(m, ZERO)) for m in months]
    sales_series = [float(inv_by_month.get(m, ZERO)) for m in months]

    production_qs = ProductionOrder.objects.filter(company=company, planned_start__gte=start, planned_start__lte=end)
    production = OrderedDict((choice[0], 0) for choice in ProductionOrder.Status.choices)
    for row in production_qs.values("status").annotate(count=Count("id")):
        production[row["status"]] = row["count"]

    return {
        "start": start, "end": end, "warehouse": warehouse, "vendor": vendor, "customer": customer,
        "po_count": po_count, "po_total": po_total, "pending_approvals": pending_approvals,
        "inventory_value": inventory_value, "low_stock": low_stock, "low_stock_count": len(low_stock),
        "revenue": revenue, "customer_outstanding": customer_outstanding, "vendor_outstanding": vendor_outstanding,
        "month_labels": month_labels, "revenue_series": revenue_series, "expense_series": expense_series,
        "compare_labels": months, "purchase_series": purchase_series, "sales_series": sales_series,
        "production_labels": list(production.keys()), "production_series": list(production.values()),
        "warehouses": Warehouse.objects.filter(company=company, is_active=True).order_by("code"),
    }
