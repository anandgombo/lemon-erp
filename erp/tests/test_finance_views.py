from datetime import date
from decimal import Decimal

from django.test import TestCase
from django.urls import reverse

from erp.models import AccountingPeriod, Company, FiscalYear, Journal, MainAccount, User
from erp.services.finance import post_journal, reverse_journal, save_journal, trial_balance


class FinanceFlowTests(TestCase):
    def setUp(self):
        self.company = Company.objects.create(code="FIN", name="Finance Test Co")
        self.user = User.objects.create_superuser(username="finance", email="finance@example.com", password="testpass123")
        self.user.companies.add(self.company)
        self.client.force_login(self.user)
        self.fy = FiscalYear.objects.create(company=self.company, code="FY2026", start_date=date(2026, 1, 1), end_date=date(2026, 12, 31))
        AccountingPeriod.objects.create(company=self.company, fiscal_year=self.fy, number=1, name="January 2026", start_date=date(2026, 1, 1), end_date=date(2026, 12, 31))
        self.cash = MainAccount.objects.create(company=self.company, number="1000", name="Cash", account_type=MainAccount.AccountType.ASSET, system_role=MainAccount.SystemRole.CASH)
        self.sales = MainAccount.objects.create(company=self.company, number="4000", name="Sales Revenue", account_type=MainAccount.AccountType.REVENUE, system_role=MainAccount.SystemRole.SALES)

    def _journal(self, lines):
        return save_journal(self.company, self.user, {"name": "Test journal", "journal_type": "general", "date": date(2026, 1, 15), "reference": "TEST-1", "description": "Smoke test"}, lines)

    def test_balanced_journal_posts_and_reverses(self):
        journal = self._journal([
            {"account": self.cash.pk, "description": "Cash received", "debit": Decimal("500.00"), "credit": Decimal("0")},
            {"account": self.sales.pk, "description": "Sales", "debit": Decimal("0"), "credit": Decimal("500.00")},
        ])
        self.assertEqual(journal.status, Journal.Status.DRAFT)
        journal.status = Journal.Status.APPROVED
        journal.save(update_fields=["status"])
        post_journal(journal, self.user)
        journal.refresh_from_db()
        self.assertEqual(journal.status, Journal.Status.POSTED)

        report = trial_balance(self.company, date(2026, 1, 1), date(2026, 12, 31))
        self.assertTrue(report["balanced"])
        self.assertEqual(report["total_debit"], Decimal("500.00"))

        reversal = reverse_journal(journal, date(2026, 1, 16), self.user)
        journal.refresh_from_db()
        self.assertEqual(journal.status, Journal.Status.REVERSED)
        self.assertEqual(reversal.status, Journal.Status.POSTED)

    def test_unbalanced_journal_is_rejected_by_service(self):
        with self.assertRaises(Exception):
            self._journal([
                {"account": self.cash.pk, "description": "Cash", "debit": Decimal("500.00"), "credit": Decimal("0")},
                {"account": self.sales.pk, "description": "Sales", "debit": Decimal("0"), "credit": Decimal("400.00")},
            ])

    def test_finance_screens_render(self):
        for name in ("finance_accounts", "finance_journals", "finance_trial_balance", "finance_profit_loss", "finance_balance_sheet", "finance_periods"):
            response = self.client.get(reverse(name))
            self.assertEqual(response.status_code, 200, name)

    def test_journal_create_view(self):
        response = self.client.post(reverse("finance_journal_create"), {
            "name": "View journal", "date": "2026-01-15", "journal_type": "general", "reference": "VIEW-1", "description": "Created from view",
            "account": [str(self.cash.pk), str(self.sales.pk)], "description": ["Cash", "Sales"],
            "debit": ["750.00", "0"], "credit": ["0", "750.00"],
        })
        self.assertEqual(response.status_code, 302)
        journal = Journal.objects.get(company=self.company)
        self.assertEqual(journal.status, Journal.Status.DRAFT)
        self.assertEqual(journal.lines.count(), 2)

