from django.contrib import messages
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.shortcuts import get_object_or_404, redirect, render

from erp.models import Workflow, WorkflowApproval
from erp.services.workflow import (
    approval_history, approve_step, pending_approvals, reject_step,
)
from erp.views.common import require_perm, view_error

READ = ("workflow.view", "workflow.manage")
MANAGE = "workflow.manage"


@require_perm(*READ)
def approvals(request):
    company = request.company
    pending = pending_approvals(request.user, company)
    history = WorkflowApproval.objects.filter(company=company, status__in=[WorkflowApproval.Status.APPROVED, WorkflowApproval.Status.REJECTED]).select_related("requested_by", "acted_by").order_by("-acted_at")[:12]
    workflows = Workflow.objects.filter(company=company, is_active=True).prefetch_related("levels__role", "levels__specific_user").order_by("transaction_type", "name")
    return render(request, "workflows/approvals.html", {"pending": pending, "history": history, "workflows": workflows})


@require_perm(MANAGE)
def approval_action(request, pk, action):
    company = request.company
    approval = get_object_or_404(WorkflowApproval.objects.select_related("workflow", "requested_by", "assigned_role"), pk=pk, company=company)
    if request.method == "POST":
        comments = (request.POST.get("comments") or "").strip()
        try:
            if action == "approve":
                approve_step(approval, request.user, comments=comments)
                messages.success(request, f"Step {approval.level_number} approved for {approval.object_number}; the transaction advances to the next step or is approved.")
            elif action == "reject":
                if not comments:
                    raise ValidationError("A rejection reason is required.")
                reject_step(approval, request.user, reason=comments)
                messages.warning(request, f"{approval.object_number} was rejected and returned to its owner.")
            else:
                return redirect("workflow_approvals")
        except ValidationError as exc:
            view_error(request, exc, "workflow_approvals")
    return redirect("workflow_approvals")


@require_perm(*READ)
def history(request):
    company = request.company
    qs = WorkflowApproval.objects.filter(company=company).select_related("workflow", "requested_by", "acted_by", "assigned_role").order_by("-created_at")
    tx_type = request.GET.get("type", "")
    status = request.GET.get("status", "")
    if tx_type:
        qs = qs.filter(transaction_type=tx_type)
    if status:
        qs = qs.filter(status=status)
    return render(request, "workflows/history.html", {
        "page_obj": Paginator(qs, 30).get_page(request.GET.get("page")), "tx_type": tx_type, "status": status,
        "types": WorkflowApproval.TransactionType.choices, "statuses": WorkflowApproval.Status.choices,
    })
