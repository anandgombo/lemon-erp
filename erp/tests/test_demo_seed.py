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
        pages = (
            "/", "/search/?q=PO-0001", "/finance/accounts/", "/finance/journals/", "/finance/trial-balance/",
            "/finance/profit-loss/", "/finance/balance-sheet/", "/finance/periods/", "/audit-log/",
            "/procurement/vendors/", "/procurement/requisitions/", "/procurement/rfqs/", "/procurement/orders/",
            "/procurement/receipts/", "/procurement/invoices/", "/procurement/payments/",
            "/inventory/warehouses/", "/inventory/on-hand/", "/inventory/products/", "/inventory/transactions/",
            "/inventory/transfers/", "/inventory/adjustments/new/", "/inventory/reservations/",
            "/sales/customers/", "/sales/quotations/", "/sales/orders/", "/sales/invoices/", "/sales/payments/",
            "/manufacturing/boms/", "/manufacturing/routes/", "/manufacturing/orders/",
            "/workflow/approvals/", "/workflow/history/", "/reports/", "/reports/receivables/", "/reports/payables/",
            "/reports/stock-valuation/", "/reports/purchase-sales/",
            "/api/docs/", "/api/schema/", "/api/products/", "/api/purchase-orders/", "/api/reports/summary/",
        )
        for path in pages:
            response = self.client.get(path, HTTP_HOST="localhost")
            self.assertEqual(response.status_code, 200, path)
        # Detail pages for demo documents.
        po = PurchaseOrder.objects.filter(company=company).first()
        order = SalesOrder.objects.filter(company=company).first()
        production = ProductionOrder.objects.filter(company=company).first()
        bom = BOM.objects.filter(company=company).first()
        for path in (f"/procurement/orders/{po.pk}/", f"/procurement/orders/{po.pk}/receive/", f"/procurement/orders/{po.pk}/invoice/",
                     f"/sales/orders/{order.pk}/", f"/manufacturing/orders/{production.pk}/", f"/manufacturing/boms/{bom.pk}/"):
            response = self.client.get(path, HTTP_HOST="localhost")
            self.assertEqual(response.status_code, 200, path)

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
