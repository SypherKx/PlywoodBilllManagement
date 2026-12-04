from django.db.models import Q
from django.utils import timezone
from bills.models import Bill, BillLine, ShowroomSetting, UploadBatch
from bills.roles import is_master_admin


def showroom_context(request):
    setting = ShowroomSetting.objects.first()
    user = getattr(request, "user", None)
    master = is_master_admin(user) if user and user.is_authenticated else False
    role_label = (
        "Master Admin"
        if master
        else ("Employee" if user and user.is_authenticated else "")
    )

    flow_stats = {
        "pdf_count": 0,
        "bill_count": 0,
        "needs_review_count": 0,
        "pending_cost_count": 0,
        "entered_cost_count": 0,
        "total_lines_count": 0,
        "has_batch": False,
        "batch_id": None,
        "selected_pdf_id": None,
    }

    if user and user.is_authenticated:
        batch_id = request.session.get("active_batch_id")
        batch = None
        if batch_id:
            batch = UploadBatch.objects.filter(id=batch_id).first()
        if not batch:
            today = timezone.localdate()
            batch = UploadBatch.objects.filter(upload_date=today).order_by("-id").first()

        if batch:
            flow_stats["has_batch"] = True
            flow_stats["batch_id"] = batch.id
            flow_stats["pdf_count"] = batch.pdfs.filter(status="completed").count()
            active_bills = batch.bills.filter(is_active=True)
            flow_stats["bill_count"] = active_bills.count()

            lines_qs = BillLine.objects.filter(bill__batch=batch, bill__is_active=True)
            flow_stats["total_lines_count"] = lines_qs.count()
            flow_stats["pending_cost_count"] = lines_qs.filter(cost_price_per_unit__isnull=True).count()
            flow_stats["entered_cost_count"] = lines_qs.filter(cost_price_per_unit__isnull=False).count()

        flow_stats["needs_review_count"] = (
            Bill.objects.filter(Q(is_active=True) | Q(is_duplicate_conflict=True))
            .filter(Q(status="Needs Review") | Q(is_duplicate_conflict=True))
            .count()
        )
        flow_stats["selected_pdf_id"] = request.session.get("selected_pdf_id")

    if setting is None:
        return {
            "showroom_name": "Plywood Center",
            "tax_basis": "unset",
            "is_master_admin": master,
            "user_role_label": role_label,
            "flow_stats": flow_stats,
        }
    return {
        "showroom_name": setting.showroom_name,
        "tax_basis": setting.tax_basis,
        "is_master_admin": master,
        "user_role_label": role_label,
        "flow_stats": flow_stats,
    }

