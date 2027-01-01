from datetime import date, timedelta
from decimal import Decimal

from django.core.paginator import Paginator
from django.db.models import Sum
from django.shortcuts import render
from django.utils import timezone

from erp.models import CustomerInvoice, Customer, Vendor, VendorInvoice, Warehouse
from erp.services.analytics import build_dashboard
from erp.services.inventory import valuation_by_warehouse
from erp.views.common import require_perm
from erp.views.core import default_period, parse_date, filter_choices

READ = ("reports.view", "finance.view")


def _filters(request):
    company = request.company
    start_default, end_default = default_period(company)
    start = parse_date(request.GET.get("start"), start_default) or start_default
    end = parse_date(request.GET.get("end"), end_default) or end_default
    warehouse = Warehouse.objects.filter(pk=request.GET.get("warehouse") or 0, company=company).first()
    vendor = Vendor.objects.filter(pk=request.GET.get("vendor") or 0, company=company).first()
    customer = Customer.objects.filter(pk=request.GET.get("customer") or 0, company=company).first()
    return {"start": start, "end": end, "warehouse": warehouse, "vendor": vendor, "customer": customer}


@require_perm(*READ)
def report_index(request):
    company = request.company
    filters = _filters(request)
    dashboard = build_dashboard(company, filters["start"], filters["end"], warehouse=filters["warehouse"], vendor=filters["vendor"], customer=filters["customer"])
    context = {"dashboard": dashboard, "filters": filters, "choices": filter_choices(company), "chart_data": {
        "monthly": {"labels": dashboard["month_labels"], "revenue": dashboard["revenue_series"], "expense": dashboard["expense_series"]},
        "compare": {"labels": dashboard["compare_labels"], "purchase": dashboard["purchase_series"], "sales": dashboard["sales_series"]},
        "production": {"labels": dashboard["production_labels"], "values": dashboard["production_series"]},
    }}
    return render(request, "reports/index.html", context)


@require_perm(*READ)
def receivables(request):
    company = request.company
    today = timezone.localdate()
    qs = CustomerInvoice.objects.filter(company=company, status__in=[CustomerInvoice.Status.POSTED, CustomerInvoice.Status.PARTIALLY_PAID]).select_related("customer").order_by("due_date")
    query = (request.GET.get("q") or "").strip()
    if query:
        qs = qs.filter(customer__name__icontains=query)
    rows = []
    for inv in qs:
        if inv.outstanding_amount <= 0:
            continue
        overdue = max((today - inv.due_date).days, 0)
        bucket = "Current" if overdue == 0 else ("1-30 days" if overdue <= 30 else ("31-60 days" if overdue <= 60 else ("61-90 days" if overdue <= 90 else "90+ days")))
        rows.append({"invoice": inv, "customer": inv.customer, "overdue_days": overdue, "bucket": bucket})
    totals = {b: sum((r["invoice"].outstanding_amount for r in rows if r["bucket"] == b), Decimal("0")) for b in ["Current", "1-30 days", "31-60 days", "61-90 days", "90+ days"]}
    return render(request, "reports/receivables.html", {"page_obj": Paginator(rows, 30).get_page(request.GET.get("page")), "totals": totals, "query": query, "total": sum(totals.values(), Decimal("0"))})


@require_perm(*READ)
def payables(request):
    company = request.company
    today = timezone.localdate()
    qs = VendorInvoice.objects.filter(company=company, status=VendorInvoice.Status.POSTED).select_related("vendor").order_by("due_date")
    query = (request.GET.get("q") or "").strip()
    if query:
        qs = qs.filter(vendor__name__icontains=query)
    rows = []
    for inv in qs:
        paid = inv.payments.aggregate(total=Sum("amount"))["total"] or Decimal("0")
        outstanding = max(inv.total_amount - paid, Decimal("0"))
        if outstanding <= 0:
            continue
        overdue = max((today - inv.due_date).days, 0)
        bucket = "Current" if overdue == 0 else ("1-30 days" if overdue <= 30 else ("31-60 days" if overdue <= 60 else ("61-90 days" if overdue <= 90 else "90+ days")))
        rows.append({"invoice": inv, "vendor": inv.vendor, "outstanding": outstanding, "overdue_days": overdue, "bucket": bucket})
    totals = {b: sum((r["outstanding"] for r in rows if r["bucket"] == b), Decimal("0")) for b in ["Current", "1-30 days", "31-60 days", "61-90 days", "90+ days"]}
    return render(request, "reports/payables.html", {"page_obj": Paginator(rows, 30).get_page(request.GET.get("page")), "totals": totals, "query": query, "total": sum(totals.values(), Decimal("0"))})


@require_perm(*READ)
def stock_valuation(request):
    company = request.company
    warehouse = Warehouse.objects.filter(pk=request.GET.get("warehouse") or 0, company=company).first()
    rows = valuation_by_warehouse(company, warehouse=warehouse)
    return render(request, "reports/stock_valuation.html", {"rows": rows, "total": sum((r["value"] for r in rows), Decimal("0")), "warehouse": warehouse, "warehouses": Warehouse.objects.filter(company=company).order_by("code")})


@require_perm(*READ)
def purchase_sales(request):
    company = request.company
    filters = _filters(request)
    dashboard = build_dashboard(company, filters["start"], filters["end"], warehouse=filters["warehouse"], vendor=filters["vendor"], customer=filters["customer"])
    context = {"dashboard": dashboard, "filters": filters, "choices": filter_choices(company), "chart_data": {
        "compare": {"labels": dashboard["compare_labels"], "purchase": dashboard["purchase_series"], "sales": dashboard["sales_series"]},
    }}
    return render(request, "reports/purchase_sales.html", context)
