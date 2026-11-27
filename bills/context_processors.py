from bills.models import ShowroomSetting
from bills.roles import is_master_admin


def showroom_context(request):
    setting = ShowroomSetting.objects.first()
    master = is_master_admin(request.user) if hasattr(request, "user") else False
    role_label = "Master Admin" if master else ("Employee" if getattr(request, "user", None) and request.user.is_authenticated else "")
    if setting is None:
        return {
            "showroom_name": "Plywood Showroom",
            "tax_basis": "unset",
            "is_master_admin": master,
            "user_role_label": role_label,
        }
    return {
        "showroom_name": setting.showroom_name,
        "tax_basis": setting.tax_basis,
        "is_master_admin": master,
        "user_role_label": role_label,
    }
