from django.core.exceptions import ValidationError as ModelValidationError
from rest_framework import serializers

from accounts.models import AuditEvent
from divisions.models import Division
from research.models import (
    Dataset,
    EvaluationReport,
    ExperimentRun,
    ModelVersion,
    PartnerReviewNote,
    Publication,
    ResearchStudy,
)
from research.release_rules import APPROVE_ON_ITS_PAGE
from website.models import Inquiry, NewsArticle, Product
from workspace.models import (
    ActionItem,
    Applicant,
    BudgetCategory,
    Decision,
    Department,
    Document,
    Employee,
    ExpenseRecord,
    Meeting,
    Milestone,
    Notification,
    Project,
    Task,
)


class PublicProductSerializer(serializers.ModelSerializer):
    maturity_stage_display = serializers.CharField(source='get_maturity_stage_display', read_only=True)

    class Meta:
        model = Product
        fields = [
            'slug',
            'name',
            'tagline',
            'technology_area',
            'maturity_stage',
            'maturity_stage_display',
            'claim_boundary',
            'problem_statement',
            'intended_users',
            'intended_use',
            'explicit_exclusions',
            'inputs_spec',
            'processing_summary',
            'outputs_spec',
            'human_oversight',
            'evidence_summary',
            'known_limitations',
            'privacy_security_summary',
            'regulatory_status',
            'is_featured',
            'updated_at',
        ]


class PublicNewsArticleSerializer(serializers.ModelSerializer):
    category_display = serializers.CharField(source='get_category_display', read_only=True)

    class Meta:
        model = NewsArticle
        fields = ['slug', 'title', 'category', 'category_display', 'summary', 'body', 'author_name', 'published_at']


class PublicInquiryCreateSerializer(serializers.ModelSerializer):
    class Meta:
        model = Inquiry
        fields = [
            'id',
            'inquiry_type',
            'full_name',
            'email',
            'organization',
            'role_title',
            'subject',
            'message',
            'consent_given',
            'created_at',
        ]
        read_only_fields = ['id', 'created_at']

    def validate_consent_given(self, value):
        if not value:
            raise serializers.ValidationError('Consent must be provided before submitting an inquiry.')
        return value


class DepartmentSerializer(serializers.ModelSerializer):
    division = serializers.SlugRelatedField(slug_field='slug', queryset=Division.objects.all(), allow_null=True, required=False)

    class Meta:
        model = Department
        fields = ['id', 'code', 'name', 'division', 'manager', 'cost_center', 'description']


class EmployeeSerializer(serializers.ModelSerializer):
    email = serializers.EmailField(source='user.email', read_only=True)
    department_name = serializers.CharField(source='department.name', read_only=True)

    class Meta:
        model = Employee
        fields = [
            'id',
            'employee_number',
            'full_name',
            'email',
            'department',
            'department_name',
            'title',
            'employment_status',
            'skills',
            'location',
            'start_date',
            'onboarding_completed',
        ]


class MilestoneSerializer(serializers.ModelSerializer):
    class Meta:
        model = Milestone
        fields = ['id', 'project', 'title', 'description', 'target_date', 'status', 'completed_at']


class ProjectSerializer(serializers.ModelSerializer):
    owner_email = serializers.EmailField(source='owner.email', read_only=True)
    department_name = serializers.CharField(source='department.name', read_only=True)
    milestones = MilestoneSerializer(many=True, read_only=True)

    class Meta:
        model = Project
        fields = [
            'id',
            'code',
            'name',
            'owner',
            'owner_email',
            'sponsor',
            'department',
            'department_name',
            'objective',
            'status',
            'priority',
            'start_date',
            'target_end_date',
            'budget_reference',
            'risks_summary',
            'milestones',
            'created_at',
            'updated_at',
        ]
        read_only_fields = ['id', 'created_at', 'updated_at']


class TaskSerializer(serializers.ModelSerializer):
    project_code = serializers.CharField(source='project.code', read_only=True)
    assignee_email = serializers.EmailField(source='assignee.email', read_only=True)

    class Meta:
        model = Task
        fields = [
            'id',
            'project',
            'project_code',
            'milestone',
            'title',
            'description',
            'assignee',
            'assignee_email',
            'priority',
            'status',
            'due_date',
            'created_at',
            'updated_at',
        ]
        read_only_fields = ['id', 'created_at', 'updated_at']


class DocumentSerializer(serializers.ModelSerializer):
    owner_email = serializers.EmailField(source='owner.email', read_only=True)
    latest_version_number = serializers.SerializerMethodField()

    class Meta:
        model = Document
        fields = [
            'id',
            'title',
            'folder',
            'category',
            'description',
            'owner',
            'owner_email',
            'project',
            'classification',
            'retention_months',
            'status',
            'latest_version_number',
            'created_at',
            'updated_at',
        ]
        read_only_fields = ['id', 'owner', 'created_at', 'updated_at']

    def get_latest_version_number(self, obj) -> int:
        ver = obj.latest_version
        return ver.version_number if ver else 0


class ResearchStudySerializer(serializers.ModelSerializer):
    division = serializers.SlugRelatedField(slug_field='slug', queryset=Division.objects.all())
    pi_email = serializers.EmailField(source='principal_investigator.email', read_only=True)

    class Meta:
        model = ResearchStudy
        fields = [
            'id',
            'study_id',
            'division',
            'title',
            'product_line',
            'objective',
            'hypothesis',
            'principal_investigator',
            'pi_email',
            'protocol_reference',
            'ethics_approval_ref',
            'ethics_approval_date',
            'status',
            'is_public',
            'start_date',
            'end_date',
        ]


class DatasetSerializer(serializers.ModelSerializer):
    readiness_score = serializers.SerializerMethodField()

    class Meta:
        model = Dataset
        fields = [
            'id',
            'dataset_id',
            'name',
            'source',
            'modality',
            'record_count',
            'size_description',
            'license_terms',
            'permission_status',
            'collection_period',
            'label_schema',
            'quality_notes',
            'provenance_notes',
            'bias_risks_notes',
            'access_class',
            'storage_reference',
            'deidentified_confirmed',
            'irb_ethics_verified',
            'dua_signed',
            'patient_split_enforced',
            'subgroup_representation_documented',
            'readiness_score',
            'data_owner',
            'created_at',
        ]

    def get_readiness_score(self, obj) -> int:
        return obj.readiness_score


class RulesOfTheModel:
    """The rules live in ``save`` of the model. A refusal there is an answer here, not a failure."""

    def save(self, **kwargs):
        try:
            return super().save(**kwargs)
        except ModelValidationError as exc:
            raise serializers.ValidationError(exc.messages) from exc


class ExperimentRunSerializer(RulesOfTheModel, serializers.ModelSerializer):
    study_code = serializers.CharField(source='study.study_id', read_only=True)
    dataset_code = serializers.CharField(source='dataset.dataset_id', read_only=True)

    class Meta:
        model = ExperimentRun
        fields = [
            'id',
            'run_id',
            'study',
            'study_code',
            'dataset',
            'dataset_code',
            'dataset_version',
            'code_commit',
            'random_seed',
            'split_strategy',
            'environment_spec',
            'configuration',
            'metrics',
            'artifact_reference',
            'status',
            'created_by',
            'created_at',
        ]
        read_only_fields = ['id', 'created_by', 'created_at']


class ModelVersionSerializer(RulesOfTheModel, serializers.ModelSerializer):
    model_card_completeness = serializers.SerializerMethodField()

    class Meta:
        model = ModelVersion
        fields = [
            'id',
            'model_id',
            'version',
            'product_line',
            'architecture',
            'training_run',
            'artifact_reference',
            'artifact_checksum',
            'intended_use',
            'prohibited_use',
            'known_limitations',
            'evaluation_summary',
            'model_card_completeness',
            'owner',
            'release_state',
            'created_at',
        ]
        read_only_fields = ['id', 'owner', 'created_at']

    def get_model_card_completeness(self, obj) -> int:
        return obj.model_card_completeness

    def validate_release_state(self, value):
        approved = ModelVersion.ReleaseState.PILOT_APPROVED
        if value == approved and (self.instance is None or self.instance.release_state != approved):
            raise serializers.ValidationError(APPROVE_ON_ITS_PAGE)
        return value


class EvaluationReportSerializer(RulesOfTheModel, serializers.ModelSerializer):
    model_label = serializers.CharField(source='model_version.__str__', read_only=True)
    reviewer_email = serializers.EmailField(source='reviewer.email', read_only=True)

    class Meta:
        model = EvaluationReport
        fields = [
            'id',
            'model_version',
            'model_label',
            'test_protocol',
            'cohort_description',
            'roc_auc',
            'pr_auc',
            'sensitivity',
            'specificity',
            'f1_score',
            'brier_score',
            'ece_calibration',
            'subgroup_audit_passed',
            'calibration_notes',
            'metrics',
            'confidence_intervals',
            'subgroup_results',
            'failure_analysis',
            'limitations',
            'reviewer',
            'reviewer_email',
            'signed_off_at',
            'created_at',
        ]
        read_only_fields = ['id', 'reviewer', 'signed_off_at', 'created_at']


class PartnerReviewNoteSerializer(serializers.ModelSerializer):
    study_code = serializers.CharField(source='study.study_id', read_only=True)
    organization_name = serializers.CharField(source='organization.name', read_only=True)
    author_email = serializers.EmailField(source='author.email', read_only=True)

    class Meta:
        model = PartnerReviewNote
        fields = [
            'id',
            'study',
            'study_code',
            'model_version',
            'organization',
            'organization_name',
            'author',
            'author_email',
            'category',
            'severity',
            'summary',
            'details',
            'created_at',
        ]
        read_only_fields = ['id', 'organization', 'author', 'created_at']


class PublicationSerializer(serializers.ModelSerializer):
    class Meta:
        model = Publication
        fields = [
            'id',
            'title',
            'authors',
            'affiliations',
            'abstract',
            'venue',
            'doi',
            'submission_status',
            'related_study',
            'file_link',
            'published_date',
            'is_public',
        ]


class AuditEventSerializer(serializers.ModelSerializer):
    class Meta:
        model = AuditEvent
        fields = [
            'id',
            'actor_email',
            'action',
            'resource_type',
            'resource_id',
            'outcome',
            'request_id',
            'ip_address',
            'metadata',
            'created_at',
        ]


class NotificationSerializer(serializers.ModelSerializer):
    class Meta:
        model = Notification
        fields = ['id', 'category', 'title', 'body', 'link_url', 'is_read', 'created_at']
        read_only_fields = ['id', 'category', 'title', 'body', 'link_url', 'created_at']


class DecisionSerializer(serializers.ModelSerializer):
    owner_email = serializers.EmailField(source='owner.email', read_only=True)

    class Meta:
        model = Decision
        fields = ['id', 'meeting', 'title', 'rationale', 'owner', 'owner_email', 'status', 'decided_at']
        read_only_fields = ['id', 'decided_at']


class ActionItemSerializer(serializers.ModelSerializer):
    owner_email = serializers.EmailField(source='owner.email', read_only=True)

    class Meta:
        model = ActionItem
        fields = ['id', 'meeting', 'description', 'owner', 'owner_email', 'due_date', 'is_completed', 'completed_at']
        read_only_fields = ['id', 'completed_at']


class MeetingSerializer(serializers.ModelSerializer):
    chair_email = serializers.EmailField(source='chair.email', read_only=True)
    project_code = serializers.CharField(source='project.code', read_only=True)
    decisions = DecisionSerializer(many=True, read_only=True)
    action_items = ActionItemSerializer(many=True, read_only=True)

    class Meta:
        model = Meeting
        fields = [
            'id',
            'title',
            'cadence',
            'scheduled_for',
            'chair',
            'chair_email',
            'participants',
            'project',
            'project_code',
            'agenda',
            'notes',
            'decisions',
            'action_items',
            'created_at',
        ]
        read_only_fields = ['id', 'chair', 'created_at']


class ApplicantSerializer(serializers.ModelSerializer):
    role_title = serializers.CharField(source='role.title', read_only=True)

    class Meta:
        model = Applicant
        fields = [
            'id',
            'role',
            'role_title',
            'full_name',
            'email',
            'phone',
            'portfolio_url',
            'stage',
            'evaluation_notes',
            'retention_until',
            'created_at',
            'updated_at',
        ]
        read_only_fields = ['id', 'created_at', 'updated_at']


class BudgetCategorySerializer(serializers.ModelSerializer):
    approved_spend = serializers.SerializerMethodField()
    utilization_percent = serializers.SerializerMethodField()

    class Meta:
        model = BudgetCategory
        fields = [
            'id',
            'code',
            'name',
            'fiscal_year',
            'planned_annual_amount',
            'currency',
            'description',
            'approved_spend',
            'utilization_percent',
        ]

    def get_approved_spend(self, obj) -> float:
        return float(obj.approved_spend)

    def get_utilization_percent(self, obj) -> float:
        return float(obj.utilization_percent)


class ExpenseRecordSerializer(serializers.ModelSerializer):
    category_code = serializers.CharField(source='category.code', read_only=True)
    project_code = serializers.CharField(source='project.code', read_only=True)
    submitted_by_email = serializers.EmailField(source='submitted_by.email', read_only=True)
    approved_by_email = serializers.EmailField(source='approved_by.email', read_only=True)

    class Meta:
        model = ExpenseRecord
        fields = [
            'id',
            'category',
            'category_code',
            'project',
            'project_code',
            'title',
            'vendor',
            'amount',
            'currency',
            'incurred_date',
            'status',
            'submitted_by',
            'submitted_by_email',
            'approved_by',
            'approved_by_email',
            'approved_at',
            'notes',
            'created_at',
        ]
        read_only_fields = ['id', 'status', 'submitted_by', 'approved_by', 'approved_at', 'created_at']

