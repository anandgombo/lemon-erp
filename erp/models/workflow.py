from django.core.exceptions import ValidationError
from django.core.validators import MinValueValidator
from django.db import models
from django.db.models import Q

from .core import Company, Role


class Workflow(models.Model):
    class TransactionType(models.TextChoices):
        PURCHASE_REQUISITION = "purchase_requisition", "Purchase Requisition"
        PURCHASE_ORDER = "purchase_order", "Purchase Order"
        VENDOR_INVOICE = "vendor_invoice", "Vendor Invoice"
        JOURNAL = "journal", "General Journal"

    company = models.ForeignKey(Company, on_delete=models.CASCADE, related_name="workflows")
    name = models.CharField(max_length=120)
    transaction_type = models.CharField(max_length=30, choices=TransactionType.choices)
    description = models.TextField(blank=True)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["transaction_type", "name"]
        constraints = [
            models.UniqueConstraint(fields=["company", "transaction_type"], condition=Q(is_active=True), name="uniq_active_workflow_per_type"),
        ]

    def __str__(self):
        return f"{self.name} ({self.get_transaction_type_display()})"


class WorkflowLevel(models.Model):
    workflow = models.ForeignKey(Workflow, on_delete=models.CASCADE, related_name="levels")
    level_number = models.PositiveIntegerField(validators=[MinValueValidator(1)])
    name = models.CharField(max_length=100)
    role = models.ForeignKey(Role, null=True, blank=True, on_delete=models.PROTECT, related_name="workflow_levels")
    specific_user = models.ForeignKey("erp.User", null=True, blank=True, on_delete=models.PROTECT, related_name="workflow_levels")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["level_number"]
        constraints = [
            models.UniqueConstraint(fields=["workflow", "level_number"], name="uniq_workflow_level_number"),
            models.CheckConstraint(condition=Q(level_number__gte=1), name="workflow_level_number_positive"),
        ]

    def clean(self):
        if not self.role_id and not self.specific_user_id:
            raise ValidationError("Assign either a role or a specific approver.")
        if self.role_id and self.specific_user_id_id:
            raise ValidationError("Assign a role or a specific approver, not both.")

    def __str__(self):
        target = self.specific_user.get_username() if self.specific_user_id else (self.role.name if self.role_id else "Unassigned")
        return f"Level {self.level_number}: {self.name} ({target})"


class WorkflowApproval(models.Model):
    class Status(models.TextChoices):
        WAITING = "Waiting", "Waiting"
        PENDING = "Pending", "Pending"
        APPROVED = "Approved", "Approved"
        REJECTED = "Rejected", "Rejected"
        CANCELLED = "Cancelled", "Cancelled"

    company = models.ForeignKey(Company, on_delete=models.CASCADE, related_name="approvals")
    workflow = models.ForeignKey(Workflow, on_delete=models.PROTECT, related_name="approvals")
    transaction_type = models.CharField(max_length=30, choices=Workflow.TransactionType.choices)
    object_id = models.PositiveBigIntegerField()
    object_number = models.CharField(max_length=60)
    cycle = models.PositiveIntegerField(default=1)
    level_number = models.PositiveIntegerField()
    level_name = models.CharField(max_length=100)
    assigned_role = models.ForeignKey(Role, null=True, blank=True, on_delete=models.SET_NULL, related_name="approvals")
    assigned_to = models.ForeignKey("erp.User", null=True, blank=True, on_delete=models.SET_NULL, related_name="assigned_approvals")
    requested_by = models.ForeignKey("erp.User", null=True, on_delete=models.SET_NULL, related_name="requested_approvals")
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.WAITING)
    comments = models.TextField(blank=True)
    rejection_reason = models.TextField(blank=True)
    acted_by = models.ForeignKey("erp.User", null=True, blank=True, on_delete=models.SET_NULL, related_name="acted_approvals")
    acted_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["cycle", "level_number", "-created_at"]
        constraints = [
            models.UniqueConstraint(fields=["company", "transaction_type", "object_id", "cycle", "level_number"], name="uniq_approval_step_cycle"),
        ]
        indexes = [
            models.Index(fields=["company", "status", "assigned_role"]),
            models.Index(fields=["transaction_type", "object_id", "cycle"]),
        ]

    def __str__(self):
        return f"{self.object_number} L{self.level_number} ({self.status})"
