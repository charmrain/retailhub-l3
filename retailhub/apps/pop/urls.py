from django.urls import path

from apps.pop import views

app_name = "pop"

urlpatterns = [
    path("", views.index, name="index"),
    path("generate", views.generate, name="generate"),
    path("edit/sketch.jpg", views.edit_sketch, name="edit_sketch"),
    path("edit", views.edit_save, name="edit_save"),
    path("jobs/<int:job_id>/status", views.job_status, name="job_status"),
    path("jobs/<int:job_id>/retry", views.retry, name="retry"),
    path("jobs/<int:job_id>/pages/<int:page>.jpg", views.job_picture, name="job_picture"),
    path("jobs/<int:job_id>/download", views.download, name="download"),
    path("templates/upload", views.upload_template, name="template_upload"),
    path("uploads/<int:upload_id>/status", views.upload_status, name="upload_status"),
    path("templates/<int:template_id>/previews", views.template_previews, name="template_previews"),
    path("templates/<int:template_id>/pictures/<str:name>.jpg", views.template_picture, name="template_picture"),
    path("templates/<int:template_id>/preview", views.template_preview, name="template_preview"),
    path("templates/<int:template_id>/check", views.template_check, name="template_check"),
    path("templates/<int:template_id>/check/status", views.template_check_status, name="template_check_status"),
    path("templates/<int:template_id>/adjust", views.template_adjust, name="template_adjust"),
    path("templates/<int:template_id>/fix", views.template_fix, name="template_fix"),
    path("templates/<int:template_id>/feedback", views.template_feedback, name="template_feedback"),
    path("templates/<int:template_id>/sketch/<int:number>.jpg", views.template_sketch, name="template_sketch"),
    path("templates/<int:template_id>/review", views.template_review, name="template_review"),
    path("templates/<int:template_id>/confirm", views.template_confirm, name="template_confirm"),
    path("templates/<int:template_id>/discard", views.template_discard, name="template_discard"),
    path("templates/<int:template_id>/disable", views.disable_template, name="template_disable"),
    path("templates/<int:template_id>/comparison", views.template_comparison, name="template_comparison"),
    path("templates/<int:template_id>/relearn", views.relearn_template, name="template_relearn"),
]
