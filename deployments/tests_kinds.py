"""The kinds of data: which division may have which, and that nothing but medical data reaches the medical engine."""

import json
from unittest import mock

from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.db import transaction
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from accounts.models import AuditEvent
from deployments import kinds, package_rules
from deployments.engine import (
    SUPPORTED_MODALITIES,
    UnsupportedModalityError,
    build_fhir_diagnostic_report,
    run_model_analysis,
)
from deployments.forms import IssueLicenseForm
from deployments.kinds import Kind
from deployments.models import (
    JOB_KINDS,
    ClientDeployment,
    DeploymentApiKey,
    InferenceJob,
    ModelLicenseCertificate,
    ModelPackage,
)
from divisions.models import Division
from multition.testing import health_division, make_user

OTHERS = ('agriculture', 'transport', 'tourism')
MEDICAL = ('ecg_biosignal', 'glycemic_metabolic', 'chest_xray_dicom', 'clinical_lab_panel', 'multimodal_risk')


def division(slug: str) -> Division:
    return Division.objects.get(slug=slug)


def make_package(place, kind, code='PKG-K', **extra) -> ModelPackage:
    return ModelPackage.objects.create(
        division=place, code=code, slug=code.lower(), name=f'Model {code}', description='-', modality=kind, **extra
    )


class KindListTests(SimpleTestCase):
    def test_every_kind_is_in_one_group(self):
        grouped = [kind for group in kinds.GROUPS.values() for kind in group]
        self.assertEqual(sorted(grouped), sorted(Kind.values))

    def test_the_medical_ones_are_those_of_the_engine(self):
        medical = {kind for kind in Kind.values if kinds.is_medical(kind)}
        self.assertEqual(medical, set(MEDICAL))
        self.assertEqual(medical, set(SUPPORTED_MODALITIES))
        self.assertTrue(all(kinds.is_medical(kind) for kind in Kind if kind in MEDICAL))  # Members, not only words.

    def test_what_nobody_knows_counts_as_medical(self):
        for kind in ('', 'dermatology_scan'):
            self.assertTrue(kinds.is_medical(kind))

    def test_jobs_are_about_medical_data(self):
        self.assertEqual({value for value, _ in JOB_KINDS}, {*MEDICAL, 'technical_test'})


class DivisionRuleTests(TestCase):
    def test_every_kind_in_every_division(self):
        for slug in ('health', *OTHERS):
            place = division(slug)
            for number, kind in enumerate(Kind.values):
                fits = kind == 'technical_test' or (kind in MEDICAL) == (slug == 'health')
                with self.subTest(slug, kind=kind):
                    package = ModelPackage(
                        division=place, code=f'{slug}-{number}', slug=f'{slug}-{number}', name='-', description='-',
                        modality=kind,
                    )
                    if fits:
                        package.full_clean()
                        package.save()
                        continue
                    with self.assertRaises(ValidationError) as caught:
                        package.full_clean()
                    self.assertEqual(list(caught.exception.message_dict), ['modality'])
                    with self.assertRaises(ValidationError):
                        package.save()

    def test_a_change_of_division_or_kind_is_checked_again(self):
        farm = make_package(division('agriculture'), Kind.FIELD_PICTURES)
        heart = make_package(health_division(), Kind.ECG_BIOSIGNAL, 'PKG-H')
        for package, name, value in (
            (farm, 'division', health_division()), (farm, 'modality', Kind.ECG_BIOSIGNAL),
            (heart, 'division', division('transport')), (heart, 'modality', Kind.GENERAL_TABLE),
        ):
            with self.subTest(package.code, field=name):
                changed = ModelPackage.objects.get(pk=package.pk)
                setattr(changed, name, value)
                for fields in (None, [name]):
                    with self.assertRaises(ValidationError):
                        changed.save(update_fields=fields)
                with self.assertRaises(ValidationError):
                    changed.clean()
                attname = 'division_id' if name == 'division' else name
                for key, given in ((name, value), (attname, getattr(changed, attname))):
                    with self.assertRaises(ValidationError):
                        ModelPackage.objects.filter(pk=package.pk).update(**{key: given})
                with self.assertRaises(ValidationError), transaction.atomic():
                    ModelPackage.objects.bulk_update([changed], [name])
        # Both at once fit again, and any division may use the kinds of another one.
        farm.division, farm.modality = division('tourism'), Kind.VEHICLE_TRIPS
        farm.save()
        farm.refresh_from_db()
        self.assertEqual((farm.division.slug, farm.modality), ('tourism', 'vehicle_trips'))

    def test_many_at_once_are_checked_too(self):
        farm = division('agriculture')
        wrong = ModelPackage(division=farm, code='B', slug='b', name='-', description='-', modality='ecg_biosignal')
        with self.assertRaises(ValidationError):
            ModelPackage.objects.bulk_create([wrong])
        wrong.modality = 'general_table'
        ModelPackage.objects.bulk_create([wrong])
        with self.assertRaises(ValidationError):
            ModelPackage.objects.filter(code='B').update(regulatory_stage='clinical_assistive')

    def test_a_used_package_does_not_cross_the_medical_line(self):
        client = ClientDeployment.objects.create(client_code='C', organization_name='C')
        used = make_package(health_division(), Kind.ECG_BIOSIGNAL)
        InferenceJob.objects.create(deployment=client, package=used, modality=used.modality)
        licensed = make_package(health_division(), Kind.ECG_BIOSIGNAL, 'PKG-L')
        ModelLicenseCertificate.objects.create(deployment=client, package=licensed, license_type='pilot_trial')
        for package in (used, licensed):
            package.division, package.modality = division('agriculture'), Kind.GENERAL_TABLE
            with self.subTest(package.code), self.assertRaisesMessage(ValidationError, package_rules.USED_STAYS):
                package.save()

    def test_the_clinical_stage_is_for_medical_models(self):
        package = make_package(division('agriculture'), Kind.SENSOR_WEATHER)
        package.regulatory_stage = 'clinical_assistive'
        with self.assertRaisesMessage(ValidationError, package_rules.ONLY_MEDICAL_STAGE):
            package.save()

    def test_regulated_is_not_switched_under_a_package(self):
        make_package(health_division(), Kind.ECG_BIOSIGNAL)
        make_package(division('agriculture'), Kind.FIELD_PICTURES, 'PKG-A')
        for slug in ('health', 'agriculture'):
            place = division(slug)
            place.is_regulated = not place.is_regulated
            with self.subTest(slug):
                with self.assertRaises(ValidationError) as caught:
                    place.full_clean()
                self.assertIn('is_regulated', caught.exception.message_dict)
                with self.assertRaises(ValidationError):
                    place.save()
        empty = division('transport')
        empty.is_regulated = True
        empty.save()
        make_package(empty, Kind.ECG_BIOSIGNAL, 'PKG-T')


class AdminTests(TestCase):
    def setUp(self):
        self.boss = make_user(is_superuser=True, is_staff=True)
        self.client.force_login(self.boss)
        self.package = make_package(division('agriculture'), Kind.FIELD_PICTURES)
        self.address = reverse('admin:deployments_modelpackage_change', args=[self.package.pk])

    def post(self, address=None, **changes):
        form = self.client.get(self.address).context['adminform'].form
        data = {name: value for name, value in form.initial.items() if name in form.fields and value is not None}
        data |= {'supported_runtimes': '[]', 'supported_standards': '[]'}
        return self.client.post(address or self.address, {**data, **changes})

    def test_the_form_sorts_the_kinds_and_refuses_the_wrong_one(self):
        page = self.client.get(self.address)
        self.assertContains(page, '<optgroup label="Agriculture">')
        self.assertContains(page, 'Kind of data')
        for change in ({'modality': 'ecg_biosignal'}, {'division': health_division().pk}):
            with self.subTest(change):
                response = self.post(**change)
                self.assertIn('modality', response.context['adminform'].form.errors)
        self.package.refresh_from_db()
        self.assertEqual((self.package.modality, self.package.division.slug), ('field_pictures', 'agriculture'))

    def test_a_new_one_and_a_change_that_is_written_down(self):
        new = self.post(
            reverse('admin:deployments_modelpackage_add'), code='PKG-N', slug='pkg-n', modality='sensor_weather'
        )
        self.assertEqual(new.status_code, 302)
        self.assertEqual(self.post(modality='sensor_weather', monthly_rent_usd=1).status_code, 302)
        event = AuditEvent.objects.get(action='deployments.package_changed')
        self.assertEqual((event.actor, event.metadata['fields']), (self.boss, ['modality']))

    def test_the_form_of_a_division(self):
        make_package(health_division(), Kind.ECG_BIOSIGNAL, 'PKG-H')
        address = reverse('admin:divisions_division_change', args=[health_division().pk])
        page = self.client.get(address)
        self.assertContains(page, 'a clinical signer signs each')
        form = page.context['adminform'].form
        data = {name: value for name, value in form.initial.items() if value is not None and name != 'is_regulated'}
        for formset in page.context['inline_admin_formsets']:
            data |= {f'{formset.formset.prefix}-TOTAL_FORMS': 0, f'{formset.formset.prefix}-INITIAL_FORMS': 0}
        response = self.client.post(address, data)
        self.assertIn('is_regulated', response.context['adminform'].form.errors)
        self.assertTrue(health_division().is_regulated)


@override_settings(CLINICAL_ANALYSIS_ENABLED=True)
class NothingMedicalTests(TestCase):
    """No analysis, no FHIR report, no sandbox and no edge licence for a kind that is not medical."""

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.farm = make_package(division('agriculture'), Kind.SENSOR_WEATHER, 'PKG-FARM')
        self.heart = make_package(health_division(), Kind.ECG_BIOSIGNAL, 'PKG-HEART')
        self.deployment = ClientDeployment.objects.create(client_code='CLI-FARM', organization_name='Farm')
        self.deployment.licensed_packages.set([self.farm, self.heart])
        self.keys = [
            DeploymentApiKey.issue_key(deployment=self.deployment, name=name, environment=name)[1]
            for name in ('test', 'live')
        ]
        self.boss = make_user(is_superuser=True, is_staff=True)

    def test_the_engine_refuses_them(self):
        for kind in kinds.NOT_MEDICAL:
            with self.subTest(kind):
                with self.assertRaises(UnsupportedModalityError):
                    run_model_analysis(kind, {'heart_rate_bpm': 72}, '-')
                with self.assertRaises(UnsupportedModalityError):
                    build_fhir_diagnostic_report(
                        reference_code='-', external_study_ref='', package_name='-', model_ref='-', modality=kind,
                        risk_score=0, risk_tier='low', confidence_score=0, clinical_report={},
                    )

    def test_the_api_refuses_them_and_says_so_in_fitting_words(self):
        for key in self.keys:
            for extra in ({}, {'modality': 'ecg_biosignal'}):
                with self.subTest(key=key[:9], **extra):
                    response = self.client.post(
                        '/api/v1/deployments/inference/',
                        {'package_code': 'PKG-FARM', 'payload': {'heart_rate_bpm': 72}, **extra},
                        content_type='application/json', headers={'X-Multition-Key': key},
                    )
                    self.assertEqual(response.status_code, 400)
                    self.assertIn('does not work on medical data', response.json()['detail'])
        self.assertFalse(InferenceJob.objects.exists())

    def test_the_list_of_models_says_which_are_medical(self):
        response = self.client.get('/api/v1/deployments/models/', headers={'X-Multition-Key': self.keys[0]})
        found = {row['code']: (row['modality'], row['is_medical']) for row in response.json()['licensed_models']}
        self.assertEqual(found, {'PKG-FARM': ('sensor_weather', False), 'PKG-HEART': ('ecg_biosignal', True)})

    def test_the_sandbox(self):
        self.client.force_login(self.boss)
        page = self.client.get(reverse('deployments:sandbox'))
        self.assertEqual(list(page.context['packages']), [self.heart])
        response = self.client.post(reverse('deployments:sandbox'), {
            'package_id': self.farm.pk, 'client_id': self.deployment.pk, 'payload_json': json.dumps({'heart_rate_bpm': 72}),
        })
        self.assertEqual(response.status_code, 400)
        self.assertFalse(InferenceJob.objects.exists())

    def test_no_edge_licence(self):
        """The edge program would take the kind of data from the request, and answer with medical rules."""
        self.client.force_login(self.boss)
        self.assertEqual(list(IssueLicenseForm().fields['package'].queryset), [self.heart])
        address = reverse('deployments:client_detail', args=[self.deployment.pk])
        self.assertEqual(list(self.client.get(address).context['license_form'].fields['package'].queryset), [self.heart])
        self.client.post(address, {
            'action': 'issue_license', 'package': self.farm.pk, 'license_type': 'pilot_trial', 'max_seats_or_devices': 1,
            'offline_grace_days': 30, 'valid_days': 30,
        })
        licence = ModelLicenseCertificate(
            deployment=self.deployment, package=self.farm, license_type='pilot_trial', expires_at=timezone.now()
        )
        with self.assertRaisesMessage(ValidationError, package_rules.NO_EDGE_LICENCE):
            licence.sign_and_save()
        with self.assertRaises(ValidationError) as caught:
            licence.clean()
        self.assertEqual(list(caught.exception.message_dict), ['package'])
        self.assertFalse(ModelLicenseCertificate.objects.exists())

    def test_the_pages_of_the_client(self):
        self.client.force_login(self.boss)
        page = self.client.get(reverse('partner_portal:integrations'))
        self.assertContains(page, 'In preparation. It gives no answers yet.', count=1)
        self.assertContains(page, 'must not guide patient care', count=1)

    def test_the_hub_names_the_division(self):
        self.client.force_login(self.boss)
        page = self.client.get(reverse('deployments:hub'))
        self.assertContains(page, 'Agriculture &middot; Tables of sensor and weather readings')
        self.assertContains(page, 'It gives no answers yet.')


class PublicPageTests(TestCase):
    def test_a_farm_model_has_no_clinical_words(self):
        cache.clear()
        self.addCleanup(cache.clear)
        farm = division('agriculture')
        Division.objects.filter(pk=farm.pk).update(status='live')
        make_package(farm, Kind.FIELD_PICTURES)
        page = self.client.get('/agriculture/ai-models/')
        self.assertContains(page, 'Pictures of crops, animals or land')
        self.assertContains(page, 'Nothing yet')
        words = page.content.decode().lower()
        table = words[words.index('<main'):words.index('</main')]
        for word in ('patient', 'clinical', 'diagnosis', 'demonstration', 'threshold'):
            self.assertNotIn(word, table)

    def test_a_running_model_needs_no_notice(self):
        cache.clear()
        self.addCleanup(cache.clear)
        farm = division('agriculture')
        Division.objects.filter(pk=farm.pk).update(status='live')
        make_package(farm, Kind.FIELD_PICTURES)
        with mock.patch('deployments.division_views.has_trained_runtime', return_value=True):
            self.assertNotContains(self.client.get('/agriculture/ai-models/'), 'in preparation')
