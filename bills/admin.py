from django.contrib import admin
from bills.models import Bill, BillLine, LedgerEntry, Product, ProductAlias, ShowroomSetting, UploadBatch, UploadedPdf

admin.site.register(ShowroomSetting)
admin.site.register(UploadBatch)
admin.site.register(UploadedPdf)
admin.site.register(LedgerEntry)
admin.site.register(Product)
admin.site.register(ProductAlias)
admin.site.register(Bill)
admin.site.register(BillLine)
