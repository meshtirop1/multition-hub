from django.urls import path

from security_ops import privacy_views, views

app_name = 'security_ops'

urlpatterns = [
    path('', views.security_center_view, name='center'),
    path('scan/run/', views.trigger_scan_view, name='trigger_scan'),
    path('audit-chain/verify/', views.verify_audit_chain_view, name='verify_audit_chain'),
    path('vulnerabilities/', views.vulnerabilities_view, name='vulnerabilities'),
    path('vulnerabilities/<uuid:finding_id>/status/', views.update_finding_status_view, name='update_finding'),
    path('recovery/', views.recovery_vault_view, name='recovery_vault'),
    path('recovery/create/', views.create_backup_view, name='create_backup'),
    path('recovery/<uuid:snapshot_id>/verify/', views.verify_backup_view, name='verify_backup'),
    path('recovery/<uuid:snapshot_id>/drill/', views.drill_backup_view, name='drill_backup'),
    path('recovery/<uuid:snapshot_id>/restore/', views.restore_backup_view, name='restore_backup'),
    path('incidents/', views.incidents_view, name='incidents'),
    path('privacy/requests/', privacy_views.dsr_list_view, name='dsr_list'),
    path('privacy/requests/<uuid:pk>/', privacy_views.dsr_detail_view, name='dsr_detail'),
    path('privacy/requests/<uuid:pk>/export.zip', privacy_views.dsr_export_download_view, name='dsr_export_download'),
    path('incidents/<uuid:incident_id>/status/', views.update_incident_view, name='update_incident'),
    path('ip-blocks/create/', views.block_ip_view, name='block_ip'),
    path('ip-blocks/<int:rule_id>/unblock/', views.unblock_ip_view, name='unblock_ip'),
]
