from io import StringIO

from django.core.management import call_command
from django.test import TestCase

from erp.models import Company, Permission, Role, User

READ_PAGES = (
    "/", "/finance/periods/", "/finance/accounts/", "/finance/journals/", "/finance/trial-balance/",
    "/finance/profit-loss/", "/finance/balance-sheet/", "/procurement/vendors/", "/procurement/requisitions/",
    "/procurement/rfqs/", "/procurement/orders/", "/procurement/receipts/", "/procurement/invoices/",
    "/procurement/payments/", "/inventory/warehouses/", "/inventory/on-hand/", "/inventory/products/",
    "/inventory/transactions/", "/inventory/transfers/", "/inventory/reservations/", "/sales/customers/",
    "/sales/quotations/", "/sales/orders/", "/sales/invoices/", "/sales/payments/", "/manufacturing/boms/",
    "/manufacturing/routes/", "/manufacturing/orders/", "/workflow/approvals/", "/workflow/history/",
    "/reports/", "/reports/receivables/", "/reports/payables/", "/reports/stock-valuation/", "/reports/purchase-sales/",
)

MANAGE_FORMS = (
    "/finance/accounts/new/", "/procurement/vendors/new/", "/procurement/orders/new/",
    "/inventory/warehouses/new/", "/inventory/products/new/", "/sales/customers/new/",
    "/sales/orders/new/", "/manufacturing/boms/new/", "/manufacturing/orders/new/",
)


class RoleAccessTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("seed_demo", stdout=StringIO())
        cls.company = Company.objects.get(code="LEMON")

    def make_user(self, username, codes):
        role = Role.objects.create(code=username, name=username)
        role.permissions.set(Permission.objects.filter(code__in=codes))
        user = User.objects.create_user(username=username, password="test-pass-123", role=role)
        user.companies.add(self.company)
        return user

    def test_view_only_role_can_open_every_module(self):
        viewer = self.make_user("viewer", [c for c in Permission.objects.values_list("code", flat=True) if c.endswith(".view")])
        self.client.force_login(viewer)
        for path in READ_PAGES:
            response = self.client.get(path)
            self.assertEqual(response.status_code, 200, path)

    def test_view_only_role_cannot_open_manage_forms(self):
        viewer = self.make_user("viewer2", [c for c in Permission.objects.values_list("code", flat=True) if c.endswith(".view")])
        self.client.force_login(viewer)
        for path in MANAGE_FORMS:
            self.assertEqual(self.client.get(path).status_code, 403, path)

    def test_manage_only_role_can_still_read_and_write(self):
        manager = self.make_user("invmanager", ["inventory.manage"])
        self.client.force_login(manager)
        self.assertEqual(self.client.get("/inventory/products/").status_code, 200)
        self.assertEqual(self.client.get("/inventory/products/new/").status_code, 200)
        self.assertEqual(self.client.get("/sales/orders/").status_code, 403)

    def test_user_without_permissions_is_denied(self):
        plain = self.make_user("plain", [])
        self.client.force_login(plain)
        for path in ("/finance/accounts/", "/procurement/vendors/", "/inventory/products/", "/sales/customers/",
                     "/manufacturing/boms/", "/reports/"):
            self.assertEqual(self.client.get(path).status_code, 403, path)
