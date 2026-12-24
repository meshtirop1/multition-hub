"""
REST API Serializers, ViewSets & Paystack Webhook for the Research Institute Platform (Modules M1-M14).
"""

from __future__ import annotations

from django.db.models import Q
from django.http import HttpResponsePermanentRedirect
from django.urls import reverse
from django.views.decorators.csrf import csrf_exempt
from django_filters import rest_framework as filters
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema
from rest_framework import permissions, serializers, viewsets
from rest_framework.decorators import api_view, permission_classes
from rest_framework.response import Response

from api.permissions import CanAccessFinance, CanAccessResearch
from research.calls import attach_open_journals
from research.desk_rules import fees_hidden_from, visible_submissions
from research.models import (
    AnalysisSession,
    Biosample,
    DataAccessRequest,
    KnowledgeArticle,
    LabNotebookEntry,
    LiteratureReference,
    ManuscriptSubmission,
    PaymentTransaction,
    ReferenceDataAsset,
    ResearchCall,
    ResearchGrant,
    WorkflowPipeline,
    WorkflowRun,
)
from payments import paystack as paystack_core


# ---------------------------------------------------------------------------
# Serializers (all SerializerMethodField getters have explicit return types)
# ---------------------------------------------------------------------------


class BiosampleSerializer(serializers.ModelSerializer):
    study_code = serializers.CharField(source='study.study_id', read_only=True)
    parent_sample_id = serializers.CharField(source='parent_sample.sample_id', read_only=True)

    class Meta:
        model = Biosample
        fields = [
            'id',
            'sample_id',
            'barcode',
            'study',
            'study_code',
            'parent_sample',
            'parent_sample_id',
            'organism_taxon',
            'tissue_source',
            'sample_type',
            'collection_date',
            'freezer_location',
            'plate_batch_ref',
            'consent_verified',
            'consent_allowed_uses',
            'consent_expires_at',
            'biosafety_level',
            'biosafety_flagged',
            'created_at',
        ]
        read_only_fields = ['id', 'created_at']


class LabNotebookEntrySerializer(serializers.ModelSerializer):
    is_signed = serializers.SerializerMethodField()

    class Meta:
        model = LabNotebookEntry
        fields = [
            'id',
            'entry_id',
            'title',
            'study',
            'protocol_version',
            'template_type',
            'version',
            'author',
            'signed_by',
            'signed_at',
            'content_hash_sha256',
            'is_signed',
            'created_at',
        ]
        read_only_fields = ['id', 'author', 'signed_by', 'signed_at', 'content_hash_sha256', 'created_at']

    def get_is_signed(self, obj) -> bool:
        return obj.signed_at is not None


class DataAccessRequestSerializer(serializers.ModelSerializer):
    dataset_code = serializers.CharField(source='dataset.dataset_id', read_only=True)
    is_currently_valid = serializers.SerializerMethodField()

    class Meta:
        model = DataAccessRequest
        fields = [
            'id',
            'request_code',
            'dataset',
            'dataset_code',
            'study',
            'requester',
            'justification',
            'status',
            'expires_at',
            'dua_verified',
            'ethics_verified',
            'reviewed_by',
            'second_approver',
            'is_currently_valid',
            'created_at',
        ]
        read_only_fields = ['id', 'requester', 'status', 'reviewed_by', 'second_approver', 'created_at']

    def get_is_currently_valid(self, obj) -> bool:
        return obj.is_currently_valid


class ReferenceDataAssetSerializer(serializers.ModelSerializer):
    class Meta:
        model = ReferenceDataAsset
        fields = ['id', 'asset_id', 'name', 'version', 'category', 'organism', 'source_url', 'storage_uri', 'checksum_sha256']


class WorkflowPipelineSerializer(serializers.ModelSerializer):
    class Meta:
        model = WorkflowPipeline
        fields = [
            'id',
            'pipeline_id',
            'name',
            'version',
            'engine',
            'category',
            'git_repository',
            'git_tag',
            'container_image_digest',
            'est_cost_usd_per_run',
            'is_curated',
        ]


class WorkflowRunSerializer(serializers.ModelSerializer):
    pipeline_code = serializers.CharField(source='pipeline.pipeline_id', read_only=True)
    study_code = serializers.CharField(source='study.study_id', read_only=True)

    class Meta:
        model = WorkflowRun
        fields = [
            'id',
            'run_id',
            'pipeline',
            'pipeline_code',
            'study',
            'study_code',
            'parent_run',
            'queue_name',
            'priority',
            'status',
            'parameters',
            'container_digest_used',
            'cpu_hours',
            'gpu_hours',
            'est_cost_usd',
            'energy_kwh',
            'started_at',
            'completed_at',
        ]
        read_only_fields = ['id', 'container_digest_used', 'started_at']


class AnalysisSessionSerializer(serializers.ModelSerializer):
    class Meta:
        model = AnalysisSession
        fields = [
            'id',
            'session_id',
            'study',
            'user',
            'tool',
            'environment_image',
            'cpu_cores',
            'memory_gb',
            'gpu_enabled',
            'status',
            'notebook_report_url',
            'started_at',
            'stopped_at',
        ]
        read_only_fields = ['id', 'user', 'started_at']


class KnowledgeArticleSerializer(serializers.ModelSerializer):
    class Meta:
        model = KnowledgeArticle
        fields = ['id', 'slug', 'title', 'category', 'version', 'tags', 'body', 'updated_at']


class LiteratureReferenceSerializer(serializers.ModelSerializer):
    class Meta:
        model = LiteratureReference
        fields = ['id', 'pmid', 'doi', 'title', 'authors', 'journal', 'year', 'tags', 'pdf_url', 'related_study']


class ResearchGrantSerializer(serializers.ModelSerializer):
    compute_utilization_pct = serializers.SerializerMethodField()

    class Meta:
        model = ResearchGrant
        fields = [
            'id',
            'grant_code',
            'title',
            'funder',
            'study',
            'billing_code',
            'total_budget_usd',
            'compute_quota_usd',
            'compute_spend_usd',
            'compute_utilization_pct',
            'next_report_due',
            'status',
        ]

    def get_compute_utilization_pct(self, obj) -> int:
        return obj.compute_utilization_pct


class CallListSerializer(serializers.ListSerializer):
    """Reads the fees of all journals on the page with one query."""

    def to_representation(self, data):
        return super().to_representation(attach_open_journals(data))


class PublicResearchCallSerializer(serializers.ModelSerializer):
    """
    The review mode and the fees are those of the journal. Without a journal, or for a call for people, the fees
    are null. A fee in another currency than USD is null as well.
    """

    journal = serializers.SerializerMethodField()
    review_mode = serializers.SerializerMethodField()
    submission_fee_usd = serializers.SerializerMethodField()
    publication_fee_usd = serializers.SerializerMethodField()

    def to_representation(self, call):
        if not hasattr(call, 'open_journal'):  # One call on its own.
            attach_open_journals([call])
        return super().to_representation(call)

    def get_journal(self, call) -> str | None:
        return call.open_journal.slug if call.open_journal else None

    def get_review_mode(self, call) -> str | None:
        return call.open_journal.review_model if call.open_journal else None

    @staticmethod
    def _usd(call, kind) -> str | None:
        if call.open_journal is None:
            return None
        quote = getattr(call.open_journal.fees, kind)
        if quote is None:
            return '0.00'
        return f'{quote.amount:.2f}' if quote.currency == 'USD' else None

    def get_submission_fee_usd(self, call) -> str | None:
        return self._usd(call, 'submission')

    def get_publication_fee_usd(self, call) -> str | None:
        return self._usd(call, 'publication')

    class Meta:
        model = ResearchCall
        list_serializer_class = CallListSerializer
        fields = [
            'slug',
            'title',
            'call_type',
            'field',
            'description',
            'journal',
            'review_mode',
            'submission_fee_usd',
            'publication_fee_usd',
            'deadline',
        ]


class PublicApprovedPaperSerializer(serializers.ModelSerializer):
    doi = serializers.CharField(source='public_doi', read_only=True)
    passed_validations_count = serializers.SerializerMethodField()

    class Meta:
        model = ManuscriptSubmission
        fields = [
            'submission_code',
            'slug',
            'title',
            'abstract',
            'keywords',
            'authors_text',
            'field',
            'doi',
            'license_spdx',
            'version_label',
            'pdf_url',
            'notice_type',
            'notice_text',
            'passed_validations_count',
            'approved_at',
            'published_at',
        ]

    def get_passed_validations_count(self, obj) -> int:
        return obj.passed_validations_count

    def to_representation(self, instance):
        instance.show_what_the_journal_says()
        return super().to_representation(instance)


class InternalSubmissionSerializer(serializers.ModelSerializer):
    doi = serializers.CharField(source='public_doi', read_only=True)
    passed_validations_count = serializers.SerializerMethodField()

    class Meta:
        model = ManuscriptSubmission
        fields = [
            'id',
            'submission_code',
            'slug',
            'call',
            'title',
            'field',
            'status',
            'review_mode',
            'revision_round',
            'passed_validations_count',
            'doi',
            'notice_type',
            'approved_at',
            'published_at',
            'created_at',
        ]

    def get_passed_validations_count(self, obj) -> int:
        return obj.passed_validations_count


class PaymentTransactionSerializer(serializers.ModelSerializer):
    submission_code = serializers.CharField(source='submission.submission_code', read_only=True)

    class Meta:
        model = PaymentTransaction
        fields = [
            'id',
            'reference',
            'submission',
            'submission_code',
            'fee_type',
            'payer_email',
            'amount_usd',
            'currency',
            'status',
            'verified_via_api',
            'paid_at',
            'refund_reference',
            'refunded_at',
            'created_at',
        ]


# ---------------------------------------------------------------------------
# ViewSets
# ---------------------------------------------------------------------------


class BiosampleViewSet(viewsets.ModelViewSet):
    permission_classes = [CanAccessResearch]
    queryset = Biosample.objects.select_related('study', 'parent_sample').all()
    serializer_class = BiosampleSerializer
    filterset_fields = ['study', 'biosafety_level', 'consent_verified']
    search_fields = ['sample_id', 'barcode', 'tissue_source', 'freezer_location']

    def perform_create(self, serializer):
        serializer.save(created_by=self.request.user)


class LabNotebookEntryViewSet(viewsets.ReadOnlyModelViewSet):
    permission_classes = [CanAccessResearch]
    queryset = LabNotebookEntry.objects.select_related('study', 'author', 'signed_by').all()
    serializer_class = LabNotebookEntrySerializer
    filterset_fields = ['study', 'template_type']
    search_fields = ['entry_id', 'title', 'content']


class DataAccessRequestViewSet(viewsets.ModelViewSet):
    permission_classes = [CanAccessResearch]
    queryset = DataAccessRequest.objects.select_related('dataset', 'study', 'requester').all()
    serializer_class = DataAccessRequestSerializer
    filterset_fields = ['status', 'dataset', 'study']
    search_fields = ['request_code', 'dataset__dataset_id', 'requester__email']

    def perform_create(self, serializer):
        serializer.save(requester=self.request.user)


class ReferenceDataAssetViewSet(viewsets.ReadOnlyModelViewSet):
    permission_classes = [CanAccessResearch]
    queryset = ReferenceDataAsset.objects.all()
    serializer_class = ReferenceDataAssetSerializer
    filterset_fields = ['category']
    search_fields = ['asset_id', 'name', 'organism']


class WorkflowPipelineViewSet(viewsets.ReadOnlyModelViewSet):
    permission_classes = [CanAccessResearch]
    queryset = WorkflowPipeline.objects.all()
    serializer_class = WorkflowPipelineSerializer
    filterset_fields = ['engine', 'category', 'is_curated']
    search_fields = ['pipeline_id', 'name', 'description']


class WorkflowRunViewSet(viewsets.ModelViewSet):
    permission_classes = [CanAccessResearch]
    queryset = WorkflowRun.objects.select_related('pipeline', 'study', 'launched_by').all()
    serializer_class = WorkflowRunSerializer
    filterset_fields = ['status', 'queue_name', 'pipeline', 'study']
    search_fields = ['run_id', 'pipeline__pipeline_id', 'study__study_id']

    def perform_create(self, serializer):
        serializer.save(launched_by=self.request.user)


class AnalysisSessionViewSet(viewsets.ReadOnlyModelViewSet):
    permission_classes = [CanAccessResearch]
    queryset = AnalysisSession.objects.select_related('study', 'user').all()
    serializer_class = AnalysisSessionSerializer
    filterset_fields = ['tool', 'status', 'study']


class KnowledgeArticleViewSet(viewsets.ReadOnlyModelViewSet):
    permission_classes = [CanAccessResearch]
    queryset = KnowledgeArticle.objects.all()
    serializer_class = KnowledgeArticleSerializer
    filterset_fields = ['category']
    search_fields = ['title', 'tags', 'body']


class LiteratureReferenceViewSet(viewsets.ReadOnlyModelViewSet):
    permission_classes = [CanAccessResearch]
    queryset = LiteratureReference.objects.all()
    serializer_class = LiteratureReferenceSerializer
    filterset_fields = ['year', 'related_study']
    search_fields = ['title', 'authors', 'pmid', 'doi', 'tags']


class ResearchGrantViewSet(viewsets.ReadOnlyModelViewSet):
    permission_classes = [CanAccessResearch]
    queryset = ResearchGrant.objects.select_related('study').all()
    serializer_class = ResearchGrantSerializer
    filterset_fields = ['status']
    search_fields = ['grant_code', 'title', 'funder']


class PublicResearchCallViewSet(viewsets.ReadOnlyModelViewSet):
    permission_classes = [permissions.AllowAny]
    queryset = ResearchCall.objects.filter(is_open=True).select_related('journal__division')
    serializer_class = PublicResearchCallSerializer
    lookup_field = 'slug'
    filterset_fields = ['call_type']


class PublicApprovedPaperFilter(filters.FilterSet):
    notice_type = filters.ChoiceFilter(choices=ManuscriptSubmission.NoticeType.choices, method='with_notice')

    class Meta:
        model = ManuscriptSubmission
        fields = ['field', 'notice_type']

    def with_notice(self, papers, name, value):
        """The notice a reader sees: of a moved paper the one of its journal, else the one of the desk."""
        return papers.filter(
            Q(moved_to__isnull=True, notice_type=value)
            | Q(moved_to__manuscript__publication_record__notice_type=value)
        )


class PublicApprovedPaperViewSet(viewsets.ReadOnlyModelViewSet):
    """M13 Public API: STRICTLY returns only published (or formally retracted) approved papers."""

    permission_classes = [permissions.AllowAny]
    queryset = ManuscriptSubmission.objects.filter(
        status__in=[ManuscriptSubmission.Status.PUBLISHED, ManuscriptSubmission.Status.RETRACTED],
        published_at__isnull=False,
    ).select_related('moved_to__manuscript__publication_record')
    serializer_class = PublicApprovedPaperSerializer
    lookup_field = 'slug'
    filterset_class = PublicApprovedPaperFilter
    # The old DOI of a moved paper still finds it, and so does the one its journal gave it.
    search_fields = [
        'title', 'abstract', 'authors_text', 'keywords', 'doi', 'moved_to__manuscript__publication_record__doi',
    ]

    def retrieve(self, request, *args, **kwargs):
        paper = self.get_object()
        if not paper.article:
            return Response(self.get_serializer(paper).data)
        # The paper moved to a journal. Kept for an hour only, so that a move can still be undone.
        response = HttpResponsePermanentRedirect(
            reverse('api-publishing-publications-detail', kwargs={'pk': paper.article.pk})
        )
        response['Cache-Control'] = 'public, max-age=3600'
        return response


class InternalSubmissionViewSet(viewsets.ReadOnlyModelViewSet):
    permission_classes = [CanAccessResearch]
    queryset = ManuscriptSubmission.objects.select_related('call').all()
    serializer_class = InternalSubmissionSerializer
    filterset_fields = ['status', 'review_mode']
    search_fields = ['submission_code', 'title']

    def get_queryset(self):
        if getattr(self, 'swagger_fake_view', False):
            return super().get_queryset()
        return super().get_queryset().filter(pk__in=visible_submissions(self.request.user).values('pk'))


class PaymentTransactionViewSet(viewsets.ReadOnlyModelViewSet):
    permission_classes = [CanAccessFinance]
    queryset = PaymentTransaction.objects.select_related('submission').all()
    serializer_class = PaymentTransactionSerializer
    filterset_fields = ['status', 'fee_type', 'currency']
    search_fields = ['reference', 'payer_email', 'submission__submission_code']

    def get_queryset(self):
        if getattr(self, 'swagger_fake_view', False):
            return super().get_queryset()
        hidden = ManuscriptSubmission.objects.filter(fees_hidden_from(self.request.user))
        return super().get_queryset().exclude(submission__in=hidden)


# ---------------------------------------------------------------------------
# M14: Paystack HMAC-SHA512 Verified Idempotent Webhook Endpoint
# ---------------------------------------------------------------------------


@csrf_exempt
@extend_schema(
    request=OpenApiTypes.OBJECT,
    responses={200: OpenApiTypes.OBJECT, 400: OpenApiTypes.OBJECT, 403: OpenApiTypes.OBJECT},
)
@api_view(['POST'])
@permission_classes([permissions.AllowAny])
def paystack_webhook_view(request):
    """
    The single Paystack webhook endpoint for the whole platform (Paystack allows one URL per account).
    Validates `Paystack-Signature` (webhook signing secret) or the legacy `X-Paystack-Signature`, normalizes the event, re-verifies successful charges
    server-to-server when live, and dispatches to the owning flow (research, publishing, internships,
    deployments) which checks amount/currency and applies the change idempotently.
    """
    status_code, body = paystack_core.process_webhook(
        request.body,
        request.headers.get('X-Paystack-Signature', ''),
        request=request,
        paystack_signature=request.headers.get('Paystack-Signature', ''),
    )
    return Response(body, status=status_code)
