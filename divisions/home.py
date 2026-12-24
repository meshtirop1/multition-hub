"""What a division home page shows: words from ``HomeBlock`` and records from the apps that own them."""

from __future__ import annotations

from divisions.models import Division, HomeBlock
from divisions.registry import Module
from divisions.services import (
    editorial_board_url,
    module_action_url,
    module_highlights,
    module_is_on,
    module_url,
    service_request_label,
    visible_modules,
)

Section = HomeBlock.Section

# A longer list ends with a link to the module's own page.
RECORDS_SHOWN = 8
# Used for a section whose words nobody has written yet.
DEFAULT_TITLES = {
    Section.SERVICES: 'Services',
    Section.PRODUCTS: 'Products, at their real stage',
    Section.JOURNALS: 'Journals',
    Section.INTERNSHIPS: 'Internships',
}
DEFAULT_BUTTONS = {
    Section.SERVICES: 'Ask about a service',
    Section.JOURNALS: 'Submit a paper',
    Section.PLANNED_JOURNAL: 'Join the editorial board',
    Section.INTERNSHIPS: 'See open internships',
}


def home_templates(division: Division) -> list[str]:
    """The template of the division's picture language, then the plain one."""
    return [f'divisions/home/{division.motif}.html', 'divisions/home/plain.html']


def home_sections(division: Division) -> dict:
    """
    Everything the home templates need. A section with nothing to show is empty.

    Costs one query for the words and one for each visible module with highlights, however many rows exist.
    """
    words, services = {}, []
    buttons = {**DEFAULT_BUTTONS, Section.HERO: service_request_label(division)}
    for block in division.home_blocks.all():
        block.button = block.button or buttons.get(block.section, '')
        if block.section == Section.SERVICE:
            services.append(block)
        else:
            words[block.section] = block

    def words_for(section):
        return words.get(section) or HomeBlock(
            section=section,
            title=DEFAULT_TITLES.get(section, division.name),
            button=buttons.get(section, ''),
        )

    def records(section, module):
        found = module_highlights(division, module, RECORDS_SHOWN + 1)
        if not found:
            return None
        more_url = module_url(division, module) if len(found) > RECORDS_SHOWN else ''
        return {
            'words': words_for(section),
            'items': found[:RECORDS_SHOWN],
            'more_url': more_url,
            'action_url': module_action_url(module),
        }

    journals = records(Section.JOURNALS, Module.JOURNALS)
    sections = {
        'hero': words_for(Section.HERO),
        'services': None,
        'products': records(Section.PRODUCTS, Module.PRODUCTS),
        'promise': words.get(Section.PROMISE),
        'journals': journals,
        'planned_journal': None,
        'internships': None,
    }
    # The rows written here stand in until the division has services of its own that can be requested.
    offered = records(Section.SERVICES, Module.SERVICES)
    if offered:
        sections['services'] = offered
    elif services and module_is_on(division, Module.SERVICES):
        sections['services'] = {'words': words_for(Section.SERVICES), 'items': services}
    # Once the division has an open journal, the call for a founding board is out of date.
    if Section.PLANNED_JOURNAL in words and not journals and module_is_on(division, Module.JOURNALS):
        sections['planned_journal'] = {
            'words': words[Section.PLANNED_JOURNAL], 'board_url': editorial_board_url(division),
        }
    if Module.INTERNSHIPS in visible_modules(division):
        sections['internships'] = {
            'words': words_for(Section.INTERNSHIPS), 'url': module_url(division, Module.INTERNSHIPS),
        }
    return sections
