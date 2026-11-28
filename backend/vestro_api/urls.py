from django.urls import include, path
from .schema import openapi_schema

urlpatterns = [
    path("api/schema/", openapi_schema),
    path("api/v1/", include("lab.urls")),
    path("api/portal/", include("portal.urls")),
    path("api/rebel/v1/", include("machineapi.urls")),
]