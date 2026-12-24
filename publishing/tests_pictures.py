"""The pictures of a paper on its public page."""

import io
import tempfile
import xml.etree.ElementTree as ET

from django.core.files.base import ContentFile
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import reverse
from docx import Document
from PIL import Image

from multition.testing import make_journal, make_manuscript, make_publication, make_user
from publishing.models import Journal, ManuscriptVersion, PublicationPicture, PublicationRecord
from publishing.services.pictures import redraw, save_pictures
from publishing.services.publisher_engine import finalize_official_publication_pdf

GPS = 0x8825
CAPTION = 'Figure 1. A "field" & <b>maize</b>.'


def picture(kind='JPEG', size=(400, 200), mode='RGB'):
    out = io.BytesIO()
    image = Image.new(mode, size)
    if kind == 'JPEG':
        exif = Image.Exif()
        exif[0x010E] = 'Taken at the home of a patient'
        exif[0x0112] = 6  # Turned a quarter.
        exif.get_ifd(GPS)[1] = 'N'
        image.save(out, kind, exif=exif, comment=b'secret comment')
    else:
        image.save(out, kind)
    return out.getvalue()


def word_file(*pictures):
    document = Document()
    for data in pictures:
        document.add_picture(io.BytesIO(data))
    out = io.BytesIO()
    document.save(out)
    return out.getvalue()


class RedrawTests(TestCase):
    def test_hidden_details_are_gone_and_the_photo_is_upright(self):
        data, kind, size = redraw(picture())
        self.assertEqual((kind, size), ('jpg', (200, 400)))
        self.assertNotIn(b'patient', data)
        self.assertNotIn(b'secret', data)
        with Image.open(io.BytesIO(data)) as found:
            self.assertFalse(dict(found.getexif()))

    def test_a_drawing_stays_sharp_and_gets_a_white_ground(self):
        data, kind, size = redraw(picture('PNG', (3600, 1200), 'RGBA'))
        self.assertEqual((kind, size), ('png', (1800, 600)))
        with Image.open(io.BytesIO(data)) as found:
            self.assertEqual(found.getpixel((0, 0)), (255, 255, 255))


class ArticlePictureTests(TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        media = override_settings(MEDIA_ROOT=folder.name)
        media.enable()
        self.addCleanup(media.disable)
        self.journal = make_journal()
        self.paper = make_manuscript(self.journal, make_user('author@example.org'), title='Counting maize')
        self.article = make_publication(self.paper)
        self.version = ManuscriptVersion(manuscript=self.paper, version_number=1, file_format='docx', extracted_structure={
            'sections': [{'heading': '1. Results', 'blocks': [
                {'type': 'paragraph', 'text': 'We counted.'},
                {'type': 'figure', 'figure_index': 0, 'rel_id': 'none', 'caption': CAPTION},
                {'type': 'figure', 'figure_index': 1, 'rel_id': 'none', 'caption': ''},
                {'type': 'figure', 'figure_index': 2, 'rel_id': 'none', 'caption': 'Figure 3. Not in the file.'},
            ]}],
        })
        self.version.manuscript_file.save('paper.docx', ContentFile(word_file(picture(), picture('PNG'))))
        with self.captureOnCommitCallbacks(execute=True):
            finalize_official_publication_pdf(self.article, self.paper.submitting_author)

    def address(self, number=1, page='article_picture'):
        return reverse(f'publishing:{page}', kwargs={'slug': self.paper.slug} | ({} if number is None else {'number': number}))

    def page(self):
        return self.client.get(self.address(None, 'article_detail')).content.decode()

    def test_the_page_shows_them_with_their_words(self):
        page = self.page()
        self.assertInHTML(f'<img src="{self.address(1)}" width="200" height="400" loading="lazy" decoding="async" '
                          'alt="Figure 1. A &quot;field&quot; &amp; &lt;b&gt;maize&lt;/b&gt;.">', page)
        self.assertIn('alt="Picture 2 of this article"', page)
        self.assertIn('Figure 3. Not in the file. The picture is in the', page)
        self.assertIn(f'"image":["http://testserver{self.address(1)}"', page)

    def test_a_picture_is_a_picture(self):
        for number, kind in ((1, 'image/jpeg'), (2, 'image/png')):
            answer = self.client.get(self.address(number))
            self.assertEqual((answer.status_code, answer['Content-Type']), (200, kind))
            self.assertEqual(answer['X-Content-Type-Options'], 'nosniff')
            self.assertIn('inline', answer['Content-Disposition'])
            self.assertNotIn(b'patient', b''.join(answer.streaming_content))
            self.assertEqual(self.client.get(self.address(number), headers={'If-None-Match': answer['ETag']}).status_code, 304)
        for number in (0, 3, 99):
            self.assertEqual(self.client.get(self.address(number)).status_code, 404)

    def test_it_is_hidden_when_the_text_is_hidden(self):
        journals, articles = Journal.objects.filter(pk=self.journal.pk), PublicationRecord.objects.filter(pk=self.article.pk)
        for records, hidden, shown in (
            (journals, {'open_access_model': 'subscription'}, {'open_access_model': self.journal.open_access_model}),
            (journals, {'is_active': False}, {'is_active': True}),
            (articles, {'is_published': False}, {'is_published': True}),
        ):
            with self.subTest(hidden):
                records.update(**hidden)
                self.assertEqual(self.client.get(self.address()).status_code, 404)
                records.update(**shown)

    def test_the_xml_names_them(self):
        article = ET.fromstring(self.client.get(self.address(None, 'article_xml')).content)
        graphics = [found.get('{http://www.w3.org/1999/xlink}href') for found in article.iter('graphic')]
        self.assertEqual(graphics, [f'http://testserver{self.address(number)}' for number in (1, 2)])
        self.assertEqual(article.findtext('.//fig/caption/p'), CAPTION)

    def test_a_new_version_replaces_them_and_leaves_no_old_file(self):
        [first, second] = self.article.pictures.all()
        self.version.manuscript_file.save('paper.docx', ContentFile(word_file(picture('PNG'))))
        with self.captureOnCommitCallbacks(execute=True):
            self.assertEqual(save_pictures(PublicationRecord.objects.get(pk=self.article.pk)), 1)
        self.assertFalse(first.file.storage.exists(first.file.name) or second.file.storage.exists(second.file.name))
        found = PublicationPicture.objects.get()
        self.assertTrue(found.file.storage.exists(found.file.name))

    def test_a_picture_nobody_can_open_does_not_stop_the_paper(self):
        from unittest import mock

        with mock.patch('publishing.services.pictures.redraw', side_effect=OSError), self.assertLogs('publishing.services.pictures'):
            self.assertEqual(save_pictures(self.article), 0)
        self.assertIn('Figure 1. A &quot;field&quot;', self.page())

    def test_older_articles_get_theirs(self):
        PublicationPicture.objects.all().delete()
        call_command('article_pictures', stdout=io.StringIO())
        self.assertEqual(self.article.pictures.count(), 2)
