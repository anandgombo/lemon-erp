from django.utils.functional import SimpleLazyObject

from erp.models import Company


class CompanyMiddleware:
    """Resolve the active legal entity for the signed-in user and store it on the request."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        request.company = SimpleLazyObject(lambda: self._resolve(request))
        return self.get_response(request)

    @staticmethod
    def _resolve(request):
        user = getattr(request, "user", None)
        if not user or not user.is_authenticated:
            return None
        if user.is_superuser:
            allowed = Company.objects.filter(is_active=True)
        else:
            allowed = user.companies.filter(is_active=True)
        requested_id = request.session.get("company_id")
        if requested_id:
            company = allowed.filter(pk=requested_id).first()
            if company:
                return company
            request.session.pop("company_id", None)
        company = None
        if user.current_company_id:
            company = allowed.filter(pk=user.current_company_id).first()
        return company or allowed.order_by("name").first()
