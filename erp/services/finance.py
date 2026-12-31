from collections import defaultdict
from decimal import Decimal, ROUND_HALF_UP

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Sum
from django.utils import timezone

from erp.models import AccountingPeriod, Company, Journal, JournalLine, MainAccount
from erp.services.audit import log_audit
from erp.services.numbering import next_number

MONEY = Decimal("0.01")
ZERO = Decimal("0.00")


def money(value):
    return Decimal(value).quantize(MONEY, rounding=ROUND_HALF_UP)


def system_account(company, role):
    account = MainAccount.objects.filter(company=company, system_role=role, is_active=True).first()
    if not account:
        raise ValidationError(f"Required system account '{role}' is not configured for {company.code}. Seed or configure the chart of accounts.")
    return account


def open_period(company, date):
    period = AccountingPeriod.objects.filter(company=company, start_date__lte=date, end_date__gte=date).first()
    if not period:
        raise ValidationError(f"No accounting period covers {date}. Create the fiscal calendar first.")
    if period.status != AccountingPeriod.Status.OPEN or period.fiscal_year.status != "Open":
        raise ValidationError(f"Accounting period {period.name} is closed.")
    return period


def _normalise_lines(company, lines):
    """Validate and convert service-generated posting lines into decimal tuples."""
    normalised = []
    total_debit = ZERO
    total_credit = ZERO
    for index, raw in enumerate(lines, start=1):
        account = raw["account"]
        if not isinstance(account, MainAccount):
            account = MainAccount.objects.get(pk=account)
        if account.company_id != company.id:
            raise ValidationError("A posting line uses an account from another company.")
        if not account.is_active or not account.allow_posting:
            raise ValidationError(f"Account {account.number} is not available for posting.")
        debit = money(raw.get("debit", ZERO) or ZERO)
        credit = money(raw.get("credit", ZERO) or ZERO)
        if debit < 0 or credit < 0:
            raise ValidationError("Debit and credit cannot be negative.")
        if debit and credit:
            raise ValidationError("A line cannot contain both debit and credit.")
        if not debit and not credit:
            continue
        total_debit += debit
        total_credit += credit
        normalised.append({"account": account, "debit": debit, "credit": credit, "description": raw.get("description", "")[:255]})
    if len(normalised) < 2:
        raise ValidationError("A journal needs at least two lines.")
    if total_debit != total_credit:
        raise ValidationError(f"Journal is not balanced: debit {total_debit} does not equal credit {total_credit}.")
    if total_debit <= 0:
        raise ValidationError("Journal total must be greater than zero.")
    return normalised


def create_posted_journal(company, date, journal_type, name, lines, *, user=None, reference="", description=""):
    """Create and post a system-generated (subledger) journal atomically."""
    with transaction.atomic():
        open_period(company, date)
        prepared = _normalise_lines(company, lines)
        number = next_number(company, "GJ")
        journal = Journal.objects.create(
            company=company, number=number, name=name[:200], journal_type=journal_type,
            date=date, reference=reference[:80], description=description, created_by=user,
            currency=company.currency, status=Journal.Status.DRAFT,
        )
        for index, line in enumerate(prepared, start=1):
            JournalLine.objects.create(
                journal=journal, line_number=index, main_account=line["account"],
                description=line["description"], debit=line["debit"], credit=line["credit"],
            )
        journal.status = Journal.Status.POSTED
        journal.posted_by = user
        journal.posted_at = timezone.now()
        journal.save()
        log_audit(company, user, "POST", "Journal", f"Posted system journal {journal.number}: {journal.name}", entity_id=journal.pk)
        return journal


def save_journal(company, user, header, lines_data, journal=None):
    """Create/update a draft or rejected manual journal with its lines."""
    with transaction.atomic():
        if journal is not None and not journal.is_editable:
            raise ValidationError("Only draft or rejected journals can be edited.")
        prepared = _normalise_lines(company, lines_data)
        if journal is None:
            journal = Journal(company=company, number=next_number(company, "GJ"), created_by=user, currency=company.currency)
        for field in ("name", "journal_type", "date", "reference", "description"):
            if field in header:
                setattr(journal, field, header[field])
        journal.currency = journal.currency or company.currency
        journal.save()
        if journal.pk:
            journal.lines.all().delete()
        for index, line in enumerate(prepared, start=1):
            JournalLine.objects.create(
                journal=journal, line_number=index, main_account=line["account"],
                description=line["description"], debit=line["debit"], credit=line["credit"],
            )
        log_audit(company, user, "CREATE" if journal.created_at and (timezone.now() - journal.created_at).total_seconds() < 5 else "UPDATE", "Journal", f"Saved journal {journal.number}", entity_id=journal.pk)
        return journal


def submit_journal(journal, user):
    from erp.services.workflow import submit_for_workflow

    if journal.status not in {Journal.Status.DRAFT, Journal.Status.REJECTED}:
        raise ValidationError("Only draft or rejected journals can be submitted.")
    if not journal.is_balanced:
        raise ValidationError(f"Journal must balance before submission (debit {journal.total_debit}, credit {journal.total_credit}).")
    open_period(journal.company, journal.date)
    submit_for_workflow(journal, "journal", user)
    return journal


def post_journal(journal, user):
    with transaction.atomic():
        journal = Journal.objects.select_for_update().get(pk=journal.pk)
        if journal.status != Journal.Status.APPROVED:
            raise ValidationError("Journal must be approved before posting.")
        if not journal.is_balanced:
            raise ValidationError("Journal is not balanced.")
        open_period(journal.company, journal.date)
        journal.status = Journal.Status.POSTED
        journal.posted_by = user
        journal.posted_at = timezone.now()
        journal.save()
        log_audit(journal.company, user, "POST", "Journal", f"Posted journal {journal.number}", entity_id=journal.pk)
        return journal


def reverse_journal(journal, date, user, reference=""):
    """Post a balanced reversal and lock the original as Reversed."""
    with transaction.atomic():
        original = Journal.objects.select_for_update().get(pk=journal.pk)
        if original.status != Journal.Status.POSTED:
            raise ValidationError("Only a posted journal can be reversed.")
        open_period(original.company, date)
        number = next_number(original.company, "GJ")
        reversal = Journal.objects.create(
            company=original.company, number=number, name=f"Reversal of {original.number} - {original.name}"[:200],
            journal_type=original.journal_type, date=date, reference=(reference or original.number)[:80],
            description=f"Reversal of journal {original.number} dated {original.date}.", created_by=user,
            currency=original.currency, reversal_of=original, status=Journal.Status.DRAFT,
        )
        for line in original.lines.all():
            JournalLine.objects.create(
                journal=reversal, line_number=line.line_number, main_account=line.main_account,
                description=f"Reversal: {line.description}"[:255], debit=line.credit, credit=line.debit,
            )
        reversal.status = Journal.Status.POSTED
        reversal.posted_by = user
        reversal.posted_at = timezone.now()
        reversal.save()
        Journal.objects.filter(pk=original.pk).update(status=Journal.Status.REVERSED, updated_at=timezone.now())
        log_audit(original.company, user, "REVERSE", "Journal", f"Reversed journal {original.number} with {reversal.number}", entity_id=original.pk, metadata={"reversal_id": reversal.pk})
        return reversal


def account_balances(company, start_date=None, end_date=None):
    """Net debit activity per account for posted journals (posted + reversed originals)."""
    qs = JournalLine.objects.filter(
        journal__company=company,
        journal__status__in=[Journal.Status.POSTED, Journal.Status.REVERSED],
    )
    if start_date:
        qs = qs.filter(journal__date__gte=start_date)
    if end_date:
        qs = qs.filter(journal__date__lte=end_date)
    rows = (
        qs.values("main_account_id", "main_account__number", "main_account__name", "main_account__account_type")
        .annotate(debit=Sum("debit"), credit=Sum("credit"))
        .order_by("main_account__number")
    )
    result = []
    for row in rows:
        debit = row["debit"] or ZERO
        credit = row["credit"] or ZERO
        result.append({**row, "debit": debit, "credit": credit, "net_debit": debit - credit})
    return result


def trial_balance(company, start_date=None, end_date=None):
    rows = account_balances(company, start_date, end_date)
    total_debit = sum((r["debit"] for r in rows), ZERO)
    total_credit = sum((r["credit"] for r in rows), ZERO)
    return {"rows": rows, "total_debit": total_debit, "total_credit": total_credit, "balanced": total_debit == total_credit}


def profit_and_loss(company, start_date, end_date):
    rows = account_balances(company, start_date, end_date)
    revenue, expenses = [], []
    for row in rows:
        if row["main_account__account_type"] == MainAccount.AccountType.REVENUE:
            amount = row["credit"] - row["debit"]
            revenue.append({**row, "amount": amount})
        elif row["main_account__account_type"] == MainAccount.AccountType.EXPENSE:
            amount = row["debit"] - row["credit"]
            expenses.append({**row, "amount": amount})
    total_revenue = sum((r["amount"] for r in revenue), ZERO)
    total_expenses = sum((r["amount"] for r in expenses), ZERO)
    return {"revenue": revenue, "expenses": expenses, "total_revenue": total_revenue, "total_expenses": total_expenses, "net_profit": total_revenue - total_expenses}


def balance_sheet(company, as_of_date):
    rows = account_balances(company, None, as_of_date)
    assets, liabilities, equity = [], [], []
    current_earnings = ZERO
    for row in rows:
        account_type = row["main_account__account_type"]
        if account_type == MainAccount.AccountType.ASSET:
            assets.append({**row, "amount": row["debit"] - row["credit"]})
        elif account_type == MainAccount.AccountType.LIABILITY:
            liabilities.append({**row, "amount": row["credit"] - row["debit"]})
        elif account_type == MainAccount.AccountType.EQUITY:
            equity.append({**row, "amount": row["credit"] - row["debit"]})
        elif account_type == MainAccount.AccountType.REVENUE:
            current_earnings += row["credit"] - row["debit"]
        elif account_type == MainAccount.AccountType.EXPENSE:
            current_earnings -= row["debit"] - row["credit"]
    total_assets = sum((r["amount"] for r in assets), ZERO)
    total_liabilities = sum((r["amount"] for r in liabilities), ZERO)
    total_equity = sum((r["amount"] for r in equity), ZERO) + current_earnings
    return {
        "assets": assets, "liabilities": liabilities, "equity": equity,
        "current_earnings": current_earnings, "total_assets": total_assets,
        "total_liabilities": total_liabilities, "total_equity": total_equity,
        "total_liabilities_equity": total_liabilities + total_equity,
        "balanced": total_assets == total_liabilities + total_equity,
    }


def monthly_activity(company, start_date=None, end_date=None):
    """Revenue and expense by month for dashboards."""
    qs = JournalLine.objects.filter(
        journal__company=company,
        journal__status__in=[Journal.Status.POSTED, Journal.Status.REVERSED],
    ).select_related("journal", "main_account")
    if start_date:
        qs = qs.filter(journal__date__gte=start_date)
    if end_date:
        qs = qs.filter(journal__date__lte=end_date)
    buckets = defaultdict(lambda: {"revenue": ZERO, "expense": ZERO})
    for line in qs:
        key = line.journal.date.strftime("%Y-%m")
        if line.main_account.account_type == MainAccount.AccountType.REVENUE:
            buckets[key]["revenue"] += line.credit - line.debit
        elif line.main_account.account_type == MainAccount.AccountType.EXPENSE:
            buckets[key]["expense"] += line.debit - line.credit
    return dict(sorted(buckets.items()))
