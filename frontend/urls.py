from django.urls import path

from . import views

urlpatterns = [
    path("", views.index, name="home"),
    path("pipelines/<uuid:uuid>/edit/", views.editor, name="editor"),
    path("pipelines/<uuid:uuid>/run/", views.run_form, name="run-form"),
    path("runs/", views.runs, name="runs"),
    path("runs/<int:run_id>/", views.run_detail, name="run-detail"),
    path("credentials/", views.credentials, name="credentials"),
    path("knowledge/", views.knowledge, name="knowledge"),
    path("knowledge/<int:kb_id>/", views.kb_detail, name="kb-detail"),
    path("templates/", views.templates_page, name="templates"),
    path("usage/", views.usage_page, name="usage"),
    path("settings/", views.settings_page, name="settings"),
]
