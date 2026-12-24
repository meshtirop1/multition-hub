from django.core.management import call_command
from django.test import TestCase
from rest_framework.test import APIClient

from accounts.models import Role, User, UserRoleAssignment


class VersionedApiTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command('seed_multition')
        cls.admin_user = User.objects.create_superuser(
            email='apiadmin@multitionhealth.com',
            password='StrongPassword2026!',
            full_name='API Admin',
        )
        cls.intern_user = User.objects.create_user(
            email='apiintern@multitionhealth.com',
            password='StrongPassword2026!',
            full_name='API Intern',
        )
        UserRoleAssignment.objects.create(
            user=cls.intern_user,
            role=Role.objects.get(slug='employee-intern'),
        )

    def setUp(self):
        self.api = APIClient()

    def test_health_and_public_product_endpoints(self):
        health = self.api.get('/api/v1/health/')
        self.assertEqual(health.status_code, 200)
        self.assertEqual(health.json()['status'], 'ok')

        products = self.api.get('/api/v1/public/products/')
        self.assertEqual(products.status_code, 200)
        self.assertEqual(products.json()['count'], 4)

    def test_public_inquiry_api_enforces_consent(self):
        bad = self.api.post(
            '/api/v1/public/inquiries/',
            {
                'inquiry_type': 'partnership',
                'full_name': 'Partner User',
                'email': 'partner@uni.edu',
                'subject': 'Collaboration',
                'message': 'Hello',
                'consent_given': False,
            },
            format='json',
        )
        self.assertEqual(bad.status_code, 400)

        good = self.api.post(
            '/api/v1/public/inquiries/',
            {
                'inquiry_type': 'partnership',
                'full_name': 'Partner User',
                'email': 'partner@uni.edu',
                'organization': 'East Africa University',
                'subject': 'Collaboration',
                'message': 'Interested in joint research.',
                'consent_given': True,
            },
            format='json',
        )
        self.assertEqual(good.status_code, 201)

    def test_internal_api_endpoints_enforce_authentication_and_rbac(self):
        # Unauthenticated blocked from internal APIs; docs, schema, and root hidden (404)
        self.assertEqual(self.api.get('/api/v1/workspace/projects/').status_code, 403)
        self.assertEqual(self.api.get('/api/v1/research/studies/').status_code, 403)
        self.assertEqual(self.api.get('/api/v1/audit/events/').status_code, 403)
        self.assertEqual(self.api.get('/api/v1/docs/').status_code, 404)
        self.assertEqual(self.api.get('/api/v1/schema/').status_code, 404)
        self.assertEqual(self.api.get('/api/v1/').status_code, 404)

        # Intern blocked from research, audit, recruitment, finance, docs, and schema APIs
        self.api.force_authenticate(user=self.intern_user)
        self.assertEqual(self.api.get('/api/v1/workspace/projects/').status_code, 200)
        self.assertEqual(self.api.get('/api/v1/workspace/notifications/').status_code, 200)
        self.assertEqual(self.api.get('/api/v1/workspace/meetings/').status_code, 200)
        self.assertEqual(self.api.get('/api/v1/workspace/applicants/').status_code, 403)
        self.assertEqual(self.api.get('/api/v1/workspace/budgets/').status_code, 403)
        self.assertEqual(self.api.get('/api/v1/workspace/expenses/').status_code, 403)
        self.assertEqual(self.api.get('/api/v1/research/studies/').status_code, 403)
        self.assertEqual(self.api.get('/api/v1/audit/events/').status_code, 403)
        self.assertEqual(self.api.get('/api/v1/docs/').status_code, 404)
        self.assertEqual(self.api.get('/api/v1/schema/').status_code, 404)

        # Admin authorized for internal APIs and schema; Swagger UI hidden unless explicitly enabled
        self.api.force_authenticate(user=self.admin_user)
        self.assertEqual(self.api.get('/api/v1/workspace/applicants/').status_code, 200)
        self.assertEqual(self.api.get('/api/v1/workspace/budgets/').status_code, 200)
        self.assertEqual(self.api.get('/api/v1/workspace/expenses/').status_code, 200)
        self.assertEqual(self.api.get('/api/v1/research/studies/').status_code, 200)
        self.assertEqual(self.api.get('/api/v1/audit/events/').status_code, 200)
        self.assertEqual(self.api.get('/api/v1/schema/').status_code, 200)
        self.assertEqual(self.api.get('/api/v1/docs/').status_code, 404)
