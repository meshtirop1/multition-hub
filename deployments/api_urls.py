from django.urls import path

from deployments import api_views

urlpatterns = [
    path('models/', api_views.LicensedModelsCatalogApiView.as_view(), name='deployments-api-models'),
    path('inference/', api_views.InferenceSubmitApiView.as_view(), name='deployments-api-inference-submit'),
    path('inference/<uuid:job_id>/', api_views.InferenceDetailApiView.as_view(), name='deployments-api-inference-detail'),
    path('inference/<uuid:job_id>/fhir/', api_views.InferenceFhirExportApiView.as_view(), name='deployments-api-inference-fhir'),
    path('inference/<uuid:job_id>/feedback/', api_views.InferenceClinicianFeedbackApiView.as_view(), name='deployments-api-inference-feedback'),
    path('licenses/verify/', api_views.LicenseVerifyApiView.as_view(), name='deployments-api-license-verify'),
    path('devices/heartbeat/', api_views.DeviceHeartbeatApiView.as_view(), name='deployments-api-device-heartbeat'),
]
