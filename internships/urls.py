"""URL routing for Multition Internship Recruitment, Management, Work Submission & Certification System."""

from django.urls import path

from accounts import verification_views

from internships import certificate_views, portal_views, profiles, public_views

app_name = 'internships'

urlpatterns = [
    # Each portal has its own session, so email confirmation is re-sent from inside the portal.
    path('account/verify-email/resend/', verification_views.resend_verification_view, name='resend_verification'),
    # Public Internship Portal & Online Certificate Verification
    path('', public_views.internship_home_view, name='home'),
    path('opportunities/', public_views.opportunities_list_view, name='opportunities_list'),
    path('opportunities/<slug:slug>/', public_views.opportunity_detail_view, name='opportunity_detail'),
    # Public intern pages: only for accepted interns.
    path('interns/', profiles.interns_directory_view, name='interns'),
    path('interns/<slug:slug>/', profiles.public_intern_view, name='public_intern'),
    path('interns/<slug:slug>/photo.jpg', profiles.public_intern_photo_view, name='public_intern_photo'),
    path('verify/', public_views.verify_certificate_lookup_view, name='verify_certificate'),
    path('verify/<str:certificate_number>/', public_views.verify_certificate_detail_view, name='verify_certificate_detail'),
    path('webhooks/application-fee/', public_views.application_fee_webhook_view, name='application_fee_webhook'),
    # Unified Authentication (reuses accounts.User)
    path('register/', public_views.applicant_register_view, name='register'),
    path('login/', public_views.ims_login_view, name='login'),
    path('login/mfa/', public_views.ims_login_mfa_view, name='login_mfa'),
    path('logout/', public_views.ims_logout_view, name='logout'),
    # Authenticated Portals (strictly noindex + backend RBAC)
    path('portal/profile/', portal_views.ims_profile_view, name='profile'),
    path('portal/profile/photo/', profiles.update_photo_view, name='profile_photo_update'),
    path('portal/profile/photo.jpg', profiles.own_photo_view, name='own_photo'),
    path('portal/account/my-data/', profiles.my_data_view, name='my_data'),
    path('portal/account/delete/', profiles.account_delete_view, name='account_delete'),
    path('portal/applicant/', portal_views.applicant_dashboard_view, name='applicant_dashboard'),
    path('portal/applicant/apply/<slug:slug>/', portal_views.opportunity_apply_view, name='opportunity_apply'),
    path(
        'portal/applicant/applications/<str:application_number>/',
        portal_views.applicant_application_detail_view,
        name='applicant_application_detail',
    ),
    # Intern Portal
    path('portal/intern/', portal_views.intern_dashboard_view, name='intern_dashboard'),
    path('portal/intern/<str:reference_number>/onboarding/', portal_views.intern_onboarding_view, name='intern_onboarding'),
    path('portal/intern/<str:reference_number>/reports/', portal_views.intern_weekly_reports_view, name='intern_reports'),
    path('portal/intern/<str:reference_number>/attendance/', portal_views.intern_attendance_view, name='intern_attendance'),
    path('portal/intern/<str:reference_number>/learning/', portal_views.intern_learning_view, name='intern_learning'),
    path('portal/tasks/<str:task_code>/', portal_views.intern_task_detail_view, name='task_detail'),
    path('portal/submissions/<str:submission_code>/', portal_views.submission_detail_view, name='submission_detail'),
    # Project Workspace (Shared by Assigned Interns, Supervisor, Mentor, Coordinator)
    path('portal/projects/<str:reference_number>/', portal_views.project_workspace_view, name='project_workspace'),
    # Supervisor & Mentor Portal
    path('portal/supervisor/', portal_views.supervisor_dashboard_view, name='supervisor_dashboard'),
    path(
        'portal/supervisor/intern/<str:reference_number>/',
        portal_views.supervisor_intern_detail_view,
        name='supervisor_intern_detail',
    ),
    # Recruitment Officer Portal
    path('portal/recruitment/', portal_views.recruitment_dashboard_view, name='recruitment_dashboard'),
    path('portal/recruitment/opportunities/new/', portal_views.recruitment_opportunity_form_view, name='opportunity_create'),
    path(
        'portal/recruitment/opportunities/<slug:slug>/edit/',
        portal_views.recruitment_opportunity_form_view,
        name='opportunity_edit',
    ),
    path(
        'portal/recruitment/applications/<str:application_number>/',
        portal_views.recruitment_application_review_view,
        name='recruitment_application_review',
    ),
    # Coordinator & Administrator / Director Portal + Exports
    path('portal/admin/', portal_views.admin_coordinator_dashboard_view, name='admin_dashboard'),
    path('portal/admin/export/<str:dataset>/<str:fmt>/', portal_views.admin_export_view, name='admin_export'),
    # Certificates for many interns at once
    path('portal/admin/certificates/', certificate_views.bulk_certificates_view, name='bulk_certificates'),
    path('portal/admin/certificates/<uuid:batch_id>/', certificate_views.certificate_batch_view, name='certificate_batch'),
    path(
        'portal/admin/certificates/<uuid:batch_id>/certificates.zip',
        certificate_views.certificate_batch_zip_view,
        name='certificate_batch_zip',
    ),
    # Authorized Private Document Downloads (Section 22)
    path('portal/files/application-doc/<uuid:doc_id>/', portal_views.download_application_document_view, name='download_application_doc'),
    path('portal/files/offer/<str:offer_number>.pdf', portal_views.download_offer_pdf_view, name='download_offer_pdf'),
    path('portal/files/onboarding/<uuid:record_id>/', portal_views.download_onboarding_document_view, name='download_onboarding_doc'),
    path('portal/files/submission/<uuid:attachment_id>/', portal_views.download_submission_attachment_view, name='download_submission_attachment'),
    path('portal/files/certificate/<str:certificate_number>.pdf', portal_views.download_certificate_pdf_view, name='download_certificate_pdf'),
]
