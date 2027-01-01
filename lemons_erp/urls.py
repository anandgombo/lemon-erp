from django.contrib import admin
from django.urls import include, path
from drf_spectacular.views import SpectacularAPIView, SpectacularRedocView, SpectacularSwaggerView
from rest_framework.permissions import AllowAny

docs_permissions = {"permission_classes": [AllowAny], "authentication_classes": []}

urlpatterns = [
    path("django-admin/", admin.site.urls),
    path("api/schema/", SpectacularAPIView.as_view(**docs_permissions), name="api_schema"),
    path("api/docs/", SpectacularSwaggerView.as_view(url_name="api_schema", **docs_permissions), name="swagger-ui"),
    path("api/redoc/", SpectacularRedocView.as_view(url_name="api_schema", **docs_permissions), name="redoc"),
    path("api/", include("erp.api.urls")),
    path("", include("erp.urls")),
]
