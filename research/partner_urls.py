from django.urls import include, path

from deployments import partner_views as deploy_partner_views
from research import partner_views

app_name = 'partner_portal'

urlpatterns = [
    path('', partner_views.partner_dashboard_view, name='dashboard'),
    path('studies/<uuid:pk>/', partner_views.partner_study_detail_view, name='study_detail'),
    path('models/<uuid:pk>/', partner_views.partner_model_detail_view, name='model_detail'),
    path('models/<uuid:pk>/export.json', partner_views.partner_model_export_json_view, name='model_export_json'),
    path('services/', include('services.client_urls')),
    path('services/labels/', include('annotation.client_urls')),
    path('integrations/', deploy_partner_views.partner_integrations_view, name='integrations'),
    path('integrations/licenses/<uuid:pk>/download.json', deploy_partner_views.partner_license_download_view, name='license_download'),
    path('billing/', deploy_partner_views.partner_billing_view, name='billing'),
    path('billing/<uuid:pk>/pay/', deploy_partner_views.partner_invoice_pay_view, name='billing_pay'),
    path('billing/<uuid:pk>/discount/', deploy_partner_views.partner_invoice_discount_view, name='billing_discount'),
    path('billing/<uuid:pk>/verify/', deploy_partner_views.partner_invoice_verify_view, name='billing_verify'),
    path('billing/<uuid:pk>/receipt.json', deploy_partner_views.partner_invoice_receipt_view, name='billing_receipt'),
]
