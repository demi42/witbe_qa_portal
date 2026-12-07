from django.contrib import admin
from django.urls import include, path

urlpatterns = [
    path("admin/", admin.site.urls),
    path("", include("portal.urls")),
    path("planner/", include("planner.urls")),
    path("", include("reports.urls")),
]
