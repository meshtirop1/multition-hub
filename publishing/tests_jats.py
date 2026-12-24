"""The XML of an article that library services read."""

import xml.etree.ElementTree as ET

from django.test import TestCase
from django.urls import reverse

from multition.testing import make_journal, make_manuscript, make_publication, make_user
from publishing.jats import NAMESPACE
from publishing.models import ManuscriptAuthor, PublicationRecord

SECTIONS = {
    'sections': [{'heading': '1. Introduction', 'blocks': [
        {'type': 'paragraph', 'text': 'Less < more & \x0bmore.'},
        {'type': 'subheading', 'text': 'Fields'},
        {'type': 'table', 'caption': 'Table 1', 'rows': [['Farm', 'Plants'], ['A', '120']], 'footnote': 'Counted by hand.'},
        {'type': 'equation', 'text': 'y = x', 'number': '(1)'},
        {'type': 'figure', 'caption': 'Figure 1. A field.'},
    ]}],
    'references': ['[1] A. Writer, "A paper," 2025.', ' ', None],
}
LANG = '{http://www.w3.org/XML/1998/namespace}lang'


class ArticleXmlTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.journal = make_journal()
        cls.paper = make_manuscript(cls.journal, make_user('author@example.org'), title='Counting maize', keywords='maize, drones')
        cls.article = make_publication(cls.paper)
        cls.paper.authors.all().delete()
        for order, (name, orcid, shown) in enumerate((('Dr. Amina Otieno', '0000-0002-1825-0097', True), ('Juma Said', '', False)), 1):
            ManuscriptAuthor.objects.create(
                manuscript=cls.paper, order=order, full_name=name, orcid=orcid, email=f'person{order}@example.org',
                affiliation='A University', city='Nairobi', country='Kenya', is_corresponding=shown,
            )

    def change(self, **values):
        PublicationRecord.objects.filter(pk=self.article.pk).update(**values)

    def xml(self):
        answer = self.client.get(reverse('publishing:article_xml', kwargs={'slug': self.paper.slug}))
        self.assertEqual((answer.status_code, answer['X-Robots-Tag']), (200, 'noindex'))
        return ET.fromstring(answer.content)

    def test_the_details(self):
        article = self.xml()
        self.assertEqual((article.tag, article.get(LANG), article.get('dtd-version')), ('article', 'en', '1.3'))
        self.assertEqual(article.findtext('.//article-title'), 'Counting maize')
        self.assertEqual([word.text for word in article.iter('kwd')], ['maize', 'drones'])
        people = article.findall('.//contrib')
        self.assertEqual(people[0].findtext('name/surname'), 'Otieno')
        self.assertEqual(people[0].findtext('name/given-names'), 'Amina')
        self.assertEqual(people[0].findtext('contrib-id'), 'https://orcid.org/0000-0002-1825-0097')
        self.assertEqual({person.find('xref').get('rid') for person in people}, {aff.get('id') for aff in article.iter('aff')})

    def test_only_a_public_address_and_a_confirmed_doi_are_in_it(self):
        self.change(doi='10.1234/x.1', doi_status=PublicationRecord.DOIStatus.PENDING_REGISTRATION)
        article = self.xml()
        self.assertEqual([found.text for found in article.iter('email')], ['person1@example.org'])
        self.assertNotIn('10.1234/x.1', ET.tostring(article, 'unicode'))
        self.change(doi_status=PublicationRecord.DOIStatus.REGISTERED)
        self.assertEqual(self.xml().findtext('.//article-id[@pub-id-type="doi"]'), '10.1234/x.1')

    def test_the_parts_are_in_the_order_of_the_standard(self):
        self.change(source_representation_json=SECTIONS)
        article = self.xml()
        self.assertEqual([part.tag for part in article], ['front', 'body', 'back'])
        order = [
            'article-id', 'article-categories', 'title-group', 'contrib-group', 'aff', 'pub-date', 'volume', 'issue', 'fpage',
            'lpage', 'elocation-id', 'history', 'permissions', 'self-uri', 'abstract', 'kwd-group', 'counts',
        ]
        places = [order.index(part.tag) for part in article.find('front/article-meta')]
        self.assertEqual(places, sorted(places))

    def test_the_text_of_the_article(self):
        self.assertIsNone(self.xml().find('body'))
        self.change(source_representation_json=SECTIONS)
        section = self.xml().find('body/sec')
        self.assertEqual(section.findtext('p'), 'Less < more & more.')
        inner = section.find('sec')
        self.assertEqual([part.tag for part in inner], ['title', 'table-wrap', 'disp-formula', 'p'])
        self.assertEqual([cell.text for cell in inner.iter('td')], ['A', '120'])
        self.assertEqual([found.text for found in self.xml().iter('mixed-citation')], ['[1] A. Writer, "A paper," 2025.'])

    def test_a_withdrawn_article_says_so(self):
        self.change(notice_type=PublicationRecord.NoticeType.RETRACTION, notice_text='The numbers were wrong.')
        self.assertEqual(self.xml().findtext('front/notes/sec/p'), 'The numbers were wrong.')

    def test_an_article_that_is_not_public_has_no_xml(self):
        self.change(is_published=False)
        address = reverse('publishing:article_xml', kwargs={'slug': self.paper.slug})
        self.assertEqual(self.client.get(address).status_code, 404)

    def test_library_services_can_collect_it(self):
        self.change(source_representation_json=SECTIONS)
        answer = self.client.get('/publishing/oai/', {'verb': 'ListRecords', 'metadataPrefix': 'jats'})
        record = ET.fromstring(answer.content).find(f'.//{{{NAMESPACE}}}article')
        self.assertEqual(record.findtext(f'.//{{{NAMESPACE}}}article-title'), 'Counting maize')
        self.assertEqual(record.findtext(f'{{{NAMESPACE}}}body/{{{NAMESPACE}}}sec/{{{NAMESPACE}}}title'), '1. Introduction')
        wrong = self.client.get('/publishing/oai/', {'verb': 'ListRecords', 'metadataPrefix': 'marc'})
        self.assertContains(wrong, 'cannotDisseminateFormat')
