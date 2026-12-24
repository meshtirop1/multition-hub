"""Pages of the client. Included in the partner portal, so they share its name and its sign-in."""

from django.urls import path

from annotation import client_views

urlpatterns = [
    path('<uuid:pk>/', client_views.project_view, name='service_labels'),
    path('results/<uuid:pk>/', client_views.result_view, name='service_labels_result'),
]
