"""What a blinded reviewer receives: real files, uploaded and downloaded through the real addresses."""

import io
import zipfile

from django.core.cache import cache
from django.core.files.base import ContentFile
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase
from django.urls import reverse
from django.utils import timezone
from docx import Document
from pypdf import PdfReader, PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject, TextStringObject

from multition.testing import make_user
from publishing.models import (
    Journal,
    JournalAuthorTemplate,
    Manuscript,
    ManuscriptVersion,
    PeerReview,
    TemplateFormattingRule,
)
from publishing.services.blinding import Identity
from publishing.services.blinding.pdf import blind_pdf
from publishing.services.blinding.word import blind_word
from publishing.testing_files import (
    AUTHOR,
    EMAIL,
    PDF_SECRETS,
    SCIENCE,
    TITLE,
    WORD_SECRETS,
    change_parts,
    everything_in,
    pdf_file,
    word_file,
)
from publishing.tests_roles import EDITOR, JournalsSetUp

NAMED = (f'By {AUTHOR}', 'J. A. Mwangi took the pictures.', 'Lakeside University, Kisumu', f'Write to {EMAIL}', '0000-0002-1825-0097')


class BlindingTestCase(JournalsSetUp):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        Journal.objects.update(review_model=Journal.ReviewModel.DOUBLE_BLIND)
        template = JournalAuthorTemplate.objects.create(is_universal=True, title='Template')
        TemplateFormattingRule.objects.create(template=template)
        cls.writer = make_user(EMAIL, full_name=AUTHOR, email_verified_at=timezone.now())

    def submit(self, name: str, content: bytes, anonymized: tuple | None = None, **changes):
        files = {'manuscript_file': SimpleUploadedFile(name, content)}
        if anonymized:
            files['anonymized_review_file'] = SimpleUploadedFile(*anonymized)
        self.client.force_login(self.writer)
        cache.clear()  # Only a few papers an hour are accepted from one place.
        return self.client.post(reverse('publishing:submit_manuscript'), {
            'journal': self.mine.pk, 'article_type': 'Original Research', 'title': TITLE, 'abstract': 'About leaves.',
            'keywords': 'leaves, cameras', 'funding_declaration': 'None.', 'coi_declaration': 'None.',
            'ai_use_disclosure_type': Manuscript.AIDisclosureType.NONE, 'submission_mode': 'submit',
            'co_authors_lines': f'{AUTHOR} | Botany | Lakeside University | Kisumu | Kenya | {EMAIL} | 0000-0002-1825-0097 | yes',
            **files, **changes,
        })

    def reviewer_download(self, version=None):
        version = version or ManuscriptVersion.objects.get(manuscript__title=TITLE)
        paper = version.manuscript
        Manuscript.objects.filter(pk=paper.pk).update(status=Manuscript.Status.UNDER_REVIEW)
        reviewer = make_user()
        PeerReview.objects.create(
            manuscript=paper, manuscript_version=version, reviewer=reviewer, round_number=1,
            due_date=timezone.localdate(), status=PeerReview.Status.ACCEPTED,
        )
        self.client.force_login(reviewer)
        return self.client.get(reverse('publishing:download_manuscript_version', kwargs={'version_id': version.pk}))

    def body(self, answer) -> bytes:
        self.assertEqual(answer.status_code, 200)
        return b''.join(answer.streaming_content)

    def assertHides(self, content: bytes, secrets: dict):
        found = everything_in(content)
        for place, secret in secrets.items():
            with self.subTest(place=place):
                self.assertFalse(secret.encode() in found or secret.encode('utf-16-be') in found, 'the reviewer can find this')


class LeakTests(BlindingTestCase):
    def test_the_files_really_hold_the_secrets(self):
        for content, secrets in ((word_file(), WORD_SECRETS), (pdf_file(), PDF_SECRETS)):
            found = everything_in(content)
            self.assertEqual([place for place, secret in secrets.items() if secret.encode() not in found], [])

    def test_a_word_file_blinded_by_the_portal(self):
        self.submit('jane_mwangi.docx', word_file())
        self.assertHides(self.body(self.reviewer_download()), WORD_SECRETS)

    def test_a_word_file_the_author_calls_anonymized(self):
        self.submit('paper.docx', word_file(), ('jane_mwangi_anonymous.docx', word_file()))
        self.assertHides(self.body(self.reviewer_download()), WORD_SECRETS)

    def test_a_pdf_the_author_calls_anonymized(self):
        self.submit('paper.pdf', pdf_file(), ('jane_mwangi_anonymous.pdf', pdf_file()))
        content = self.body(self.reviewer_download())
        self.assertHides(content, PDF_SECRETS)
        self.assertIn(SCIENCE[0].encode(), everything_in(content))


class WhatTheReviewerKeepsTests(BlindingTestCase):
    def test_the_science_stays(self):
        self.submit('paper.docx', word_file())
        document = Document(io.BytesIO(self.body(self.reviewer_download())))
        text = [paragraph.text for paragraph in document.paragraphs if paragraph.text]
        self.assertEqual(text[:3], [TITLE, 'Abstract', SCIENCE[0]])
        self.assertIn('The camera was built by [author] in 2024.', text)
        self.assertIn('Inserted result stays.', text)
        self.assertIn('(Smith, 2020)', text)
        self.assertTrue(text[-1].startswith('Mwangi, J. A. (2020).'), 'the list of references does not change')
        self.assertEqual(len(document.inline_shapes), 1)

    def test_the_author_and_the_editor_still_get_the_original(self):
        content = word_file()
        self.submit('paper.docx', content)
        version = ManuscriptVersion.objects.get(manuscript__title=TITLE)
        address = reverse('publishing:download_manuscript_version', kwargs={'version_id': version.pk})
        for person in (self.writer, self.person(EDITOR, self.mine)):
            self.client.force_login(person)
            self.assertEqual(self.body(self.client.get(address)), content)

    def test_name_and_type_of_the_download_tell_nothing_and_fit_the_file(self):
        self.submit('jane_mwangi.pdf', pdf_file(), ('jane_mwangi_anonymous.docx', word_file()))
        answer = self.reviewer_download()
        paper = Manuscript.objects.get(title=TITLE)
        self.assertEqual(answer['Content-Disposition'], f'attachment; filename="{paper.manuscript_number}_v1_anonymized.docx"')
        self.assertIn('wordprocessingml', answer['Content-Type'])
        self.assertNotIn('mwangi', str(answer.headers).lower())
        self.assertTrue(self.body(answer).startswith(b'PK'))

    def test_the_report_and_the_pages_tell_nothing(self):
        self.submit('jane_mwangi.docx', word_file(), supplementary_title='Data of Jane Mwangi',
                    supplementary_file=SimpleUploadedFile('jane_mwangi.csv', b'1,2'))
        version = ManuscriptVersion.objects.get(manuscript__title=TITLE)
        self.reviewer_download()
        report = version.verification_reports.get()
        paper = {'manuscript_number': version.manuscript.manuscript_number}
        answer = self.client.get(reverse('publishing:download_verification_report', kwargs={'report_id': report.pk}))
        self.assertEqual(answer.status_code, 200)
        self.assertHides(answer.content, WORD_SECRETS)
        for address in (
            reverse('publishing:manuscript_detail', kwargs=paper), reverse('publishing:reviewer_dashboard'),
            reverse('publishing:reviewer_evaluate', kwargs={'review_id': PeerReview.objects.get(manuscript=version.manuscript).pk}),
        ):
            page = self.client.get(address)
            self.assertEqual(page.status_code, 200)
            self.assertHides(page.content, {**WORD_SECRETS, 'names of files': 'jane_mwangi', 'supplementary title': 'Jane Mwangi'})

    def test_a_manuscript_pdf_without_names_is_its_own_review_copy(self):
        self.submit('paper.pdf', pdf_file())
        self.assertHides(self.body(self.reviewer_download()), PDF_SECRETS)

    def test_a_journal_that_shows_the_names_makes_no_copy(self):
        Journal.objects.filter(pk=self.mine.pk).update(review_model=Journal.ReviewModel.SINGLE_BLIND)
        self.submit('paper.pdf', pdf_file(*NAMED))
        self.assertFalse(ManuscriptVersion.objects.get(manuscript__title=TITLE).anonymized_review_file)


class RefusedTests(BlindingTestCase):
    """What cannot be cleaned is refused at the door, and nothing is stored."""

    def assertRefused(self, words: str, *files, field: str = 'manuscript_file'):
        answer = self.submit(*files)
        self.assertEqual(answer.status_code, 200)
        self.assertIn(words, ' '.join(answer.context['form'].errors.get(field, [])))
        self.assertFalse(Manuscript.objects.filter(title=TITLE).exists())

    def test_a_pdf_that_names_an_author(self):
        for line in NAMED:
            self.assertRefused('Page 1 of the PDF still shows', 'paper.pdf', pdf_file(*SCIENCE, line))
        self.assertRefused('Page 1', 'paper.pdf', pdf_file(), ('blind.pdf', pdf_file(*SCIENCE, NAMED[0])), field='anonymized_review_file')

    def test_own_papers_in_the_references_of_a_pdf_are_fine(self):
        self.submit('paper.pdf', pdf_file(*SCIENCE, 'References', 'Mwangi, J. A. (2020). An older paper.'))
        self.assertTrue(Manuscript.objects.filter(title=TITLE).exists())

    def test_a_name_after_the_references_of_a_pdf(self):
        lines = ('References', 'Smith (2020).', 'About the authors', f'{AUTHOR} likes leaves.')
        self.assertRefused('still shows', 'paper.pdf', pdf_file(*SCIENCE, *lines))

    def test_a_scan(self):
        self.assertRefused('cannot find text', 'paper.pdf', pdf_file(' '))

    def test_a_pdf_with_a_password(self):
        self.assertRefused('password', 'paper.pdf', pdf_file(), ('b.pdf', pdf_file(password='x')), field='anonymized_review_file')

    def test_a_damaged_pdf(self):
        whole = pdf_file()
        self.assertRefused('PDF', 'paper.pdf', pdf_file(), ('b.pdf', whole[:len(whole) // 3]), field='anonymized_review_file')

    def test_a_word_file_without_an_abstract(self):
        self.assertRefused('heading "Abstract"', 'paper.docx', word_file(heading='Leaves', first_section='Counting'))

    def test_word_files_that_attack(self):
        big = b'<w:document>' + b' ' * (101 * 1024 * 1024)
        entity = b'<!DOCTYPE d [<!ENTITY a "x"><!ENTITY b SYSTEM "file:///etc/passwd">]>'
        for words, changes in (
            ('Macro', {'word/vbaProject.bin': b'x'}),
            ('100 MB', {'word/document.xml': big}),
            ('does not need', {'word/footnotes.xml': entity + b'<d>&a;&b;</d>'}),
            ('does not need', {'word/document.xml': (entity + b'<d>&a;</d>').decode().encode('utf-16')}),
            ('Word', {'word/document.xml': b'<w:document'}),
            ('picture', {'word/media/image1.png': b'\x89PNG\r\n\x1a\nbroken'}),
        ):
            with self.subTest(words=words, part=next(iter(changes))):
                attack = change_parts(word_file(), changes)
                self.assertRefused(words, 'paper.docx', attack)
                self.assertRefused(words, 'paper.docx', word_file(), ('b.docx', attack), field='anonymized_review_file')

    def test_a_word_file_with_broken_compression(self):
        content = bytearray(word_file())
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            start = archive.getinfo('word/document.xml').header_offset + 60
        content[start:start + 200] = b'\xff' * 200
        self.assertRefused('corrupted', 'paper.docx', bytes(content))

    def test_a_word_file_that_shows_another_file(self):
        link = b'<Relationship Id="rIdOther" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/aFChunk" Target="embeddings/sheet.xlsx"/></Relationships>'
        self.assertRefused('another file', 'paper.docx', change_parts(
            word_file(), {'word/_rels/document.xml.rels': lambda data: data.replace(b'</Relationships>', link)}
        ))

    def test_a_revision_follows_the_same_rules(self):
        paper = self.make_paper(self.mine, status=Manuscript.Status.MINOR_REVISION, author=self.writer)
        address = reverse('publishing:manuscript_detail', kwargs={'manuscript_number': paper.manuscript_number})
        self.name(self.writer, paper)
        self.client.force_login(self.writer)

        def upload(name, content):
            return self.client.post(address, {
                'action': 'upload_revision', 'manuscript_file': SimpleUploadedFile(name, content), 'author_revision_notes': 'New numbers.',
            })
        self.assertContains(upload('r.pdf', pdf_file(*SCIENCE, NAMED[0])), 'Page 1 of the PDF still shows')
        self.assertEqual(paper.versions.count(), 1)
        self.assertEqual(upload('r.docx', word_file()).status_code, 302)
        version = paper.versions.get(version_number=2)
        self.assertTrue(version.has_clean_review_copy)
        self.assertHides(self.body(self.reviewer_download(version)), WORD_SECRETS)


class OlderCopyTests(BlindingTestCase):
    """Copies from before the cleaning, and copies put in place in the admin."""

    def version_with(self, name: str, content: bytes):
        self.submit('paper.docx', word_file())
        version = ManuscriptVersion.objects.get(manuscript__title=TITLE)
        version.anonymized_review_file.save(name, ContentFile(content))
        return version

    def test_is_cleaned_before_a_reviewer_gets_it(self):
        version = self.version_with('old.docx', word_file())
        self.assertFalse(version.has_clean_review_copy)
        self.assertHides(self.body(self.reviewer_download(version)), WORD_SECRETS)
        version.refresh_from_db()
        self.assertTrue(version.has_clean_review_copy)

    def test_is_refused_when_it_cannot_be_cleaned(self):
        for name, content in (('old.pdf', pdf_file(*SCIENCE, NAMED[0])), ('old.docx', b'PK broken'), ('old.docx', b'')):
            with self.subTest(name=name):
                answer = self.reviewer_download(self.version_with(name, content))
                self.assertContains(answer, 'no anonymized copy that we could check', status_code=403)
                Manuscript.objects.filter(title=TITLE).delete()

    def test_a_missing_copy_never_becomes_the_original(self):
        version = self.version_with('old.docx', word_file())
        ManuscriptVersion.objects.filter(pk=version.pk).update(anonymized_review_file='')
        version.refresh_from_db()
        self.assertEqual(self.reviewer_download(version).status_code, 403)


class HiddenPlacesTests(SimpleTestCase):
    """Places that the files above do not have. ``Zed`` must go, ``KeepMe`` must stay."""

    identity = Identity([{'full_name': AUTHOR, 'affiliation': 'Lakeside University'}])

    def test_word(self):
        def text(words, before=''):
            return f'<w:p>{before}<w:r><w:t>{words}</w:t></w:r></w:p>'

        def field(code, shown):
            return (f'<w:r><w:fldChar w:fldCharType="begin"/></w:r><w:r><w:instrText>{code}</w:instrText></w:r>'
                    f'<w:r><w:fldChar w:fldCharType="separate"/></w:r>{shown}<w:r><w:fldChar w:fldCharType="end"/></w:r>')

        def row(words, before=''):
            return f'<w:tr>{before}<w:tc>{text(words)}</w:tc></w:tr>'

        gone = row('ZedRow', '<w:trPr><w:del w:id="1" w:author="Zed"/></w:trPr>')
        zed, keep = '<w:r><w:t>Zed</w:t></w:r>', '<w:r><w:t>KeepMe</w:t></w:r>'
        mark = b'<w:p><w:commentRangeStart'
        for place, xml in {
            'deleted row': f'<w:tbl>{gone}{row("KeepMe")}</w:tbl>',
            'only a deleted row': f'<w:tbl>{gone}</w:tbl>{text("KeepMe")}',
            'content control': f'<w:sdt><w:sdtPr><w:alias w:val="Zed"/><w:tag w:val="Zed"/></w:sdtPr><w:sdtContent>{text("KeepMe")}</w:sdtContent></w:sdt>',
            'field with a name': f'<w:p>{field("FILENAME", zed)}{keep}</w:p>',
            'field in a field': f'<w:p>{field("IF", field("USERNAME", zed) + keep)}</w:p>',
            'permission': text('KeepMe', '<w:permStart w:id="5" w:ed="Zed"/>'),
            'bookmark': text('KeepMe', '<w:bookmarkStart w:id="1" w:name="Jane_Mwangi"/><w:bookmarkEnd w:id="1"/>'),
            'remark': '<!-- Zed --><?zed Zed?>' + text('KeepMe'),
            'sections about people': ''.join(map(text, ('Funding', 'Zed paid.', 'Author contributions: Zed wrote.', 'Results', 'KeepMe'))),
        }.items():
            with self.subTest(place=place):
                content = change_parts(word_file(), {'word/document.xml': lambda data, xml=xml: data.replace(mark, xml.encode() + mark)})
                self.assertIn(b'KeepMe', everything_in(content))
                found = everything_in(blind_word(content, self.identity, TITLE))
                self.assertIn(b'KeepMe', found)
                self.assertNotIn(b'Zed', found)
                self.assertNotIn(b'Jane', found)

    def test_layout_and_tables_before_the_abstract(self):
        front = b'<w:body><w:p><w:pPr><w:sectPr><w:cols w:num="3"/></w:sectPr></w:pPr><w:r><w:t>Zed</w:t></w:r></w:p>'
        table = b'<w:tbl><w:tr><w:tc><w:p><w:r><w:t>Zed</w:t></w:r></w:p></w:tc><w:tc><w:p><w:r><w:t>Abstract: KeepMe</w:t></w:r></w:p></w:tc></w:tr></w:tbl>'
        content = change_parts(word_file(), {'word/document.xml': lambda data: data.replace(b'<w:body>', front + table, 1)})
        found = everything_in(blind_word(content, self.identity, TITLE))
        self.assertNotIn(b'Zed', found)
        self.assertIn(b'KeepMe', found)
        self.assertIn(b'w:num="3"', found)

    def test_pdf(self):
        def drawing(writer, extra):
            stream = DecodedStreamObject()
            stream.set_data(extra + writer.pages[0]['/Contents'].get_data())
            writer.pages[0][NameObject('/Contents')] = writer._add_object(stream.flate_encode())

        def layer(writer):
            group = DictionaryObject({NameObject('/Type'): NameObject('/OCG'), NameObject('/Name'): TextStringObject('Zed')})
            writer.pages[0]['/Resources'][NameObject('/Properties')] = DictionaryObject({NameObject('/L'): writer._add_object(group)})

        for place, change in {
            'words for screen readers': lambda writer: drawing(writer, b'/Span <</ActualText (Zed) /Alt <5A6564>>> BDC EMC '),
            'remark': lambda writer: drawing(writer, b'% Zed\n'),
            'layer': layer,
            'own key of a program': lambda writer: writer.pages[0].__setitem__(NameObject('/Zed'), TextStringObject('Zed')),
        }.items():
            with self.subTest(place=place):
                writer, out = PdfWriter(clone_from=PdfReader(io.BytesIO(pdf_file()))), io.BytesIO()
                change(writer)
                writer.write(out)
                found = everything_in(blind_pdf(out.getvalue(), self.identity))
                self.assertIn(SCIENCE[0].encode(), found)
                self.assertNotIn(b'Zed', found)
                self.assertNotIn(b'5A6564', found)


class IdentityTests(SimpleTestCase):
    def test_ways_to_write_a_name(self):
        identity = Identity([{'full_name': 'Dr. Jos\u00e9 Anna Young', 'affiliation': 'Lakeside University'}])
        for text in ('Jose Young', 'JOS\u00c9 ANNA YOUNG', 'J. A. Young', 'JA Young', 'Young, J.', 'Young JA', 'Jos\u200b\u00e9 Young',
                     'Jose Q. Young', 'Jose Young1', 'Jose Younga', 'JoseYoung', 'jose.young', 'aLakeside University', 'lakeside  university', 'x.y@z.example', '0000-0002-1825-0097'):
            self.assertRegex(identity.redact(f'by {text} here'), r'^by \[[\w ]+\][.1]? here$', text)
        for text in ('a young patient', 'Young adults', 'Joseph Youngs', 'Lakeside road'):
            self.assertEqual(identity.redact(text), text)
