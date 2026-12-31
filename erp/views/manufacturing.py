from django.contrib import messages
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render

from erp.forms import BOMForm, BOMLineFormSet, ProductionOrderForm, ProductionReportForm
from erp.models import BOM, ProductionOrder, Route
from erp.services.manufacturing import (
    cancel_production_order, create_bom, create_production_order, release_production_order, report_production,
    start_production_order,
)
from erp.views.common import require_perm, view_error

READ = ("manufacturing.view", "manufacturing.manage")
MANAGE = "manufacturing.manage"


def _page(request, qs, size=25):
    return Paginator(qs, size).get_page(request.GET.get("page"))


@require_perm(*READ)
def bom_list(request):
    qs = BOM.objects.filter(company=request.company).select_related("product").order_by("product__code", "-version")
    query = (request.GET.get("q") or "").strip()
    if query:
        qs = qs.filter(Q(product__code__icontains=query) | Q(product__name__icontains=query) | Q(name__icontains=query))
    return render(request, "manufacturing/boms.html", {"page_obj": _page(request, qs), "query": query})


@require_perm(MANAGE)
def bom_form(request):
    company = request.company
    form = BOMForm(request.POST or None, company=company)
    formset = BOMLineFormSet(request.POST or None, prefix="lines", form_kwargs={"company": company})
    if request.method == "POST" and form.is_valid() and formset.is_valid():
        try:
            lines = []
            for f in formset.forms:
                data = getattr(f, "cleaned_data", None)
                if data and not data.get("DELETE"):
                    lines.append({"component": data["component"], "quantity": data["quantity"], "scrap_percent": data.get("scrap_percent")})
            data = form.cleaned_data
            bom = create_bom(company, data["product"], data["name"], data["version"], data["base_quantity"], lines, request.user, notes=data.get("notes") or "", is_active=data.get("is_active", True))
            messages.success(request, f"Bill of materials {bom.name} version {bom.version} created with {len(lines)} component line(s).")
            return redirect("manufacturing_bom_detail", pk=bom.pk)
        except ValidationError as exc:
            view_error(request, exc)
    return render(request, "manufacturing/bom_form.html", {"form": form, "formset": formset})


@require_perm(*READ)
def bom_detail(request, pk):
    bom = get_object_or_404(BOM.objects.select_related("product", "created_by").prefetch_related("lines__component"), pk=pk, company=request.company)
    return render(request, "manufacturing/bom_detail.html", {"bom": bom, "lines": bom.lines.select_related("component"), "versions": BOM.objects.filter(company=bom.company, product=bom.product).order_by("-version")})


@require_perm(*READ)
def route_list(request):
    qs = Route.objects.filter(company=request.company).select_related("product").prefetch_related("operations").order_by("product__code", "name")
    return render(request, "manufacturing/routes.html", {"routes": qs})


@require_perm(*READ)
def production_list(request):
    qs = ProductionOrder.objects.filter(company=request.company).select_related("product", "warehouse").order_by("-created_at")
    status = request.GET.get("status", "")
    query = (request.GET.get("q") or "").strip()
    if status:
        qs = qs.filter(status=status)
    if query:
        qs = qs.filter(Q(number__icontains=query) | Q(product__code__icontains=query) | Q(product__name__icontains=query))
    return render(request, "manufacturing/orders.html", {"page_obj": _page(request, qs), "status": status, "query": query, "statuses": ProductionOrder.Status.choices})


@require_perm(MANAGE)
def production_form(request):
    company = request.company
    form = ProductionOrderForm(request.POST or None, company=company)
    if request.method == "POST" and form.is_valid():
        try:
            data = form.cleaned_data
            order = create_production_order(company, data["product"], data["bom"], data["warehouse"], data["quantity"], request.user, route=data.get("route"), planned_start=data.get("planned_start"), planned_end=data.get("planned_end"), notes=data.get("notes") or "")
            messages.success(request, f"Production order {order.number} planned.")
            return redirect("manufacturing_order_detail", pk=order.pk)
        except ValidationError as exc:
            view_error(request, exc)
    return render(request, "manufacturing/order_form.html", {"form": form})


@require_perm(*READ)
def production_detail(request, pk):
    order = get_object_or_404(ProductionOrder.objects.select_related("product", "bom", "route", "warehouse", "created_by").prefetch_related("materials__product"), pk=pk, company=request.company)
    return render(request, "manufacturing/order_detail.html", {"order": order, "materials": order.materials.select_related("product", "bom_line"), "report_form": ProductionReportForm()})


@require_perm(MANAGE)
def production_action(request, pk, action):
    company = request.company
    order = get_object_or_404(ProductionOrder, pk=pk, company=company)
    if request.method == "POST":
        try:
            if action == "release":
                release_production_order(order, request.user)
                messages.success(request, f"Order {order.number} released; materials checked and reserved where available.")
            elif action == "start":
                start_production_order(order, request.user)
                messages.success(request, f"Order {order.number} started.")
            elif action == "cancel":
                cancel_production_order(order, request.user)
                messages.success(request, f"Order {order.number} cancelled and remaining reservations released.")
            elif action == "report":
                form = ProductionReportForm(request.POST)
                if not form.is_valid():
                    raise ValidationError("Check the reported quantities and date.")
                data = form.cleaned_data
                report_production(order, data["quantity"], data.get("scrap_quantity") or 0, request.user, report_date=data["report_date"])
                messages.success(request, f"Production reported for {order.number}; materials consumed and finished goods received.")
            else:
                raise ValidationError("Unknown action.")
        except ValidationError as exc:
            return view_error(request, exc, "manufacturing_order_detail")
    return redirect("manufacturing_order_detail", pk=order.pk)
