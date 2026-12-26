"""
Bring a new wording of the public pages to a site that already has its texts in the database.

The texts are copied to the database once and edited in the admin after that. A better default therefore never
reaches a running site by itself. ``apply_new_texts`` replaces a stored text only while it is still, letter for
letter, the old default. A text that somebody edited stays as it is.

``OLD_TEXTS`` holds a fingerprint of each replaced default. The new texts of the pages come from
``cms_defaults``, those of the division home pages from ``DIVISION_TEXTS``.
"""

from __future__ import annotations

import hashlib

from django.db import transaction

from divisions.models import HomeBlock
from website.cms_defaults import DEFAULT_PAGES, DEFAULT_SITE_SETTINGS
from website.models import PageSection, SitePage, SiteSettings

SECTION_FIELDS = ('eyebrow', 'heading', 'body')

# The text (page and field, or page, section and field) and the fingerprint of its old default, or several in a tuple.
OLD_TEXTS = {
    'about/eyebrow': 'e2000f739062d524',
    'about/headline': 'd94e223ac6b56a84',
    'about/lead_paragraph': 'a1dfd0d5d9c8603c',
    'about/meta_description': '1c7f0ac9fb877bcf',
    'about/mission/body': '7ed6203deec3c923',
    'about/mission/eyebrow': 'e6b85bfbf55020aa',
    'about/mission/heading': 'ae06aa0a79f5f21d',
    'about/nav_label': 'e7d4ab7f4adbe736',
    'about/notice_body': 'a4b0b713293f7911',
    'about/notice_title': '82242a005c8e5d5d',
    'about/principle-evidence/body': '93e8659b53ed4aa7',
    'about/principle-interop/body': '62b7de401c59ed3c',
    'about/principle-interop/heading': '07d034e7c48fe278',
    'about/principle-ip/body': 'de2e7de19613a9f4',
    'about/principle-ip/heading': '97bee32cc17c98d7',
    'about/principle-local/body': '1ec188804f0c3bab',
    'about/principle-local/heading': '8ef04460c120927b',
    'about/principle-privacy/body': 'ccc7dcb5711893d0',
    'about/principle-privacy/heading': 'dcad2c4b2c09d166',
    'about/principle-safety/body': 'c9799286eed17ed3',
    'about/principle-safety/heading': '26c167dae0615cff',
    'about/principles-intro/eyebrow': '466f852de48dcaca',
    'about/principles-intro/heading': '8297fa87e9365640',
    'about/vision/body': 'd30d3ffa4b12026e',
    'about/vision/eyebrow': 'c587c2601ccfc456',
    'about/vision/heading': '75a4b263ce6312f5',
    'about/meta_title': '3cc01fe818f117ec',
    'calls/eyebrow': '3af4f0cadcc88324',
    'calls/headline': 'cb37f9230e388589',
    'calls/lead_paragraph': '7385b9f2ada7c541',
    'calls/meta_description': '7ccf2cfeedc8853c',
    'calls/meta_title': ('4ae3ee02428c988a', '4cd7162168fd7d69'),
    'calls/nav_label': '1fcae8fd9de857ea',
    'careers/closing_body': '882329838b2e6992',
    'careers/closing_heading': '26916cd31277c5a0',
    'careers/eyebrow': '5b02403c784ed19c',
    'careers/headline': '8f00f74a995e9175',
    'careers/lead_paragraph': 'd10c248378caf8da',
    'careers/meta_description': '8ce4acaae5903148',
    'careers/no-open-roles/body': '6bca4bc45a8e0fe4',
    'careers/no-open-roles/heading': 'b06ffed3ec434cd3',
    'careers/notice_body': 'a0e4fc93e5f96729',
    'careers/notice_title': '0cd841679875b10d',
    'careers/meta_title': '82005618d51f9815',
    'contact/channel-general/body': '3cd98413c3c56746',
    'contact/channel-general/heading': 'e975833a16ebeda1',
    'contact/channel-privacy/body': '01d6a78680fa6636',
    'contact/channel-privacy/heading': 'e7bc073b2a8a5d98',
    'contact/closing_heading': '02b5b0ca191c62dc',
    'contact/eyebrow': '1195c39c2ceb5efb',
    'contact/headline': 'a0371ab55bf31f4a',
    'contact/lead_paragraph': '2ea37e21903e5664',
    'contact/meta_description': '55502e6f34b716a6',
    'contact/notice_body': '64b060c3eb769b30',
    'contact/notice_title': '2d1946180b133083',
    'contact/meta_title': 'f14b1f9692d3e649',
    'home/headline': 'd4070c5918edbaf3',
    'home/meta_title': ('ba95cdb9b8781c0f', '09ba6b7bd08c32cc'),
    'home/meta_description': 'bfd7949902031309',
    'insights/eyebrow': 'd3cb16b7639ec312',
    'insights/headline': '17c1d7ac11db0f27',
    'insights/lead_paragraph': '465f1ce012cb462a',
    'insights/meta_description': 'c9a7b991198cf9f4',
    'insights/meta_title': ('3c612df9bec6518e', '15c3f905e221d078'),
    'insights/nav_label': 'd3cb16b7639ec312',
    'legal-accessibility/accessibility-practices/body': '50a4fb23f877c96c',
    'legal-accessibility/accessibility-practices/heading': '5dd556dd6f37b64a',
    'legal-accessibility/eyebrow': 'd3368cbffe23c98d',
    'legal-accessibility/headline': '78d4fc94c0851305',
    'legal-accessibility/lead_paragraph': '11000e0a039fbd99',
    'legal-accessibility/meta_description': '5ad41c7cb53fa316',
    'legal-accessibility/meta_title': 'e3a0d269175f251c',
    'legal-privacy/eyebrow': 'f91771a70ce37f47',
    'legal-privacy/headline': 'd505b327c304bbb8',
    'legal-privacy/meta_description': '07cb59b59eb8fa07',
    'legal-privacy/meta_title': ('a7e085b7f99c5132', '025ba68ea2b0a4b1'),
    'legal-privacy/nav_label': '2882a42dc82e4e7f',
    'legal-privacy/pp-automated/body': '931ebd424560b73e',
    'legal-privacy/pp-cookies/body': ('1a21018a1d9bea77', 'f647d92acc5f8d96'),
    'legal-privacy/pp-retention/body': 'd0873ed584d93163',
    'legal-terms/eyebrow': '5ce473d8cdd0d3da',
    'legal-terms/headline': 'be0a6a7d25ba7e07',
    'legal-terms/meta_description': '68d068b1cb10a4fe',
    'legal-terms/meta_title': ('372bab7239fb9fa7', 'a3eff5f54f61130f'),
    'legal-terms/nav_label': '95e6cd37630dda8c',
    'legal-terms/notice_body': '4eabb1dfaafb5b99',
    'legal-terms/t-ip/body': 'aff7ac15754c3c2f',
    'legal-terms/t-maturity/body': '52f1e7da82f3c7ce',
    'papers/eyebrow': '1a679a11f1a23c11',
    'papers/headline': 'e6be61ae9a6d218e',
    'papers/lead_paragraph': 'f796f8c270610195',
    'papers/meta_description': 'd1c0faa84e259d73',
    'papers/meta_title': ('6d291ff3e0a4f99e', '35546ba973fdf5fe'),
    'papers/nav_label': 'e6be61ae9a6d218e',
    'partnerships/closing_body': 'f8ec793b1b855e83',
    'partnerships/closing_heading': 'c814b43c75eea38f',
    'partnerships/eyebrow': '0953ca9c67da7e01',
    'partnerships/headline': '9e2387d9d9e08cfe',
    'partnerships/lead_paragraph': '0756f87993afc401',
    'partnerships/meta_description': '400f5cf75fae7011',
    'partnerships/notice_body': '6f0c930263b8b379',
    'partnerships/notice_title': '9f81b888fbbb59b3',
    'partnerships/pathway-hospitals/body': '04fd72df04a11dc4',
    'partnerships/pathway-hospitals/heading': 'ef534abea1ecd414',
    'partnerships/pathway-labs/body': '84da971395463b93',
    'partnerships/pathway-labs/heading': '833f5e431270481a',
    'partnerships/pathway-tech/body': 'b95d6aafcb7ad77b',
    'partnerships/pathway-tech/heading': '2e9ab4392d5036ea',
    'partnerships/pathway-universities/body': '08b664e01673ac94',
    'partnerships/pathway-universities/heading': '8d8107e691c37466',
    'partnerships/meta_title': 'a32790f9447e92a4',
    'research/cardio/body': '5b87710ea9239d6b',
    'research/cardio/heading': '1a88cac1fb9a8f58',
    'research/diabetes/body': '87c4e023cabe4917',
    'research/diabetes/heading': 'a3b01c082a910607',
    'research/eight_gates/body': '37464e2f25705391',
    'research/eight_gates/heading': '8bd784b0abf15d6e',
    'research/evaluation-standards/body': 'f0ac3663401b0516',
    'research/evaluation-standards/heading': '725c49d01aa7ebfc',
    'research/eyebrow': '5f0c61d0dbadb635',
    'research/headline': 'fa6133d694892271',
    'research/lead_paragraph': '8676027cf2d918c8',
    'research/meta_description': '4a10088914b5b422',
    'research/meta_title': ('e3be14eeee8c6712', '525b614fff671bbf'),
    'research/model-documentation/body': '09b22b1e6bdf44a5',
    'research/model-documentation/heading': '97e322f6516683a5',
    'research/nav_label': '5f0c61d0dbadb635',
    'research/registry-header/body': 'f45a31d3b94d2f9b',
    'research/registry-header/eyebrow': '052f12169b6aa675',
    'research/registry-header/heading': '2a96f08a908a6d8c',
    'research/research_pathway/body': 'ff49b87373de1d64',
    'research/research_pathway/heading': '8d250f2a524d1ea0',
    'settings/legal_status_note': '186c22d3d7076d4c',
    'settings/masthead_subtitle': 'd4070c5918edbaf3',
    'settings/tagline': '10c76e3e04d88259',
    'submit-manuscript/meta_title': '268be0b2e3e7981c',
    'technologies/meta_title': '2a78eae926379cca',
}

# Division, section, title of the block, field, old text, new text.
DIVISION_TEXTS = [
    (
        'health', 'hero', 'Clinical AI that a doctor can question', 'text',
        'We label medical data, test clinical models and build hospital software. Every result shows its evidence '
        'and goes to a clinician before it reaches a patient.',
        'We label medical data, test clinical models and build hospital software. Our own models are still '
        'research, and the decision about a patient always belongs to a clinician.',
    ),
    (
        'health', 'service', 'Medical data annotation', 'note',
        'Data is de-identified before anyone opens it',
        'Labelling starts only after a named person confirms that the data is de-identified',
    ),
    (
        'health', 'journals', 'Open-access journals', 'text',
        'Peer review by at least two people, and a named editor behind every decision.',
        'Independent peer review, and a named editor behind every decision.',
    ),
    (
        'health', 'internships', 'Learn clinical AI on real projects', 'text',
        'Interns work with de-identified data only, under a named supervisor.',
        'Real tasks, a named supervisor and a certificate that anyone can check.',
    ),
    (
        'agriculture', 'promise', 'Farm data belongs to the farmer', 'text',
        "A farm's location is hidden from the people who label its pictures.\n\n"
        'Farmers agree before their data is used, and can take it back.\n\n'
        'Results go back to the farm, in the language the farmer reads.',
        'We remove the GPS position from pictures before the people who label them see them.\n\n'
        'Labelling starts only after a named person confirms that the location of the farm is hidden.',
    ),
    (
        'transport', 'promise', 'Nobody is followed', 'text',
        'Faces and number plates are blurred before a person sees the video. We count journeys, never individuals.',
        'Labelling starts only after a named person confirms that faces and number plates are blurred.',
    ),
]


def fingerprint(text: str) -> str:
    return hashlib.sha256(text.replace('\r\n', '\n').strip().encode()).hexdigest()[:16]


def _replace(record, name: str, wanted: dict[str, str]) -> dict[str, str]:
    """Put each new text in its field when it still holds an old default. Returns the changed fields with their names."""
    changed = {}
    for field, new in wanted.items():
        old = OLD_TEXTS.get(f'{name}/{field}', ())
        if fingerprint(getattr(record, field)) in ((old,) if isinstance(old, str) else old):
            setattr(record, field, new)
            changed[field] = f'{name}/{field}'
    return changed


def _changed_records():
    """Each record with the fields that got a new text. Nothing is saved here. The records stay locked until the end."""
    settings = SiteSettings.objects.select_for_update().first()
    if settings:
        yield settings, _replace(settings, 'settings', DEFAULT_SITE_SETTINGS)

    pages = {page.slug: page for page in SitePage.objects.select_for_update()}
    sections = {}
    for section in PageSection.objects.select_for_update().filter(page__in=pages.values()):
        # A page can have two sections with one key, for example a draft beside the published one.
        sections.setdefault((section.page_id, section.section_key), []).append(section)
    for spec in DEFAULT_PAGES:
        page = pages.get(spec['slug'])
        if page is None:
            continue
        yield page, _replace(page, page.slug, {field: new for field, new in spec.items() if isinstance(new, str)})
        for wanted in spec['sections']:
            texts = {field: wanted.get(field, '') for field in SECTION_FIELDS}
            for section in sections.get((page.pk, wanted['section_key']), ()):
                yield section, _replace(section, f'{page.slug}/{section.section_key}', texts)

    for division, place, title, field, old, new in DIVISION_TEXTS:
        blocks = HomeBlock.objects.select_for_update(of=('self',))
        for block in blocks.filter(division__slug=division, section=place, title=title):
            if getattr(block, field).replace('\r\n', '\n').strip() == old:
                setattr(block, field, new)
                yield block, {field: f'{division} home/{title}/{field}'}


@transaction.atomic
def apply_new_texts(*, save: bool = True) -> list[str]:
    """Replace every text that nobody edited. Returns the names of the texts, also when ``save`` is off."""
    names = []
    for record, changed in _changed_records():
        if changed and save:
            stamps = [field.name for field in record._meta.concrete_fields if getattr(field, 'auto_now', False)]
            record.save(update_fields=[*changed, *stamps])
        names += changed.values()
    return names


def missing_sections() -> list[str]:
    """Sections of the default pages that this site does not have. Somebody may have removed them on purpose."""
    here = set(PageSection.objects.values_list('page__slug', 'section_key'))
    slugs = {slug for slug, _ in here}
    return [
        f'{spec["slug"]}/{wanted["section_key"]}'
        for spec in DEFAULT_PAGES if spec['slug'] in slugs
        for wanted in spec['sections'] if (spec['slug'], wanted['section_key']) not in here
    ]
