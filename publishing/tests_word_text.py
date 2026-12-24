"""What the text of a published article takes from a Word file, and what stays in the file."""

from django.test import SimpleTestCase
from docx import Document
from docx.enum.style import WD_STYLE_TYPE
from docx.shared import Pt, RGBColor

from publishing.models import Manuscript
from publishing.services.verification_engine import (
    _extract_structured_content_from_docx,
    _normalize_heading_label,
)


class WordTextTests(SimpleTestCase):
    def setUp(self):
        self.document = Document()

    def write(self, *lines):
        for line in lines:
            style, _, text = line.rpartition('|')
            self.document.add_paragraph(text, style=style or None)

    def sections(self):
        found = _extract_structured_content_from_docx(self.document, Manuscript(title='Rust on leaves', abstract='A'))
        return {part['heading']: [block.get('text', '') for block in part['blocks']] for part in found['sections']}

    def test_text_that_word_does_not_show_stays_in_the_file(self):
        self.write('Heading 1|Introduction')
        paragraph = self.document.add_paragraph('Seen. ')
        style = self.document.styles.add_style('Secret', WD_STYLE_TYPE.CHARACTER)
        style.font.hidden = True
        for change in (
            lambda font: setattr(font, 'hidden', True), lambda font: setattr(font, 'web_hidden', True),
            lambda font: setattr(font, 'size', Pt(1)), lambda font: setattr(font.color, 'rgb', RGBColor(255, 255, 255)),
        ):
            change(paragraph.add_run('private note ').font)
        paragraph.add_run('private note ', style='Secret')
        shown = paragraph.add_run('Seen too.')
        shown.font.hidden = False
        self.assertEqual(self.sections(), {'Introduction': ['Seen. Seen too.']})
        self.assertIn('private note', paragraph.text)  # The file itself did not change.

    def test_a_paragraph_whose_style_is_hidden(self):
        self.document.styles.add_style('Notes', WD_STYLE_TYPE.PARAGRAPH).font.hidden = True
        self.write('Heading 1|Introduction', 'Notes|private note', 'Seen.')
        self.assertEqual(self.sections(), {'Introduction': ['Seen.']})

    def test_white_words_on_a_dark_ground_stay(self):
        self.write('Heading 1|Results')
        cell = self.document.add_table(rows=1, cols=1).cell(0, 0)
        cell.paragraphs[0].add_run('Head').font.color.rgb = RGBColor(255, 255, 255)
        found = _extract_structured_content_from_docx(self.document, Manuscript(title='T'))
        self.assertEqual(found['sections'][0]['blocks'][0]['rows'], [['Head']])

    def test_the_title_page_is_not_a_part_of_the_article(self):
        body = ('Heading 1|Abstract', 'Short.', 'Heading 1|1. Introduction', 'Text.', 'Heading 1|Author information', 'Kept.')
        for title_page in (
            ('Heading 1|Rust on leaves', 'ann@example.org'),
            ('Heading 1|Corresponding author', 'ann@example.org'),
            ('Heading 4|Notes for the editor', 'ann@example.org', 'Heading 1|Declarations', 'ann@example.org'),
        ):
            with self.subTest(title_page):
                self.document = Document()
                self.write(*title_page, *body)
                self.assertEqual(self.sections(), {'1. Introduction': ['Text.'], 'Author information': ['Kept.']})

    def test_without_an_abstract_the_title_and_the_contact_stay_out(self):
        self.write('Heading 1|Rust on leaves', 'ann@example.org', 'Heading 1|Contact', 'ann@example.org', 'Heading 1|Case', 'Text.')
        self.assertEqual(self.sections(), {'Case': ['Text.']})

    def test_an_abstract_behind_the_introduction_removes_nothing(self):
        self.write('Heading 1|Introduction', 'Text.', 'Heading 1|Abstract')
        self.assertEqual(self.sections(), {'Introduction': ['Text.']})

    def test_a_number_in_front_of_a_heading(self):
        for text, label in {
            'Introduction': 'introduction', 'Conclusion:': 'conclusion', '1. Introduction': 'introduction',
            '2.1 Methods': 'methods', 'IV. Results': 'results', 'V Discussion': 'discussion', '3) Case': 'case',
            'Correspondence': 'correspondence', 'X-ray images': 'x-ray images', 'CT images': 'ct images',
        }.items():
            with self.subTest(text):
                self.assertEqual(_normalize_heading_label(text), label)
