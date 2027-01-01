from datetime import date, timedelta

from django import forms
from django.contrib import messages
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render

from erp.forms import (
    DateInput, PaymentForm, PurchaseOrderForm, PurchaseOrderLineFormSet, RFQForm, RequisitionForm,
    RequisitionLineFormSet, StyledFormMixin, VendorForm,
)
from erp.models import (
    Payment, ProductReceipt, PurchaseOrder, PurchaseRequisition, RFQ, Vendor, VendorInvoice, VendorQuotation, Warehouse,
)
from erp.services.procurement import (
    add_vendor_quotation, award_quotation, create_product_receipt, create_purchase_order, create_rfq,
    create_vendor_invoice, post_vendor_invoice, record_vendor_payment, recalculate_purchase_order, submit_purchase_order,
    submit_purchase_requisition, submit_vendor_invoice,
)
from erp.services.workflow import approval_eligibility, current_approvals
from erp.views.common import require_perm, view_error

READ = ("procurement.view", "procurement.manage")
MANAGE = "procurement.manage"


class QuotationForm(StyledFormMixin, forms.Form):
    vendor = forms.ModelChoiceField(queryset=Vendor.objects.none())
    quote_number = forms.CharField(max_length=60, required=False)
    quote_date = forms.DateField(widget=DateInput, initial=date.today)
    valid_until = forms.DateField(widget=DateInput, required=False)
    notes = forms.CharField(widget=forms.Textarea, required=False)

    def __init__(self, *args, company=None, rfq=None, **kwargs):
        self.rfq = rfq
        super().__init__(*args, **kwargs)
        self.fields["vendor"].queryset = rfq.vendors.filter(is_active=True, on_hold=False).order_by("name")
        self._style()


class ReceiptForm(StyledFormMixin, forms.Form):
    receipt_date = forms.DateField(widget=DateInput, initial=date.today)
    notes = forms.CharField(max_length=255, required=False)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._style()


class InvoiceForm(StyledFormMixin, forms.Form):
    vendor_invoice_number = forms.CharField(max_length=60, label="Vendor invoice reference")
    invoice_date = forms.DateField(widget=DateInput, initial=date.today)
    due_date = forms.DateField(widget=DateInput)
    notes = forms.CharField(widget=forms.Textarea, required=False)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["due_date"].initial = date.today() + timedelta(days=30)
        self._style()


class ReverseForm(forms.Form):
    date = forms.DateField(widget=DateInput, initial=date.today)
    reference = forms.CharField(max_length=80, required=False)


def _page(request, qs, size=25):
    return Paginator(qs, size).get_page(request.GET.get("page"))


def _search(qs, query, fields):
    if query:
        condition = Q()
        for field in fields:
            condition |= Q(**{f"{field}__icontains": query})
        qs = qs.filter(condition)
    return qs


@require_perm(*READ)
def vendor_list(request):
    qs = Vendor.objects.filter(company=request.company).select_related("vendor_group").order_by("name")
    query = (request.GET.get("q") or "").strip()
    qs = _search(qs, query, ["vendor_code", "name", "email"])
    return render(request, "procurement/vendors.html", {"page_obj": _page(request, qs), "query": query})


@require_perm(MANAGE)
def vendor_form(request, pk=None):
    company = request.company
    vendor = get_object_or_404(Vendor, pk=pk, company=company) if pk else None
    form = VendorForm(request.POST or None, instance=vendor, company=company)
    if request.method == "POST" and form.is_valid():
        try:
            obj = form.save(commit=False)
            obj.company = company
            obj.full_clean()
            obj.save()
            messages.success(request, f"Vendor {obj.vendor_code} saved.")
            return redirect("procurement_vendors")
        except ValidationError as exc:
            view_error(request, exc)
    return render(request, "procurement/vendor_form.html", {"form": form, "vendor": vendor})


@require_perm(*READ)
def requisition_list(request):
    qs = PurchaseRequisition.objects.filter(company=request.company).select_related("requested_by").order_by("-created_at")
    status = request.GET.get("status", "")
    query = (request.GET.get("q") or "").strip()
    if status:
        qs = qs.filter(status=status)
    qs = _search(qs, query, ["number", "title", "department"])
    return render(request, "procurement/requisitions.html", {"page_obj": _page(request, qs), "status": status, "query": query, "statuses": PurchaseRequisition.Status.choices})


@require_perm(MANAGE)
def requisition_form(request, pk=None):
    company = request.company
    requisition = get_object_or_404(PurchaseRequisition, pk=pk, company=company) if pk else None
    if requisition and requisition.status not in {PurchaseRequisition.Status.DRAFT, PurchaseRequisition.Status.REJECTED}:
        messages.error(request, "Only draft or rejected requisitions can be edited.")
        return redirect("procurement_requisition_detail", pk=requisition.pk)
    instance = requisition or PurchaseRequisition(company=company, requested_by=request.user)
    form = RequisitionForm(request.POST or None, instance=instance, company=company)
    formset = RequisitionLineFormSet(request.POST or None, instance=instance, prefix="lines", form_kwargs={"company": company})
    if request.method == "POST":
        if form.is_valid() and formset.is_valid():
            try:
                obj = form.save(commit=False)
                obj.company = company
                if not obj.requested_by_id:
                    obj.requested_by = request.user
                obj.status = requisition.status if requisition else PurchaseRequisition.Status.DRAFT
                obj.save()
                formset.instance = obj
                formset.save()
                messages.success(request, f"Purchase requisition {obj.number} saved.")
                return redirect("procurement_requisition_detail", pk=obj.pk)
            except ValidationError as exc:
                view_error(request, exc)
    return render(request, "procurement/requisition_form.html", {"form": form, "formset": formset, "requisition": requisition})


@require_perm(*READ)
def requisition_detail(request, pk):
    req = get_object_or_404(PurchaseRequisition.objects.select_related("requested_by").prefetch_related("lines__product"), pk=pk, company=request.company)
    approvals = current_approvals(req, "purchase_requisition")
    return render(request, "procurement/requisition_detail.html", {"requisition": req, "lines": req.lines.all(), "approvals": approvals, "can_approve": any(approval_eligibility(a, request.user)[0] for a in approvals)})


@require_perm(MANAGE)
def requisition_action(request, pk):
    req = get_object_or_404(PurchaseRequisition, pk=pk, company=request.company)
    if request.method == "POST":
        try:
            submit_purchase_requisition(req, request.user)
            messages.success(request, f"Requisition {req.number} submitted for approval.")
        except ValidationError as exc:
            view_error(request, exc, "procurement_requisition_detail")
    return redirect("procurement_requisition_detail", pk=req.pk)


@require_perm(*READ)
def rfq_list(request):
    qs = RFQ.objects.filter(company=request.company).select_related("requisition").order_by("-created_at")
    query = (request.GET.get("q") or "").strip()
    qs = _search(qs, query, ["number", "title"])
    return render(request, "procurement/rfqs.html", {"page_obj": _page(request, qs), "query": query})


@require_perm(MANAGE)
def rfq_form(request):
    company = request.company
    requisition = get_object_or_404(PurchaseRequisition, pk=request.GET.get("requisition") or request.POST.get("requisition"), company=company, status=PurchaseRequisition.Status.APPROVED)
    form = RFQForm(request.POST or None, company=company)
    if request.method == "POST" and form.is_valid():
        try:
            data = form.cleaned_data
            rfq = create_rfq(company, requisition, data["invited_vendors"], data["deadline"], request.user, title=data["title"], notes=data.get("notes") or "")
            messages.success(request, f"RFQ {rfq.number} created and opened.")
            return redirect("procurement_rfq_detail", pk=rfq.pk)
        except ValidationError as exc:
            view_error(request, exc)
    return render(request, "procurement/rfq_form.html", {"form": form, "requisition": requisition})


@require_perm(*READ)
def rfq_detail(request, pk):
    company = request.company
    rfq = get_object_or_404(RFQ.objects.select_related("requisition").prefetch_related("vendors", "quotations__vendor", "quotations__lines", "requisition__lines"), pk=pk, company=company)
    quotation_form = QuotationForm(company=company, rfq=rfq) if rfq.status == RFQ.Status.OPEN else None
    quotes = list(rfq.quotations.select_related("vendor").prefetch_related("lines").order_by("pk"))
    for quote in quotes:
        quote.total = sum((line.line_total for line in quote.lines.all()), 0)
    return render(request, "procurement/rfq_detail.html", {"rfq": rfq, "quotes": quotes, "quotation_form": quotation_form, "warehouses": Warehouse.objects.filter(company=company, is_active=True)})


@require_perm(MANAGE)
def rfq_quotation(request, pk):
    company = request.company
    rfq = get_object_or_404(RFQ, pk=pk, company=company)
    form = QuotationForm(request.POST or None, company=company, rfq=rfq)
    if request.method == "POST" and form.is_valid():
        try:
            lines = []
            for line in rfq.requisition.lines.select_related("product"):
                price = request.POST.get(f"price_{line.pk}", "").strip()
                if price == "":
                    continue
                quantity = request.POST.get(f"quantity_{line.pk}", "").strip() or line.quantity
                lines.append({"requisition_line": line.pk, "quantity": quantity, "unit_price": price})
            data = form.cleaned_data
            quote = add_vendor_quotation(rfq, data["vendor"], data["quote_number"], data["quote_date"], data["valid_until"] or data["quote_date"] + timedelta(days=30), lines, request.user, data.get("notes") or "")
            messages.success(request, f"Quotation {quote.quote_number} recorded.")
            return redirect("procurement_rfq_detail", pk=rfq.pk)
        except ValidationError as exc:
            view_error(request, exc)
    return redirect("procurement_rfq_detail", pk=rfq.pk)


@require_perm(MANAGE)
def quotation_award(request, pk):
    company = request.company
    quotation = get_object_or_404(VendorQuotation, pk=pk, company=company)
    if request.method == "POST":
        try:
            warehouse = Warehouse.objects.filter(pk=request.POST.get("warehouse_id") or 0, company=company, is_active=True).first()
            if not warehouse:
                raise ValidationError("Select an active warehouse for the purchase order.")
            po = award_quotation(quotation, request.user, warehouse=warehouse)
            messages.success(request, f"Quotation awarded; draft purchase order {po.number} created.")
            return redirect("procurement_po_detail", pk=po.pk)
        except ValidationError as exc:
            view_error(request, exc, "procurement_rfq_detail")
    return redirect("procurement_rfq_detail", pk=quotation.rfq_id)


@require_perm(*READ)
def po_list(request):
    qs = PurchaseOrder.objects.filter(company=request.company).select_related("vendor").order_by("-order_date", "-pk")
    status = request.GET.get("status", "")
    query = (request.GET.get("q") or "").strip()
    if status:
        qs = qs.filter(status=status)
    qs = _search(qs, query, ["number", "vendor__name", "notes"])
    return render(request, "procurement/purchase_orders.html", {"page_obj": _page(request, qs), "status": status, "query": query, "statuses": PurchaseOrder.Status.choices})


@require_perm(MANAGE)
def po_form(request, pk=None):
    company = request.company
    po = get_object_or_404(PurchaseOrder, pk=pk, company=company) if pk else None
    if po and po.status not in {PurchaseOrder.Status.DRAFT, PurchaseOrder.Status.REJECTED}:
        messages.error(request, "Only draft or rejected purchase orders can be edited.")
        return redirect("procurement_po_detail", pk=po.pk)
    instance = po or PurchaseOrder(company=company)
    form = PurchaseOrderForm(request.POST or None, instance=instance, company=company)
    formset = PurchaseOrderLineFormSet(request.POST or None, instance=instance, prefix="lines", form_kwargs={"company": company})
    if request.method == "POST":
        if form.is_valid() and formset.is_valid():
            try:
                obj = form.save(commit=False)
                obj.company = company
                if not po:
                    obj.requested_by = request.user
                    obj.currency = obj.vendor.currency or company.currency
                obj.save()
                formset.instance = obj
                formset.save()
                recalculate_purchase_order(obj)
                messages.success(request, f"Purchase order {obj.number} saved.")
                return redirect("procurement_po_detail", pk=obj.pk)
            except ValidationError as exc:
                view_error(request, exc)
    return render(request, "procurement/po_form.html", {"form": form, "formset": formset, "po": po})


@require_perm(*READ)
def po_detail(request, pk):
    company = request.company
    po = get_object_or_404(PurchaseOrder.objects.select_related("vendor", "requested_by", "approved_by").prefetch_related("lines__product", "receipts", "vendor_invoices"), pk=pk, company=company)
    approvals = current_approvals(po, "purchase_order")
    return render(request, "procurement/po_detail.html", {
        "po": po, "lines": po.lines.select_related("product", "warehouse"), "receipts": po.receipts.order_by("-created_at"),
        "invoices": po.vendor_invoices.order_by("-created_at"), "approvals": approvals,
        "can_approve": any(approval_eligibility(a, request.user)[0] for a in approvals),
        "can_receive": po.is_receivable, "can_invoice": po.is_invoiceable,
    })


@require_perm(MANAGE)
def po_action(request, pk):
    po = get_object_or_404(PurchaseOrder, pk=pk, company=request.company)
    if request.method == "POST":
        try:
            submit_purchase_order(po, request.user)
            messages.success(request, f"Purchase order {po.number} submitted for approval.")
        except ValidationError as exc:
            view_error(request, exc, "procurement_po_detail")
    return redirect("procurement_po_detail", pk=po.pk)


@require_perm(MANAGE)
def po_receive(request, pk):
    company = request.company
    po = get_object_or_404(PurchaseOrder.objects.prefetch_related("lines__product", "lines__warehouse"), pk=pk, company=company)
    form = ReceiptForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        try:
            lines = []
            for line in po.lines.all():
                raw = (request.POST.get(f"qty_{line.pk}") or "").strip()
                if raw:
                    lines.append({"po_line": line, "quantity": raw})
            receipt = create_product_receipt(po, lines, form.cleaned_data["receipt_date"], request.user, form.cleaned_data.get("notes") or "")
            messages.success(request, f"Product receipt {receipt.number} posted; stock and GRNI accrual updated.")
            return redirect("procurement_po_detail", pk=po.pk)
        except ValidationError as exc:
            view_error(request, exc)
    return render(request, "procurement/receive.html", {"po": po, "form": form, "lines": po.lines.select_related("product", "warehouse")})


@require_perm(*READ)
def receipt_list(request):
    qs = ProductReceipt.objects.filter(company=request.company).select_related("purchase_order", "purchase_order__vendor").order_by("-receipt_date", "-pk")
    query = (request.GET.get("q") or "").strip()
    qs = _search(qs, query, ["number", "purchase_order__number", "purchase_order__vendor__name"])
    return render(request, "procurement/product_receipts.html", {"page_obj": _page(request, qs), "query": query})


@require_perm(*READ)
def invoice_list(request):
    qs = VendorInvoice.objects.filter(company=request.company).select_related("vendor", "purchase_order").order_by("-invoice_date", "-pk")
    status = request.GET.get("status", "")
    query = (request.GET.get("q") or "").strip()
    if status:
        qs = qs.filter(status=status)
    qs = _search(qs, query, ["number", "vendor_invoice_number", "vendor__name"])
    return render(request, "procurement/vendor_invoices.html", {"page_obj": _page(request, qs), "status": status, "query": query, "statuses": VendorInvoice.Status.choices})


@require_perm(MANAGE)
def po_invoice(request, pk):
    company = request.company
    po = get_object_or_404(PurchaseOrder, pk=pk, company=company)
    form = InvoiceForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        try:
            data = form.cleaned_data
            invoice = create_vendor_invoice(po, data["vendor_invoice_number"], data["invoice_date"], data["due_date"], request.user, notes=data.get("notes") or "")
            if invoice.status == VendorInvoice.Status.DISCREPANCY:
                messages.warning(request, f"Invoice {invoice.number} recorded but flagged for discrepancies: {invoice.match_notes}")
            else:
                messages.success(request, f"Vendor invoice {invoice.number} recorded and passed three-way matching.")
            return redirect("procurement_invoice_detail", pk=invoice.pk)
        except ValidationError as exc:
            view_error(request, exc)
    return render(request, "procurement/invoice_form.html", {"po": po, "form": form})


@require_perm(*READ)
def invoice_detail(request, pk):
    invoice = get_object_or_404(VendorInvoice.objects.select_related("vendor", "purchase_order", "approved_by", "posted_by").prefetch_related("lines__product", "lines__purchase_order_line", "payments"), pk=pk, company=request.company)
    approvals = current_approvals(invoice, "vendor_invoice")
    return render(request, "procurement/invoice_detail.html", {
        "invoice": invoice, "lines": invoice.lines.all(), "payments": invoice.payments.order_by("-payment_date"),
        "approvals": approvals, "can_approve": any(approval_eligibility(a, request.user)[0] for a in approvals),
    })


@require_perm(MANAGE)
def invoice_action(request, pk, action):
    invoice = get_object_or_404(VendorInvoice, pk=pk, company=request.company)
    if request.method == "POST":
        try:
            if action == "submit":
                submit_vendor_invoice(invoice, request.user)
                messages.success(request, f"Invoice {invoice.number} submitted for approval.")
            elif action == "post":
                post_vendor_invoice(invoice, request.user)
                messages.success(request, f"Invoice {invoice.number} posted: GRNI cleared and vendor payable recorded.")
        except ValidationError as exc:
            return view_error(request, exc, "procurement_invoice_detail")
    return redirect("procurement_invoice_detail", pk=invoice.pk)


@require_perm(MANAGE)
def invoice_payment(request, pk):
    company = request.company
    invoice = get_object_or_404(VendorInvoice, pk=pk, company=company)
    form = PaymentForm(request.POST or None, company=company, initial={"amount": invoice.outstanding_amount, "payment_date": date.today()})
    if request.method == "POST" and form.is_valid():
        try:
            data = form.cleaned_data
            payment = record_vendor_payment(invoice, data["amount"], request.user, payment_date=data["payment_date"], method=data["method"], reference=data.get("reference") or "", bank_account=data.get("bank_account"))
            messages.success(request, f"Vendor payment {payment.number} recorded and posted.")
            return redirect("procurement_invoice_detail", pk=invoice.pk)
        except ValidationError as exc:
            view_error(request, exc)
    return render(request, "procurement/payment_form.html", {"invoice": invoice, "form": form})


@require_perm(*READ)
def payment_list(request):
    qs = Payment.objects.filter(company=request.company).select_related("vendor", "invoice").order_by("-payment_date", "-pk")
    query = (request.GET.get("q") or "").strip()
    qs = _search(qs, query, ["number", "vendor__name", "reference"])
    return render(request, "procurement/payments.html", {"page_obj": _page(request, qs), "query": query})
