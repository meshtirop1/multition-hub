"""The form that blocks an address takes addresses only."""

from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse

from multition.testing import make_user
from security_ops.models import IPBlockRule


class BlockFormTests(TestCase):
    def setUp(self):
        self.addCleanup(cache.clear)

    def test_an_address_is_blocked_only_when_it_is_one(self):
        self.client.force_login(make_user(is_superuser=True, is_staff=True))
        page = reverse('security_ops:block_ip')
        for address, hours in (('nobody', '1'), ('', '1'), ('203.0.113.9', 'x'), ('203.0.113.9', '-1'), ('203.0.113.9', '9' * 20)):
            with self.subTest(address=address, hours=hours):
                self.assertEqual(self.client.post(page, {'ip_address': address, 'duration_hours': hours}).status_code, 302)
                self.assertFalse(IPBlockRule.objects.exists())
        self.client.post(page, {'ip_address': '2001:DB8:0::1', 'duration_hours': '2'})
        self.assertEqual(IPBlockRule.objects.get().ip_address, '2001:db8::1')
