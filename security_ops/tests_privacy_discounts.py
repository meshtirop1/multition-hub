"""Discounts in the export and the erasure of personal data."""

from django.test import TestCase

from payments.models import DiscountCode, DiscountRedemption
from security_ops.privacy import collect_personal_data, plan_or_execute_erasure


class DiscountPrivacyTests(TestCase):
    def test_used_discounts_belong_to_the_export_and_the_address_is_erased(self):
        code = DiscountCode.objects.create(code='HALF', percent_off=50)
        used = DiscountRedemption.objects.create(
            code=code, applies_to='x', target_key='fee:1', payer_email='payer@example.org', percent_off=50,
            original_amount=10, discount_amount=5, final_amount=5,
        )
        self.assertIn('payer@example.org', str(collect_personal_data('payer@example.org')['sections']['discounts']))
        plan_or_execute_erasure('payer@example.org', execute=True)
        used.refresh_from_db()
        self.assertTrue(used.payer_email.endswith('@erased.invalid'))
