"""What the certificates of interns and of reviewers share: the drawing, the ZIP, the limit on checks and the numbers."""

import io
import zipfile
from dataclasses import replace
from functools import partial

from django.contrib.auth.models import AnonymousUser
from django.core.exceptions import ValidationError
from django.test import RequestFactory, SimpleTestCase, TestCase, override_settings
from pypdf import PdfReader

from accounts.models import User
from multition.certificates.archive import stream_zip
from multition.certificates.checks import refuse_too_many
from multition.certificates.drawing import Look, Page, Signatory, can_print, draw_certificate
from multition.plain_text import refuse_control_characters, without_control_characters
from multition.testing import make_user

NUMBER = 'MHT-REV-AAAAA-BBBBB-CCCCC-DDDDD'
PAGE = Page(
    look=Look('Journal of Tests', 'Test Press'), number=NUMBER, header=f'CERTIFICATE ID: {NUMBER}', heading='Certificate',
    recipient='Ada Reviewer', body='for <b>two reviews</b> and <i>much care</i>', strip=('JOURNAL: Tests', 'Issued: today'),
    signatories=(Signatory('Test Press', 'Publisher'),), verify_url=f'https://example.test/publishing/verify/{NUMBER}/',
)
GIKUYU = 'M\u0169th\u0129\u0129 wa K\u0129r\u0129nyaga'


def lines_of(pdf):
    """Every piece of text on the page as (left edge, height, size, text, font)."""
    found = []

    def visit(text, outer, inner, font, size):
        if text.strip():
            found.append((outer[4] + inner[4], outer[5] + inner[5], size, text.strip(), str((font or {}).get('/BaseFont'))))

    PdfReader(io.BytesIO(pdf)).pages[0].extract_text(visitor_text=visit)
    return found


def text_of(pdf):
    return ' '.join(PdfReader(io.BytesIO(pdf)).pages[0].extract_text().split())


class DrawingTests(SimpleTestCase):
    def test_bold_and_slanted_words_stand_next_to_letters_of_any_language(self):
        for text in (GIKUYU, '\u1ecd\u1eb9 \u0142\u00f3d\u017a', '\u5f20\u4f1f'):
            for body in (f'for <b>{text}</b>', f'<i>for</i> {text}', f'<b><i>for {text}</i></b>'):
                with self.subTest(body):
                    self.assertTrue(draw_certificate(replace(PAGE, body=body)).startswith(b'%PDF'))
        lines = lines_of(draw_certificate(replace(PAGE, body=f'for <b>{GIKUYU}</b>')))
        fonts = {font for *_, text, font in lines if GIKUYU in text}
        self.assertEqual(len(fonts), 1)
        self.assertIn('Bold', fonts.pop())

    def test_damaged_markup_is_printed_as_plain_words(self):
        for body in ('for <b>two reviews', 'for two</i> reviews', '<font name="Nothing">for</font> two reviews', 'for <para>two reviews'):
            with self.subTest(body):
                self.assertIn('two reviews', text_of(draw_certificate(replace(PAGE, body=body))))

    def test_control_characters_are_not_printed(self):
        dirt = '\x01\x07\x0b\x1b\x7f'
        page = replace(
            PAGE, look=Look(f'Journal{dirt} of Tests', f'Press{dirt}'), recipient=f'Ada{dirt} Reviewer', body=f'for{dirt} care',
            heading=f'Certificate{dirt}', strip=(f'JOURNAL{dirt}', f'Issued{dirt}'), signatories=(Signatory(f'Chief{dirt}', f'Title{dirt}'),),
        )
        pdf = draw_certificate(page)
        words = text_of(pdf) + str(PdfReader(io.BytesIO(pdf)).metadata)
        self.assertIn('Ada Reviewer', words)
        for character in dirt:
            self.assertNotIn(character, words)
            self.assertNotIn(repr(character)[1:-1], words)

    def test_a_name_with_control_characters_cannot_be_printed(self):
        for character in ('\x01', '\x07', '\x0b', '\t', '\n', '\x7f', '\x85'):
            self.assertFalse(can_print(f'Ada{character}Reviewer'), repr(character))
        for name in ('Ada O\u2019Neil', GIKUYU, 'Jos\u00e9 \u0141uk'):
            self.assertTrue(can_print(name), name)

    def test_long_titles_stay_inside_the_header_and_the_footer(self):
        width = 841.89
        for title in ('The International Journal of Very Long Titles ' * 5, f'{GIKUYU} ' * 12, 'W' * 220, 'Short'):
            with self.subTest(title[:20]):
                pdf = draw_certificate(replace(PAGE, look=Look(title.strip()[:220], 'Test Press')))
                lines = lines_of(pdf)
                name = next(line for line in lines if line[1] > 570 and 'CERTIFICATE ID' not in line[3])
                number = next(line for line in lines if line[1] > 570 and 'CERTIFICATE ID' in line[3])
                footer = next(line for line in lines if line[1] < 15)
                self.assertLess(name[0] + self.width_of(pdf, name), number[0])
                self.assertGreater(footer[0], 0)
                self.assertLess(footer[0] + self.width_of(pdf, footer), width)
                self.assertIn(NUMBER, footer[3])
                self.assertGreaterEqual(min(name[2], footer[2]), 6)
        self.assertIn('M\u0168TH\u0128\u0128', text_of(draw_certificate(replace(PAGE, look=Look(GIKUYU, 'Press')))))

    @staticmethod
    def width_of(pdf, line):
        from reportlab.pdfbase.pdfmetrics import stringWidth

        from multition.certificates.drawing import font_for

        return stringWidth(line[3], font_for(line[3], 'Helvetica-Bold' if line[1] > 570 else 'Helvetica'), line[2])


class ArchiveTests(SimpleTestCase):
    def test_one_file_that_fails_leaves_the_others_whole(self):
        class BreaksOff(io.BytesIO):
            def read(self, *_):
                raise ValueError('cannot be read')

        def cannot_be_drawn():
            raise ValueError('no such font')

        files = [
            ('first_NUMBER-1.pdf', lambda: io.BytesIO(b'one')), ('second_NUMBER-2.pdf', cannot_be_drawn),
            ('third_NUMBER-3.pdf', BreaksOff), ('fourth_NUMBER-4.pdf', lambda: io.BytesIO(b'four')),
        ]
        with self.assertLogs('multition.certificates.archive'):
            archive = zipfile.ZipFile(io.BytesIO(b''.join(stream_zip(files))))
        self.assertIsNone(archive.testzip())
        self.assertEqual(archive.namelist(), ['first_NUMBER-1.pdf', 'fourth_NUMBER-4.pdf', 'MISSING.txt'])
        self.assertEqual(archive.read('fourth_NUMBER-4.pdf'), b'four')
        missing = archive.read('MISSING.txt').decode()
        self.assertIn('NUMBER-2', missing)
        self.assertIn('NUMBER-3', missing)
        self.assertNotIn('NUMBER-1', missing)


@override_settings(PUBLISHING_RATE_LIMITS_DISABLED=False, TRUSTED_PROXY_COUNT=0)
class LimitTests(SimpleTestCase):
    def ask(self, address, user=None):
        request = RequestFactory().get('/internships/verify/X/', REMOTE_ADDR=address)
        request.user = user or AnonymousUser()
        return refuse_too_many(request)

    def test_the_limit_counts_the_address_also_for_people_who_signed_in(self):
        for number in range(60):
            self.assertIsNone(self.ask('192.0.2.10', User() if number % 2 else None))
        for user in (None, User(), User()):
            self.assertEqual(self.ask('192.0.2.10', user).status_code, 429)
        self.assertIsNone(self.ask('192.0.2.11'))

    def test_addresses_of_one_connection_count_together(self):
        for number in range(60):
            self.assertIsNone(self.ask(f'2001:db8:1:2::{number:x}'))
        self.assertEqual(self.ask('2001:db8:1:2:ffff::1').status_code, 429)
        self.assertIsNone(self.ask('2001:db8:1:3::1'))

    def test_an_ipv4_address_written_as_ipv6_is_the_same_visitor(self):
        for _ in range(60):
            self.assertIsNone(self.ask('::ffff:192.0.2.20'))
        self.assertEqual(self.ask('192.0.2.20').status_code, 429)
        self.assertIsNone(self.ask('::ffff:192.0.2.21'))


class NamesTests(TestCase):
    def test_a_name_with_control_characters_is_refused_where_it_is_typed(self):
        from accounts.forms import InviteUserForm
        from internships.forms import ApplicantRegistrationForm, InternshipProfileForm
        from publishing.forms import AuthorProfileForm, AuthorRegistrationForm
        from services.forms import ColleagueForm

        invite = partial(InviteUserForm, by=make_user(is_superuser=True))
        for form in (
            invite, ApplicantRegistrationForm, InternshipProfileForm, AuthorProfileForm, AuthorRegistrationForm, ColleagueForm,
        ):
            with self.subTest(form=form):
                self.assertIn('cannot be seen', str(form({'full_name': 'Ada\x07Reviewer'}).errors.get('full_name')))
                self.assertNotIn('full_name', form({'full_name': GIKUYU}).errors)

    def test_the_admin_refuses_them_in_names_and_titles(self):
        from internships.models import CertificateTemplate
        from publishing.models import Journal

        for record, field in (
            (User(full_name='Ada\x07'), 'full_name'), (Journal(title='Tests\x0b'), 'title'),
            (CertificateTemplate(organization_name='Org\x07'), 'organization_name'),
            (CertificateTemplate(director_name='Dr.\x07'), 'director_name'),
        ):
            with self.subTest(field), self.assertRaises(ValidationError) as refused:
                record.clean_fields()
            self.assertIn('cannot be seen', str(refused.exception.message_dict[field]))


class PlainTextTests(SimpleTestCase):
    def test_control_characters_are_refused_or_taken_out(self):
        for text in ('Ada\x07', 'Ada\nReviewer', 'Ada\tReviewer', '\x7f', '\x85'):
            with self.assertRaisesMessage(ValidationError, 'cannot be seen'):
                refuse_control_characters(text)
        for text in ('', 'Ada O\u2019Neil', GIKUYU):
            refuse_control_characters(text)
        self.assertEqual(without_control_characters('A\x07da\tRe\x0bviewer\n'), 'Ada Re viewer ')
