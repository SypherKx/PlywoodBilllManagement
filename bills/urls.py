from django.urls import path
from bills import views

urlpatterns = [
    path("login/", views.login_view, name="login"),
    path("logout/", views.logout_view, name="logout"),
    path("logout-all/", views.logout_all_devices_view, name="logout_all_devices"),
    path("employees/create/", views.create_employee_view, name="create_employee"),
    path("employees/<int:user_id>/toggle/", views.toggle_employee_view, name="toggle_employee"),

    path("", views.upload_page, name="upload_page"),
    path("upload-pdf/", views.upload_single_pdf, name="upload_single_pdf"),
    path("pdfs/<int:pdf_id>/delete/", views.delete_uploaded_pdf, name="delete_uploaded_pdf"),
    path("new-batch/", views.create_new_batch, name="create_new_batch"),

    path("review/", views.review_page, name="review_page"),
    path("bills/<int:bill_id>/page/<int:page_num>.png", views.render_pdf_page_png, name="render_pdf_page_png"),
    path("bills/<int:bill_id>/save/", views.save_bill_review, name="save_bill_review"),
    path("bills/verify-all/", views.verify_all_bills, name="verify_all_bills"),
    path("bills/<int:bill_id>/resolve-duplicate/", views.resolve_duplicate_conflict, name="resolve_duplicate"),

    path("cost/", views.cost_entry_page, name="cost_entry_page"),
    path("cost/confirm-pdf/<int:pdf_id>/", views.confirm_pdf_cp, name="confirm_pdf_cp"),
    path("cost/confirm-batch/<int:batch_id>/", views.confirm_batch_cp, name="confirm_batch_cp"),
    path("lines/<int:line_id>/cost/", views.save_line_cost, name="save_line_cost"),
    path("bills/<int:bill_id>/freight-cost/", views.save_freight_cost, name="save_freight_cost"),
    path("products/link-alias/", views.link_product_alias, name="link_product_alias"),

    path("report/", views.report_page, name="report_page"),
    path("report/export.pdf", views.export_pdf, name="export_pdf"),
    path("reports/", views.reports_hub_page, name="reports_hub_page"),
    path("reports/export.pdf", views.reports_hub_export_pdf, name="reports_hub_export_pdf"),
    path("bills/<int:bill_id>/print/", views.print_bill, name="print_bill"),

    path("history/", views.history_page, name="history_page"),
    path("returns/", views.returns_page, name="returns_page"),
    path("returns/upload/", views.upload_return_pdf, name="upload_return_pdf"),
    path("customers/", views.customers_page, name="customers_page"),
    path("products/", views.products_page, name="products_page"),
    path("products/<int:product_id>/update/", views.update_product, name="update_product"),
    path("backup/download/", views.download_backup, name="download_backup"),
]
