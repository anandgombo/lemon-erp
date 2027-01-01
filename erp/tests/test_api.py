from django.test import TestCase
from django.urls import reverse

from erp.models import Company, Permission, Product, ProductCategory, Role, UnitOfMeasure, User


class APITests(TestCase):
    def setUp(self):
        self.company_a = Company.objects.create(code="APIA", name="API Company A")
        self.company_b = Company.objects.create(code="APIB", name="API Company B")
        for company in (self.company_a, self.company_b):
            uom = UnitOfMeasure.objects.create(company=company, code="PCS", name="Pieces")
            category = ProductCategory.objects.create(company=company, code="GEN", name="General")
            Product.objects.create(company=company, code=f"{company.code}-ITEM", name="Test item", category=category, uom=uom, is_released=True)
        self.product_a = Product.objects.get(company=self.company_a)
        self.product_b = Product.objects.get(company=self.company_b)

        view_perm = Permission.objects.create(code="inventory.view", name="View inventory", module="inventory")
        self.role = Role.objects.create(code="api_viewer", name="API Viewer")
        self.role.permissions.add(view_perm)
        self.user = User.objects.create_user(username="api_user", password="testpass123", role=self.role)
        self.user.companies.add(self.company_a)
        self.user.current_company = self.company_a
        self.user.save()
        self.admin = User.objects.create_superuser(username="api_admin", email="admin@example.com", password="testpass123")

    def test_docs_and_schema_are_available(self):
        self.assertEqual(self.client.get(reverse("swagger-ui")).status_code, 200)
        schema = self.client.get(reverse("api_schema"))
        self.assertEqual(schema.status_code, 200)
        body = schema.content.decode()
        self.assertIn("/api/products/", body)
        self.assertIn("/api/purchase-orders/", body)
        self.assertIn("/api/reports/summary/", body)

    def test_products_are_scoped_to_the_users_company(self):
        self.client.force_login(self.user)
        response = self.client.get("/api/products/")
        self.assertEqual(response.status_code, 200)
        codes = [row["code"] for row in response.json()["results"]]
        self.assertEqual(codes, ["APIA-ITEM"])
        self.assertEqual(self.client.get(f"/api/products/{self.product_b.pk}/").status_code, 404)
        self.assertEqual(self.client.get(f"/api/products/{self.product_a.pk}/").status_code, 200)

    def test_module_permission_is_enforced(self):
        self.client.force_login(self.user)
        self.assertEqual(self.client.get("/api/products/").status_code, 200)
        self.assertEqual(self.client.get("/api/vendors/").status_code, 403)
        self.assertEqual(self.client.get("/api/reports/summary/").status_code, 403)

    def test_anonymous_api_access_is_refused(self):
        self.assertIn(self.client.get("/api/products/").status_code, (401, 403))

    def test_report_summary_available_to_authorised_user(self):
        self.client.force_login(self.admin)
        response = self.client.get("/api/reports/summary/")
        self.assertEqual(response.status_code, 200)
        self.assertIn("po_count", response.json())
