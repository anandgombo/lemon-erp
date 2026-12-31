from datetime import date
from decimal import Decimal, InvalidOperation

from django import forms
from django.contrib import messages
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db.models import Q, Sum
from django.shortcuts import get_object_or_404, redirect, render

from erp.forms import JournalHeaderForm, MainAccountForm, StyledFormMixin
from erp.models import AccountingPeriod, FiscalYear, Journal, MainAccount
from erp.services.finance import (
    balance_sheet, post_journal, profit_and_loss, reverse_journal, save_journal, submit_journal, trial_balance,
)
from erp.services.workflow import approval_eligibility, current_approvals
from erp.views.common import require_perm, view_error
from erp.views.core import default_period, parse_date

READ = ("finance.view", "finance.manage")


class JournalLineForm(StyledFormMixin, forms.Form):
    account = forms.ModelChoiceField(queryset=MainAccount.objects.none(), label="Main account")
    description = forms.CharField(max_length=255, required=False)
    debit = forms.DecimalField(max_digits=18, decimal_places=2, required=False, min_value=0)
    credit = forms.DecimalField(max_digits=18, decimal_places=2, required=False, min_value=0)


def _company(request):
    return request.company


@require_perm(*READ)
def account_list(request):
    company = _company(request)
    qs = MainAccount.objects.filter(company=company).order_by("number")
    query = (request.GET.get("q") or "").strip()
    account_type = request.GET.get("type", "")
    active = request.GET.get("active", "")
    if query:
        qs = qs.filter(Q(number__icontains=query) | Q(name__icontains=query))
    if account_type:
        qs = qs.filter(account_type=account_type)
    if active in {"1", "0"}:
        qs = qs.filter(is_active=active == "1")
    page = Paginator(qs, 25).get_page(request.GET.get("page"))
    return render(request, "finance/accounts.html", {"page_obj": page, "query": query, "account_type": account_type, "active": active, "types": MainAccount.AccountType.choices})


@require_perm("finance.manage")
def account_form(request, pk=None):
    company = _company(request)
    account = get_object_or_404(MainAccount, pk=pk, company=company) if pk else None
    form = MainAccountForm(request.POST or None, instance=account, company=company)
    if request.method == "POST" and form.is_valid():
        obj = form.save(commit=False)
        obj.company = company
        try:
            obj.full_clean()
            obj.save()
            messages.success(request, f"Main account {obj.number} saved.")
            return redirect("finance_accounts")
        except ValidationError as exc:
            view_error(request, exc)
    return render(request, "finance/account_form.html", {"form": form, "account": account})


@require_perm(*READ)
def journal_list(request):
    company = _company(request)
    qs = Journal.objects.filter(company=company).select_related("created_by", "approved_by", "posted_by").order_by("-date", "-pk")
    status = request.GET.get("status", "")
    journal_type = request.GET.get("type", "")
    query = (request.GET.get("q") or "").strip()
    start = parse_date(request.GET.get("start"))
    end = parse_date(request.GET.get("end"))
    if status:
        qs = qs.filter(status=status)
    if journal_type:
        qs = qs.filter(journal_type=journal_type)
    if query:
        qs = qs.filter(Q(number__icontains=query) | Q(name__icontains=query) | Q(reference__icontains=query))
    if start:
        qs = qs.filter(date__gte=start)
    if end:
        qs = qs.filter(date__lte=end)
    page = Paginator(qs, 25).get_page(request.GET.get("page"))
    return render(request, "finance/journals.html", {"page_obj": page, "status": status, "journal_type": journal_type, "query": query, "start": request.GET.get("start", ""), "end": request.GET.get("end", ""), "statuses": Journal.Status.choices, "types": JournalHeaderForm.JOURNAL_TYPES})


def _line_rows(request, company):
    accounts = request.POST.getlist("account")
    descriptions = request.POST.getlist("description")
    debits = request.POST.getlist("debit")
    credits = request.POST.getlist("credit")
    rows, errors = [], []
    for index in range(len(accounts)):
        rows.append({"account": accounts[index], "description": descriptions[index] if index < len(descriptions) else "", "debit": debits[index] if index < len(debits) else "", "credit": credits[index] if index < len(credits) else ""})
    return rows, errors


def _parse_lines(request, company):
    rows, _ = _line_rows(request, company)
    lines = []
    for row in rows:
        if not row["account"] and not row["debit"] and not row["credit"]:
            continue
        if not row["account"]:
            raise ValidationError("Every journal line with an amount needs a main account.")
        try:
            debit = Decimal(row["debit"] or "0")
            credit = Decimal(row["credit"] or "0")
        except InvalidOperation:
            raise ValidationError("Debit and credit must be amounts such as 1250.00.")
        lines.append({"account": row["account"], "description": row["description"], "debit": debit, "credit": credit})
    if len(lines) < 2:
        raise ValidationError("A journal needs at least two lines (one debit and one credit).")
    return lines


@require_perm("finance.manage")
def journal_form(request, pk=None):
    company = _company(request)
    journal = get_object_or_404(Journal, pk=pk, company=company) if pk else None
    if journal and not journal.is_editable:
        messages.error(request, "Posted, reversed or in-review journals are locked. Use a reversal entry to correct a posted journal.")
        return redirect("finance_journal_detail", pk=journal.pk)
    if request.method == "POST":
        form = JournalHeaderForm(request.POST)
        if form.is_valid():
            try:
                lines = _parse_lines(request, company)
                obj = save_journal(company, request.user, form.cleaned_data, lines, journal=journal)
                messages.success(request, f"Journal {obj.number} saved as {obj.status}.")
                return redirect("finance_journal_detail", pk=obj.pk)
            except ValidationError as exc:
                view_error(request, exc)
    else:
        form = JournalHeaderForm(initial={"date": date.today(), "journal_type": "general"} if not journal else None)
        if journal:
            form = JournalHeaderForm(initial={"name": journal.name, "date": journal.date, "journal_type": journal.journal_type, "reference": journal.reference, "description": journal.description})
    accounts = MainAccount.objects.filter(company=company, is_active=True, allow_posting=True).order_by("number")
    if request.method == "POST":
        rows, _ = _line_rows(request, company)
    elif journal:
        rows = [{"account": str(line.main_account_id), "description": line.description, "debit": line.debit, "credit": line.credit} for line in journal.lines.all()]
    else:
        rows = [{}, {}]
    return render(request, "finance/journal_form.html", {"form": form, "accounts": accounts, "rows": rows, "journal": journal})


@require_perm(*READ)
def journal_detail(request, pk):
    company = _company(request)
    journal = get_object_or_404(Journal.objects.select_related("created_by", "approved_by", "posted_by").prefetch_related("lines__main_account"), pk=pk, company=company)
    approvals = current_approvals(journal, "journal") if journal.status != Journal.Status.DRAFT else []
    return render(request, "finance/journal_detail.html", {
        "journal": journal, "lines": journal.lines.all(), "approvals": approvals,
        "reversal": Journal.objects.filter(reversal_of=journal).first(),
        "can_approve": any(approval_eligibility(a, request.user)[0] for a in approvals),
    })


@require_perm("finance.manage")
def journal_action(request, pk, action):
    company = _company(request)
    journal = get_object_or_404(Journal, pk=pk, company=company)
    if request.method == "POST":
        try:
            if action == "submit":
                submit_journal(journal, request.user)
                messages.success(request, f"Journal {journal.number} submitted for approval.")
            elif action == "post":
                post_journal(journal, request.user)
                messages.success(request, f"Journal {journal.number} posted to the general ledger.")
            elif action == "reverse":
                reversal_date = parse_date(request.POST.get("date"))
                if not reversal_date:
                    raise ValidationError("Select a valid reversal date.")
                reversal = reverse_journal(journal, reversal_date, request.user, request.POST.get("reference", ""))
                messages.success(request, f"Reversal {reversal.number} posted. Original journal is now locked as Reversed.")
                return redirect("finance_journal_detail", pk=reversal.pk)
        except ValidationError as exc:
            return view_error(request, exc, "finance_journal_detail")
    return redirect("finance_journal_detail", pk=journal.pk)


@require_perm(*READ)
def trial_balance_view(request):
    company = _company(request)
    start, end = default_period(company)
    start = parse_date(request.GET.get("start"), start)
    end = parse_date(request.GET.get("end"), end)
    report = trial_balance(company, start, end)
    return render(request, "finance/trial_balance.html", {"report": report, "start": start, "end": end})


@require_perm(*READ)
def profit_loss_view(request):
    company = _company(request)
    start, end = default_period(company)
    start = parse_date(request.GET.get("start"), start)
    end = parse_date(request.GET.get("end"), end)
    report = profit_and_loss(company, start, end)
    return render(request, "finance/profit_loss.html", {"report": report, "start": start, "end": end})


@require_perm(*READ)
def balance_sheet_view(request):
    company = _company(request)
    as_of = parse_date(request.GET.get("as_of"), date.today())
    report = balance_sheet(company, as_of)
    return render(request, "finance/balance_sheet.html", {"report": report, "as_of": as_of})


@require_perm(*READ)
def periods(request):
    company = _company(request)
    years = FiscalYear.objects.filter(company=company).prefetch_related("periods").order_by("-start_date")
    return render(request, "finance/periods.html", {"years": years})
