"""One way to draw the list page behind an entry of a division's menu. How to use it: docs/DIVISIONS.md."""

from __future__ import annotations

from collections.abc import Callable, Iterable

from django.core.paginator import Paginator
from django.db.models import QuerySet
from django.shortcuts import render

from divisions.registry import Module
from divisions.services import division_context, module_url
from multition.addresses import main_url
from website.seo import INDEXABLE, build_item_list_schema, build_page_seo_bundle

PER_PAGE = 20


def render_module_list(
    request,
    division,
    module: Module,
    template: str,
    *,
    records: QuerySet,
    heading: str,
    description: str,
    link: Callable[[object], tuple[str, str]] | None = None,
    prepare: Callable[[Iterable], list] | None = None,
    context: dict | None = None,
):
    """
    Draw one page of ``records`` with a template that extends ``base_division_list.html``.

    ``records`` needs a fixed order. ``link`` returns the name and the permanent address of a record. Leave
    it out when the records have no public page of their own. ``prepare`` gets the records of the page and
    returns them with whatever the template needs on top, so that it costs one query a page.
    """
    page = Paginator(records, PER_PAGE).get_page(request.GET.get('page'))
    if prepare:
        page.object_list = prepare(page.object_list)
    address = module_url(division, module)
    title = f'{module.label} | {division.full_name}'
    canonical = main_url(request, address)
    if page.number > 1:
        title = f'{module.label}, page {page.number} | {division.full_name}'
        canonical = f'{canonical}?page={page.number}'

    schemas = []
    if link and page:
        schemas.append(
            build_item_list_schema(
                request, f'{division.full_name}: {module.label}', [link(record) for record in page], start=page.start_index()
            )
        )
    seo = build_page_seo_bundle(
        request,
        title=title,
        description=description,
        breadcrumbs=[(division.name, division.get_absolute_url()), (module.label, address)],
        schemas=schemas,
    )
    # Each page of a long list is a page of its own for search engines, at one address. A page number that does
    # not exist, "?page=1" and other parameters show the same records again, so they are not indexed.
    if not page:
        robots = 'noindex, follow'
    elif request.GET.urlencode() == (f'page={page.number}' if page.number > 1 else ''):
        robots = INDEXABLE
    else:
        robots = ''
    seo['page_seo'].update(canonical_url=canonical, robots=robots)

    response = render(
        request,
        template,
        {
            **division_context(division),
            'heading': heading,
            'description': description,
            'page_obj': page,
            'list_url': address,
            **(context or {}),
            **seo,
        },
    )
    if robots:
        # The header wins over the rule in SeoHeadersMiddleware for addresses with parameters.
        response['X-Robots-Tag'] = robots
    return response
