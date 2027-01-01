from io import StringIO

from django.core.management import call_command
from django.test import TestCase

from erp.models import (
    BOM, Company, Customer, Journal, Product, ProductionOrder, PurchaseOrder, SalesOrder, User, Vendor,
    WorkflowApproval,
)


class DemoSeedTests(TestCase):
    def test_seed_demo_creates_full_dataset_and_is_idempotent(self):
        output = StringIO()
        call_command("seed_demo", stdout=output)
        company = Company.objects.get(code="LEMON")

        self.assertEqual(Product.objects.filter(company=company).count(), 8)
        self.assertEqual(Vendor.objects.filter(company=company).count(), 3)
        self.assertEqual(Customer.objects.filter(company=company).count(), 3)
        self.assertEqual(PurchaseOrder.objects.filter(company=company).count(), 2)
        self.assertEqual(SalesOrder.objects.filter(company=company).count(), 3)
        self.assertEqual(BOM.objects.filter(company=company).count(), 1)
        self.assertEqual(ProductionOrder.objects.filter(company=company).count(), 1)
        self.assertTrue(Journal.objects.filter(company=company, status=Journal.Status.POSTED).exists())
        self.assertTrue(WorkflowApproval.objects.filter(company=company, status=WorkflowApproval.Status.PENDING).exists())
        self.assertEqual(User.objects.filter(username__in=["finance.manager", "procurement.manager"]).count(), 2)
        self.assertIn("Sample ERP data ready", output.getvalue())

        self.client.force_login(User.objects.get(username="admin"))
        for path in ("/", "/finance/journals/", "/finance/trial-balance/", "/audit-log/"):
            self.assertEqual(self.client.get(path).status_code, 200, path)

        counts = {
            "products": Product.objects.count(), "vendors": Vendor.objects.count(),
            "purchase_orders": PurchaseOrder.objects.count(), "sales_orders": SalesOrder.objects.count(),
            "journals": Journal.objects.count(), "approvals": WorkflowApproval.objects.count(),
        }
        call_command("seed_demo", stdout=StringIO())
        self.assertEqual(Product.objects.count(), counts["products"])
        self.assertEqual(Vendor.objects.count(), counts["vendors"])
        self.assertEqual(PurchaseOrder.objects.count(), counts["purchase_orders"])
        self.assertEqual(SalesOrder.objects.count(), counts["sales_orders"])
        self.assertEqual(Journal.objects.count(), counts["journals"])
        self.assertEqual(WorkflowApproval.objects.count(), counts["approvals"])
