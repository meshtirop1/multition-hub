"""Public-facing Academic Publishing website views, repository search, template downloads, and author auth."""

from __future__ import annotations

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import authenticate, login, logout
from django.core.cache import cache
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db.models import Count, F, Max, Q
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone

from accounts.audit import log_audit_event
from accounts.email_verification import safe_next, send_verification_email
from accounts.models import User
from accounts.portals import PUBLISHING, can_sign_in, wrong_portal_message
from accounts.signin import (
    LOCKED_MESSAGE,
    known_device,
    may_try_password,
    password_accepted,
    password_refused,
    remember_device,
    second_step,
    start_second_step,
    typed_email,
)
from divisions.services import division_frame
from multition.query_values import year_or_none
from payments.fees import journal_fees
from multition.plain_text import bibtex_text, ris_file
from publishing import seo as article_seo
from publishing.forms import AuthorRegistrationForm
from publishing.full_text import article_sections, shown_pictures, word_count
from publishing.jats import article_xml
from publishing.journal_sites import page_url, to_its_address
from publishing.orcid_views import SESSION_PENDING, link_pending_orcid_after_login
from publishing.services import orcid as orcid_client
from publishing.models import (
    AuthorProfile,
    Journal,
    JournalAuthorTemplate,
    PublicationRecord,
)
from publishing.permissions import tell_chiefs_about_authorship
from publishing.services.downloads import build_high_throughput_file_response
from publishing.services.notifications import notify_user
from publishing.services.rate_limit import check_rate_limit, rate_limit_exceeded_response
from publishing.services.reading_help import journals_that_offer_it
from publishing.services.template_generator import generate_and_attach_template_files
from website.seo import list_page_seo, page_title, safe_jsonld, summary


def publishing_home_view(request):
    journals = list(Journal.objects.public().by_division())
    recent_publications = (
        PublicationRecord.objects.public()
        .select_related('manuscript', 'journal', 'brand_template')
        .prefetch_related('manuscript__authors')[:6]
    )
    stats = cache.get('pub:home_stats:v1')
    if stats is None:
        stats = {
            'journals_count': len(journals),
            'published_count': PublicationRecord.objects.public().count(),
            'templates_count': JournalAuthorTemplate.objects.public().count(),
            'authors_count': AuthorProfile.objects.count(),
        }
        cache.set('pub:home_stats:v1', stats, timeout=60)
    return render(
        request,
        'publishing/public_home.html',
        {
            'journals': journals,
            'recent_publications': recent_publications,
            'stats': stats,
            'page_seo': {
                'title': 'Multition Publishing | Open-access journals',
                'description': (
                    'Open-access journals of Multition for health, farming, transport and tourism. '
                    'Get the Word template, send your paper and follow its review.'
                ),
            },
        },
    )


def journals_list_view(request):
    journals = Journal.objects.public().by_division()
    return render(
        request,
        'publishing/public_journals.html',
        {
            'journals': journals,
            'page_seo': {
                'title': 'Academic Journals | Multition Publishing',
                'description': 'The journals of Multition: what they cover, who edits them, their articles and how to send a paper.',
            },
        },
    )


def journal_detail_view(request, slug):
    journal = get_object_or_404(Journal.objects.public().select_related('division'), slug=slug)
    if elsewhere := to_its_address(request, journal):
        return elsewhere
    active_template = journal.active_author_template if journal.accepts_submissions else None
    publications = (
        PublicationRecord.objects.public().filter(journal=journal)
        .select_related('manuscript', 'brand_template')
        .prefetch_related('manuscript__authors')
    )
    return render(
        request,
        'publishing/public_journal_detail.html',
        {
            **division_frame(journal.division_id),
            'journal': journal,
            'fees': journal_fees(journal),
            'active_template': active_template,
            'active_brand': journal.active_brand_template,
            'publications': publications,
            'page_seo': {
                'title': page_title(journal.title, 'Multition Publishing', 'Multition'),
                'description': summary(journal.description),
                'jsonld_blocks': [
                    _journal_jsonld(request, journal),
                    safe_jsonld(article_seo.journal_breadcrumbs(request, journal)),
                ],
                'feed': article_seo.journal_feed(journal),
            },
        },
    )


def _journal_jsonld(request, journal):
    return safe_jsonld(article_seo.journal_jsonld(request, journal))


def _natural_key(value: str):
    """Sort '2' before '10' while still handling non-numeric labels like 'S1'."""
    return (0, int(value), '') if str(value).isdigit() else (1, 0, str(value))


def journal_archive_view(request, slug):
    """Every published volume and issue of a journal, newest first."""
    journal = get_object_or_404(Journal.objects.public(), slug=slug)
    if elsewhere := to_its_address(request, journal):
        return elsewhere
    rows = (
        PublicationRecord.objects.public().filter(journal=journal)
        .values('volume', 'issue')
        .annotate(articles=Count('pk'), latest=Max('publication_date'))
    )
    volumes: dict[str, list[dict]] = {}
    for row in rows:
        volumes.setdefault(row['volume'], []).append(row)
    archive = [
        {'volume': vol, 'issues': sorted(issues, key=lambda r: _natural_key(r['issue']), reverse=True)}
        for vol, issues in sorted(volumes.items(), key=lambda kv: _natural_key(kv[0]), reverse=True)
    ]
    return render(
        request,
        'publishing/public_journal_archive.html',
        {
            **division_frame(journal.division_id),
            'journal': journal,
            'archive': archive,
            'page_seo': {
                'title': page_title('All issues', journal.title, journal.short_title, always=True),
                'robots': '' if archive else 'noindex, follow',  # An empty page helps nobody who searches.
                'description': summary(
                    f'Every volume and issue of {journal.title}, free to read. '
                    f'{sum(row["articles"] for row in rows)} articles so far. {journal.tagline}'
                ),
                'jsonld_blocks': [safe_jsonld(article_seo.journal_breadcrumbs(
                    request, journal, ('All issues', reverse('publishing:journal_archive', kwargs={'slug': journal.slug}))
                ))],
                'feed': article_seo.journal_feed(journal),
            },
        },
    )


def journal_issue_view(request, slug, volume, issue):
    """Table of contents for one issue."""
    journal = get_object_or_404(Journal.objects.public(), slug=slug)
    if elsewhere := to_its_address(request, journal):
        return elsewhere
    publications = list(
        PublicationRecord.objects.public().filter(journal=journal, volume=volume, issue=issue)
        .select_related('manuscript')
        .prefetch_related('manuscript__authors')
    )
    if not publications:
        raise Http404('No published articles in this issue.')
    publications.sort(key=lambda p: (_natural_key((p.page_range or '').split('-')[0] or p.article_number), p.article_number))
    year = max((p.publication_date.year for p in publications if p.publication_date), default=None)
    return render(
        request,
        'publishing/public_journal_issue.html',
        {
            **division_frame(journal.division_id),
            'journal': journal,
            'volume': volume,
            'issue': issue,
            'year': year,
            'publications': publications,
            'page_seo': {
                'title': page_title(
                    f'Volume {volume}, Issue {issue}' + (f' ({year})' if year else ''),
                    journal.title, journal.short_title, always=True,
                ),
                'description': summary(
                    f'{journal.title}, volume {volume}, issue {issue}: '
                    + '; '.join(article.manuscript.title for article in publications)
                ),
                'jsonld_blocks': [safe_jsonld(article_seo.journal_breadcrumbs(
                    request, journal, (f'Volume {volume}, Issue {issue}', request.path)
                ))],
                'feed': article_seo.journal_feed(journal),
            },
        },
    )


def author_templates_view(request):
    templates_qs = (
        JournalAuthorTemplate.objects.public()
        .select_related('journal', 'formatting_rules')
        .order_by('-is_universal', 'journal__title', '-created_at')
    )
    active_journals = Journal.objects.accepting_submissions().by_division()
    return render(
        request,
        'publishing/public_templates.html',
        {
            'author_templates': templates_qs,
            'active_journals': active_journals,
            'page_seo': {
                'title': 'Word template for your paper | Multition Publishing',
                'description': 'The Word template for every Multition journal, and the guide to fonts, pictures, equations and references.',
            },
        },
    )


def download_template_docx_view(request, template_id):
    tpl = get_object_or_404(JournalAuthorTemplate.objects.public(), pk=template_id)
    if not tpl.docx_file:
        generate_and_attach_template_files(tpl, overwrite=False)
    if not tpl.docx_file:
        raise Http404('Template DOCX file is unavailable.')
    filename = f'{tpl.scope_code}_Author_Template_{tpl.version_label}.docx'
    resp = build_high_throughput_file_response(
        request,
        tpl.docx_file,
        filename=filename,
        content_type='application/vnd.openxmlformats-officedocument.wordprocessingml.document',
        as_attachment=True,
        is_public=True,
        cache_max_age=3600,
    )
    if resp.status_code == 200:
        JournalAuthorTemplate.objects.filter(pk=tpl.pk).update(download_count=F('download_count') + 1)
    return resp


def download_template_pdf_view(request, template_id):
    tpl = get_object_or_404(JournalAuthorTemplate.objects.public(), pk=template_id)
    if not tpl.guidelines_pdf_file:
        generate_and_attach_template_files(tpl, overwrite=False)
    if not tpl.guidelines_pdf_file:
        raise Http404('Guidelines PDF file is unavailable.')
    filename = f'{tpl.scope_code}_Author_Guidelines_{tpl.version_label}.pdf'
    resp = build_high_throughput_file_response(
        request,
        tpl.guidelines_pdf_file,
        filename=filename,
        content_type='application/pdf',
        as_attachment=True,
        is_public=True,
        cache_max_age=3600,
    )
    if resp.status_code == 200:
        JournalAuthorTemplate.objects.filter(pk=tpl.pk).update(download_count=F('download_count') + 1)
    return resp


def publications_repository_view(request):
    qs = (
        PublicationRecord.objects.public()
        .select_related('manuscript', 'journal', 'brand_template')
        .prefetch_related('manuscript__authors')
    )
    q = (request.GET.get('q') or '').strip()
    journal_slug = (request.GET.get('journal') or '').strip()
    year_str = (request.GET.get('year') or '').strip()

    if q:
        qs = qs.filter(
            Q(manuscript__title__icontains=q)
            | Q(manuscript__abstract__icontains=q)
            | Q(manuscript__keywords__icontains=q)
            | Q(manuscript__authors__full_name__icontains=q)
            | Q(manuscript__authors__affiliation__icontains=q)
            | Q(doi__icontains=q)
            | Q(article_number__icontains=q)
        ).distinct()
    if journal_slug:
        qs = qs.filter(journal__slug=journal_slug)
    if year_or_none(year_str):
        qs = qs.filter(publication_date__year=year_or_none(year_str))

    paginator = Paginator(qs, 20)
    page_obj = paginator.get_page(request.GET.get('page'))
    params = request.GET.copy()
    params.pop('page', None)

    journals = Journal.objects.public().by_division()
    years = cache.get('pub:repo_years:v1')
    if years is None:
        years = [
            d.year
            for d in PublicationRecord.objects.public().filter(publication_date__isnull=False).dates('publication_date', 'year', order='DESC')
        ]
        cache.set('pub:repo_years:v1', years, timeout=300)

    return render(
        request,
        'publishing/public_publications.html',
        {
            'publications': page_obj,
            'page_obj': page_obj,
            'pagination_query': params.urlencode(),
            'journals': journals,
            'years': years,
            'active_q': q,
            'active_journal': journal_slug,
            'active_year': year_str,
            'page_seo': {
                'description': 'Search the articles of the Multition journals by title, author, keyword, journal, year or DOI.',
                **list_page_seo(request, page_obj, 'Articles | Multition Publishing'),
            },
        },
    )


def article_detail_view(request, slug):
    publication = get_object_or_404(
        PublicationRecord.objects.public().select_related('manuscript', 'journal', 'brand_template').prefetch_related(
            'manuscript__authors',
            'version_history',
            'pictures',
        ),
        manuscript__slug=slug,
    )
    if elsewhere := to_its_address(request, publication.journal):
        return elsewhere
    source = publication.source_representation_json or {}
    full_text = article_sections(publication)

    pdf_path = reverse('publishing:article_download_pdf', kwargs={'slug': publication.manuscript.slug})
    abs_path = reverse('publishing:article_detail', kwargs={'slug': publication.manuscript.slug})
    citation_pdf_url = page_url(request, pdf_path)
    citation_abstract_url = page_url(request, abs_path)

    page_range = (publication.page_range or publication.article_number or '').strip()
    if '-' in page_range:
        first_page, last_page = [p.strip() for p in page_range.split('-', 1)]
    else:
        first_page, last_page = page_range, ''

    from publishing.profiles import author_profile_public_url, public_profiles_by_email

    authors = publication.manuscript.credited_authors
    public_profiles = public_profiles_by_email(a.email for a in authors)
    author_pages = {email: page_url(request, author_profile_public_url(p)) for email, p in public_profiles.items()}
    for author in authors:
        author.public_page = author_pages.get((author.email or '').lower(), '')
    keywords = publication.manuscript.keyword_list()

    return render(
        request,
        'publishing/public_article_detail.html',
        {
            **division_frame(publication.journal.division_id),
            'publication': publication,
            'manuscript': publication.manuscript,
            'authors': authors,
            'keywords': keywords,
            'references': source.get('references') or [],
            'full_text': full_text,
            'version_history': publication.version_history.all(),
            'citation_text': publication.citation_text(),
            'scholar_meta': {
                'pdf_url': citation_pdf_url,
                'abstract_url': citation_abstract_url,
                'first_page': first_page,
                'last_page': last_page,
                'pub_date': publication.publication_date.strftime('%Y/%m/%d') if publication.publication_date else '',
                'issn': publication.journal.issn_electronic or publication.journal.issn_print,
                'registered_doi': (
                    publication.doi
                    if (publication.doi_status == PublicationRecord.DOIStatus.REGISTERED and publication.doi)
                    else ''
                ),
                'online_date': publication.published_at.strftime('%Y/%m/%d') if publication.published_at else '',
                'license_name': article_seo.article_license_name(publication),
                'license_url': article_seo.license_url(article_seo.article_license_name(publication)),
                'publisher': article_seo.publisher_name(publication),
                'references': [r for r in (source.get('references') or []) if isinstance(r, str)][:300],
            },
            'page_seo': {
                'title': page_title(
                    article_seo.shown_title(publication), publication.journal.title, publication.journal.short_title,
                    publication.journal.code,
                ),
                'description': article_seo.article_description(publication, authors),
                'feed': article_seo.journal_feed(publication.journal),
                'og_type': 'article',
                'jsonld_blocks': [
                    safe_jsonld(article_seo.article_jsonld(
                        request, publication, authors, author_pages, words=word_count(full_text),
                        pictures=shown_pictures(full_text),
                    )),
                    safe_jsonld(article_seo.article_breadcrumbs(request, publication)),
                ],
            },
        },
    )


def article_download_pdf_view(request, slug):
    publication = get_object_or_404(
        PublicationRecord.objects.public().select_related('journal'),
        manuscript__slug=slug,
    )
    if elsewhere := to_its_address(request, publication.journal):
        return elsewhere
    pdf_field = publication.final_pdf_file or publication.preview_pdf_file
    if not pdf_field and publication.has_only_old_pdf:
        PublicationRecord.objects.filter(pk=publication.pk).update(download_count=F('download_count') + 1)
        return redirect(publication.manuscript.moved_record.submission.pdf_url)
    if not pdf_field:
        raise Http404('Official branded PDF is not yet available.')
    resp = build_high_throughput_file_response(
        request,
        pdf_field,
        filename=f'{publication.journal.code}_{publication.article_number}.pdf',
        content_type='application/pdf',
        as_attachment=True,
        is_public=True,
        cache_max_age=3600,
    )
    if resp.status_code == 200:
        PublicationRecord.objects.filter(pk=publication.pk).update(download_count=F('download_count') + 1)
    return resp


def article_picture_view(request, slug, number):
    """A picture of the full text. It shows exactly where the full text shows."""
    publication = get_object_or_404(
        PublicationRecord.objects.public().select_related('journal').prefetch_related('pictures'), manuscript__slug=slug
    )
    if elsewhere := to_its_address(request, publication.journal):
        return elsewhere
    picture = next((found for found in shown_pictures(article_sections(publication)) if found.number == number), None)
    if picture is None:
        raise Http404('This article has no such picture.')
    kind = picture.file.name.rpartition('.')[2]
    return build_high_throughput_file_response(
        request,
        picture.file,
        filename=f'{publication.article_number}_{number}.{kind}',
        content_type='image/jpeg' if kind == 'jpg' else 'image/png',
        as_attachment=False,
        cache_max_age=86400,
    )


def article_download_version_pdf_view(request, slug, history_id):
    """Serve an immutable historical archived PDF version of a published article (Spec v2 Section 8)."""
    from django.core.files.storage import default_storage
    from django.http import FileResponse
    from publishing.models import PublicationVersionHistory

    snap = get_object_or_404(
        PublicationVersionHistory.objects.select_related('publication__journal', 'publication__manuscript'),
        pk=history_id,
        publication__manuscript__slug=slug,
        publication__in=PublicationRecord.objects.public(),
    )
    if elsewhere := to_its_address(request, snap.publication.journal):
        return elsewhere
    if not snap.archived_pdf_name or not default_storage.exists(snap.archived_pdf_name):
        raise Http404('Archived version PDF is unavailable.')
    fh = default_storage.open(snap.archived_pdf_name, 'rb')
    resp = FileResponse(
        fh,
        as_attachment=True,
        filename=f'{snap.publication.journal.code}_{snap.publication.article_number}_v{snap.version_number}.pdf',
        content_type='application/pdf',
    )
    resp['Cache-Control'] = 'public, max-age=86400'
    return resp


def coauthor_confirm_view(request, token):
    """Allow a listed co-author to confirm authorship and CRediT role via unique confirmation token (Spec v2 Section 3)."""
    from publishing.models import ManuscriptAuthor

    author_row = get_object_or_404(
        ManuscriptAuthor.objects.select_related('manuscript__journal'),
        confirmation_token=token,
    )
    confirmed_now = False
    # The link alone may confirm once. Saying "not me", or taking that back, needs the person themselves.
    paper, user = author_row.manuscript, request.user
    is_listed_person = bool(
        user.is_authenticated and user.is_email_verified and user.email.lower() == author_row.email.lower()
    )
    may_deny = (
        is_listed_person
        and paper.submitting_author_id != user.pk
        and not paper.versions.filter(uploaded_by=user).exists()
    )
    same_person = paper.authors.filter(email__iexact=author_row.email)
    if request.method == 'POST' and request.POST.get('answer') == 'not_me':
        if not may_deny:
            raise PermissionDenied('Sign in with the listed email address, confirmed, to say that you are not an author.')
        if not author_row.denied_at:
            author_row.denied_at = timezone.now()
            same_person.update(denied_at=author_row.denied_at)
            log_audit_event(
                action='publishing.coauthor.denied',
                resource_type='manuscript',
                resource_id=author_row.manuscript.manuscript_number,
                request=request,
                metadata={'coauthor_email': author_row.email},
            )
            tell_chiefs_about_authorship(
                author_row,
                subject='Listed author says they did not write',
                text=(
                    f'is listed as an author of {paper.manuscript_number} and says that this is wrong. '
                    'Ask the submitting author about it. '
                    + ('This person had confirmed the authorship before. ' if author_row.coauthor_confirmed else '')
                    + 'It stays a conflict of interest until an editor-in-chief agrees on the page of the paper.'
                ),
                event_type='authorship_denied',
            )
    elif request.method == 'POST' and (is_listed_person if author_row.denied_at else not author_row.coauthor_confirmed):
        if author_row.denial_accepted_at:
            tell_chiefs_about_authorship(
                author_row,
                subject='Somebody is an author after all:',
                text=(
                    f'now confirms being an author of {paper.manuscript_number}, after an editor-in-chief agreed that '
                    'this was a mistake. Check whether this person worked on the paper as an editor or reviewer since '
                    f'{author_row.denial_accepted_at:%d %B %Y}.'
                ),
                event_type='authorship_denial_reversed',
            )
        same_person.update(denied_at=None, denial_accepted_at=None, denial_accepted_by=None)
        author_row.denied_at = None
        author_row.coauthor_confirmed = True
        author_row.confirmed_at = timezone.now()
        author_row.save(update_fields=['coauthor_confirmed', 'confirmed_at'])
        confirmed_now = True
        log_audit_event(
            action='publishing.coauthor.confirmed',
            resource_type='manuscript',
            resource_id=author_row.manuscript.manuscript_number,
            request=request,
            metadata={'coauthor_email': author_row.email},
        )
    return render(
        request,
        'publishing/public_coauthor_confirm.html',
        {
            'author_row': author_row,
            'manuscript': author_row.manuscript,
            'confirmed_now': confirmed_now,
            'may_deny': may_deny,
            'is_listed_person': is_listed_person,
            'page_seo': {
                'title': 'Confirm that you are an author | Multition Publishing',
                'description': 'Confirm that you are an author of a paper sent to a Multition journal.',
            },
        },
    )


def article_cite_bibtex_view(request, slug):
    pub = get_object_or_404(
        PublicationRecord.objects.public().select_related('manuscript', 'journal').prefetch_related('manuscript__authors'),
        manuscript__slug=slug,
    )
    if elsewhere := to_its_address(request, pub.journal):
        return elsewhere
    year = pub.publication_date.year if pub.publication_date else timezone.now().year
    authors_bib = ' and '.join(bibtex_text(a.full_name) for a in pub.manuscript.credited_authors) or str(pub.manuscript.submitting_author or '')
    cite_key = f'{pub.journal.code.lower()}{year}{pub.article_number.lower()}'
    doi_line = f'  doi = {{{pub.doi}}},\n' if (pub.doi_status == PublicationRecord.DOIStatus.REGISTERED and pub.doi) else ''
    content = (
        f'@article{{{cite_key},\n'
        f'  title = {{{bibtex_text(pub.manuscript.title)}}},\n'
        f'  author = {{{authors_bib}}},\n'
        f'  journal = {{{bibtex_text(pub.journal.title)}}},\n'
        f'  volume = {{{pub.volume}}},\n'
        f'  number = {{{pub.issue}}},\n'
        f'  pages = {{{pub.page_range or pub.article_number}}},\n'
        f'  year = {{{year}}},\n'
        f'{doi_line}'
        f'  publisher = {{Multition Academic Press}}\n'
        f'}}\n'
    )
    resp = HttpResponse(content, content_type='application/x-bibtex; charset=utf-8')
    resp['Content-Disposition'] = f'attachment; filename="{pub.article_number}.bib"'
    return resp


def article_cite_ris_view(request, slug):
    pub = get_object_or_404(
        PublicationRecord.objects.public().select_related('manuscript', 'journal').prefetch_related('manuscript__authors'),
        manuscript__slug=slug,
    )
    if elsewhere := to_its_address(request, pub.journal):
        return elsewhere
    year = pub.publication_date.year if pub.publication_date else timezone.now().year
    lines = ['TY  - JOUR', f'TI  - {pub.manuscript.title}']
    for author in pub.manuscript.credited_authors:
        lines.append(f'AU  - {author.full_name}')
    lines.extend(
        [
            f'JO  - {pub.journal.title}',
            f'VL  - {pub.volume}',
            f'IS  - {pub.issue}',
            f'PY  - {year}',
            f'SP  - {pub.page_range or pub.article_number}',
            f'AB  - {pub.manuscript.abstract}',
        ]
    )
    if pub.doi_status == PublicationRecord.DOIStatus.REGISTERED and pub.doi:
        lines.append(f'DO  - {pub.doi}')
    lines.append('ER  -')
    resp = HttpResponse(ris_file(lines, '\r\n'), content_type='application/x-research-info-systems; charset=utf-8')
    resp['Content-Disposition'] = f'attachment; filename="{pub.article_number}.ris"'
    return resp


def article_xml_view(request, slug):
    pub = get_object_or_404(
        PublicationRecord.objects.public()
        .select_related('manuscript', 'journal', 'brand_template')
        .prefetch_related('manuscript__authors', 'pictures'),
        manuscript__slug=slug,
    )
    if elsewhere := to_its_address(request, pub.journal):
        return elsewhere
    page, pdf = (page_url(request, reverse(f'publishing:{name}', kwargs={'slug': slug})) for name in ('article_detail', 'article_download_pdf'))
    answer = HttpResponse(article_xml(pub, page, pdf), content_type='application/xml; charset=utf-8')
    answer['Content-Disposition'] = f'attachment; filename="{pub.article_number}.xml"'
    answer['X-Robots-Tag'] = 'noindex'  # The same words as the page, which is the one to find.
    return answer


def author_guidelines_view(request):
    journals = Journal.objects.accepting_submissions().by_division()
    return render(
        request,
        'publishing/public_policies.html',
        {
            'policy_mode': 'guidelines',
            'policy_title': 'How to prepare and send your paper',
            'policy_lead': 'What we need from you, and what happens after you upload your paper.',
            'journals': journals,
            'page_seo': {
                'title': 'Author Guidelines | Multition Publishing',
                'description': 'How to prepare a paper for the Multition journals: the Word template, the authors, figures, references and the steps after you upload it.',
            },
        },
    )


def editorial_policies_view(request):
    journals = Journal.objects.public().by_division()
    return render(
        request,
        'publishing/public_policies.html',
        {
            'policy_mode': 'editorial',
            'policy_title': 'Editorial policies',
            'policy_lead': 'How editors and reviewers assess a paper, and who decides.',
            'journals': journals,
            'page_seo': {
                'title': 'Editorial Policies | Multition Publishing',
                'description': 'How editors and reviewers of the Multition journals assess a paper, and who decides.',
            },
        },
    )


def publication_ethics_view(request):
    journals = Journal.objects.public().by_division()
    return render(
        request,
        'publishing/public_policies.html',
        {
            'policy_mode': 'ethics',
            'policy_title': 'Publication ethics',
            'policy_lead': 'What we expect from authors, and what we do when something is wrong.',
            'journals': journals,
            'journals_with_reading_help': journals_that_offer_it(journals),
            'page_seo': {
                'title': 'Publication Ethics | Multition Publishing',
                'description': 'What the Multition journals expect about research with people, AI, similar text, corrections and retractions.',
            },
        },
    )


def author_register_view(request):
    if request.user.is_authenticated:
        return redirect('publishing:author_dashboard')

    if request.method == 'POST':
        allowed, retry_after = check_rate_limit(request, scope='author_register', limit=10, window_seconds=3600)
        if not allowed:
            return rate_limit_exceeded_response(
                'Too many registration attempts from this address. Please wait before trying again.',
                retry_after,
            )
        form = AuthorRegistrationForm(request.POST)
        if form.is_valid():
            cd = form.cleaned_data
            user = User.objects.create_user(
                email=cd['email'],
                password=cd['password1'],
                full_name=cd['full_name'],
                email_verified=False,
                portal=PUBLISHING,
            )
            AuthorProfile.objects.create(
                user=user,
                affiliation=cd['affiliation'],
                department=cd.get('department', ''),
                city=cd['city'],
                country=cd['country'],
                orcid=cd.get('orcid', ''),
                biography=cd.get('biography', ''),
            )
            login(request, user)
            link_pending_orcid_after_login(request)
            log_audit_event(
                action='publishing.author.registered',
                resource_type='author_profile',
                resource_id=str(user.pk),
                request=request,
            )
            notify_user(
                recipient=user,
                subject='Welcome to Multition Academic Publishing Author Portal',
                body=(
                    f'Hello {user.full_name},\n\n'
                    'Your researcher account is now active. Please confirm your email address using the separate '
                    'confirmation email we sent; after that you can submit manuscripts, view automated verification '
                    'reports, and track editorial decisions from your Author Dashboard.'
                ),
                event_type='author_registered',
            )
            send_verification_email(user, request, next_url='/publishing/portal/author/', force=True)
            messages.success(
                request,
                f'Author account created. We sent a confirmation link to {user.email}: confirm it before submitting a manuscript.',
            )
            return redirect('publishing:author_dashboard')
    else:
        form = AuthorRegistrationForm()

    return render(
        request,
        'publishing/public_auth.html',
        {
            'auth_mode': 'register',
            'form': form,
            'page_seo': {
                'title': 'Create an account | Multition Publishing',
                'description': 'Create an account to send a paper to a Multition journal and to follow its review.',
            },
        },
    )


def finish_author_login(request, user, next_url):
    """What follows once the session is open, after the password or after the second factor."""
    AuthorProfile.objects.get_or_create(user=user)
    link_pending_orcid_after_login(request)
    log_audit_event(
        action='publishing.author.login',
        resource_type='user',
        resource_id=str(user.pk),
        request=request,
    )
    next_url = safe_next(request, next_url)
    return redirect(next_url if next_url.startswith('/publishing/') else 'publishing:author_dashboard')


def author_login_mfa_view(request):
    return second_step(request, login_page='publishing:login', finish=finish_author_login)


def author_login_view(request):
    if request.user.is_authenticated:
        return redirect('publishing:author_dashboard')

    error_msg = ''
    next_url = request.POST.get('next') or request.GET.get('next') or ''
    if request.method == 'POST':
        email = typed_email(request)
        allowed, retry_after = check_rate_limit(request, scope='author_login', limit=20, window_seconds=900)
        if not allowed and not known_device(request, email):
            return rate_limit_exceeded_response(
                'Too many sign-in attempts. Please wait a few minutes before retrying.',
                retry_after,
            )
        if not may_try_password(request, email):
            return rate_limit_exceeded_response(LOCKED_MESSAGE, settings.LOGIN_LOCKOUT_SECONDS)
        user = authenticate(request, email=email, password=request.POST.get('password') or '')
        if user is not None and user.is_active and can_sign_in(user, PUBLISHING):
            password_accepted(request)
            if user.has_totp_enrolled:
                return start_second_step(request, user, next_url, 'publishing:login_mfa')
            login(request, user)
            return remember_device(request, finish_author_login(request, user, next_url), user)
        password_refused(request, email)
        if user is not None and user.is_active:
            error_msg = wrong_portal_message(user, PUBLISHING)
        else:
            error_msg = 'Invalid email address or password. Please verify your credentials and try again.'

    return render(
        request,
        'publishing/public_auth.html',
        {
            'auth_mode': 'login',
            'error_msg': error_msg,
            'orcid_enabled': orcid_client.is_configured(),
            'orcid_pending': request.session.get(SESSION_PENDING),
            'next_url': next_url,
            'page_seo': {
                'title': 'Sign in | Multition Publishing',
                'description': 'Sign-in for the authors, reviewers and editors of the Multition journals.',
            },
        },
    )


def author_logout_view(request):
    if request.method == 'POST':
        logout(request)
        messages.info(request, 'You have signed out of the Publishing Portal.')
    return redirect('publishing:home')
