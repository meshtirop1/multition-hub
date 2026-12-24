"""
Public pages of the services of a division. The list itself is ``/<division>/services/``, drawn through the
division registry.
"""

from django.urls import path

from divisions import urls as division_urls  # noqa: F401  Registers the "division" converter used below.
from services import public_views

app_name = 'service_pages'

urlpatterns = [
    path('<division:division>/services/request/', public_views.request_start_view, name='request'),
    path('<division:division>/services/sent/', public_views.request_sent_view, name='sent'),
    path('<division:division>/services/<slug:slug>/', public_views.offering_view, name='offering'),
]
