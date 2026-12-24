"""Under /api/v1/ai/, for programs of clients."""

from django.urls import path

from ai_cloud import api

urlpatterns = [
    path('run', api.RunView.as_view(), name='ai-api-run'),
    path('calls/<uuid:pk>', api.CallView.as_view(), name='ai-api-call'),
]
