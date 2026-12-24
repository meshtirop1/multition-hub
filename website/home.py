"""Where the links on the group home page lead. Their words are edited in the admin, on the Home page."""

from __future__ import annotations

from django.urls import reverse

from website.navigation import AI_CLOUD_ADDRESS, page_exists, products_url

PATH_PAGES = {
    'path-paper': 'publishing:journals_list',
    'path-internship': 'internships:opportunities_list',
    'path-data': 'website:partnerships',
}


def models_link() -> dict:
    """The AI cloud once it has a page. Until then the products page, which states each real stage."""
    if page_exists(AI_CLOUD_ADDRESS):
        return {'label': 'See the AI cloud', 'url': AI_CLOUD_ADDRESS}
    if products_url():
        return {'label': 'See what we are building', 'url': products_url()}
    # The products page is switched off or empty, but the question can still be asked.
    return {'label': 'Ask us about our models', 'url': reverse('website:contact')}


def home_paths(sections) -> list[dict]:
    """The "What brings you here?" links. A section with an unknown key has nowhere to go and is left out."""
    urls = {key: reverse(name) for key, name in PATH_PAGES.items()}
    urls['path-model'] = models_link()['url']
    return [{'section': section, 'url': urls[section.section_key]} for section in sections if section.section_key in urls]
