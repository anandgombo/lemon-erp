import os
from datetime import date
from decimal import Decimal

from django.core.management.base import BaseCommand
from django.db import transaction

from erp.models import AccountingPeriod, Company, FiscalYear, MainAccount, Permission, Role, User
from erp.services.demo_data import seed_demo_data


PERMISSIONS = [
    ("core.audit", "View audit trail", "core"),
    ("finance.view", "View finance", "finance"),
    ("finance.manage", "Manage finance", "finance"),
    ("procurement.view", "View procurement", "procurement"),
    ("procurement.manage", "Manage procurement", "procurement"),
    ("inventory.view", "View inventory", "inventory"),
    ("inventory.manage", "Manage inventory", "inventory"),
    ("sales.view", "View sales", "sales"),
    ("sales.manage", "Manage sales", "sales"),
    ("manufacturing.view", "View manufacturing", "manufacturing"),
    ("manufacturing.manage", "Manage manufacturing", "manufacturing"),
    ("workflow.view", "View approvals", "workflow"),
    ("workflow.manage", "Act on approvals", "workflow"),
    ("reports.view", "View reports", "reports"),
]

ACCOUNTS = [
    ("1000", "Cash", MainAccount.AccountType.ASSET, MainAccount.SystemRole.CASH),
    ("1010", "Bank", MainAccount.AccountType.ASSET, MainAccount.SystemRole.BANK),
    ("1200", "Accounts Receivable", MainAccount.AccountType.ASSET, MainAccount.SystemRole.AR),
    ("1300", "Inventory", MainAccount.AccountType.ASSET, MainAccount.SystemRole.INVENTORY),
    ("1350", "Work in Process", MainAccount.AccountType.ASSET, MainAccount.SystemRole.WIP),
    ("1400", "Goods Received Not Invoiced", MainAccount.AccountType.LIABILITY, MainAccount.SystemRole.GRNI),
    ("1500", "Input Tax Recoverable", MainAccount.AccountType.ASSET, MainAccount.SystemRole.INPUT_TAX),
    ("2100", "Accounts Payable", MainAccount.AccountType.LIABILITY, MainAccount.SystemRole.AP),
    ("2200", "Tax Payable", MainAccount.AccountType.LIABILITY, MainAccount.SystemRole.TAX_PAYABLE),
    ("3000", "Share Capital", MainAccount.AccountType.EQUITY, MainAccount.SystemRole.SHARE_CAPITAL),
    ("3100", "Retained Earnings", MainAccount.AccountType.EQUITY, MainAccount.SystemRole.RETAINED_EARNINGS),
    ("4000", "Sales Revenue", MainAccount.AccountType.REVENUE, MainAccount.SystemRole.SALES),
    ("5000", "Cost of Goods Sold", MainAccount.AccountType.EXPENSE, MainAccount.SystemRole.COGS),
    ("5100", "Purchase Price Variance", MainAccount.AccountType.EXPENSE, MainAccount.SystemRole.PRICE_VARIANCE),
    ("5200", "Production Cost Absorption", MainAccount.AccountType.EXPENSE, MainAccount.SystemRole.PRODUCTION_ABSORPTION),
    ("6000", "Operating Expenses", MainAccount.AccountType.EXPENSE, MainAccount.SystemRole.EXPENSE),
]


class Command(BaseCommand):
    help = "Create a demo legal entity, roles, superuser, fiscal calendar and chart of accounts."

    @transaction.atomic
    def handle(self, *args, **options):
        perms = []
        for code, name, module in PERMISSIONS:
            perm, _ = Permission.objects.get_or_create(code=code, defaults={"name": name, "module": module})
            perms.append(perm)

        admin_role, _ = Role.objects.get_or_create(code="super_admin", defaults={"name": "Super Admin", "is_system": True})
        admin_role.permissions.set(perms)

        company, _ = Company.objects.get_or_create(code="LEMON", defaults={"name": "Lemon Industries Pvt. Ltd.", "legal_name": "Lemon Industries Private Limited", "currency": "INR"})

        username = os.getenv("DEMO_ADMIN_USERNAME", "admin")
        password = os.getenv("DEMO_ADMIN_PASSWORD") or "admin123"
        user, created = User.objects.get_or_create(username=username, defaults={"email": "admin@lemonerp.local", "first_name": "Demo", "last_name": "Administrator"})
        if created:
            user.set_password(password)
        user.is_staff = True
        user.is_superuser = True
        user.role = admin_role
        user.current_company = company
        user.save()
        user.companies.add(company)

        fy, _ = FiscalYear.objects.get_or_create(company=company, code="FY2026", defaults={"start_date": date(2026, 1, 1), "end_date": date(2026, 12, 31)})
        for month in range(1, 13):
            start = date(2026, month, 1)
            end = date(2026, month + 1, 1) - __import__("datetime").timedelta(days=1) if month < 12 else date(2026, 12, 31)
            AccountingPeriod.objects.get_or_create(company=company, fiscal_year=fy, number=month, defaults={"name": start.strftime("%B %Y"), "start_date": start, "end_date": end})

        for number, name, account_type, role in ACCOUNTS:
            MainAccount.objects.get_or_create(company=company, number=number, defaults={"name": name, "account_type": account_type, "system_role": role})

        seed_demo_data(company, user, password, self.stdout)
        self.stdout.write(self.style.SUCCESS(f"Demo data ready: company LEMON, user {username}"))
