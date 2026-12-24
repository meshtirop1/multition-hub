"""Django REST Framework API endpoints for Multition Academic Publishing (/api/v1/publishing/)."""

from __future__ import annotations

from django.db.models import Count, Q
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema, extend_schema_field
from rest_framework import permissions, serializers, viewsets
from rest_framework.decorators import api_view, permission_classes
from rest_framework.response import Response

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
from publishing.permissions import (
    is_double_blind_masked_for_user,
    is_publishing_admin,
    is_publishing_editor,
    is_publishing_publisher,
)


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
    authors = ManuscriptAuthorSerializer(source='manuscript.authors', many=True, read_only=True)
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
        request = self.context.get('request')
        if request and is_double_blind_masked_for_user(request.user, obj):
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
    queryset = Journal.objects.filter(is_active=True)
    serializer_class = PublicJournalSerializer
    permission_classes = [permissions.AllowAny]
    lookup_field = 'slug'
    search_fields = ['title', 'code', 'research_scope']


class PublicTemplateViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = (
        JournalAuthorTemplate.objects.filter(is_active=True)
        .filter(Q(is_universal=True) | Q(journal__is_active=True))
        .select_related('journal', 'formatting_rules')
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


class ScopedManuscriptViewSet(viewsets.ReadOnlyModelViewSet):
    serializer_class = ScopedManuscriptSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        if getattr(self, 'swagger_fake_view', False):
            return Manuscript.objects.none()
        user = self.request.user
        base = Manuscript.objects.select_related('journal').prefetch_related('authors', 'versions__verification_reports')
        if is_publishing_admin(user) or is_publishing_editor(user) or is_publishing_publisher(user):
            return base
        return base.filter(
            Q(submitting_author=user)
            | Q(authors__email__iexact=user.email)
            | Q(peer_reviews__reviewer=user)
        ).distinct()


class ScopedPeerReviewViewSet(viewsets.ReadOnlyModelViewSet):
    serializer_class = ScopedPeerReviewSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        if getattr(self, 'swagger_fake_view', False):
            return PeerReview.objects.none()
        user = self.request.user
        base = PeerReview.objects.select_related('manuscript')
        if is_publishing_admin(user) or is_publishing_editor(user):
            return base
        return base.filter(reviewer=user)


@extend_schema(responses={200: OpenApiTypes.OBJECT})
@api_view(['GET'])
@permission_classes([permissions.IsAuthenticated])
def publishing_dashboard_stats_api(request):
    if not (is_publishing_admin(request.user) or is_publishing_editor(request.user) or is_publishing_publisher(request.user)):
        return Response({'detail': 'Editorial, publisher, or administrator role required.'}, status=403)
    counts = {row['status']: row['total'] for row in Manuscript.objects.values('status').annotate(total=Count('id'))}
    providers = [
        {
            'service_type': p.service_type,
            'provider_name': p.provider_name,
            'is_connected': p.is_connected,
            'status': p.connection_label,
        }
        for p in ExternalProviderConfig.objects.all()
    ]
    return Response(
        {
            'journals_active': Journal.objects.filter(is_active=True).count(),
            'manuscripts_total': Manuscript.objects.count(),
            'publications_live': PublicationRecord.objects.filter(is_published=True).count(),
            'status_breakdown': counts,
            'external_providers': providers,
        }
    )
