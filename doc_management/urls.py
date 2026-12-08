# Merge the new "upload_reports" line into your existing urls.py.
# Keep your own existing paths/prefixes; only upload-reports/ is new.
from django.urls import path
from . import views

urlpatterns = [
    path("", views.dashboard, name="dashboard"),
    path("upload/", views.upload_project, name="upload_project"),
    path("review/", views.review_project, name="review_project"),
    path("re-upload/", views.re_upload_doc, name="re_upload_doc"),
    path("upload-reports/", views.upload_reports, name="upload_reports"),  # NEW
    path("approved/", views.approve_dashboard, name="approve_dashboard"),
    path("given-to/", views.update_given_to, name="update_given_to"),
    path("download-all/", views.download_all_files, name="download_all_files"),
    path("download-ready/", views.download_all_ready_files, name="download_all_ready_files"),
]