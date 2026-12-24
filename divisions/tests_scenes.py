"""The living scenes on the pages of the divisions: a street, a farm, and a safari with a beach."""

import shutil
import subprocess
from pathlib import Path
from unittest import skipUnless

from django.contrib.staticfiles import finders
from django.test import SimpleTestCase

from divisions.models import Division
from divisions.tests import CacheCleanTestCase

KIT = 'divisions/js/scene-kit.js'
SCENES = {
    'route': ('street', 'class="mt-map"', ['divisions/js/street-traffic.js', 'divisions/js/street-view.js']),
    'field': ('farm', 'class="mt-field"', ['divisions/js/farm-view.js']),
    'trail': ('safari', 'class="mt-trail"', ['divisions/js/safari-view.js']),
}


class ScenePageTests(CacheCleanTestCase):
    def test_each_picture_language_has_its_own_scene(self):
        division = Division.objects.create(name='Ferries', nav_label='Ferries', slug='ferries', status='live', color_main='#A8430A', color_tint='#FCF0E8', motif='plain')
        self.assertNotIn('data-scene', self.client.get('/ferries/').content.decode())
        for motif, (name, still, scripts) in SCENES.items():
            with self.subTest(motif):
                division.motif = motif
                division.save()
                page = self.client.get('/ferries/').content.decode()
                self.assertEqual(page.count('data-scene='), 1)
                for part in (f'data-scene="{name}"', 'data-scene-play', 'data-scene-sound', still, *(script.removesuffix('.js') for script in [KIT, *scripts])):
                    self.assertIn(part, page)
                self.assertLess(page.index('scene-kit'), page.index(f'{name}-view'))


@skipUnless(shutil.which('node'), 'needs Node.js')
class MovementTests(SimpleTestCase):
    def run_check(self, name, *scripts):
        check = Path(__file__).parent / 'js_checks' / name
        done = subprocess.run(['node', str(check), *(finders.find(script) for script in scripts)], capture_output=True, text=True, encoding='utf-8', timeout=120)
        self.assertEqual((done.stdout, done.stderr), ('', ''))

    def test_nobody_is_hit_and_traffic_keeps_moving(self):
        self.run_check('street.js', 'divisions/js/street-traffic.js')

    def test_farm_and_safari_keep_moving_and_nobody_is_hit(self):
        self.run_check('scenes.js', KIT, 'divisions/js/farm-view.js', 'divisions/js/safari-view.js')
