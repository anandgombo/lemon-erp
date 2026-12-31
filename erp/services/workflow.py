from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from erp.models import (
    Journal, PurchaseOrder, PurchaseRequisition, VendorInvoice, Workflow, WorkflowApproval,
)
from erp.services.audit import log_audit

TRANSACTION_CONFIG = {
    Workflow.TransactionType.PURCHASE_REQUISITION: {
        "model": PurchaseRequisition, "label": "Purchase Requisition", "open": "In Review", "approved": "Approved",
        "rejected": "Rejected", "submittable": {"Draft", "Rejected"},
    },
    Workflow.TransactionType.PURCHASE_ORDER: {
        "model": PurchaseOrder, "label": "Purchase Order", "open": "In Review", "approved": "Confirmed",
        "rejected": "Rejected", "submittable": {"Draft", "Rejected"},
    },
    Workflow.TransactionType.VENDOR_INVOICE: {
        "model": VendorInvoice, "label": "Vendor Invoice", "open": "Pending Approval", "approved": "Approved",
        "rejected": "Rejected", "submittable": {"Matched", "Rejected"},
    },
    Workflow.TransactionType.JOURNAL: {
        "model": Journal, "label": "General Journal", "open": "In Review", "approved": "Approved",
        "rejected": "Rejected", "submittable": {"Draft", "Rejected"},
    },
}


def _config(transaction_type):
    config = TRANSACTION_CONFIG.get(transaction_type)
    if not config:
        raise ValidationError("Unsupported workflow transaction type.")
    return config


def _can_access_company(user, company_id):
    return bool(user and user.is_authenticated and user.is_active and user.can_access_company(company_id))


def approval_eligibility(approval, user):
    """Return (allowed, reason). Enforces assignment, company access and maker-checker separation."""
    if not user or not user.is_authenticated:
        return False, "Sign in to approve."
    if not _can_access_company(user, approval.company_id):
        return False, "You do not have access to this company."
    if approval.assigned_to_id:
        if approval.assigned_to_id != user.id:
            return False, f"This step is assigned to {approval.assigned_to.get_username()}."
    elif approval.assigned_role_id:
        if user.role_id != approval.assigned_role_id:
            return False, f"This step requires the {approval.assigned_role.name} role."
    else:
        return False, "This approval step has no assigned approver."
    if approval.requested_by_id == user.id:
        return False, "You cannot approve a request you submitted."
    if approval.status != WorkflowApproval.Status.PENDING:
        return False, "This approval step is not awaiting your decision."
    return True, ""


def submit_for_workflow(obj, transaction_type, user, comments=""):
    """Start a new approval cycle (or a new cycle after rejection)."""
    if getattr(obj, "company", None) is None:
        raise ValidationError("Transaction has no company.")
    if not _can_access_company(user, obj.company_id):
        raise ValidationError("You do not have access to this company.")
    with transaction.atomic():
        config = _config(transaction_type)
        status_field = obj._meta.get_field("status")
        valid_values = {choice[0] for choice in status_field.choices}
        if obj.status not in config["submittable"]:
            raise ValidationError("This transaction cannot be submitted in its current status.")
        workflow = Workflow.objects.filter(company=obj.company, transaction_type=transaction_type, is_active=True).prefetch_related("levels__role", "levels__specific_user").first()
        if not workflow:
            raise ValidationError(f"No active workflow is configured for {config['label']}.")
        levels = list(workflow.levels.all())
        if not levels:
            raise ValidationError(f"Workflow '{workflow.name}' has no approval levels.")
        previous = WorkflowApproval.objects.filter(company=obj.company, transaction_type=transaction_type, object_id=obj.pk).order_by("-cycle").first()
        cycle = (previous.cycle if previous else 0) + 1
        created = []
        for index, level in enumerate(levels):
            step = WorkflowApproval.objects.create(
                company=obj.company, workflow=workflow, transaction_type=transaction_type, object_id=obj.pk,
                object_number=obj.number, cycle=cycle, level_number=level.level_number, level_name=level.name,
                assigned_role=level.role, assigned_to=level.specific_user, requested_by=user,
                status=WorkflowApproval.Status.PENDING if index == 0 else WorkflowApproval.Status.WAITING,
                comments=comments[:2000] if index == 0 else "",
            )
            created.append(step)
        obj.status = config["open"]
        obj.save(update_fields=["status"])
        log_audit(obj.company, user, "SUBMIT", config["label"], f"Submitted {obj.number} for approval (cycle {cycle}, {len(created)} level(s))", entity_id=obj.pk, metadata={"cycle": cycle, "workflow": workflow.name})
        return created


def approve_step(approval, user, comments=""):
    """Approve the current level and either activate the next level or approve the transaction."""
    with transaction.atomic():
        approval = WorkflowApproval.objects.select_for_update().select_related("workflow", "assigned_role", "assigned_to", "company").get(pk=approval.pk)
        allowed, reason = approval_eligibility(approval, user)
        if not allowed:
            raise ValidationError(reason)
        config = _config(approval.transaction_type)
        model = config["model"]
        obj = model.objects.select_for_update().get(pk=approval.object_id)
        if obj.status != config["open"]:
            raise ValidationError("Transaction is no longer awaiting approval.")
        creator_id = getattr(obj, "created_by_id", None) or getattr(obj, "requested_by_id", None)
        if creator_id and creator_id == user.id:
            raise ValidationError("You cannot approve a transaction you created (maker-checker separation).")
        if WorkflowApproval.objects.filter(company=approval.company, transaction_type=approval.transaction_type, object_id=approval.object_id, cycle=approval.cycle, status=WorkflowApproval.Status.APPROVED, acted_by=user).exists():
            raise ValidationError("You have already approved a previous level of this transaction.")
        approval.status = WorkflowApproval.Status.APPROVED
        approval.comments = (comments or "")[:2000]
        approval.rejection_reason = ""
        approval.acted_by = user
        approval.acted_at = timezone.now()
        approval.save()
        next_step = WorkflowApproval.objects.filter(
            company=approval.company, transaction_type=approval.transaction_type, object_id=approval.object_id,
            cycle=approval.cycle, status=WorkflowApproval.Status.WAITING,
        ).order_by("level_number").first()
        if next_step is not None:
            next_step.status = WorkflowApproval.Status.PENDING
            next_step.save(update_fields=["status"])
            log_audit(obj.company, user, "APPROVE", config["label"], f"Approved level {approval.level_number} of {obj.number}; next level activated", entity_id=obj.pk, metadata={"step_id": approval.pk, "cycle": approval.cycle})
        else:
            obj.status = config["approved"]
            update_fields = ["status"]
            now = timezone.now()
            if hasattr(obj, "approved_by_id"):
                obj.approved_by = user
                obj.approved_at = now
                update_fields += ["approved_by", "approved_at"]
            elif hasattr(obj, "approved_at"):
                obj.approved_at = now
                update_fields += ["approved_at"]
            if hasattr(obj, "confirmed_by_id"):
                obj.confirmed_by = user
                obj.confirmed_at = now
                update_fields += ["confirmed_by", "confirmed_at"]
            obj.save(update_fields=update_fields)
            log_audit(obj.company, user, "APPROVE", config["label"], f"Final approval granted for {obj.number} by {user.get_username()}", entity_id=obj.pk, metadata={"step_id": approval.pk, "cycle": approval.cycle})
        return approval


def approve_step_safe(*args, **kwargs):
    return approve_step(*args, **kwargs)


def reject_step(approval, user, reason):
    if not reason or not reason.strip():
        raise ValidationError("A rejection reason is required.")
    with transaction.atomic():
        approval = WorkflowApproval.objects.select_for_update().select_related("workflow", "assigned_role", "assigned_to", "company").get(pk=approval.pk)
        allowed, message = approval_eligibility(approval, user)
        if not allowed:
            raise ValidationError(message)
        config = _config(approval.transaction_type)
        obj = config["model"].objects.select_for_update().get(pk=approval.object_id)
        approval.status = WorkflowApproval.Status.REJECTED
        approval.comments = (approval.comments + f"\n{user.get_username()}: {reason}" if approval.comments else f"{user.get_username()}: {reason}")[:2000]
        approval.rejection_reason = reason.strip()[:2000]
        approval.acted_by = user
        approval.acted_at = timezone.now()
        approval.save()
        WorkflowApproval.objects.filter(
            company=approval.company, transaction_type=approval.transaction_type, object_id=approval.object_id,
            cycle=approval.cycle, status__in=[WorkflowApproval.Status.WAITING, WorkflowApproval.Status.PENDING],
        ).exclude(pk=approval.pk).update(status=WorkflowApproval.Status.CANCELLED)
        obj.status = config["rejected"]
        obj.save(update_fields=["status"])
        log_audit(obj.company, user, "REJECT", config["label"], f"Rejected {obj.number} at level {approval.level_number}: {reason}", entity_id=obj.pk, metadata={"step_id": approval.pk, "cycle": approval.cycle})
        return approval


def pending_approvals(user, company=None):
    """Pending approval steps the user is actually eligible to act on."""
    if not user or not user.is_authenticated:
        return WorkflowApproval.objects.none()
    company_ids = [company.id] if company is not None else list(user.accessible_companies().values_list("id", flat=True))
    role_ids = [user.role_id] if user.role_id else []
    qs = WorkflowApproval.objects.filter(
        company_id__in=company_ids, status=WorkflowApproval.Status.PENDING,
    ).filter(
        models_q_for_user(user, role_ids)
    ).exclude(requested_by=user).select_related("workflow", "assigned_role", "assigned_to", "company")
    return qs


def models_q_for_user(user, role_ids):
    from django.db.models import Q

    return Q(assigned_to=user) | Q(assigned_to__isnull=True, assigned_role_id__in=role_ids)


def current_approvals(obj, transaction_type):
    latest = WorkflowApproval.objects.filter(company=obj.company, transaction_type=transaction_type, object_id=obj.pk).order_by("-cycle").first()
    if not latest:
        return WorkflowApproval.objects.none()
    return WorkflowApproval.objects.filter(company=obj.company, transaction_type=transaction_type, object_id=obj.pk, cycle=latest.cycle).select_related("assigned_role", "assigned_to", "acted_by", "requested_by").order_by("level_number")


def approval_history(obj, transaction_type):
    return WorkflowApproval.objects.filter(company=obj.company, transaction_type=transaction_type, object_id=obj.pk).select_related("assigned_role", "assigned_to", "acted_by", "requested_by").order_by("-cycle", "level_number")
