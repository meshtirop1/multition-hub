"""
Search and scholarly-indexing metadata for published articles and journals.

Google Scholar reads the Highwire ``citation_*`` meta tags on the article page (see the template).
Google Search, Bing and other engines read the schema.org JSON-LD built here: a ScholarlyArticle
nested in its issue, volume and journal (Periodical), with authors as Person entries that point to
their public author pages when they have one.
"""

from __future__ import annotations

from django.urls import reverse

from website.seo import absolute_url, summary

LICENSE_URLS = {
    'cc by 4.0': 'https://creativecommons.org/licenses/by/4.0/',
    'cc by-sa 4.0': 'https://creativecommons.org/licenses/by-sa/4.0/',
    'cc by-nc 4.0': 'https://creativecommons.org/licenses/by-nc/4.0/',
    'cc by-nc-nd 4.0': 'https://creativecommons.org/licenses/by-nc-nd/4.0/',
    'cc by-nd 4.0': 'https://creativecommons.org/licenses/by-nd/4.0/',
    'cc by-nc-sa 4.0': 'https://creativecommons.org/licenses/by-nc-sa/4.0/',
    'cc0': 'https://creativecommons.org/publicdomain/zero/1.0/',
}


def license_url(name: str) -> str:
    key = (name or '').lower().replace('international', '').replace('license', '').replace('licence', '').strip()
    for prefix, url in sorted(LICENSE_URLS.items(), key=lambda kv: -len(kv[0])):
        if key.startswith(prefix):
            return url
    return ''


def shown_title(publication) -> str:
    """The title for lists outside our pages. A withdrawn article says so wherever it is found."""
    title = publication.manuscript.title
    return f'Retracted: {title}' if publication.notice_type == publication.NoticeType.RETRACTION else title


def article_description(publication, authors) -> str:
    """Who wrote it and when, then the abstract, so that two articles never look the same in a list of results."""
    names = [author.full_name for author in authors]
    by = f'{names[0]} and others' if len(names) > 2 else ' and '.join(names)
    year = f' ({publication.publication_date.year})' if publication.publication_date else ''
    return summary(f'{by}{year}. {publication.manuscript.abstract}' if by else publication.manuscript.abstract)


def journal_feed(journal) -> dict:
    return {'title': f'{journal.title}: new articles', 'url': reverse('publishing:journal_feed', kwargs={'slug': journal.slug})}


def article_license_name(publication) -> str:
    if publication.brand_template and getattr(publication.brand_template, 'license_name', ''):
        return publication.brand_template.license_name
    return publication.journal.license_name or ''


def publisher_name(publication) -> str:
    if publication.brand_template and publication.brand_template.publisher_name:
        return publication.brand_template.publisher_name
    return 'Multition Academic Press'


def periodical_schema(request, journal) -> dict:
    schema = {
        '@type': 'Periodical',
        '@id': absolute_url(request, journal.get_absolute_url()) + '#periodical',
        'name': journal.title,
        'url': absolute_url(request, journal.get_absolute_url()),
        'publisher': {'@type': 'Organization', 'name': 'Multition Academic Press'},
        'inLanguage': 'en',
        'isAccessibleForFree': True,
    }
    issns = [i for i in (journal.issn_electronic, journal.issn_print) if i]
    if issns:
        schema['issn'] = issns if len(issns) > 1 else issns[0]
    if journal.short_title:
        schema['alternateName'] = journal.short_title
    if journal.description:
        schema['description'] = journal.description[:500]
    lic = license_url(journal.license_name)
    if lic:
        schema['license'] = lic
    return schema


def journal_jsonld(request, journal) -> dict:
    return {'@context': 'https://schema.org', **periodical_schema(request, journal)}


def article_jsonld(request, publication, authors, author_pages: dict, *, words: int = 0, pictures=()) -> dict:
    """``author_pages`` maps a lower-cased author email to the absolute URL of their public page."""
    manuscript = publication.manuscript
    journal = publication.journal
    page_url = absolute_url(request, publication.get_absolute_url())
    pdf_url = absolute_url(request, reverse('publishing:article_download_pdf', kwargs={'slug': manuscript.slug}))

    people = []
    for author in authors:
        person = {'@type': 'Person', 'name': author.full_name}
        if author.affiliation:
            person['affiliation'] = {
                '@type': 'Organization',
                'name': author.affiliation,
            }
            if author.country:
                person['affiliation']['address'] = {'@type': 'PostalAddress', 'addressCountry': author.country}
        same_as = []
        if author.orcid:
            same_as.append(f'https://orcid.org/{author.orcid}')
        page = author_pages.get((author.email or '').lower())
        if page:
            person['url'] = page
        if same_as:
            person['sameAs'] = same_as
        people.append(person)

    periodical = periodical_schema(request, journal)
    volume = {'@type': 'PublicationVolume', 'volumeNumber': str(publication.volume), 'isPartOf': periodical}
    issue = {'@type': 'PublicationIssue', 'issueNumber': str(publication.issue), 'isPartOf': volume}
    if publication.publication_date:
        issue['datePublished'] = publication.publication_date.isoformat()

    schema = {
        '@context': 'https://schema.org',
        '@type': 'ScholarlyArticle',
        **({'image': [
            absolute_url(request, reverse('publishing:article_picture', args=[manuscript.slug, picture.number]))
            for picture in pictures
        ]} if pictures else {}),
        '@id': f'{page_url}#article',
        'headline': manuscript.title[:110],
        'name': manuscript.title,
        'abstract': manuscript.abstract,
        'description': manuscript.abstract[:300],
        'author': people,
        'url': page_url,
        'mainEntityOfPage': page_url,
        'isPartOf': issue,
        'inLanguage': 'en',
        'isAccessibleForFree': True,
        'publisher': {'@type': 'Organization', 'name': publisher_name(publication)},
        'encoding': {'@type': 'MediaObject', 'contentUrl': pdf_url, 'encodingFormat': 'application/pdf'},
        'genre': manuscript.article_type,
    }
    if words:
        schema['wordCount'] = words
    if publication.publication_date:
        schema['datePublished'] = publication.publication_date.isoformat()
    if publication.updated_at:
        schema['dateModified'] = publication.updated_at.isoformat()
    if publication.page_range and '-' in publication.page_range:
        start, end = [p.strip() for p in publication.page_range.split('-', 1)]
        schema['pageStart'], schema['pageEnd'] = start, end
    elif publication.article_number:
        schema['pagination'] = str(publication.article_number)
    keywords = manuscript.keyword_list()
    if keywords:
        schema['keywords'] = list(keywords)
    lic = license_url(article_license_name(publication))
    if lic:
        schema['license'] = lic
    doi = publication.doi if publication.doi_status == publication.DOIStatus.REGISTERED else ''
    if doi:
        schema['identifier'] = {'@type': 'PropertyValue', 'propertyID': 'DOI', 'value': doi}
        schema['sameAs'] = f'https://doi.org/{doi}'
    if publication.notice_type == publication.NoticeType.RETRACTION:
        schema['creativeWorkStatus'] = 'Retracted'
    elif publication.notice_type == publication.NoticeType.CORRECTION:
        schema['creativeWorkStatus'] = 'Corrected'
    references = [r for r in ((publication.source_representation_json or {}).get('references') or []) if isinstance(r, str)]
    if references:
        schema['citation'] = [{'@type': 'CreativeWork', 'name': r[:500]} for r in references[:150]]
    return schema


def journal_breadcrumbs(request, journal, *pages: tuple[str, str]) -> dict:
    items = [('Journals', reverse('publishing:journals_list')), (journal.title, journal.get_absolute_url()), *pages]
    return {
        '@context': 'https://schema.org',
        '@type': 'BreadcrumbList',
        'itemListElement': [
            {'@type': 'ListItem', 'position': i, 'name': name, 'item': absolute_url(request, url)}
            for i, (name, url) in enumerate(items, start=1)
        ],
    }


def article_breadcrumbs(request, publication) -> dict:
    journal = publication.journal
    return journal_breadcrumbs(
        request,
        journal,
        (
            f'Volume {publication.volume}, Issue {publication.issue}',
            reverse(
                'publishing:journal_issue',
                kwargs={'slug': journal.slug, 'volume': publication.volume, 'issue': publication.issue},
            ),
        ),
        (publication.manuscript.title[:80], publication.get_absolute_url()),
    )
