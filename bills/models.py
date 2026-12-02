from decimal import Decimal
from django.conf import settings
from django.db import models
from django.db.models import Q
from django.utils import timezone


class ShowroomSetting(models.Model):
    TAX_BASIS_CHOICES = [
        ("unset", "Not selected yet"),
        ("with_gst", "Both SP and CP include GST"),
        ("without_gst", "Both SP and CP exclude GST"),
    ]

    showroom_name = models.CharField(max_length=128, default="Plywood Center")
    tax_basis = models.CharField(max_length=32, choices=TAX_BASIS_CHOICES, default="unset")
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self) -> str:
        return f"{self.showroom_name} ({self.tax_basis})"


class UploadBatch(models.Model):
    upload_date = models.DateField(default=timezone.localdate, db_index=True)
    label = models.CharField(max_length=128)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-upload_date", "-id"]

    def __str__(self) -> str:
        return f"{self.label} ({self.upload_date})"


class UploadedPdf(models.Model):
    STATUS_CHOICES = [
        ("queued", "Queued"),
        ("processing", "Processing"),
        ("completed", "Completed"),
        ("failed", "Failed"),
        ("duplicate", "Duplicate"),
    ]

    batch = models.ForeignKey(UploadBatch, on_delete=models.CASCADE, related_name="pdfs")
    uploaded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="uploaded_pdfs",
    )
    original_filename = models.CharField(max_length=255)
    file_hash = models.CharField(max_length=64, db_index=True)
    storage_path = models.CharField(max_length=512, blank=True, default="")
    file_size_bytes = models.PositiveIntegerField()
    page_count = models.PositiveIntegerField(default=0)
    is_return = models.BooleanField(default=False, db_index=True)
    status = models.CharField(max_length=32, choices=STATUS_CHOICES, default="queued", db_index=True)
    error_message = models.TextField(blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self) -> str:
        return f"{self.original_filename} [{self.status}]"


class LedgerEntry(models.Model):
    uploaded_pdf = models.ForeignKey(UploadedPdf, on_delete=models.CASCADE, related_name="ledger_entries")
    page_number = models.PositiveIntegerField()
    bill_number = models.CharField(max_length=64, db_index=True)
    bill_date = models.DateField(null=True, blank=True)
    amount = models.DecimalField(max_digits=14, decimal_places=2)
    raw_line = models.TextField()


class Product(models.Model):
    CATEGORY_CHOICES = [
        ("Plywood", "Plywood"),
        ("HDHMR", "HDHMR"),
        ("MDF", "MDF"),
        ("Flush Door", "Flush Door"),
        ("Laminate", "Laminate"),
        ("Hardware", "Hardware"),
        ("Other", "Other"),
        ("Unknown", "Unknown"),
    ]

    canonical_name = models.CharField(max_length=255, unique=True)
    category = models.CharField(max_length=64, choices=CATEGORY_CHOICES, default="Unknown")
    brand = models.CharField(max_length=64, default="Unknown")
    thickness = models.CharField(max_length=32, default="Unknown")
    size = models.CharField(max_length=64, default="Unknown")
    unit = models.CharField(max_length=32, blank=True, default="")
    last_cost_price = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True)
    stock_quantity = models.DecimalField(max_digits=14, decimal_places=4, default=Decimal("0.0000"))
    total_qty_billed = models.DecimalField(max_digits=14, decimal_places=4, default=Decimal("0.0000"))
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["canonical_name"]

    def __str__(self) -> str:
        return self.canonical_name


class ProductAlias(models.Model):
    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name="aliases")
    alias_name = models.CharField(max_length=255, unique=True)
    confirmed = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)


class Customer(models.Model):
    name = models.CharField(max_length=255)
    normalized_name = models.CharField(max_length=255, unique=True)
    address = models.TextField(blank=True, default="")
    mobile = models.CharField(max_length=32, blank=True, default="")
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["name"]

    def __str__(self) -> str:
        return self.name


class Bill(models.Model):
    STATUS_CHOICES = [
        ("Verified", "Verified"),
        ("Needs Review", "Needs Review"),
    ]

    batch = models.ForeignKey(UploadBatch, on_delete=models.CASCADE, related_name="bills")
    uploaded_pdf = models.ForeignKey(UploadedPdf, on_delete=models.CASCADE, related_name="bills")
    customer = models.ForeignKey(Customer, on_delete=models.SET_NULL, null=True, blank=True, related_name="bills")

    bill_number = models.CharField(max_length=64, db_index=True)
    financial_year = models.CharField(max_length=16, db_index=True)
    bill_date = models.DateField(null=True, blank=True, db_index=True)

    customer_name = models.CharField(max_length=255, blank=True, default="")
    customer_address = models.TextField(blank=True, default="")
    customer_mobile = models.CharField(max_length=32, blank=True, default="")

    source_file = models.CharField(max_length=255)
    source_pages = models.JSONField(default=list)

    goods_total = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal("0.00"))
    cgst_amount = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal("0.00"))
    sgst_amount = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal("0.00"))
    freight_charged = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal("0.00"))
    actual_freight_cost = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True)
    round_off = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal("0.00"))
    grand_total = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal("0.00"))
    amount_in_words = models.TextField(blank=True, default="")
    qty_summary = models.JSONField(default=list)

    status = models.CharField(max_length=32, choices=STATUS_CHOICES, default="Needs Review", db_index=True)
    review_reasons = models.JSONField(default=list)
    owner_confirmed = models.BooleanField(default=False)

    content_hash = models.CharField(max_length=64, db_index=True)
    is_return = models.BooleanField(default=False, db_index=True)
    is_active = models.BooleanField(default=True, db_index=True)
    is_duplicate_conflict = models.BooleanField(default=False)
    duplicate_of = models.ForeignKey("self", on_delete=models.SET_NULL, null=True, blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["bill_date", "bill_number", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["bill_number", "financial_year", "is_return"],
                condition=Q(is_active=True),
                name="uq_active_bill_number_fy",
            )
        ]

    def __str__(self) -> str:
        return f"EST {self.bill_number} ({self.financial_year})"


class BillLine(models.Model):
    DISCOUNT_TYPE_CHOICES = [
        ("none", "None"),
        ("amount", "Rupees"),
        ("percent", "Percent"),
        ("unknown", "Unknown"),
    ]

    bill = models.ForeignKey(Bill, on_delete=models.CASCADE, related_name="lines")
    serial_no = models.PositiveIntegerField()
    raw_description = models.TextField()
    full_size_note = models.CharField(max_length=128, blank=True, default="")
    is_truncated = models.BooleanField(default=False)

    quantity = models.DecimalField(max_digits=14, decimal_places=4)
    unit = models.CharField(max_length=32, default="Pcs.")
    selling_price = models.DecimalField(max_digits=14, decimal_places=2)
    discount = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal("0.00"))
    discount_type = models.CharField(max_length=16, choices=DISCOUNT_TYPE_CHOICES, default="none")
    line_amount = models.DecimalField(max_digits=14, decimal_places=2)

    cost_price_per_unit = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True)
    is_prefilled_cost = models.BooleanField(default=False)

    product = models.ForeignKey(Product, on_delete=models.SET_NULL, null=True, blank=True, related_name="bill_lines")
    category = models.CharField(max_length=64, default="Unknown")
    brand = models.CharField(max_length=64, default="Unknown")
    thickness = models.CharField(max_length=32, default="Unknown")
    size = models.CharField(max_length=64, default="Unknown")

    needs_review = models.BooleanField(default=False)
    review_reason = models.TextField(blank=True, default="")

    class Meta:
        ordering = ["serial_no", "id"]
        constraints = [
            models.UniqueConstraint(fields=["bill", "serial_no"], name="uq_bill_line_serial")
        ]


class GeneratedReport(models.Model):
    report_type = models.CharField(max_length=64, db_index=True)
    title = models.CharField(max_length=255)
    period_label = models.CharField(max_length=128, blank=True, default="")
    bill_count = models.PositiveIntegerField(default=0)
    total_revenue = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal("0.00"))
    total_cost = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal("0.00"))
    net_profit = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal("0.00"))
    margin_pct = models.DecimalField(max_digits=7, decimal_places=2, default=Decimal("0.00"))
    summary_text = models.TextField(blank=True, default="")
    report_data = models.JSONField(default=dict)
    generated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="generated_reports",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"{self.title} ({self.report_type})"
