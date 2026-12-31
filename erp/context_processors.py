from django.db.models import F, Sum

from erp.models import InventoryTransaction, Product
from erp.services.workflow import pending_approvals


def erp_context(request):
    user = getattr(request, "user", None)
    if not user or not user.is_authenticated:
        return {}
    company = getattr(request, "company", None)
    modules = ["core", "finance", "procurement", "inventory", "sales", "manufacturing", "workflow", "reports"]
    nav = {module: any(user.has_erp_perm(f"{module}.{action}") for action in ("view",)) or user.has_erp_perm(f"{module}.manage") for module in modules}
    nav["manage"] = {module: user.has_erp_perm(f"{module}.manage") for module in ["core", "finance", "procurement", "inventory", "sales", "manufacturing", "workflow"]}
    context = {
        "nav": nav, "accessible_companies": user.accessible_companies(), "pending_count": 0, "notifications": [], "low_stock": [],
    }
    if company:
        pending = pending_approvals(user, company)
        context["pending_count"] = pending.count()
        context["notifications"] = list(pending.select_related("workflow")[:5])
        low = []
        if nav["inventory"]:
            rows = InventoryTransaction.objects.filter(company=company, product__reorder_point__gt=0).values("product__id", "product__code", "product__name", "product__reorder_point").annotate(on_hand=Sum("quantity_delta"))
            for row in rows.filter(on_hand__lte=F("product__reorder_point")):
                low.append(row)
        context["low_stock"] = low[:5]
    context["notification_count"] = context["pending_count"] + len(context["low_stock"])
    return context
