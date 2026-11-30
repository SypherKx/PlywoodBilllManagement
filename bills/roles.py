import os
from functools import wraps
from django.conf import settings
from django.contrib.auth.models import Group, User
from django.http import HttpRequest, HttpResponse, JsonResponse

ROLE_MASTER = "Master Admin"
ROLE_EMPLOYEE = "Employee"


def ensure_roles_exist() -> tuple[Group, Group]:
    master_grp, _ = Group.objects.get_or_create(name=ROLE_MASTER)
    emp_grp, _ = Group.objects.get_or_create(name=ROLE_EMPLOYEE)
    return master_grp, emp_grp


def ensure_default_users() -> None:
    """Seed initial accounts only if no users exist and credentials are provided (or in DEBUG mode)."""
    if User.objects.exists():
        return
    admin_user_name = os.environ.get("DEFAULT_ADMIN_USERNAME", "").strip()
    admin_pass = os.environ.get("DEFAULT_ADMIN_PASSWORD", "")
    emp_user_name = os.environ.get("DEFAULT_EMPLOYEE_USERNAME", "").strip()
    emp_pass = os.environ.get("DEFAULT_EMPLOYEE_PASSWORD", "")

    if settings.DEBUG:
        admin_user_name = admin_user_name or "admin@gmail.com"
        admin_pass = admin_pass or "Admin@1234"
        emp_user_name = emp_user_name or "employee1"
        emp_pass = emp_pass or "Staff@1234"

    if not (admin_user_name and admin_pass):
        return

    master_grp, emp_grp = ensure_roles_exist()
    admin_user = User.objects.create_user(
        username=admin_user_name,
        password=admin_pass,
        is_superuser=True,
        is_staff=True,
    )
    admin_user.groups.add(master_grp)

    if emp_user_name and emp_pass:
        emp_user = User.objects.create_user(
            username=emp_user_name,
            password=emp_pass,
        )
        emp_user.groups.add(emp_grp)


def is_master_admin(user: User) -> bool:
    if not user.is_authenticated:
        return False
    if user.is_superuser:
        return True
    if user.groups.filter(name=ROLE_MASTER).exists():
        return True
    # Backwards compatibility: if user has no group at all (created before roles), treat as Master Admin
    if not user.groups.exists():
        return True
    return False


def is_employee(user: User) -> bool:
    return user.is_authenticated and not is_master_admin(user)


def master_admin_required(view_func):
    @wraps(view_func)
    def _wrapped(request: HttpRequest, *args, **kwargs):
        if not request.user.is_authenticated:
            from django.contrib.auth.views import redirect_to_login

            return redirect_to_login(request.get_full_path())
        if not is_master_admin(request.user):
            if request.headers.get("X-Requested-With") == "XMLHttpRequest" or request.accepts("application/json") and not request.accepts("text/html"):
                return JsonResponse({"ok": False, "error": "Master Admin access required."}, status=403)
            return HttpResponse(
                "Access Denied: This section is restricted to the Master Admin.",
                status=403,
                content_type="text/plain; charset=utf-8",
            )
        return view_func(request, *args, **kwargs)

    return _wrapped


def employee_required(view_func):
    @wraps(view_func)
    def _wrapped(request: HttpRequest, *args, **kwargs):
        if not request.user.is_authenticated:
            from django.contrib.auth.views import redirect_to_login

            return redirect_to_login(request.get_full_path())
        if is_master_admin(request.user):
            if request.headers.get("X-Requested-With") == "XMLHttpRequest" or request.accepts("application/json") and not request.accepts("text/html"):
                return JsonResponse({"ok": False, "error": "Master Admin cannot set cost prices."}, status=403)
            return HttpResponse(
                "Access Denied: Cost price entry is restricted to Employees. Master Admin cannot set cost prices.",
                status=403,
                content_type="text/plain; charset=utf-8",
            )
        return view_func(request, *args, **kwargs)

    return _wrapped
