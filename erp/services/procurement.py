from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models import F
from django.utils import timezone

from erp.models import (
    InventoryTransaction, MainAccount, Payment, Product, ProductReceipt, ProductReceiptLine, PurchaseOrder,
    PurchaseOrderLine, PurchaseRequisition, RFQ, Vendor, VendorInvoice, VendorInvoiceLine, VendorQuotation,
    VendorQuotationLine, Warehouse, WarehouseLocation,
)
from erp.services.audit import log_audit
from erp.services.finance import create_posted_journal, money, system_account
from erp.services.inventory import post_transaction
from erp.services.numbering import next_number
from erp.services.workflow import submit_for_workflow


def recalculate_purchase_order(po):
    lines = list(po.lines.all())
    po.subtotal = sum((line.line_total for line in lines), Decimal("0.00"))
    po.tax_amount = sum((line.tax_amount for line in lines), Decimal("0.00"))
    po.total_amount = po.subtotal + po.tax_amount
    po.save(update_fields=["subtotal", "tax_amount", "total_amount", "updated_at"])


def create_purchase_order(company, vendor, user, lines, *, requisition=None, rfq=None, order_date=None, expected_date=None, delivery_terms="", notes=""):
    if not lines:
        raise ValidationError("A purchase order needs at least one line.")
    if not vendor.is_active or vendor.on_hold:
        raise ValidationError("Purchase orders require an active vendor that is not on hold.")
    if vendor.company_id != company.id:
        raise ValidationError("Vendor does not belong to the selected company.")
    with transaction.atomic():
        order_date = order_date or timezone.localdate()
        po = PurchaseOrder.objects.create(
            company=company, number=next_number(company, "PO"), vendor=vendor, requisition=requisition, rfq=rfq,
            order_date=order_date, expected_date=expected_date or order_date, delivery_terms=delivery_terms[:120],
            currency=vendor.currency or company.currency, requested_by=user, notes=notes,
        )
        for index, raw in enumerate(lines, start=1):
            product = raw["product"] if isinstance(raw["product"], Product) else Product.objects.get(pk=raw["product"], company=company)
            if product.company_id != company.id or not product.is_active or not product.is_released:
                raise ValidationError(f"{product.code} is not a released product of {company.code}.")
            warehouse = raw.get("warehouse") or raw.get("warehouse_id")
            if not isinstance(warehouse, Warehouse):
                warehouse = Warehouse.objects.filter(pk=warehouse, company=company, is_active=True).first() if warehouse else None
            if warehouse is None:
                warehouse = Warehouse.objects.filter(company=company, is_active=True).order_by("code").first()
            if warehouse is None or warehouse.company_id != company.id:
                raise ValidationError("A valid active warehouse is required for every purchase order line.")
            quantity = Decimal(raw["quantity"])
            unit_price = raw.get("unit_price")
            unit_price = product.purchase_price if unit_price in (None, "") else Decimal(unit_price)
            tax_rate = raw.get("tax_rate")
            tax_rate = product.tax_rate if tax_rate in (None, "") else Decimal(tax_rate)
            if quantity <= 0 or unit_price < 0 or tax_rate < 0:
                raise ValidationError("Purchase order quantities must be positive and prices/tax cannot be negative.")
            PurchaseOrderLine.objects.create(
                purchase_order=po, line_number=index, product=product, description=(raw.get("description") or product.name)[:255],
                quantity=quantity, unit_price=unit_price, tax_rate=tax_rate, warehouse=warehouse,
            )
        recalculate_purchase_order(po)
        log_audit(company, user, "CREATE", "PurchaseOrder", f"Created purchase order {po.number} for {vendor.name}", entity_id=po.pk)
        return po


def create_po_from_requisition(requisition, vendor, user, *, warehouse=None, expected_date=None):
    if requisition.status != PurchaseRequisition.Status.APPROVED:
        raise ValidationError("Only an approved purchase requisition can be converted to a purchase order.")
    warehouse = warehouse or Warehouse.objects.filter(company=requisition.company, is_active=True).order_by("code").first()
    if not warehouse:
        raise ValidationError("Create an active warehouse before raising purchase orders.")
    lines = [{"product": line.product, "quantity": line.quantity, "unit_price": line.estimated_unit_price, "tax_rate": line.product.tax_rate, "warehouse": warehouse, "description": line.description or line.product.name} for line in requisition.lines.select_related("product")]
    return create_purchase_order(requisition.company, vendor, user, lines, requisition=requisition, expected_date=expected_date)


def submit_purchase_requisition(requisition, user):
    if not requisition.lines.exists():
        raise ValidationError("A purchase requisition requires at least one line.")
    if requisition.status not in {PurchaseRequisition.Status.DRAFT, PurchaseRequisition.Status.REJECTED}:
        raise ValidationError("Only a draft or rejected requisition can be submitted.")
    with transaction.atomic():
        submit_for_workflow(requisition, "purchase_requisition", user)
        requisition.submitted_at = timezone.now()
        requisition.save(update_fields=["submitted_at", "updated_at"])
    return requisition


def submit_purchase_order(po, user):
    if not po.lines.exists():
        raise ValidationError("A purchase order requires at least one line.")
    if not po.vendor.is_active or po.vendor.on_hold:
        raise ValidationError("The purchase order vendor is inactive or on hold.")
    with transaction.atomic():
        submit_for_workflow(po, "purchase_order", user)
        po.submitted_at = timezone.now()
        po.save(update_fields=["submitted_at", "updated_at"])
    return po


def create_rfq(company, requisition, vendors, deadline, user, *, title=None, notes=""):
    if requisition.status != PurchaseRequisition.Status.APPROVED:
        raise ValidationError("RFQs can only be raised for approved requisitions.")
    if requisition.company_id != company.id:
        raise ValidationError("Requisition belongs to another company.")
    vendor_list = list(vendors)
    if not vendor_list:
        raise ValidationError("Select at least one vendor for the RFQ.")
    if any(v.company_id != company.id or not v.is_active or v.on_hold for v in vendor_list):
        raise ValidationError("All RFQ vendors must be active, not on hold and belong to the company.")
    with transaction.atomic():
        rfq = RFQ.objects.create(company=company, number=next_number(company, "RFQ"), title=(title or f"RFQ for {requisition.title}")[:150], requisition=requisition, deadline=deadline, notes=notes, created_by=user)
        rfq.vendors.set(vendor_list)
        log_audit(company, user, "CREATE", "RFQ", f"Created RFQ {rfq.number} for {len(vendor_list)} vendor(s)", entity_id=rfq.pk)
        return rfq


def add_vendor_quotation(rfq, vendor, quote_number, quote_date, valid_until, lines_data, user, notes=""):
    if rfq.status != RFQ.Status.OPEN:
        raise ValidationError("Quotations can only be added to an open RFQ.")
    if not rfq.vendors.filter(pk=vendor.pk).exists():
        raise ValidationError("This vendor was not invited to the RFQ.")
    if not lines_data:
        raise ValidationError("Enter at least one quotation line.")
    quote_number = (quote_number or f"{rfq.number}-{vendor.vendor_code}").strip()
    if VendorQuotation.objects.filter(company=rfq.company, quote_number=quote_number).exists():
        raise ValidationError("A vendor quotation with this quote number already exists.")
    with transaction.atomic():
        quotation = VendorQuotation.objects.create(company=rfq.company, rfq=rfq, vendor=vendor, quote_number=quote_number, quote_date=quote_date or timezone.localdate(), valid_until=valid_until, notes=notes, created_by=user)
        seen = set()
        for raw in lines_data:
            req_line = raw["requisition_line"] if hasattr(raw["requisition_line"], "pk") else next(l for l in rfq.requisition.lines.all() if l.pk == int(raw["requisition_line"]))
            if req_line.requisition_id != rfq.requisition_id:
                raise ValidationError("Quotation line does not belong to this RFQ's requisition.")
            if req_line.pk in seen:
                raise ValidationError("A requisition line can only appear once on a quotation.")
            seen.add(req_line.pk)
            quantity = Decimal(raw.get("quantity") or req_line.quantity)
            unit_price = Decimal(raw["unit_price"])
            if quantity <= 0 or unit_price < 0 or quantity > req_line.quantity:
                raise ValidationError("Quotation quantity must be positive and cannot exceed the requisition quantity.")
            VendorQuotationLine.objects.create(quotation=quotation, requisition_line=req_line, product=req_line.product, description=req_line.description or req_line.product.name, quantity=quantity, unit_price=unit_price)
        log_audit(rfq.company, user, "CREATE", "VendorQuotation", f"Recorded quotation {quote_number} from {vendor.name} on {rfq.number}", entity_id=quotation.pk)
        return quotation


def award_quotation(quotation, user, warehouse=None):
    """Award a quotation after comparing quotes, create a draft PO and reject competing quotes."""
    with transaction.atomic():
        quotation = VendorQuotation.objects.select_for_update().select_related("rfq", "vendor", "company").get(pk=quotation.pk)
        rfq = RFQ.objects.select_for_update().get(pk=quotation.rfq_id)
        if rfq.status != RFQ.Status.OPEN:
            raise ValidationError("The RFQ is no longer open for award.")
        if quotation.status not in {VendorQuotation.Status.RECEIVED, VendorQuotation.Status.SHORTLISTED}:
            raise ValidationError("Only a received or shortlisted quotation can be awarded.")
        lines = []
        for q_line in quotation.lines.select_related("product", "requisition_line"):
            if q_line.product_id != q_line.requisition_line.product_id:
                raise ValidationError("Quotation line product does not match the requisition line.")
            lines.append({"product": q_line.product, "quantity": q_line.quantity, "unit_price": q_line.unit_price, "tax_rate": q_line.product.tax_rate, "description": q_line.description or q_line.product.name, "warehouse": warehouse})
        po = create_purchase_order(quotation.company, quotation.vendor, user, lines, requisition=rfq.requisition, rfq=rfq)
        quotation.status = VendorQuotation.Status.AWARDED
        quotation.save(update_fields=["status"])
        rfq.quotations.exclude(pk=quotation.pk).update(status=VendorQuotation.Status.REJECTED)
        rfq.status = RFQ.Status.AWARDED
        rfq.save(update_fields=["status"])
        log_audit(quotation.company, user, "AWARD", "VendorQuotation", f"Awarded quotation {quotation.quote_number} from {quotation.vendor.name}; created PO {po.number}", entity_id=quotation.pk, metadata={"po": po.number, "rfq": rfq.number})
        return po


def _default_location(warehouse, location=None):
    if location is not None:
        if not isinstance(location, WarehouseLocation) or location.warehouse_id != warehouse.id:
            raise ValidationError("Receiving location does not belong to the line warehouse.")
        if not location.is_active:
            raise ValidationError("Receiving location is inactive.")
        return location
    loc = warehouse.locations.filter(is_active=True, location_type=WarehouseLocation.LocationType.STORAGE).order_by("code").first() or warehouse.locations.filter(is_active=True).order_by("code").first()
    if not loc:
        raise ValidationError(f"Warehouse {warehouse.code} has no active locations.")
    return loc


def create_product_receipt(po, lines_data, receipt_date, user, notes=""):
    """Post a product receipt: receipt quantities, stock, GL accrual and PO status change in one transaction."""
    if not lines_data:
        raise ValidationError("Enter at least one quantity to receive.")
    with transaction.atomic():
        po = PurchaseOrder.objects.select_for_update().get(pk=po.pk)
        if not po.is_receivable:
            raise ValidationError("Only confirmed or partially received purchase orders can be received.")
        receipt = ProductReceipt.objects.create(
            company=po.company, number=next_number(po.company, "GRN"), purchase_order=po,
            receipt_date=receipt_date or timezone.localdate(), notes=notes[:255], created_by=user,
            status=ProductReceipt.Status.POSTED,
        )
        accrual_total = Decimal("0.00")
        accrual_lines = []
        touched = set()
        for raw in lines_data:
            raw_line = raw.get("po_line") or raw.get("purchase_order_line") or raw.get("purchase_order_line_id")
            po_line = raw_line if isinstance(raw_line, PurchaseOrderLine) else PurchaseOrderLine.objects.select_for_update().get(pk=raw_line)
            if po_line.purchase_order_id != po.id:
                raise ValidationError("Receipt line does not belong to this purchase order.")
            if po_line.pk in touched:
                raise ValidationError("A purchase order line can only appear once per receipt.")
            touched.add(po_line.pk)
            quantity = Decimal(raw["quantity"])
            if quantity <= 0:
                raise ValidationError("Receipt quantities must be positive.")
            remaining = po_line.quantity - po_line.received_quantity
            if quantity > remaining:
                raise ValidationError(f"Cannot receive {quantity} {po_line.product.code}: only {remaining} remain on PO line {po_line.line_number}.")
            if po_line.product.product_type == Product.ProductType.ITEM:
                location = _default_location(po_line.warehouse, raw.get("location") or raw.get("location_id"))
            else:
                location = None
            ProductReceiptLine.objects.create(receipt=receipt, purchase_order_line=po_line, product=po_line.product, warehouse=po_line.warehouse, location=location, quantity=quantity, unit_cost=po_line.unit_price)
            po_line.received_quantity += quantity
            po_line.save(update_fields=["received_quantity"])
            if po_line.product.product_type == Product.ProductType.ITEM:
                post_transaction(po.company, po_line.product, po_line.warehouse, location, quantity, InventoryTransaction.Type.PURCHASE_RECEIPT, reference_type="ProductReceipt", reference_id=receipt.pk, reference_number=receipt.number, unit_cost=po_line.unit_price, transaction_date=receipt.receipt_date, notes=f"Receipt on {po.number}", user=user)
                value = money(quantity * po_line.unit_price)
                accrual_total += value
                account = po_line.product.inventory_account or system_account(po.company, MainAccount.SystemRole.INVENTORY)
                accrual_lines.append({"account": account, "debit": value, "description": f"Receipt {receipt.number} - {po_line.product.code}"})
        if not touched:
            raise ValidationError("Enter at least one receipt line.")
        if accrual_total > 0:
            accrual_lines.append({"account": system_account(po.company, MainAccount.SystemRole.GRNI), "credit": accrual_total, "description": f"Goods received not invoiced - {po.number}"})
            create_posted_journal(po.company, receipt.receipt_date, "product_receipt", f"Product receipt {receipt.number} - {po.number}", accrual_lines, user=user, reference=receipt.number, description=f"Accrual for vendor {po.vendor.name}")
        all_received = all(l.received_quantity >= l.quantity for l in po.lines.all())
        po.status = PurchaseOrder.Status.RECEIVED if all_received else PurchaseOrder.Status.PARTIALLY_RECEIVED
        po.save(update_fields=["status", "updated_at"])
        receipt.posted_by = user
        receipt.posted_at = timezone.now()
        receipt.save(update_fields=["posted_by", "posted_at"])
        log_audit(po.company, user, "POST", "ProductReceipt", f"Posted product receipt {receipt.number} against {po.number}", entity_id=receipt.pk)
        return receipt


def refresh_invoice_match(invoice):
    """Compare PO, product receipts and vendor invoice; flag all price, quantity and tax discrepancies."""
    invoice = VendorInvoice.objects.select_related("purchase_order", "vendor", "company").get(pk=invoice.pk)
    discrepancies = []
    subtotal = Decimal("0.00")
    tax_amount = Decimal("0.00")
    lines = list(invoice.lines.select_related("purchase_order_line", "purchase_order_line__product").order_by("pk"))
    if not lines:
        discrepancies.append("Invoice has no lines.")
    if invoice.vendor_id != invoice.purchase_order.vendor_id:
        discrepancies.append("Invoice vendor does not match the purchase order vendor.")
    for line in lines:
        po_line = line.purchase_order_line
        if po_line.purchase_order_id != invoice.purchase_order_id:
            discrepancies.append(f"Line {po_line.line_number} does not belong to this purchase order.")
            continue
        if line.product_id != po_line.product_id:
            discrepancies.append(f"Line {po_line.line_number}: product differs from the purchase order.")
        remaining_invoiceable = po_line.received_quantity - po_line.invoiced_quantity
        if line.quantity > remaining_invoiceable:
            discrepancies.append(f"{line.product.code}: invoiced {line.quantity} exceeds received-not-invoiced quantity {remaining_invoiceable} (ordered {po_line.quantity}, received {po_line.received_quantity}).")
        if line.unit_price != po_line.unit_price:
            discrepancies.append(f"{line.product.code}: invoice price {line.unit_price} differs from PO price {po_line.unit_price}.")
        if line.tax_rate != po_line.tax_rate:
            discrepancies.append(f"{line.product.code}: invoice tax rate {line.tax_rate}% differs from PO tax rate {po_line.tax_rate}%.")
        subtotal += line.line_total
        tax_amount += line.tax_amount
    invoice.subtotal = subtotal
    invoice.tax_amount = tax_amount
    invoice.total_amount = subtotal + tax_amount
    invoice.status = VendorInvoice.Status.DISCREPANCY if discrepancies else VendorInvoice.Status.MATCHED
    invoice.match_notes = "\n".join(discrepancies) if discrepancies else "Matched: purchase order, product receipt and invoice agree on quantity, price and tax; three-way match passed."
    invoice.save(update_fields=["subtotal", "tax_amount", "total_amount", "status", "match_notes", "updated_at"])
    return invoice


def create_vendor_invoice(po, vendor_invoice_number, invoice_date, due_date, user, lines_data=None, notes=""):
    vendor_invoice_number = (vendor_invoice_number or "").strip()
    if not vendor_invoice_number:
        raise ValidationError("A vendor invoice reference is required.")
    if po.vendor_id is None:
        raise ValidationError("Purchase order has no vendor.")
    if VendorInvoice.objects.filter(company=po.company, vendor=po.vendor, vendor_invoice_number=vendor_invoice_number).exists():
        raise ValidationError("This vendor invoice reference has already been recorded for this vendor.")
    if due_date < invoice_date:
        raise ValidationError("Due date cannot be before the invoice date.")
    with transaction.atomic():
        po = PurchaseOrder.objects.select_for_update().get(pk=po.pk)
        if not po.is_invoiceable:
            raise ValidationError("Invoices can only be raised against an approved/confirmed purchase order.")
        if lines_data is None:
            lines_data = []
            for line in po.lines.all():
                received_remaining = line.received_quantity - line.invoiced_quantity
                if received_remaining > 0:
                    lines_data.append({"purchase_order_line": line, "quantity": received_remaining})
                elif line.received_quantity == 0 and line.quantity > line.invoiced_quantity:
                    lines_data.append({"purchase_order_line": line, "quantity": line.quantity - line.invoiced_quantity})
        if not lines_data:
            raise ValidationError("There is no received quantity available to invoice on this purchase order.")
        invoice = VendorInvoice.objects.create(
            company=po.company, number=next_number(po.company, "VI"), vendor=po.vendor, purchase_order=po,
            vendor_invoice_number=vendor_invoice_number, invoice_date=invoice_date or timezone.localdate(), due_date=due_date,
            status=VendorInvoice.Status.DRAFT, notes=notes, created_by=user,
        )
        seen = set()
        for raw in lines_data:
            raw_line = raw.get("purchase_order_line") or raw.get("purchase_order_line_id") or raw.get("po_line")
            po_line = raw_line if isinstance(raw_line, PurchaseOrderLine) else PurchaseOrderLine.objects.get(pk=raw_line)
            if po_line.purchase_order_id != po.id:
                raise ValidationError("Invoice line does not belong to this purchase order.")
            if po_line.pk in seen:
                raise ValidationError("A purchase order line can only appear once on a vendor invoice.")
            seen.add(po_line.pk)
            quantity = Decimal(raw["quantity"])
            unit_price = raw.get("unit_price")
            unit_price = po_line.unit_price if unit_price in (None, "") else Decimal(unit_price)
            tax_rate = raw.get("tax_rate")
            tax_rate = po_line.tax_rate if tax_rate in (None, "") else Decimal(tax_rate)
            max_qty = po_line.quantity - po_line.invoiced_quantity
            if quantity <= 0 or quantity > max_qty:
                raise ValidationError(f"Invoice quantity for {po_line.product.code} must be positive and cannot exceed {max_qty} not yet invoiced.")
            if unit_price < 0 or tax_rate < 0:
                raise ValidationError("Invoice prices and tax rates cannot be negative.")
            VendorInvoiceLine.objects.create(invoice=invoice, purchase_order_line=po_line, product=po_line.product, description=raw.get("description") or po_line.description or po_line.product.name, quantity=quantity, unit_price=unit_price, tax_rate=tax_rate)
        invoice = refresh_invoice_match(invoice)
        log_audit(po.company, user, "CREATE", "VendorInvoice", f"Created vendor invoice {invoice.number} ({vendor_invoice_number}) for {po.vendor.name}: {invoice.get_status_display()}", entity_id=invoice.pk)
        return invoice


def submit_vendor_invoice(invoice, user):
    if invoice.status == VendorInvoice.Status.REJECTED:
        invoice = refresh_invoice_match(invoice)
    if invoice.status != VendorInvoice.Status.MATCHED:
        raise ValidationError("The vendor invoice must pass three-way matching before it can be submitted for approval.")
    if not invoice.lines.exists():
        raise ValidationError("Invoice has no lines.")
    with transaction.atomic():
        submit_for_workflow(invoice, "vendor_invoice", user)
        invoice.submitted_at = timezone.now()
        invoice.save(update_fields=["submitted_at", "updated_at"])
    return invoice


def post_vendor_invoice(invoice, user):
    """Post an approved invoice: clear GRNI, record price variance and input tax, credit AP, update PO invoiced qty."""
    with transaction.atomic():
        invoice = VendorInvoice.objects.select_for_update().get(pk=invoice.pk)
        if invoice.status != VendorInvoice.Status.APPROVED:
            raise ValidationError("Only an approved vendor invoice can be posted.")
        if invoice.total_amount <= 0:
            raise ValidationError("A zero-value vendor invoice cannot be posted to the ledger.")
        po = PurchaseOrder.objects.select_for_update().get(pk=invoice.purchase_order_id)
        gl_lines = []
        variance_total = Decimal("0.00")
        touched_lines = []
        for line in invoice.lines.select_related("purchase_order_line", "product"):
            po_line = PurchaseOrderLine.objects.select_for_update().get(pk=line.purchase_order_line_id)
            remaining = po_line.received_quantity - po_line.invoiced_quantity
            if line.quantity > remaining:
                raise ValidationError(f"{line.product.code}: cannot post; only {remaining} received units remain uninvoiced.")
            touched_lines.append((po_line, line))
            if line.product.product_type == Product.ProductType.ITEM:
                po_value = money(line.quantity * po_line.unit_price)
                # Product receipts accrued at PO price to GRNI; the invoice clears that accrual at the same price.
                grni = system_account(po.company, MainAccount.SystemRole.GRNI)
                gl_lines.append({"account": grni, "debit": po_value, "description": f"Clear GRNI {invoice.number} - {line.product.code}"})
                variance_total += line.line_total - po_value
            else:
                expense = line.product.expense_account or system_account(po.company, MainAccount.SystemRole.EXPENSE)
                gl_lines.append({"account": expense, "debit": line.line_total, "description": f"Service {line.product.code} - {invoice.vendor_invoice_number}"})
        if invoice.tax_amount > 0:
            gl_lines.append({"account": system_account(po.company, MainAccount.SystemRole.INPUT_TAX), "debit": invoice.tax_amount, "description": f"Input tax - {invoice.vendor_invoice_number}"})
        if variance_total > 0:
            gl_lines.append({"account": system_account(po.company, MainAccount.SystemRole.PRICE_VARIANCE), "debit": money(variance_total), "description": f"Unfavourable purchase price variance - {invoice.vendor_invoice_number}"})
        elif variance_total < 0:
            gl_lines.append({"account": system_account(po.company, MainAccount.SystemRole.PRICE_VARIANCE), "credit": money(-variance_total), "description": f"Favourable purchase price variance - {invoice.vendor_invoice_number}"})
        gl_lines.append({"account": system_account(po.company, MainAccount.SystemRole.AP), "credit": invoice.total_amount, "description": f"Vendor payable {invoice.vendor.name} - {invoice.vendor_invoice_number}"})
        journal = create_posted_journal(po.company, invoice.invoice_date, "vendor_invoice", f"Vendor invoice {invoice.vendor_invoice_number} - {invoice.vendor.name}", gl_lines, user=user, reference=invoice.vendor_invoice_number, description=f"Vendor invoice {invoice.number} against {po.number}")
        for po_line, line in touched_lines:
            po_line.invoiced_quantity += line.quantity
            po_line.save(update_fields=["invoiced_quantity"])
        invoice.status = VendorInvoice.Status.POSTED
        invoice.posted_by = user
        invoice.posted_at = timezone.now()
        invoice.save(update_fields=["status", "posted_by", "posted_at", "updated_at"])
        lines_now = list(po.lines.all())
        fully_received = all(l.received_quantity >= l.quantity for l in lines_now)
        fully_invoiced = all(l.invoiced_quantity >= l.quantity for l in lines_now)
        if fully_received and fully_invoiced:
            po.status = PurchaseOrder.Status.INVOICED
            po.save(update_fields=["status", "updated_at"])
        log_audit(po.company, user, "POST", "VendorInvoice", f"Posted vendor invoice {invoice.number} ({invoice.vendor_invoice_number}), journal {journal.number}", entity_id=invoice.pk, metadata={"journal": journal.number})
        return invoice


def record_vendor_payment(invoice, amount, user, *, payment_date=None, method=Payment.Method.BANK_TRANSFER, reference="", bank_account=None):
    amount = money(amount)
    if amount <= 0:
        raise ValidationError("Payment amount must be greater than zero.")
    payment_date = payment_date or timezone.localdate()
    with transaction.atomic():
        invoice = VendorInvoice.objects.select_for_update().get(pk=invoice.pk)
        if invoice.status not in {VendorInvoice.Status.POSTED, VendorInvoice.Status.PARTIALLY_PAID}:
            raise ValidationError("Only a posted or partially paid vendor invoice can be paid.")
        if amount > invoice.outstanding_amount:
            raise ValidationError(f"Payment {amount} exceeds outstanding amount {invoice.outstanding_amount}.")
        if bank_account is None:
            role = MainAccount.SystemRole.CASH if method == Payment.Method.CASH else MainAccount.SystemRole.BANK
            bank_account = system_account(invoice.company, role)
        if bank_account.company_id != invoice.company_id:
            raise ValidationError("Bank account belongs to another company.")
        vendor = invoice.vendor
        if not vendor.is_active or vendor.on_hold:
            raise ValidationError("Cannot pay a vendor that is inactive or on hold.")
        payment = Payment.objects.create(
            company=invoice.company, number=next_number(invoice.company, "VP"), vendor=vendor, invoice=invoice,
            payment_date=payment_date, amount=amount, method=method, reference=reference[:80], bank_account=bank_account, created_by=user,
        )
        journal = create_posted_journal(invoice.company, payment_date, "vendor_payment", f"Vendor payment {payment.number} - {vendor.name}", [
            {"account": system_account(invoice.company, MainAccount.SystemRole.AP), "debit": amount, "description": f"Pay {vendor.name} invoice {invoice.vendor_invoice_number}"},
            {"account": bank_account, "credit": amount, "description": f"Payment {payment.number} {method}"},
        ], user=user, reference=payment.number, description=f"Payment of vendor invoice {invoice.number}")
        invoice.paid_amount += amount
        invoice.status = VendorInvoice.Status.PAID if invoice.paid_amount >= invoice.total_amount else VendorInvoice.Status.PARTIALLY_PAID
        invoice.save(update_fields=["paid_amount", "status", "updated_at"])
        log_audit(invoice.company, user, "PAY", "VendorInvoice", f"Paid {amount} against vendor invoice {invoice.number}; payment {payment.number}", entity_id=invoice.pk, metadata={"payment": payment.number, "journal": journal.number})
        return payment
