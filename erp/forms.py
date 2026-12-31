from django import forms
from django.core.exceptions import ValidationError
from django.db.models import Q
from django.forms import inlineformset_factory

from erp.models import (
    BOM, BOMLine, Customer, CustomerPayment, MainAccount, Payment, PickList, Product, ProductionOrder, PurchaseOrder,
    PurchaseOrderLine, PurchaseRequisition, PurchaseRequisitionLine, RFQ, Route, SalesOrder, SalesOrderLine, SalesQuotation,
    SalesQuotationLine, StockTransfer, Vendor, VendorGroup, Warehouse, WarehouseLocation,
)


class DateInput(forms.DateInput):
    input_type = "date"


class StyledFormMixin:
    def _style(self):
        for field in self.fields.values():
            widget = field.widget
            css = "form-select" if isinstance(widget, (forms.Select, forms.SelectMultiple)) else "form-check-input" if isinstance(widget, forms.CheckboxInput) else "form-control"
            widget.attrs["class"] = (widget.attrs.get("class", "") + " " + css).strip()
            if isinstance(field, forms.DateField) and not isinstance(widget, DateInput):
                field.widget = DateInput(attrs={"class": "form-control"})
            if isinstance(widget, forms.Textarea):
                widget.attrs.setdefault("rows", 2)


class CompanyModelForm(StyledFormMixin, forms.ModelForm):
    def __init__(self, *args, company=None, **kwargs):
        self.company = company
        super().__init__(*args, **kwargs)
        self._style()
        if company is not None:
            for field in self.fields.values():
                if isinstance(field, forms.ModelChoiceField):
                    qs = field.queryset
                    model = qs.model
                    if hasattr(model, "company"):
                        field.queryset = qs.filter(company=company)
                    elif model is WarehouseLocation:
                        field.queryset = qs.filter(warehouse__company=company)


class JournalHeaderForm(StyledFormMixin, forms.Form):
    JOURNAL_TYPES = [("general", "General"), ("adjustment", "Adjustment"), ("opening", "Opening"), ("reclassification", "Reclassification")]

    name = forms.CharField(max_length=150, label="Journal name")
    date = forms.DateField(widget=DateInput)
    journal_type = forms.ChoiceField(choices=JOURNAL_TYPES)
    reference = forms.CharField(max_length=60, required=False)
    description = forms.CharField(widget=forms.Textarea, required=False)


class MainAccountForm(CompanyModelForm):
    class Meta:
        model = MainAccount
        fields = ["number", "name", "account_type", "category", "system_role", "description", "is_active", "allow_posting"]


class VendorForm(CompanyModelForm):
    class Meta:
        model = Vendor
        fields = ["vendor_code", "name", "vendor_group", "contact_person", "email", "phone", "address", "tax_id", "currency", "payment_terms_days", "bank_account", "is_active", "on_hold"]
        widgets = {"address": forms.Textarea(attrs={"rows": 2})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.company and not self.instance.pk:
            self.fields["currency"].initial = self.company.currency


class CustomerForm(CompanyModelForm):
    class Meta:
        model = Customer
        fields = ["customer_code", "name", "customer_group", "contact_person", "email", "phone", "billing_address", "shipping_address", "tax_id", "currency", "payment_terms_days", "credit_limit", "is_active", "on_hold"]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.company and not self.instance.pk:
            self.fields["currency"].initial = self.company.currency


class ProductForm(CompanyModelForm):
    class Meta:
        model = Product
        fields = ["code", "name", "description", "category", "uom", "product_type", "standard_cost", "purchase_price", "sales_price", "tax_rate", "reorder_point", "is_released", "is_active", "inventory_account", "expense_account"]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.company:
            accounts = MainAccount.objects.filter(company=self.company, is_active=True, allow_posting=True).order_by("number")
            self.fields["inventory_account"].queryset = accounts.filter(system_role=MainAccount.SystemRole.INVENTORY)
            self.fields["expense_account"].queryset = accounts.filter(system_role=MainAccount.SystemRole.EXPENSE)
            self.fields["inventory_account"].required = False
            self.fields["expense_account"].required = False


class WarehouseForm(CompanyModelForm):
    class Meta:
        model = Warehouse
        fields = ["code", "name", "address", "manager", "allow_negative_stock", "is_active"]


class WarehouseLocationForm(CompanyModelForm):
    class Meta:
        model = WarehouseLocation
        fields = ["code", "name", "location_type", "is_active"]

    def __init__(self, *args, warehouse=None, **kwargs):
        self.warehouse = warehouse
        super().__init__(*args, **kwargs)
        if warehouse is not None:
            self.instance.warehouse = warehouse


class RequisitionForm(CompanyModelForm):
    class Meta:
        model = PurchaseRequisition
        fields = ["title", "department", "justification", "required_date", "status"]
        widgets = {"required_date": DateInput(), "justification": forms.Textarea(attrs={"rows": 2})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["status"].choices = [("Draft", "Draft")]
        self.fields["status"].initial = "Draft"


class RequisitionLineForm(CompanyModelForm):
    class Meta:
        model = PurchaseRequisitionLine
        fields = ["product", "description", "quantity", "estimated_unit_price"]


RequisitionLineFormSet = inlineformset_factory(PurchaseRequisition, PurchaseRequisitionLine, form=RequisitionLineForm, extra=4, can_delete=True, min_num=1, validate_min=True)


class RFQForm(CompanyModelForm):
    invited_vendors = forms.ModelMultipleChoiceField(queryset=Vendor.objects.none(), label="Invited vendors", widget=forms.SelectMultiple(attrs={"size": 6}))

    class Meta:
        model = RFQ
        fields = ["title", "deadline", "notes"]
        widgets = {"deadline": DateInput(), "notes": forms.Textarea(attrs={"rows": 2})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.company:
            self.fields["invited_vendors"].queryset = Vendor.objects.filter(company=self.company, is_active=True, on_hold=False).order_by("name")


class PurchaseOrderForm(CompanyModelForm):
    class Meta:
        model = PurchaseOrder
        fields = ["vendor", "order_date", "expected_date", "delivery_terms", "notes"]
        widgets = {"order_date": DateInput(), "expected_date": DateInput(), "notes": forms.Textarea(attrs={"rows": 2})}


class PurchaseOrderLineForm(CompanyModelForm):
    class Meta:
        model = PurchaseOrderLine
        fields = ["product", "description", "quantity", "unit_price", "tax_rate", "warehouse"]


class SalesQuotationForm(CompanyModelForm):
    class Meta:
        model = SalesQuotation
        fields = ["customer", "quote_date", "valid_until", "notes"]
        widgets = {"quote_date": DateInput(), "valid_until": DateInput(), "notes": forms.Textarea(attrs={"rows": 2})}


class SalesQuotationLineForm(CompanyModelForm):
    class Meta:
        model = SalesQuotationLine
        fields = ["product", "description", "quantity", "unit_price", "tax_rate"]


class SalesOrderForm(CompanyModelForm):
    class Meta:
        model = SalesOrder
        fields = ["customer", "warehouse", "order_date", "requested_date", "notes"]
        widgets = {"order_date": DateInput(), "requested_date": DateInput(), "notes": forms.Textarea(attrs={"rows": 2})}


class SalesOrderLineForm(CompanyModelForm):
    class Meta:
        model = SalesOrderLine
        fields = ["product", "description", "quantity", "unit_price", "tax_rate"]


class BOMForm(CompanyModelForm):
    class Meta:
        model = BOM
        fields = ["product", "name", "version", "base_quantity", "is_active", "notes"]
        widgets = {"notes": forms.Textarea(attrs={"rows": 2})}


class BOMLineForm(CompanyModelForm):
    class Meta:
        model = BOMLine
        fields = ["component", "quantity", "scrap_percent"]


class ProductionOrderForm(CompanyModelForm):
    class Meta:
        model = ProductionOrder
        fields = ["product", "bom", "route", "warehouse", "quantity", "planned_start", "planned_end", "notes"]
        widgets = {"planned_start": DateInput(), "planned_end": DateInput(), "notes": forms.Textarea(attrs={"rows": 2})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["bom"].queryset = BOM.objects.filter(company=self.company, is_active=True).select_related("product")
        self.fields["route"].queryset = Route.objects.filter(company=self.company, is_active=True).select_related("product")
        self.fields["route"].required = False


class ProductionReportForm(StyledFormMixin, forms.Form):
    quantity = forms.DecimalField(min_value=0.001, max_digits=18, decimal_places=3, label="Good quantity")
    scrap_quantity = forms.DecimalField(min_value=0, max_digits=18, decimal_places=3, initial=0)
    report_date = forms.DateField(widget=DateInput)


class StockTransferForm(CompanyModelForm):
    class Meta:
        model = StockTransfer
        fields = ["product", "from_warehouse", "from_location", "to_warehouse", "to_location", "quantity", "transfer_date", "notes"]
        widgets = {"transfer_date": DateInput(), "notes": forms.Textarea(attrs={"rows": 2})}


class StockAdjustmentForm(StyledFormMixin, forms.Form):
    product = forms.ModelChoiceField(queryset=Product.objects.none())
    warehouse = forms.ModelChoiceField(queryset=Warehouse.objects.none())
    location = forms.ModelChoiceField(queryset=WarehouseLocation.objects.none())
    quantity_delta = forms.DecimalField(max_digits=18, decimal_places=3, label="Quantity (+ increase / - decrease)")
    reason = forms.CharField(max_length=255)
    transaction_date = forms.DateField(widget=DateInput, required=False)

    def __init__(self, *args, company=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["product"].queryset = Product.objects.filter(company=company, is_active=True, product_type=Product.ProductType.ITEM).order_by("code")
        self.fields["warehouse"].queryset = Warehouse.objects.filter(company=company, is_active=True).order_by("code")
        self.fields["location"].queryset = WarehouseLocation.objects.filter(warehouse__company=company, is_active=True).order_by("warehouse__code", "code")
        self._style()


class ReservationForm(StyledFormMixin, forms.Form):
    product = forms.ModelChoiceField(queryset=Product.objects.none())
    warehouse = forms.ModelChoiceField(queryset=Warehouse.objects.none())
    quantity = forms.DecimalField(min_value=0.001, max_digits=18, decimal_places=3)
    source_number = forms.CharField(max_length=60, required=False, label="Reference / reason")

    def __init__(self, *args, company=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["product"].queryset = Product.objects.filter(company=company, is_active=True, product_type=Product.ProductType.ITEM).order_by("code")
        self.fields["warehouse"].queryset = Warehouse.objects.filter(company=company, is_active=True).order_by("code")
        self._style()


class PaymentForm(StyledFormMixin, forms.Form):
    amount = forms.DecimalField(min_value=0.01, max_digits=18, decimal_places=2)
    payment_date = forms.DateField(widget=DateInput)
    method = forms.ChoiceField(choices=Payment.Method.choices)
    reference = forms.CharField(max_length=80, required=False)
    bank_account = forms.ModelChoiceField(queryset=MainAccount.objects.none(), required=False, label="Cash / bank account (optional)")

    def __init__(self, *args, company=None, **kwargs):
        super().__init__(*args, **kwargs)
        if company:
            self.fields["bank_account"].queryset = MainAccount.objects.filter(company=company, is_active=True, system_role__in=[MainAccount.SystemRole.CASH, MainAccount.SystemRole.BANK]).order_by("number")
        self._style()


PaymentMethodChoices = CustomerPayment.Method.choices

PurchaseOrderLineFormSet = inlineformset_factory(PurchaseOrder, PurchaseOrderLine, form=PurchaseOrderLineForm, extra=4, can_delete=True, min_num=1, validate_min=True)
SalesQuotationLineFormSet = inlineformset_factory(SalesQuotation, SalesQuotationLine, form=SalesQuotationLineForm, extra=4, can_delete=True, min_num=1, validate_min=True)
SalesOrderLineFormSet = inlineformset_factory(SalesOrder, SalesOrderLine, form=SalesOrderLineForm, extra=4, can_delete=True, min_num=1, validate_min=True)
BOMLineFormSet = inlineformset_factory(BOM, BOMLine, form=BOMLineForm, extra=4, can_delete=True, min_num=1, validate_min=True)
