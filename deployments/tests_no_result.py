"""A job that has not completed has no risk tier: no answer, page, webhook or log may call it low risk."""

from __future__ import annotations

import json
from unittest import mock

from django.contrib.admin.sites import site as admin_site
from django.urls import reverse

from accounts.models import AuditEvent
from deployments.models import InferenceJob
from deployments.tasks import dispatch_signed_webhook, run_inference_job_task
from deployments.tests_payload_privacy import PayloadPrivacyTestCase

NO_RESULT = {'risk_tier': None, 'risk_score': None, 'confidence_score': None}
UNFINISHED = {'queued': 'Queued (Async Worker)', 'processing': 'Processing', 'failed': 'Failed'}


class NoResultTests(PayloadPrivacyTestCase):
    def unfinished(self):
        for status, label in UNFINISHED.items():
            job = self.new_job()
            job.status = status
            job.save()
            yield job, label
            job.delete()

    def completed(self):
        return InferenceJob.objects.get(pk=self.submit('ecg_biosignal', {'heart_rate_bpm': 72}).json()['job_id'])

    def risk_in(self, data):
        return {name: data[name] for name in NO_RESULT}

    def url(self, job, end=''):
        return f'/api/v1/deployments/inference/{job.pk}/{end}'

    def test_the_model_gives_the_tier_of_a_completed_job_only(self):
        for job, _label in self.unfinished():
            self.assertFalse(job.has_result)
            self.assertEqual(job.result, NO_RESULT)
            self.assertNotIn('low', str(job))
        job = self.completed()
        self.assertEqual(job.result, {'risk_tier': 'low', 'risk_score': 0.08, 'confidence_score': job.confidence_score})
        self.assertIn('/ low)', str(job))

    def test_the_job_api(self):
        for job, _label in self.unfinished():
            data = self.api.get(self.url(job)).json()
            self.assertEqual((data['status'], self.risk_in(data)), (job.status, NO_RESULT))
            self.assertNotIn('low', json.dumps({**data, 'model_reference': ''}).lower())
        self.assertEqual(self.api.get(self.url(self.completed())).json()['risk_tier'], 'low')

    def test_the_answer_and_the_audit_event_of_a_failed_and_a_queued_run(self):
        reading = {'heart_rate_bpm': 72}
        with mock.patch('deployments.tasks.run_model_analysis', side_effect=ValueError), self.assertLogs('deployments.tasks'):
            failed = self.submit('ecg_biosignal', reading).json()
        with mock.patch('deployments.tasks.run_inference_job_task.delay'):
            queued = self.submit('ecg_biosignal', reading, **{'async': True}).json()
        for status, data in (('failed', failed), ('queued', queued)):
            self.assertEqual((data['status'], self.risk_in(data)), (status, NO_RESULT))
            event = AuditEvent.objects.get(action='clinical_inference_executed', resource_id=data['job_id'])
            self.assertEqual((event.metadata['risk_tier'], event.metadata['status']), (None, status))

    def test_the_webhook_and_the_task_answer(self):
        self.deployment.webhook_url = 'https://hospital.example/hook'
        self.deployment.save()
        for job, _label in self.unfinished():
            with mock.patch('deployments.tasks.post_webhook') as post:
                dispatch_signed_webhook(InferenceJob.objects.get(pk=job.pk))
            self.assertEqual(self.risk_in(json.loads(post.call_args.args[1])), NO_RESULT)
        with mock.patch('deployments.tasks.post_webhook') as post:
            dispatch_signed_webhook(self.completed())
        self.assertEqual(json.loads(post.call_args.args[1])['risk_tier'], 'low')
        job = self.new_job()
        with self.assertLogs('deployments.tasks'), mock.patch('deployments.tasks.enqueue_inference_webhook'):
            answer = run_inference_job_task(str(job.pk), 'not readable')
        self.assertEqual((answer['status'], answer['risk_tier']), ('failed', None))

    def test_there_is_nothing_to_export_or_to_review(self):
        for job, _label in self.unfinished():
            for response in (
                self.api.get(self.url(job, 'fhir/')),
                self.api.post(self.url(job, 'feedback/'), {'disposition': 'agreed'}, format='json'),
            ):
                self.assertEqual((response.status_code, response.json()['status']), (409, job.status))
            job.refresh_from_db()
            self.assertEqual((job.clinician_disposition, job.reviewed_at), ('pending', None))

    def test_pages_show_the_status_instead_of_a_risk(self):
        self.client.force_login(self.admin)
        for job, label in self.unfinished():
            for name, args in (('hub', {}), ('client_detail', {'pk': self.deployment.pk}), ('report_detail', {'pk': job.pk})):
                page = self.client.get(reverse(f'deployments:{name}', kwargs=args))
                self.assertContains(page, f'<span class="badge badge-muted">{label}</span>', html=True)
                self.assertNotRegex(page.content.decode(), r'\bLOW\b')
        job = self.completed()
        for name, args in (('hub', {}), ('client_detail', {'pk': self.deployment.pk}), ('report_detail', {'pk': job.pk})):
            page = self.client.get(reverse(f'deployments:{name}', kwargs=args))
            self.assertContains(page, '<span class="badge badge-success">LOW (0.08)</span>', html=True)

    def test_the_admin(self):
        self.client.force_login(self.admin)
        listing = reverse('admin:deployments_inferencejob_changelist')
        for job, _label in self.unfinished():
            row = admin_site._registry[InferenceJob]
            self.assertEqual((row.risk(job), row.score(job)), (None, None))
            self.assertNotContains(self.client.get(listing, {'risk': 'low'}), job.reference_code)
            address = reverse('admin:deployments_inferencejob_change', args=[job.pk])
            self.assertNotContains(self.client.get(address), 'field-risk_tier')
            self.assertNotContains(self.client.get(address), 'name="status"')
            # Nobody can complete a job by hand, because it would then show the stored "low" as a result.
            self.client.post(address, {'status': 'completed', 'risk_tier': 'low'})
            job.refresh_from_db()
            self.assertFalse(job.has_result)
        job = self.completed()
        self.assertContains(self.client.get(listing, {'risk': 'low'}), job.reference_code)
        self.assertNotContains(self.client.get(listing, {'risk': 'high'}), job.reference_code)
        self.assertContains(self.client.get(reverse('admin:deployments_inferencejob_change', args=[job.pk])), 'field-risk_tier')
        self.assertEqual(self.client.get(reverse('admin:deployments_inferencejob_add')).status_code, 403)
