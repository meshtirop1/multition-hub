from django.http import Http404
from django.shortcuts import render
from django.utils.module_loading import import_string

from divisions.registry import providers
from divisions.services import division_context, visible_modules


def _placeholder(request, division, heading):
    # Not indexed: search engines should first meet the finished page.
    seo = {'title': f'{heading} | {division.full_name}', 'description': division.full_name, 'robots': 'noindex, follow'}
    return render(
        request,
        'divisions/placeholder.html',
        {**division_context(division), 'heading': heading, 'page_seo': seo},
    )


def division_home_view(request, division):
    return _placeholder(request, division, division.name)


def division_module_view(request, division, module):
    """Show a module page, or 'not found' when the module is off or has nothing published."""
    if module not in visible_modules(division):
        raise Http404('This division has nothing published here.')
    view = providers[module].view
    if view:
        return import_string(view)(request, division)
    return _placeholder(request, division, module.label)
