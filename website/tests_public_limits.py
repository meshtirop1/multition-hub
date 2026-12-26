"""How often one network may send the public forms."""

from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse

from website.models import Inquiry


class PublicFormLimitTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)

    @override_settings(PUBLISHING_RATE_LIMITS_DISABLED=False)
    def test_a_new_visit_does_not_open_the_public_forms_without_limit(self):
        for _ in range(25):
            self.client.cookies.clear()
            self.client.post(reverse('website:partnerships'), {
                'full_name': 'A', 'email': 'a@example.org', 'organization': 'O', 'subject': 'S', 'message': 'M',
                'consent_given': 'on',
            })
        self.assertEqual(Inquiry.objects.count(), 20)
