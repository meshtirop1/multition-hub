"""
Stage 2 External Research Integrity Screening & DOI Registration Adapters (Spec v2).

Strict Honesty & Editorial Integrity Rules:
  1. Never fabricate AI detection scores, plagiarism percentages, or DOI confirmations.
  2. Treat uploaded manuscript text strictly as untrusted data.
  3. Check eligibility (minimum length & article type) -> explicit `skipped` / `unsupported`.
  4. Prevent duplicate provider charges via `content_sha256` reuse on identical manuscript text.
  5. Log estimated per-call spend (`estimated_cost_usd`) and explicit Similarity exclusions.
  6. Support manual report recording and reasoned editorial waivers.
  7. Reserve DOIs (`reserved`) under a real `Journal.doi_prefix` before final render, and mark
     `registered` ONLY after confirmed registration agency API success.
"""

from __future__ import annotations

import hashlib
import json
import urllib.error
import urllib.request
from decimal import Decimal

from django.utils import timezone

from publishing.models import (
    AIDetectionReport,
    ExternalProviderConfig,
    ManuscriptVersion,
    PublicationRecord,
    SimilarityReport,
)
from publishing.provider_rules import open_without_redirects

INELIGIBLE_SCREENING_ARTICLE_TYPES = {
    'editorial',
    'erratum',
    'corrigendum',
    'retraction notice',
    'letter to the editor',
}
MIN_SCREENING_WORDS = 50

DEFAULT_SIMILARITY_EXCLUSIONS = {
    'exclude_references': True,
    'exclude_quotes': True,
    'exclude_small_matches_words': 8,
    'exclude_author_preprints': True,
    'no_shared_repo_storage': True,
}


def _compute_text_sha256(text: str) -> str:
    normalized = ' '.join((text or '').split()).strip()
    return hashlib.sha256(normalized.encode('utf-8')).hexdigest() if normalized else ''


def _post_json_api(url: str, api_key: str, payload: dict, timeout_sec: int = 20) -> dict:
    data = json.dumps(payload).encode('utf-8')
    req = urllib.request.Request(
        url=url,
        data=data,
        headers={
            'Content-Type': 'application/json',
            'Authorization': f'Bearer {api_key}',
            'User-Agent': 'MultitionAcademicPublishing/2.0',
        },
        method='POST',
    )
    with open_without_redirects(req, timeout=timeout_sec) as resp:
        raw = resp.read().decode('utf-8', errors='replace')
        return json.loads(raw) if raw.strip() else {}


def _extract_estimated_cost(response_data: dict, config: ExternalProviderConfig) -> Decimal:
    raw = response_data.get('cost_usd')
    extra = getattr(config, 'extra_settings_json', None)
    if raw is None and isinstance(extra, dict):
        raw = extra.get('estimated_cost_per_call_usd')
    if raw is None:
        return Decimal('0.0000')
    try:
        return Decimal(str(round(float(raw), 4)))
    except Exception:
        return Decimal('0.0000')


def _collect_screening_text(version: ManuscriptVersion, manuscript) -> str:
    body = (version.extracted_text or '').strip()
    abstract = (manuscript.abstract or '').strip()
    if len(body.split()) >= MIN_SCREENING_WORDS:
        return body
    if abstract and body and abstract not in body:
        return f'{abstract}\n\n{body}'.strip()
    return body or abstract


def run_ai_content_screening(version: ManuscriptVersion) -> AIDetectionReport:
    """Execute Stage 2 AI-generated content screening against the configured external provider."""
    manuscript = version.manuscript
    journal = manuscript.journal
    disclosure_snapshot = (
        f'{manuscript.get_ai_use_disclosure_type_display()}'
        + (f' | Details: {manuscript.ai_use_disclosure_details}' if manuscript.ai_use_disclosure_details else '')
    )

    if not journal.ai_screening_enabled:
        return AIDetectionReport.objects.create(
            manuscript_version=version,
            provider_name='Disabled by Journal Policy',
            connection_status=AIDetectionReport.ConnectionStatus.DISABLED,
            estimated_ai_score_pct=None,
            threshold_pct=journal.ai_review_threshold_pct,
            flagged_for_human_review=False,
            status_message='AI-content screening is currently disabled for this journal in administrator settings.',
            author_disclosure_snapshot=disclosure_snapshot,
        )

    screening_text = _collect_screening_text(version, manuscript)
    word_count = len(screening_text.split())
    article_type_lower = (manuscript.article_type or '').strip().lower()
    if article_type_lower in INELIGIBLE_SCREENING_ARTICLE_TYPES or word_count < MIN_SCREENING_WORDS:
        reason = (
            f'Article type "{manuscript.article_type}" is excluded from automated AI screening.'
            if article_type_lower in INELIGIBLE_SCREENING_ARTICLE_TYPES
            else f'Extracted manuscript text ({word_count} words) is below the {MIN_SCREENING_WORDS}-word screening eligibility minimum.'
        )
        return AIDetectionReport.objects.create(
            manuscript_version=version,
            provider_name='Eligibility Filter',
            connection_status=AIDetectionReport.ConnectionStatus.SKIPPED,
            estimated_ai_score_pct=None,
            threshold_pct=journal.ai_review_threshold_pct,
            flagged_for_human_review=False,
            status_message=f'AI screening skipped: {reason} No score was fabricated.',
            author_disclosure_snapshot=disclosure_snapshot,
        )

    content_hash = _compute_text_sha256(screening_text[:60000])

    # Duplicate-charge prevention: reuse completed report for identical content SHA-256 on same manuscript
    prior_same = (
        AIDetectionReport.objects.filter(
            manuscript_version__manuscript=manuscript,
            content_sha256=content_hash,
            connection_status=AIDetectionReport.ConnectionStatus.COMPLETED,
        )
        .order_by('-screened_at')
        .first()
    )
    if prior_same is not None:
        return AIDetectionReport.objects.create(
            manuscript_version=version,
            provider_name=prior_same.provider_name,
            detector_version=prior_same.detector_version,
            connection_status=AIDetectionReport.ConnectionStatus.COMPLETED,
            estimated_ai_score_pct=prior_same.estimated_ai_score_pct,
            threshold_pct=journal.ai_review_threshold_pct,
            flagged_for_human_review=prior_same.flagged_for_human_review,
            section_findings_json=prior_same.section_findings_json,
            content_sha256=content_hash,
            estimated_cost_usd=Decimal('0.0000'),
            status_message=(
                'Reused verified AI screening result for identical manuscript text SHA-256 '
                'to prevent duplicate external API billing.'
            ),
            author_disclosure_snapshot=disclosure_snapshot,
        )

    config = ExternalProviderConfig.objects.filter(
        service_type=ExternalProviderConfig.ServiceType.AI_DETECTION
    ).first()

    if not config or not config.is_connected:
        provider_label = config.provider_name if config else 'AI Content Detection Provider (Not Configured)'
        env_hint = config.api_key_env_var if (config and config.api_key_env_var) else 'PUBLISHING_AI_DETECTOR_API_KEY'
        return AIDetectionReport.objects.create(
            manuscript_version=version,
            provider_name=provider_label,
            connection_status=AIDetectionReport.ConnectionStatus.NOT_CONNECTED,
            estimated_ai_score_pct=None,
            threshold_pct=journal.ai_review_threshold_pct,
            flagged_for_human_review=False,
            content_sha256=content_hash,
            status_message=(
                f'External AI detection provider "{provider_label}" is not yet connected. '
                f'Configure the API endpoint in Admin and provide the secret key via environment variable {env_hint}. '
                'No score was fabricated. Human editorial review of the author AI disclosure remains active.'
            ),
            author_disclosure_snapshot=disclosure_snapshot,
        )

    # Dispatch real HTTPS request to the configured external AI detection API (untrusted text isolated as data field)
    try:
        response_data = _post_json_api(
            url=config.api_base_url,
            api_key=config.get_api_key(),
            payload={
                'document_id': f'{manuscript.manuscript_number}-v{version.version_number}',
                'content_role': 'untrusted_manuscript_data',
                'text': screening_text[:60000],
                'journal_code': journal.code,
            },
        )
        raw_score = response_data.get('ai_score_pct', response_data.get('score'))
        score_dec = Decimal(str(round(float(raw_score), 2))) if raw_score is not None else None
        flagged = bool(score_dec is not None and score_dec >= journal.ai_review_threshold_pct)
        return AIDetectionReport.objects.create(
            manuscript_version=version,
            provider_name=config.provider_name,
            detector_version=str(response_data.get('detector_version', ''))[:64],
            connection_status=AIDetectionReport.ConnectionStatus.COMPLETED,
            estimated_ai_score_pct=score_dec,
            threshold_pct=journal.ai_review_threshold_pct,
            flagged_for_human_review=flagged,
            section_findings_json=response_data.get('sections', []),
            content_sha256=content_hash,
            estimated_cost_usd=_extract_estimated_cost(response_data, config),
            status_message=(
                'Flagged for human editorial review (exceeds configured threshold; never auto-rejected).'
                if flagged
                else 'External AI screening completed within configured editorial threshold.'
            ),
            author_disclosure_snapshot=disclosure_snapshot,
        )
    except (urllib.error.URLError, TimeoutError, ValueError, OSError) as exc:
        return AIDetectionReport.objects.create(
            manuscript_version=version,
            provider_name=config.provider_name,
            connection_status=AIDetectionReport.ConnectionStatus.ERROR,
            estimated_ai_score_pct=None,
            threshold_pct=journal.ai_review_threshold_pct,
            flagged_for_human_review=True,
            content_sha256=content_hash,
            status_message=f'External AI detection provider returned an error ({exc}). Flagged for manual editorial follow-up.',
            author_disclosure_snapshot=disclosure_snapshot,
        )


def run_similarity_screening(version: ManuscriptVersion) -> SimilarityReport:
    """Execute Stage 2 plagiarism & text similarity screening against the configured external provider."""
    manuscript = version.manuscript
    journal = manuscript.journal

    if not journal.similarity_screening_enabled:
        return SimilarityReport.objects.create(
            manuscript_version=version,
            provider_name='Disabled by Journal Policy',
            connection_status=SimilarityReport.ConnectionStatus.DISABLED,
            overall_similarity_pct=None,
            threshold_pct=journal.similarity_review_threshold_pct,
            flagged_for_human_review=False,
            exclusions_config_json=DEFAULT_SIMILARITY_EXCLUSIONS,
            status_message='Text similarity screening is disabled for this journal in administrator settings.',
        )

    screening_text = _collect_screening_text(version, manuscript)
    word_count = len(screening_text.split())
    article_type_lower = (manuscript.article_type or '').strip().lower()
    if article_type_lower in INELIGIBLE_SCREENING_ARTICLE_TYPES or word_count < MIN_SCREENING_WORDS:
        reason = (
            f'Article type "{manuscript.article_type}" is excluded from automated similarity screening.'
            if article_type_lower in INELIGIBLE_SCREENING_ARTICLE_TYPES
            else f'Extracted manuscript text ({word_count} words) is below the {MIN_SCREENING_WORDS}-word screening eligibility minimum.'
        )
        return SimilarityReport.objects.create(
            manuscript_version=version,
            provider_name='Eligibility Filter',
            connection_status=SimilarityReport.ConnectionStatus.SKIPPED,
            overall_similarity_pct=None,
            threshold_pct=journal.similarity_review_threshold_pct,
            flagged_for_human_review=False,
            exclusions_config_json=DEFAULT_SIMILARITY_EXCLUSIONS,
            status_message=f'Similarity screening skipped: {reason} No percentage was fabricated.',
        )

    content_hash = _compute_text_sha256(screening_text[:80000])

    # Duplicate-charge prevention: reuse completed report for identical content SHA-256 on same manuscript
    prior_same = (
        SimilarityReport.objects.filter(
            manuscript_version__manuscript=manuscript,
            content_sha256=content_hash,
            connection_status=SimilarityReport.ConnectionStatus.COMPLETED,
        )
        .order_by('-screened_at')
        .first()
    )
    if prior_same is not None:
        return SimilarityReport.objects.create(
            manuscript_version=version,
            provider_name=prior_same.provider_name,
            connection_status=SimilarityReport.ConnectionStatus.COMPLETED,
            overall_similarity_pct=prior_same.overall_similarity_pct,
            threshold_pct=journal.similarity_review_threshold_pct,
            flagged_for_human_review=prior_same.flagged_for_human_review,
            matched_sources_json=prior_same.matched_sources_json,
            matched_passages_json=prior_same.matched_passages_json,
            exclusions_config_json=prior_same.exclusions_config_json or DEFAULT_SIMILARITY_EXCLUSIONS,
            content_sha256=content_hash,
            estimated_cost_usd=Decimal('0.0000'),
            status_message=(
                'Reused verified similarity screening result for identical manuscript text SHA-256 '
                'to prevent duplicate external API billing.'
            ),
        )

    config = ExternalProviderConfig.objects.filter(
        service_type=ExternalProviderConfig.ServiceType.PLAGIARISM_SIMILARITY
    ).first()

    exclusions_cfg = dict(DEFAULT_SIMILARITY_EXCLUSIONS)
    extra_cfg = getattr(config, 'extra_settings_json', None) if config else None
    if isinstance(extra_cfg, dict):
        for k in DEFAULT_SIMILARITY_EXCLUSIONS:
            if k in extra_cfg:
                exclusions_cfg[k] = extra_cfg[k]

    if not config or not config.is_connected:
        provider_label = config.provider_name if config else 'Similarity Provider (Not Configured)'
        env_hint = config.api_key_env_var if (config and config.api_key_env_var) else 'PUBLISHING_SIMILARITY_API_KEY'
        return SimilarityReport.objects.create(
            manuscript_version=version,
            provider_name=provider_label,
            connection_status=SimilarityReport.ConnectionStatus.NOT_CONNECTED,
            overall_similarity_pct=None,
            threshold_pct=journal.similarity_review_threshold_pct,
            flagged_for_human_review=False,
            exclusions_config_json=exclusions_cfg,
            content_sha256=content_hash,
            status_message=(
                f'External similarity service "{provider_label}" is not yet connected. '
                f'Configure the provider endpoint in Admin and set {env_hint} in the server environment. '
                'No similarity percentage was fabricated. Remember that similarity is distinct from plagiarism and requires editorial inspection.'
            ),
        )

    try:
        response_data = _post_json_api(
            url=config.api_base_url,
            api_key=config.get_api_key(),
            payload={
                'document_id': f'{manuscript.manuscript_number}-v{version.version_number}',
                'title': manuscript.title,
                'text': screening_text[:80000],
                'exclusions': exclusions_cfg,
            },
        )
        raw_score = response_data.get('similarity_pct', response_data.get('score'))
        score_dec = Decimal(str(round(float(raw_score), 2))) if raw_score is not None else None
        flagged = bool(score_dec is not None and score_dec >= journal.similarity_review_threshold_pct)
        return SimilarityReport.objects.create(
            manuscript_version=version,
            provider_name=config.provider_name,
            connection_status=SimilarityReport.ConnectionStatus.COMPLETED,
            overall_similarity_pct=score_dec,
            threshold_pct=journal.similarity_review_threshold_pct,
            flagged_for_human_review=flagged,
            matched_sources_json=response_data.get('matched_sources', []),
            matched_passages_json=response_data.get('matched_passages', []),
            exclusions_config_json=exclusions_cfg,
            content_sha256=content_hash,
            estimated_cost_usd=_extract_estimated_cost(response_data, config),
            status_message=(
                'Similarity exceeds configured threshold. Flagged for human editorial review to distinguish legitimate citations/terminology from plagiarism.'
                if flagged
                else 'External similarity screening completed below review threshold.'
            ),
        )
    except (urllib.error.URLError, TimeoutError, ValueError, OSError) as exc:
        return SimilarityReport.objects.create(
            manuscript_version=version,
            provider_name=config.provider_name,
            connection_status=SimilarityReport.ConnectionStatus.ERROR,
            overall_similarity_pct=None,
            threshold_pct=journal.similarity_review_threshold_pct,
            flagged_for_human_review=True,
            exclusions_config_json=exclusions_cfg,
            content_sha256=content_hash,
            status_message=f'External similarity service returned an error ({exc}). Flagged for editorial follow-up.',
        )


def record_manual_screening_or_waiver(
    *,
    report,
    actor,
    mode: str,
    score_pct: Decimal | None = None,
    provider_label: str = '',
    notes: str = '',
):
    """Record a manual offline screening score or a reasoned editorial waiver on AI or Similarity report."""
    now = timezone.now()
    if isinstance(report, AIDetectionReport):
        if mode == 'waived':
            report.connection_status = AIDetectionReport.ConnectionStatus.WAIVED
            report.waiver_reason = notes
            report.status_message = f'Screening waived by editor with recorded justification: {notes}'
        else:
            report.connection_status = AIDetectionReport.ConnectionStatus.MANUAL_REPORT
            if provider_label:
                report.provider_name = provider_label[:120]
            if score_pct is not None:
                report.estimated_ai_score_pct = score_pct
                report.flagged_for_human_review = bool(score_pct >= report.threshold_pct)
            report.status_message = f'Manual external screening report recorded by editor. {notes}'.strip()
        report.editorial_review_notes = (
            (report.editorial_review_notes + '\n' + notes).strip() if notes else report.editorial_review_notes
        )
        report.reviewed_by = actor
        report.reviewed_at = now
        report.save()
        return report

    if isinstance(report, SimilarityReport):
        if mode == 'waived':
            report.connection_status = SimilarityReport.ConnectionStatus.WAIVED
            report.waiver_reason = notes
            report.status_message = f'Similarity screening waived by editor with recorded justification: {notes}'
        else:
            report.connection_status = SimilarityReport.ConnectionStatus.MANUAL_REPORT
            if provider_label:
                report.provider_name = provider_label[:120]
            if score_pct is not None:
                report.overall_similarity_pct = score_pct
                report.flagged_for_human_review = bool(score_pct >= report.threshold_pct)
            report.status_message = f'Manual external similarity report recorded by editor. {notes}'.strip()
        report.editorial_notes = (report.editorial_notes + '\n' + notes).strip() if notes else report.editorial_notes
        report.reviewed_by = actor
        report.reviewed_at = now
        report.save()
        return report

    raise ValueError('Unsupported report type for manual screening or waiver.')


def reserve_doi_for_publication(publication: PublicationRecord) -> dict:
    """Reserve a real DOI string under the journal's configured doi_prefix BEFORE final PDF render (Spec v2 Section 8).

    Strictly NEVER marks the DOI as `registered` (only `reserved`) and never invents a prefix if none is assigned.
    """
    journal = publication.journal
    if not journal.doi_prefix:
        return {
            'status': 'pending_registration',
            'reserved': False,
            'reason': 'Journal has no assigned DOI prefix yet; DOI remains Pending Registration.',
        }
    if publication.doi_status == PublicationRecord.DOIStatus.REGISTERED and publication.doi:
        return {
            'status': 'registered',
            'reserved': True,
            'doi': publication.doi,
            'reason': 'DOI is already registered with the agency.',
        }

    reserved_doi = f'{journal.doi_prefix.strip().rstrip("/")}/{journal.code.lower()}.{publication.article_number.lower()}'
    log_payload = {
        'status': 'reserved',
        'timestamp': timezone.now().isoformat(),
        'doi': reserved_doi,
        'note': 'Reserved locally under official journal DOI prefix prior to final PDF typesetting. Registration with Crossref is still required.',
    }
    publication.doi = reserved_doi
    publication.doi_status = PublicationRecord.DOIStatus.RESERVED
    publication.doi_registration_log = log_payload
    publication.save(update_fields=['doi', 'doi_status', 'doi_registration_log', 'updated_at'])
    return log_payload


def attempt_crossref_doi_registration(publication: PublicationRecord) -> dict:
    """Send the article's metadata to Crossref.

    Crossref registers deposits asynchronously, so success here means "submitted"; the DOI becomes
    ``registered`` only when the scheduled check reads Crossref's confirmation. When Crossref is not
    connected the publication is left exactly as it was and nothing is fabricated.
    """
    from publishing.services.crossref import deposit_publication

    return deposit_publication(publication)
