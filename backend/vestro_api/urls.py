from django.urls import include, path

from machineapi import admin_views

from .schema import openapi_schema

urlpatterns = [
    path("api/schema/", openapi_schema),
    path("api/v1/", include("lab.urls")),
    # Staff console: manage machine API clients (regional head only). Must come
    # before the portal include so these exact paths are matched first.
    path("api/portal/staff/api-access", admin_views.ApiAccess.as_view()),
    path("api/portal/staff/api-access/<str:client_id>/revoke", admin_views.Revoke.as_view()),
    path("api/portal/", include("portal.urls")),
    path("api/rebel/v1/", include("machineapi.urls")),
]
