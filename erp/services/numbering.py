from django.db import transaction
from django.utils import timezone

from erp.models import NumberSequence

SEQUENCE_DEFAULTS = {
    "GJ": ("General Journal", "GJ-", 5),
    "PR": ("Purchase Requisition", "PR-", 4),
    "RFQ": ("Request for Quotation", "RFQ-", 4),
    "PO": ("Purchase Order", "PO-", 4),
    "GRN": ("Product Receipt", "GRN-", 4),
    "VI": ("Vendor Invoice", "VI-", 4),
    "VP": ("Vendor Payment", "VP-", 4),
    "SQ": ("Sales Quotation", "SQ-", 4),
    "SO": ("Sales Order", "SO-", 4),
    "PICK": ("Pick List", "PICK-", 4),
    "SHP": ("Shipment", "SHP-", 4),
    "SI": ("Customer Invoice", "SI-", 4),
    "CR": ("Customer Receipt", "CR-", 4),
    "TRF": ("Stock Transfer", "TRF-", 4),
    "PROD": ("Production Order", "PROD-", 4),
}


def next_number(company, code, *, prefix=None, padding=None, description="", reset_yearly=False):
    """Allocate a document number atomically. Must be called inside the caller's transaction."""
    with transaction.atomic():
        try:
            sequence = NumberSequence.objects.select_for_update().get(company=company, code=code)
        except NumberSequence.DoesNotExist:
            default = SEQUENCE_DEFAULTS.get(code, (description or code, f"{code}-", 4))
            sequence = NumberSequence.objects.create(
                company=company,
                code=code,
                description=description or default[0],
                prefix=prefix or default[1],
                padding=padding or default[2],
                reset_yearly=reset_yearly,
            )
        year = timezone.localdate().year
        if sequence.reset_yearly and sequence.last_reset_year and sequence.last_reset_year != year:
            sequence.next_number = 1
        if reset_yearly:
            sequence.last_reset_year = year
        number = f"{sequence.prefix}{sequence.next_number:0{sequence.padding}d}"
        sequence.next_number += 1
        sequence.save(update_fields=["next_number", "last_reset_year"])
    return number
