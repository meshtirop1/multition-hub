"""The living street on the page of a division with the picture language "Routes and stops"."""

import shutil
import subprocess
from pathlib import Path
from unittest import skipUnless

from django.contrib.staticfiles import finders
from django.test import SimpleTestCase

from divisions.models import Division
from divisions.tests import CacheCleanTestCase

SCRIPTS = ('divisions/js/street-traffic.js', 'divisions/js/street-view.js')


class StreetPageTests(CacheCleanTestCase):
    def test_only_the_page_with_routes_has_the_street(self):
        division = Division.objects.create(name='Ferries', nav_label='Ferries', slug='ferries', status='live', color_main='#A8430A', color_tint='#FCF0E8', motif='route')
        page = self.client.get('/ferries/').content.decode()
        for part in ('data-street-play', 'data-street-sound', 'class="mt-map"', *SCRIPTS):
            self.assertIn(part.removesuffix('.js'), page)
        division.motif = 'plain'
        division.save()
        self.assertNotIn('data-street', self.client.get('/ferries/').content.decode())


@skipUnless(shutil.which('node'), 'needs Node.js')
class TrafficTests(SimpleTestCase):
    def test_nobody_is_hit_and_traffic_keeps_moving(self):
        check = Path(__file__).parent / 'js_checks' / 'street.js'
        done = subprocess.run(['node', str(check), finders.find(SCRIPTS[0])], capture_output=True, text=True, timeout=120)
        self.assertEqual((done.stdout, done.stderr), ('', ''))
