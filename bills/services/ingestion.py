import logging
import tempfile
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator, Tuple

import pdfplumber
import pypdfium2 as pdfium
from django.conf import settings
from django.db import transaction

from bills.models import (
    Bill,
    BillLine,
    Customer,
    LedgerEntry,
    Product,
    ProductAlias,
    UploadBatch,
    UploadedPdf,
)
from bills.services.pdf_parser import compute_file_sha256, parse_pdf_file
from bills.services.storage import save_pdf_bytes
from bills.services.validator import compute_bill_content_hash, validate_bill

logger = logging.getLogger(__name__)


class PdfUploadError(Exception):
    """Plain, owner-friendly error message."""


def _resolve_product_for_line(raw_description: str, is_truncated: bool) -> Product | None:
    """
    Never match or reuse a product/cost for a truncated description.
    Only match confirmed Product or ProductAlias for non-truncated descriptions (case-insensitive).
    """
    if is_truncated:
        return None
    normalized = " ".join(raw_description.split())
    alias = (
        ProductAlias.objects.filter(alias_name__iexact=normalized, confirmed=True)
        .select_related("product")
        .first()
    )
    if alias:
        return alias.product
    prod = Product.objects.filter(canonical_name__iexact=normalized).first()
    if prod:
        return prod
    if normalized != raw_description:
        return Product.objects.filter(canonical_name__iexact=raw_description).first()
    return None


@contextmanager
def _pdf_source_path(file_bytes: bytes, file_hash: str) -> Iterator[Tuple[Path, str]]:
    """
    Yield (local_path_for_parsing, storage_path_for_db).
    When STORE_UPLOADED_PDFS is False, writes only to a temporary directory that
    is deleted immediately after parsing so no PDF is stored on disk or in Supabase.
    """
    if getattr(settings, "STORE_UPLOADED_PDFS", False):
        rel_path = f"{file_hash[:2]}/{file_hash}.pdf"
        dest_path = save_pdf_bytes(rel_path, file_bytes)
        yield dest_path, rel_path
    else:
        with tempfile.TemporaryDirectory() as tmp_dir:
            temp_path = Path(tmp_dir) / f"{file_hash}.pdf"
            temp_path.write_bytes(file_bytes)
            yield temp_path, ""


def ingest_pdf_bytes(
    batch: UploadBatch,
    filename: str,
    file_bytes: bytes,
    uploaded_by=None,
    is_return: bool = False,
) -> Tuple[UploadedPdf, dict]:
    """
    Validate, parse, and persist extracted text/data for one PDF file.
    Returns (UploadedPdf, summary_dict).
    """
    if not filename or not filename.lower().endswith(".pdf"):
        raise PdfUploadError("Please upload a valid PDF file (.pdf).")

    # Sanitize filename: strip directory paths, null bytes, and control characters
    filename = filename.replace("\x00", "").replace("\\", "/").split("/")[-1].strip()
    filename = "".join(ch for ch in filename if ord(ch) >= 32)[:180] or "upload.pdf"

    max_bytes = settings.MAX_PDF_SIZE_MB * 1024 * 1024
    if len(file_bytes) == 0:
        raise PdfUploadError("This PDF file is empty.")
    if len(file_bytes) > max_bytes:
        raise PdfUploadError(f"File exceeds the {settings.MAX_PDF_SIZE_MB} MB size limit.")

    if not file_bytes.lstrip().startswith(b"%PDF-"):
        raise PdfUploadError("This does not appear to be a valid PDF file.")

    file_hash = compute_file_sha256(file_bytes)

    # Check if exact same PDF file was already processed in THIS batch
    existing_pdf_in_same_batch = batch.pdfs.filter(
        file_hash=file_hash, status="completed", is_return=is_return
    ).first()
    if existing_pdf_in_same_batch:
        dup_pdf = UploadedPdf.objects.create(
            batch=batch,
            uploaded_by=uploaded_by,
            original_filename=filename,
            file_hash=file_hash,
            storage_path=existing_pdf_in_same_batch.storage_path,
            file_size_bytes=len(file_bytes),
            page_count=existing_pdf_in_same_batch.page_count,
            is_return=is_return,
            status="duplicate",
            error_message="This PDF was already uploaded in this batch — skipped to prevent double counting.",
        )
        return dup_pdf, {
            "status": "duplicate",
            "message": dup_pdf.error_message,
            "bills_created": 0,
            "skipped_duplicates": 0,
            "existing_pdf_id": existing_pdf_in_same_batch.id,
        }

    try:
        with _pdf_source_path(file_bytes, file_hash) as (dest_path, rel_path):
            # Check password protection & page count
            try:
                doc = pdfium.PdfDocument(str(dest_path))
                page_count = len(doc)
                doc.close()
            except pdfium.PdfiumError as exc:
                msg = str(exc).lower()
                if "password" in msg:
                    raise PdfUploadError("This PDF is password-protected. Please upload an unlocked PDF.")
                raise PdfUploadError("This PDF file appears to be corrupted or unreadable.")
            except Exception:
                raise PdfUploadError("This PDF file appears to be corrupted or unreadable.")

            if page_count > settings.MAX_PDF_PAGES:
                raise PdfUploadError(f"PDF has {page_count} pages (limit is {settings.MAX_PDF_PAGES} pages).")

            pdf_record = UploadedPdf.objects.create(
                batch=batch,
                uploaded_by=uploaded_by,
                original_filename=filename,
                file_hash=file_hash,
                storage_path=rel_path,
                file_size_bytes=len(file_bytes),
                page_count=page_count,
                is_return=is_return,
                status="processing",
            )

            try:
                parsed = parse_pdf_file(dest_path)
            except pdfplumber.pdfminer.pdfparser.PDFSyntaxError:
                pdf_record.status = "failed"
                pdf_record.error_message = "PDF syntax is corrupted."
                pdf_record.save(update_fields=["status", "error_message"])
                raise PdfUploadError(pdf_record.error_message)
            except Exception:
                logger.exception("Failed to parse PDF job=%s", pdf_record.id)
                pdf_record.status = "failed"
                pdf_record.error_message = "Could not read this PDF. Please check the file."
                pdf_record.save(update_fields=["status", "error_message"])
                raise PdfUploadError(pdf_record.error_message)
    except RuntimeError as exc:
        logger.exception("Storage error while ingesting PDF")
        raise PdfUploadError("Could not process PDF due to a storage error. Please try again.") from exc

    bills_created = 0
    skipped_duplicates = 0
    skipped_messages: list[str] = []
    conflicts = 0

    with transaction.atomic():
        ledger_objs = [
            LedgerEntry.objects.create(
                uploaded_pdf=pdf_record,
                page_number=le.page_number,
                bill_number=le.bill_number,
                bill_date=le.bill_date,
                amount=le.amount,
                raw_line=le.raw_line,
            )
            for le in parsed.ledger_entries
        ]

        for pb in parsed.bills:
            customer_obj = None
            cust_name = " ".join((pb.customer_name or "").split())
            if cust_name:
                customer_obj, created_cust = Customer.objects.get_or_create(
                    normalized_name=cust_name.lower(),
                    defaults={
                        "name": cust_name,
                        "address": pb.customer_address or "",
                        "mobile": pb.customer_mobile or "",
                    },
                )
                if not created_cust:
                    updated_fields = []
                    if pb.customer_address and not customer_obj.address:
                        customer_obj.address = pb.customer_address
                        updated_fields.append("address")
                    if pb.customer_mobile and not customer_obj.mobile:
                        customer_obj.mobile = pb.customer_mobile
                        updated_fields.append("mobile")
                    if updated_fields:
                        customer_obj.save(update_fields=updated_fields)

            bill = Bill(
                batch=batch,
                uploaded_pdf=pdf_record,
                customer=customer_obj,
                bill_number=pb.bill_number,
                financial_year=pb.financial_year,
                bill_date=pb.bill_date,
                customer_name=pb.customer_name,
                customer_address=pb.customer_address,
                customer_mobile=pb.customer_mobile,
                source_file=filename,
                source_pages=pb.source_pages,
                goods_total=pb.goods_total,
                cgst_amount=pb.cgst_amount,
                sgst_amount=pb.sgst_amount,
                freight_charged=pb.freight_charged,
                round_off=pb.round_off,
                grand_total=pb.grand_total,
                amount_in_words=pb.amount_in_words,
                qty_summary=pb.qty_summary,
                content_hash="",
                is_return=is_return,
                is_active=False,
            )
            bill.save()

            for pl in pb.lines:
                product = _resolve_product_for_line(pl.raw_description, pl.is_truncated)
                prefilled_cp = None
                is_prefilled = False
                category = pl.category
                brand = pl.brand
                thickness = pl.thickness
                size = pl.size
                if product is None and not pl.is_truncated:
                    product, _ = Product.objects.get_or_create(
                        canonical_name=pl.raw_description,
                        defaults={
                            "category": pl.category,
                            "brand": pl.brand,
                            "thickness": pl.thickness,
                            "size": pl.size,
                            "unit": pl.unit,
                        },
                    )
                if product is not None:
                    category = product.category
                    brand = product.brand
                    thickness = product.thickness
                    size = product.size
                    product.total_qty_billed = (product.total_qty_billed or 0) + pl.quantity
                    product.save(update_fields=["total_qty_billed"])
                    if product.last_cost_price is not None:
                        prefilled_cp = product.last_cost_price
                        is_prefilled = True

                BillLine.objects.create(
                    bill=bill,
                    serial_no=pl.serial_no,
                    raw_description=pl.raw_description,
                    is_truncated=pl.is_truncated,
                    quantity=pl.quantity,
                    unit=pl.unit,
                    selling_price=pl.selling_price,
                    discount=pl.discount,
                    line_amount=pl.line_amount,
                    cost_price_per_unit=prefilled_cp,
                    is_prefilled_cost=is_prefilled,
                    product=product,
                    category=category,
                    brand=brand,
                    thickness=thickness,
                    size=size,
                )

            new_hash = compute_bill_content_hash(bill)

            # Check duplicate (bill_number + financial_year + is_return) among existing active bills
            existing_active = (
                Bill.objects.filter(
                    bill_number=bill.bill_number,
                    financial_year=bill.financial_year,
                    is_return=is_return,
                    is_active=True,
                )
                .exclude(id=bill.id)
                .first()
            )
            if existing_active is not None:
                if existing_active.content_hash == new_hash and (
                    existing_active.batch_id == batch.id or existing_active.owner_confirmed
                ):
                    # Identical duplicate within same batch or already verified earlier -> skip without re-saving or manipulating numbers
                    orig_date = (
                        existing_active.bill_date.strftime("%d-%m-%Y")
                        if existing_active.bill_date
                        else existing_active.created_at.strftime("%d-%m-%Y")
                    )
                    if existing_active.owner_confirmed:
                        skipped_messages.append(
                            f"EST. No. {bill.bill_number} already uploaded & verified on {orig_date} — skipped"
                        )
                    else:
                        skipped_messages.append(
                            f"EST. No. {bill.bill_number} already in this batch — skipped"
                        )
                    bill.delete()
                    skipped_duplicates += 1
                    continue
                else:
                    # Bill was already uploaded earlier (either in another batch or with different details).
                    # Security & Audit Rule: Do NOT silently deactivate or replace the original bill.
                    # Quarantine this new bill, link it, and flag it for Master Admin review.
                    bill.is_active = False
                    bill.is_duplicate_conflict = True
                    bill.duplicate_of = existing_active
                    bill.status = "Needs Review"

                    # Carry forward any previously entered cost prices or size notes as draft baseline
                    for pline in bill.lines.all():
                        old_line = existing_active.lines.filter(raw_description=pline.raw_description).first()
                        if old_line and old_line.cost_price_per_unit is not None:
                            pline.cost_price_per_unit = old_line.cost_price_per_unit
                            pline.is_prefilled_cost = True
                            if old_line.full_size_note:
                                pline.full_size_note = old_line.full_size_note
                            pline.save(update_fields=["cost_price_per_unit", "is_prefilled_cost", "full_size_note"])

                    orig_date = (
                        existing_active.bill_date.strftime("%d-%m-%Y")
                        if existing_active.bill_date
                        else existing_active.created_at.strftime("%d-%m-%Y")
                    )
                    audit_msg = (
                        f"Security & Audit Alert: EST. No. {bill.bill_number} was already uploaded on {orig_date} "
                        f"in {existing_active.batch.label} (Source: {existing_active.source_file}). "
                        f"Confirm with employee why this was re-uploaded before approving."
                    )
                    if audit_msg not in bill.review_reasons:
                        bill.review_reasons.append(audit_msg)

                    existing_active.is_duplicate_conflict = True
                    existing_active.save(update_fields=["is_duplicate_conflict"])
                    validate_bill(existing_active, ledger_objs)
                    conflicts += 1

            # Activate bill if it is not a conflict
            if not bill.is_duplicate_conflict:
                bill.is_active = True

            bill.content_hash = new_hash
            bill.save(update_fields=["is_active", "content_hash"])
            validate_bill(bill, ledger_objs, pb.parse_warnings)
            bills_created += 1

        if bills_created == 0 and skipped_duplicates > 0:
            pdf_record.status = "duplicate"
            pdf_record.error_message = " | ".join(skipped_messages) or "All bills in this PDF were already uploaded."
            pdf_record.save(update_fields=["status", "error_message"])
            return pdf_record, {
                "status": "duplicate",
                "message": pdf_record.error_message,
                "bills_created": 0,
                "skipped_duplicates": skipped_duplicates,
                "conflicts": conflicts,
                "ledger_rows": len(parsed.ledger_entries),
            }

        pdf_record.status = "completed"
        pdf_record.save(update_fields=["status"])

    return pdf_record, {
        "status": "completed",
        "bills_created": bills_created,
        "skipped_duplicates": skipped_duplicates,
        "warning": " | ".join(skipped_messages) if skipped_messages else "",
        "conflicts": conflicts,
        "ledger_rows": len(parsed.ledger_entries),
    }
