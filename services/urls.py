"""Workspace pages for services, under /workspace/services/."""

from django.urls import path

from services import desk_views

app_name = 'services'

urlpatterns = [
    path('', desk_views.request_list_view, name='requests'),
    path('requests/<uuid:pk>/', desk_views.request_view, name='request'),
    path('requests/<uuid:pk>/quote/', desk_views.quote_edit_view, name='quote'),
    path('files/<uuid:pk>/', desk_views.file_view, name='file'),
    path('invoices/', desk_views.invoice_list_view, name='invoices'),
    path('invoices/<uuid:pk>/', desk_views.invoice_view, name='invoice'),
    path('offerings/', desk_views.offering_list_view, name='offerings'),
    path('offerings/new/', desk_views.offering_edit_view, name='offering_new'),
    path('offerings/<int:pk>/', desk_views.offering_edit_view, name='offering'),
]
