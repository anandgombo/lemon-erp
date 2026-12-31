from datetime import date

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db.models import Q, Sum
from django.shortcuts import get_object_or_404, redirect, render

from erp.forms import (
    ProductForm, ReservationForm, StockAdjustmentForm, StockTransferForm, WarehouseForm, WarehouseLocationForm,
)
from erp.models import InventoryReservation, InventoryTransaction, Product, ProductCategory, StockTransfer, UnitOfMeasure, Warehouse, WarehouseLocation
from erp.services.inventory import (
    complete_transfer, create_reservation, inventory_position, physical_by_location, post_adjustment, release_reservation, reserved_quantity,
    valuation_by_warehouse,
)
from erp.services.numbering import next_number
from erp.views.common import require_perm, view_error
from erp.views.core import parse_date

READ = ("inventory.view", "inventory.manage")
MANAGE = "inventory.manage"


def _search(qs, query, fields):
    if query:
        condition = Q()
        for field in fields:
            condition |= Q(**{f"{field}__icontains": query})
        qs = qs.filter(condition)
    return qs


def _page(request, qs, size=25):
    return Paginator(qs, size).get_page(request.GET.get("page"))


@require_perm(*READ)
def warehouse_list(request):
    qs = Warehouse.objects.filter(company=request.company).prefetch_related("locations").order_by("code")
    return render(request, "inventory/warehouses.html", {"warehouses": qs})


@require_perm(MANAGE)
def warehouse_form(request, pk=None):
    company = request.company
    warehouse = get_object_or_404(Warehouse, pk=pk, company=company) if pk else None
    form = WarehouseForm(request.POST or None, instance=warehouse, company=company)
    if request.method == "POST" and form.is_valid():
        obj = form.save(commit=False)
        obj.company = company
        try:
            obj.full_clean()
            obj.save()
            messages.success(request, f"Warehouse {obj.code} saved.")
            return redirect("inventory_warehouse_detail", pk=obj.pk)
        except ValidationError as exc:
            view_error(request, exc)
    return render(request, "inventory/warehouse_form.html", {"form": form, "warehouse": warehouse})


@require_perm(*READ)
def warehouse_detail(request, pk):
    warehouse = get_object_or_404(Warehouse.objects.prefetch_related("locations").select_related("manager"), pk=pk, company=request.company)
    return render(request, "inventory/warehouse_detail.html", {"warehouse": warehouse, "locations": warehouse.locations.order_by("code"), "position_rows": _positions(request.company, warehouse=warehouse)})


@require_perm(MANAGE)
def location_form(request, warehouse_pk, pk=None):
    company = request.company
    warehouse = get_object_or_404(Warehouse, pk=warehouse_pk, company=company)
    location = get_object_or_404(WarehouseLocation, pk=pk, warehouse=warehouse) if pk else None
    form = WarehouseLocationForm(request.POST or None, instance=location, warehouse=warehouse, company=company)
    if request.method == "POST" and form.is_valid():
        try:
            obj = form.save(commit=False)
            obj.warehouse = warehouse
            obj.full_clean()
            obj.save()
            messages.success(request, f"Location {obj.code} saved in {warehouse.code}.")
            return redirect("inventory_warehouse_detail", pk=warehouse.pk)
        except ValidationError as exc:
            view_error(request, exc)
    return render(request, "inventory/location_form.html", {"form": form, "warehouse": warehouse, "location": location})


@require_perm(*READ)
def product_list(request):
    qs = Product.objects.filter(company=request.company).select_related("category", "uom").order_by("code")
    query = (request.GET.get("q") or "").strip()
    category = request.GET.get("category", "")
    released = request.GET.get("released", "")
    qs = _search(qs, query, ["code", "name", "description"])
    if category:
        qs = qs.filter(category_id=category or None)
    if released in {"1", "0"}:
        qs = qs.filter(is_released=released == "1")
    return render(request, "inventory/products.html", {"page_obj": _page(request, qs), "query": query, "category": category, "released": released, "categories": ProductCategory.objects.filter(company=request.company).order_by("code")})


@require_perm(MANAGE)
def product_form(request, pk=None):
    company = request.company
    product = get_object_or_404(Product, pk=pk, company=company) if pk else None
    form = ProductForm(request.POST or None, instance=product, company=company)
    if request.method == "POST" and form.is_valid():
        try:
            obj = form.save(commit=False)
            obj.company = company
            obj.full_clean()
            obj.save()
            messages.success(request, f"Product {obj.code} saved.")
            return redirect("inventory_products")
        except ValidationError as exc:
            view_error(request, exc)
    return render(request, "inventory/product_form.html", {"form": form, "product": product})


def _positions(company, warehouse=None, query=""):
    rows = []
    txs = InventoryTransaction.objects.filter(company=company)
    if warehouse:
        txs = txs.filter(warehouse=warehouse)
    grouped = txs.values("product_id", "warehouse_id").annotate(physical=Sum("quantity_delta")).order_by("warehouse__code", "product__code")
    if query:
        grouped = txs.filter(Q(product__code__icontains=query) | Q(product__name__icontains=query)).values("product_id", "warehouse_id").annotate(physical=Sum("quantity_delta")).order_by("warehouse__code", "product__code")
    products = {p.pk: p for p in Product.objects.filter(company=company, pk__in=[row["product_id"] for row in grouped])}
    warehouses = {w.pk: w for w in Warehouse.objects.filter(company=company, pk__in=[row["warehouse_id"] for row in grouped])}
    for row in grouped:
        product = products[row["product_id"]]
        wh = warehouses[row["warehouse_id"]]
        position = inventory_position(product, wh)
        position.update({"product": product, "warehouse": wh, "reorder_point": product.reorder_point})
        rows.append(position)
    return rows


@require_perm(*READ)
def on_hand(request):
    company = request.company
    warehouse = Warehouse.objects.filter(pk=request.GET.get("warehouse") or 0, company=company).first()
    query = (request.GET.get("q") or "").strip()
    rows = _positions(company, warehouse=warehouse, query=query)
    page = Paginator(rows, 25).get_page(request.GET.get("page"))
    valuation = valuation_by_warehouse(company, warehouse=warehouse)
    return render(request, "inventory/on_hand.html", {
        "page_obj": page, "rows": page.object_list, "warehouse": warehouse, "query": query,
        "warehouses": Warehouse.objects.filter(company=company).order_by("code"), "valuation": valuation,
        "total_value": sum((v["value"] for v in valuation), 0),
    })


@require_perm(*READ)
def transaction_list(request):
    company = request.company
    qs = InventoryTransaction.objects.filter(company=company).select_related("product", "warehouse", "location", "created_by").order_by("-transaction_date", "-pk")
    warehouse_id = request.GET.get("warehouse") or ""
    tx_type = request.GET.get("type", "")
    query = (request.GET.get("q") or "").strip()
    if warehouse_id.isdigit():
        qs = qs.filter(warehouse_id=int(warehouse_id))
    if tx_type:
        qs = qs.filter(transaction_type=tx_type)
    qs = _search(qs, query, ["product__code", "product__name", "reference_number", "notes"])
    return render(request, "inventory/transactions.html", {
        "page_obj": _page(request, qs, 30), "query": query, "warehouse_id": warehouse_id, "tx_type": tx_type,
        "warehouses": Warehouse.objects.filter(company=company).order_by("code"), "types": InventoryTransaction.Type.choices,
    })


@require_perm(MANAGE)
def adjustment_form(request):
    company = request.company
    form = StockAdjustmentForm(request.POST or None, company=company, initial={"transaction_date": date.today()})
    if request.method == "POST" and form.is_valid():
        try:
            data = form.cleaned_data
            location = data["location"]
            if location.warehouse_id != data["warehouse"].id:
                raise ValidationError("The location does not belong to the selected warehouse.")
            tx = post_adjustment(company, data["product"], data["warehouse"], location, data["quantity_delta"], data["reason"], request.user, transaction_date=data.get("transaction_date"))
            messages.success(request, f"Stock adjustment posted: {tx.product.code} changed by {tx.quantity_delta} at {tx.warehouse.code}/{tx.location.code}.")
            return redirect("inventory_transactions")
        except ValidationError as exc:
            view_error(request, exc)
    return render(request, "inventory/adjustment_form.html", {"form": form})


@require_perm(*READ)
def transfer_list(request):
    qs = StockTransfer.objects.filter(company=request.company).select_related("product", "from_warehouse", "to_warehouse").order_by("-created_at")
    return render(request, "inventory/transfers.html", {"page_obj": _page(request, qs)})


@require_perm(MANAGE)
def transfer_form(request):
    company = request.company
    form = StockTransferForm(request.POST or None, company=company)
    if request.method == "POST" and form.is_valid():
        try:
            data = form.cleaned_data
            from_wh, to_wh = data["from_warehouse"], data["to_warehouse"]
            if data.get("from_location") and data["from_location"].warehouse_id != from_wh.id:
                raise ValidationError("Source location must belong to the source warehouse.")
            if data.get("to_location") and data["to_location"].warehouse_id != to_wh.id:
                raise ValidationError("Destination location must belong to the destination warehouse.")
            transfer = StockTransfer.objects.create(
                company=company, number=next_number(company, "TRF"), product=data["product"], from_warehouse=from_wh,
                from_location=data.get("from_location"), to_warehouse=to_wh, to_location=data.get("to_location"),
                quantity=data["quantity"], transfer_date=data["transfer_date"], notes=data.get("notes") or "", created_by=request.user,
            )
            messages.success(request, f"Draft transfer {transfer.number} created. Complete it to move stock.")
            return redirect("inventory_transfers")
        except ValidationError as exc:
            view_error(request, exc)
    return render(request, "inventory/transfer_form.html", {"form": form})


@require_perm(MANAGE)
def transfer_complete(request, pk):
    transfer = get_object_or_404(StockTransfer, pk=pk, company=request.company)
    if request.method == "POST":
        try:
            complete_transfer(transfer, request.user)
            messages.success(request, f"Transfer {transfer.number} completed; stock moved between warehouses.")
        except ValidationError as exc:
            view_error(request, exc, "inventory_transfers")
    return redirect("inventory_transfers")


@require_perm(*READ)
def reservation_list(request):
    qs = InventoryReservation.objects.filter(company=request.company).select_related("product", "warehouse", "created_by").order_by("-created_at")
    status = request.GET.get("status", "")
    if status:
        qs = qs.filter(status=status)
    return render(request, "inventory/reservations.html", {"page_obj": _page(request, qs), "status": status, "statuses": InventoryReservation.Status.choices})


@require_perm(MANAGE)
def reservation_form(request):
    company = request.company
    form = ReservationForm(request.POST or None, company=company)
    if request.method == "POST" and form.is_valid():
        try:
            data = form.cleaned_data
            reservation = create_reservation(company, data["product"], data["warehouse"], data["quantity"], source_type=InventoryReservation.SourceType.MANUAL, source_number=data.get("source_number") or "", user=request.user)
            messages.success(request, f"Reservation #{reservation.pk} created: {reservation.quantity} {reservation.product.code} reserved at {reservation.warehouse.code}.")
            return redirect("inventory_reservations")
        except ValidationError as exc:
            view_error(request, exc)
    return render(request, "inventory/reservation_form.html", {"form": form})


@require_perm(MANAGE)
def reservation_release(request, pk):
    reservation = get_object_or_404(InventoryReservation, pk=pk, company=request.company)
    if request.method == "POST":
        try:
            release_reservation(reservation, request.user)
            messages.success(request, f"Reservation #{reservation.pk} released.")
        except ValidationError as exc:
            view_error(request, exc, "inventory_reservations")
    return redirect("inventory_reservations")
