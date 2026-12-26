"""What a device report may change."""

from __future__ import annotations

from django.core.cache import cache
from django.test import TestCase
from rest_framework.test import APIClient

from deployments.models import ClientDeployment, DeploymentApiKey, RegisteredEdgeDevice

URL = '/api/v1/deployments/devices/heartbeat/'


class DeviceReportTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.deployment = ClientDeployment.objects.create(client_code='CLI-BEAT-1', organization_name='Beat Clinic')
        _, self.key = DeploymentApiKey.issue_key(deployment=self.deployment, name='Fleet')
        self.device = RegisteredEdgeDevice.objects.create(
            deployment=self.deployment,
            device_id='DEV-BEAT-1',
            device_name='Unit',
            hardware_fingerprint='HW-1',
            status=RegisteredEdgeDevice.Status.ACTIVE,
        )

    def _report(self, count='0'):
        data = (
            '{"device_id": "DEV-BEAT-1", "hardware_fingerprint": "HW-1", '
            f'"offline_inferences_since_last_sync": {count}}}'
        )
        return APIClient(raise_request_exception=False).post(
            URL, data, content_type='application/json', HTTP_X_MULTITION_KEY=self.key
        )

    def test_a_retired_device_cannot_bring_itself_back(self):
        RegisteredEdgeDevice.objects.update(status=RegisteredEdgeDevice.Status.DECOMMISSIONED)
        self.assertEqual(self._report().status_code, 403)
        self.device.refresh_from_db()
        self.assertEqual(self.device.status, RegisteredEdgeDevice.Status.DECOMMISSIONED)

    def test_counts_are_added_and_impossible_ones_refused(self):
        self.assertEqual(self._report('35').status_code, 200)
        self.assertEqual(self._report('5').json()['cumulative_local_inferences'], 40)
        self.assertEqual(self._report('99999999999999999999').status_code, 400)
        for text in ('Infinity', '1e999', '"abc"', '-5'):
            with self.subTest(text=text):
                self.assertLess(self._report(text).status_code, 500)
        self.device.refresh_from_db()
        self.assertEqual(self.device.local_inference_count, 40)

    def test_a_total_that_the_column_cannot_hold_is_refused(self):
        RegisteredEdgeDevice.objects.update(local_inference_count=2_147_483_640)
        self.assertEqual(self._report('100').status_code, 400)
        self.device.refresh_from_db()
        self.assertEqual(self.device.local_inference_count, 2_147_483_640)
