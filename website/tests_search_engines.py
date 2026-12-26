"""What Google, Bing and Google Scholar get to read."""

import json
import re
from unittest import mock

from django.core.cache import cache
from django.core.paginator import Paginator
from django.test import RequestFactory, SimpleTestCase, TestCase, override_settings
from django.urls import reverse

from multition.testing import make_journal, make_manuscript, make_publication, make_user
from publishing.full_text import article_sections
from publishing.models import ManuscriptAuthor, PublicationRecord
from website import indexnow
from website.seo import INDEXABLE, list_page_seo, page_title, summary
from website.tasks import tell_search_engines

KEY = 'a1b2c3d4e5f6a7b8'
SENT = {'INDEXNOW_KEY': KEY, 'SITE_BASE_URL': 'https://main.example'}
TEXT = {'sections': [
    {'heading': '1. Introduction', 'blocks': [
        {'type': 'paragraph', 'text': 'Maize <script>alert(1)</script> grows well.'},
        {'type': 'subheading', 'text': 'Fields'},
        {'type': 'table', 'caption': 'Table 1. Farms', 'rows': [['Farm', 'Plants'], ['A', '120'], []]},
        {'type': 'figure', 'caption': 'Figure 1. A field.', 'rel_id': 'rId4'},
        {'type': 'equation', 'text': 'y = ax + b', 'number': '(1)'},
        {'type': 'unknown', 'text': 'Still shown'}, {'type': 'paragraph', 'text': ' '}, 'not a block',
    ]},
    {'heading': 'Empty', 'blocks': []}, None,
]}


class HelperTests(SimpleTestCase):
    def test_a_title_takes_the_longest_ending_that_fits(self):
        self.assertEqual(page_title('Short', 'Long name of the site', 'Site'), 'Short | Long name of the site')
        self.assertEqual(page_title('x' * 50, 'y' * 20, 'Site'), f'{"x" * 50} | Site')
        self.assertEqual(page_title('x' * 90, 'Site'), 'x' * 90)
        self.assertEqual(page_title('All issues', 'y' * 80, 'z' * 70, always=True), f'All issues | {"z" * 70}')

    def test_a_description_ends_between_two_words(self):
        text = summary('word ' * 80)
        self.assertLessEqual(len(text), 155)
        self.assertTrue(text.endswith('word ...'))
        self.assertEqual(summary(''), '')

    def test_plain_pages_of_a_list_are_indexed_and_filters_are_not(self):
        pages = Paginator(list(range(50)), 20)
        for query, number, robots, ending in (
            ('', 1, INDEXABLE, '/x/'), ('?page=2', 2, INDEXABLE, '/x/?page=2'), ('?page=1', 1, 'noindex, follow', '/x/'),
            ('?page=99', 3, 'noindex, follow', '/x/?page=3'), ('?q=ecg&page=2', 2, 'noindex, follow', '/x/?page=2'),
        ):
            with self.subTest(query):
                seo = list_page_seo(RequestFactory().get(f'/x/{query}'), pages.page(number), 'Things | Site')
                self.assertEqual(seo['robots'], robots)
                self.assertTrue(seo['canonical_url'].endswith(ending))
                self.assertEqual(seo['title'], 'Things | Site' if number == 1 else f'Things, page {number} | Site')


class ArticleTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.journal = make_journal()
        cls.article = make_publication(make_manuscript(cls.journal, make_user('author@example.org')))

    def setUp(self):
        cache.clear()

    def page(self):
        return self.client.get(self.article.get_absolute_url())

    def change(self, **values):
        PublicationRecord.objects.filter(pk=self.article.pk).update(**values)

    def data(self, page, kind):
        blocks = re.findall(r'<script type="application/ld\+json">(.*?)</script>', page.content.decode(), re.S)
        return next(found for found in map(json.loads, blocks) if found.get('@type') == kind)

    def test_the_full_text_is_on_the_page_and_nothing_in_it_becomes_html(self):
        self.assertNotContains(self.page(), 'id="full-text"')
        self.change(source_representation_json=TEXT)
        page = self.page()
        self.assertContains(page, '<h3>1. Introduction</h3>', html=True)
        self.assertContains(page, 'Maize &lt;script&gt;alert(1)&lt;/script&gt; grows well.')
        self.assertNotContains(page, '<script>alert(1)')
        for words in ('<th scope="col">Plants</th>', 'Figure 1. A field. The picture is in the', 'y = ax + b', 'Still shown'):
            self.assertContains(page, words)
        self.assertNotContains(page, 'Empty</h3>')
        self.assertContains(page, 'citation_fulltext_html_url')
        self.assertGreater(self.data(page, 'ScholarlyArticle')['wordCount'], 5)

    def test_some_texts_stay_in_the_pdf(self):
        self.article.source_representation_json = {'sections': [{'heading': 'Manuscript Body', 'blocks': [{'text': 'A'}]}]}
        self.assertEqual(article_sections(self.article), [])
        self.article.source_representation_json = TEXT
        self.assertEqual(len(article_sections(self.article)), 1)
        self.article.journal.open_access_model = 'subscription'
        self.assertEqual(article_sections(self.article), [])

    def test_a_withdrawn_article_says_so_in_lists_of_results(self):
        self.change(notice_type=PublicationRecord.NoticeType.RETRACTION)
        self.assertContains(self.page(), f'<title>Retracted: {self.article.manuscript.title}')
        feed = self.client.get(reverse('publishing:journal_feed', kwargs={'slug': self.journal.slug}))
        self.assertContains(feed, f'<title>Retracted: {self.article.manuscript.title}</title>')

    def test_each_journal_has_a_feed_of_published_articles(self):
        address = reverse('publishing:journal_feed', kwargs={'slug': self.journal.slug})
        self.assertContains(self.page(), f'type="application/rss+xml" title="{self.journal.title}: new articles" href="{address}"')
        self.assertContains(self.client.get(address), self.article.get_absolute_url())
        self.change(is_published=False)
        self.assertNotContains(self.client.get(address), self.article.get_absolute_url())
        self.assertEqual(self.client.get(reverse('publishing:journal_feed', kwargs={'slug': 'none'})).status_code, 404)

    def test_an_empty_archive_is_left_out_until_there_is_an_issue(self):
        archive = reverse('publishing:journal_archive', kwargs={'slug': self.journal.slug})
        self.assertContains(self.client.get('/sitemap.xml'), archive)
        self.change(is_published=False)
        self.assertNotContains(self.client.get('/sitemap.xml'), archive)
        self.assertContains(self.client.get(archive), '<meta name="robots" content="noindex, follow">')

    def test_pages_about_one_person_or_one_message_are_left_out(self):
        author = make_user()
        row = ManuscriptAuthor.objects.create(
            manuscript=self.article.manuscript, order=1, full_name='Co Author', email='co@example.org'
        )
        confirm = self.client.get(reverse('publishing:coauthor_confirm', args=[row.confirmation_token]))
        self.assertContains(confirm, '<meta name="robots" content="noindex, nofollow">')
        self.client.force_login(author)
        for answer in (
            confirm,
            self.client.get(reverse('account:verify_email', args=['wrong'])),
            *(self.client.get(reverse(name)) for name in (
                'account:resend_verification', 'publishing:resend_verification', 'internships:resend_verification',
                'publishing:fee_webhook', 'internships:application_fee_webhook',
            )),
        ):
            with self.subTest(path=answer.request['PATH_INFO']):
                self.assertEqual(answer['X-Robots-Tag'], 'noindex, nofollow, noarchive, nosnippet')

    def test_the_list_of_articles_lets_search_engines_through(self):
        address = reverse('publishing:publications_repository')
        self.assertEqual(self.client.get(address)['X-Robots-Tag'], INDEXABLE)
        self.assertEqual(self.client.get(f'{address}?q=x')['X-Robots-Tag'], 'noindex, follow')

    @override_settings(SEARCH_ENGINE_VERIFICATION={'msvalidate.01': 'CODE1'})
    def test_the_codes_of_the_owner_are_in_the_head(self):
        self.assertContains(self.page(), '<meta name="msvalidate.01" content="CODE1">')


class IndexNowTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.article = make_publication(make_manuscript(make_journal(), make_user('author@example.org')))

    def setUp(self):
        cache.clear()

    def saved(self, **values):
        for name, value in values.items():
            setattr(self.article, name, value)
        with mock.patch.object(tell_search_engines, 'delay') as delay, self.captureOnCommitCallbacks(execute=True):
            self.article.save()
        return [call.args[0] for call in delay.call_args_list]

    def test_nothing_is_sent_without_a_key(self):
        self.assertEqual(self.saved(), [])
        with override_settings(**{**SENT, 'SITE_BASE_URL': 'http://main.example'}):
            self.assertEqual(self.saved(), [])
        with override_settings(**{**SENT, 'INDEXNOW_KEY': 'bad key!'}):
            self.assertEqual(self.saved(), [])

    @override_settings(**SENT)
    def test_a_public_article_is_sent_once_in_a_while(self):
        [pages] = self.saved()
        self.assertIn(f'https://main.example{self.article.get_absolute_url()}', pages)
        self.assertEqual(self.saved(), [])

    @override_settings(**SENT)
    def test_an_unpublished_article_is_never_sent(self):
        self.assertEqual(self.saved(is_published=False), [])

    @override_settings(**SENT)
    def test_a_problem_does_not_stop_a_publication(self):
        with mock.patch.object(tell_search_engines, 'delay', side_effect=OSError('no broker')):
            with self.captureOnCommitCallbacks() as waiting:
                self.article.save()
        self.assertTrue(all(waiting))

    @override_settings(**SENT)
    def test_each_host_gets_its_own_message(self):
        with mock.patch.object(indexnow.urllib.request, 'urlopen') as urlopen:
            tell_search_engines(['https://main.example/a/', 'https://health.main.example/', 'https://main.example/b/'])
        sent = [json.loads(call.args[0].data) for call in urlopen.call_args_list]
        self.assertEqual([(one['host'], len(one['urlList'])) for one in sent], [('main.example', 2), ('health.main.example', 1)])
        self.assertEqual(sent[1]['keyLocation'], f'https://health.main.example/{KEY}.txt')

    def test_the_key_can_be_read_only_when_it_is_set(self):
        self.assertEqual(self.client.get(f'/{KEY}.txt').status_code, 404)
        with override_settings(**SENT):
            self.assertEqual(self.client.get(f'/{KEY}.txt').content.decode(), KEY)
            self.assertEqual(self.client.get('/other-name.txt').status_code, 404)
