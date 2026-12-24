"""
Public author pages.

An author only gets a public, indexable page once at least one of their articles has been accepted
and published. Until then the page does not exist (404), it is not in the sitemap and the profile
picture is private. Authors can also switch the public page off from their profile settings.
"""

from __future__ import annotations

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db.models import Exists, OuterRef, Q
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_POST

from accounts.profile_media import (
    ProfilePhotoForm,
    initials,
    photo_response,
    unique_public_slug,
)
from publishing.access_rules import open_to_author
from publishing.models import AuthorProfile, Manuscript, ManuscriptAuthor, PublicationRecord
from website.seo import absolute_url, list_page_seo, safe_jsonld


def published_records_for(user):
    """Published articles the user submitted or is listed on as an author."""
    return (
        PublicationRecord.objects.public()
        .filter(manuscript__in=Manuscript.objects.filter(open_to_author(user)))
        .select_related('manuscript', 'journal')
        .order_by('-publication_date', '-published_at')
    )


def _has_published_article():
    by_submitter = PublicationRecord.objects.public().filter(manuscript__submitting_author=OuterRef('user'))
    by_author_email = ManuscriptAuthor.objects.filter(
        manuscript__publication_record__in=PublicationRecord.objects.public(),
        email__iexact=OuterRef('user__email'),
        denied_at__isnull=True,
    )
    return Q(Exists(by_submitter)) | Q(Exists(by_author_email), user__email_verified_at__isnull=False)


def public_author_profiles():
    """Profiles that may be shown publicly and offered to search engines."""
    return (
        AuthorProfile.objects.filter(public_profile_enabled=True, user__is_active=True)
        .filter(_has_published_article())
        .select_related('user')
    )


def is_public_author(profile: AuthorProfile | None) -> bool:
    return bool(profile) and public_author_profiles().filter(pk=profile.pk).exists()


def ensure_public_slug(profile: AuthorProfile) -> str:
    if not profile.public_slug:
        profile.public_slug = unique_public_slug(AuthorProfile, profile.user.full_name, profile.user_id)
        profile.save(update_fields=['public_slug'])
    return profile.public_slug


def public_profiles_by_email(emails) -> dict[str, AuthorProfile]:
    """Map lower-cased author emails to public profiles, for linking names on article pages."""
    wanted = {e.lower() for e in emails if e}
    if not wanted:
        return {}
    found = {}
    for profile in public_author_profiles().filter(user__email__in=wanted):
        ensure_public_slug(profile)
        found[profile.user.email.lower()] = profile
    return found


def author_profile_public_url(profile: AuthorProfile) -> str:
    return reverse('publishing:public_author', kwargs={'slug': ensure_public_slug(profile)})


# ----------------------------------------------------------------------------- public pages


def authors_directory_view(request):
    profiles = list(public_author_profiles().order_by('user__full_name'))
    for profile in profiles:
        ensure_public_slug(profile)
    page = Paginator(profiles, 48).get_page(request.GET.get('page'))
    items = [(p.user.full_name or 'Author', reverse('publishing:public_author', kwargs={'slug': p.public_slug})) for p in page]
    return render(
        request,
        'publishing/public_authors.html',
        {
            'page_obj': page,
            'profiles': page.object_list,
            'page_seo': {
                **list_page_seo(request, page, 'Authors | Multition Academic Publishing'),
                'description': 'Researchers who have published peer-reviewed articles in Multition journals.',
                'jsonld_blocks': [
                    safe_jsonld(
                        {
                            '@context': 'https://schema.org',
                            '@type': 'CollectionPage',
                            'name': 'Authors published in Multition journals',
                            'url': absolute_url(request, request.path),
                            'mainEntity': {
                                '@type': 'ItemList',
                                'itemListElement': [
                                    {'@type': 'ListItem', 'position': i, 'name': name, 'url': absolute_url(request, url)}
                                    for i, (name, url) in enumerate(items, start=1)
                                ],
                            },
                        }
                    )
                ],
            },
        },
    )


def public_author_view(request, slug):
    profile = get_object_or_404(public_author_profiles(), public_slug=slug)
    user = profile.user
    records = list(published_records_for(user))
    page_url = absolute_url(request, request.path)
    person = {
        '@type': 'Person',
        '@id': f'{page_url}#person',
        'name': user.full_name,
        'url': page_url,
        'mainEntityOfPage': page_url,
    }
    if profile.affiliation:
        person['affiliation'] = {'@type': 'Organization', 'name': profile.affiliation}
        if profile.department:
            person['affiliation']['department'] = {'@type': 'Organization', 'name': profile.department}
    if profile.city or profile.country:
        person['address'] = {
            '@type': 'PostalAddress',
            'addressLocality': profile.city,
            'addressCountry': profile.country,
        }
    if profile.biography:
        person['description'] = profile.biography[:500]
    if profile.orcid:
        person['identifier'] = {'@type': 'PropertyValue', 'propertyID': 'ORCID', 'value': profile.orcid}
        person['sameAs'] = [f'https://orcid.org/{profile.orcid}']
    if profile.reviewer_expertise:
        person['knowsAbout'] = [s.strip() for s in profile.reviewer_expertise.split(',') if s.strip()]
    if user.profile_photo:
        person['image'] = absolute_url(request, reverse('publishing:public_author_photo', kwargs={'slug': slug}))
    person['workExample'] = [
        {
            '@type': 'ScholarlyArticle',
            'headline': r.manuscript.title[:110],
            'url': absolute_url(request, r.get_absolute_url()),
            'datePublished': r.publication_date.isoformat() if r.publication_date else None,
        }
        for r in records[:50]
    ]
    jsonld = {
        '@context': 'https://schema.org',
        '@type': 'ProfilePage',
        'url': page_url,
        'dateModified': profile.updated_at.isoformat(),
        'mainEntity': person,
    }
    breadcrumbs = {
        '@context': 'https://schema.org',
        '@type': 'BreadcrumbList',
        'itemListElement': [
            {'@type': 'ListItem', 'position': 1, 'name': 'Publishing', 'item': absolute_url(request, reverse('publishing:home'))},
            {'@type': 'ListItem', 'position': 2, 'name': 'Authors', 'item': absolute_url(request, reverse('publishing:authors'))},
            {'@type': 'ListItem', 'position': 3, 'name': user.full_name, 'item': page_url},
        ],
    }
    where = ', '.join(x for x in (profile.affiliation, profile.country) if x)
    description = (
        f'{user.full_name}{", " + where if where else ""}. '
        f'{len(records)} peer-reviewed article{"s" if len(records) != 1 else ""} published in Multition journals.'
    )
    return render(
        request,
        'publishing/public_author.html',
        {
            'profile': profile,
            'person': user,
            'initials': initials(user.full_name),
            'records': records,
            'page_seo': {
                'title': f'{user.full_name} | Author profile | Multition Academic Publishing',
                'description': description[:158],
                'og_type': 'profile',
                'og_image': person.get('image', ''),
                'jsonld_blocks': [safe_jsonld(jsonld), safe_jsonld(breadcrumbs)],
            },
        },
    )


def public_author_photo_view(request, slug):
    profile = get_object_or_404(public_author_profiles(), public_slug=slug)
    return photo_response(profile.user, public=True)


# ----------------------------------------------------------------------------- portal


@login_required(login_url='/publishing/login/')
def own_photo_view(request):
    return photo_response(request.user, public=False)


@login_required(login_url='/publishing/login/')
@require_POST
def update_photo_view(request):
    form = ProfilePhotoForm(request.POST, request.FILES)
    if form.is_valid():
        messages.success(request, form.save(request.user))
    else:
        for errors in form.errors.values():
            for error in errors:
                messages.error(request, error)
    return redirect('publishing:author_profile')


def public_page_status(user) -> dict:
    """What the author sees on their profile settings about their public page."""
    profile = getattr(user, 'publishing_profile', None)
    if profile is None:
        raise Http404
    published = published_records_for(user).count()
    live = profile.public_profile_enabled and published > 0 and user.is_active
    return {
        'published_count': published,
        'is_live': live,
        'url': author_profile_public_url(profile) if live else '',
    }


@login_required(login_url='/publishing/login/')
def my_data_view(request):
    from accounts.my_data import handle_my_data
    from publishing.portal_views import _portal_nav_context

    return handle_my_data(
        request,
        portal_label='Publishing portal',
        base_template='publishing/base_portal.html',
        cancel_url=reverse('publishing:author_profile'),
        menu=_portal_nav_context(request.user),
    )


@login_required(login_url='/publishing/login/')
def account_delete_view(request):
    from accounts.self_delete import handle_account_deletion
    from publishing.portal_views import _portal_nav_context

    return handle_account_deletion(
        request,
        portal_label='Publishing portal',
        base_template='publishing/base_portal.html',
        cancel_url=reverse('publishing:author_profile'),
        done_url=reverse('publishing:home'),
        menu=_portal_nav_context(request.user),
    )
