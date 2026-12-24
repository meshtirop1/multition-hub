"""Django REST Framework API endpoints for Multition Academic Publishing (/api/v1/publishing/)."""

from __future__ import annotations

from django.db.models import Case, Count, Q, Value, When
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema, extend_schema_field
from rest_framework import permissions, serializers, viewsets
from rest_framework.decorators import api_view, permission_classes
from rest_framework.response import Response

from accounts.access import NOTHING, access_rule, allowed, can, can_anywhere
from accounts.audit import log_audit_event
from publishing.access_rules import HANDLE_PAPER, OPEN_PAPER, PRODUCE_PAPER, VIEW_REPORTS
from publishing.models import (
    ExternalProviderConfig,
    Journal,
    JournalAuthorTemplate,
    Manuscript,
    ManuscriptAuthor,
    PeerReview,
    PublicationRecord,
    TemplateFormattingRule,
)
from publishing.permissions import author_names_visible


class TemplateFormattingRuleSerializer(serializers.ModelSerializer):
    class Meta:
        model = TemplateFormattingRule
        fields = [
            'paper_size',
            'margin_top_cm',
            'margin_bottom_cm',
            'margin_left_cm',
            'margin_right_cm',
            'columns_count',
            'allowed_font_families',
            'body_font_size_pt',
            'title_font_size_pt',
            'heading1_font_size_pt',
            'line_spacing',
            'citation_style',
            'min_references_count',
            'required_sections',
            'min_image_dpi',
        ]


class PublicJournalSerializer(serializers.ModelSerializer):
    class Meta:
        model = Journal
        fields = [
            'id',
            'code',
            'slug',
            'title',
            'short_title',
            'tagline',
            'description',
            'research_scope',
            'issn_print',
            'issn_electronic',
            'publication_frequency',
            'review_model',
            'citation_style',
            'is_featured',
        ]


class PublicTemplateSerializer(serializers.ModelSerializer):
    journal_code = serializers.CharField(source='scope_code', read_only=True)
    journal_title = serializers.CharField(source='scope_title', read_only=True)
    formatting_rules = TemplateFormattingRuleSerializer(read_only=True)

    class Meta:
        model = JournalAuthorTemplate
        fields = [
            'id',
            'is_universal',
            'journal_code',
            'journal_title',
            'version_label',
            'title',
            'description',
            'published_at',
            'formatting_rules',
        ]


class ManuscriptAuthorSerializer(serializers.ModelSerializer):
    class Meta:
        model = ManuscriptAuthor
        fields = ['order', 'full_name', 'department', 'affiliation', 'city', 'country', 'orcid', 'is_corresponding']


class PublicPublicationSerializer(serializers.ModelSerializer):
    title = serializers.CharField(source='manuscript.title', read_only=True)
    slug = serializers.CharField(source='manuscript.slug', read_only=True)
    abstract = serializers.CharField(source='manuscript.abstract', read_only=True)
    keywords = serializers.CharField(source='manuscript.keywords', read_only=True)
    journal_code = serializers.CharField(source='journal.code', read_only=True)
    journal_title = serializers.CharField(source='journal.title', read_only=True)
    authors = ManuscriptAuthorSerializer(source='manuscript.credited_authors', many=True, read_only=True)
    display_doi = serializers.CharField(read_only=True)

    class Meta:
        model = PublicationRecord
        fields = [
            'id',
            'article_number',
            'slug',
            'title',
            'abstract',
            'keywords',
            'journal_code',
            'journal_title',
            'volume',
            'issue',
            'page_range',
            'publication_date',
            'doi',
            'doi_status',
            'display_doi',
            'notice_type',
            'notice_text',
            'authors',
        ]


class ScopedManuscriptSerializer(serializers.ModelSerializer):
    journal_code = serializers.CharField(source='journal.code', read_only=True)
    authors = serializers.SerializerMethodField()
    latest_compliance_pct = serializers.SerializerMethodField()

    class Meta:
        model = Manuscript
        fields = [
            'id',
            'manuscript_number',
            'journal_code',
            'title',
            'status',
            'current_version_number',
            'submitted_at',
            'updated_at',
            'authors',
            'latest_compliance_pct',
        ]

    @extend_schema_field(ManuscriptAuthorSerializer(many=True))
    def get_authors(self, obj) -> list[dict]:
        if not obj.shows_authors:
            return [{'full_name': 'Anonymized (Double-Blind Review)'}]
        return ManuscriptAuthorSerializer(obj.authors.all(), many=True).data

    @extend_schema_field(OpenApiTypes.FLOAT)
    def get_latest_compliance_pct(self, obj) -> float | None:
        rep = obj.latest_verification_report
        return float(rep.compliance_score_pct) if rep else None


class ScopedPeerReviewSerializer(serializers.ModelSerializer):
    manuscript_number = serializers.CharField(source='manuscript.manuscript_number', read_only=True)
    manuscript_title = serializers.CharField(source='manuscript.title', read_only=True)

    class Meta:
        model = PeerReview
        fields = [
            'id',
            'manuscript_number',
            'manuscript_title',
            'round_number',
            'status',
            'recommendation',
            'score_originality',
            'score_methodology',
            'score_clarity',
            'score_significance',
            'due_date',
            'completed_at',
        ]


class PublicJournalViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = Journal.objects.public()
    serializer_class = PublicJournalSerializer
    permission_classes = [permissions.AllowAny]
    lookup_field = 'slug'
    search_fields = ['title', 'code', 'research_scope']


class PublicTemplateViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = (
        JournalAuthorTemplate.objects.public().select_related('journal', 'formatting_rules')
    )
    serializer_class = PublicTemplateSerializer
    permission_classes = [permissions.AllowAny]


class PublicPublicationViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = (
        PublicationRecord.objects.filter(is_published=True)
        .select_related('manuscript', 'journal')
        .prefetch_related('manuscript__authors')
    )
    serializer_class = PublicPublicationSerializer
    permission_classes = [permissions.AllowAny]
    search_fields = ['manuscript__title', 'manuscript__abstract', 'manuscript__keywords', 'doi', 'article_number']


class RecordsSuperuserVisits:
    """One record opened only because the caller is a superuser leaves a trace, as on the portal pages."""

    def retrieve(self, request, *args, **kwargs):
        response = super().retrieve(request, *args, **kwargs)
        if request.user.is_superuser:
            record = self.get_queryset().filter(pk=kwargs['pk'])
            if not self.open_without_superuser(record).exists():
                paper = record.get()
                paper = getattr(paper, 'manuscript', paper)
                log_audit_event(
                    action='superuser.opened',
                    resource_type='manuscript',
                    resource_id=paper.manuscript_number,
                    request=request,
                    metadata={'path': request.path},
                )
        return response


class ScopedManuscriptViewSet(RecordsSuperuserVisits, viewsets.ReadOnlyModelViewSet):
    serializer_class = ScopedManuscriptSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        if getattr(self, 'swagger_fake_view', False):
            return Manuscript.objects.none()
        user = self.request.user
        papers = Manuscript.objects.select_related('journal').prefetch_related('authors', 'versions__verification_reports')
        return allowed(user, OPEN_PAPER, papers).annotate(
            shows_authors=Case(When(author_names_visible(user), then=Value(True)), default=Value(False))
        )

    def open_without_superuser(self, papers):
        return allowed(self.request.user, OPEN_PAPER, papers, superuser_counts=False)


class ScopedPeerReviewViewSet(RecordsSuperuserVisits, viewsets.ReadOnlyModelViewSet):
    serializer_class = ScopedPeerReviewSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        if getattr(self, 'swagger_fake_view', False):
            return PeerReview.objects.none()
        return self._readable(PeerReview.objects.select_related('manuscript'))

    def open_without_superuser(self, reviews):
        return self._readable(reviews, superuser_counts=False)

    def _readable(self, reviews, **options):
        """The caller's own reviews, and those of papers they handle as an editor."""
        user = self.request.user
        return reviews.filter(Q(reviewer=user) | access_rule(user, HANDLE_PAPER, PeerReview, **options))


@extend_schema(responses={200: OpenApiTypes.OBJECT})
@api_view(['GET'])
@permission_classes([permissions.IsAuthenticated])
def publishing_dashboard_stats_api(request):
    user = request.user
    actions = (HANDLE_PAPER, PRODUCE_PAPER, VIEW_REPORTS)
    if not any(can_anywhere(user, action) for action in actions):
        return Response({'detail': 'Editorial, publisher, or administrator role required.'}, status=403)
    rule = NOTHING
    for action in actions:
        rule |= access_rule(user, action, Manuscript)
    papers = Manuscript.objects.filter(rule)
    counts = {row['status']: row['total'] for row in papers.order_by().values('status').annotate(total=Count('id'))}
    journals = NOTHING
    for action in actions:
        journals |= access_rule(user, action, Journal)
    journals = Journal.objects.filter(journals)
    providers = [
        {
            'service_type': p.service_type,
            'provider_name': p.provider_name,
            'is_connected': p.is_connected,
            'status': p.connection_label,
        }
        for p in ExternalProviderConfig.objects.all()
    ] if can(user, VIEW_REPORTS) else []
    return Response(
        {
            'journals_active': journals.filter(is_active=True).count(),
            'manuscripts_total': sum(counts.values()),
            'publications_live': PublicationRecord.objects.filter(is_published=True, manuscript__journal__in=journals).count(),
            'status_breakdown': counts,
            'external_providers': providers,
        }
    )
