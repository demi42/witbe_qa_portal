from django.urls import path

from reports import views

app_name = "reports"

urlpatterns = [
    path("", views.home, name="home"),
    path("g/<slug:name>/", views.group, name="group"),
    path("g/<slug:name>/tests/", views.tests, name="tests"),
    path("g/<slug:name>/export/<slug:fmt>/", views.export, name="export"),
    path("g/<slug:name>/email/", views.email, name="email"),
    path("builds/", views.builds, name="builds"),
    path("compare/", views.compare_days, name="compare"),
    path("features/", views.features, name="features"),
    path("feature/", views.feature, name="feature"),
    path("run/<int:result_id>/", views.run, name="run"),
    path("labels/", views.labels, name="labels"),
    path("results/", views.results_list, name="results"),
    path("triage/", views.triage_details, name="triage"),
    path("triage/check/", views.triage_check, name="triage_check"),
    path("results/<int:result_id>/", views.result_logs, name="logs"),
]
