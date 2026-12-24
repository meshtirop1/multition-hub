from django.urls import path

from deployments import views

app_name = 'deployments'

urlpatterns = [
    path('', views.deployments_hub_view, name='hub'),
    path('sandbox/', views.inference_sandbox_view, name='sandbox'),
    path('clients/<uuid:pk>/', views.client_detail_view, name='client_detail'),
    path('keys/<uuid:pk>/revoke/', views.revoke_api_key_view, name='revoke_key'),
    path('licenses/<uuid:pk>/revoke/', views.revoke_license_view, name='revoke_license'),
    path('licenses/<uuid:pk>/download.json', views.license_download_view, name='license_download'),
    path('reports/<uuid:pk>/', views.inference_report_detail_view, name='report_detail'),
    path('billing/', views.billing_hub_view, name='billing_hub'),
    path('billing/invoices/<uuid:pk>/', views.invoice_detail_view, name='invoice_detail'),
    path('billing/invoices/<uuid:pk>/receipt.json', views.invoice_receipt_json_view, name='invoice_receipt_json'),
]
