from django.http import Http404
from django.shortcuts import render
from django.utils.module_loading import import_string
from django.utils.text import Truncator

from divisions.home import home_sections, home_templates
from divisions.registry import providers
from divisions.services import division_context, visible_modules
from website.seo import build_page_seo_bundle, build_webpage_schema


def _placeholder(request, division, heading):
    # Not indexed: search engines should first meet the finished page.
    seo = {'title': f'{heading} | {division.full_name}', 'description': division.full_name, 'robots': 'noindex, follow'}
    return render(
        request,
        'divisions/placeholder.html',
        {**division_context(division), 'heading': heading, 'page_seo': seo},
    )


def division_home_view(request, division):
    sections = home_sections(division)
    hero = sections['hero']
    title = f'{division.full_name} | {hero.title}'
    description = Truncator(' '.join(hero.text.split()) or f'{division.full_name}, a division of Multition.').chars(160)
    seo = build_page_seo_bundle(
        request,
        title=title,
        description=description,
        breadcrumbs=[(division.name, division.get_absolute_url())],
        schemas=[build_webpage_schema(request, title=title, description=description)],
    )
    return render(request, home_templates(division), {**division_context(division), 'home': sections, **seo})


def division_module_view(request, division, module):
    """Show a module page, or 'not found' when the module is off or has nothing published."""
    if module not in visible_modules(division):
        raise Http404('This division has nothing published here.')
    view = providers[module].view
    if view:
        return import_string(view)(request, division)
    return _placeholder(request, division, module.label)
