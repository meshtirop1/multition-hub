"""Pages of the client space. Included in the partner portal, so they share its name and its sign-in."""

from django.urls import path

from services import client_views

urlpatterns = [
    path('', client_views.request_list_view, name='service_requests'),
    path('requests/<uuid:pk>/', client_views.request_view, name='service_request'),
    path('files/<uuid:pk>/', client_views.file_view, name='service_file'),
    path('invoices/', client_views.invoice_list_view, name='service_invoices'),
    path('invoices/<uuid:pk>/', client_views.invoice_view, name='service_invoice'),
    path('invoices/<uuid:pk>/verify/', client_views.invoice_verify_view, name='service_invoice_verify'),
    path('invoices/<uuid:pk>/receipt.txt', client_views.invoice_receipt_view, name='service_invoice_receipt'),
    path('colleagues/', client_views.colleague_view, name='service_colleagues'),
]
