"""
RBAC-Safe Grounded Research Assistant (Module M8).

Security & Scientific Integrity Rules (Spec Section 3.M8 & Section 6):
- Never leaks `controlled` or `restricted` dataset metadata/details unless the asking user
  owns the dataset OR holds a currently valid (approved, non-expired) DataAccessRequest.
- Every answer cites the exact internal institute sources (Knowledge Articles, Literature
  References, Workflow Pipelines, Research Studies, or permitted Datasets).
- Every scientific/clinical response is clearly labelled as an "Unverified Research Suggestion".
- Every query and grounded response is recorded in `AssistantQueryLog` for audit & flagging.
"""

from __future__ import annotations

import re

from django.db.models import Q
from django.urls import reverse
from django.utils import timezone

from research.models import (
    AssistantQueryLog,
    DataAccessRequest,
    Dataset,
    KnowledgeArticle,
    LiteratureReference,
    ResearchStudy,
    WorkflowPipeline,
)

STOPWORDS = {
    'the', 'and', 'for', 'with', 'that', 'this', 'from', 'what', 'which', 'how',
    'are', 'about', 'can', 'does', 'into', 'our', 'use', 'using', 'used', 'show',
    'tell', 'list', 'find', 'any', 'all', 'have', 'has', 'was', 'were', 'when',
}

UNVERIFIED_BANNER = (
    'Unverified Research Suggestion: grounded in internal institute records below. '
    'Verify against primary SOPs, ethics approvals, and peer-reviewed sources before experimental or clinical use.'
)


def _tokenize(query: str) -> list[str]:
    tokens = re.findall(r'[a-z0-9\-_]{3,}', (query or '').lower())
    filtered = [t for t in tokens if t not in STOPWORDS]
    return list(dict.fromkeys(filtered))[:12]


def _score_text(text: str, tokens: list[str]) -> int:
    low = (text or '').lower()
    return sum(2 if f' {tok} ' in f' {low} ' else (1 if tok in low else 0) for tok in tokens)


def get_permitted_datasets_for_user(user):
    """
    Strictly enforce M1/M8 controlled-data rule:
    Even staff/admins do NOT bypass controlled-data isolation in the AI assistant unless they
    own the dataset or hold an approved, non-expired DataAccessRequest.
    """
    today = timezone.localdate()
    approved_ids = DataAccessRequest.objects.filter(
        requester=user,
        status=DataAccessRequest.Status.APPROVED,
        expires_at__gte=today,
    ).values_list('dataset_id', flat=True)

    return Dataset.objects.filter(
        Q(access_class__in=[Dataset.AccessClass.PUBLIC_BENCHMARK, Dataset.AccessClass.INTERNAL])
        | Q(data_owner=user)
        | Q(id__in=approved_ids)
    ).distinct()


def answer_research_query(user, query_text: str) -> AssistantQueryLog:
    """Search permitted institute records, synthesize a grounded summary with citations, and log it."""
    tokens = _tokenize(query_text)
    candidates: list[dict] = []

    # 1. Knowledge Wiki Articles (Protocols, SOPs, Policies)
    for art in KnowledgeArticle.objects.all():
        score = _score_text(f'{art.title} {art.tags} {art.body}', tokens)
        if score > 0:
            snippet = art.body.strip().replace('\n', ' ')[:220]
            candidates.append(
                {
                    'score': score + 1,
                    'source_type': f'Wiki · {art.get_category_display()}',
                    'title': f'{art.title} ({art.version})',
                    'url': f"{reverse('research:knowledge_hub')}#article-{art.slug}",
                    'snippet': snippet,
                }
            )

    # 2. Literature Library
    for ref in LiteratureReference.objects.all():
        score = _score_text(f'{ref.title} {ref.authors} {ref.tags} {ref.abstract}', tokens)
        if score > 0:
            snippet = (ref.abstract or f'{ref.authors} ({ref.year}) - {ref.journal}')[:220]
            candidates.append(
                {
                    'score': score,
                    'source_type': f'Literature ({ref.year})',
                    'title': ref.title,
                    'url': f"{reverse('research:knowledge_hub')}#lit-{ref.id}",
                    'snippet': snippet,
                }
            )

    # 3. Curated Workflow Pipelines
    for pipe in WorkflowPipeline.objects.all():
        score = _score_text(f'{pipe.pipeline_id} {pipe.name} {pipe.engine} {pipe.category} {pipe.description}', tokens)
        if score > 0:
            candidates.append(
                {
                    'score': score,
                    'source_type': f'Pipeline · {pipe.get_engine_display()}',
                    'title': f'{pipe.pipeline_id}: {pipe.name} v{pipe.version}',
                    'url': reverse('research:pipelines_hub'),
                    'snippet': pipe.description[:220],
                }
            )

    # 4. Research Studies
    for study in ResearchStudy.objects.all():
        score = _score_text(f'{study.study_id} {study.title} {study.product_line} {study.objective}', tokens)
        if score > 0:
            candidates.append(
                {
                    'score': score,
                    'source_type': 'Study Registry',
                    'title': f'{study.study_id}: {study.title}',
                    'url': study.get_absolute_url(),
                    'snippet': study.objective[:220],
                }
            )

    # 5. Permitted Datasets ONLY (strict controlled/restricted data isolation!)
    for ds in get_permitted_datasets_for_user(user):
        score = _score_text(f'{ds.dataset_id} {ds.name} {ds.modality} {ds.assay_type} {ds.tags} {ds.provenance_notes}', tokens)
        if score > 0:
            candidates.append(
                {
                    'score': score,
                    'source_type': f'Dataset ({ds.get_access_class_display()})',
                    'title': f'{ds.dataset_id}: {ds.name}',
                    'url': ds.get_absolute_url(),
                    'snippet': f'Format: {ds.file_format} | Modality: {ds.modality} | Tier: {ds.get_storage_tier_display()}. {ds.provenance_notes[:140]}',
                }
            )

    candidates.sort(key=lambda item: item['score'], reverse=True)
    top = candidates[:5]

    if top:
        lines = [
            f'[{UNVERIFIED_BANNER}]',
            '',
            f'Found {len(top)} grounded institute source(s) matching "{query_text.strip()}":',
            '',
        ]
        for idx, item in enumerate(top, start=1):
            lines.append(f'{idx}. [{item["source_type"]}] {item["title"]}: {item["snippet"]}')
        lines.append('')
        lines.append(
            'Access scope note: Controlled and restricted human/clinical datasets without an active, '
            'approved Data Access Request for your account are automatically excluded.'
        )
        response_text = '\n'.join(lines)
        citations = [
            {
                'source_type': item['source_type'],
                'title': item['title'],
                'url': item['url'],
            }
            for item in top
        ]
    else:
        response_text = (
            f'[{UNVERIFIED_BANNER}]\n\n'
            f'No matching protocols, literature references, pipelines, studies, or permitted datasets were found '
            f'for "{query_text.strip()}". If you are querying a controlled or restricted dataset, request an '
            f'approved Data Access Request first under Data Access & Reference Assets.'
        )
        citations = []

    return AssistantQueryLog.objects.create(
        user=user,
        query_text=query_text.strip(),
        response_text=response_text,
        citations=citations,
        unverified_notice_shown=True,
    )
