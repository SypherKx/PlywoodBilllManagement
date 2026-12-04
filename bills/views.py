import io
import json
import threading
import zipfile
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation

import pypdfium2 as pdfium

_PDFIUM_LOCK = threading.Lock()
from django.conf import settings
from django.contrib import messages
from django.contrib.auth import authenticate, login, logout
from django.contrib.auth.decorators import login_required
from django.contrib.auth.models import User
from django.contrib.auth.password_validation import validate_password
from django.contrib.sessions.models import Session
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Case, IntegerField, Q, Value, When
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_GET, require_POST

from bills.middleware import get_client_ip
from bills.models import (
    Bill,
    BillLine,
    Customer,
    GeneratedReport,
    Product,
    ProductAlias,
    ShowroomSetting,
    UploadBatch,
    UploadedPdf,
)
from bills.roles import (
    ROLE_EMPLOYEE,
    employee_required,
    ensure_default_users,
    ensure_roles_exist,
    is_master_admin,
    master_admin_required,
)
from bills.services.categorizer import CATEGORIES, token_similarity
from bills.services.excel_export import generate_excel_report
from bills.services.pdf_export import generate_pdf_report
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


def _resolve_active_batch(request: HttpRequest, create_if_missing: bool = False) -> UploadBatch | None:
    explicit_batch_id = request.GET.get("batch_id")
    if explicit_batch_id:
        batch = UploadBatch.objects.filter(id=explicit_batch_id).first()
        if batch:
            request.session["active_batch_id"] = batch.id
            return batch

    today = timezone.localdate()
    session_batch_id = request.session.get("active_batch_id")
    if session_batch_id:
        batch = UploadBatch.objects.filter(id=session_batch_id, upload_date=today).first()
        if batch:
            return batch

    batch = UploadBatch.objects.filter(upload_date=today).order_by("-id").first()
    if batch:
        request.session["active_batch_id"] = batch.id
        return batch

    if create_if_missing:
        batch = _get_or_create_today_batch()
        request.session["active_batch_id"] = batch.id
        return batch
    return None


def _display_batch_or_placeholder(request: HttpRequest) -> UploadBatch:
    """Return active saved batch, or an unsaved placeholder for today when nothing is uploaded yet."""
    batch = _resolve_active_batch(request, create_if_missing=False)
    if batch is not None:
        return batch
    today = timezone.localdate()
    return UploadBatch(upload_date=today, label=f"Batch {today.strftime('%d-%m-%Y')}")


@sensitive_post_parameters("password")
@never_cache
def login_view(request: HttpRequest) -> HttpResponse:
    ensure_default_users()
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
        client_ip = get_client_ip(request)
        lock_key = f"login_fail:{client_ip}:{username.lower()}"
        fail_count = cache.get(lock_key, 0)
        if fail_count >= 5:
            return render(
                request,
                "bills/login.html",
                {
                    "error": "Too many failed login attempts. Please wait 10 minutes before trying again.",
                    "selected_role": selected_role,
                },
                status=429,
            )

        user = authenticate(request, username=username, password=password)
        if user is not None:
            user_is_master = is_master_admin(user)
            if posted_role == "employee" and user_is_master:
                error = "This is a Master Admin account. Please select 'Master Admin' above to sign in."
            elif posted_role == "master_admin" and not user_is_master:
                error = "This is an Employee account. Please select 'Employee' above to sign in."
            else:
                cache.delete(lock_key)
                login(request, user)
                next_url = request.GET.get("next", "")
                if next_url and url_has_allowed_host_and_scheme(
                    next_url,
                    allowed_hosts={request.get_host()},
                    require_https=request.is_secure(),
                ):
                    return redirect(next_url)
                return redirect("upload_page")
        else:
            cache.set(lock_key, fail_count + 1, timeout=600)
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


@master_admin_required
@require_POST
def logout_all_devices_view(request: HttpRequest) -> HttpResponse:
    """Invalidate all active user sessions (Owner & Employee) across every device."""
    Session.objects.all().delete()
    logout(request)
    messages.success(request, "Logged out all users from every device. Please sign in again.")
    return redirect("login")


@master_admin_required
@require_POST
@sensitive_post_parameters("emp_password")
def create_employee_view(request: HttpRequest) -> HttpResponse:
    username = request.POST.get("emp_username", "").strip()
    password = request.POST.get("emp_password", "")
    if not username or len(password) < 8:
        messages.error(request, "Employee username and a password of at least 8 characters are required.")
        return redirect("upload_page")
    try:
        validate_password(password)
    except ValidationError as exc:
        messages.error(request, " ".join(exc.messages))
        return redirect("upload_page")
    if User.objects.filter(username=username).exists():
        messages.error(request, f"Username '{username}' already exists.")
        return redirect("upload_page")
    _, emp_grp = ensure_roles_exist()
    emp = User.objects.create_user(username=username, password=password)
    emp.groups.add(emp_grp)
    messages.success(request, f"Employee account '{username}' created.")
    return redirect("upload_page")


@master_admin_required
@require_POST
def toggle_employee_view(request: HttpRequest, user_id: int) -> HttpResponse:
    emp = get_object_or_404(User, id=user_id, groups__name=ROLE_EMPLOYEE)
    emp.is_active = not emp.is_active
    emp.save(update_fields=["is_active"])
    state = "activated" if emp.is_active else "disabled"
    messages.success(request, f"Employee '{emp.username}' {state}.")
    return redirect("upload_page")


def _annotate_pdfs_cp_status(
    pdfs: list[UploadedPdf], batch: UploadBatch, is_return: bool = False
) -> tuple[list[UploadedPdf], int, int, int]:
    """Attach CP completion flags to PDFs and return (ordered_pdfs, pending_or_check_count, check_count, done_count)."""
    if not batch.id or not pdfs:
        for p in pdfs:
            p.total_cp_lines = 0
            p.pending_cp_lines = 0
            p.prefilled_cp_lines = 0
            p.cp_done = False
            p.cp_needs_check = False
        return pdfs, len(pdfs), 0, 0

    emp_lines = BillLine.objects.filter(
        bill__batch=batch,
        bill__is_active=True,
        bill__is_return=is_return,
    ).values("bill__uploaded_pdf_id", "cost_price_per_unit", "is_prefilled_cost")
    pdf_line_stats: dict[int, list[int]] = {}
    for row in emp_lines:
        pid = row["bill__uploaded_pdf_id"]
        st = pdf_line_stats.setdefault(pid, [0, 0, 0])
        st[0] += 1
        if row["cost_price_per_unit"] is None:
            st[1] += 1
        elif row["is_prefilled_cost"]:
            st[2] += 1

    pending_pdfs = []
    done_pdfs = []
    check_count = 0
    for pdf_rec in pdfs:
        tot, pend, prefilled = pdf_line_stats.get(pdf_rec.id, [0, 0, 0])
        pdf_rec.total_cp_lines = tot
        pdf_rec.pending_cp_lines = pend
        pdf_rec.prefilled_cp_lines = prefilled
        pdf_rec.cp_done = tot > 0 and pend == 0 and prefilled == 0
        pdf_rec.cp_needs_check = tot > 0 and pend == 0 and prefilled > 0
        if pdf_rec.cp_needs_check:
            check_count += 1
        if pdf_rec.cp_done:
            done_pdfs.append(pdf_rec)
        else:
            pending_pdfs.append(pdf_rec)
    return pending_pdfs + done_pdfs, len(pending_pdfs), check_count, len(done_pdfs)


@login_required
def upload_page(request: HttpRequest) -> HttpResponse:
    batch = _display_batch_or_placeholder(request)
    pdfs = (
        list(batch.pdfs.filter(is_return=False).select_related("uploaded_by").order_by("-id"))
        if batch.id
        else []
    )
    admin_stats = None
    admin_pdf_rows = []
    employee_pending_count = 0
    employee_check_count = 0
    employee_done_count = 0

    if not is_master_admin(request.user):
        pdfs, employee_pending_count, employee_check_count, employee_done_count = _annotate_pdfs_cp_status(
            pdfs, batch, is_return=False
        )

    if is_master_admin(request.user):
        active_bills = (
            list(
                batch.bills.filter(is_active=True, is_return=False)
                .select_related("uploaded_pdf")
                .prefetch_related("lines")
                .order_by("bill_date", "bill_number", "id")
            )
            if batch.id
            else []
        )
        total_sp = Decimal("0.00")
        total_cp = Decimal("0.00")
        net_profit = Decimal("0.00")
        finalized_count = 0
        not_verified_count = 0
        pending_cp_lines = 0
        pdf_bucket: dict[int, dict] = {}

        for pdf_rec in pdfs:
            pdf_bucket[pdf_rec.id] = {
                "pdf": pdf_rec,
                "bill_count": 0,
                "not_verified_count": 0,
                "pending_cp_lines": 0,
                "total_sp": Decimal("0.00"),
                "total_cp": Decimal("0.00"),
            }

        for b in active_bills:
            bp = compute_bill_profit(b)
            total_sp += bp.goods_sales
            bill_cp = Decimal("0.00")
            bill_pending_lines = 0
            for ln in b.lines.all():
                lp = bp.line_map.get(ln.id)
                if lp and lp.line_cost is not None:
                    bill_cp += lp.line_cost
                else:
                    bill_pending_lines += 1
            total_cp += bill_cp
            pending_cp_lines += bill_pending_lines

            is_unverified = (b.status != "Verified") or b.is_duplicate_conflict
            if is_unverified:
                not_verified_count += 1
            if not bp.is_excluded_from_totals and bp.net_profit is not None:
                net_profit += bp.net_profit
                finalized_count += 1

            if b.uploaded_pdf_id in pdf_bucket:
                row = pdf_bucket[b.uploaded_pdf_id]
                row["bill_count"] += 1
                row["total_sp"] += bp.goods_sales
                row["total_cp"] += bill_cp
                row["pending_cp_lines"] += bill_pending_lines
                if is_unverified:
                    row["not_verified_count"] += 1

        admin_pdf_rows = [
            {
                **r,
                "total_sp": quantize_money(r["total_sp"]),
                "total_cp": quantize_money(r["total_cp"]),
            }
            for r in pdf_bucket.values()
        ]
        admin_stats = {
            "total_bills": len(active_bills),
            "finalized_count": finalized_count,
            "not_verified_count": not_verified_count,
            "pending_cp_lines": pending_cp_lines,
            "total_sp": quantize_money(total_sp),
            "total_cp": quantize_money(total_cp),
            "net_profit": quantize_money(net_profit),
        }

    return render(
        request,
        "bills/upload.html",
        {
            "active_tab": "upload",
            "batch": batch,
            "pdfs": pdfs,
            "employee_pending_count": employee_pending_count,
            "employee_check_count": employee_check_count,
            "employee_done_count": employee_done_count,
            "admin_stats": admin_stats,
            "admin_pdf_rows": admin_pdf_rows,
            "today_str": timezone.localdate().strftime("%d %b %Y"),
            "max_mb": settings.MAX_PDF_SIZE_MB,
        },
    )


def _handle_pdf_upload(request: HttpRequest, is_return: bool = False) -> JsonResponse:
    batch = _resolve_active_batch(request, create_if_missing=True)
    uploaded_file = request.FILES.get("file")
    if uploaded_file is None:
        return JsonResponse({"ok": False, "error": "No PDF file was received."}, status=400)

    safe_name = (uploaded_file.name or "upload.pdf").replace("\x00", "").replace("\\", "/").split("/")[-1][:180]
    max_bytes = settings.MAX_PDF_SIZE_MB * 1024 * 1024
    if uploaded_file.size is not None and uploaded_file.size > max_bytes:
        return JsonResponse(
            {"ok": False, "filename": safe_name, "error": f"File exceeds the {settings.MAX_PDF_SIZE_MB} MB size limit."},
            status=400,
        )

    try:
        file_bytes = uploaded_file.read(max_bytes + 1)
        pdf_rec, summary = ingest_pdf_bytes(
            batch, safe_name, file_bytes, uploaded_by=request.user, is_return=is_return
        )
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
        return JsonResponse({"ok": False, "filename": safe_name, "error": str(exc)}, status=400)


@login_required
@require_POST
def upload_single_pdf(request: HttpRequest) -> JsonResponse:
    return _handle_pdf_upload(request, is_return=False)


@login_required
@require_POST
def upload_return_pdf(request: HttpRequest) -> JsonResponse:
    return _handle_pdf_upload(request, is_return=True)


@login_required
def returns_page(request: HttpRequest) -> HttpResponse:
    batch = _display_batch_or_placeholder(request)
    return_pdfs = (
        list(batch.pdfs.filter(is_return=True).select_related("uploaded_by").order_by("-id"))
        if batch.id
        else []
    )
    return_check_count = 0
    if not is_master_admin(request.user):
        return_pdfs, _, return_check_count, _ = _annotate_pdfs_cp_status(return_pdfs, batch, is_return=True)
    return_bills = list(
        Bill.objects.filter(is_return=True, is_active=True)
        .select_related("uploaded_pdf", "batch", "uploaded_pdf__uploaded_by")
        .prefetch_related("lines")
        .order_by("-batch__upload_date", "-id")
    )
    master = is_master_admin(request.user)
    return_rows = []
    total_return_sales = Decimal("0.00")
    total_return_cost = Decimal("0.00")
    total_return_profit = Decimal("0.00")

    for b in return_bills:
        bp = compute_bill_profit(b)
        return_rows.append({"bill": b, "profit": bp})
        if master and not bp.is_excluded_from_totals:
            total_return_sales += bp.goods_sales
            total_return_cost += bp.total_cost or Decimal("0.00")
            total_return_profit += bp.net_profit or Decimal("0.00")

    return render(
        request,
        "bills/returns.html",
        {
            "active_tab": "returns",
            "batch": batch,
            "return_pdfs": return_pdfs,
            "return_check_count": return_check_count,
            "return_rows": return_rows,
            "total_return_sales": quantize_money(total_return_sales),
            "total_return_cost": quantize_money(total_return_cost),
            "total_return_profit": quantize_money(total_return_profit),
            "today_str": timezone.localdate().strftime("%d %b %Y"),
            "max_mb": settings.MAX_PDF_SIZE_MB,
        },
    )


@login_required
def customers_page(request: HttpRequest) -> HttpResponse:
    q = request.GET.get("q", "").strip()
    bills_qs = (
        Bill.objects.filter(is_active=True)
        .select_related("batch", "uploaded_pdf")
        .order_by("-bill_date", "-id")
    )
    if q:
        bills_qs = bills_qs.filter(customer_name__icontains=q)

    cust_map: dict[str, dict] = {}
    for b in bills_qs:
        display_name = " ".join((b.customer_name or "").split()) or "Walk-in / Unknown"
        norm_key = display_name.lower()
        entry = cust_map.setdefault(
            norm_key,
            {
                "name": display_name,
                "mobile": b.customer_mobile or "",
                "address": b.customer_address or "",
                "sale_count": 0,
                "return_count": 0,
                "total_count": 0,
                "latest_date": b.bill_date or (b.batch.upload_date if b.batch else None),
                "bills": [],
            },
        )
        if b.customer_mobile and not entry["mobile"]:
            entry["mobile"] = b.customer_mobile
        if b.customer_address and not entry["address"]:
            entry["address"] = b.customer_address
        if b.is_return:
            entry["return_count"] += 1
        else:
            entry["sale_count"] += 1
        entry["total_count"] += 1
        b_date = b.bill_date or (b.batch.upload_date if b.batch else None)
        if b_date and (entry["latest_date"] is None or b_date > entry["latest_date"]):
            entry["latest_date"] = b_date
        entry["bills"].append(b)

    customers_list = sorted(
        cust_map.values(),
        key=lambda c: (-c["total_count"], c["name"].lower()),
    )
    return render(
        request,
        "bills/customers.html",
        {
            "active_tab": "customers",
            "customers": customers_list,
            "q": q,
            "total_customers": len(customers_list),
            "today_str": timezone.localdate().strftime("%d %b %Y"),
        },
    )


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
    if not is_master_admin(request.user):
        if pdf_rec.uploaded_by_id != request.user.id or pdf_rec.bills.filter(status="Verified", owner_confirmed=True).exists():
            return HttpResponse(
                "Access Denied: You can only remove unverified PDFs that you uploaded.",
                status=403,
                content_type="text/plain; charset=utf-8",
            )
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

    if storage_path and not UploadedPdf.objects.filter(file_hash=file_hash).exists():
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


def _group_by_date(items: list, get_date) -> list[dict]:
    """Group items by date while preserving order within each date."""
    groups: dict[date | None, dict] = {}
    for item in items:
        d = get_date(item)
        if d not in groups:
            groups[d] = {
                "date": d,
                "date_label": d.strftime("%d-%m-%Y") if d else "Unknown Date",
                "items": [],
            }
        groups[d]["items"].append(item)
    return list(groups.values())


def _build_review_card(bill: Bill) -> dict:
    bp = compute_bill_profit(bill)
    entered_cp = Decimal("0.00")
    for line in bill.lines.all():
        lp = bp.line_map.get(line.id)
        if lp and lp.line_cost is not None:
            entered_cp += lp.line_cost
    return {
        "bill": bill,
        "profit": bp,
        "total_sp": bp.goods_sales,
        "total_cp": quantize_money(entered_cp),
        "cp_is_pending": bp.is_pending,
        "pending_cp_count": bp.pending_line_count,
    }


@master_admin_required
def review_page(request: HttpRequest) -> HttpResponse:
    explicit_pdf_id = request.GET.get("pdf_id", "").strip()
    if explicit_pdf_id.isdigit() and "batch_id" not in request.GET:
        target_pdf = UploadedPdf.objects.select_related("batch").filter(id=int(explicit_pdf_id)).first()
        if target_pdf and target_pdf.batch:
            batch = target_pdf.batch
            request.session["active_batch_id"] = batch.id
        else:
            batch = _display_batch_or_placeholder(request)
    else:
        batch = _display_batch_or_placeholder(request)

    batch_pdfs = list(batch.pdfs.filter(status="completed").order_by("-id")) if batch.id else []
    filter_mode = request.GET.get("filter", "").strip()
    active_tab = "unverified" if filter_mode == "unverified" else "review"

    if filter_mode == "unverified" and "pdf_id" not in request.GET:
        selected_pdf = None
    else:
        if request.GET.get("mode") == "batch" and "pdf_id" not in request.GET:
            request.session.pop("selected_pdf_id", None)
        selected_pdf = _resolve_selected_pdf(request, batch) if batch.id else None

    unverified_pdfs = []
    if filter_mode == "unverified":
        all_completed_pdfs = (
            UploadedPdf.objects.filter(status="completed")
            .select_related("batch", "uploaded_by")
            .prefetch_related("bills")
            .order_by("-batch__upload_date", "-id")
        )
        for p in all_completed_pdfs:
            p_bills = [b for b in p.bills.all() if b.is_active or b.is_duplicate_conflict]
            unv_count = sum(1 for b in p_bills if b.status != "Verified" or b.is_duplicate_conflict)
            if unv_count > 0:
                unverified_pdfs.append(
                    {
                        "pdf": p,
                        "total_bills": len(p_bills),
                        "unverified_count": unv_count,
                    }
                )

    show_unverified_pdf_list = (filter_mode == "unverified" and selected_pdf is None)

    bills_qs = (
        batch.bills.select_related("uploaded_pdf", "duplicate_of__batch")
        .prefetch_related("lines")
        .order_by("bill_date", "bill_number", "id")
        if batch.id
        else Bill.objects.none()
    )
    pdf_q = request.GET.get("pdf_q", "").strip()
    if pdf_q:
        selected_pdf = None
        bills_qs = bills_qs.filter(uploaded_pdf__original_filename__icontains=pdf_q)
    elif selected_pdf:
        bills_qs = bills_qs.filter(uploaded_pdf=selected_pdf)

    all_bills = [] if show_unverified_pdf_list else list(bills_qs)
    default_mode = "batch" if selected_pdf else "single"
    mode = request.GET.get("mode", default_mode)
    if mode not in ("single", "batch"):
        mode = default_mode

    all_cards = [_build_review_card(b) for b in all_bills]
    unverified_cards = [c for c in all_cards if c["bill"].status != "Verified" or c["bill"].is_duplicate_conflict]
    verified_cards = [c for c in all_cards if c["bill"].status == "Verified" and not c["bill"].is_duplicate_conflict]

    review_total_sp = quantize_money(sum((c["total_sp"] for c in all_cards), Decimal("0.00")))
    review_total_cp = quantize_money(sum((c["total_cp"] for c in all_cards), Decimal("0.00")))
    review_pending_cp_count = sum(c["pending_cp_count"] for c in all_cards)
    review_total_net_profit = quantize_money(
        sum(
            (c["profit"].net_profit for c in all_cards if not c["profit"].is_pending and c["profit"].net_profit is not None),
            Decimal("0.00"),
        )
    )
    review_finalized_sp = quantize_money(
        sum((c["total_sp"] for c in all_cards if not c["profit"].is_pending), Decimal("0.00"))
    )
    review_profit_margin = (
        quantize_money((review_total_net_profit / review_finalized_sp) * Decimal("100"))
        if review_finalized_sp > Decimal("0.00")
        else Decimal("0.00")
    )

    bills = all_bills
    cards = all_cards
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
                if b.status == "Needs Review" or b.is_duplicate_conflict:
                    current_index = idx
                    break
        selected_bill = all_bills[current_index]
        bills = [selected_bill]
        cards = [all_cards[current_index]]
        if current_index > 0:
            prev_bill_id = all_bills[current_index - 1].id
        if current_index + 1 < len(all_bills):
            next_bill_id = all_bills[current_index + 1].id

    return render(
        request,
        "bills/review.html",
        {
            "active_tab": active_tab,
            "filter_mode": filter_mode,
            "show_unverified_pdf_list": show_unverified_pdf_list,
            "unverified_pdfs": unverified_pdfs,
            "batch": batch,
            "batch_pdfs": batch_pdfs,
            "selected_pdf": selected_pdf,
            "pdf_q": pdf_q,
            "bills": bills,
            "cards": cards,
            "all_bills": all_bills,
            "unverified_cards": unverified_cards,
            "verified_cards": verified_cards,
            "review_total_sp": review_total_sp,
            "review_total_cp": review_total_cp,
            "review_pending_cp_count": review_pending_cp_count,
            "review_total_net_profit": review_total_net_profit,
            "review_profit_margin": review_profit_margin,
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
    if not getattr(settings, "STORE_UPLOADED_PDFS", False) or not bill.uploaded_pdf.storage_path:
        return HttpResponse(
            "PDF file preview is disabled (text-only storage mode).",
            status=404,
            content_type="text/plain; charset=utf-8",
        )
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
    filter_mode = request.POST.get("review_filter", "").strip()
    pdf_q = f"&pdf_id={pdf_id}" if pdf_id else ""
    filter_q = f"&filter={filter_mode}" if filter_mode else ""

    if filter_mode == "unverified" and pdf_id:
        remaining_unverified = bill.uploaded_pdf.bills.filter(is_active=True).exclude(
            status="Verified", is_duplicate_conflict=False
        ).exists()
        if not remaining_unverified:
            messages.success(request, f"All bills in '{bill.uploaded_pdf.original_filename}' are now Verified!")
            return redirect("/review/?filter=unverified")

    if mode == "batch":
        return redirect(f"/review/?mode=batch{pdf_q}{filter_q}")
    return redirect(f"/review/?mode=single&bill_id={bill.id}{pdf_q}{filter_q}")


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


@employee_required
def cost_entry_page(request: HttpRequest) -> HttpResponse:
    batch = _display_batch_or_placeholder(request)
    batch_pdfs = list(batch.pdfs.filter(status="completed").order_by("-id")) if batch.id else []
    selected_pdf = _resolve_selected_pdf(request, batch) if batch.id else None

    bills_qs = (
        batch.bills.all()
        .select_related("duplicate_of__batch")
        .prefetch_related("lines__product")
        .order_by("bill_date", "bill_number", "id")
        if batch.id
        else Bill.objects.none()
    )
    pdf_q = request.GET.get("pdf_q", "").strip()
    if pdf_q:
        bills = list(bills_qs.filter(uploaded_pdf__original_filename__icontains=pdf_q))
    elif selected_pdf:
        filtered_bills = list(bills_qs.filter(uploaded_pdf=selected_pdf))
        bills = filtered_bills if filtered_bills else list(bills_qs)
    else:
        bills = list(bills_qs)
    all_products = list(Product.objects.only("id", "canonical_name", "category", "brand", "thickness", "size"))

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
    prefilled_lines_count = sum(
        1 for b in bills for ln in b.lines.all() if ln.cost_price_per_unit is not None and ln.is_prefilled_cost
    )

    return render(
        request,
        "bills/cost_entry.html",
        {
            "active_tab": "cost",
            "batch": batch,
            "batch_pdfs": batch_pdfs,
            "selected_pdf": selected_pdf,
            "pdf_q": pdf_q,
            "bill_cards": bill_cards,
            "total_lines_count": total_lines_count,
            "entered_lines_count": entered_lines_count,
            "prefilled_lines_count": prefilled_lines_count,
            "progress_pct": progress_pct,
            "all_costs_entered": all_costs_entered,
            "today_str": batch.upload_date.strftime("%d %b %Y"),
        },
    )


@employee_required
@require_POST
def confirm_pdf_cp(request: HttpRequest, pdf_id: int) -> HttpResponse:
    pdf_rec = get_object_or_404(UploadedPdf, id=pdf_id)
    pending = BillLine.objects.filter(
        bill__uploaded_pdf=pdf_rec,
        bill__is_active=True,
        cost_price_per_unit__isnull=True,
    ).count()
    if pending > 0:
        messages.error(request, f"{pending} item(s) still need a Cost Price before marking Done.")
        return redirect(f"/cost/?pdf_id={pdf_rec.id}")

    BillLine.objects.filter(
        bill__uploaded_pdf=pdf_rec,
        bill__is_active=True,
    ).update(is_prefilled_cost=False)
    messages.success(request, f"Cost prices confirmed as Done for '{pdf_rec.original_filename}'.")
    return redirect("returns_page" if pdf_rec.is_return else "upload_page")


@employee_required
@require_POST
def confirm_batch_cp(request: HttpRequest, batch_id: int) -> HttpResponse:
    batch = get_object_or_404(UploadBatch, id=batch_id)
    is_return = request.POST.get("is_return") == "1"
    pdfs = list(batch.pdfs.filter(status="completed", is_return=is_return))
    confirmed_count = 0
    for pdf_rec in pdfs:
        has_lines = BillLine.objects.filter(bill__uploaded_pdf=pdf_rec, bill__is_active=True).exists()
        pending = BillLine.objects.filter(
            bill__uploaded_pdf=pdf_rec, bill__is_active=True, cost_price_per_unit__isnull=True
        ).count()
        if has_lines and pending == 0:
            updated = BillLine.objects.filter(
                bill__uploaded_pdf=pdf_rec, bill__is_active=True, is_prefilled_cost=True
            ).update(is_prefilled_cost=False)
            if updated > 0:
                confirmed_count += 1
    if confirmed_count:
        messages.success(request, f"Confirmed prefilled Cost Prices as Done for {confirmed_count} PDF(s).")
    else:
        messages.info(request, "No ready prefilled PDFs to confirm.")
    return redirect("returns_page" if is_return else "upload_page")


@master_admin_required
@require_POST
def verify_all_bills(request: HttpRequest) -> HttpResponse:
    batch_id = request.POST.get("batch_id")
    pdf_id = request.POST.get("pdf_id")
    qs = Bill.objects.filter(is_active=True, is_duplicate_conflict=False).exclude(status="Verified")
    if pdf_id:
        qs = qs.filter(uploaded_pdf_id=pdf_id)
    elif batch_id:
        qs = qs.filter(batch_id=batch_id)
    else:
        return redirect("review_page")

    verified_count = 0
    with transaction.atomic():
        for bill in qs.prefetch_related("lines"):
            bill.owner_confirmed = True
            bill.status = "Verified"
            bill.review_reasons = []
            bill.save(update_fields=["owner_confirmed", "status", "review_reasons"])
            bill.lines.filter(needs_review=True).update(needs_review=False, review_reason="")
            verified_count += 1

    if verified_count:
        messages.success(request, f"Verified {verified_count} bill(s) in bulk.")
    else:
        messages.info(request, "All non-conflict bills are already verified.")
    if pdf_id:
        return redirect(f"/review/?mode=batch&pdf_id={pdf_id}")
    return redirect("review_page")


@employee_required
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


@employee_required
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


@employee_required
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
    date_map: dict[date | None, dict] = {}
    bill_rows = []
    all_items = []
    excluded_links = []
    total_items_sold = 0

    sale_bills = [b for b in bills if not b.is_return]
    return_bills = [b for b in bills if b.is_return]

    for bill in sale_bills:
        bp = compute_bill_profit(bill)
        bill_rows.append({"bill": bill, "profit": bp})
        bill_lines = list(bill.lines.all())
        for line in bill_lines:
            if category_filter and category_filter.lower() not in (line.category or "Unknown").lower():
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

        d_key = bill.batch.upload_date
        d_entry = date_map.setdefault(
            d_key,
            {
                "date": d_key,
                "date_label": d_key.strftime("%d-%m-%Y") if d_key else "Unknown Date",
                "bill_count": 0,
                "item_count": 0,
                "sales": Decimal("0.00"),
                "cost": Decimal("0.00"),
                "profit": Decimal("0.00"),
                "has_excluded": False,
            },
        )
        d_entry["bill_count"] += 1
        d_entry["item_count"] += len(bill_lines)
        if bp.is_excluded_from_totals:
            d_entry["has_excluded"] = True
        else:
            d_entry["sales"] += bp.goods_sales
            d_entry["cost"] += bp.total_cost or Decimal("0.00")
            d_entry["profit"] += bp.net_profit or Decimal("0.00")

        if bp.is_excluded_from_totals:
            excluded_count += 1
            if bill.status != "Verified" or bill.is_duplicate_conflict:
                excluded_links.append(
                    {
                        "label": f"Fix Review: EST #{bill.bill_number}",
                        "url": f"/review/?mode=single&batch_id={bill.batch_id}&pdf_id={bill.uploaded_pdf_id}&bill_id={bill.id}",
                    }
                )
            elif bp.is_pending:
                excluded_links.append(
                    {
                        "label": f"Pending Employee CP: EST #{bill.bill_number}",
                        "url": "",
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
                    if category_filter.lower() in (line.category or "Unknown").lower():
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
                if category_filter and category_filter.lower() not in cat.lower():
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
    date_summaries = sorted(
        date_map.values(),
        key=lambda x: (x["date"] is None, x["date"] or date.min),
        reverse=True,
    )
    bill_date_groups = _group_by_date(bill_rows, lambda r: r["bill"].batch.upload_date)
    all_final = len(sale_bills) > 0 and excluded_count == 0
    verified_bills_count = sum(1 for b in sale_bills if b.status == "Verified" and not b.is_duplicate_conflict)
    costed_items_count = sum(1 for it in all_items if not it["profit"].is_pending)
    overall_margin = (
        quantize_money((total_net_profit / total_goods_sales) * Decimal("100"))
        if total_goods_sales > Decimal("0.00")
        else Decimal("0.00")
    )

    # Returns summary (shown in its own box at the bottom of Day / Weekly / Monthly reports)
    return_rows = []
    return_sales = Decimal("0.00")
    return_cost = Decimal("0.00")
    return_profit_deduction = Decimal("0.00")
    return_included_count = 0
    return_excluded_count = 0
    for rb in return_bills:
        rbp = compute_bill_profit(rb)
        return_rows.append({"bill": rb, "profit": rbp})
        if rbp.is_excluded_from_totals:
            return_excluded_count += 1
        else:
            return_included_count += 1
            return_sales += rbp.goods_sales
            return_cost += rbp.total_cost or Decimal("0.00")
            return_profit_deduction += rbp.net_profit or Decimal("0.00")

    return_sales = quantize_money(return_sales)
    return_cost = quantize_money(return_cost)
    return_profit_deduction = quantize_money(return_profit_deduction)
    net_profit_after_returns = quantize_money(total_net_profit - return_profit_deduction)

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
        "bills": sale_bills,
        "bill_rows": bill_rows,
        "all_items": all_items,
        "total_items_sold": total_items_sold,
        "verified_bills_count": verified_bills_count,
        "total_bills_count": len(sale_bills),
        "costed_items_count": costed_items_count,
        "pdf_summaries": pdf_summaries,
        "date_summaries": date_summaries,
        "bill_date_groups": bill_date_groups,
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
        "return_rows": return_rows,
        "return_bills_count": len(return_bills),
        "return_included_count": return_included_count,
        "return_excluded_count": return_excluded_count,
        "return_sales": return_sales,
        "return_cost": return_cost,
        "return_profit_deduction": return_profit_deduction,
        "net_profit_after_returns": net_profit_after_returns,
    }


def _build_report_context(request: HttpRequest) -> dict:
    """Build context for Step 4: PDF Profit Statement (focused on the selected PDF or current batch)."""
    batch = _display_batch_or_placeholder(request)
    batch_pdfs = list(batch.pdfs.filter(status="completed").order_by("-id")) if batch.id else []
    selected_pdf = _resolve_selected_pdf(request, batch) if batch.id else None
    bills_qs = batch.bills.filter(is_active=True) if batch.id else Bill.objects.none()
    title_label = batch.label
    pdf_q = request.GET.get("pdf_q", "").strip()
    if pdf_q:
        selected_pdf = None
        bills_qs = bills_qs.filter(uploaded_pdf__original_filename__icontains=pdf_q)
    elif selected_pdf:
        bills_qs = bills_qs.filter(uploaded_pdf=selected_pdf)
        title_label = selected_pdf.original_filename

    customer_query = request.GET.get("customer", "").strip()
    category_filter = request.GET.get("category", "").strip()
    pdf_q = request.GET.get("pdf_q", "").strip()
    if pdf_q:
        bills_qs = bills_qs.filter(uploaded_pdf__original_filename__icontains=pdf_q)
    if customer_query:
        bills_qs = bills_qs.filter(customer_name__icontains=customer_query)
    if category_filter:
        bills_qs = bills_qs.filter(lines__category__icontains=category_filter).distinct()

    bills = list(bills_qs.select_related("uploaded_pdf", "batch").prefetch_related("lines").order_by("bill_date", "bill_number", "id"))
    summary = _summarize_bills(bills, category_filter=category_filter, title_label=title_label)
    summary.update({"batch": batch, "batch_pdfs": batch_pdfs, "category_filter": category_filter, "pdf_q": pdf_q})
    return summary


def _build_reports_hub_context(request: HttpRequest) -> dict:
    """Build context for the dedicated top-level Reports section (Day, Weekly, Monthly, Search)."""
    period = request.GET.get("period", "day").strip()
    if period not in ("day", "week", "month", "search"):
        period = "day"

    today = timezone.localdate()
    day_str = request.GET.get("date", "").strip()
    month_str = request.GET.get("month", "").strip()
    customer_query = request.GET.get("customer", "").strip()
    category_filter = request.GET.get("category", "").strip()
    pdf_q = request.GET.get("pdf_q", "").strip()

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
    elif period == "week":
        if day_str:
            try:
                anchor = datetime.strptime(day_str, "%Y-%m-%d").date()
            except ValueError:
                anchor = today
        else:
            anchor = today
        day_str = anchor.isoformat()
        week_start = anchor - timedelta(days=anchor.weekday())
        week_end = week_start + timedelta(days=6)
        bills_qs = bills_qs.filter(batch__upload_date__range=(week_start, week_end))
        title_label = f"Weekly Report — {week_start.strftime('%d %b')} to {week_end.strftime('%d %b %Y')}"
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
        bills_qs = bills_qs.filter(batch__upload_date__year=yr, batch__upload_date__month=mo)
        title_label = f"Monthly Report — {datetime(yr, mo, 1).strftime('%B %Y')}"
    else:
        title_label = "All Bills — Search"

    if pdf_q:
        bills_qs = bills_qs.filter(uploaded_pdf__original_filename__icontains=pdf_q)
    if customer_query:
        bills_qs = bills_qs.filter(customer_name__icontains=customer_query)
    if category_filter:
        bills_qs = bills_qs.filter(lines__category__icontains=category_filter).distinct()

    bills = list(bills_qs.select_related("uploaded_pdf__uploaded_by", "batch").prefetch_related("lines").order_by("bill_date", "bill_number", "id"))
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
            "pdf_q": pdf_q,
            "all_categories": CATEGORIES,
            "all_customer_names": all_customer_names,
        }
    )
    return summary


def _record_generated_report(request: HttpRequest, report_type: str, ctx: dict) -> None:
    """Persist a text/JSON summary of a generated report in PostgreSQL (no files written to disk)."""
    summary = ctx.get("summary") or {}
    GeneratedReport.objects.create(
        report_type=report_type,
        title=ctx.get("title_label") or report_type,
        period_label=str(ctx.get("period") or ""),
        bill_count=len(ctx.get("bills") or []),
        total_revenue=summary.get("total_sp") or Decimal("0.00"),
        total_cost=summary.get("total_cp") or Decimal("0.00"),
        net_profit=summary.get("net_profit") or Decimal("0.00"),
        margin_pct=summary.get("margin_pct") or Decimal("0.00"),
        summary_text=f"{ctx.get('title_label', report_type)} | Bills: {len(ctx.get('bills') or [])} | Net Profit: {summary.get('net_profit', '0.00')}",
        report_data={
            "bill_numbers": [b.bill_number for b in (ctx.get("bills") or [])],
            "total_sp": str(summary.get("total_sp", "0.00")),
            "total_cp": str(summary.get("total_cp", "0.00")),
            "net_profit": str(summary.get("net_profit", "0.00")),
            "margin_pct": str(summary.get("margin_pct", "0.00")),
        },
        generated_by=request.user if request.user.is_authenticated else None,
    )


@master_admin_required
def reports_hub_page(request: HttpRequest) -> HttpResponse:
    ctx = _build_reports_hub_context(request)
    ctx["active_tab"] = "reports"
    ctx["today_str"] = timezone.localdate().strftime("%d %b %Y")
    return render(request, "bills/reports_hub.html", ctx)


@master_admin_required
def reports_hub_export_pdf(request: HttpRequest) -> HttpResponse:
    ctx = _build_reports_hub_context(request)
    _record_generated_report(request, f"reports_hub_{ctx.get('period', 'day')}", ctx)
    setting = ShowroomSetting.objects.first()
    showroom_name = setting.showroom_name if setting else "Plywood Center"
    all_report_bills = ctx["bills"] + [r["bill"] for r in ctx.get("return_rows", [])]
    pdf_bytes = generate_pdf_report(
        all_report_bills,
        ctx["title_label"],
        showroom_name=showroom_name,
        period=ctx["period"],
        person_info=ctx.get("person_info"),
    )
    if ctx["period"] == "day" and ctx.get("day_str"):
        filename = f"plywood-centre-{ctx['day_str']}-report.pdf"
    else:
        filename = f"plywood-centre-{ctx['period']}-report.pdf"
    response = HttpResponse(pdf_bytes, content_type="application/pdf")
    response["Content-Disposition"] = f'attachment; filename="{filename}"'
    return response


@master_admin_required
def report_page(request: HttpRequest) -> HttpResponse:
    ctx = _build_report_context(request)
    ctx["active_tab"] = "report"
    ctx["today_str"] = ctx["batch"].upload_date.strftime("%d %b %Y")
    return render(request, "bills/report.html", ctx)


@master_admin_required
def export_pdf(request: HttpRequest) -> HttpResponse:
    ctx = _build_report_context(request)
    _record_generated_report(request, "batch_profit_pdf", ctx)
    setting = ShowroomSetting.objects.first()
    showroom_name = setting.showroom_name if setting else "Plywood Center"
    all_report_bills = ctx["bills"] + [r["bill"] for r in ctx.get("return_rows", [])]
    pdf_bytes = generate_pdf_report(
        all_report_bills,
        ctx["title_label"],
        showroom_name=showroom_name,
        period="day",
        person_info=ctx.get("person_info"),
    )
    filename = f"profit-report-{ctx['batch'].upload_date.isoformat()}.pdf"
    response = HttpResponse(pdf_bytes, content_type="application/pdf")
    response["Content-Disposition"] = f'attachment; filename="{filename}"'
    return response


@master_admin_required
def print_bill(request: HttpRequest, bill_id: int) -> HttpResponse:
    bill = get_object_or_404(Bill.objects.prefetch_related("lines"), id=bill_id)
    bp = compute_bill_profit(bill)
    return render(request, "bills/print_bill.html", {"bill": bill, "profit": bp})


@master_admin_required
def history_page(request: HttpRequest) -> HttpResponse:
    batches = list(
        UploadBatch.objects.filter(Q(pdfs__isnull=False) | Q(bills__isnull=False))
        .distinct()
        .prefetch_related("bills", "pdfs")
        .order_by("-upload_date", "-id")
    )
    date_groups = _group_by_date(batches, lambda b: b.upload_date)
    return render(
        request,
        "bills/history.html",
        {
            "active_tab": "history",
            "batches": batches,
            "date_groups": date_groups,
            "today_str": timezone.localdate().strftime("%d %b %Y"),
        },
    )


@login_required
def products_page(request: HttpRequest) -> HttpResponse:
    # Ensure any previously-uploaded non-truncated bill lines are also registered as unique Products
    unlinked = list(BillLine.objects.filter(product__isnull=True, is_truncated=False))
    if unlinked:
        with transaction.atomic():
            for ln in unlinked:
                prod, _ = Product.objects.get_or_create(
                    canonical_name=ln.raw_description,
                    defaults={
                        "category": ln.category,
                        "brand": ln.brand,
                        "thickness": ln.thickness,
                        "size": ln.size,
                        "unit": ln.unit,
                        "last_cost_price": ln.cost_price_per_unit,
                    },
                )
                ln.product = prod
                ln.save(update_fields=["product"])

    q = request.GET.get("q", "").strip()
    cp_filter = request.GET.get("cp", "").strip()
    products_qs = (
        Product.objects.prefetch_related("aliases")
        .annotate(
            is_missing_cp=Case(
                When(last_cost_price__isnull=True, then=Value(0)),
                default=Value(1),
                output_field=IntegerField(),
            )
        )
        .order_by("is_missing_cp", "canonical_name")
    )
    if cp_filter == "pending":
        products_qs = products_qs.filter(last_cost_price__isnull=True)
    if q:
        products_qs = products_qs.filter(
            Q(canonical_name__icontains=q)
            | Q(category__icontains=q)
            | Q(brand__icontains=q)
            | Q(thickness__icontains=q)
            | Q(aliases__alias_name__icontains=q)
        ).distinct()
    pending_cp_count = Product.objects.filter(last_cost_price__isnull=True).count()
    return render(
        request,
        "bills/products.html",
        {
            "active_tab": "products",
            "products": products_qs,
            "categories": CATEGORIES,
            "query": q,
            "cp_filter": cp_filter,
            "pending_cp_count": pending_cp_count,
            "today_str": timezone.localdate().strftime("%d %b %Y"),
        },
    )


@login_required
@require_POST
def update_product(request: HttpRequest, product_id: int) -> HttpResponse:
    product = get_object_or_404(Product, id=product_id)
    submitted_cat = request.POST.get("category", product.category).strip()
    if submitted_cat in CATEGORIES:
        product.category = submitted_cat
    product.brand = request.POST.get("brand", product.brand).strip() or "Unknown"
    product.thickness = request.POST.get("thickness", product.thickness).strip() or "Unknown"
    product.size = request.POST.get("size", product.size).strip() or "Unknown"

    raw_cp = request.POST.get("cost_price", "").strip()
    cp_updated = False
    if raw_cp == "":
        if product.last_cost_price is not None:
            product.last_cost_price = None
    else:
        try:
            cp_val = quantize_money(Decimal(raw_cp.replace(",", "")))
            if cp_val < Decimal("0.00"):
                messages.error(request, "Cost price cannot be negative.")
                return redirect("products_page")
            if product.last_cost_price != cp_val:
                product.last_cost_price = cp_val
                cp_updated = True
        except (InvalidOperation, ValueError):
            messages.error(request, "Please enter a valid number for Cost Price.")
            return redirect("products_page")

    product.save()
    # Propagate updated tags to bill lines for this product
    BillLine.objects.filter(product=product).update(
        category=product.category,
        brand=product.brand,
        thickness=product.thickness,
        size=product.size,
    )
    # Auto-fill ONLY pending (unfilled) lines; NEVER overwrite already-entered historical bill costs
    if product.last_cost_price is not None:
        BillLine.objects.filter(
            Q(product=product) | Q(product__isnull=True, is_truncated=False, raw_description__iexact=product.canonical_name),
            cost_price_per_unit__isnull=True,
        ).update(
            product=product,
            cost_price_per_unit=product.last_cost_price,
            is_prefilled_cost=True,
        )
    messages.success(request, f"Updated product details for {product.canonical_name}.")
    return redirect("products_page")


@master_admin_required
def download_backup(request: HttpRequest) -> HttpResponse:
    setting = ShowroomSetting.objects.first()
    showroom_name = setting.showroom_name if setting else "Plywood Centre"

    all_bills = list(
        Bill.objects.filter(is_active=True)
        .select_related("batch", "uploaded_pdf")
        .prefetch_related("lines")
        .order_by("batch__upload_date", "bill_date", "bill_number", "id")
    )

    bills_by_day: dict[date, list[Bill]] = {}
    for b in all_bills:
        day_key = b.batch.upload_date if b.batch else (b.bill_date or timezone.localdate())
        bills_by_day.setdefault(day_key, []).append(b)

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        # 1. Master Excel workbook covering all bills across all dates
        master_xlsx = generate_excel_report(
            all_bills,
            f"Full Showroom Backup ({timezone.localdate().strftime('%d %b %Y')})",
            showroom_name=showroom_name,
        )
        zf.writestr("All_Bills_Master_Report.xlsx", master_xlsx)

        # 2. Per-date PDF & Excel reports
        for day_key, day_bills in sorted(bills_by_day.items(), reverse=True):
            day_iso = day_key.isoformat()
            day_label = f"Day Report — {day_key.strftime('%d %b %Y')}"
            day_pdf = generate_pdf_report(
                day_bills,
                day_label,
                showroom_name=showroom_name,
                period="day",
            )
            zf.writestr(f"Daily_Reports_PDF/{day_iso}_report.pdf", day_pdf)

            day_xlsx = generate_excel_report(
                day_bills,
                day_label,
                showroom_name=showroom_name,
            )
            zf.writestr(f"Daily_Reports_Excel/{day_iso}_report.xlsx", day_xlsx)

        # 3. Raw JSON backup for technical restore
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
                    "cgst_amount": str(b.cgst_amount),
                    "sgst_amount": str(b.sgst_amount),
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
                for b in all_bills
            ],
        }
        zf.writestr("raw_backup/database_backup.json", json.dumps(data, indent=2, default=str))

        if settings.PRIVATE_STORAGE_ROOT.exists():
            for pdf_file in settings.PRIVATE_STORAGE_ROOT.rglob("*.pdf"):
                zf.write(pdf_file, arcname=f"pdfs/{pdf_file.name}")

    response = HttpResponse(buf.getvalue(), content_type="application/zip")
    response["Content-Disposition"] = f'attachment; filename="plywood-centre-backup-{date.today().isoformat()}.zip"'
    return response
