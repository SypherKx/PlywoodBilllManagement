import io
import json
import threading
import zipfile
from datetime import date, datetime
from decimal import Decimal, InvalidOperation

import pypdfium2 as pdfium

_PDFIUM_LOCK = threading.Lock()
from django.conf import settings
from django.contrib import messages
from django.contrib.auth import authenticate, login, logout
from django.contrib.auth.decorators import login_required
from django.contrib.auth.models import User
from django.db import transaction
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST

from bills.models import (
    Bill,
    BillLine,
    Product,
    ProductAlias,
    ShowroomSetting,
    UploadBatch,
    UploadedPdf,
)
from bills.roles import (
    ROLE_EMPLOYEE,
    ROLE_MASTER,
    ensure_roles_exist,
    is_master_admin,
    master_admin_required,
)
from bills.services.categorizer import CATEGORIES, token_similarity
from bills.services.excel_export import generate_excel_report
from bills.services.indian_numbers import financial_year_for_date, parse_indian_decimal, quantize_money
from bills.services.ingestion import PdfUploadError, ingest_pdf_bytes
from bills.services.profit import compute_bill_profit
from bills.services.storage import delete_pdf_file, ensure_local_pdf
from bills.services.validator import validate_bill


def _get_or_create_today_batch() -> UploadBatch:
    today = timezone.localdate()
    batch = UploadBatch.objects.filter(upload_date=today).order_by("-id").first()
    if batch is None:
        batch = UploadBatch.objects.create(
            upload_date=today,
            label=f"Batch {today.strftime('%d-%m-%Y')}",
        )
    return batch


def _resolve_active_batch(request: HttpRequest) -> UploadBatch:
    batch_id = request.GET.get("batch_id") or request.session.get("active_batch_id")
    if batch_id:
        batch = UploadBatch.objects.filter(id=batch_id).first()
        if batch:
            request.session["active_batch_id"] = batch.id
            return batch
    batch = _get_or_create_today_batch()
    request.session["active_batch_id"] = batch.id
    return batch


def login_view(request: HttpRequest) -> HttpResponse:
    if not User.objects.exists():
        return redirect("setup")
    if request.user.is_authenticated:
        return redirect("upload_page")

    selected_role = request.POST.get("login_role") or request.GET.get("role") or "master_admin"
    if selected_role not in ("master_admin", "employee"):
        selected_role = "master_admin"

    error = ""
    if request.method == "POST":
        username = request.POST.get("username", "").strip()
        password = request.POST.get("password", "")
        posted_role = request.POST.get("login_role", "").strip()
        user = authenticate(request, username=username, password=password)
        if user is not None:
            user_is_master = is_master_admin(user)
            if posted_role == "employee" and user_is_master:
                error = "This is a Master Admin account. Please select 'Master Admin' above to sign in."
            elif posted_role == "master_admin" and not user_is_master:
                error = "This is an Employee account. Please select 'Employee' above to sign in."
            else:
                login(request, user)
                return redirect(request.GET.get("next") or "upload_page")
        else:
            error = "Invalid username or password. Please try again."

    return render(
        request,
        "bills/login.html",
        {"error": error, "selected_role": selected_role},
    )


@require_POST
def logout_view(request: HttpRequest) -> HttpResponse:
    logout(request)
    next_role = request.POST.get("role", "").strip()
    if next_role in ("master_admin", "employee"):
        return redirect(f"{reverse('login')}?role={next_role}")
    return redirect("login")


def setup_view(request: HttpRequest) -> HttpResponse:
    has_users = User.objects.exists()
    if has_users and not request.user.is_authenticated:
        return redirect("login")
    if has_users and not is_master_admin(request.user):
        return HttpResponse(
            "Access Denied: Only the Master Admin can change showroom settings.",
            status=403,
            content_type="text/plain; charset=utf-8",
        )

    ensure_roles_exist()
    setting = ShowroomSetting.objects.first() or ShowroomSetting()
    error = ""

    if request.method == "POST":
        showroom_name = request.POST.get("showroom_name", "Plywood Showroom").strip() or "Plywood Showroom"
        tax_basis = request.POST.get("tax_basis", "unset")
        if tax_basis not in ("with_gst", "without_gst"):
            error = "Please select a GST tax basis (With GST or Without GST)."
        else:
            if not has_users:
                username = request.POST.get("username", "").strip()
                password = request.POST.get("password", "")
                if not username or len(password) < 8:
                    error = "Please enter a username and a password of at least 8 characters."
                else:
                    user = User.objects.create_user(username=username, password=password, is_superuser=True)
                    master_grp, _ = ensure_roles_exist()
                    user.groups.add(master_grp)
                    login(request, user)
            if not error:
                setting.showroom_name = showroom_name
                setting.tax_basis = tax_basis
                setting.save()
                messages.success(request, "Settings saved successfully.")
                return redirect("upload_page")

    employees = User.objects.filter(groups__name=ROLE_EMPLOYEE).order_by("username") if has_users else []
    return render(
        request,
        "bills/setup.html",
        {"has_users": has_users, "setting": setting, "error": error, "employees": employees},
    )


@master_admin_required
@require_POST
def create_employee_view(request: HttpRequest) -> HttpResponse:
    username = request.POST.get("emp_username", "").strip()
    password = request.POST.get("emp_password", "")
    if not username or len(password) < 8:
        messages.error(request, "Employee username and a password of at least 8 characters are required.")
        return redirect("setup")
    if User.objects.filter(username=username).exists():
        messages.error(request, f"Username '{username}' already exists.")
        return redirect("setup")
    _, emp_grp = ensure_roles_exist()
    emp = User.objects.create_user(username=username, password=password)
    emp.groups.add(emp_grp)
    messages.success(request, f"Employee account '{username}' created.")
    return redirect("setup")


@master_admin_required
@require_POST
def toggle_employee_view(request: HttpRequest, user_id: int) -> HttpResponse:
    emp = get_object_or_404(User, id=user_id, groups__name=ROLE_EMPLOYEE)
    emp.is_active = not emp.is_active
    emp.save(update_fields=["is_active"])
    state = "activated" if emp.is_active else "disabled"
    messages.success(request, f"Employee '{emp.username}' {state}.")
    return redirect("setup")


@login_required
def upload_page(request: HttpRequest) -> HttpResponse:
    setting = ShowroomSetting.objects.first()
    if not setting or setting.tax_basis == "unset":
        if is_master_admin(request.user):
            return redirect("setup")
        return HttpResponse(
            "Showroom setup is pending. Please ask the Master Admin to complete initial setup.",
            status=503,
            content_type="text/plain; charset=utf-8",
        )

    batch = _resolve_active_batch(request)
    pdfs = batch.pdfs.select_related("uploaded_by").order_by("-id")
    return render(
        request,
        "bills/upload.html",
        {
            "active_tab": "upload",
            "batch": batch,
            "pdfs": pdfs,
            "today_str": timezone.localdate().strftime("%d %b %Y"),
            "max_mb": settings.MAX_PDF_SIZE_MB,
        },
    )


@login_required
@require_POST
def upload_single_pdf(request: HttpRequest) -> JsonResponse:
    batch = _resolve_active_batch(request)
    uploaded_file = request.FILES.get("file")
    if uploaded_file is None:
        return JsonResponse({"ok": False, "error": "No PDF file was received."}, status=400)

    try:
        file_bytes = uploaded_file.read()
        pdf_rec, summary = ingest_pdf_bytes(batch, uploaded_file.name, file_bytes, uploaded_by=request.user)
        request.session["selected_pdf_id"] = pdf_rec.id
        return JsonResponse(
            {
                "ok": True,
                "pdf_id": pdf_rec.id,
                "filename": pdf_rec.original_filename,
                **summary,
            }
        )
    except PdfUploadError as exc:
        return JsonResponse({"ok": False, "filename": uploaded_file.name, "error": str(exc)}, status=400)


@login_required
@require_POST
def create_new_batch(request: HttpRequest) -> HttpResponse:
    today = timezone.localdate()
    count = UploadBatch.objects.filter(upload_date=today).count() + 1
    batch = UploadBatch.objects.create(
        upload_date=today,
        label=f"Batch {today.strftime('%d-%m-%Y')} #{count}",
    )
    request.session["active_batch_id"] = batch.id
    return redirect("upload_page")


@login_required
@require_POST
def delete_uploaded_pdf(request: HttpRequest, pdf_id: int) -> HttpResponse:
    pdf_rec = get_object_or_404(UploadedPdf, id=pdf_id)
    filename = pdf_rec.original_filename
    file_hash = pdf_rec.file_hash
    storage_path = pdf_rec.storage_path

    with transaction.atomic():
        # Clear duplicate conflict flags on any remaining bills that conflicted with this PDF's bills
        bill_keys = list(pdf_rec.bills.values_list("bill_number", "financial_year"))
        pdf_rec.delete()
        for bn, fy in bill_keys:
            remaining = list(Bill.objects.filter(bill_number=bn, financial_year=fy))
            if len(remaining) == 1 and remaining[0].is_duplicate_conflict:
                remaining[0].is_duplicate_conflict = False
                remaining[0].save(update_fields=["is_duplicate_conflict"])
                validate_bill(remaining[0], list(remaining[0].uploaded_pdf.ledger_entries.all()))

    if not UploadedPdf.objects.filter(file_hash=file_hash).exists():
        delete_pdf_file(storage_path)

    messages.success(request, f"Removed '{filename}' and its extracted bills from this batch.")
    return redirect("upload_page")


def _resolve_selected_pdf(request: HttpRequest, batch: UploadBatch) -> UploadedPdf | None:
    if "pdf_id" in request.GET:
        raw = request.GET.get("pdf_id", "").strip()
        if raw == "":
            request.session.pop("selected_pdf_id", None)
            return None
        if raw.isdigit():
            pdf_obj = batch.pdfs.filter(id=int(raw)).first()
            if pdf_obj:
                request.session["selected_pdf_id"] = pdf_obj.id
                return pdf_obj
    saved_id = request.session.get("selected_pdf_id")
    if saved_id:
        return batch.pdfs.filter(id=saved_id).first()
    return None


@master_admin_required
def review_page(request: HttpRequest) -> HttpResponse:
    batch = _resolve_active_batch(request)
    batch_pdfs = list(batch.pdfs.filter(status="completed").order_by("-id"))
    if request.GET.get("mode") == "batch" and "pdf_id" not in request.GET:
        request.session.pop("selected_pdf_id", None)
    selected_pdf = _resolve_selected_pdf(request, batch)

    bills_qs = (
        batch.bills.select_related("uploaded_pdf", "duplicate_of__batch")
        .prefetch_related("lines")
        .order_by("id")
    )
    if selected_pdf:
        bills_qs = bills_qs.filter(uploaded_pdf=selected_pdf)

    all_bills = list(bills_qs)
    default_mode = "batch" if selected_pdf else "single"
    mode = request.GET.get("mode", default_mode)
    if mode not in ("single", "batch"):
        mode = default_mode

    bills = all_bills
    prev_bill_id = None
    next_bill_id = None
    current_index = 0
    selected_bill = None

    if mode == "single" and all_bills:
        bill_id_param = request.GET.get("bill_id")
        if bill_id_param and bill_id_param.isdigit():
            for idx, b in enumerate(all_bills):
                if b.id == int(bill_id_param):
                    current_index = idx
                    break
        else:
            for idx, b in enumerate(all_bills):
                if b.status == "Needs Review":
                    current_index = idx
                    break
        selected_bill = all_bills[current_index]
        bills = [selected_bill]
        if current_index > 0:
            prev_bill_id = all_bills[current_index - 1].id
        if current_index + 1 < len(all_bills):
            next_bill_id = all_bills[current_index + 1].id

    return render(
        request,
        "bills/review.html",
        {
            "active_tab": "review",
            "batch": batch,
            "batch_pdfs": batch_pdfs,
            "selected_pdf": selected_pdf,
            "bills": bills,
            "all_bills": all_bills,
            "mode": mode,
            "selected_bill": selected_bill,
            "current_index": current_index + 1,
            "total_bills": len(all_bills),
            "prev_bill_id": prev_bill_id,
            "next_bill_id": next_bill_id,
            "today_str": batch.upload_date.strftime("%d %b %Y"),
        },
    )


@login_required
@require_GET
def render_pdf_page_png(request: HttpRequest, bill_id: int, page_num: int) -> HttpResponse:
    bill = get_object_or_404(Bill, id=bill_id)
    pdf_path = ensure_local_pdf(bill.uploaded_pdf.storage_path)
    if pdf_path is None or not pdf_path.exists():
        return HttpResponse(status=404)

    cache_dir = settings.PRIVATE_STORAGE_ROOT / "page_cache" / bill.uploaded_pdf.file_hash
    cache_dir.mkdir(parents=True, exist_ok=True)
    cache_file = cache_dir / f"page_{page_num}.png"
    if cache_file.exists():
        return HttpResponse(cache_file.read_bytes(), content_type="image/png")

    with _PDFIUM_LOCK:
        if cache_file.exists():
            return HttpResponse(cache_file.read_bytes(), content_type="image/png")
        doc = pdfium.PdfDocument(str(pdf_path))
        if page_num < 1 or page_num > len(doc):
            doc.close()
            return HttpResponse(status=404)
        page = doc[page_num - 1]
        bitmap = page.render(scale=1.6)
        pil_img = bitmap.to_pil()
        buf = io.BytesIO()
        pil_img.save(buf, format="PNG")
        png_bytes = buf.getvalue()
        doc.close()
        cache_file.write_bytes(png_bytes)

    return HttpResponse(png_bytes, content_type="image/png")


@master_admin_required
@require_POST
def save_bill_review(request: HttpRequest, bill_id: int) -> HttpResponse:
    bill = get_object_or_404(Bill, id=bill_id)
    with transaction.atomic():
        bill.bill_number = request.POST.get("bill_number", bill.bill_number).strip()
        raw_date = request.POST.get("bill_date", "").strip()
        if raw_date:
            try:
                parsed_d = datetime.strptime(raw_date, "%Y-%m-%d").date()
                bill.bill_date = parsed_d
                bill.financial_year = financial_year_for_date(parsed_d)
            except ValueError:
                pass
        bill.customer_name = request.POST.get("customer_name", bill.customer_name).strip()

        cgst = parse_indian_decimal(request.POST.get("cgst_amount"))
        if cgst is not None:
            bill.cgst_amount = quantize_money(cgst)

        sgst = parse_indian_decimal(request.POST.get("sgst_amount"))
        if sgst is not None:
            bill.sgst_amount = quantize_money(sgst)

        freight = parse_indian_decimal(request.POST.get("freight_charged"))
        if freight is not None:
            bill.freight_charged = quantize_money(freight)

        round_off = parse_indian_decimal(request.POST.get("round_off"))
        if round_off is not None:
            bill.round_off = quantize_money(round_off)

        grand_total = parse_indian_decimal(request.POST.get("grand_total"))
        if grand_total is not None:
            bill.grand_total = quantize_money(grand_total)

        for line in bill.lines.all():
            prefix = f"line_{line.id}_"
            desc = request.POST.get(prefix + "raw_description")
            if desc is not None:
                line.raw_description = desc.strip()
            qty = parse_indian_decimal(request.POST.get(prefix + "quantity"))
            if qty is not None:
                line.quantity = qty
            sp = parse_indian_decimal(request.POST.get(prefix + "selling_price"))
            if sp is not None:
                line.selling_price = quantize_money(sp)
            disc = parse_indian_decimal(request.POST.get(prefix + "discount"))
            if disc is not None:
                line.discount = quantize_money(disc)
            amt = parse_indian_decimal(request.POST.get(prefix + "line_amount"))
            if amt is not None:
                line.line_amount = quantize_money(amt)
            line.save()

        bill.owner_confirmed = request.POST.get("confirm_verified") == "1"
        bill.save()
        ledger_entries = list(bill.uploaded_pdf.ledger_entries.all())
        validate_bill(bill, ledger_entries)

    messages.success(request, f"Bill {bill.bill_number} updated ({bill.status}).")
    mode = request.POST.get("review_mode", "single")
    pdf_id = request.POST.get("review_pdf_id", "").strip()
    pdf_q = f"&pdf_id={pdf_id}" if pdf_id else ""
    if mode == "batch":
        return redirect(f"/review/?mode=batch{pdf_q}")
    return redirect(f"/review/?mode=single&bill_id={bill.id}{pdf_q}")


@master_admin_required
@require_POST
def resolve_duplicate_conflict(request: HttpRequest, bill_id: int) -> HttpResponse:
    chosen = get_object_or_404(Bill, id=bill_id)
    with transaction.atomic():
        # Deactivate any other bills with the same bill_number + financial_year
        siblings = Bill.objects.filter(
            bill_number=chosen.bill_number,
            financial_year=chosen.financial_year,
        ).exclude(id=chosen.id)
        for sib in siblings:
            sib.is_active = False
            sib.is_duplicate_conflict = False
            sib.save(update_fields=["is_active", "is_duplicate_conflict"])

        chosen.is_active = True
        chosen.is_duplicate_conflict = False
        chosen.duplicate_of = None
        chosen.save(update_fields=["is_active", "is_duplicate_conflict", "duplicate_of"])
        validate_bill(chosen, list(chosen.uploaded_pdf.ledger_entries.all()))

    messages.success(request, f"Bill {chosen.bill_number} is now the active bill.")
    return redirect("review_page")


def _find_alias_suggestion(line: BillLine, all_products: list[Product]) -> Product | None:
    if line.is_truncated or line.product_id is not None:
        return None
    best_prod = None
    best_score = 0.0
    for prod in all_products:
        score = token_similarity(line.raw_description, prod.canonical_name)
        if score >= 0.65 and score > best_score:
            best_score = score
            best_prod = prod
    return best_prod


@login_required
def cost_entry_page(request: HttpRequest) -> HttpResponse:
    batch = _resolve_active_batch(request)
    batch_pdfs = list(batch.pdfs.filter(status="completed").order_by("-id"))
    selected_pdf = _resolve_selected_pdf(request, batch)

    bills_qs = (
        batch.bills.all()
        .select_related("duplicate_of__batch")
        .prefetch_related("lines__product")
        .order_by("bill_date", "bill_number", "id")
    )
    if selected_pdf:
        filtered_bills = list(bills_qs.filter(uploaded_pdf=selected_pdf))
        bills = filtered_bills if filtered_bills else list(bills_qs)
    else:
        bills = list(bills_qs)
    all_products = list(Product.objects.all())

    bill_cards = []
    total_lines_count = 0
    entered_lines_count = 0
    for bill in bills:
        p = compute_bill_profit(bill)
        lines_data = []
        for ln in bill.lines.all():
            total_lines_count += 1
            if ln.cost_price_per_unit is not None:
                entered_lines_count += 1
            lp = p.line_map.get(ln.id)
            suggestion = _find_alias_suggestion(ln, all_products)
            lines_data.append(
                {
                    "line": ln,
                    "profit": lp,
                    "alias_suggestion": suggestion,
                }
            )
        bill_cards.append({"bill": bill, "profit": p, "lines": lines_data})

    progress_pct = int(round((entered_lines_count / total_lines_count) * 100)) if total_lines_count > 0 else 0
    all_costs_entered = (entered_lines_count >= total_lines_count and total_lines_count > 0)

    return render(
        request,
        "bills/cost_entry.html",
        {
            "active_tab": "cost",
            "batch": batch,
            "batch_pdfs": batch_pdfs,
            "selected_pdf": selected_pdf,
            "bill_cards": bill_cards,
            "total_lines_count": total_lines_count,
            "entered_lines_count": entered_lines_count,
            "progress_pct": progress_pct,
            "all_costs_entered": all_costs_entered,
            "today_str": batch.upload_date.strftime("%d %b %Y"),
        },
    )


@login_required
@require_POST
def save_line_cost(request: HttpRequest, line_id: int) -> JsonResponse:
    line = get_object_or_404(BillLine.objects.select_related("bill", "product"), id=line_id)
    raw_cp = request.POST.get("cost_price", "").strip()
    full_size_note = request.POST.get("full_size_note")

    if raw_cp == "":
        cp_val = None
    else:
        try:
            cp_val = quantize_money(Decimal(raw_cp.replace(",", "")))
            if cp_val < Decimal("0.00"):
                return JsonResponse({"ok": False, "error": "Cost price cannot be negative."}, status=400)
        except (InvalidOperation, ValueError):
            return JsonResponse({"ok": False, "error": "Please enter a valid number."}, status=400)

    with transaction.atomic():
        line.cost_price_per_unit = cp_val
        line.is_prefilled_cost = False
        if full_size_note is not None:
            line.full_size_note = full_size_note.strip()

        # Only create/update Product memory for non-truncated items
        if cp_val is not None and not line.is_truncated:
            if line.product is None:
                product, _ = Product.objects.get_or_create(
                    canonical_name=line.raw_description,
                    defaults={
                        "category": line.category,
                        "brand": line.brand,
                        "thickness": line.thickness,
                        "size": line.size,
                        "unit": line.unit,
                        "last_cost_price": cp_val,
                    },
                )
                line.product = product
            else:
                product = line.product
            product.last_cost_price = cp_val
            product.save(update_fields=["last_cost_price", "updated_at"])

        line.save()

    bill_profit = compute_bill_profit(line.bill)
    lp = bill_profit.line_map[line.id]
    if not is_master_admin(request.user):
        return JsonResponse(
            {
                "ok": True,
                "line_id": line.id,
                "is_pending": lp.is_pending,
                "profit_hidden": True,
                "bill_id": line.bill.id,
                "bill_is_pending": bill_profit.is_pending,
            }
        )
    return JsonResponse(
        {
            "ok": True,
            "line_id": line.id,
            "is_pending": lp.is_pending,
            "line_cost": str(lp.line_cost) if lp.line_cost is not None else None,
            "line_profit": str(lp.line_profit) if lp.line_profit is not None else None,
            "is_loss": lp.is_loss,
            "cp_higher_than_sp": lp.cp_higher_than_sp,
            "bill_id": line.bill.id,
            "bill_is_pending": bill_profit.is_pending,
            "bill_net_profit": str(bill_profit.net_profit) if bill_profit.net_profit is not None else None,
            "bill_has_loss": bill_profit.has_loss,
        }
    )


@login_required
@require_POST
def save_freight_cost(request: HttpRequest, bill_id: int) -> JsonResponse:
    bill = get_object_or_404(Bill, id=bill_id)
    raw_fc = request.POST.get("actual_freight_cost", "").strip()
    if raw_fc == "":
        fc_val = None
    else:
        try:
            fc_val = quantize_money(Decimal(raw_fc.replace(",", "")))
            if fc_val < Decimal("0.00"):
                return JsonResponse({"ok": False, "error": "Freight cost cannot be negative."}, status=400)
        except (InvalidOperation, ValueError):
            return JsonResponse({"ok": False, "error": "Please enter a valid number."}, status=400)

    bill.actual_freight_cost = fc_val
    bill.save(update_fields=["actual_freight_cost", "updated_at"])
    bp = compute_bill_profit(bill)
    if not is_master_admin(request.user):
        return JsonResponse({"ok": True, "bill_id": bill.id, "profit_hidden": True})
    return JsonResponse(
        {
            "ok": True,
            "bill_id": bill.id,
            "bill_net_profit": str(bp.net_profit) if bp.net_profit is not None else None,
            "freight_status_note": bp.freight_status_note,
        }
    )


@login_required
@require_POST
def link_product_alias(request: HttpRequest) -> HttpResponse:
    line_id = request.POST.get("line_id")
    product_id = request.POST.get("product_id")
    line = get_object_or_404(BillLine, id=line_id)
    product = get_object_or_404(Product, id=product_id)
    if line.is_truncated:
        messages.error(request, "Cannot link items with a truncated description.")
        return redirect("cost_entry_page")

    with transaction.atomic():
        ProductAlias.objects.get_or_create(
            alias_name=line.raw_description,
            defaults={"product": product, "confirmed": True},
        )
        line.product = product
        line.category = product.category
        line.brand = product.brand
        line.thickness = product.thickness
        line.size = product.size
        if line.cost_price_per_unit is None and product.last_cost_price is not None:
            line.cost_price_per_unit = product.last_cost_price
            line.is_prefilled_cost = True
        line.save()

    messages.success(request, f"Linked '{line.raw_description}' to '{product.canonical_name}'.")
    pdf_id = request.POST.get("pdf_id", "").strip()
    if pdf_id:
        return redirect(f"/cost/?pdf_id={pdf_id}")
    return redirect("cost_entry_page")


def _summarize_bills(
    bills: list[Bill],
    category_filter: str = "",
    selected_pdf: UploadedPdf | None = None,
    title_label: str = "",
) -> dict:
    total_goods_sales = Decimal("0.00")
    total_cgst = Decimal("0.00")
    total_sgst = Decimal("0.00")
    total_freight = Decimal("0.00")
    total_grand_total = Decimal("0.00")
    total_cost = Decimal("0.00")
    total_goods_profit = Decimal("0.00")
    total_net_profit = Decimal("0.00")
    included_count = 0
    excluded_count = 0
    category_map: dict[str, dict] = {}
    customer_map: dict[str, dict] = {}
    pdf_map: dict[int, dict] = {}
    bill_rows = []
    all_items = []
    excluded_links = []
    total_items_sold = 0

    for bill in bills:
        bp = compute_bill_profit(bill)
        bill_rows.append({"bill": bill, "profit": bp})
        bill_lines = list(bill.lines.all())
        for line in bill_lines:
            if category_filter and (line.category or "Unknown") != category_filter:
                continue
            all_items.append({"bill": bill, "line": line, "profit": bp.line_map.get(line.id)})
            total_items_sold += 1

        pdf_rec = bill.uploaded_pdf
        p_entry = pdf_map.setdefault(
            pdf_rec.id,
            {
                "pdf": pdf_rec,
                "customer": bill.customer_name.strip() or "-",
                "bill_count": 0,
                "item_count": 0,
                "sales": Decimal("0.00"),
                "cost": Decimal("0.00"),
                "profit": Decimal("0.00"),
                "has_excluded": False,
            },
        )
        p_entry["bill_count"] += 1
        p_entry["item_count"] += len(bill_lines)
        if bp.is_excluded_from_totals:
            p_entry["has_excluded"] = True
        else:
            p_entry["sales"] += bp.goods_sales
            p_entry["cost"] += bp.total_cost or Decimal("0.00")
            p_entry["profit"] += bp.net_profit or Decimal("0.00")

        if bp.is_excluded_from_totals:
            excluded_count += 1
            if bill.status != "Verified" or bill.is_duplicate_conflict:
                excluded_links.append(
                    {
                        "label": f"Fix Review: EST #{bill.bill_number}",
                        "url": f"/review/?mode=single&bill_id={bill.id}",
                    }
                )
            elif bp.is_pending:
                excluded_links.append(
                    {
                        "label": f"Enter CP: EST #{bill.bill_number}",
                        "url": f"/cost/#bill-card-{bill.id}",
                    }
                )
        else:
            included_count += 1
            total_cgst += bill.cgst_amount
            total_sgst += bill.sgst_amount
            total_freight += bill.freight_charged
            total_grand_total += bill.grand_total
            if category_filter:
                cat_sales = Decimal("0.00")
                cat_cost = Decimal("0.00")
                cat_profit = Decimal("0.00")
                for line in bill_lines:
                    if (line.category or "Unknown") == category_filter:
                        lp = bp.line_map[line.id]
                        cat_sales += line.line_amount
                        cat_cost += lp.line_cost or Decimal("0.00")
                        cat_profit += lp.line_profit or Decimal("0.00")
                total_goods_sales += cat_sales
                total_cost += cat_cost
                total_goods_profit += cat_profit
                total_net_profit += cat_profit
            else:
                total_goods_sales += bp.goods_sales
                total_cost += bp.total_cost or Decimal("0.00")
                total_goods_profit += bp.goods_profit or Decimal("0.00")
                total_net_profit += bp.net_profit or Decimal("0.00")

            cust_key = bill.customer_name.strip() or "Walk-in / Unknown"
            c_entry = customer_map.setdefault(
                cust_key,
                {
                    "customer": cust_key,
                    "bill_count": 0,
                    "sales": Decimal("0.00"),
                    "cost": Decimal("0.00"),
                    "profit": Decimal("0.00"),
                },
            )
            c_entry["bill_count"] += 1
            c_entry["sales"] += bp.goods_sales
            c_entry["cost"] += bp.total_cost or Decimal("0.00")
            c_entry["profit"] += bp.net_profit or Decimal("0.00")

            for line in bill_lines:
                lp = bp.line_map[line.id]
                cat = line.category or "Unknown"
                if category_filter and cat != category_filter:
                    continue
                entry = category_map.setdefault(
                    cat,
                    {
                        "category": cat,
                        "sales": Decimal("0.00"),
                        "cost": Decimal("0.00"),
                        "profit": Decimal("0.00"),
                    },
                )
                entry["sales"] += line.line_amount
                entry["cost"] += lp.line_cost or Decimal("0.00")
                entry["profit"] += lp.line_profit or Decimal("0.00")

    categories = sorted(category_map.values(), key=lambda x: x["sales"], reverse=True)
    customers = sorted(customer_map.values(), key=lambda x: x["sales"], reverse=True)
    pdf_summaries = list(pdf_map.values())
    all_final = len(bills) > 0 and excluded_count == 0
    verified_bills_count = sum(1 for b in bills if b.status == "Verified" and not b.is_duplicate_conflict)
    costed_items_count = sum(1 for it in all_items if not it["profit"].is_pending)
    overall_margin = (
        quantize_money((total_goods_profit / total_goods_sales) * Decimal("100"))
        if total_goods_sales > Decimal("0.00")
        else Decimal("0.00")
    )

    person_info = None
    unique_custs = {b.customer_name.strip() for b in bills if b.customer_name.strip()}
    if len(unique_custs) == 1 and bills:
        sample_b = next((b for b in bills if b.customer_name.strip()), bills[0])
        person_info = {
            "name": sample_b.customer_name.strip(),
            "address": sample_b.customer_address.strip(),
            "mobile": sample_b.customer_mobile.strip(),
            "bill_count": len(bills),
            "source_file": selected_pdf.original_filename if selected_pdf else sample_b.source_file,
        }

    return {
        "selected_pdf": selected_pdf,
        "person_info": person_info,
        "title_label": title_label,
        "bills": bills,
        "bill_rows": bill_rows,
        "all_items": all_items,
        "total_items_sold": total_items_sold,
        "verified_bills_count": verified_bills_count,
        "total_bills_count": len(bills),
        "costed_items_count": costed_items_count,
        "pdf_summaries": pdf_summaries,
        "total_goods_sales": quantize_money(total_goods_sales),
        "total_cgst": quantize_money(total_cgst),
        "total_sgst": quantize_money(total_sgst),
        "total_freight": quantize_money(total_freight),
        "total_grand_total": quantize_money(total_grand_total),
        "total_cost": quantize_money(total_cost),
        "total_goods_profit": quantize_money(total_goods_profit),
        "total_net_profit": quantize_money(total_net_profit),
        "overall_margin": overall_margin,
        "included_count": included_count,
        "excluded_count": excluded_count,
        "excluded_links": excluded_links,
        "all_final": all_final,
        "categories": categories,
        "customers": customers,
    }


def _build_report_context(request: HttpRequest) -> dict:
    """Build context for Step 4: PDF Profit Statement (focused on the selected PDF or current batch)."""
    batch = _resolve_active_batch(request)
    batch_pdfs = list(batch.pdfs.filter(status="completed").order_by("-id"))
    selected_pdf = _resolve_selected_pdf(request, batch)
    bills_qs = batch.bills.filter(is_active=True)
    title_label = batch.label
    if selected_pdf:
        bills_qs = bills_qs.filter(uploaded_pdf=selected_pdf)
        title_label = selected_pdf.original_filename

    customer_query = request.GET.get("customer", "").strip()
    category_filter = request.GET.get("category", "").strip()
    if customer_query:
        bills_qs = bills_qs.filter(customer_name__icontains=customer_query)
    if category_filter and category_filter in CATEGORIES:
        bills_qs = bills_qs.filter(lines__category=category_filter).distinct()
    else:
        category_filter = ""

    bills = list(bills_qs.select_related("uploaded_pdf").prefetch_related("lines").order_by("bill_date", "bill_number", "id"))
    summary = _summarize_bills(bills, category_filter=category_filter, selected_pdf=selected_pdf, title_label=title_label)
    summary.update({"batch": batch, "batch_pdfs": batch_pdfs, "category_filter": category_filter})
    return summary


def _build_reports_hub_context(request: HttpRequest) -> dict:
    """Build context for the dedicated top-level Reports section (Day, Monthly, Search)."""
    period = request.GET.get("period", "day").strip()
    if period not in ("day", "month", "search"):
        period = "day"

    today = timezone.localdate()
    day_str = request.GET.get("date", "").strip()
    month_str = request.GET.get("month", "").strip()
    customer_query = request.GET.get("customer", "").strip()
    category_filter = request.GET.get("category", "").strip()

    bills_qs = Bill.objects.filter(is_active=True)
    title_label = ""

    if period == "day":
        if day_str:
            try:
                target_day = datetime.strptime(day_str, "%Y-%m-%d").date()
            except ValueError:
                target_day = today
        else:
            target_day = today
        day_str = target_day.isoformat()
        bills_qs = bills_qs.filter(batch__upload_date=target_day)
        title_label = f"Day Report — {target_day.strftime('%d %b %Y')}"
    elif period == "month":
        if month_str:
            try:
                dt = datetime.strptime(month_str, "%Y-%m")
                yr, mo = dt.year, dt.month
            except ValueError:
                yr, mo = today.year, today.month
        else:
            yr, mo = today.year, today.month
        month_str = f"{yr:04d}-{mo:02d}"
        bills_qs = bills_qs.filter(bill_date__year=yr, bill_date__month=mo)
        title_label = f"Monthly Report — {datetime(yr, mo, 1).strftime('%B %Y')}"
    else:
        title_label = "All Bills — Search"

    if customer_query:
        bills_qs = bills_qs.filter(customer_name__icontains=customer_query)
    if category_filter and category_filter in CATEGORIES:
        bills_qs = bills_qs.filter(lines__category=category_filter).distinct()
    else:
        category_filter = ""

    bills = list(bills_qs.select_related("uploaded_pdf__uploaded_by").prefetch_related("lines").order_by("bill_date", "bill_number", "id"))
    all_customer_names = list(
        Bill.objects.filter(is_active=True)
        .exclude(customer_name="")
        .values_list("customer_name", flat=True)
        .distinct()
        .order_by("customer_name")
    )
    summary = _summarize_bills(bills, category_filter=category_filter, title_label=title_label)
    summary.update(
        {
            "period": period,
            "day_str": day_str,
            "month_str": month_str,
            "customer_query": customer_query,
            "category_filter": category_filter,
            "all_categories": CATEGORIES,
            "all_customer_names": all_customer_names,
        }
    )
    return summary


@master_admin_required
def reports_hub_page(request: HttpRequest) -> HttpResponse:
    ctx = _build_reports_hub_context(request)
    ctx["active_tab"] = "reports"
    ctx["today_str"] = timezone.localdate().strftime("%d %b %Y")
    return render(request, "bills/reports_hub.html", ctx)


@master_admin_required
def reports_hub_export_excel(request: HttpRequest) -> HttpResponse:
    ctx = _build_reports_hub_context(request)
    setting = ShowroomSetting.objects.first()
    showroom_name = setting.showroom_name if setting else "Plywood Showroom"
    xlsx_bytes = generate_excel_report(
        ctx["bills"],
        ctx["title_label"],
        showroom_name=showroom_name,
        person_info=ctx.get("person_info"),
    )
    filename = f"showroom-{ctx['period']}-report.xlsx"
    response = HttpResponse(
        xlsx_bytes,
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    response["Content-Disposition"] = f'attachment; filename="{filename}"'
    return response


@master_admin_required
def report_page(request: HttpRequest) -> HttpResponse:
    ctx = _build_report_context(request)
    ctx["active_tab"] = "report"
    ctx["today_str"] = ctx["batch"].upload_date.strftime("%d %b %Y")
    return render(request, "bills/report.html", ctx)


@master_admin_required
def export_excel(request: HttpRequest) -> HttpResponse:
    ctx = _build_report_context(request)
    setting = ShowroomSetting.objects.first()
    showroom_name = setting.showroom_name if setting else "Plywood Showroom"
    xlsx_bytes = generate_excel_report(
        ctx["bills"],
        ctx["title_label"],
        showroom_name=showroom_name,
        person_info=ctx.get("person_info"),
    )
    filename = f"profit-report-{ctx['batch'].upload_date.isoformat()}.xlsx"
    response = HttpResponse(
        xlsx_bytes,
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    response["Content-Disposition"] = f'attachment; filename="{filename}"'
    return response


@master_admin_required
def print_bill(request: HttpRequest, bill_id: int) -> HttpResponse:
    bill = get_object_or_404(Bill.objects.prefetch_related("lines"), id=bill_id)
    bp = compute_bill_profit(bill)
    return render(request, "bills/print_bill.html", {"bill": bill, "profit": bp})


@master_admin_required
def history_page(request: HttpRequest) -> HttpResponse:
    batches = UploadBatch.objects.prefetch_related("bills", "pdfs").order_by("-upload_date", "-id")
    return render(
        request,
        "bills/history.html",
        {
            "active_tab": "history",
            "batches": batches,
            "today_str": timezone.localdate().strftime("%d %b %Y"),
        },
    )


@master_admin_required
def products_page(request: HttpRequest) -> HttpResponse:
    products = Product.objects.prefetch_related("aliases").order_by("canonical_name")
    return render(
        request,
        "bills/products.html",
        {
            "active_tab": "products",
            "products": products,
            "categories": CATEGORIES,
            "today_str": timezone.localdate().strftime("%d %b %Y"),
        },
    )


@master_admin_required
@require_POST
def update_product(request: HttpRequest, product_id: int) -> HttpResponse:
    product = get_object_or_404(Product, id=product_id)
    product.category = request.POST.get("category", product.category)
    product.brand = request.POST.get("brand", product.brand).strip() or "Unknown"
    product.thickness = request.POST.get("thickness", product.thickness).strip() or "Unknown"
    product.size = request.POST.get("size", product.size).strip() or "Unknown"
    product.save()
    # Propagate updated tags to existing bill lines for this product
    BillLine.objects.filter(product=product).update(
        category=product.category,
        brand=product.brand,
        thickness=product.thickness,
        size=product.size,
    )
    messages.success(request, f"Updated product details for {product.canonical_name}.")
    return redirect("products_page")


@master_admin_required
def download_backup(request: HttpRequest) -> HttpResponse:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        data = {
            "exported_at": timezone.now().isoformat(),
            "products": list(
                Product.objects.values(
                    "canonical_name", "category", "brand", "thickness", "size", "unit", "last_cost_price"
                )
            ),
            "aliases": list(ProductAlias.objects.values("alias_name", "product__canonical_name")),
            "bills": [
                {
                    "bill_number": b.bill_number,
                    "financial_year": b.financial_year,
                    "bill_date": b.bill_date.isoformat() if b.bill_date else None,
                    "customer_name": b.customer_name,
                    "goods_total": str(b.goods_total),
                    "freight_charged": str(b.freight_charged),
                    "actual_freight_cost": str(b.actual_freight_cost) if b.actual_freight_cost is not None else None,
                    "round_off": str(b.round_off),
                    "grand_total": str(b.grand_total),
                    "status": b.status,
                    "lines": [
                        {
                            "serial_no": ln.serial_no,
                            "raw_description": ln.raw_description,
                            "full_size_note": ln.full_size_note,
                            "quantity": str(ln.quantity),
                            "unit": ln.unit,
                            "selling_price": str(ln.selling_price),
                            "cost_price_per_unit": str(ln.cost_price_per_unit)
                            if ln.cost_price_per_unit is not None
                            else None,
                            "line_amount": str(ln.line_amount),
                        }
                        for ln in b.lines.all()
                    ],
                }
                for b in Bill.objects.prefetch_related("lines").all()
            ],
        }
        zf.writestr("database_backup.json", json.dumps(data, indent=2, default=str))

        for pdf_file in settings.PRIVATE_STORAGE_ROOT.rglob("*.pdf"):
            zf.write(pdf_file, arcname=f"pdfs/{pdf_file.name}")

    response = HttpResponse(buf.getvalue(), content_type="application/zip")
    response["Content-Disposition"] = f'attachment; filename="showroom-backup-{date.today().isoformat()}.zip"'
    return response
