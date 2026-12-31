from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Sum
from django.utils import timezone

from erp.models import (
    InventoryReservation, InventoryTransaction, Product, StockTransfer, Warehouse, WarehouseLocation,
)
from erp.services.audit import log_audit
from erp.services.numbering import next_number

ZERO = Decimal("0.000")


def _check_product(product, warehouse, location=None, quantity=None):
    if not product.is_active or product.product_type != Product.ProductType.ITEM or not product.is_released:
        raise ValidationError(f"{product.code} is not a released inventory item.")
    if not warehouse.is_active:
        raise ValidationError(f"Warehouse {warehouse.code} is inactive.")
    if product.company_id != warehouse.company_id:
        raise ValidationError("Product and warehouse must belong to the same company.")
    if location is not None and location.warehouse_id != warehouse.id:
        raise ValidationError("Location does not belong to the selected warehouse.")
    if quantity is not None and quantity == 0:
        raise ValidationError("Quantity must not be zero.")


def physical_quantity(product, warehouse, location=None):
    qs = InventoryTransaction.objects.filter(company_id=product.company_id, product=product, warehouse=warehouse)
    if location is not None:
        qs = qs.filter(location=location)
    value = qs.aggregate(total=Sum("quantity_delta"))["total"]
    return value if value is not None else ZERO


def physical_by_location(product, warehouse):
    rows = (
        InventoryTransaction.objects.filter(company_id=product.company_id, product=product, warehouse=warehouse)
        .values("location_id", "location__code", "location__location_type")
        .annotate(quantity=Sum("quantity_delta"))
        .order_by("location__code")
    )
    return [{"location_id": r["location_id"], "code": r["location__code"] or "UNASSIGNED", "type": r["location__location_type"], "quantity": r["quantity"] or ZERO} for r in rows]


def reserved_quantity(product, warehouse, exclude_reservation_id=None):
    qs = InventoryReservation.objects.filter(
        company_id=product.company_id, product=product, warehouse=warehouse,
        status=InventoryReservation.Status.ACTIVE,
    )
    if exclude_reservation_id:
        qs = qs.exclude(pk=exclude_reservation_id)
    total = ZERO
    for reservation in qs:
        total += reservation.quantity - reservation.consumed_quantity
    return total


def ordered_quantity(product, warehouse):
    from erp.models import PurchaseOrder, PurchaseOrderLine

    rows = PurchaseOrderLine.objects.filter(
        purchase_order__company_id=product.company_id,
        purchase_order__warehouse=warehouse,
        purchase_order__status__in=[PurchaseOrder.Status.APPROVED, PurchaseOrder.Status.CONFIRMED, PurchaseOrder.Status.PARTIALLY_RECEIVED],
        product=product,
    ).values_list("quantity", "received_quantity")
    return sum((ordered - received for ordered, received in rows), ZERO)


def inventory_position(product, warehouse):
    physical = physical_quantity(product, warehouse)
    reserved = reserved_quantity(product, warehouse)
    ordered = ordered_quantity(product, warehouse)
    return {
        "physical": physical,
        "reserved": reserved,
        "available_physical": physical - reserved,
        "ordered": ordered,
        "available_for_reservation": physical - reserved + ordered,
    }


def valuation_by_warehouse(company, warehouse=None):
    """Weighted-average inventory value from posted stock transactions per product/warehouse."""
    qs = InventoryTransaction.objects.filter(company=company).select_related("product", "warehouse", "location")
    if warehouse:
        qs = qs.filter(warehouse=warehouse)
    grouped = {}
    for tx in qs:
        key = (tx.product_id, tx.warehouse_id)
        entry = grouped.setdefault(key, {"product": tx.product, "warehouse": tx.warehouse, "quantity": ZERO, "value": Decimal("0.00"), "last_cost": Decimal("0.0000")})
        entry["quantity"] += tx.quantity_delta
        entry["value"] += tx.total_cost
        if tx.unit_cost:
            entry["last_cost"] = tx.unit_cost
        entry["locations"] = {}
    for entry in grouped.values():
        entry["average_cost"] = (entry["value"] / entry["quantity"]).quantize(Decimal("0.0001")) if entry["quantity"] > 0 else Decimal("0.0000")
    return sorted(grouped.values(), key=lambda e: (e["warehouse"].code, e["product"].code))


def total_inventory_value(company, warehouse=None, location=None):
    qs = InventoryTransaction.objects.filter(company=company)
    if warehouse:
        qs = qs.filter(warehouse=warehouse)
    if location:
        qs = qs.filter(location=location)
    total = qs.aggregate(total=Sum("total_cost"))["total"]
    return total if total is not None else Decimal("0.00")


def post_transaction(company, product, warehouse, location, quantity, transaction_type, *, reference_type="", reference_id=None, reference_number="", unit_cost=None, transaction_date=None, notes="", user=None):
    """Post an immutable stock movement. Negative stock is refused unless the warehouse allows it."""
    quantity = Decimal(quantity)
    _check_product(product, warehouse, location, quantity)
    if company.id != product.company_id:
        raise ValidationError("Inventory transaction company mismatch.")
    if not location:
        raise ValidationError("An inventory location is required.")
    current = physical_quantity(product, warehouse, location)
    if current + quantity < 0 and not warehouse.allow_negative_stock:
        raise ValidationError(f"Insufficient stock for {product.code} at {warehouse.code}/{location.code}: on hand {current}, requested {quantity}.")
    if unit_cost is None:
        if quantity < 0:
            tx_qs = InventoryTransaction.objects.filter(company=company, product=product, warehouse=warehouse)
            totals = tx_qs.aggregate(qty=Sum("quantity_delta"), val=Sum("total_cost"))
            on_hand = totals["qty"] or ZERO
            unit_cost = ((totals["val"] or Decimal("0.00")) / on_hand).quantize(Decimal("0.0001")) if on_hand > 0 else product.standard_cost
        else:
            unit_cost = product.standard_cost
    unit_cost = Decimal(unit_cost).quantize(Decimal("0.0001"))
    total_cost = (quantity * unit_cost).quantize(Decimal("0.01"))
    tx = InventoryTransaction.objects.create(
        company=company, product=product, warehouse=warehouse, location=location, transaction_type=transaction_type,
        quantity_delta=quantity, unit_cost=unit_cost, total_cost=total_cost, reference_type=reference_type,
        reference_id=reference_id, reference_number=reference_number[:40],
        transaction_date=transaction_date or timezone.localdate(), notes=notes[:255], created_by=user,
    )
    return tx


def create_reservation(company, product, warehouse, quantity, *, source_type=InventoryReservation.SourceType.MANUAL, source_id=None, source_number="", user=None, allow_negative=False):
    quantity = Decimal(quantity)
    if quantity <= 0:
        raise ValidationError("Reservation quantity must be positive.")
    _check_product(product, warehouse, quantity=quantity)
    if company.id != product.company_id:
        raise ValidationError("Reservation company mismatch.")
    physical = physical_quantity(product, warehouse)
    reserved = reserved_quantity(product, warehouse)
    available = physical - reserved
    if quantity > available and not allow_negative:
        raise ValidationError(f"Cannot reserve {quantity} {product.code}: only {available} available for reservation in {warehouse.code}.")
    reservation = InventoryReservation.objects.create(
        company=company, product=product, warehouse=warehouse, quantity=quantity,
        source_type=source_type, source_id=source_id, source_number=source_number[:40], created_by=user,
    )
    return reservation


def release_reservation(reservation, user=None):
    with transaction.atomic():
        reservation = InventoryReservation.objects.select_for_update().get(pk=reservation.pk)
        if reservation.status != InventoryReservation.Status.ACTIVE:
            raise ValidationError("Only an active reservation can be released.")
        reservation.status = InventoryReservation.Status.RELEASED
        reservation.save(update_fields=["status", "updated_at"])
        log_audit(reservation.company, user, "RELEASE", "InventoryReservation", f"Released reservation #{reservation.pk} for {reservation.product.code}", entity_id=reservation.pk)
        return reservation


def consume_reservation(reservation, quantity, user=None):
    """Reduce reservation quantity after physical stock leaves; atomic and never over-consumes."""
    quantity = Decimal(quantity)
    if quantity <= 0:
        raise ValidationError("Consumed quantity must be positive.")
    with transaction.atomic():
        reservation = InventoryReservation.objects.select_for_update().get(pk=reservation.pk)
        if reservation.status != InventoryReservation.Status.ACTIVE:
            raise ValidationError("Only an active reservation can be consumed.")
        remaining = reservation.quantity - reservation.consumed_quantity
        if quantity > remaining:
            raise ValidationError(f"Cannot consume {quantity}; reservation #{reservation.pk} only has {remaining} remaining.")
        reservation.consumed_quantity += quantity
        if reservation.consumed_quantity >= reservation.quantity:
            reservation.status = InventoryReservation.Status.CONSUMED
        reservation.save()
        return reservation


def complete_transfer(transfer, user=None):
    """Move stock between warehouses in a single database transaction."""
    with transaction.atomic():
        transfer = StockTransfer.objects.select_for_update().get(pk=transfer.pk)
        if transfer.status != StockTransfer.Status.DRAFT:
            raise ValidationError("Only a draft stock transfer can be completed.")
        if transfer.from_warehouse_id == transfer.to_warehouse_id and transfer.from_location_id == transfer.to_location_id:
            raise ValidationError("Source and destination must differ.")
        from_location = transfer.from_location or transfer.from_warehouse.locations.filter(is_active=True).first()
        to_location = transfer.to_location or transfer.to_warehouse.locations.filter(is_active=True).first()
        if not from_location or not to_location:
            raise ValidationError("Both warehouses need an active location for the transfer.")
        if transfer.from_location_id and transfer.from_location.warehouse_id != transfer.from_warehouse_id:
            raise ValidationError("Source location does not belong to the source warehouse.")
        if transfer.to_location_id and transfer.to_location.warehouse_id != transfer.to_warehouse_id:
            raise ValidationError("Destination location does not belong to the destination warehouse.")
        stock = physical_quantity(transfer.product, transfer.from_warehouse, from_location)
        if not transfer.from_warehouse.allow_negative_stock and transfer.quantity > stock:
            raise ValidationError(f"Source location {from_location.code} has only {stock} of {transfer.product.code}.")
        unit_cost = transfer.unit_cost or Decimal("0.0000")
        if unit_cost <= 0:
            qs = InventoryTransaction.objects.filter(company=transfer.company, product=transfer.product, warehouse=transfer.from_warehouse)
            totals = qs.aggregate(qty=Sum("quantity_delta"), val=Sum("total_cost"))
            on_hand = totals["qty"] or ZERO
            unit_cost = ((totals["val"] or Decimal("0.00")) / on_hand).quantize(Decimal("0.0001")) if on_hand > 0 else transfer.product.standard_cost
        post_transaction(transfer.company, transfer.product, transfer.from_warehouse, from_location, -transfer.quantity, InventoryTransaction.Type.TRANSFER_OUT, reference_type="StockTransfer", reference_id=transfer.pk, reference_number=transfer.number, unit_cost=unit_cost, notes=transfer.notes, user=user)
        post_transaction(transfer.company, transfer.product, transfer.to_warehouse, to_location, transfer.quantity, InventoryTransaction.Type.TRANSFER_IN, reference_type="StockTransfer", reference_id=transfer.pk, reference_number=transfer.number, unit_cost=unit_cost, notes=transfer.notes, user=user)
        transfer.from_location = from_location
        transfer.to_location = to_location
        transfer.unit_cost = unit_cost
        transfer.status = StockTransfer.Status.COMPLETED
        transfer.completed_by = user
        transfer.completed_at = timezone.now()
        transfer.save()
        log_audit(transfer.company, user, "TRANSFER", "StockTransfer", f"Completed transfer {transfer.number}: {transfer.quantity} {transfer.product.code} from {transfer.from_warehouse.code} to {transfer.to_warehouse.code}", entity_id=transfer.pk)
        return transfer


def post_adjustment(company, product, warehouse, location, quantity_delta, reason, user=None, transaction_date=None):
    quantity_delta = Decimal(quantity_delta)
    if not reason or not reason.strip():
        raise ValidationError("A reason is required for stock adjustments.")
    if quantity_delta == 0:
        raise ValidationError("Adjustment quantity cannot be zero.")
    if quantity_delta > 0:
        tx_type = InventoryTransaction.Type.ADJUSTMENT_IN
    else:
        tx_type = InventoryTransaction.Type.ADJUSTMENT_OUT
    if quantity_delta < 0:
        consumed = reserved_quantity(product, warehouse)
        if not warehouse.allow_negative_stock and physical_quantity(product, warehouse) + quantity_delta < consumed:
            raise ValidationError("Adjustment would reduce stock below the quantity reserved in this warehouse.")
    tx = post_transaction(company, product, warehouse, location, quantity_delta, tx_type, reference_type="Adjustment", notes=reason, transaction_date=transaction_date, user=user)
    log_audit(company, user, "ADJUST", "InventoryTransaction", f"Stock adjustment {tx_type} {quantity_delta} {product.code} at {warehouse.code}: {reason}", entity_id=tx.pk)
    return tx
