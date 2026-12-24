"""Where the links on the group home page lead. Their words are edited in the admin, on the Home page."""

from __future__ import annotations

from django.urls import reverse

from divisions.registry import Module
from divisions.services import first_module_url
from website.navigation import AI_CLOUD_ADDRESS, page_exists, products_url

PATH_PAGES = {
    'path-paper': 'publishing:journals_list',
    'path-internship': 'internships:opportunities_list',
}


def models_link() -> dict:
    """
    The AI cloud once it has a page. Until then the AI models of a division, or its products. Both pages
    state how far each one has come.
    """
    if page_exists(AI_CLOUD_ADDRESS):
        return {'label': 'See the AI cloud', 'url': AI_CLOUD_ADDRESS}
    models = first_module_url(Module.AI_MODELS)
    if models:
        return {'label': 'See our AI models', 'url': models}
    products = products_url()
    if products:
        return {'label': 'See what we are building', 'url': products}
    # Both pages are switched off or empty, but the question can still be asked.
    return {'label': 'Ask us about our models', 'url': reverse('website:contact')}


def home_paths(sections, models_url: str) -> list[dict]:
    """The "What brings you here?" links. A section with an unknown key has nowhere to go and is left out."""
    urls = {key: reverse(name) for key, name in PATH_PAGES.items()}
    # The contact form fills in the subject, see CONTACT_TOPICS in website/views.py.
    urls['path-data'] = f"{reverse('website:contact')}?topic=data-labelling#form"
    urls['path-model'] = models_url
    return [{'section': section, 'url': urls[section.section_key]} for section in sections if section.section_key in urls]
