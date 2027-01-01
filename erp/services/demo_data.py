from datetime import date
from decimal import Decimal

from django.db import transaction

from erp.models import (
    Customer, InventoryReservation, InventoryTransaction, MainAccount, Payment, Product, ProductCategory,
    PurchaseRequisition, PurchaseRequisitionLine, Role, StockTransfer, UnitOfMeasure, User,
    CustomerGroup, CustomerPayment, Vendor, VendorGroup, Warehouse, WarehouseLocation, Workflow,
    WorkflowApproval, WorkflowLevel,
)
from erp.services.finance import create_posted_journal, money, save_journal, submit_journal, post_journal
from erp.services.inventory import complete_transfer, create_reservation, post_adjustment, post_transaction
from erp.services.manufacturing import (
    create_bom, create_production_order, create_route, release_production_order,
    report_production, start_production_order,
)
from erp.services.numbering import next_number
from erp.services.procurement import (
    add_vendor_quotation, award_quotation, create_product_receipt, create_purchase_order,
    create_rfq, create_vendor_invoice, post_vendor_invoice, record_vendor_payment,
    submit_purchase_order, submit_purchase_requisition, submit_vendor_invoice,
)
from erp.services.sales import (
    accept_sales_quotation, complete_packing, complete_pick, confirm_sales_order, confirm_shipment,
    create_customer_invoice, create_pick_list, create_sales_order, create_sales_order_from_quotation,
    create_sales_quotation, record_customer_payment, send_sales_quotation,
)
from erp.services.workflow import approve_step, current_approvals

ZERO = Decimal("0.00")

ROLE_DEFINITIONS = {
    "finance_manager": ("Finance Manager", ["finance.view", "finance.manage", "workflow.view", "workflow.manage", "reports.view", "core.audit"]),
    "procurement_manager": ("Procurement Manager", ["procurement.view", "procurement.manage", "inventory.view", "workflow.view", "workflow.manage", "reports.view"]),
    "sales_manager": ("Sales Manager", ["sales.view", "sales.manage", "inventory.view", "reports.view"]),
    "production_manager": ("Production Manager", ["manufacturing.view", "manufacturing.manage", "inventory.view", "workflow.view", "reports.view"]),
    "auditor": ("Auditor", ["core.audit", "finance.view", "procurement.view", "inventory.view", "sales.view", "manufacturing.view", "workflow.view", "reports.view"]),
}

DEMO_USERS = {
    "finance.manager": "finance_manager",
    "procurement.manager": "procurement_manager",
    "sales.manager": "sales_manager",
    "production.manager": "production_manager",
    "auditor": "auditor",
}

WORKFLOWS = {
    Workflow.TransactionType.PURCHASE_REQUISITION: ("Purchase Requisition Approval", [(1, "Procurement review", "procurement_manager")]),
    Workflow.TransactionType.PURCHASE_ORDER: ("Purchase Order Approval", [(1, "Procurement approval", "procurement_manager"), (2, "Finance approval", "finance_manager")]),
    Workflow.TransactionType.VENDOR_INVOICE: ("Vendor Invoice Approval", [(1, "Finance approval", "finance_manager")]),
    Workflow.TransactionType.JOURNAL: ("General Journal Approval", [(1, "Finance approval", "finance_manager")]),
}


def _ensure_roles(company, admin, password, stdout):
    from erp.models import Permission

    users = {}
    for code, (name, permission_codes) in ROLE_DEFINITIONS.items():
        role, _ = Role.objects.get_or_create(code=code, defaults={"name": name, "description": f"Demo {name}", "is_system": True})
        role.permissions.set(Permission.objects.filter(code__in=permission_codes))
        users[code] = role
    user_objects = {}
    for username, role_code in DEMO_USERS.items():
        user, created = User.objects.get_or_create(username=username, defaults={"email": f"{username}@lemonerp.local", "first_name": "Demo", "last_name": role_code.replace("_", " ").title()})
        if created:
            user.set_password(password)
        user.role = users[role_code]
        user.current_company = company
        user.is_staff = False
        user.save()
        user.companies.add(company)
        user_objects[role_code] = user
    user_objects["super_admin"] = admin
    return users, user_objects


def _ensure_workflows(company, roles, stdout):
    for transaction_type, (name, levels) in WORKFLOWS.items():
        workflow = Workflow.objects.filter(company=company, transaction_type=transaction_type, is_active=True).first()
        if workflow is None:
            workflow = Workflow.objects.create(company=company, name=name, transaction_type=transaction_type, description=f"Demo approval workflow for {name}")
        for level_number, level_name, role_code in levels:
            WorkflowLevel.objects.get_or_create(workflow=workflow, level_number=level_number, defaults={"name": level_name, "role": roles[role_code]}
            )


def _approve_all(obj, transaction_type, users, comment="Approved in demo data"):
    while True:
        step = current_approvals(obj, transaction_type).filter(status=WorkflowApproval.Status.PENDING).first()
        if step is None:
            return obj
        role_code = step.assigned_role.code if step.assigned_role_id else None
        actor = step.assigned_to if step.assigned_to_id else users[role_code]
        approve_step(step, actor, comment)
        obj.refresh_from_db()


def _master_data(company, admin):
    uoms = {}
    for code, name in [("EA", "Each"), ("KG", "Kilogram"), ("LTR", "Litre"), ("BOX", "Box")]:
        uoms[code], _ = UnitOfMeasure.objects.get_or_create(company=company, code=code, defaults={"name": name})
    categories = {}
    for code, name in [("RAW", "Raw Materials"), ("FIN", "Finished Goods"), ("PACK", "Packaging"), ("TRADE", "Trading Goods")]:
        categories[code], _ = ProductCategory.objects.get_or_create(company=company, code=code, defaults={"name": name})
    inventory_account = MainAccount.objects.get(company=company, system_role=MainAccount.SystemRole.INVENTORY)
    expense_account = MainAccount.objects.get(company=company, system_role=MainAccount.SystemRole.EXPENSE)
    products = {}

    def product(code, name, uom, category, purchase, standard, sales, reorder, tax="18.00"):
        obj, _ = Product.objects.get_or_create(
            company=company, code=code,
            defaults={
                "name": name, "category": categories[category], "uom": uoms[uom],
                "standard_cost": Decimal(standard), "purchase_price": Decimal(purchase),
                "sales_price": Decimal(sales), "tax_rate": Decimal(tax),
                "reorder_point": Decimal(reorder), "is_released": True, "is_active": True,
                "inventory_account": inventory_account, "expense_account": expense_account,
            },
        )
        products[code] = obj
        return obj

    product("RAW-ALUM", "Aluminium Sheet 1.2mm", "KG", "RAW", "420", "420", "0", "80")
    product("RAW-MOTOR", "Electric Motor 0.5HP", "EA", "RAW", "1800", "1800", "0", "15")
    product("RAW-CONT", "Mixer Control Board", "EA", "RAW", "950", "950", "0", "15")
    product("RAW-PACK", "Carton Packaging", "EA", "PACK", "45", "45", "0", "100")
    product("FG-MIXER", "Lemon Smart Mixer 750W", "EA", "FIN", "0", "3800", "6499", "8")
    product("FG-BLENDER", "Lemon Turbo Blender", "EA", "FIN", "0", "2600", "4499", "10")
    product("FG-KETTLE", "Lemon Electric Kettle 1.5L", "EA", "FIN", "0", "1400", "2499", "8")
    product("TRADE-TOASTER", "Lemon Pop-Up Toaster", "EA", "TRADE", "1200", "1200", "2199", "20")

    warehouses = {}
    for code, name, city in [("WH-MAIN", "Main Warehouse", "Pune"), ("WH-NORTH", "North Distribution Centre", "Delhi")]:
        warehouse, _ = Warehouse.objects.get_or_create(company=company, code=code, defaults={"name": name, "address": f"{city}, India", "manager": admin})
        warehouses[code] = warehouse
        locations = [("RECV", "Receiving Bay", "Receiving"), ("STORE-A", "Storage A", "Storage"), ("STORE-B", "Storage B", "Storage"), ("PICK-1", "Picking Area", "Picking"), ("SHIP-1", "Shipping Dock", "Shipping")]
        for loc_code, loc_name, loc_type in locations:
            WarehouseLocation.objects.get_or_create(warehouse=warehouse, code=loc_code, defaults={"name": loc_name, "location_type": loc_type})

    vendor_groups = {}
    for code, name, terms in [("RAW-MAT", "Raw Material Suppliers", 30), ("COMP", "Component Suppliers", 30), ("PACK", "Packaging Suppliers", 15)]:
        vendor_groups[code], _ = VendorGroup.objects.get_or_create(company=company, code=code, defaults={"name": name, "payment_terms_days": terms, "default_expense_account": expense_account})
    vendors = {}
    vendor_data = [
        ("V-001", "SteelCore Metals Pvt Ltd", "RAW-MAT", "Rakesh Sharma", "SteelCore", "MH-27AABCS1234C1Z5"),
        ("V-002", "PrimeComponents India", "COMP", "Neha Verma", "PrimeComponents", "MH-27AAECP9876K1Z2"),
        ("V-003", "PackWell Supplies", "PACK", "Amit Patel", "PackWell", "GJ-24AAFFP4567L1Z9"),
    ]
    for code, name, group, contact, email_name, tax_id in vendor_data:
        vendors[code], _ = Vendor.objects.get_or_create(company=company, vendor_code=code, defaults={
            "name": name, "vendor_group": vendor_groups[group], "contact_person": contact,
            "email": f"accounts@{email_name.lower()}.example", "phone": "+91-98765-43210",
            "address": "MIDC Industrial Area, India", "tax_id": tax_id, "payment_terms_days": 30,
        })

    customer_groups = {}
    for code, name, terms in [("RETAIL", "Retail Customers", 30), ("WHOLESALE", "Wholesale Customers", 45), ("CORP", "Corporate Customers", 30)]:
        customer_groups[code], _ = CustomerGroup.objects.get_or_create(company=company, code=code, defaults={"name": name, "payment_terms_days": terms})
    customers = {}
    customer_data = [
        ("CUST-001", "Metro Retail Pvt Ltd", "RETAIL", "Vikram Desai", "Metro Retail", "27AAACM1234R1Z8", "2000000"),
        ("CUST-002", "Sunrise Appliances", "WHOLESALE", "Priya Nair", "Sunrise Appliances", "27AABCS5678M1Z4", "1500000"),
        ("CUST-003", "QuickMart Stores", "CORP", "Rahul Jain", "QuickMart", "27AACCQ9012N1Z1", "1000000"),
    ]
    for code, name, group, contact, email_name, tax_id, limit in customer_data:
        customers[code], _ = Customer.objects.get_or_create(company=company, customer_code=code, defaults={
            "name": name, "customer_group": customer_groups[group], "contact_person": contact,
            "email": f"purchase@{email_name.lower().replace(' ', '')}.example", "phone": "+91-91234-56789",
            "billing_address": "Business Park, India", "shipping_address": "Industrial Estate, India",
            "tax_id": tax_id, "payment_terms_days": 30, "credit_limit": Decimal(limit),
        })
    return products, warehouses, vendors, customers


def _opening_stock(company, admin, products, warehouses):
    wh = warehouses["WH-MAIN"]
    location = wh.locations.get(code="STORE-A")
    opening = {
        "RAW-ALUM": ("200", "420"), "RAW-MOTOR": ("60", "1800"), "RAW-CONT": ("50", "950"),
        "RAW-PACK": ("400", "45"), "FG-MIXER": ("20", "3800"), "FG-BLENDER": ("12", "2600"),
        "FG-KETTLE": ("30", "1400"), "TRADE-TOASTER": ("15", "1200"),
    }
    total_value = ZERO
    for code, (qty, cost) in opening.items():
        product = products[code]
        quantity = Decimal(qty)
        unit_cost = Decimal(cost)
        post_transaction(
            company, product, wh, location, quantity, InventoryTransaction.Type.OPENING,
            reference_type="Opening", reference_number="OPEN-2026", unit_cost=unit_cost,
            transaction_date=date(2026, 10, 1), notes="Opening stock for demo company", user=admin,
        )
        total_value += (quantity * unit_cost).quantize(Decimal("0.01"))
    bank = MainAccount.objects.get(company=company, system_role=MainAccount.SystemRole.BANK)
    share_capital = MainAccount.objects.get(company=company, system_role=MainAccount.SystemRole.SHARE_CAPITAL)
    inventory = MainAccount.objects.get(company=company, system_role=MainAccount.SystemRole.INVENTORY)
    create_posted_journal(company, date(2026, 10, 1), "opening", "Opening capital and inventory", [
        {"account": bank, "debit": Decimal("500000.00"), "description": "Opening bank balance"},
        {"account": inventory, "debit": total_value, "description": "Opening inventory at cost"},
        {"account": share_capital, "credit": Decimal("500000.00") + total_value, "description": "Opening share capital"},
    ], user=admin, reference="OPEN-2026", description="Demo opening balances for FY2026")


def _procurement(company, admin, users, products, warehouses, vendors):
    wh = warehouses["WH-MAIN"]
    requester = admin
    requisition = PurchaseRequisition.objects.create(
        company=company, number=next_number(company, "PR"), title="Q4 raw material replenishment",
        department="Production", justification="Replenish aluminium and motor stock for mixer production",
        required_date=date(2026, 12, 5), requested_by=requester,
    )
    PurchaseRequisitionLine.objects.create(requisition=requisition, line_number=1, product=products["RAW-ALUM"], description="Aluminium sheet for mixer body", quantity=Decimal("120"), estimated_unit_price=Decimal("420"))
    PurchaseRequisitionLine.objects.create(requisition=requisition, line_number=2, product=products["RAW-MOTOR"], description="Mixer motor", quantity=Decimal("20"), estimated_unit_price=Decimal("1800"))
    submit_purchase_requisition(requisition, requester)
    _approve_all(requisition, Workflow.TransactionType.PURCHASE_REQUISITION, users, "Requisition approved")

    requeue_lines = list(requisition.lines.select_related("product"))
    rfq = create_rfq(company, requisition, [vendors["V-001"], vendors["V-002"]], date(2026, 11, 10), admin, title="RFQ - Q4 raw materials")
    add_vendor_quotation(rfq, vendors["V-001"], "QUO-2026-001", date(2026, 11, 6), date(2026, 11, 20), [
        {"requisition_line": requeue_lines[0], "quantity": requeue_lines[0].quantity, "unit_price": Decimal("435")},
        {"requisition_line": requeue_lines[1], "quantity": requeue_lines[1].quantity, "unit_price": Decimal("1850")},
    ], admin, notes="Higher price quote")
    quotation = add_vendor_quotation(rfq, vendors["V-002"], "QUO-2026-002", date(2026, 11, 7), date(2026, 11, 20), [
        {"requisition_line": requeue_lines[0], "quantity": requeue_lines[0].quantity, "unit_price": Decimal("420")},
        {"requisition_line": requeue_lines[1], "quantity": requeue_lines[1].quantity, "unit_price": Decimal("1800")},
    ], admin, notes="Best evaluated quote")
    po = award_quotation(quotation, admin, warehouse=wh)
    submit_purchase_order(po, admin)
    _approve_all(po, Workflow.TransactionType.PURCHASE_ORDER, users, "PO approved")
    receipt = create_product_receipt(po, [{"purchase_order_line": line, "quantity": line.quantity} for line in po.lines.all()], date(2026, 12, 2), admin, notes="Full receipt against PO")
    invoice = create_vendor_invoice(po, "PINV-2026-001", date(2026, 12, 3), date(2027, 1, 2), admin, notes="Demo matched vendor invoice")
    submit_vendor_invoice(invoice, admin)
    _approve_all(invoice, Workflow.TransactionType.VENDOR_INVOICE, users, "Invoice approved after three-way match")
    post_vendor_invoice(invoice, admin)
    record_vendor_payment(invoice, money(invoice.total_amount * Decimal("0.50")), admin, payment_date=date(2026, 12, 20), method=Payment.Method.NEFT, reference="NEFT-DEC-001")

    po2 = create_purchase_order(company, vendors["V-003"], admin, [
        {"product": products["RAW-PACK"], "quantity": Decimal("150"), "unit_price": Decimal("45"), "warehouse": wh},
    ], order_date=date(2026, 11, 25), expected_date=date(2026, 12, 10), notes="Packaging replenishment")
    submit_purchase_order(po2, admin)
    _approve_all(po2, Workflow.TransactionType.PURCHASE_ORDER, users, "Packaging PO approved")
    create_product_receipt(po2, [{"purchase_order_line": po2.lines.get(), "quantity": Decimal("100")}], date(2026, 12, 10), admin, notes="Partial packaging receipt")
    invoice2 = create_vendor_invoice(po2, "PWS-2026-1042", date(2026, 12, 11), date(2027, 1, 10), admin, notes="Awaiting finance approval")
    submit_vendor_invoice(invoice2, admin)
    return po, po2, invoice, invoice2


def _sales(company, admin, products, warehouses, customers):
    wh = warehouses["WH-MAIN"]
    quotation = create_sales_quotation(company, customers["CUST-001"], admin, [
        {"product": products["FG-MIXER"], "quantity": Decimal("10"), "unit_price": Decimal("6499")},
        {"product": products["FG-KETTLE"], "quantity": Decimal("15"), "unit_price": Decimal("2499")},
    ], quote_date=date(2026, 11, 20), valid_until=date(2030, 12, 31), notes="Year-end retail promotion")
    send_sales_quotation(quotation, admin)
    accept_sales_quotation(quotation, admin)
    order = create_sales_order_from_quotation(quotation, wh, admin, requested_date=date(2026, 12, 15), notes="Converted from accepted quotation")
    confirm_sales_order(order, admin)
    pick = create_pick_list(order, admin)
    complete_pick(pick, admin)
    complete_packing(pick, admin, packing_date=date(2026, 12, 16))
    confirm_shipment(order, admin, shipment_date=date(2026, 12, 17), carrier="BlueDart", tracking_number="BD-LEMON-2026-001")
    invoice = create_customer_invoice(order, admin, invoice_date=date(2026, 12, 17), notes="Retail promotion shipment")
    record_customer_payment(invoice, money(invoice.total_amount * Decimal("0.50")), admin, payment_date=date(2026, 12, 22), method=CustomerPayment.Method.NEFT, reference="CUST-NEFT-001")

    order2 = create_sales_order(company, customers["CUST-002"], admin, wh, [
        {"product": products["FG-BLENDER"], "quantity": Decimal("6"), "unit_price": Decimal("4499")},
        {"product": products["TRADE-TOASTER"], "quantity": Decimal("5"), "unit_price": Decimal("2199")},
    ], order_date=date(2026, 12, 8), requested_date=date(2026, 12, 18), notes="Wholesale replenishment")
    confirm_sales_order(order2, admin)
    pick2 = create_pick_list(order2, admin)
    complete_pick(pick2, admin)
    complete_packing(pick2, admin, packing_date=date(2026, 12, 19))
    confirm_shipment(order2, admin, shipment_date=date(2026, 12, 20), carrier="Delhivery", tracking_number="DL-LEMON-2026-002")
    invoice2 = create_customer_invoice(order2, admin, invoice_date=date(2026, 12, 20), notes="Wholesale shipment")
    record_customer_payment(invoice2, invoice2.total_amount, admin, payment_date=date(2026, 12, 28), method=CustomerPayment.Method.RTGS, reference="CUST-RTGS-002")

    draft_order = create_sales_order(company, customers["CUST-003"], admin, wh, [
        {"product": products["FG-KETTLE"], "quantity": Decimal("8"), "unit_price": Decimal("2499")},
    ], order_date=date(2026, 12, 29), requested_date=date(2027, 1, 15), notes="Draft quotation follow-up")
    return order, order2, invoice, invoice2, draft_order


def _manufacturing(company, admin, users, products, warehouses):
    wh = warehouses["WH-MAIN"]
    bom = create_bom(company, products["FG-MIXER"], "Smart Mixer 750W standard BOM", "V1", Decimal("1"), [
        {"component": products["RAW-MOTOR"], "quantity": Decimal("1"), "scrap_percent": Decimal("0")},
        {"component": products["RAW-CONT"], "quantity": Decimal("1"), "scrap_percent": Decimal("0")},
        {"component": products["RAW-ALUM"], "quantity": Decimal("0.8"), "scrap_percent": Decimal("5")},
        {"component": products["RAW-PACK"], "quantity": Decimal("1"), "scrap_percent": Decimal("0")},
    ], admin, notes="Components per finished mixer")
    route = create_route(company, products["FG-MIXER"], "Smart Mixer assembly route", [
        {"sequence": 10, "code": "ASSY", "name": "Motor and housing assembly", "work_center": "Assembly Line 1", "setup_time_minutes": "20", "run_time_per_unit_minutes": "18", "labor_rate_per_hour": "450", "overhead_rate_per_hour": "300"},
        {"sequence": 20, "code": "TEST", "name": "Electrical safety testing", "work_center": "Test Bench", "setup_time_minutes": "10", "run_time_per_unit_minutes": "10", "labor_rate_per_hour": "550", "overhead_rate_per_hour": "250"},
        {"sequence": 30, "code": "PACK", "name": "Final packing", "work_center": "Packing Line", "setup_time_minutes": "5", "run_time_per_unit_minutes": "6", "labor_rate_per_hour": "350", "overhead_rate_per_hour": "150"},
    ])
    order = create_production_order(company, products["FG-MIXER"], bom, wh, Decimal("5"), admin, route=route, planned_start=date(2026, 12, 18), planned_end=date(2026, 12, 23), notes="Demo production batch")
    release_production_order(order, admin)
    start_production_order(order, admin)
    report_production(order, Decimal("5"), Decimal("0"), admin, report_date=date(2026, 12, 23))
    return order


def _inventory_operations(company, admin, products, warehouses):
    wh = warehouses["WH-MAIN"]
    wh_north = warehouses["WH-NORTH"]
    raw_alum = products["RAW-ALUM"]
    transfer = StockTransfer.objects.create(
        company=company, number=next_number(company, "TRF"), product=raw_alum,
        from_warehouse=wh, to_warehouse=wh_north,
        from_location=wh.locations.get(code="STORE-A"), to_location=wh_north.locations.get(code="STORE-A"),
        quantity=Decimal("20"), transfer_date=date(2026, 12, 26), notes="Replenish north warehouse", created_by=admin,
    )
    complete_transfer(transfer, admin)
    post_adjustment(company, products["RAW-PACK"], wh, wh.locations.get(code="STORE-A"), Decimal("5"), "Cycle count gain", admin, transaction_date=date(2026, 12, 27))
    # Active manual reservation keeps available physical lower than on-hand for the demo.
    create_reservation(company, products["TRADE-TOASTER"], wh, Decimal("3"), source_type=InventoryReservation.SourceType.MANUAL, source_number="MANUAL-DEMO-001", user=admin)
    return transfer


def _journal(company, admin, users):
    expense = MainAccount.objects.get(company=company, system_role=MainAccount.SystemRole.EXPENSE)
    bank = MainAccount.objects.get(company=company, system_role=MainAccount.SystemRole.BANK)
    journal = save_journal(company, admin, {
        "name": "Office rent - December 2026", "journal_type": "General",
        "date": date(2026, 12, 15), "reference": "RENT-DEC-26", "description": "Monthly office rent accrual and bank payment",
    }, [
        {"account": expense, "debit": Decimal("25000.00"), "description": "Office rent December 2026"},
        {"account": bank, "credit": Decimal("25000.00"), "description": "Rent paid by bank transfer"},
    ])
    submit_journal(journal, admin)
    _approve_all(journal, Workflow.TransactionType.JOURNAL, users, "Rent journal approved")
    post_journal(journal, admin)
    return journal


@transaction.atomic
def seed_demo_data(company, admin, password, stdout):
    """Create a full, realistic and idempotent demo dataset for LEMON."""
    if Vendor.objects.filter(company=company, vendor_code="V-001").exists():
        stdout.write("Demo sample data already exists; skipping sample transactions.")
        return

    roles, users = _ensure_roles(company, admin, password, stdout)
    _ensure_workflows(company, roles, stdout)
    products, warehouses, vendors, customers = _master_data(company, admin)
    _opening_stock(company, admin, products, warehouses)
    po, po2, invoice, invoice2 = _procurement(company, admin, users, products, warehouses, vendors)
    order, order2, customer_invoice, customer_invoice2, draft_order = _sales(company, admin, products, warehouses, customers)
    production = _manufacturing(company, admin, users, products, warehouses)
    transfer = _inventory_operations(company, admin, products, warehouses)
    journal = _journal(company, admin, users)
    stdout.write(
        "Sample ERP data ready: 8 products, 2 warehouses, 3 vendors, 3 customers, "
        f"POs {po.number}/{po2.number}, sales orders {order.number}/{order2.number}, production {production.number}."
    )
