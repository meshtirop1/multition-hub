"""Rules of the division registry: validation, cached reads, module menus, addresses and the admin form."""

from __future__ import annotations

from datetime import timedelta
from unittest import mock

from django.contrib.staticfiles import finders
from django.core.cache import cache
from django.core.exceptions import ImproperlyConfigured, ValidationError
from django.db import IntegrityError, connection, transaction
from django.db.models import ProtectedError
from django.template.loader import render_to_string
from django.test import RequestFactory, SimpleTestCase, TestCase, TransactionTestCase
from django.test.utils import CaptureQueriesContext
from django.urls import Resolver404, path, resolve, reverse
from django.utils import timezone

from divisions import services, theme
from divisions.addresses import ARCHITECTURE_NAMES, reserved_slugs
from divisions.models import Division, DivisionModule
from divisions.registry import Module, ModuleProvider, providers, register_module
from divisions.theme import DivisionTheme, contrast_ratio
from multition.testing import health_division, make_internship_setup, make_journal, make_user
from website.models import Inquiry, NewsArticle, Product


def build_division(**changes) -> Division:
    values = {
        'name': 'Energy', 'nav_label': 'Energy', 'slug': 'energy', 'status': 'live', 'order': 40,
        'color_main': '#4B2E83', 'color_tint': '#F3EFFA',
    }
    return Division(**{**values, **changes})


def create_division(**changes) -> Division:
    division = build_division(**changes)
    division.full_clean()
    division.save()
    services.set_division_modules(division, Module.values)
    return division


def plain_page(request, division):
    from django.http import HttpResponse

    return HttpResponse(f'Journals of {division.name}')


class CacheCleanTestCase(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)


class SeedTests(TestCase):
    def test_four_divisions_with_their_colours(self):
        rows = Division.objects.values_list('slug', 'name', 'nav_label', 'status', 'color_main', 'color_tint', 'motif')
        self.assertEqual(list(rows), [
            ('health', 'Health Tech', 'Health', 'live', '#0B6668', '#EAF7F7', 'signal'),
            ('agriculture', 'Agriculture', 'Agriculture', 'live', '#3D6B1F', '#F0F5E8', 'field'),
            ('transport', 'Transport', 'Transport', 'live', '#A8430A', '#FCF0E8', 'route'),
            ('tourism', 'Tourism', 'Tourism', 'live', '#8A2F5B', '#FBEFF5', 'trail'),
        ])
        self.assertEqual(health_division().full_name, 'Multition Health Tech')

    def test_seeded_rows_pass_the_same_rules_as_the_form(self):
        for division in Division.objects.all():
            division.full_clean()
            self.assertEqual(set(division.modules.values_list('module', flat=True)), set(Module.values))


class ColourRuleTests(TestCase):
    def assertRefused(self, field, **changes):
        with self.assertRaises(ValidationError) as caught:
            build_division(**changes).full_clean()
        self.assertEqual(list(caught.exception.message_dict), [field], changes)

    def test_contrast_ratio_matches_the_standard(self):
        self.assertAlmostEqual(contrast_ratio('#000000', '#FFFFFF'), 21)
        self.assertAlmostEqual(contrast_ratio('#FFFFFF', '#FFFFFF'), 1)
        # The usual example of the lightest grey that passes, and the next one that does not.
        self.assertGreaterEqual(contrast_ratio('#767676', '#FFFFFF'), 4.5)
        self.assertLess(contrast_ratio('#777777', '#FFFFFF'), 4.5)

    def test_white_text_must_be_readable_on_the_main_colour(self):
        build_division(color_main='#767676', color_tint='#FFFFFF').full_clean()
        self.assertRefused('color_main', color_main='#777777', color_tint='#FFFFFF')

    def test_main_colour_must_be_readable_on_the_tint(self):
        self.assertRefused('color_tint', color_tint='#9080B0')

    def test_every_text_colour_must_be_readable_on_the_tint(self):
        # The main colour can be read on this tint, but the grey of notes and labels cannot.
        self.assertGreaterEqual(contrast_ratio('#000000', '#8FA0AD'), 4.5)
        self.assertRefused('color_tint', color_main='#000000', color_tint='#8FA0AD')

    def test_text_colours_are_those_of_the_style_sheet(self):
        with open(finders.find('css/public.css'), encoding='utf-8') as file:
            css = file.read()
        for variable, colour in theme.TEXT_ON_TINT.items():
            self.assertIn(f'{variable}: {colour};', css)

    def test_only_full_hex_colours(self):
        for bad in ('red', '#FFF', '#12345G', '4B2E83', '#4B2E8', '#000;}/*'[:7], '#4B2E8\n'):
            self.assertRefused('color_main', color_main=bad)
            self.assertRefused('color_tint', color_tint=bad)

    def test_unsafe_stored_colour_never_reaches_the_page(self):
        division = build_division(color_main='}</styl')
        self.assertEqual(division.theme.css_variables, '')
        self.assertNotIn('<style', render_to_string('divisions/partials/theme.html', {'division_theme': division.theme}))
        self.assertNotIn('<style', render_to_string('divisions/partials/theme.html', {}))

    def test_theme_partial_writes_the_variables(self):
        theme = DivisionTheme('#3D6B1F', '#F0F5E8', 'field')
        self.assertIn(
            '<style>:root { --division: #3D6B1F; --division-tint: #F0F5E8; '
            '--division-deep: #244012; --division-on: #FFFFFF; }</style>',
            render_to_string('divisions/partials/theme.html', {'division_theme': theme}),
        )


class AddressRuleTests(TestCase):
    def assertSlugRefused(self, slug):
        with self.assertRaises(ValidationError, msg=slug) as caught:
            build_division(slug=slug).full_clean()
        self.assertIn('slug', caught.exception.message_dict)

    def test_words_in_use_or_promised_are_refused(self):
        for slug in {'admin', 'about', 'contact', 'insights', 'legal', 'static', 'media', 'p', 'news'} | ARCHITECTURE_NAMES:
            self.assertSlugRefused(slug)

    def test_reserved_words_follow_the_url_patterns(self):
        from multition import urls

        self.assertNotIn('energy', reserved_slugs())
        with mock.patch.object(urls, 'urlpatterns', [path('energy/today/', lambda request: None), *urls.urlpatterns]):
            from django.urls import clear_url_caches

            clear_url_caches()
            self.addCleanup(clear_url_caches)
            self.assertIn('energy', reserved_slugs())
            self.assertSlugRefused('energy')

    def test_seeded_and_free_words_are_not_reserved(self):
        self.assertFalse(reserved_slugs() & {'health', 'agriculture', 'transport', 'tourism', 'energy', 'education'})

    def test_format(self):
        for slug in ('Energy', 'my_energy', '9energy', 'energy-', '-energy', 'a--b', 'a b'):
            self.assertSlugRefused(slug)
        build_division(slug='clean-energy2').full_clean()

    def test_a_live_division_keeps_its_address(self):
        division = create_division()
        division.slug = 'power'
        with self.assertRaises(ValidationError):
            division.full_clean()
        Division.objects.filter(pk=division.pk).update(status='draft')
        division.full_clean()


class ModuleTests(CacheCleanTestCase):
    def keys(self, division):
        return [item['key'] for item in services.division_menu(division)]

    def test_a_module_shows_only_when_on_and_published(self):
        health = health_division()
        self.assertEqual(self.keys(health), [])
        journal = make_journal()
        self.assertEqual(services.division_menu(health), [
            {'key': 'journals', 'label': 'Journals', 'url': '/health/journals/'},
        ])
        self.assertEqual(self.keys(Division.objects.get(slug='transport')), [])

        services.set_division_modules(health, ['news'])
        self.assertEqual(self.keys(health), [])
        services.set_division_modules(health, ['journals', 'news'])
        self.assertEqual(self.keys(health), ['journals'])

        journal.is_active = False
        journal.save()
        self.assertEqual(self.keys(health), [])

    def test_products_and_news(self):
        health = health_division()
        product = Product.objects.create(division=health, slug='one', name='One', is_published=False)
        NewsArticle.objects.create(slug='group', title='Group news', published_at=timezone.localdate())
        self.assertEqual(self.keys(health), [])
        product.is_published = True
        product.save()
        NewsArticle.objects.create(division=health, slug='ours', title='Ours', published_at=timezone.localdate())
        self.assertEqual(self.keys(health), ['products', 'news'])

    def test_studies_and_models(self):
        from deployments.models import ModelPackage
        from research.models import ResearchStudy

        health = health_division()
        study = ResearchStudy.objects.create(division=health, study_id='S1', title='S', principal_investigator=make_user())
        package = ModelPackage.objects.create(division=health, code='P1', slug='p1', name='P', is_active=False)
        self.assertEqual(self.keys(health), [])
        study.is_public = package.is_active = True
        study.save()
        package.save()
        self.assertEqual(self.keys(health), ['research', 'ai_models'])
        self.assertEqual(services.module_url(health, 'ai_models'), '/health/ai-models/')

    def test_internships_need_a_public_position_open_today(self):
        from internships.models import InternshipOpportunity

        health = health_division()
        make_internship_setup()
        position = InternshipOpportunity.objects.latest('created_at')
        today = timezone.localdate()

        def shown(**changes):
            for name, value in {
                'status': 'published', 'visibility': 'public', 'open_date': today, 'close_date': None, **changes,
            }.items():
                setattr(position, name, value)
            position.save()
            return self.keys(health) == ['internships']

        self.assertTrue(shown())
        self.assertTrue(shown(open_date=today, close_date=today))
        self.assertFalse(shown(status='draft'))
        self.assertFalse(shown(visibility='private'))
        self.assertFalse(shown(open_date=today + timedelta(days=1)))
        self.assertFalse(shown(close_date=today - timedelta(days=1)))

    def test_module_without_an_app_stays_hidden(self):
        self.assertTrue(DivisionModule.objects.filter(division=health_division(), module='services').exists())
        with mock.patch.dict(providers):
            del providers[Module.SERVICES]
            self.assertNotIn('services', self.keys(health_division()))
            self.assertEqual(self.client.get('/health/services/').status_code, 404)

    def test_registration_mistakes_are_reported(self):
        with self.assertRaises(ValueError):
            register_module('jurnals', published_division_ids=list, watches=[])
        with self.assertRaises(ImproperlyConfigured):
            register_module('journals', published_division_ids=list, watches=[])


class CachedReadTests(CacheCleanTestCase):
    def test_no_queries_once_cached(self):
        def read_everything():
            for division in services.live_divisions():
                services.division_context(division)
            services.live_division('health')
            services.live_division('nobody')

        read_everything()
        with self.assertNumQueries(0):
            read_everything()

    def test_loading_does_not_cost_more_with_more_divisions(self):
        with CaptureQueriesContext(connection) as before:
            services._load()
        for n in range(5):
            create_division(name=f'D{n}', slug=f'd{n}')
        with self.assertNumQueries(len(before)):
            services._load()

    def test_division_page_makes_no_division_query(self):
        self.client.get('/health/')
        with CaptureQueriesContext(connection) as captured:
            self.assertEqual(self.client.get('/health/').status_code, 200)
        registry = ('divisions_division"', 'divisions_divisionmodule"')
        self.assertEqual([q['sql'] for q in captured if any(table in q['sql'] for table in registry)], [])

    def test_live_only_and_in_order(self):
        create_division(order=5)
        create_division(name='Hidden', slug='hidden', status='draft', order=1)
        self.assertEqual([d.slug for d in services.live_divisions()], ['energy', 'health', 'agriculture', 'transport', 'tourism'])
        self.assertIsNone(services.live_division('hidden'))

    def test_rolled_back_change_is_forgotten(self):
        services.live_divisions()
        with self.assertRaises(RuntimeError), transaction.atomic():
            create_division()
            self.assertIsNotNone(services.live_division('energy'))
            raise RuntimeError
        with self.assertNumQueries(0):
            self.assertIsNone(services.live_division('energy'))

    def test_works_when_the_cache_is_down(self):
        broken = mock.Mock()
        broken.get_many.side_effect = broken.set.side_effect = ConnectionError
        with mock.patch.object(services, 'cache', broken), self.assertLogs('divisions.services', 'ERROR'):
            self.assertEqual(self.client.get('/health/').status_code, 200)
            services._start_new_version()


class OneSnapshotTests(CacheCleanTestCase):
    """One read of the shared cache for each request, and none kept anywhere else."""

    def count_reads(self, action):
        with mock.patch.object(services.cache, 'get_many', wraps=cache.get_many) as get_many:
            action()
        return sum(services.VERSION_KEY in call.args[0] for call in get_many.call_args_list)

    def test_one_read_for_each_request(self):
        for address in ('/', '/health/', '/about/', '/sitemap.xml'):
            self.assertEqual(self.count_reads(lambda address=address: self.client.get(address)), 1, address)
        self.assertEqual(self.count_reads(lambda: [self.client.get('/health/') for _ in range(3)]), 3)

    def test_nothing_is_kept_outside_a_request(self):
        self.client.get('/')
        self.assertIsNone(services._kept.get())
        self.assertEqual(self.count_reads(lambda: [services.live_divisions() for _ in range(3)]), 3)

    def test_one_load_while_the_cache_is_down(self):
        broken = mock.Mock()
        broken.get_many.side_effect = broken.set.side_effect = ConnectionError
        with (
            mock.patch.object(services, 'cache', broken),
            mock.patch.object(services, '_load', wraps=services._load) as load,
            self.assertLogs('divisions.services', 'ERROR'),
        ):
            self.client.get('/health/')
        self.assertEqual(load.call_count, 1)

    def test_an_error_page_forgets_too(self):
        with self.assertRaises(RuntimeError), services.one_snapshot():
            services.live_divisions()
            raise RuntimeError
        self.assertIsNone(services._kept.get())


class InvalidationTests(TransactionTestCase):
    """Real commits, because the cache is refreshed only when a change is committed."""

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        Division.objects.all().delete()
        self.division = create_division()

    def test_commits_reach_the_cache(self):
        self.assertEqual([d.name for d in services.live_divisions()], ['Energy'])
        with self.assertNumQueries(0):
            services.live_divisions()

        self.division.name = 'Power'
        self.division.save()
        self.assertEqual([d.name for d in services.live_divisions()], ['Power'])

        product = Product.objects.create(division=self.division, slug='grid', name='Grid')
        self.assertEqual(services.visible_modules(self.division), [Module.PRODUCTS])
        services.set_division_modules(self.division, [])
        self.assertEqual(services.visible_modules(self.division), [])
        services.set_division_modules(self.division, ['products'])
        self.assertEqual(services.visible_modules(self.division), [Module.PRODUCTS])
        product.delete()
        self.assertEqual(services.visible_modules(self.division), [])

        self.division.delete()
        self.assertEqual(services.live_divisions(), [])

    def test_uncommitted_change_is_not_cached_for_others(self):
        services.live_divisions()
        with transaction.atomic():
            self.division.name = 'Unfinished'
            self.division.save()
            self.assertEqual(services.live_divisions()[0].name, 'Unfinished')
            self.assertEqual(cache.get(services.SNAPSHOT_KEY)['data']['divisions'][0][1], 'Energy')
            transaction.set_rollback(True)
        self.assertEqual(services.live_divisions()[0].name, 'Energy')

    def test_a_request_sees_its_own_change(self):
        with services.one_snapshot():
            self.assertEqual(services.live_divisions()[0].name, 'Energy')
            with transaction.atomic():
                self.division.name = 'Unfinished'
                self.division.save()
                self.assertEqual(services.live_divisions()[0].name, 'Unfinished')
                transaction.set_rollback(True)
            self.assertEqual(services.live_divisions()[0].name, 'Energy')
            self.division.name = 'Power'
            self.division.save()
            self.assertEqual(services.live_divisions()[0].name, 'Power')

    def test_slow_reader_cannot_bring_old_data_back(self):
        cache.clear()
        real_load = services._load

        def load_then_someone_saves():
            data = real_load()
            self.division.name = 'Newer'
            self.division.save()
            return data

        with mock.patch.object(services, '_load', load_then_someone_saves):
            services.live_divisions()
        self.assertEqual(services.live_divisions()[0].name, 'Newer')


class AddressTests(CacheCleanTestCase):
    def test_only_live_divisions_have_an_address(self):
        response = self.client.get('/health/')
        self.assertContains(response, '--division: #0B6668;')
        self.assertContains(response, 'Multition Health Tech')
        self.assertContains(response, 'content="index, follow')
        self.assertEqual(response.context['division'], health_division())
        self.assertEqual(response.context['division_menu'], [])
        self.assertEqual(response.context['division_theme'].motif, 'signal')
        Division.objects.filter(slug='agriculture').update(status='draft')
        services.invalidate_divisions()
        for address in ('/agriculture/', '/energy/', '/Health/', '/health/journals/', '/health/unknown/', '/agriculture/news/'):
            self.assertEqual(self.client.get(address).status_code, 404, address)

        create_division()
        self.assertContains(self.client.get('/energy/'), '--division: #4B2E83;')
        self.assertRedirects(self.client.get('/energy'), '/energy/', status_code=301)

    def test_module_page(self):
        make_journal()
        self.assertContains(self.client.get('/health/'), 'href="/health/journals/"')
        self.assertContains(self.client.get('/health/journals/'), '>Journals</h1>')

    def test_an_app_can_draw_its_own_module_page(self):
        make_journal()
        provider = ModuleProvider(providers[Module.JOURNALS].published_division_ids, f'{__name__}.plain_page')
        with mock.patch.dict(providers, {Module.JOURNALS: provider}):
            self.assertContains(self.client.get('/health/journals/'), 'Journals of Health Tech')

    def test_division_never_takes_an_existing_address(self):
        """Even a row written without the form cannot shadow a page."""
        for order, slug in enumerate(sorted(reserved_slugs())):
            Division.objects.bulk_create([build_division(name=slug, slug=slug, order=order)])
        services.invalidate_divisions()
        for address in ('/about/', '/research/', '/papers/', '/careers/', '/publishing/', '/internships/', '/admin/', '/workspace/'):
            self.assertNotEqual(resolve(address).namespace, 'divisions', address)
        self.assertNotEqual(resolve('/research/calls/').namespace, 'divisions')

    def test_live_divisions_are_in_every_template(self):
        from django.template import RequestContext, Template

        page = Template('{% for item in LIVE_DIVISIONS %}{{ item.nav_label }} {{ item.get_absolute_url }}{% endfor %}')
        self.assertEqual(page.render(RequestContext(RequestFactory().get('/'))), 'Health /health/Agriculture /agriculture/Transport /transport/Tourism /tourism/')

    def test_reverse_takes_a_division_or_its_slug(self):
        self.assertEqual(reverse('divisions:home', args=[health_division()]), '/health/')
        self.assertEqual(reverse('divisions:module', args=['health', 'ai_models']), '/health/ai-models/')
        self.assertEqual(resolve('/health/').kwargs['division'], health_division())
        with self.assertRaises(Resolver404):
            resolve('/energy/')


class RecordTests(TestCase):
    def test_a_division_with_records_cannot_be_deleted(self):
        make_journal()
        with self.assertRaises(ProtectedError):
            health_division().delete()

    def test_products_need_a_division(self):
        with self.assertRaises(IntegrityError), transaction.atomic():
            Product.objects.create(slug='lost', name='Lost')

    def test_study_form_and_api_ask_for_the_division(self):
        from accounts.models import User
        from api.serializers import DepartmentSerializer, ResearchStudySerializer
        from research.forms import ResearchStudyForm

        investigator = User.objects.create_superuser('pi@example.org', 'StrongPass!2026x', full_name='Investigator')
        self.assertIn('division', ResearchStudyForm({}).errors)
        study = {'study_id': 'S1', 'title': 'S', 'objective': 'O', 'principal_investigator': investigator.pk}
        without = ResearchStudySerializer(data=study)
        self.assertFalse(without.is_valid())
        self.assertEqual(list(without.errors), ['division'])
        complete = ResearchStudySerializer(data={**study, 'division': 'health'})
        self.assertTrue(complete.is_valid(), complete.errors)
        self.assertEqual(complete.save().division, health_division())
        self.assertEqual(complete.data['division'], 'health')

        shared = DepartmentSerializer(data={'code': 'HR', 'name': 'People'})
        self.assertTrue(shared.is_valid(), shared.errors)
        self.assertIsNone(shared.save().division)

    def test_inquiry_takes_the_division_of_its_product(self):
        product = Product.objects.create(division=health_division(), slug='one', name='One')
        about_product = Inquiry.objects.create(subject='s', related_product=product)
        self.assertEqual(about_product.division, health_division())
        self.assertIsNone(Inquiry.objects.create(subject='general').division)
        about_product.division = None
        about_product.save()
        self.assertIsNone(about_product.division)


class AdminTests(CacheCleanTestCase):
    def setUp(self):
        super().setUp()
        from accounts.models import User

        self.client.force_login(User.objects.create_superuser('root@example.org', 'StrongPass!2026x', full_name='Root'))

    def form_data(self, **changes):
        return {
            'name': 'Energy', 'nav_label': 'Energy', 'slug': 'energy', 'status': 'live', 'order': 40, 'motif': 'plain',
            'color_main': '#4B2E83', 'color_tint': '#F3EFFA', 'modules': ['journals', 'news'],
            'home_blocks-TOTAL_FORMS': 0, 'home_blocks-INITIAL_FORMS': 0, **changes,
        }

    def test_the_form_alone_adds_a_division(self):
        add = reverse('admin:divisions_division_add')
        self.assertContains(self.client.get(add), 'Switched-on modules')
        self.assertRedirects(self.client.post(add, self.form_data()), reverse('admin:divisions_division_changelist'))
        energy = Division.objects.get(slug='energy')
        self.assertEqual(set(energy.modules.values_list('module', flat=True)), {'journals', 'news'})
        self.assertContains(self.client.get('/energy/'), 'Multition Energy')
        self.assertContains(self.client.get(reverse('admin:divisions_division_changelist')), '#4B2E83')

        change = reverse('admin:divisions_division_change', args=[energy.pk])
        self.assertCountEqual(self.client.get(change).context['adminform'].form.initial['modules'], ['journals', 'news'])
        self.client.post(change, self.form_data(modules=['products']))
        self.assertEqual(set(energy.modules.values_list('module', flat=True)), {'products'})

    def test_the_form_explains_refusals(self):
        add = reverse('admin:divisions_division_add')
        self.assertContains(self.client.post(add, self.form_data(slug='research')), 'already uses the address /research/')
        self.assertContains(self.client.post(add, self.form_data(color_main='#8FBF55')), 'too hard to read')
        self.assertFalse(Division.objects.filter(name='Energy').exists())

    def test_lists_with_a_division_column_open(self):
        for name in (
            'website_product', 'website_newsarticle', 'website_inquiry', 'publishing_journal',
            'internships_internshipprogram', 'research_researchstudy', 'deployments_modelpackage', 'workspace_department',
        ):
            url = reverse(f'admin:{name}_changelist')
            self.assertEqual(self.client.get(url, {'division__id__exact': health_division().pk}).status_code, 200, name)


class FontTests(SimpleTestCase):
    def test_font_files_and_licence_are_served_from_this_site(self):
        for name in ('PTSans-Regular.woff2', 'PTSans-Bold.woff2'):
            with open(finders.find(f'fonts/pt-sans/{name}'), 'rb') as font:
                self.assertEqual(font.read(4), b'wOF2')
        with open(finders.find('fonts/pt-sans/OFL.txt'), encoding='utf-8') as licence:
            self.assertIn('SIL OPEN FONT LICENSE Version 1.1', licence.read())
