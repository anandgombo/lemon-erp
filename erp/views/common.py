from functools import wraps

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError
from django.shortcuts import redirect, render
from django.urls import reverse


def require_perm(*codes):
    """Require a company and all listed ERP permission codes (any one of a tuple per argument)."""
    def decorator(view):
        @login_required
        @wraps(view)
        def wrapper(request, *args, **kwargs):
            if request.company is None:
                messages.error(request, "Your account has no active company. Ask an administrator to assign one.")
                return redirect("company_select")
            for code in codes:
                options = code if isinstance(code, (tuple, list)) else (code,)
                if not any(request.user.has_erp_perm(option) for option in options):
                    raise PermissionDenied("You do not have permission for this module.")
            return view(request, *args, **kwargs)
        return wrapper
    return decorator


def view_error(request, exc, redirect_to=None):
    if isinstance(exc, ValidationError):
        text = "; ".join(exc.messages) if hasattr(exc, "messages") else str(exc)
        messages.error(request, text)
    elif isinstance(exc, IntegrityError):
        messages.error(request, "That change conflicts with existing data or a uniqueness rule. Check the values and try again.")
    else:
        raise exc
    if redirect_to:
        return redirect(redirect_to)
    return redirect(request.path)


class FormErrorMixin:
    """Render a bound form or formset page, converting save errors into messages."""

    def form_failure(self, request, message, template, context):
        messages.error(request, message)
        return render(request, template, context)
