from erp.models import AuditLog


def log_audit(company, user, action, entity_type, description, *, entity_id="", metadata=None, request=None):
    """Persist an audit event without ever including credentials or secrets."""
    ip_address = None
    if request is not None:
        forwarded = request.META.get("HTTP_X_FORWARDED_FOR", "")
        ip_address = forwarded.split(",")[0].strip() if forwarded else request.META.get("REMOTE_ADDR")
    if hasattr(user, "pk") and not getattr(user, "is_authenticated", False):
        user = None
    if getattr(user, "is_anonymous", False):
        user = None
    return AuditLog.objects.create(
        company=company,
        user=user,
        action=action,
        entity_type=entity_type[:60],
        entity_id=str(entity_id or "")[:40],
        description=description[:300],
        metadata=metadata or {},
        ip_address=ip_address,
    )
