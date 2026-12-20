from django.urls import path
from . import api
from .locations import suggestions
from .naukri import imports
from .admin import operations

urlpatterns = [
    path("api/naukri/", imports),
    path("api/suggestions/<str:kind>/", suggestions),
    path("", api.index),
    path("health/", api.health),
    path("admin/", operations.urls),
    path("api/session/", api.session),
    path("api/auth/<str:action>/", api.account),
    path("api/me/", api.profile),
    path("api/me/export/", api.export),
    path("api/searches/", api.searches),
    path("api/searches/<int:pk>/", api.searches),
    path("api/matches/", api.matches),
    path("api/jobs/<int:pk>/", api.mark),
    path("api/alerts/", api.alerts),
    path("api/webhooks/email/", api.webhook),
]
