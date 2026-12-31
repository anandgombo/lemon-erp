from django import template

register = template.Library()

OK = {"Approved", "Confirmed", "Matched", "Received", "Picked", "Packed", "Shipped", "Invoiced", "Closed", "Completed", "Posted", "Paid", "Awarded", "Active", "Open"}
WARN = {"In Review", "Pending Approval", "Waiting", "In Progress", "Picking", "Draft", "Planned"}
DANGER = {"Rejected", "Cancelled", "Discrepancy", "Reversed", "Expired", "On Hold", "Inactive", "Void"}
INFO = {"Partially Received", "Partially Paid", "Reported", "Converted", "Sent", "Accepted", "Shortlisted"}


@register.filter
def status_class(value):
    text = str(value or "")
    if text in DANGER:
        return "st-danger"
    if text in WARN:
        return "st-warn"
    if text in OK:
        return "st-ok"
    if text in INFO:
        return "st-info"
    return "st-neutral"


@register.simple_tag(takes_context=True)
def querystring(context, **kwargs):
    query = context["request"].GET.copy()
    for key, value in kwargs.items():
        if value in (None, ""):
            query.pop(key, None)
        else:
            query[key] = value
    return query.urlencode()


@register.filter
def get_item(mapping, key):
    try:
        return mapping.get(key)
    except AttributeError:
        return None


@register.filter
def has_perm(user, code):
    return bool(user and user.is_authenticated and user.has_erp_perm(code))
