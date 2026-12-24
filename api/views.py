from django.db import connection, transaction
from django.db.models import ProtectedError, Q
from django.utils import timezone
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema
from rest_framework import generics, permissions, throttling, viewsets
from rest_framework.decorators import api_view, permission_classes
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response

from accounts.audit import events_visible_to, log_audit_event
from accounts.models import AuditEvent
from api.permissions import (
    CanAccessFinance,
    CanAccessPartnerPortal,
    CanAccessResearch,
    CanManageRecruitment,
    CanViewAuditLogs,
)
from api.serializers import (
    ApplicantSerializer,
    AuditEventSerializer,
    BudgetCategorySerializer,
    DatasetSerializer,
    DepartmentSerializer,
    DocumentSerializer,
    EmployeeSerializer,
    EvaluationReportSerializer,
    ExpenseRecordSerializer,
    ExperimentRunSerializer,
    MeetingSerializer,
    ModelVersionSerializer,
    NotificationSerializer,
    PartnerReviewNoteSerializer,
    ProjectSerializer,
    PublicInquiryCreateSerializer,
    PublicNewsArticleSerializer,
    PublicProductSerializer,
    PublicationSerializer,
    ResearchStudySerializer,
    TaskSerializer,
)
from research.models import (
    Dataset,
    EvaluationReport,
    ExperimentRun,
    ModelVersion,
    PartnerReviewNote,
    Publication,
    ResearchStudy,
)
from research.partner_views import get_active_partner_grants
from research.release_rules import may_sign_evaluation
from website.models import NewsArticle, Product
from workspace.models import (
    Applicant,
    BudgetCategory,
    Department,
    Document,
    Employee,
    ExpenseRecord,
    Meeting,
    Notification,
    Project,
    Task,
)


class InquiryThrottle(throttling.AnonRateThrottle):
    scope = 'inquiry'


@extend_schema(responses={200: OpenApiTypes.OBJECT, 503: OpenApiTypes.OBJECT})
@api_view(['GET'])
@permission_classes([permissions.AllowAny])
def health_check_view(request):
    """Health probe for monitoring, Docker healthchecks, and load balancers."""
    from django.conf import settings
    from django.core.cache import cache

    db_ok = True
    try:
        with connection.cursor() as cursor:
            cursor.execute('SELECT 1')
    except Exception:
        db_ok = False

    cache_ok = True
    try:
        cache.set('health:probe', 'ok', timeout=10)
        cache_ok = cache.get('health:probe') == 'ok'
    except Exception:
        cache_ok = False

    overall_ok = db_ok and cache_ok
    return Response(
        {
            'status': 'ok' if overall_ok else 'degraded',
            'service': 'multition-core-api',
            'version': 'v1',
            'database': 'ok' if db_ok else 'error',
            'cache': 'ok' if cache_ok else 'error',
            'cache_backend': 'redis' if getattr(settings, 'REDIS_URL', '') else 'locmem',
            'celery_mode': 'eager' if getattr(settings, 'CELERY_TASK_ALWAYS_EAGER', True) else 'async-worker',
            'timestamp': timezone.now().isoformat(),
            'request_id': getattr(request, 'request_id', ''),
        },
        status=200 if overall_ok else 503,
    )


class PublicProductViewSet(viewsets.ReadOnlyModelViewSet):
    permission_classes = [permissions.AllowAny]
    queryset = Product.objects.public()
    serializer_class = PublicProductSerializer
    lookup_field = 'slug'
    filterset_fields = ['maturity_stage', 'is_featured']
    search_fields = ['name', 'tagline', 'technology_area']


class PublicNewsViewSet(viewsets.ReadOnlyModelViewSet):
    permission_classes = [permissions.AllowAny]
    queryset = NewsArticle.objects.public()
    serializer_class = PublicNewsArticleSerializer
    lookup_field = 'slug'
    filterset_fields = ['category']
    search_fields = ['title', 'summary']


class PublicInquiryCreateView(generics.CreateAPIView):
    permission_classes = [permissions.AllowAny]
    throttle_classes = [InquiryThrottle]
    serializer_class = PublicInquiryCreateSerializer

    def perform_create(self, serializer):
        inquiry = serializer.save()
        log_audit_event(
            action='api.inquiry.submitted',
            resource_type='inquiry',
            resource_id=str(inquiry.id),
            request=self.request,
            metadata={'inquiry_type': inquiry.inquiry_type},
        )


class DepartmentViewSet(viewsets.ModelViewSet):
    queryset = Department.objects.select_related('division')
    serializer_class = DepartmentSerializer
    search_fields = ['code', 'name']


class EmployeeViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = Employee.objects.select_related('user', 'department').all()
    serializer_class = EmployeeSerializer
    filterset_fields = ['department', 'employment_status']
    search_fields = ['full_name', 'employee_number', 'title', 'skills']


class ProjectViewSet(viewsets.ModelViewSet):
    queryset = Project.objects.none()
    serializer_class = ProjectSerializer
    filterset_fields = ['status', 'priority', 'department']
    search_fields = ['code', 'name', 'objective']

    def get_queryset(self):
        if getattr(self, 'swagger_fake_view', False) or not self.request.user.is_authenticated:
            return Project.objects.none()
        user = self.request.user
        qs = Project.objects.select_related('owner', 'department').prefetch_related('milestones')
        if user.is_superuser or user.has_workspace_permission('can_manage_projects'):
            return qs
        return qs.filter(Q(owner=user) | Q(sponsor=user) | Q(members__user=user)).distinct()

    def perform_create(self, serializer):
        project = serializer.save(owner=self.request.user)
        log_audit_event(
            action='api.project.created',
            resource_type='project',
            resource_id=str(project.id),
            request=self.request,
            metadata={'code': project.code},
        )


class TaskViewSet(viewsets.ModelViewSet):
    queryset = Task.objects.none()
    serializer_class = TaskSerializer
    filterset_fields = ['status', 'priority', 'project', 'assignee']
    search_fields = ['title', 'description', 'project__code']

    def get_queryset(self):
        if getattr(self, 'swagger_fake_view', False) or not self.request.user.is_authenticated:
            return Task.objects.none()
        user = self.request.user
        qs = Task.objects.select_related('project', 'assignee')
        if user.is_superuser or user.has_workspace_permission('can_manage_projects'):
            return qs
        return qs.filter(
            Q(project__owner=user) | Q(project__sponsor=user) | Q(project__members__user=user) | Q(assignee=user)
        ).distinct()

    def perform_create(self, serializer):
        task = serializer.save(creator=self.request.user)
        log_audit_event(
            action='api.task.created',
            resource_type='task',
            resource_id=str(task.id),
            request=self.request,
        )


class DocumentViewSet(viewsets.ModelViewSet):
    queryset = Document.objects.none()
    serializer_class = DocumentSerializer
    filterset_fields = ['classification', 'status', 'folder', 'project']
    search_fields = ['title', 'folder', 'category', 'description']

    def get_queryset(self):
        if getattr(self, 'swagger_fake_view', False) or not self.request.user.is_authenticated:
            return Document.objects.none()
        user = self.request.user
        qs = Document.objects.select_related('owner', 'project')
        if user.is_superuser or user.has_workspace_permission('can_access_restricted_documents'):
            return qs
        return qs.filter(
            Q(owner=user)
            | ~Q(classification__in=[Document.Classification.RESTRICTED, Document.Classification.REGULATED])
        )

    def perform_create(self, serializer):
        doc = serializer.save(owner=self.request.user)
        log_audit_event(
            action='api.document.created',
            resource_type='document',
            resource_id=str(doc.id),
            request=self.request,
            metadata={'classification': doc.classification},
        )


class ResearchStudyViewSet(viewsets.ModelViewSet):
    permission_classes = [CanAccessResearch]
    queryset = ResearchStudy.objects.select_related('principal_investigator', 'division').all()
    serializer_class = ResearchStudySerializer
    filterset_fields = ['status', 'product_line', 'is_public']
    search_fields = ['study_id', 'title', 'objective']


class DatasetViewSet(viewsets.ModelViewSet):
    permission_classes = [CanAccessResearch]
    queryset = Dataset.objects.select_related('data_owner').all()
    serializer_class = DatasetSerializer
    filterset_fields = ['modality', 'access_class', 'deidentified_confirmed']
    search_fields = ['dataset_id', 'name', 'source', 'modality']


class KeepApproved:
    """What belongs to an approved model version cannot be deleted. Say so instead of failing."""

    def perform_destroy(self, instance):
        try:
            with transaction.atomic():
                super().perform_destroy(instance)
        except ProtectedError as exc:
            raise ValidationError(str(exc.args[0])) from exc


class ExperimentRunViewSet(KeepApproved, viewsets.ModelViewSet):
    permission_classes = [CanAccessResearch]
    queryset = ExperimentRun.objects.select_related('study', 'dataset', 'created_by').all()
    serializer_class = ExperimentRunSerializer
    filterset_fields = ['study', 'dataset', 'status']
    search_fields = ['run_id', 'code_commit', 'study__study_id']

    def perform_create(self, serializer):
        exp = serializer.save(created_by=self.request.user)
        log_audit_event(
            action='api.experiment.logged',
            resource_type='experiment',
            resource_id=str(exp.id),
            request=self.request,
            metadata={'run_id': exp.run_id},
        )


class ModelVersionViewSet(KeepApproved, viewsets.ModelViewSet):
    permission_classes = [CanAccessResearch]
    queryset = ModelVersion.objects.select_related('owner', 'training_run').all()
    serializer_class = ModelVersionSerializer
    filterset_fields = ['product_line', 'release_state']
    search_fields = ['model_id', 'architecture', 'artifact_checksum']

    def perform_create(self, serializer):
        mv = serializer.save(owner=self.request.user)
        log_audit_event(
            action='api.model.registered',
            resource_type='model_version',
            resource_id=str(mv.id),
            request=self.request,
            metadata={'model_id': mv.model_id, 'version': mv.version},
        )


class PublicationViewSet(viewsets.ModelViewSet):
    permission_classes = [CanAccessResearch]
    queryset = Publication.objects.select_related('related_study').all()
    serializer_class = PublicationSerializer
    filterset_fields = ['submission_status', 'is_public']
    search_fields = ['title', 'authors', 'venue', 'doi']


class AuditEventViewSet(viewsets.ReadOnlyModelViewSet):
    permission_classes = [CanViewAuditLogs]
    queryset = AuditEvent.objects.all()
    serializer_class = AuditEventSerializer
    filterset_fields = ['action', 'resource_type', 'outcome']
    search_fields = ['actor_email', 'action', 'resource_id', 'request_id']

    def get_queryset(self):
        if getattr(self, 'swagger_fake_view', False):
            return AuditEvent.objects.none()
        return events_visible_to(self.request.user)


class NotificationViewSet(viewsets.ModelViewSet):
    queryset = Notification.objects.none()
    serializer_class = NotificationSerializer
    http_method_names = ['get', 'patch', 'head', 'options']
    filterset_fields = ['category', 'is_read']

    def get_queryset(self):
        if getattr(self, 'swagger_fake_view', False) or not self.request.user.is_authenticated:
            return Notification.objects.none()
        return Notification.objects.filter(recipient=self.request.user)


class MeetingViewSet(viewsets.ModelViewSet):
    queryset = Meeting.objects.select_related('chair', 'project').prefetch_related('decisions', 'action_items').all()
    serializer_class = MeetingSerializer
    filterset_fields = ['cadence', 'project']
    search_fields = ['title', 'agenda', 'notes']

    def perform_create(self, serializer):
        meeting = serializer.save(chair=self.request.user)
        meeting.participants.add(self.request.user)
        log_audit_event(
            action='api.meeting.created',
            resource_type='meeting',
            resource_id=str(meeting.id),
            request=self.request,
            metadata={'cadence': meeting.cadence},
        )


class ApplicantViewSet(viewsets.ModelViewSet):
    permission_classes = [CanManageRecruitment]
    queryset = Applicant.objects.select_related('role').all()
    serializer_class = ApplicantSerializer
    filterset_fields = ['stage', 'role']
    search_fields = ['full_name', 'email', 'evaluation_notes']

    def perform_create(self, serializer):
        applicant = serializer.save()
        log_audit_event(
            action='api.applicant.created',
            resource_type='applicant',
            resource_id=str(applicant.id),
            request=self.request,
            metadata={'stage': applicant.stage},
        )


class BudgetCategoryViewSet(viewsets.ModelViewSet):
    permission_classes = [CanAccessFinance]
    queryset = BudgetCategory.objects.all()
    serializer_class = BudgetCategorySerializer
    filterset_fields = ['fiscal_year', 'currency']
    search_fields = ['code', 'name', 'description']


class ExpenseRecordViewSet(viewsets.ModelViewSet):
    permission_classes = [CanAccessFinance]
    queryset = ExpenseRecord.objects.select_related('category', 'project', 'submitted_by', 'approved_by').all()
    serializer_class = ExpenseRecordSerializer
    filterset_fields = ['status', 'category', 'project', 'currency']
    search_fields = ['title', 'vendor', 'notes']

    def perform_create(self, serializer):
        exp = serializer.save(submitted_by=self.request.user)
        log_audit_event(
            action='api.expense.submitted',
            resource_type='expense',
            resource_id=str(exp.id),
            request=self.request,
            metadata={'category': exp.category.code, 'amount': str(exp.amount)},
        )


class EvaluationReportViewSet(KeepApproved, viewsets.ModelViewSet):
    permission_classes = [CanAccessResearch]
    queryset = EvaluationReport.objects.select_related('model_version', 'reviewer').all()
    serializer_class = EvaluationReportSerializer
    filterset_fields = ['model_version', 'subgroup_audit_passed']
    search_fields = ['test_protocol', 'cohort_description', 'limitations']

    def perform_create(self, serializer):
        # The owner of a model can hand in a report, but another person signs it.
        signs = may_sign_evaluation(serializer.validated_data['model_version'], self.request.user)
        report = serializer.save(
            reviewer=self.request.user if signs else None, signed_off_at=timezone.now() if signs else None
        )
        log_audit_event(
            action='api.evaluation.recorded',
            resource_type='model_version',
            resource_id=str(report.model_version_id),
            request=self.request,
            metadata={'protocol': report.test_protocol},
        )


class PartnerStudyViewSet(viewsets.ReadOnlyModelViewSet):
    permission_classes = [CanAccessPartnerPortal]
    queryset = ResearchStudy.objects.none()
    serializer_class = ResearchStudySerializer

    def get_queryset(self):
        if getattr(self, 'swagger_fake_view', False) or not self.request.user.is_authenticated:
            return ResearchStudy.objects.none()
        study_ids = get_active_partner_grants(self.request.user).values_list('study_id', flat=True)
        return ResearchStudy.objects.select_related('principal_investigator', 'division').filter(id__in=study_ids).distinct()


class PartnerReviewNoteViewSet(viewsets.ModelViewSet):
    permission_classes = [CanAccessPartnerPortal]
    queryset = PartnerReviewNote.objects.none()
    serializer_class = PartnerReviewNoteSerializer
    http_method_names = ['get', 'post', 'head', 'options']
    filterset_fields = ['study', 'category', 'severity']

    def get_queryset(self):
        if getattr(self, 'swagger_fake_view', False) or not self.request.user.is_authenticated:
            return PartnerReviewNote.objects.none()
        study_ids = get_active_partner_grants(self.request.user).values_list('study_id', flat=True)
        qs = PartnerReviewNote.objects.select_related('study', 'organization', 'author').filter(study_id__in=study_ids)
        if self.request.user.is_partner_only:
            qs = qs.filter(author=self.request.user)
        return qs

    def perform_create(self, serializer):
        from rest_framework.exceptions import PermissionDenied as DrfPermissionDenied

        study = serializer.validated_data['study']
        grant = get_active_partner_grants(self.request.user).filter(study=study).first()
        if not grant:
            raise DrfPermissionDenied('You do not have an active partner grant for this study.')
        note = serializer.save(author=self.request.user, organization=grant.organization)
        log_audit_event(
            action='api.partner.review_submitted',
            resource_type='research_study',
            resource_id=str(study.id),
            request=self.request,
            metadata={'category': note.category, 'severity': note.severity},
        )


