from django.urls import path
from rest_framework.routers import DefaultRouter

from erp.api import views

router = DefaultRouter()
router.register("products", views.ProductViewSet, basename="api-products")
router.register("vendors", views.VendorViewSet, basename="api-vendors")
router.register("customers", views.CustomerViewSet, basename="api-customers")
router.register("warehouses", views.WarehouseViewSet, basename="api-warehouses")
router.register("inventory/transactions", views.InventoryTransactionViewSet, basename="api-inventory-transactions")
router.register("inventory/reservations", views.InventoryReservationViewSet, basename="api-inventory-reservations")
router.register("purchase-requisitions", views.PurchaseRequisitionViewSet, basename="api-purchase-requisitions")
router.register("purchase-orders", views.PurchaseOrderViewSet, basename="api-purchase-orders")
router.register("product-receipts", views.ProductReceiptViewSet, basename="api-product-receipts")
router.register("vendor-invoices", views.VendorInvoiceViewSet, basename="api-vendor-invoices")
router.register("sales-orders", views.SalesOrderViewSet, basename="api-sales-orders")
router.register("customer-invoices", views.CustomerInvoiceViewSet, basename="api-customer-invoices")
router.register("journals", views.JournalViewSet, basename="api-journals")
router.register("boms", views.BOMViewSet, basename="api-boms")
router.register("production-orders", views.ProductionOrderViewSet, basename="api-production-orders")

urlpatterns = [
    path("reports/summary/", views.reports_summary, name="api-reports-summary"),
] + router.urls
