"""Super-class technical SEO & Schema.org JSON-LD structured data engine for public pages."""

from __future__ import annotations

import json
import textwrap
from typing import Any

from django.conf import settings
from django.templatetags.static import static
from django.urls import reverse
from django.utils.safestring import mark_safe

from divisions.services import live_divisions


INDEXABLE = 'index, follow, max-snippet:-1, max-image-preview:large, max-video-preview:-1'


def safe_jsonld(payload: dict[str, Any] | list[dict[str, Any]]) -> str:
    """Serialize Schema.org JSON-LD safely for embedding inside <script type='application/ld+json'>."""
    raw = json.dumps(payload, ensure_ascii=False, separators=(',', ':'))
    # Prevent closing script tags or HTML comment breakout
    safe = raw.replace('<', '\\u003c').replace('>', '\\u003e').replace('&', '\\u0026')
    return mark_safe(safe)


def page_title(name: str, *endings: str, always: bool = False, limit: int = 65) -> str:
    """
    The name with the longest ending that a page of results still shows in full. The name itself is never cut.

    ``always`` keeps the shortest ending even when it does not fit, for names that say nothing alone, like "All issues".
    """
    for ending in endings:
        if ending and len(name) + 3 + len(ending) <= limit:
            return f'{name} | {ending}'
    return f'{name} | {min(filter(None, endings), key=len)}' if always and any(endings) else name


def summary(text: str, limit: int = 155) -> str:
    """The beginning of a text for a description, cut between two words."""
    return textwrap.shorten(text or '', limit, placeholder=' ...')


def list_page_seo(request, page, title: str, address: str | None = None) -> dict[str, str]:
    """
    The title, the canonical address and the robots rule of one page of a long list.

    Each page of the list is a page of its own for search engines, so that they reach every record. A page number
    that does not exist, "?page=1", searches and filters show the same records again, so they are not indexed.
    """
    canonical = request.build_absolute_uri(address or request.path)
    if page.number > 1:
        canonical = f'{canonical}?page={page.number}'
        name, line, site = title.partition(' | ')
        title = f'{name}, page {page.number}{line}{site}'
    if not page:
        robots = 'noindex, follow' if request.GET else ''
    elif request.GET.urlencode() == (f'page={page.number}' if page.number > 1 else ''):
        robots = INDEXABLE
        request.is_page_of_list = True  # SeoHeadersMiddleware lets this address with a parameter through.
    else:
        robots = 'noindex, follow'
    return {'title': title, 'canonical_url': canonical, 'robots': robots}


def absolute_url(request, path: str) -> str:
    if path.startswith('http://') or path.startswith('https://'):
        return path
    return request.build_absolute_uri(path)


def canonical_url(request) -> str:
    """Return clean canonical URL stripped of tracking/filter query parameters."""
    return request.build_absolute_uri(request.path)


def default_og_image_url(request) -> str:
    return request.build_absolute_uri(static('img/og-multition.png'))


def build_base_seo(request, site_dict: dict[str, Any]) -> dict[str, Any]:
    """Default SEO metadata available on every public page via context processor."""
    site_url = request.build_absolute_uri('/')
    org_id = f'{site_url}#organization'
    website_id = f'{site_url}#website'
    logo_url = request.build_absolute_uri(static('img/logo-mark.svg'))
    og_image = default_og_image_url(request)
    company_name = site_dict.get('COMPANY_NAME', 'Multition Health Tech')
    tagline = site_dict.get('TAGLINE', '')
    contact_email = site_dict.get('CONTACT_EMAIL', 'contact@multition.com')
    privacy_email = site_dict.get('PRIVACY_EMAIL', 'privacy@multition.com')

    site_graph = {
        '@context': 'https://schema.org',
        '@graph': [
            {
                '@type': ['Organization', 'ResearchOrganization'],
                '@id': org_id,
                'name': company_name,
                'url': site_url,
                'logo': {
                    '@type': 'ImageObject',
                    'url': logo_url,
                },
                'image': og_image,
                'description': tagline,
                'address': {
                    '@type': 'PostalAddress',
                    'addressLocality': 'Nairobi',
                    'addressCountry': 'KE',
                },
                'areaServed': ['Kenya', 'East Africa', 'Sub-Saharan Africa'],
                'knowsAbout': ['Open-access journals', *(division.full_name for division in live_divisions())],
                'contactPoint': [
                    {
                        '@type': 'ContactPoint',
                        'contactType': 'customer support',
                        'email': contact_email,
                        'areaServed': 'KE',
                        'availableLanguage': ['English'],
                    },
                    {
                        '@type': 'ContactPoint',
                        'contactType': 'data protection',
                        'email': privacy_email,
                        'areaServed': 'KE',
                        'availableLanguage': ['English'],
                    },
                ],
            },
            {
                '@type': 'WebSite',
                '@id': website_id,
                'url': site_url,
                'name': company_name,
                'description': tagline,
                'publisher': {'@id': org_id},
                'inLanguage': 'en-KE',
                'potentialAction': {
                    '@type': 'SearchAction',
                    'target': {
                        '@type': 'EntryPoint',
                        'urlTemplate': f'{request.build_absolute_uri(reverse("publishing:publications_repository"))}?q={{search_term_string}}',
                    },
                    'query-input': 'required name=search_term_string',
                },
            },
        ],
    }

    robots_value = 'noindex, follow' if request.GET else INDEXABLE

    return {
        'canonical_url': canonical_url(request),
        'robots': robots_value,
        'og_type': 'website',
        'og_image': og_image,
        'og_image_alt': f'{company_name}: {tagline}' if tagline else company_name,
        'verification': settings.SEARCH_ENGINE_VERIFICATION,
        'site_jsonld': safe_jsonld(site_graph),
        'org_id': org_id,
        'website_id': website_id,
    }


def build_breadcrumb_schema(request, items: list[tuple[str, str]]) -> dict[str, Any]:
    """Build a Schema.org BreadcrumbList starting from Home."""
    trail = [('Home', reverse('website:home'))] + items
    elements = []
    for idx, (label, path) in enumerate(trail, start=1):
        elements.append(
            {
                '@type': 'ListItem',
                'position': idx,
                'name': label,
                'item': absolute_url(request, path),
            }
        )
    return {
        '@context': 'https://schema.org',
        '@type': 'BreadcrumbList',
        'itemListElement': elements,
    }


def build_webpage_schema(
    request,
    title: str,
    description: str,
    page_type: str = 'WebPage',
    date_modified=None,
) -> dict[str, Any]:
    site_url = request.build_absolute_uri('/')
    data: dict[str, Any] = {
        '@context': 'https://schema.org',
        '@type': page_type,
        'name': title,
        'description': description,
        'url': canonical_url(request),
        'inLanguage': 'en-KE',
        'isPartOf': {'@id': f'{site_url}#website'},
        'about': {'@id': f'{site_url}#organization'},
    }
    if date_modified:
        data['dateModified'] = date_modified.isoformat()
    return data


def build_product_schema(request, product) -> dict[str, Any]:
    site_url = request.build_absolute_uri('/')
    return {
        '@context': 'https://schema.org',
        '@type': 'SoftwareApplication',
        'name': product.name,
        'description': f'{product.tagline} ({product.get_maturity_stage_display()}). {product.claim_boundary}',
        'applicationCategory': 'HealthApplication' if product.division.is_regulated else 'BusinessApplication',
        'operatingSystem': 'Linux, Cloud API, On-Premise Edge',
        'softwareVersion': product.get_maturity_stage_display(),
        'url': absolute_url(request, product.get_absolute_url()),
        'creator': {'@id': f'{site_url}#organization'},
        'publisher': {'@id': f'{site_url}#organization'},
        'dateModified': product.updated_at.isoformat(),
    }


def build_scholarly_article_schema(request, paper, authors: list[str]) -> dict[str, Any]:
    site_url = request.build_absolute_uri('/')
    schema: dict[str, Any] = {
        '@context': 'https://schema.org',
        '@type': 'ScholarlyArticle',
        'headline': paper.title,
        'abstract': paper.abstract,
        'author': [{'@type': 'Person', 'name': name} for name in authors],
        'datePublished': paper.published_at.isoformat() if paper.published_at else paper.updated_at.isoformat(),
        'dateModified': paper.updated_at.isoformat(),
        'url': canonical_url(request),
        'mainEntityOfPage': canonical_url(request),
        'inLanguage': 'en',
        'isAccessibleForFree': True,
        'publisher': {'@id': f'{site_url}#organization'},
        'about': paper.field,
    }
    if paper.public_doi:
        schema['identifier'] = {
            '@type': 'PropertyValue',
            'propertyID': 'DOI',
            'value': paper.public_doi,
        }
        schema['sameAs'] = f'https://doi.org/{paper.public_doi}'
    if paper.keywords:
        schema['keywords'] = paper.keywords
    if paper.license_spdx:
        schema['license'] = (
            'https://creativecommons.org/licenses/by/4.0/'
            if paper.license_spdx.upper() == 'CC-BY-4.0'
            else paper.license_spdx
        )
    return schema


def build_news_article_schema(request, article) -> dict[str, Any]:
    site_url = request.build_absolute_uri('/')
    return {
        '@context': 'https://schema.org',
        '@type': 'NewsArticle',
        'headline': article.title,
        'description': article.summary,
        'articleSection': article.get_category_display(),
        'datePublished': article.published_at.isoformat(),
        'dateModified': article.updated_at.isoformat(),
        'author': {'@type': 'Organization', 'name': article.author_name},
        'publisher': {'@id': f'{site_url}#organization'},
        'image': default_og_image_url(request),
        'mainEntityOfPage': canonical_url(request),
        'inLanguage': 'en-KE',
    }


def build_job_posting_schema(request, role) -> dict[str, Any]:
    from website.models import SiteSettings

    site_url = request.build_absolute_uri('/')
    emp_map = {
        'full_time': 'FULL_TIME',
        'part_time': 'PART_TIME',
        'contract': 'CONTRACTOR',
        'internship': 'INTERN',
    }
    schema: dict[str, Any] = {
        '@context': 'https://schema.org',
        '@type': 'JobPosting',
        'title': role.title,
        'description': f'{role.summary}\n\nResponsibilities:\n{role.responsibilities}\n\nRequirements:\n{role.requirements}',
        'datePosted': role.created_at.date().isoformat(),
        'employmentType': emp_map.get(role.employment_type, 'FULL_TIME'),
        'hiringOrganization': {'@type': 'Organization', 'name': SiteSettings.load().company_name, 'sameAs': site_url},
        'jobLocation': {
            '@type': 'Place',
            'address': {
                '@type': 'PostalAddress',
                'addressLocality': 'Nairobi',
                'addressCountry': 'KE',
            },
        },
        'url': canonical_url(request),
    }
    if 'remote' in role.location.lower() or 'hybrid' in role.location.lower():
        schema['jobLocationType'] = 'TELECOMMUTE'
    return schema


def build_item_list_schema(request, name: str, items: list[tuple[str, str]], *, start: int = 1) -> dict[str, Any]:
    return {
        '@context': 'https://schema.org',
        '@type': 'ItemList',
        'name': name,
        'itemListElement': [
            {
                '@type': 'ListItem',
                'position': idx,
                'name': label,
                'url': absolute_url(request, url),
            }
            for idx, (label, url) in enumerate(items, start=start)
        ],
    }


def build_page_seo_bundle(
    request,
    *,
    title: str | None = None,
    description: str | None = None,
    og_type: str = 'website',
    breadcrumbs: list[tuple[str, str]] | None = None,
    schemas: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Build per-view SEO overrides + serialized Schema.org JSON-LD blocks."""
    blocks = []
    if breadcrumbs:
        blocks.append(safe_jsonld(build_breadcrumb_schema(request, breadcrumbs)))
    for schema in schemas or []:
        blocks.append(safe_jsonld(schema))
    return {
        'page_seo': {
            'title': title,
            'description': description,
            'og_type': og_type,
            'jsonld_blocks': blocks,
        }
    }
