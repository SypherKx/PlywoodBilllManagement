from decimal import Decimal
import pytest
from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile

from bills.models import Bill, ShowroomSetting, UploadBatch, UploadedPdf
from bills.roles import ensure_roles_exist
from tests.test_acceptance_flow import _build_synthetic_4page_sample_pdf


@pytest.mark.django_db
def test_employee_vs_master_admin_access_and_filters(client, tmp_path, settings):
    settings.PRIVATE_STORAGE_ROOT = tmp_path
    master_grp, emp_grp = ensure_roles_exist()
    ShowroomSetting.objects.create(showroom_name="Test Plywood", tax_basis="without_gst")

    master = User.objects.create_user(username="owner", password="ownerpass123", is_superuser=True)
    master.groups.add(master_grp)

    emp = User.objects.create_user(username="staff1", password="staffpass123")
    emp.groups.add(emp_grp)

    # 1. Employee logs in, uploads a PDF, and enters CP without seeing profit
    assert client.login(username="staff1", password="staffpass123")
    resp = client.get("/")
    assert resp.status_code == 200
    assert b"Employee" in resp.content
    assert b"2. Enter Cost (CP)" in resp.content

    pdf_file = SimpleUploadedFile("staff_bill.pdf", _build_synthetic_4page_sample_pdf(), content_type="application/pdf")
    up_resp = client.post("/upload-pdf/", {"file": pdf_file})
    assert up_resp.status_code == 200
    assert up_resp.json()["ok"] is True
    assert UploadedPdf.objects.filter(uploaded_by=emp).count() == 1

    cost_page_resp = client.get("/cost/")
    assert cost_page_resp.status_code == 200
    assert b"Line Profit" not in cost_page_resp.content
    assert b"Bill Net Profit" not in cost_page_resp.content

    b394 = Bill.objects.get(bill_number="394")
    ln394 = b394.lines.first()
    cp_save = client.post(f"/lines/{ln394.id}/cost/", {"cost_price": "500.00"})
    assert cp_save.status_code == 200
    cp_json = cp_save.json()
    assert cp_json["ok"] is True
    assert cp_json["profit_hidden"] is True
    assert "line_profit" not in cp_json
    assert "bill_net_profit" not in cp_json

    # 2. Employee is blocked from all Master Admin pages
    for protected_url in ["/review/", "/report/", "/reports/", "/report/export.xlsx", "/reports/export.xlsx", "/products/", "/history/", "/backup/download/", "/setup/"]:
        r = client.get(protected_url)
        assert r.status_code == 403, f"Expected 403 for {protected_url}, got {r.status_code}"

    # 3. Master Admin logs in, enters CP, and tests PDF Profit Statement + Reports Hub (Day/Monthly/Search)
    client.logout()
    assert client.login(username="owner", password="ownerpass123")
    assert client.get("/review/").status_code == 200
    assert client.get("/cost/").status_code == 200

    b415 = Bill.objects.get(bill_number="415")
    ln415 = b415.lines.first()
    ln415.cost_price_per_unit = Decimal("500.00")
    ln415.save()

    # Step 4: PDF Profit Statement
    pdf_obj = UploadedPdf.objects.filter(status="completed").first()
    stmt_resp = client.get(f"/report/?pdf_id={pdf_obj.id}")
    assert stmt_resp.status_code == 200
    assert b"PDF Profit" in stmt_resp.content

    # Reports Hub: Day, Monthly, Customer & Category Search
    assert client.get("/reports/?period=day").status_code == 200
    month_resp = client.get("/reports/?period=month&month=2026-10")
    assert month_resp.status_code == 200
    assert b"8,714.88" in month_resp.content
    assert b"715.00" in month_resp.content

    cust_resp = client.get("/reports/?period=search&customer=Test+Timber+Mart")
    assert cust_resp.status_code == 200
    assert b"Test Timber Mart" in cust_resp.content
    assert b"715.00" in cust_resp.content

    cat_resp = client.get("/reports/?period=search&category=HDHMR")
    assert cat_resp.status_code == 200
    assert b"HDHMR" in cat_resp.content
    assert b"8,714.88" in cat_resp.content

    # 4. Review Single vs Batch mode + Per-PDF filter + CGST/SGST balancing
    single_resp = client.get("/review/?mode=single")
    assert single_resp.status_code == 200
    assert b"One-by-One" in single_resp.content
    assert b"All Together" in single_resp.content

    pdf_obj = UploadedPdf.objects.filter(status="completed").first()
    pdf_rev = client.get(f"/review/?pdf_id={pdf_obj.id}")
    assert pdf_rev.status_code == 200
    assert b"394" in pdf_rev.content

    batch_resp = client.get("/review/?mode=batch")
    assert batch_resp.status_code == 200

    # Add CGST + SGST on Bill 394 and verify it balances with updated Grand Total
    save_resp = client.post(
        f"/bills/{b394.id}/save/",
        {
            "review_mode": "single",
            "bill_number": "394",
            "bill_date": "2026-10-10",
            "customer_name": "Test Timber Mart",
            "cgst_amount": "490.21",
            "sgst_amount": "490.21",
            "freight_charged": "250.00",
            "round_off": "0.20",
            "grand_total": "6677.42",
            "confirm_verified": "1",
        },
    )
    assert save_resp.status_code == 302
    b394.refresh_from_db()
    assert b394.cgst_amount == Decimal("490.21")
    assert b394.sgst_amount == Decimal("490.21")
    assert b394.status == "Verified"
    assert not any("Grand Total mismatch" in r for r in b394.review_reasons)


@pytest.mark.django_db
def test_login_role_selector_and_logout_switch(client):
    master_grp, emp_grp = ensure_roles_exist()
    ShowroomSetting.objects.create(showroom_name="Test Plywood", tax_basis="without_gst")

    master = User.objects.create_user(username="owner2", password="ownerpass123", is_superuser=True)
    master.groups.add(master_grp)

    emp = User.objects.create_user(username="staff2", password="staffpass123")
    emp.groups.add(emp_grp)

    # Login page shows both Master Admin and Employee options
    resp = client.get("/login/")
    assert resp.status_code == 200
    assert b"Master Admin" in resp.content
    assert b"Employee" in resp.content

    # Employee cannot sign in under Master Admin option
    mismatch_emp = client.post(
        "/login/",
        {"login_role": "master_admin", "username": "staff2", "password": "staffpass123"},
    )
    assert mismatch_emp.status_code == 200
    assert b"Employee account" in mismatch_emp.content

    # Master Admin cannot sign in under Employee option
    mismatch_master = client.post(
        "/login/",
        {"login_role": "employee", "username": "owner2", "password": "ownerpass123"},
    )
    assert mismatch_master.status_code == 200
    assert b"Master Admin account" in mismatch_master.content

    # Employee signs in with Employee option selected
    ok_emp = client.post(
        "/login/",
        {"login_role": "employee", "username": "staff2", "password": "staffpass123"},
    )
    assert ok_emp.status_code == 302

    # Logout with role=employee redirects to /login/?role=employee
    out = client.post("/logout/", {"role": "employee"})
    assert out.status_code == 302
    assert out.url == "/login/?role=employee"
