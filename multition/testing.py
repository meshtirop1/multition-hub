"""Small test factories shared by the operations, privacy, indexing and payments test suites."""

from __future__ import annotations

import itertools
import os
from decimal import Decimal
from unittest import mock

from django.utils import timezone

_seq = itertools.count(1)


class EdgeAnalysisOn:
    """For test classes that need answers from the edge program, which is switched off unless somebody turns it on."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.enterClassContext(mock.patch.dict(os.environ, {'CLINICAL_ANALYSIS_ENABLED': 'true'}))


def make_user(email: str | None = None, **extra):
    from accounts.models import User

    n = next(_seq)
    return User.objects.create_user(
        email=email or f'user{n}@example.org',
        password='StrongPass!2026x',
        full_name=extra.pop('full_name', f'Test User {n}'),
        **extra,
    )


def health_division():
    """The Health division every database gets from the seed migration."""
    from divisions.models import Division

    return Division.objects.get(slug='health')


def make_journal(code: str = 'TSTJ'):
    from publishing.models import Journal

    return Journal.objects.create(
        division=health_division(),
        code=code,
        slug=f'test-journal-{code.lower()}',
        title=f'Test Journal {code}',
        description='A journal used in tests.',
        research_scope='Testing.',
        issn_electronic='1234-5678',
    )


def make_manuscript(journal, author, **extra):
    from publishing.models import Manuscript

    return Manuscript.objects.create(
        journal=journal,
        submitting_author=author,
        title=extra.pop('title', 'A Study of Test Fixtures'),
        abstract=extra.pop('abstract', 'Abstract text.'),
        keywords=extra.pop('keywords', 'testing, fixtures'),
        status=extra.pop('status', Manuscript.Status.ACCEPTED),
        **extra,
    )


def make_publication(manuscript, *, volume='1', issue='1', article_number=None, **extra):
    from publishing.models import ManuscriptAuthor, PublicationRecord

    ManuscriptAuthor.objects.get_or_create(
        manuscript=manuscript,
        order=1,
        defaults={
            'full_name': 'Ada Author',
            'affiliation': 'Test University',
            'city': 'Nairobi',
            'country': 'Kenya',
            'email': 'ada@example.org',
        },
    )
    return PublicationRecord.objects.create(
        manuscript=manuscript,
        journal=manuscript.journal,
        article_number=article_number or f'T{next(_seq):06d}',
        volume=volume,
        issue=issue,
        publication_date=timezone.localdate(),
        is_published=True,
        published_at=timezone.now(),
        **extra,
    )


def make_internship_setup():
    from internships.models import InternshipCategory, InternshipOpportunity, InternshipProgram
    from workspace.models import Department

    n = next(_seq)
    dept = Department.objects.create(code=f'D{n}', name=f'Department {n}')
    program = InternshipProgram.objects.create(
        division=health_division(), code=f'P{n}', name=f'Program {n}', department=dept
    )
    opp = InternshipOpportunity.objects.create(
        title=f'Opportunity {n}',
        program=program,
        department=dept,
        category=InternshipCategory.HYBRID,
        status=InternshipOpportunity.Status.PUBLISHED,
        description='Test opportunity.',
        application_fee_amount=Decimal('10.00'),
    )
    return dept, program, opp


def make_application(opp, applicant, **extra):
    from internships.models import InternshipApplication

    return InternshipApplication.objects.create(
        opportunity=opp,
        applicant=applicant,
        full_legal_name=applicant.full_name,
        email=applicant.email,
        fee_amount=Decimal('10.00'),
        fee_currency='USD',
        status=extra.pop('status', InternshipApplication.Status.SUBMITTED),
        submitted_at=extra.pop('submitted_at', timezone.now()),
        **extra,
    )


def grant(user, role: str, place=None, **extra):
    """Give a role from the catalogue for a journal, a division or, without a place, the whole group."""
    from accounts.role_services import grant_role

    return grant_role(user, role, place, **extra)
