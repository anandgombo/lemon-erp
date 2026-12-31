from collections import defaultdict
from decimal import Decimal, ROUND_HALF_UP

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from erp.models import (
    BOM, BOMLine, InventoryReservation, InventoryTransaction, MainAccount, ProductionOrder, ProductionOrderMaterial, Product,
    Route, RouteOperation, Warehouse, WarehouseLocation,
)
from erp.services.audit import log_audit
from erp.services.finance import create_posted_journal, money, system_account
from erp.services.inventory import consume_reservation, create_reservation, physical_quantity, post_transaction, release_reservation, reserved_quantity
from erp.services.numbering import next_number

Q3 = Decimal("0.001")
ZERO = Decimal("0.00")


def _location_for(warehouse):
    location = warehouse.locations.filter(is_active=True, location_type=WarehouseLocation.LocationType.STORAGE).order_by("code").first() or warehouse.locations.filter(is_active=True).order_by("code").first()
    if not location:
        raise ValidationError(f"Warehouse {warehouse.code} needs an active location for manufacturing stock movements.")
    return location


def create_bom(company, product, name, version, base_quantity, lines, user, notes="", is_active=True):
    if product.company_id != company.id or not product.is_active:
        raise ValidationError("BOM product must be an active product of the company.")
    if base_quantity <= 0:
        raise ValidationError("BOM base quantity must be positive.")
    if not lines:
        raise ValidationError("A BOM needs at least one component line.")
    version = (version or "V1").strip()
    if BOM.objects.filter(company=company, product=product, version=version).exists():
        raise ValidationError("This product already has a BOM with that version.")
    with transaction.atomic():
        bom = BOM.objects.create(company=company, product=product, name=name, version=version, base_quantity=base_quantity, is_active=is_active, notes=notes, created_by=user)
        seen = set()
        for index, raw in enumerate(lines, start=1):
            component = raw["component"] if isinstance(raw["component"], Product) else Product.objects.get(pk=raw["component"])
            if component.company_id != company.id or not component.is_active:
                raise ValidationError("Every BOM component must be an active product of the company.")
            if component.pk == product.pk:
                raise ValidationError("A product cannot be a component of its own BOM.")
            if component.pk in seen:
                raise ValidationError("A component can only appear once on a BOM; consolidate its quantity.")
            seen.add(component.pk)
            quantity = Decimal(raw["quantity"])
            scrap = Decimal(raw.get("scrap_percent") or 0)
            if quantity <= 0 or scrap < 0 or scrap > 100:
                raise ValidationError("BOM component quantity must be positive and scrap between 0 and 100%.")
            BOMLine.objects.create(bom=bom, line_number=index, component=component, quantity=quantity, scrap_percent=scrap)
        log_audit(company, user, "CREATE", "BOM", f"Created BOM {bom.name} {bom.version} for {product.code}", entity_id=bom.pk)
        return bom


def create_route(company, product, name, operations):
    if product.company_id != company.id:
        raise ValidationError("Route product must belong to the company.")
    if not operations:
        raise ValidationError("A route needs at least one operation.")
    if Route.objects.filter(company=company, product=product, name=name).exists():
        raise ValidationError("A route with this name already exists for the product.")
    with transaction.atomic():
        route = Route.objects.create(company=company, product=product, name=name)
        seen = set()
        for raw in operations:
            sequence = int(raw["sequence"])
            if sequence in seen:
                raise ValidationError("Operation sequences must be unique within a route.")
            seen.add(sequence)
            RouteOperation.objects.create(
                route=route, sequence=sequence, code=raw["code"][:20], name=raw["name"][:120], work_center=(raw.get("work_center") or "")[:80],
                setup_time_minutes=Decimal(raw.get("setup_time_minutes") or 0), run_time_per_unit_minutes=Decimal(raw.get("run_time_per_unit_minutes") or 0),
                labor_rate_per_hour=Decimal(raw.get("labor_rate_per_hour") or 0), overhead_rate_per_hour=Decimal(raw.get("overhead_rate_per_hour") or 0),
            )
        return route


def create_production_order(company, product, bom, warehouse, quantity, user, *, route=None, planned_start=None, planned_end=None, notes=""):
    quantity = Decimal(quantity)
    if quantity <= 0:
        raise ValidationError("Production quantity must be positive.")
    if product.company_id != company.id or not product.is_released:
        raise ValidationError("Production product must be a released product of the company.")
    if bom.company_id != company.id or bom.product_id != product.id:
        raise ValidationError("BOM does not belong to this product and company.")
    if not bom.is_active:
        raise ValidationError("Select an active BOM version.")
    if warehouse is None or warehouse.company_id != company.id or not warehouse.is_active:
        raise ValidationError("Select an active warehouse of the company.")
    if route is not None and (route.company_id != company.id or route.product_id != product.id or not route.is_active):
        raise ValidationError("Route must be an active route for this product and company.")
    bom_lines = list(bom.lines.select_related("component"))
    if not bom_lines:
        raise ValidationError("The BOM has no component lines.")
    with transaction.atomic():
        order = ProductionOrder.objects.create(
            company=company, number=next_number(company, "PROD"), product=product, bom=bom, route=route, warehouse=warehouse,
            quantity=quantity, planned_start=planned_start or timezone.localdate(), planned_end=planned_end or planned_start or timezone.localdate(), notes=notes, created_by=user,
        )
        orders = []
        planned_cost = ZERO
        for line in bom_lines:
            raw_required = line.quantity * (Decimal("1") + line.scrap_percent / Decimal("100")) * quantity / bom.base_quantity
            required = raw_required.quantize(Q3, rounding=ROUND_HALF_UP)
            if required <= 0:
                required = Q3
            cost = (required * line.component.standard_cost).quantize(Decimal("0.01"))
            planned_cost += cost
            orders.append(ProductionOrderMaterial(production_order=order, bom_line=line, product=line.component, required_quantity=required, unit_cost=line.component.standard_cost))
        ProductionOrderMaterial.objects.bulk_create(orders)
        order.planned_material_cost = planned_cost
        order.save(update_fields=["planned_material_cost", "updated_at"])
        log_audit(company, user, "CREATE", "ProductionOrder", f"Planned production order {order.number} for {quantity} {product.code}", entity_id=order.pk)
        return order


def release_production_order(order, user):
    """Reserve every BOM material at the production warehouse; all-or-nothing."""
    with transaction.atomic():
        order = ProductionOrder.objects.select_for_update().select_related("company", "warehouse").get(pk=order.pk)
        if order.status != ProductionOrder.Status.PLANNED:
            raise ValidationError("Only a planned production order can be released.")
        materials = list(order.materials.select_related("product"))
        if not materials:
            raise ValidationError("The production order has no materials.")
        for material in materials:
            remaining = material.remaining_quantity
            if remaining <= 0:
                continue
            if material.product.product_type != Product.ProductType.ITEM:
                raise ValidationError(f"{material.product.code} is not a stocked item and cannot be reserved.")
            create_reservation(order.company, material.product, order.warehouse, remaining, source_type=InventoryReservation.SourceType.PRODUCTION_ORDER, source_id=order.pk, source_number=order.number, user=user)
            material.unit_cost = material.product.standard_cost
            material.save(update_fields=["unit_cost"])
        order.status = ProductionOrder.Status.RELEASED
        order.released_by = user
        order.released_at = timezone.now()
        order.save(update_fields=["status", "released_by", "released_at", "updated_at"])
        log_audit(order.company, user, "RELEASE", "ProductionOrder", f"Released production order {order.number}; materials reserved in {order.warehouse.code}", entity_id=order.pk)
        return order


def cancel_production_order(order, user):
    with transaction.atomic():
        order = ProductionOrder.objects.select_for_update().get(pk=order.pk)
        if order.status not in {ProductionOrder.Status.PLANNED, ProductionOrder.Status.RELEASED}:
            raise ValidationError("Only a planned or released production order can be cancelled; work in progress cannot be cancelled.")
        for reservation in InventoryReservation.objects.select_for_update().filter(company=order.company, source_type=InventoryReservation.SourceType.PRODUCTION_ORDER, source_id=order.pk, status=InventoryReservation.Status.ACTIVE):
            release_reservation(reservation, user)
        order.status = ProductionOrder.Status.CANCELLED
        order.save(update_fields=["status", "updated_at"])
        log_audit(order.company, user, "CANCEL", "ProductionOrder", f"Cancelled production order {order.number}", entity_id=order.pk)
        return order


def start_production_order(order, user):
    with transaction.atomic():
        order = ProductionOrder.objects.select_for_update().get(pk=order.pk)
        if order.status != ProductionOrder.Status.RELEASED:
            raise ValidationError("Only a released production order can be started.")
        order.status = ProductionOrder.Status.IN_PROGRESS
        order.actual_start = timezone.now()
        order.save(update_fields=["status", "actual_start", "updated_at"])
        log_audit(order.company, user, "START", "ProductionOrder", f"Started production order {order.number}", entity_id=order.pk)
        return order


def _consume_production_reservation(order, product, quantity, user):
    reservations = InventoryReservation.objects.select_for_update().filter(company=order.company, source_type=InventoryReservation.SourceType.PRODUCTION_ORDER, source_id=order.pk, product=product, status=InventoryReservation.Status.ACTIVE).order_by("pk")
    remaining = quantity
    for reservation in reservations:
        if remaining <= 0:
            break
        take = min(remaining, reservation.quantity - reservation.consumed_quantity)
        if take > 0:
            consume_reservation(reservation, take, user)
            remaining -= take
    if remaining > 0:
        raise ValidationError(f"Reserved quantity for component {product.code} is insufficient by {remaining}.")


def report_production(order, quantity, scrap_quantity, user, report_date=None):
    """Report finished and scrapped quantities: consume materials, apply labor/overhead, receive finished goods."""
    quantity = Decimal(quantity)
    scrap_quantity = Decimal(scrap_quantity or 0)
    if quantity <= 0 or scrap_quantity < 0:
        raise ValidationError("Good quantity must be positive and scrap cannot be negative.")
    report_date = report_date or timezone.localdate()
    with transaction.atomic():
        order = ProductionOrder.objects.select_for_update().select_related("company", "warehouse", "product", "route").get(pk=order.pk)
        if order.status not in {ProductionOrder.Status.IN_PROGRESS, ProductionOrder.Status.REPORTED}:
            raise ValidationError("Production can only be reported after the order is started.")
        already_processed = order.reported_quantity + order.scrapped_quantity
        moved = quantity + scrap_quantity
        if already_processed + moved > order.quantity:
            raise ValidationError(f"Cannot report {moved}: only {order.quantity - already_processed} units remain unreported on {order.number}.")
        cumulative = already_processed + moved
        final_report = cumulative >= order.quantity
        location = _location_for(order.warehouse)
        materials = list(order.materials.select_related("product", "product__inventory_account"))
        material_cost = ZERO
        inventory_credits = defaultdict(lambda: ZERO)
        for material in materials:
            if final_report:
                target = material.required_quantity
            else:
                target = (material.required_quantity * cumulative / order.quantity).quantize(Q3, rounding=ROUND_HALF_UP)
            consume_now = target - material.consumed_quantity
            if consume_now <= 0:
                continue
            available = physical_quantity(material.product, order.warehouse, location)
            if available < consume_now and not order.warehouse.allow_negative_stock:
                raise ValidationError(f"Insufficient component {material.product.code} at {order.warehouse.code}/{location.code}: on hand {available}, required {consume_now}.")
            tx = post_transaction(order.company, material.product, order.warehouse, location, -consume_now, InventoryTransaction.Type.PRODUCTION_CONSUMPTION, reference_type="ProductionOrder", reference_id=order.pk, reference_number=order.number, transaction_date=report_date, notes=f"Consumed on production order {order.number}", user=user)
            _consume_production_reservation(order, material.product, consume_now, user)
            material.consumed_quantity += consume_now
            material.unit_cost = tx.unit_cost
            material.save(update_fields=["consumed_quantity", "unit_cost"])
            cost = -tx.total_cost
            material_cost += cost
            account = material.product.inventory_account or system_account(order.company, MainAccount.SystemRole.INVENTORY)
            inventory_credits[account] += cost
        # Labor and overhead absorbed from the route; setup is charged only on the first production report.
        first_report = already_processed == 0
        labor_cost = ZERO
        overhead_cost = ZERO
        if order.route_id:
            for operation in order.route.operations.all():
                minutes = (operation.setup_time_minutes if first_report else Decimal("0")) + operation.run_time_per_unit_minutes * moved
                hours = minutes / Decimal("60")
                labor_cost += hours * operation.labor_rate_per_hour
                overhead_cost += hours * operation.overhead_rate_per_hour
        labor_cost = money(labor_cost)
        overhead_cost = money(overhead_cost)
        wip_total = money(material_cost) + labor_cost + overhead_cost
        material_cost = money(material_cost)
        if wip_total > 0:
            gl_lines = [{"account": system_account(order.company, MainAccount.SystemRole.WIP), "debit": wip_total, "description": f"WIP applied - {order.number} (report {quantity} good / {scrap_quantity} scrap)"}]
            for account, value in inventory_credits.items():
                if value > 0:
                    gl_lines.append({"account": account, "credit": money(value), "description": f"Materials consumed - {order.number}"})
            absorbed = labor_cost + overhead_cost
            if absorbed > 0:
                gl_lines.append({"account": system_account(order.company, MainAccount.SystemRole.PRODUCTION_ABSORPTION), "credit": absorbed, "description": f"Labor {labor_cost} and overhead {overhead_cost} absorbed - {order.number}"})
            create_posted_journal(order.company, report_date, "manufacturing_cost", f"Production cost {order.number} - {order.product.code}", gl_lines, user=user, reference=order.number, description=f"Material, labor and overhead applied for {quantity} finished units")
        # Receive finished goods from WIP at the actual cost of this report.
        fg_account = order.product.inventory_account or system_account(order.company, MainAccount.SystemRole.INVENTORY)
        if wip_total > 0:
            unit_cost = (wip_total / quantity).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)
            fg_tx = post_transaction(order.company, order.product, order.warehouse, location, quantity, InventoryTransaction.Type.PRODUCTION_RECEIPT, reference_type="ProductionOrder", reference_id=order.pk, reference_number=order.number, unit_cost=unit_cost, transaction_date=report_date, notes=f"Finished goods receipt on {order.number}", user=user)
            fg_total = fg_tx.total_cost
            diff = wip_total - fg_total
            fg_lines = [{"account": fg_account, "debit": fg_total, "description": f"Finished goods receipt - {order.product.code} ({quantity})"}]
            if diff > 0:
                fg_lines.append({"account": system_account(order.company, MainAccount.SystemRole.PRODUCTION_ABSORPTION), "debit": money(diff), "description": "Production cost rounding adjustment"})
            elif diff < 0:
                fg_lines.append({"account": system_account(order.company, MainAccount.SystemRole.PRODUCTION_ABSORPTION), "credit": money(-diff), "description": "Production cost rounding adjustment"})
            fg_lines.append({"account": system_account(order.company, MainAccount.SystemRole.WIP), "credit": wip_total, "description": f"Clear WIP for finished goods - {order.number}"})
            create_posted_journal(order.company, report_date, "manufacturing_receipt", f"Finished goods receipt {order.number} - {order.product.code}", fg_lines, user=user, reference=order.number, description=f"Receipt of {quantity} finished units at {unit_cost} per unit")
        else:
            post_transaction(order.company, order.product, order.warehouse, location, quantity, InventoryTransaction.Type.PRODUCTION_RECEIPT, reference_type="ProductionOrder", reference_id=order.pk, reference_number=order.number, unit_cost=Decimal("0.0000"), transaction_date=report_date, notes=f"Zero-cost finished goods receipt on {order.number}", user=user)
            unit_cost = Decimal("0.0000")
        order.reported_quantity += quantity
        order.scrapped_quantity += scrap_quantity
        order.material_cost += material_cost
        order.labor_cost += labor_cost
        order.overhead_cost += overhead_cost
        order.total_cost += wip_total
        if final_report:
            order.status = ProductionOrder.Status.COMPLETED
            order.actual_end = timezone.now()
            for reservation in InventoryReservation.objects.filter(company=order.company, source_type=InventoryReservation.SourceType.PRODUCTION_ORDER, source_id=order.pk, status=InventoryReservation.Status.ACTIVE):
                release_reservation(reservation, user)
        else:
            order.status = ProductionOrder.Status.REPORTED
        order.save(update_fields=["reported_quantity", "scrapped_quantity", "material_cost", "labor_cost", "overhead_cost", "total_cost", "status", "actual_end", "updated_at"])
        log_audit(order.company, user, "REPORT", "ProductionOrder", f"Reported {quantity} good / {scrap_quantity} scrap on {order.number}; cost {wip_total}", entity_id=order.pk, metadata={"unit_cost": str(unit_cost), "final": final_report})
        return order
