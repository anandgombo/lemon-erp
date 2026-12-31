from datetime import date, timedelta

from django import forms
from django.contrib import messages
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone

from erp.forms import (
    CustomerForm, DateInput, PaymentForm, SalesOrderForm, SalesOrderLineFormSet, SalesQuotationForm,
    SalesQuotationLineFormSet, StyledFormMixin,
)
from erp.models import (
    Customer, CustomerInvoice, CustomerPayment, PickList, SalesOrder, SalesQuotation, Shipment, Warehouse,
)
from erp.services.numbering import next_number
from erp.services.sales import (
    accept_sales_quotation, cancel_sales_order, complete_packing, complete_pick, confirm_sales_order, confirm_shipment,
    create_customer_invoice, create_pick_list, create_sales_order, create_sales_order_from_quotation,
    create_sales_quotation, recalculate_sales_order, record_customer_payment, send_sales_quotation,
)
from erp.views.common import require_perm, view_error

READ = ("sales.view", "sales.manage")
MANAGE = "sales.manage"


class InvoiceForm(StyledFormMixin, forms.Form):
    invoice_date = forms.DateField(widget=DateInput, initial=date.today)
    notes = forms.CharField(widget=forms.Textarea, required=False)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._style()


class ShipmentForm(StyledFormMixin, forms.Form):
    shipment_date = forms.DateField(widget=DateInput, initial=date.today)
    carrier = forms.CharField(max_length=100, required=False)
    tracking_number = forms.CharField(max_length=100, required=False)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._style()


class ConvertForm(StyledFormMixin, forms.Form):
    warehouse = forms.ModelChoiceField(queryset=Warehouse.objects.none())
    requested_date = forms.DateField(widget=DateInput, required=False)
    notes = forms.CharField(widget=forms.Textarea, required=False)

    def __init__(self, *args, company=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["warehouse"].queryset = Warehouse.objects.filter(company=company, is_active=True).order_by("code")
        self._style()


class AwardForm(StyledFormMixin, forms.Form):
    warehouse = forms.ModelChoiceField(queryset=Warehouse.objects.none())

    def __init__(self, *args, company=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["warehouse"].queryset = Warehouse.objects.filter(company=company, is_active=True).order_by("code")
        self._style()


def _page(request, qs, size=25):
    return Paginator(qs, size).get_page(request.GET.get("page"))


def _search(qs, query, fields):
    if query:
        condition = Q()
        for field in fields:
            condition |= Q(**{f"{field}__icontains": query})
        qs = qs.filter(condition)
    return qs


def _service_lines(formset):
    lines = []
    for form in formset.forms:
        data = getattr(form, "cleaned_data", None)
        if not data or data.get("DELETE"):
            continue
        lines.append({
            "product": data["product"], "description": data.get("description") or "", "quantity": data["quantity"],
            "unit_price": data.get("unit_price"), "tax_rate": data.get("tax_rate"),
        })
    return lines


def _clean_lines(formset):
    cleaned = []
    for form in formset.forms:
        data = getattr(form, "cleaned_data", None)
        if not data or data.get("DELETE"):
            continue
        cleaned.append({k: data.get(k) for k in ["product", "description", "quantity", "unit_price", "tax_rate"]})
    return cleaned


@require_perm(*READ)
def customer_list(request):
    qs = Customer.objects.filter(company=request.company).select_related("customer_group").order_by("name")
    query = (request.GET.get("q") or "").strip()
    qs = _search(qs, query, ["customer_code", "name", "email"])
    return render(request, "sales/customers.html", {"page_obj": _page(request, qs), "query": query})


@require_perm(MANAGE)
def customer_form(request, pk=None):
    company = request.company
    customer = get_object_or_404(Customer, pk=pk, company=company) if pk else None
    form = CustomerForm(request.POST or None, instance=customer, company=company)
    if request.method == "POST" and form.is_valid():
        try:
            obj = form.save(commit=False)
            obj.company = company
            obj.full_clean()
            obj.save()
            messages.success(request, f"Customer {obj.customer_code} saved.")
            return redirect("sales_customers")
        except ValidationError as exc:
            view_error(request, exc)
    return render(request, "sales/customer_form.html", {"form": form, "customer": customer})


@require_perm(*READ)
def quotation_list(request):
    qs = SalesQuotation.objects.filter(company=request.company).select_related("customer").order_by("-quote_date", "-pk")
    status = request.GET.get("status", "")
    if status:
        qs = qs.filter(status=status)
    return render(request, "sales/quotations.html", {"page_obj": _page(request, qs), "status": status, "statuses": SalesQuotation.Status.choices})


@require_perm(MANAGE)
def quotation_form(request, pk=None):
    company = request.company
    quotation = get_object_or_404(SalesQuotation, pk=pk, company=company) if pk else None
    if quotation and quotation.status != SalesQuotation.Status.DRAFT:
        messages.error(request, "Only draft quotations can be edited.")
        return redirect("sales_quotation_detail", pk=quotation.pk)
    form = SalesQuotationForm(request.POST or None, instance=quotation, company=company, initial={"quote_date": date.today(), "valid_until": date.today() + timedelta(days=30)})
    formset = SalesQuotationLineFormSet(request.POST or None, instance=quotation, prefix="lines", form_kwargs={"company": company})
    if request.method == "POST" and form.is_valid() and formset.is_valid():
        try:
            data = form.cleaned_data
            if quotation:
                obj = form.save(commit=False)
                obj.company = company
                obj.save()
                formset.instance = obj
                formset.save()
                messages.success(request, f"Quotation {obj.number} updated.")
            else:
                lines = _clean_lines(formset)
                obj = create_sales_quotation(company, data["customer"], request.user, lines, quote_date=data.get("quote_date"), valid_until=data.get("valid_until"), notes=data.get("notes") or "")
                messages.success(request, f"Sales quotation {obj.number} created.")
            return redirect("sales_quotation_detail", pk=obj.pk)
        except ValidationError as exc:
            view_error(request, exc)
    return render(request, "sales/quotation_form.html", {"form": form, "formset": formset, "quotation": quotation})


@require_perm(*READ)
def quotation_detail(request, pk):
    company = request.company
    quotation = get_object_or_404(SalesQuotation.objects.select_related("customer", "created_by").prefetch_related("lines__product"), pk=pk, company=company)
    order = SalesOrder.objects.filter(quotation=quotation).first()
    return render(request, "sales/quotation_detail.html", {"quotation": quotation, "lines": quotation.lines.all(), "order": order, "convert_form": ConvertForm(company=company) if quotation.status in {SalesQuotation.Status.SENT, SalesQuotation.Status.ACCEPTED} else None})


@require_perm(MANAGE)
def quotation_action(request, pk, action):
    company = request.company
    quotation = get_object_or_404(SalesQuotation, pk=pk, company=company)
    if request.method == "POST":
        try:
            if action == "send":
                send_sales_quotation(quotation, request.user)
                messages.success(request, f"Quotation {quotation.number} marked as sent to {quotation.customer.name}.")
            elif action == "accept":
                accept_sales_quotation(quotation, request.user)
                messages.success(request, f"Quotation {quotation.number} accepted by the customer.")
            elif action == "convert":
                form = ConvertForm(request.POST, company=company)
                if not form.is_valid():
                    raise ValidationError("Select an active warehouse to convert this quotation.")
                order = create_sales_order_from_quotation(quotation, form.cleaned_data["warehouse"], request.user, requested_date=form.cleaned_data.get("requested_date"), notes=form.cleaned_data.get("notes") or "")
                messages.success(request, f"Quotation converted to sales order {order.number}.")
                return redirect("sales_order_detail", pk=order.pk)
        except ValidationError as exc:
            return view_error(request, exc, "sales_quotation_detail")
    return redirect("sales_quotation_detail", pk=quotation.pk)


@require_perm(*READ)
def order_list(request):
    qs = SalesOrder.objects.filter(company=request.company).select_related("customer", "warehouse").order_by("-order_date", "-pk")
    status = request.GET.get("status", "")
    query = (request.GET.get("q") or "").strip()
    if status:
        qs = qs.filter(status=status)
    qs = _search(qs, query, ["number", "customer__name", "notes"])
    return render(request, "sales/orders.html", {"page_obj": _page(request, qs), "status": status, "query": query, "statuses": SalesOrder.Status.choices})


@require_perm(MANAGE)
def order_form(request, pk=None):
    company = request.company
    order = get_object_or_404(SalesOrder, pk=pk, company=company) if pk else None
    if order and order.status != SalesOrder.Status.DRAFT:
        messages.error(request, "Only draft sales orders can be edited. Confirmed orders are changed through picking, packing and invoicing.")
        return redirect("sales_order_detail", pk=order.pk)
    form = SalesOrderForm(request.POST or None, instance=order, company=company, initial={"order_date": date.today(), "requested_date": date.today()})
    formset = SalesOrderLineFormSet(request.POST or None, instance=order, prefix="lines", form_kwargs={"company": company})
    if request.method == "POST" and form.is_valid() and formset.is_valid():
        try:
            data = form.cleaned_data
            if order:
                obj = form.save(commit=False)
                obj.company = company
                obj.save()
                formset.instance = obj
                formset.save()
                recalculate_sales_order(obj)
                messages.success(request, f"Sales order {obj.number} updated.")
            else:
                lines = _service_lines(formset)
                obj = create_sales_order(company, data["customer"], request.user, data["warehouse"], lines, order_date=data.get("order_date"), requested_date=data.get("requested_date"), notes=data.get("notes") or "")
                messages.success(request, f"Sales order {obj.number} created as draft.")
            return redirect("sales_order_detail", pk=obj.pk)
        except ValidationError as exc:
            view_error(request, exc)
    return render(request, "sales/order_form.html", {"form": form, "formset": formset, "order": order})


@require_perm(*READ)
def order_detail(request, pk):
    company = request.company
    order = get_object_or_404(SalesOrder.objects.select_related("customer", "warehouse", "confirmed_by", "created_by", "quotation").prefetch_related("lines__product"), pk=pk, company=company)
    pick = PickList.objects.filter(sales_order=order).select_related("picked_by", "packed_by").prefetch_related("lines__product", "lines__location").first()
    shipment = Shipment.objects.filter(sales_order=order).select_related("shipped_by").first()
    invoice = CustomerInvoice.objects.filter(sales_order=order).select_related("posted_by").first()
    return render(request, "sales/order_detail.html", {
        "order": order, "lines": order.lines.select_related("product"), "pick": pick, "pick_lines": pick.lines.select_related("product", "location") if pick else [],
        "shipment": shipment, "invoice": invoice, "shipment_form": ShipmentForm() if order.status == SalesOrder.Status.PACKED else None,
        "invoice_form": InvoiceForm() if order.status == SalesOrder.Status.SHIPPED and not invoice else None,
    })


@require_perm(MANAGE)
def order_action(request, pk, action):
    company = request.company
    order = get_object_or_404(SalesOrder, pk=pk, company=company)
    if request.method == "POST":
        try:
            if action == "confirm":
                confirm_sales_order(order, request.user)
                messages.success(request, f"Sales order {order.number} confirmed; stock reserved.")
            elif action == "cancel":
                cancel_sales_order(order, request.user)
                messages.success(request, f"Sales order {order.number} cancelled and reservations released.")
            elif action == "pick":
                pick = create_pick_list(order, request.user)
                messages.success(request, f"Pick list {pick.number} created from available warehouse locations.")
            elif action == "complete_pick":
                pick = get_object_or_404(PickList, pk=request.POST.get("pick_id"), sales_order=order, company=company)
                complete_pick(pick, request.user)
                messages.success(request, f"Pick {pick.number} completed; goods staged for packing.")
            elif action == "pack":
                pick = get_object_or_404(PickList, pk=request.POST.get("pick_id"), sales_order=order, company=company)
                complete_packing(pick, request.user, packing_date=timezone.localdate())
                messages.success(request, f"Packing slip {pick.number} completed; COGS posted and stock issued.")
            elif action == "ship":
                form = ShipmentForm(request.POST)
                if not form.is_valid():
                    raise ValidationError("Check the shipment date and carrier fields.")
                data = form.cleaned_data
                shipment = confirm_shipment(order, request.user, shipment_date=data.get("shipment_date"), carrier=data.get("carrier") or "", tracking_number=data.get("tracking_number") or "")
                messages.success(request, f"Shipment {shipment.number} confirmed.")
            elif action == "invoice":
                form = InvoiceForm(request.POST)
                if not form.is_valid():
                    raise ValidationError("Check the invoice date.")
                data = form.cleaned_data
                invoice = create_customer_invoice(order, request.user, invoice_date=data.get("invoice_date"), notes=data.get("notes") or "")
                messages.success(request, f"Customer invoice {invoice.number} posted; AR and revenue updated.")
                return redirect("sales_invoice_detail", pk=invoice.pk)
        except ValidationError as exc:
            return view_error(request, exc, "sales_order_detail")
    return redirect("sales_order_detail", pk=order.pk)


@require_perm(*READ)
def invoice_list(request):
    qs = CustomerInvoice.objects.filter(company=request.company).select_related("customer", "sales_order").order_by("-invoice_date", "-pk")
    status = request.GET.get("status", "")
    query = (request.GET.get("q") or "").strip()
    if status:
        qs = qs.filter(status=status)
    qs = _search(qs, query, ["number", "customer__name"])
    return render(request, "sales/invoices.html", {"page_obj": _page(request, qs), "status": status, "query": query, "statuses": CustomerInvoice.Status.choices})


@require_perm(*READ)
def invoice_detail(request, pk):
    invoice = get_object_or_404(CustomerInvoice.objects.select_related("customer", "sales_order", "posted_by").prefetch_related("lines__product", "payments"), pk=pk, company=request.company)
    return render(request, "sales/invoice_detail.html", {"invoice": invoice, "lines": invoice.lines.all(), "payments": invoice.payments.order_by("-payment_date")})


@require_perm(MANAGE)
def invoice_payment(request, pk):
    company = request.company
    invoice = get_object_or_404(CustomerInvoice, pk=pk, company=company)
    form = PaymentForm(request.POST or None, company=company, initial={"amount": invoice.outstanding_amount, "payment_date": date.today()})
    if request.method == "POST" and form.is_valid():
        try:
            data = form.cleaned_data
            payment = record_customer_payment(invoice, data["amount"], request.user, payment_date=data["payment_date"], method=data["method"], reference=data.get("reference") or "", bank_account=data.get("bank_account"))
            messages.success(request, f"Customer receipt {payment.number} recorded; AR reduced.")
            return redirect("sales_invoice_detail", pk=invoice.pk)
        except ValidationError as exc:
            view_error(request, exc)
    return render(request, "sales/payment_form.html", {"invoice": invoice, "form": form})


@require_perm(*READ)
def payment_list(request):
    qs = CustomerPayment.objects.filter(company=request.company).select_related("customer", "invoice").order_by("-payment_date", "-pk")
    return render(request, "sales/payments.html", {"page_obj": _page(request, qs)})
