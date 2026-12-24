"""
The four "Make it safe" fixes working together.

Each fix has its own tests. These cover what only shows once they are combined: a stored report has no
readings in it and still says it is a demonstration, wherever it is read from later.
"""

from __future__ import annotations

import json
from unittest import mock

from deployments.engine import DEMONSTRATION_PREFIX, ENGINE_THRESHOLD_RULES, ENGINE_TRAINED_MODEL, strip_echoed_inputs
from deployments.models import DeploymentApiKey
from deployments.tasks import execute_inference_job
from deployments.tests_payload_privacy import SUBMISSIONS, PayloadPrivacyTestCase


class CombinedSafetyTests(PayloadPrivacyTestCase):
    def test_webhook_is_labelled_and_carries_no_readings(self):
        self.deployment.webhook_url = 'https://emr.hospital.example/hook/'
        self.deployment.save()
        payload, markers = SUBMISSIONS['ecg_biosignal']
        with mock.patch('deployments.tasks.post_webhook', return_value=200) as post:
            self.assertEqual(self.submit('ecg_biosignal', payload, **{'async': True}).status_code, 201)
        body = post.call_args.args[1].decode()
        self.assertTrue(json.loads(body)['summary'].startswith(DEMONSTRATION_PREFIX))
        for marker in markers:
            self.assertNotIn(marker, body)

    def test_a_report_read_later_is_labelled_and_carries_no_readings(self):
        payload, markers = SUBMISSIONS['glycemic_metabolic']
        job_id = self.submit('glycemic_metabolic', payload).json()['job_id']
        detail = self.api.get(f'/api/v1/deployments/inference/{job_id}/')
        fhir = self.api.get(f'/api/v1/deployments/inference/{job_id}/fhir/')
        self.assertTrue(detail.json()['demonstration'])
        self.assertTrue(detail.json()['clinical_report']['summary'].startswith(DEMONSTRATION_PREFIX))
        self.assertTrue(json.loads(fhir.content)['conclusion'].startswith(DEMONSTRATION_PREFIX))
        for marker in markers:
            self.assertNotIn(marker, detail.content.decode() + fhir.content.decode())

    def test_storage_remembers_what_answered(self):
        """Without this a future trained model's reports would be shown as demonstrations."""
        job = self.new_job()
        execute_inference_job(job, SUBMISSIONS['ecg_biosignal'][0])
        self.assertEqual(job.clinical_report['engine'], ENGINE_THRESHOLD_RULES)

        report, _fhir = strip_echoed_inputs(
            {'primary_classification': 'Normal', 'engine': ENGINE_TRAINED_MODEL}, {}, risk_tier='low', risk_score=0.1
        )
        job.clinical_report = report
        self.assertFalse(job.is_demonstration)
        self.assertFalse(job.labelled_report['summary'].startswith(DEMONSTRATION_PREFIX))

    def test_a_live_key_cannot_submit_and_leaves_nothing_behind(self):
        _key, live_key = DeploymentApiKey.issue_key(deployment=self.deployment, name='Live', environment='live')
        self.api.credentials(HTTP_X_MULTITION_KEY=live_key)
        payload, markers = SUBMISSIONS['ecg_biosignal']
        self.assertEqual(self.submit('ecg_biosignal', payload).status_code, 403)
        self.assertFalse(self.deployment.inference_jobs.exists())
        self.assertNotStored(markers)
