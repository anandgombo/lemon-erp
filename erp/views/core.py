import time
from datetime import date, timedelta

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.views import LoginView
from django.core.paginator import Paginator
from django.http import JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST

from erp.models import (
    AuditLog, Company, Customer, CustomerInvoice, FiscalYear, InventoryTransaction, Journal, Product, PurchaseOrder,
    SalesOrder, Vendor, VendorInvoice, Warehouse,
)
from erp.services.analytics import build_dashboard
from erp.views.common import require_perm

FAILED_LOGIN_LIMIT = 5
FAILED_LOGIN_WINDOW = 300


def health(request):
    """Lightweight liveness probe for load balancers and uptime checks."""
    return JsonResponse({"status": "ok", "service": "lemon-erp"})


def parse_date(value, fallback=None):
    try:
        return date.fromisoformat(value)
    except (TypeError, ValueError):
        return fallback


def default_period(company):
    today = date.today()
    fiscal_year = FiscalYear.objects.filter(company=company).order_by("-start_date").first()
    start = fiscal_year.start_date if fiscal_year and fiscal_year.start_date <= today else today.replace(month=1, day=1)
    return start, today


def filter_choices(company):
    return {
        "warehouses": Warehouse.objects.filter(company=company, is_active=True).order_by("code"),
        "vendors": Vendor.objects.filter(company=company).order_by("name"),
        "customers": Customer.objects.filter(company=company).order_by("name"),
    }


class ERPLoginView(LoginView):
    template_name = "registration/login.html"
    redirect_authenticated_user = True

    def _key(self):
        return f"login_failures_{self.request.POST.get('username', '').strip().lower()}"

    def post(self, request, *args, **kwargs):
        key = self._key()
        failures = request.session.get(key, [])
        now = time.time()
        failures = [stamp for stamp in failures if now - stamp < FAILED_LOGIN_WINDOW]
        if len(failures) >= FAILED_LOGIN_LIMIT:
            messages.error(request, "Too many failed sign-in attempts. Please wait a few minutes and try again.")
            return render(request, self.template_name, {"form": self.get_form(), "locked": True})
        response = super().post(request, *args, **kwargs)
        if self.request.user.is_authenticated:
            request.session.pop(key, None)
        else:
            failures.append(now)
            request.session[key] = failures
            if len(failures) >= FAILED_LOGIN_LIMIT:
                messages.warning(request, "Your account is temporarily locked after repeated failed sign-in attempts.")
        return response


@login_required
def company_select(request):
    if request.method == "POST":
        company_id = request.POST.get("company_id")
        if company_id and request.user.can_access_company(company_id) and Company.objects.filter(pk=company_id, is_active=True).exists():
            request.session["company_id"] = int(company_id)
            request.user.current_company_id = int(company_id)
            request.user.save(update_fields=["current_company"])
            next_url = request.POST.get("next") or request.GET.get("next")
            if next_url and url_has_allowed_host_and_scheme(next_url, allowed_hosts={request.get_host()}):
                return redirect(next_url)
            return redirect("dashboard")
        messages.error(request, "You do not have access to that legal entity.")
    return render(request, "core/company_select.html", {"companies": request.user.accessible_companies()})


@login_required
@require_POST
def company_switch(request):
    company_id = request.POST.get("company_id")
    if company_id and request.user.can_access_company(company_id) and Company.objects.filter(pk=company_id, is_active=True).exists():
        request.session["company_id"] = int(company_id)
        request.user.current_company_id = int(company_id)
        request.user.save(update_fields=["current_company"])
    else:
        messages.error(request, "You do not have access to that legal entity.")
    next_url = request.POST.get("next")
    if next_url and url_has_allowed_host_and_scheme(next_url, allowed_hosts={request.get_host()}):
        return redirect(next_url)
    return redirect("dashboard")


@login_required
@require_POST
def toggle_theme(request):
    request.user.theme = "light" if request.user.theme == "dark" else "dark"
    request.user.save(update_fields=["theme"])
    referer = request.META.get("HTTP_REFERER")
    if referer and url_has_allowed_host_and_scheme(referer, allowed_hosts={request.get_host()}):
        return redirect(referer)
    return redirect("dashboard")


@require_perm(("reports.view", "finance.view"))
def dashboard(request):
    company = request.company
    default_start, default_end = default_period(company)
    start = parse_date(request.GET.get("start"), default_start)
    end = parse_date(request.GET.get("end"), default_end)
    if start > end:
        start, end = end, start
    warehouse = Warehouse.objects.filter(pk=request.GET.get("warehouse") or 0, company=company).first()
    vendor = Vendor.objects.filter(pk=request.GET.get("vendor") or 0, company=company).first()
    customer = Customer.objects.filter(pk=request.GET.get("customer") or 0, company=company).first()
    data = build_dashboard(company, start, end, warehouse=warehouse, vendor=vendor, customer=customer)
    data.update({"GET": request.GET, **filter_choices(company)})
    return render(request, "core/dashboard.html", data)


@require_perm(("reports.view", "finance.view"))
def search(request):
    company = request.company
    query = (request.GET.get("q") or "").strip()
    results = {}
    if len(query) >= 2:
        like = query
        results = {
            "Products": Product.objects.filter(company=company).filter(_q(like, ["code", "name", "description"]))[:10],
            "Vendors": Vendor.objects.filter(company=company).filter(_q(like, ["vendor_code", "name", "email"]))[:10],
            "Customers": Customer.objects.filter(company=company).filter(_q(like, ["customer_code", "name", "email"]))[:10],
            "Purchase orders": PurchaseOrder.objects.filter(company=company).filter(_q(like, ["number", "vendor__name", "notes"]))[:10],
            "Sales orders": SalesOrder.objects.filter(company=company).filter(_q(like, ["number", "customer__name", "notes"]))[:10],
            "Vendor invoices": VendorInvoice.objects.filter(company=company).filter(_q(like, ["number", "vendor_invoice_number", "vendor__name"]))[:10],
            "Customer invoices": CustomerInvoice.objects.filter(company=company).filter(_q(like, ["number", "customer__name"]))[:10],
            "Journals": Journal.objects.filter(company=company).filter(_q(like, ["number", "name", "reference"]))[:10],
        }
        results = {name: list(rows) for name, rows in results.items() if rows}
    return render(request, "core/search.html", {"query": query, "results": results})


def _q(value, fields):
    from django.db.models import Q
    condition = Q()
    for field in fields:
        condition |= Q(**{f"{field}__icontains": value})
    return condition


@require_perm("core.audit")
def audit_log(request):
    company = request.company
    qs = AuditLog.objects.filter(company=company).select_related("user").order_by("-created_at")
    action = request.GET.get("action", "")
    entity = request.GET.get("entity", "")
    query = (request.GET.get("q") or "").strip()
    if action:
        qs = qs.filter(action=action)
    if entity:
        qs = qs.filter(entity_type=entity)
    if query:
        qs = qs.filter(_q(query, ["description", "entity_id", "user__username"]))
    page = Paginator(qs, 30).get_page(request.GET.get("page"))
    actions = AuditLog.objects.filter(company=company).values_list("action", flat=True).distinct().order_by("action")
    entities = AuditLog.objects.filter(company=company).values_list("entity_type", flat=True).distinct().order_by("entity_type")
    return render(request, "core/audit_log.html", {"page_obj": page, "actions": actions, "entities": entities, "action": action, "entity": entity, "query": query})
