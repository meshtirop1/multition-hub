"""
The first journals of Agriculture, Transport and Tourism. Health has its own in ``seed_publishing``.

A journal that exists is never changed here, so the words can be edited in the admin.
"""

from __future__ import annotations

from decimal import Decimal

from django.db import transaction

from divisions.models import Division
from divisions.services import invalidate_divisions
from publishing.models import Journal, PublisherBrandTemplate

BEFORE_THE_FIRST = 'First journal in preparation'
OPEN = 'Open-access journals'

# What all of them share. Only what the system does today.
SHARED = {
    'publication_frequency': 'Articles appear as soon as they are ready, collected in issues',
    'author_guidelines': (
        'Write in the Word template that all Multition journals share. It explains the paper size, the fonts, the '
        'equations and the numbered references.'
    ),
    'submission_requirements': (
        'Original work that is not under review anywhere else, a statement about data, conflicts of interest and the '
        'use of AI, ethical approval where people or animals took part, and a copy without the names of the authors.'
    ),
    'editorial_policy': (
        'We first check that a paper is complete and follows the template. Then independent reviewers read it without '
        'knowing who wrote it. A named editor makes each decision.'
    ),
    'publication_ethics': (
        'We ask authors, reviewers and editors to follow the guidance of COPE. Authors say how they used AI. '
        'Corrections and retractions stay visible on the page of the article.'
    ),
    'review_model': Journal.ReviewModel.DOUBLE_BLIND,
    'required_reviewers_count': 2,
    'citation_style': Journal.CitationStyle.IEEE,
    'ai_screening_enabled': True,
    'ai_review_threshold_pct': Decimal('35.00'),
    'similarity_screening_enabled': True,
    'similarity_review_threshold_pct': Decimal('20.00'),
    'is_active': True,
}


def _board(*fields: str) -> str:
    chairs = ['Editor-in-Chief', *(f'{field} Editor' for field in fields)]
    return '\n'.join(f'{chair}: position open, apply via editorial@multition.com' for chair in chairs)


# Department, code, colours of the published paper (main, accent, tint) and the words of the journal.
JOURNALS = [
    ('agriculture', 'MJSAFS', ('#2C4F16', '#4E7A26', '#F0F5E8'), {
        'slug': 'multition-journal-smart-agriculture-food-systems',
        'title': 'Multition Journal of Smart Agriculture & Food Systems',
        'short_title': 'Multition J. Smart Agric. Food Syst.',
        'tagline': 'Farming with data: pictures, sensors, forecasts and the way food reaches people.',
        'description': (
            'A peer-reviewed journal about digital tools on the farm and along the food chain, from drone pictures and '
            'soil sensors to storage, markets and food security.'
        ),
        'research_scope': (
            'Remote sensing of crops, farm machines and sensors, yield forecasts, livestock monitoring, storage and '
            'losses after harvest, food supply chains, markets for small farms, and food security.'
        ),
        'editorial_board': _board('Remote Sensing', 'Food Systems & Economics'),
        'is_featured': True,
    }),
    ('agriculture', 'MJCSW', ('#4A3A1A', '#8A6414', '#F8F3E6'), {
        'slug': 'multition-journal-crop-soil-water-research',
        'title': 'Multition Journal of Crop, Soil & Water Research',
        'short_title': 'Multition J. Crop Soil Water Res.',
        'tagline': 'Field trials, plant health, living soil and careful use of water.',
        'description': (
            'A peer-reviewed journal for work in the field and the laboratory on how crops grow, how soil stays '
            'fertile and how farms manage with the water they have.'
        ),
        'research_scope': (
            'Agronomy and field trials, crop diseases and pests, plant breeding, soil fertility and erosion, '
            'irrigation, drought, and farming in a changing climate.'
        ),
        'editorial_board': _board('Agronomy & Plant Health', 'Soil & Water'),
    }),
    ('transport', 'MJITM', ('#6E2C07', '#A8430A', '#FCF0E8'), {
        'slug': 'multition-journal-intelligent-transport-mobility',
        'title': 'Multition Journal of Intelligent Transport & Mobility',
        'short_title': 'Multition J. Intell. Transp. Mobil.',
        'tagline': 'How people and vehicles move, and how data can plan it better.',
        'description': (
            'A peer-reviewed journal about traffic, public transport and new ways to travel, with a place for studies '
            'from cities where minibuses, motorcycles and walking carry most people.'
        ),
        'research_scope': (
            'Traffic sensing and video, travel demand, public transport and minibus networks, connected and electric '
            'vehicles, walking and cycling, transport planning, and equal access to transport.'
        ),
        'editorial_board': _board('Traffic Data & AI', 'Public Transport & Planning'),
        'is_featured': True,
    }),
    ('transport', 'MJRSL', ('#1F2F46', '#9A5B00', '#F3F5F9'), {
        'slug': 'multition-journal-road-safety-logistics',
        'title': 'Multition Journal of Road Safety & Logistics',
        'short_title': 'Multition J. Road Saf. Logist.',
        'tagline': 'Fewer crashes, better roads and goods that arrive on time.',
        'description': (
            'A peer-reviewed journal about why crashes happen and how to prevent them, and about moving goods safely '
            'and at a fair cost.'
        ),
        'research_scope': (
            'Crash analysis and near misses, road design, driver behaviour and fatigue, vehicle maintenance, freight '
            'and corridors, delivery in cities, cold chains, and care after a crash.'
        ),
        'editorial_board': _board('Road Safety', 'Freight & Logistics'),
    }),
    ('tourism', 'MJSTH', ('#5E1F3E', '#A8437A', '#FBEFF5'), {
        'slug': 'multition-journal-sustainable-tourism-hospitality',
        'title': 'Multition Journal of Sustainable Tourism & Hospitality',
        'short_title': 'Multition J. Sustain. Tour. Hosp.',
        'tagline': 'Tourism that lasts, for guests, for hosts and for the place itself.',
        'description': (
            'A peer-reviewed journal about how tourism and hospitality can earn a living for people without using up '
            'the places that visitors come to see.'
        ),
        'research_scope': (
            'Visitor forecasts, hotels and restaurants, guest experience, tourism work and training, tourism run by '
            'communities, digital booking, climate and seasons, and tourism policy.'
        ),
        'editorial_board': _board('Hospitality Management', 'Tourism Economics & Data'),
        'is_featured': True,
    }),
    ('tourism', 'MJHWT', ('#3F2A5C', '#8F5320', '#F5F1FA'), {
        'slug': 'multition-journal-heritage-wildlife-tourism',
        'title': 'Multition Journal of Heritage & Wildlife Tourism',
        'short_title': 'Multition J. Herit. Wildl. Tour.',
        'tagline': 'Parks, wildlife, culture and historic places, and the people who visit them.',
        'description': (
            'A peer-reviewed journal about visits to nature and to places with a history: what they protect, what they '
            'harm and who gains from them.'
        ),
        'research_scope': (
            'National parks and conservancies, wildlife monitoring, how many visitors a place can take, museums and '
            'historic sites, living culture, guiding, and income for neighbouring communities.'
        ),
        'editorial_board': _board('Wildlife & Conservation', 'Culture & Heritage'),
    }),
]


def journals_in_the_way() -> list[Journal]:
    """Journals that somebody made with the address of one of these, but with another code. They stay as they are."""
    codes = {words['slug']: code for _, code, _, words in JOURNALS}
    return [journal for journal in Journal.objects.filter(slug__in=codes) if journal.code != codes[journal.slug]]


@transaction.atomic
def open_department_journals() -> list[Journal]:
    """Create the journals that are missing. Returns the new ones. A department that was removed gets none."""
    taken = {journal.slug for journal in journals_in_the_way()}
    divisions = {division.slug: division for division in Division.objects.all()}
    created = []
    for slug, code, (main, accent, tint), words in JOURNALS:
        division = divisions.get(slug)
        if division is None or words['slug'] in taken:
            continue
        journal, is_new = Journal.objects.get_or_create(code=code, defaults={**SHARED, **words, 'division': division})
        if not is_new:
            continue
        PublisherBrandTemplate.objects.create(
            journal=journal,
            name=f'{code} official layout',
            publisher_name=f'Multition Academic Press ({division.full_name})',
            primary_color_hex=main,
            accent_color_hex=accent,
            tint_color_hex=tint,
        )
        created.append(journal)
    for division in Division.objects.filter(pk__in=Journal.objects.filter(is_active=True).values('division')):
        lines = [line.strip() for line in division.highlights.splitlines()]
        if BEFORE_THE_FIRST in lines:
            without = [line for line in lines if line != OPEN]
            division.highlights = '\n'.join(OPEN if line == BEFORE_THE_FIRST else line for line in without)
            division.save(update_fields=['highlights'])
    invalidate_divisions()
    return created
