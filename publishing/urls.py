from django.urls import path

from accounts import verification_views

from publishing import certificate_views, oai, orcid_views, portal_views, profiles, public_views, reading_help_views
from publishing.feeds import JournalFeed

app_name = 'publishing'

urlpatterns = [
    # Each portal has its own session, so email confirmation is re-sent from inside the portal.
    path('account/verify-email/resend/', verification_views.resend_verification_view, name='resend_verification'),
    # Public Academic Publishing Website & Searchable Repository
    path('', public_views.publishing_home_view, name='home'),
    path('journals/', public_views.journals_list_view, name='journals_list'),
    path('journals/<slug:slug>/', public_views.journal_detail_view, name='journal_detail'),
    path('journals/<slug:slug>/archive/', public_views.journal_archive_view, name='journal_archive'),
    path('journals/<slug:slug>/feed.xml', JournalFeed(), name='journal_feed'),
    path(
        'journals/<slug:slug>/volume/<str:volume>/issue/<str:issue>/',
        public_views.journal_issue_view,
        name='journal_issue',
    ),
    path('oai/', oai.oai_pmh_view, name='oai_pmh'),
    path('templates/', public_views.author_templates_view, name='author_templates'),
    path('templates/<uuid:template_id>/download.docx', public_views.download_template_docx_view, name='download_template_docx'),
    path('templates/<uuid:template_id>/guidelines.pdf', public_views.download_template_pdf_view, name='download_template_pdf'),
    path('publications/', public_views.publications_repository_view, name='publications_repository'),
    # Public author pages: only for authors with at least one published article.
    path('authors/', profiles.authors_directory_view, name='authors'),
    path('authors/<slug:slug>/', profiles.public_author_view, name='public_author'),
    path('authors/<slug:slug>/photo.jpg', profiles.public_author_photo_view, name='public_author_photo'),
    path('publications/<slug:slug>/', public_views.article_detail_view, name='article_detail'),
    path('publications/<slug:slug>/official.pdf', public_views.article_download_pdf_view, name='article_download_pdf'),
    path(
        'publications/<slug:slug>/versions/<uuid:history_id>.pdf',
        public_views.article_download_version_pdf_view,
        name='article_download_version_pdf',
    ),
    path('publications/<slug:slug>/cite.bib', public_views.article_cite_bibtex_view, name='article_cite_bibtex'),
    path('publications/<slug:slug>/cite.ris', public_views.article_cite_ris_view, name='article_cite_ris'),
    path('publications/<slug:slug>/article.xml', public_views.article_xml_view, name='article_xml'),
    path('publications/<slug:slug>/pictures/<int:number>/', public_views.article_picture_view, name='article_picture'),
    path('coauthor-confirm/<uuid:token>/', public_views.coauthor_confirm_view, name='coauthor_confirm'),
    path('webhooks/fees/', portal_views.fee_webhook_view, name='fee_webhook'),
    path('guidelines/', public_views.author_guidelines_view, name='author_guidelines'),
    path('editorial-policies/', public_views.editorial_policies_view, name='editorial_policies'),
    path('publication-ethics/', public_views.publication_ethics_view, name='publication_ethics'),
    # Researcher / Author Authentication
    path('register/', public_views.author_register_view, name='register'),
    path('login/', public_views.author_login_view, name='login'),
    path('login/mfa/', public_views.author_login_mfa_view, name='login_mfa'),
    path('logout/', public_views.author_logout_view, name='logout'),
    path('orcid/start/', orcid_views.orcid_start_view, name='orcid_start'),
    path('orcid/callback/', orcid_views.orcid_callback_view, name='orcid_callback'),
    path('orcid/disconnect/', orcid_views.orcid_disconnect_view, name='orcid_disconnect'),
    # Private Authenticated Portals (Strictly noindex / RBAC protected)
    path('portal/author/', portal_views.author_dashboard_view, name='author_dashboard'),
    path('portal/author/profile/', portal_views.author_profile_view, name='author_profile'),
    path('portal/author/profile/photo/', profiles.update_photo_view, name='profile_photo_update'),
    path('portal/author/profile/photo.jpg', profiles.own_photo_view, name='own_photo'),
    path('portal/account/my-data/', profiles.my_data_view, name='my_data'),
    path('portal/account/delete/', profiles.account_delete_view, name='account_delete'),
    path('portal/author/submit/', portal_views.manuscript_submit_view, name='submit_manuscript'),
    path('portal/author/draft/<str:manuscript_number>/', portal_views.manuscript_submit_view, name='resume_draft'),
    path('portal/manuscripts/<str:manuscript_number>/', portal_views.manuscript_detail_view, name='manuscript_detail'),
    path(
        'portal/manuscripts/<str:manuscript_number>/proof.pdf',
        portal_views.author_download_proof_pdf_view,
        name='author_proof_pdf',
    ),
    path(
        'portal/reports/<uuid:report_id>/compliance.pdf',
        portal_views.download_verification_report_pdf_view,
        name='download_verification_report',
    ),
    path(
        'portal/versions/<uuid:version_id>/download/',
        portal_views.download_manuscript_version_file_view,
        name='download_manuscript_version',
    ),
    path('portal/reviewer/', portal_views.reviewer_dashboard_view, name='reviewer_dashboard'),
    path('portal/reviewer/certificates/', certificate_views.my_certificates_view, name='my_certificates'),
    path('portal/reviewer/<uuid:review_id>/', portal_views.reviewer_evaluate_view, name='reviewer_evaluate'),
    path('portal/reviewer/<uuid:review_id>/reading-help/', reading_help_views.reading_help_view, name='reading_help'),
    # Certificates for reviewers
    path('verify/', certificate_views.verify_certificate_view, name='verify_certificate'),
    path(
        'verify/<str:certificate_number>/',
        certificate_views.verify_certificate_detail_view,
        name='verify_certificate_detail',
    ),
    path('portal/certificates/', certificate_views.issue_certificates_view, name='issue_certificates'),
    path('portal/certificates/<uuid:certificate_id>/', certificate_views.certificate_manage_view, name='certificate_manage'),
    path('portal/certificates/<uuid:certificate_id>.pdf', certificate_views.certificate_pdf_view, name='certificate_pdf'),
    path('portal/certificates/lists/<uuid:batch_id>/', certificate_views.certificate_batch_view, name='certificate_batch'),
    path(
        'portal/certificates/lists/<uuid:batch_id>/certificates.zip',
        certificate_views.certificate_batch_zip_view,
        name='certificate_batch_zip',
    ),
    path('portal/editorial/', portal_views.editorial_desk_view, name='editorial_desk'),
    path('portal/editorial/<str:manuscript_number>/', portal_views.editorial_manage_view, name='editorial_manage'),
    path('portal/production/', portal_views.production_studio_view, name='production_studio'),
    path('portal/production/<str:manuscript_number>/', portal_views.production_manage_view, name='production_manage'),
    path(
        'portal/production/<str:manuscript_number>/preview.pdf',
        portal_views.production_download_preview_pdf_view,
        name='production_preview_pdf',
    ),
    path('portal/admin/', portal_views.publishing_admin_dashboard_view, name='admin_dashboard'),
]
