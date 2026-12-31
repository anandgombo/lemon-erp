from collections import defaultdict
from datetime import timedelta
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import F, Sum
from django.utils import timezone

from erp.models import (
    Customer, CustomerInvoice, CustomerInvoiceLine, CustomerPayment, InventoryReservation, InventoryTransaction, MainAccount,
    PickList, PickListLine, Product, SalesOrder, SalesOrderLine, SalesQuotation, SalesQuotationLine, Shipment, Warehouse,
)
from erp.services.audit import log_audit
from erp.services.finance import create_posted_journal, money, system_account
from erp.services.inventory import (
    consume_reservation, create_reservation, physical_quantity, post_transaction, release_reservation,
    reserved_quantity,
)
from erp.services.numbering import next_number

ZERO_QTY = Decimal("0.000")


def _customer_for_company(customer, company):
    if not customer.is_active or customer.on_hold:
        raise ValidationError("The customer is inactive or on hold.")
    if customer.company_id != company.id:
        raise ValidationError("Customer belongs to another company.")


def recalculate_sales_order(order):
    lines = list(order.lines.all())
    order.subtotal = sum((line.line_total for line in lines), Decimal("0.00"))
    order.tax_amount = sum((line.tax_amount for line in lines), Decimal("0.00"))
    order.total_amount = order.subtotal + order.tax_amount
    order.save(update_fields=["subtotal", "tax_amount", "total_amount", "updated_at"])


def _clean_sales_lines(company, lines):
    if not lines:
        raise ValidationError("At least one line is required.")
    cleaned = []
    for raw in lines:
        product = raw["product"] if isinstance(raw["product"], Product) else Product.objects.get(pk=raw["product"])
        if product.company_id != company.id or not product.is_active or not product.is_released:
            raise ValidationError(f"{product.code} is not a released product of {company.code}.")
        quantity = Decimal(raw["quantity"])
        unit_price = Decimal(raw.get("unit_price") if raw.get("unit_price") not in (None, "") else product.sales_price)
        tax_rate = raw.get("tax_rate")
        tax_rate = product.tax_rate if tax_rate in (None, "") else Decimal(tax_rate)
        if quantity <= 0 or unit_price < 0 or tax_rate < 0:
            raise ValidationError("Sales quantities must be positive and prices/tax cannot be negative.")
        cleaned.append((product, quantity, unit_price, tax_rate, (raw.get("description") or product.name)[:255]))
    return cleaned


def create_sales_quotation(company, customer, user, lines, *, quote_date=None, valid_until=None, notes=""):
    _customer_for_company(customer, company)
    cleaned = _clean_sales_lines(company, lines)
    quote_date = quote_date or timezone.localdate()
    valid_until = valid_until or quote_date + timedelta(days=30)
    if valid_until < quote_date:
        raise ValidationError("Quotation validity cannot end before the quote date.")
    with transaction.atomic():
        quotation = SalesQuotation.objects.create(company=company, number=next_number(company, "SQ"), customer=customer, quote_date=quote_date, valid_until=valid_until, notes=notes, created_by=user)
        for index, (product, quantity, unit_price, tax_rate, description) in enumerate(cleaned, start=1):
            SalesQuotationLine.objects.create(quotation=quotation, line_number=index, product=product, description=description, quantity=quantity, unit_price=unit_price, tax_rate=tax_rate)
        log_audit(company, user, "CREATE", "SalesQuotation", f"Created sales quotation {quotation.number} for {customer.name}", entity_id=quotation.pk)
        return quotation


def send_sales_quotation(quotation, user):
    if quotation.status != SalesQuotation.Status.DRAFT:
        raise ValidationError("Only a draft quotation can be sent.")
    if not quotation.lines.exists():
        raise ValidationError("Add at least one line before sending the quotation.")
    with transaction.atomic():
        quotation.status = SalesQuotation.Status.SENT
        quotation.save(update_fields=["status", "updated_at"])
        log_audit(quotation.company, user, "SEND", "SalesQuotation", f"Sent sales quotation {quotation.number} to {quotation.customer.name}", entity_id=quotation.pk)
        return quotation


def accept_sales_quotation(quotation, user):
    if quotation.status != SalesQuotation.Status.SENT:
        raise ValidationError("Only a sent quotation can be accepted.")
    if quotation.valid_until < timezone.localdate():
        quotation.status = SalesQuotation.Status.EXPIRED
        quotation.save(update_fields=["status", "updated_at"])
        raise ValidationError("The quotation has expired.")
    with transaction.atomic():
        quotation.status = SalesQuotation.Status.ACCEPTED
        quotation.save(update_fields=["status", "updated_at"])
        log_audit(quotation.company, user, "ACCEPT", "SalesQuotation", f"Customer accepted quotation {quotation.number}", entity_id=quotation.pk)
        return quotation


def create_sales_order(company, customer, user, warehouse, lines, *, quotation=None, order_date=None, requested_date=None, notes=""):
    _customer_for_company(customer, company)
    if warehouse is None or warehouse.company_id != company.id or not warehouse.is_active:
        raise ValidationError("An active warehouse of the company is required.")
    cleaned = _clean_sales_lines(company, lines)
    with transaction.atomic():
        order_date = order_date or timezone.localdate()
        order = SalesOrder.objects.create(
            company=company, number=next_number(company, "SO"), customer=customer, quotation=quotation, warehouse=warehouse,
            order_date=order_date, requested_date=requested_date or order_date, currency=customer.currency or company.currency,
            created_by=user, notes=notes,
        )
        for index, (product, quantity, unit_price, tax_rate, description) in enumerate(cleaned, start=1):
            SalesOrderLine.objects.create(sales_order=order, line_number=index, product=product, description=description, quantity=quantity, unit_price=unit_price, tax_rate=tax_rate)
        recalculate_sales_order(order)
        log_audit(company, user, "CREATE", "SalesOrder", f"Created sales order {order.number} for {customer.name}", entity_id=order.pk)
        return order


def create_sales_order_from_quotation(quotation, warehouse, user, *, requested_date=None, notes=""):
    with transaction.atomic():
        quotation = SalesQuotation.objects.select_for_update().select_related("company", "customer").get(pk=quotation.pk)
        if quotation.status not in {SalesQuotation.Status.SENT, SalesQuotation.Status.ACCEPTED}:
            raise ValidationError("Only a sent or accepted quotation can be converted to a sales order.")
        if quotation.valid_until < timezone.localdate():
            quotation.status = SalesQuotation.Status.EXPIRED
            quotation.save(update_fields=["status", "updated_at"])
            raise ValidationError("The quotation has expired.")
        lines = [{"product": line.product, "quantity": line.quantity, "unit_price": line.unit_price, "tax_rate": line.tax_rate, "description": line.description or line.product.name} for line in quotation.lines.select_related("product")]
        order = create_sales_order(quotation.company, quotation.customer, user, warehouse, lines, quotation=quotation, requested_date=requested_date, notes=notes or quotation.notes)
        quotation.status = SalesQuotation.Status.CONVERTED
        quotation.save(update_fields=["status", "updated_at"])
        log_audit(quotation.company, user, "CONVERT", "SalesQuotation", f"Converted quotation {quotation.number} to sales order {order.number}", entity_id=quotation.pk, metadata={"sales_order": order.number})
        return order


def customer_outstanding(customer, exclude_invoice_id=None):
    qs = CustomerInvoice.objects.filter(customer=customer, status__in=[CustomerInvoice.Status.POSTED, CustomerInvoice.Status.PARTIALLY_PAID])
    if exclude_invoice_id:
        qs = qs.exclude(pk=exclude_invoice_id)
    return qs.aggregate(outstanding=Sum(F("total_amount") - F("paid_amount")))["outstanding"] or Decimal("0.00")


def confirm_sales_order(order, user):
    """Confirm an order, run the credit check and reserve stock for every stocked line atomically."""
    with transaction.atomic():
        order = SalesOrder.objects.select_for_update().select_related("customer", "company", "warehouse").get(pk=order.pk)
        if order.status != SalesOrder.Status.DRAFT:
            raise ValidationError("Only a draft sales order can be confirmed.")
        customer = Customer.objects.select_for_update().get(pk=order.customer_id)
        _customer_for_company(customer, order.company)
        if not order.lines.exists():
            raise ValidationError("Add at least one line before confirming the order.")
        if customer.credit_limit and customer.credit_limit > 0:
            exposure = customer_outstanding(customer) + order.total_amount
            if exposure > customer.credit_limit:
                raise ValidationError(f"Credit limit exceeded for {customer.name}: outstanding {customer_outstanding(customer)} + order {order.total_amount} exceeds limit {customer.credit_limit}.")
        needed = defaultdict(lambda: ZERO_QTY)
        for line in order.lines.select_related("product"):
            if line.product.product_type == Product.ProductType.ITEM:
                needed[line.product] += line.quantity
        for product, quantity in needed.items():
            create_reservation(order.company, product, order.warehouse, quantity, source_type=InventoryReservation.SourceType.SALES_ORDER, source_id=order.pk, source_number=order.number, user=user)
        order.status = SalesOrder.Status.CONFIRMED
        order.confirmed_by = user
        order.confirmed_at = timezone.now()
        order.save(update_fields=["status", "confirmed_by", "confirmed_at", "updated_at"])
        log_audit(order.company, user, "CONFIRM", "SalesOrder", f"Confirmed sales order {order.number}; stock reserved for {len(needed)} item(s)", entity_id=order.pk)
        return order


def cancel_sales_order(order, user):
    with transaction.atomic():
        order = SalesOrder.objects.select_for_update().get(pk=order.pk)
        if order.status not in {SalesOrder.Status.DRAFT, SalesOrder.Status.CONFIRMED}:
            raise ValidationError("Only a draft or confirmed order (before picking) can be cancelled.")
        for reservation in InventoryReservation.objects.select_for_update().filter(company=order.company, source_type=InventoryReservation.SourceType.SALES_ORDER, source_id=order.pk, status=InventoryReservation.Status.ACTIVE):
            release_reservation(reservation, user)
        order.status = SalesOrder.Status.CANCELLED
        order.save(update_fields=["status", "updated_at"])
        log_audit(order.company, user, "CANCEL", "SalesOrder", f"Cancelled sales order {order.number}", entity_id=order.pk)
        return order


def create_pick_list(order, user):
    """Allocate stock lines across warehouse locations that are not already promised to other open picks."""
    with transaction.atomic():
        order = SalesOrder.objects.select_for_update().select_related("warehouse", "company").get(pk=order.pk)
        if order.status != SalesOrder.Status.CONFIRMED:
            raise ValidationError("A pick list can only be created for a confirmed sales order.")
        if PickList.objects.filter(sales_order=order).exists():
            raise ValidationError("A pick list already exists for this sales order.")
        pick = PickList.objects.create(company=order.company, number=next_number(order.company, "PICK"), sales_order=order, created_by=user)
        allocations = defaultdict(lambda: ZERO_QTY)
        for existing in PickListLine.objects.filter(pick_list__company=order.company, pick_list__status=PickList.Status.OPEN, pick_list__sales_order__warehouse=order.warehouse, product__in=[l.product_id for l in order.lines.all()]).select_related("pick_list__sales_order"):
            allocations[(existing.product_id, existing.location_id)] += existing.quantity
        for line in order.lines.select_related("product"):
            if line.product.product_type != Product.ProductType.ITEM:
                continue
            remaining = line.quantity
            locations = list(order.warehouse.locations.filter(is_active=True).order_by("code"))
            for location in locations:
                if remaining <= 0:
                    break
                physical = physical_quantity(line.product, order.warehouse, location)
                available = physical - allocations[(line.product_id, location.pk)]
                if available <= 0:
                    continue
                take = min(remaining, available)
                PickListLine.objects.create(pick_list=pick, sales_order_line=line, product=line.product, location=location, quantity=take)
                allocations[(line.product_id, location.pk)] += take
                remaining -= take
            if remaining > 0:
                raise ValidationError(f"Insufficient pickable stock for {line.product.code} in {order.warehouse.code}; {remaining} could not be allocated.")
        pick.status = PickList.Status.OPEN
        order.status = SalesOrder.Status.PICKING
        order.save(update_fields=["status", "updated_at"])
        log_audit(order.company, user, "CREATE", "PickList", f"Created pick list {pick.number} for {order.number}", entity_id=pick.pk)
        return pick


def complete_pick(pick_list, user):
    with transaction.atomic():
        pick = PickList.objects.select_for_update().select_related("sales_order").get(pk=pick_list.pk)
        if pick.status != PickList.Status.OPEN:
            raise ValidationError("Only an open pick list can be completed.")
        for line in pick.lines.select_related("product", "location"):
            line.picked_quantity = line.quantity
            line.save(update_fields=["picked_quantity"])
        pick.status = PickList.Status.PICKED
        pick.picked_by = user
        pick.picked_at = timezone.now()
        pick.save(update_fields=["status", "picked_by", "picked_at"])
        order = pick.sales_order
        order.status = SalesOrder.Status.PICKED
        order.save(update_fields=["status", "updated_at"])
        log_audit(pick.company, user, "PICK", "PickList", f"Completed pick list {pick.number}; stock staged for packing", entity_id=pick.pk)
        return pick


def _consume_order_reservations(order, quantities, user):
    for product, needed in quantities.items():
        reservations = InventoryReservation.objects.select_for_update().filter(company=order.company, source_type=InventoryReservation.SourceType.SALES_ORDER, source_id=order.pk, product=product, status=InventoryReservation.Status.ACTIVE).order_by("pk")
        remaining = needed
        for reservation in reservations:
            if remaining <= 0:
                break
            take = min(remaining, reservation.quantity - reservation.consumed_quantity)
            if take > 0:
                consume_reservation(reservation, take, user)
                remaining -= take
        if remaining > 0:
            raise ValidationError(f"Reserved quantity for {product.code} is insufficient to pack {needed}.")


def complete_packing(pick_list, user, packing_date=None):
    """Pack a picked order: issue stock, consume reservations and post COGS to the ledger atomically."""
    with transaction.atomic():
        pick = PickList.objects.select_for_update().select_related("sales_order", "company").get(pk=pick_list.pk)
        if pick.status != PickList.Status.PICKED:
            raise ValidationError("Only a picked list can be packed.")
        order = SalesOrder.objects.select_for_update().select_related("warehouse", "company").get(pk=pick.sales_order_id)
        packing_date = packing_date or timezone.localdate()
        quantities = defaultdict(lambda: ZERO_QTY)
        cogs = Decimal("0.00")
        inventory_credits = defaultdict(lambda: Decimal("0.00"))
        line_count = 0
        for line in pick.lines.select_related("product", "location", "product__inventory_account"):
            if line.picked_quantity < line.quantity:
                raise ValidationError("All pick lines must be fully picked before packing.")
            stock_here = physical_quantity(line.product, order.warehouse, line.location)
            if stock_here < line.quantity and not order.warehouse.allow_negative_stock:
                raise ValidationError(f"{line.location.code} has only {stock_here} of {line.product.code}; cannot pack {line.quantity}.")
            tx = post_transaction(order.company, line.product, order.warehouse, line.location, -line.quantity, InventoryTransaction.Type.SALES_SHIPMENT, reference_type="PickList", reference_id=pick.pk, reference_number=pick.number, transaction_date=packing_date, notes=f"Sales order {order.number}", user=user)
            cost = -tx.total_cost
            cogs += cost
            account = line.product.inventory_account or system_account(order.company, MainAccount.SystemRole.INVENTORY)
            inventory_credits[account] += cost
            quantities[line.product] += line.quantity
            line_count += 1
        if line_count:
            _consume_order_reservations(order, quantities, user)
        if cogs > 0:
            gl_lines = [{"account": system_account(order.company, MainAccount.SystemRole.COGS), "debit": money(cogs), "description": f"Cost of goods sold - {order.number}"}]
            for account, value in inventory_credits.items():
                if value > 0:
                    gl_lines.append({"account": account, "credit": money(value), "description": f"Inventory issued - {order.number}"})
            create_posted_journal(order.company, packing_date, "sales_cogs", f"COGS for {order.number} - {order.customer.name}", gl_lines, user=user, reference=order.number, description=f"Inventory issue on packing list {pick.number}")
        pick.status = PickList.Status.PACKED
        pick.packed_by = user
        pick.packed_at = timezone.now()
        pick.save(update_fields=["status", "packed_by", "packed_at"])
        order.status = SalesOrder.Status.PACKED
        order.save(update_fields=["status", "updated_at"])
        log_audit(order.company, user, "PACK", "PickList", f"Packed order {order.number}; COGS {money(cogs)} posted", entity_id=pick.pk)
        return pick


def confirm_shipment(order, user, *, shipment_date=None, carrier="", tracking_number=""):
    with transaction.atomic():
        order = SalesOrder.objects.select_for_update().select_related("pick_list").get(pk=order.pk)
        if order.status != SalesOrder.Status.PACKED:
            raise ValidationError("Only a packed order can be shipped.")
        pick = PickList.objects.select_for_update().get(pk=order.pick_list.pk)
        if pick.status != PickList.Status.PACKED:
            raise ValidationError("The packing list is not packed.")
        shipment = Shipment.objects.create(company=order.company, number=next_number(order.company, "SHP"), sales_order=order, pick_list=pick, shipment_date=shipment_date or timezone.localdate(), carrier=carrier[:100], tracking_number=tracking_number[:100], status=Shipment.Status.SHIPPED, shipped_by=user)
        pick.status = PickList.Status.SHIPPED
        pick.save(update_fields=["status"])
        order.status = SalesOrder.Status.SHIPPED
        order.save(update_fields=["status", "updated_at"])
        log_audit(order.company, user, "SHIP", "Shipment", f"Confirmed shipment {shipment.number} for {order.number}", entity_id=shipment.pk)
        return shipment


def create_customer_invoice(order, user, *, invoice_date=None, notes=""):
    """Create and post the customer invoice: debit AR, credit sales revenue and output tax."""
    with transaction.atomic():
        order = SalesOrder.objects.select_for_update().select_related("customer", "company").get(pk=order.pk)
        if order.status != SalesOrder.Status.SHIPPED:
            raise ValidationError("Goods must be shipped before the customer invoice is posted.")
        if hasattr(order, "invoice"):
            raise ValidationError("This sales order has already been invoiced.")
        if order.total_amount <= 0:
            raise ValidationError("A zero-value sales order cannot be invoiced.")
        invoice_date = invoice_date or timezone.localdate()
        invoice = CustomerInvoice.objects.create(company=order.company, number=next_number(order.company, "SI"), customer=order.customer, sales_order=order, invoice_date=invoice_date, due_date=invoice_date + timedelta(days=order.customer.payment_terms_days), status=CustomerInvoice.Status.DRAFT, subtotal=order.subtotal, tax_amount=order.tax_amount, total_amount=order.total_amount, notes=notes, created_by=user)
        for line in order.lines.select_related("product"):
            CustomerInvoiceLine.objects.create(invoice=invoice, sales_order_line=line, product=line.product, description=line.description or line.product.name, quantity=line.quantity, unit_price=line.unit_price, tax_rate=line.tax_rate)
        gl_lines = [
            {"account": system_account(order.company, MainAccount.SystemRole.AR), "debit": order.total_amount, "description": f"Customer receivable {order.customer.name} - {order.number}"},
            {"account": system_account(order.company, MainAccount.SystemRole.SALES), "credit": order.subtotal, "description": f"Sales revenue - {order.number}"},
        ]
        if order.tax_amount > 0:
            gl_lines.append({"account": system_account(order.company, MainAccount.SystemRole.TAX_PAYABLE), "credit": order.tax_amount, "description": f"Output tax - {order.number}"})
        journal = create_posted_journal(order.company, invoice_date, "customer_invoice", f"Customer invoice {invoice.number} - {order.customer.name}", gl_lines, user=user, reference=order.number, description=f"Sales order {order.number}")
        invoice.status = CustomerInvoice.Status.POSTED
        invoice.posted_by = user
        invoice.posted_at = timezone.now()
        invoice.save(update_fields=["status", "posted_by", "posted_at"])
        order.status = SalesOrder.Status.INVOICED
        order.save(update_fields=["status", "updated_at"])
        log_audit(order.company, user, "POST", "CustomerInvoice", f"Posted customer invoice {invoice.number} for {order.number}; journal {journal.number}", entity_id=invoice.pk, metadata={"journal": journal.number})
        return invoice


def record_customer_payment(invoice, amount, user, *, payment_date=None, method=CustomerPayment.Method.BANK_TRANSFER, reference="", bank_account=None):
    amount = money(amount)
    if amount <= 0:
        raise ValidationError("Payment amount must be greater than zero.")
    payment_date = payment_date or timezone.localdate()
    with transaction.atomic():
        invoice = CustomerInvoice.objects.select_for_update().select_related("customer", "company").get(pk=invoice.pk)
        if invoice.status not in {CustomerInvoice.Status.POSTED, CustomerInvoice.Status.PARTIALLY_PAID}:
            raise ValidationError("Only a posted or partially paid customer invoice can receive payment.")
        if amount > invoice.outstanding_amount:
            raise ValidationError(f"Receipt {amount} exceeds outstanding amount {invoice.outstanding_amount}.")
        customer = invoice.customer
        if not customer.is_active or customer.on_hold:
            raise ValidationError("The customer is inactive or on hold.")
        if bank_account is None:
            role = MainAccount.SystemRole.CASH if method == CustomerPayment.Method.CASH else MainAccount.SystemRole.BANK
            bank_account = system_account(invoice.company, role)
        if bank_account.company_id != invoice.company_id:
            raise ValidationError("Bank account belongs to another company.")
        payment = CustomerPayment.objects.create(company=invoice.company, number=next_number(invoice.company, "CR"), customer=customer, invoice=invoice, payment_date=payment_date, amount=amount, method=method, reference=reference[:80], bank_account=bank_account, created_by=user)
        journal = create_posted_journal(invoice.company, payment_date, "customer_payment", f"Customer receipt {payment.number} - {customer.name}", [
            {"account": bank_account, "debit": amount, "description": f"Receipt {payment.number} {method} from {customer.name}"},
            {"account": system_account(invoice.company, MainAccount.SystemRole.AR), "credit": amount, "description": f"Receipt against invoice {invoice.number}"},
        ], user=user, reference=payment.number, description=f"Customer payment for invoice {invoice.number}")
        invoice.paid_amount += amount
        invoice.status = CustomerInvoice.Status.PAID if invoice.paid_amount >= invoice.total_amount else CustomerInvoice.Status.PARTIALLY_PAID
        invoice.save(update_fields=["paid_amount", "status"])
        log_audit(invoice.company, user, "RECEIPT", "CustomerInvoice", f"Received {amount} against customer invoice {invoice.number}; receipt {payment.number}", entity_id=invoice.pk, metadata={"payment": payment.number, "journal": journal.number})
        return payment
