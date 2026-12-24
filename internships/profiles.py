"""
Public intern pages.

Only accepted interns (an enrollment that was not terminated) get a public, indexable page.
Applicants, people still in review and rejected candidates have no public page at all (404), are
never in the sitemap, and their profile picture stays private. Interns can switch the page off.

The page shows only what an intern would put on a professional profile: name, picture, institution,
course, skills, bio, portfolio links, the internship(s) and verifiable certificates. Phone numbers,
emergency contacts and anything from the application stay private.
"""

from __future__ import annotations

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db.models import Exists, OuterRef
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_POST

from accounts.profile_media import (
    ProfilePhotoForm,
    initials,
    photo_response,
    unique_public_slug,
)
from internships.models import (
    InternshipEnrollment,
    InternshipProfile,
    IssuedCertificate,
)
from website.seo import absolute_url, list_page_seo, safe_jsonld


def public_intern_profiles():
    enrollments = InternshipEnrollment.objects.public().filter(intern=OuterRef('user'))
    return (
        InternshipProfile.objects.filter(public_profile_enabled=True, user__is_active=True)
        .filter(Exists(enrollments))
        .select_related('user')
    )


def ensure_public_slug(profile: InternshipProfile) -> str:
    if not profile.public_slug:
        profile.public_slug = unique_public_slug(InternshipProfile, profile.user.full_name, profile.user_id)
        profile.save(update_fields=['public_slug'])
    return profile.public_slug


def interns_directory_view(request):
    profiles = list(public_intern_profiles().order_by('user__full_name'))
    for profile in profiles:
        ensure_public_slug(profile)
    page = Paginator(profiles, 48).get_page(request.GET.get('page'))
    return render(
        request,
        'internships/public_interns.html',
        {
            'page_obj': page,
            'profiles': page.object_list,
            'page_seo': {
                **list_page_seo(request, page, 'Our interns | Multition Internship Programme'),
                'description': 'Students and graduates accepted into Multition Health Tech internships, with their skills and verified certificates.',
                'jsonld_blocks': [
                    safe_jsonld(
                        {
                            '@context': 'https://schema.org',
                            '@type': 'CollectionPage',
                            'name': 'Multition interns',
                            'url': absolute_url(request, request.path),
                            'mainEntity': {
                                '@type': 'ItemList',
                                'itemListElement': [
                                    {
                                        '@type': 'ListItem',
                                        'position': i,
                                        'name': p.user.full_name,
                                        'url': absolute_url(request, reverse('internships:public_intern', kwargs={'slug': p.public_slug})),
                                    }
                                    for i, p in enumerate(page.object_list, start=1)
                                ],
                            },
                        }
                    )
                ],
            },
        },
    )


def public_intern_view(request, slug):
    profile = get_object_or_404(public_intern_profiles(), public_slug=slug)
    user = profile.user
    enrollments = list(
        InternshipEnrollment.objects.public().filter(intern=user).select_related('department').order_by('-start_date')
    )
    certificates = list(
        IssuedCertificate.objects.filter(enrollment__intern=user, status=IssuedCertificate.Status.VALID).order_by(
            '-completion_date'
        )
    )
    skills = [s.strip() for s in (profile.skills_csv or '').split(',') if s.strip()]
    links = [u for u in (profile.portfolio_url, profile.github_url, profile.linkedin_url) if u]
    page_url = absolute_url(request, request.path)
    person = {
        '@type': 'Person',
        '@id': f'{page_url}#person',
        'name': user.full_name,
        'url': page_url,
        'mainEntityOfPage': page_url,
        'affiliation': {'@id': f"{absolute_url(request, '/')}#organization"},
    }
    if profile.institution:
        person['alumniOf'] = {'@type': 'EducationalOrganization', 'name': profile.institution}
    if profile.course_specialization:
        person['hasOccupation'] = {'@type': 'Occupation', 'name': f'Intern, {profile.course_specialization}'}
    if skills:
        person['knowsAbout'] = skills
    if profile.bio:
        person['description'] = profile.bio[:500]
    if links:
        person['sameAs'] = links
    if user.profile_photo:
        person['image'] = absolute_url(request, reverse('internships:public_intern_photo', kwargs={'slug': slug}))
    if certificates:
        person['hasCredential'] = [
            {
                '@type': 'EducationalOccupationalCredential',
                'name': c.internship_or_project_title,
                'credentialCategory': 'certificate',
                'url': absolute_url(request, c.get_verification_url()),
                'recognizedBy': {'@id': f"{absolute_url(request, '/')}#organization"},
            }
            for c in certificates
        ]
    jsonld = {'@context': 'https://schema.org', '@type': 'ProfilePage', 'url': page_url, 'mainEntity': person}
    if profile.updated_at:
        jsonld['dateModified'] = profile.updated_at.isoformat()
    title_bits = [user.full_name, 'Intern' + (f', {enrollments[0].department.name}' if enrollments else '')]
    description = (
        f'{user.full_name} is a Multition Health Tech intern'
        + (f' from {profile.institution}' if profile.institution else '')
        + (f'. Skills: {", ".join(skills[:6])}' if skills else '')
        + '.'
    )
    return render(
        request,
        'internships/public_intern.html',
        {
            'profile': profile,
            'person': user,
            'initials': initials(user.full_name),
            'enrollments': enrollments,
            'certificates': certificates,
            'skills': skills,
            'page_seo': {
                'title': f'{" | ".join(title_bits)} | Multition Internships',
                'description': description[:158],
                'og_type': 'profile',
                'og_image': person.get('image', ''),
                'jsonld_blocks': [safe_jsonld(jsonld)],
            },
        },
    )


def public_intern_photo_view(request, slug):
    profile = get_object_or_404(public_intern_profiles(), public_slug=slug)
    return photo_response(profile.user, public=True)


@login_required(login_url='/internships/login/')
def own_photo_view(request):
    return photo_response(request.user, public=False)


@login_required(login_url='/internships/login/')
@require_POST
def update_photo_view(request):
    form = ProfilePhotoForm(request.POST, request.FILES)
    if form.is_valid():
        messages.success(request, form.save(request.user))
    else:
        for errors in form.errors.values():
            for error in errors:
                messages.error(request, error)
    return redirect('internships:profile')


def public_page_status(user) -> dict:
    profile = getattr(user, 'internship_profile', None)
    accepted = InternshipEnrollment.objects.accepted().filter(intern=user).exists()
    live = bool(profile) and public_intern_profiles().filter(pk=profile.pk).exists()
    return {
        'is_accepted': accepted,
        'is_live': live,
        'url': reverse('internships:public_intern', kwargs={'slug': ensure_public_slug(profile)}) if live else '',
    }


@login_required(login_url='/internships/login/')
def my_data_view(request):
    from accounts.my_data import handle_my_data
    from internships.portal_views import _ims_nav_context

    return handle_my_data(
        request,
        portal_label='Internship portal',
        base_template='internships/base_portal.html',
        cancel_url=reverse('internships:profile'),
        menu=_ims_nav_context(request.user),
    )


@login_required(login_url='/internships/login/')
def account_delete_view(request):
    from accounts.self_delete import handle_account_deletion
    from internships.portal_views import _ims_nav_context

    return handle_account_deletion(
        request,
        portal_label='Internship portal',
        base_template='internships/base_portal.html',
        cancel_url=reverse('internships:profile'),
        done_url=reverse('internships:home'),
        menu=_ims_nav_context(request.user),
    )
