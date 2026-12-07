from django.urls import path
from django.views.generic import RedirectView

from planner import views

app_name = "planner"

urlpatterns = [
    path("", RedirectView.as_view(pattern_name="planner:suites"), name="index"),
    path("suites/", views.suites, name="suites"),
    path("cycles/", views.cycles, name="cycles"),
    path("plans/", views.plans, name="plans"),
    path("datasets/", views.datasets, name="datasets"),
    path("log/", views.log, name="log"),
]
