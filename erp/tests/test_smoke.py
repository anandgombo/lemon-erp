from django.test import TestCase
from django.urls import reverse

from erp.models import Company, User


class SmokeTests(TestCase):
    def setUp(self):
        self.company = Company.objects.create(code="TEST", name="Test Company")
        self.user = User.objects.create_superuser(username="tester", email="tester@example.com", password="testpass123")
        self.user.companies.add(self.company)

    def test_login_page_renders(self):
        response = self.client.get(reverse("login"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Lemon ERP")

    def test_health_endpoint_is_public(self):
        response = self.client.get(reverse("health"))
        self.assertEqual(response.status_code, 200)
        self.assertJSONEqual(response.content, {"status": "ok", "service": "lemon-erp"})

    def test_root_requires_login(self):
        response = self.client.get(reverse("dashboard"))
        self.assertEqual(response.status_code, 302)
        self.assertIn(reverse("login"), response["Location"])

    def test_login_and_dashboard(self):
        response = self.client.post(reverse("login"), {"username": "tester", "password": "testpass123"})
        self.assertEqual(response.status_code, 302)
        response = self.client.get(reverse("dashboard"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Dashboard")
        self.assertContains(response, "Test Company")

    def test_company_select_renders(self):
        self.client.force_login(self.user)
        response = self.client.get(reverse("company_select"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Test Company")
