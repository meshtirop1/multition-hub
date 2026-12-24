"""The division columns are added to a database that already has rows, and can be taken away again."""

from datetime import date

from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase

# App, last migration without divisions, models that got the column.
BEFORE = {
    'website': ('0004_site_defaults_multition_com', ['Product', 'NewsArticle', 'Inquiry']),
    'publishing': ('0008_publication_doi_submitted_status', ['Journal']),
    'internships': ('0004_alter_internshipapplication_fee_status', ['InternshipProgram']),
    'research': ('0005_payment_transaction_expired_status', ['ResearchStudy']),
    'deployments': ('0007_webhook_url_https', ['ModelPackage']),
    'workspace': ('0002_budgetcategory_applicant_expenserecord_meeting_and_more', ['Department']),
}
ALL_MODELS = [(app, model) for app, (_, models) in BEFORE.items() for model in models]


class ExistingRowsTests(TransactionTestCase):
    def migrate(self, targets):
        executor = MigrationExecutor(connection)
        executor.migrate(targets)
        targets = [target for target in targets if target[1]]  # A name of None means "remove the app's tables".
        return MigrationExecutor(connection).loader.project_state(targets).apps

    def setUp(self):
        self.latest = MigrationExecutor(connection).loader.graph.leaf_nodes()
        self.addCleanup(self.migrate, self.latest)

    def test_rows_become_health_and_survive_going_back(self):
        accounts = [node for node in self.latest if node[0] == 'accounts']
        before = [(app, name) for app, (name, _) in BEFORE.items()] + accounts + [('divisions', None)]
        old = self.migrate(before)
        self.assertNotIn('divisions_division', connection.introspection.table_names())

        user = old.get_model('accounts', 'User').objects.create(email='pi@example.org', full_name='Investigator')
        rows = {
            'Product': {'slug': 'p', 'name': 'P'},
            'NewsArticle': {'slug': 'n', 'title': 'N', 'published_at': date(2026, 1, 1)},
            'Inquiry': {'subject': 'S'},
            'Journal': {'code': 'J', 'slug': 'j', 'title': 'J'},
            'InternshipProgram': {'code': 'I', 'name': 'I'},
            'ResearchStudy': {'study_id': 'R', 'title': 'R', 'principal_investigator': user},
            'ModelPackage': {'code': 'M', 'slug': 'm', 'name': 'M'},
            'Department': {'code': 'D', 'name': 'D'},
        }
        for app, model in ALL_MODELS:
            old.get_model(app, model).objects.create(**rows[model])

        new = self.migrate(self.latest)
        health = new.get_model('divisions', 'Division').objects.get(slug='health')
        for app, model in ALL_MODELS:
            divisions = set(new.get_model(app, model).objects.values_list('division_id', flat=True))
            self.assertEqual(divisions, {health.pk}, model)

        back = self.migrate(before)
        for app, model in ALL_MODELS:
            self.assertEqual(back.get_model(app, model).objects.count(), 1, model)

    def test_health_is_created_when_it_was_removed(self):
        state = self.migrate([('workspace', '0003_division'), ('divisions', '0002_seed_divisions')])
        state.get_model('divisions', 'Division').objects.all().delete()
        state.get_model('workspace', 'Department').objects.create(code='D', name='D')
        new = self.migrate(self.latest)
        self.assertEqual(new.get_model('workspace', 'Department').objects.get(code='D').division.slug, 'health')

    def test_health_is_created_after_the_later_columns_were_added(self):
        """The same, when the texts of the registry were migrated before the records of an app."""
        state = self.migrate([('workspace', '0003_division'), ('divisions', '0005_home_words')])
        state.get_model('divisions', 'Division').objects.all().delete()
        state.get_model('workspace', 'Department').objects.create(code='D', name='D')
        new = self.migrate([('workspace', '0004_existing_rows_to_health')])
        self.assertEqual(new.get_model('workspace', 'Department').objects.get(code='D').division.slug, 'health')
