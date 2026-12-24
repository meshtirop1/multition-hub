from django.conf import settings
from django.http import Http404
from django.urls import include, path
from drf_spectacular.views import SpectacularAPIView, SpectacularSwaggerView
from rest_framework.permissions import IsAdminUser
from rest_framework.routers import SimpleRouter

from api import research_institute as ri_api
from api import security_ops_api as sec_api
from api import views


class AdminOnlySchemaView(SpectacularAPIView):
    """Restrict OpenAPI schema to authenticated staff/admins; return 404 to everyone else."""

    permission_classes = [IsAdminUser]
    schema = None

    def permission_denied(self, request, message=None, code=None):
        raise Http404()


class HiddenApiDocsView(SpectacularSwaggerView):
    """Hide Swagger UI (404) unless MULTITION_ENABLE_API_DOCS is enabled AND caller is staff/admin."""

    permission_classes = [IsAdminUser]
    schema = None

    def permission_denied(self, request, message=None, code=None):
        raise Http404()

    def get(self, request, *args, **kwargs):
        if not getattr(settings, 'ENABLE_API_DOCS', False):
            raise Http404()
        return super().get(request, *args, **kwargs)


router = SimpleRouter()
# Public endpoints
router.register(r'public/products', views.PublicProductViewSet, basename='api-public-products')
router.register(r'public/insights', views.PublicNewsViewSet, basename='api-public-insights')
router.register(r'public/papers', ri_api.PublicApprovedPaperViewSet, basename='api-public-papers')
router.register(r'public/calls', ri_api.PublicResearchCallViewSet, basename='api-public-calls')
# Workspace endpoints
router.register(r'workspace/departments', views.DepartmentViewSet, basename='api-departments')
router.register(r'workspace/employees', views.EmployeeViewSet, basename='api-employees')
router.register(r'workspace/projects', views.ProjectViewSet, basename='api-projects')
router.register(r'workspace/tasks', views.TaskViewSet, basename='api-tasks')
router.register(r'workspace/documents', views.DocumentViewSet, basename='api-documents')
router.register(r'workspace/notifications', views.NotificationViewSet, basename='api-notifications')
router.register(r'workspace/meetings', views.MeetingViewSet, basename='api-meetings')
router.register(r'workspace/applicants', views.ApplicantViewSet, basename='api-applicants')
router.register(r'workspace/budgets', views.BudgetCategoryViewSet, basename='api-budgets')
router.register(r'workspace/expenses', views.ExpenseRecordViewSet, basename='api-expenses')
# Research platform endpoints (Core + Modules M1-M14)
router.register(r'research/studies', views.ResearchStudyViewSet, basename='api-studies')
router.register(r'research/datasets', views.DatasetViewSet, basename='api-datasets')
router.register(r'research/experiments', views.ExperimentRunViewSet, basename='api-experiments')
router.register(r'research/models', views.ModelVersionViewSet, basename='api-models')
router.register(r'research/evaluations', views.EvaluationReportViewSet, basename='api-evaluations')
router.register(r'research/publications', views.PublicationViewSet, basename='api-publications')
router.register(r'research/samples', ri_api.BiosampleViewSet, basename='api-samples')
router.register(r'research/eln', ri_api.LabNotebookEntryViewSet, basename='api-eln')
router.register(r'research/access-requests', ri_api.DataAccessRequestViewSet, basename='api-access-requests')
router.register(r'research/references', ri_api.ReferenceDataAssetViewSet, basename='api-references')
router.register(r'research/pipelines', ri_api.WorkflowPipelineViewSet, basename='api-pipelines')
router.register(r'research/workflow-runs', ri_api.WorkflowRunViewSet, basename='api-workflow-runs')
router.register(r'research/sessions', ri_api.AnalysisSessionViewSet, basename='api-sessions')
router.register(r'research/knowledge', ri_api.KnowledgeArticleViewSet, basename='api-knowledge')
router.register(r'research/literature', ri_api.LiteratureReferenceViewSet, basename='api-literature')
router.register(r'research/grants', ri_api.ResearchGrantViewSet, basename='api-grants')
router.register(r'research/submissions', ri_api.InternalSubmissionViewSet, basename='api-submissions')
router.register(r'research/payments', ri_api.PaymentTransactionViewSet, basename='api-payments')
# Scoped Clinical Partner Portal endpoints
router.register(r'partner/studies', views.PartnerStudyViewSet, basename='api-partner-studies')
router.register(r'partner/reviews', views.PartnerReviewNoteViewSet, basename='api-partner-reviews')
# Security Operations, Vulnerability Scanner & Data Recovery endpoints
router.register(r'security/scans', sec_api.VulnerabilityScanViewSet, basename='api-security-scans')
router.register(r'security/findings', sec_api.VulnerabilityFindingViewSet, basename='api-security-findings')
router.register(r'security/backups', sec_api.BackupSnapshotViewSet, basename='api-security-backups')
router.register(r'security/incidents', sec_api.SecurityIncidentViewSet, basename='api-security-incidents')
# Audit endpoint
router.register(r'audit/events', views.AuditEventViewSet, basename='api-audit-events')

urlpatterns = [
    path('health/', views.health_check_view, name='api-health'),
    path('public/inquiries/', views.PublicInquiryCreateView.as_view(), name='api-public-inquiries'),
    path('research/payments/paystack/webhook/', ri_api.paystack_webhook_view, name='api-paystack-webhook'),
    path('security/posture/', sec_api.security_posture_summary_view, name='api-security-posture'),
    path('deployments/', include('deployments.api_urls')),
    path('ai/', include('ai_cloud.api_urls')),
    path('publishing/', include('publishing.api_urls')),
    path('schema/', AdminOnlySchemaView.as_view(), name='api-schema'),
    path('docs/', HiddenApiDocsView.as_view(url_name='api-schema'), name='api-docs'),
    path('', include(router.urls)),
]
