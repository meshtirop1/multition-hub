"""Separate portal sign-in, public profile gating, profile pictures and self-service deletion."""

from __future__ import annotations

import io
import json
import shutil
import tempfile

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase, override_settings

from accounts.portals import INTERNSHIPS, PUBLISHING, WORKSPACE, session_cookie_name
from multition.testing import (
    make_application,
    make_internship_setup,
    make_journal,
    make_manuscript,
    make_publication,
    make_user,
)

PASSWORD = 'StrongPass!2026x'


def png_with_exif() -> bytes:
    from PIL import Image

    image = Image.new('RGB', (900, 500), (200, 40, 40))
    exif = Image.Exif()
    exif[0x010F] = 'Camera maker'  # Make
    exif[0x0131] = "Editing software"  # Software
    buffer = io.BytesIO()
    image.save(buffer, format='JPEG', exif=exif)
    return buffer.getvalue()


@override_settings(PUBLISHING_RATE_LIMITS_DISABLED=True)
class PortalSignInTests(TestCase):
    def setUp(self):
        self.client = Client()  # no force_login: real forms only, so each portal sets its own cookie
        self.author = make_user('author@example.org', portal=PUBLISHING)
        self.applicant = make_user('applicant@example.org', portal=INTERNSHIPS)
        self.staff = make_user('staff@example.org', portal=WORKSPACE, is_staff=True)

    def _publishing_login(self, email):
        return self.client.post('/publishing/login/', {'email': email, 'password': PASSWORD})

    def _internships_login(self, email):
        return self.client.post('/internships/login/', {'email': email, 'password': PASSWORD})

    def test_publishing_sign_in_does_not_sign_in_to_internships(self):
        response = self._publishing_login('author@example.org')
        self.assertEqual(response.status_code, 302)
        self.assertIn(session_cookie_name(PUBLISHING), response.cookies)
        self.assertNotIn(session_cookie_name(INTERNSHIPS), response.cookies)
        self.assertNotIn(session_cookie_name(WORKSPACE), response.cookies)
        self.assertEqual(response.cookies[session_cookie_name(PUBLISHING)]['path'], '/publishing/')

        self.assertEqual(self.client.get('/publishing/portal/author/').status_code, 200)
        internships = self.client.get('/internships/portal/applicant/')
        self.assertEqual(internships.status_code, 302)
        self.assertIn('/internships/login/', internships['Location'])

    def test_internship_account_cannot_sign_in_to_publishing(self):
        response = self._publishing_login('applicant@example.org')
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'registered with the Multition Internship portal')
        self.assertNotIn(session_cookie_name(PUBLISHING), response.cookies)

    def test_publishing_account_cannot_sign_in_to_internships_or_workspace(self):
        response = self._internships_login('author@example.org')
        self.assertContains(response, 'registered with the Multition Publishing portal')
        response = self.client.post('/workspace/login/', {'email': 'author@example.org', 'password': PASSWORD})
        self.assertContains(response, 'Sign in on that portal instead')

    def test_staff_sign_in_to_each_portal_separately(self):
        self.assertEqual(self._publishing_login('staff@example.org').status_code, 302)
        self.assertEqual(self._internships_login('staff@example.org').status_code, 302)
        # Signing out of publishing leaves the internship session alone.
        self.client.post('/publishing/logout/')
        self.assertEqual(self.client.get('/publishing/portal/author/').status_code, 302)
        self.assertEqual(self.client.get('/internships/portal/profile/').status_code, 200)

    def test_a_copied_session_does_not_open_another_portal(self):
        boss = make_user('boss@example.org', portal=WORKSPACE, is_staff=True, is_superuser=True)
        for user in (self.staff, boss):
            for portal, page in ((INTERNSHIPS, '/internships/portal/profile/'), (WORKSPACE, '/workspace/')):
                with self.subTest(user=user.email, portal=portal):
                    self.client = Client()
                    self.assertEqual(self._publishing_login(user.email).status_code, 302)
                    self.assertEqual(self.client.get('/publishing/portal/author/').status_code, 200)
                    stolen = Client()
                    stolen.cookies[session_cookie_name(portal)] = self.client.cookies[session_cookie_name(PUBLISHING)].value
                    self.assertIn('login', stolen.get(page).get('Location', ''))
                    # The session that was copied is over, also where it began.
                    self.assertIn('login', self.client.get('/publishing/portal/author/').get('Location', ''))

    def test_registering_with_an_email_from_the_other_portal_is_refused(self):
        response = self.client.post(
            '/internships/register/',
            {'full_name': 'X', 'email': 'author@example.org', 'password1': 'An0ther-Pass!x', 'password2': 'An0ther-Pass!x'},
        )
        self.assertContains(response, 'already registered with the Publishing portal')

    def test_new_registrations_belong_to_their_portal(self):
        self.client.post(
            '/publishing/register/',
            {
                'full_name': 'New Author',
                'email': 'new.author@example.org',
                'password1': 'An0ther-Pass!x',
                'password2': 'An0ther-Pass!x',
                'affiliation': 'Uni',
                'city': 'Nairobi',
                'country': 'Kenya',
            },
        )
        from accounts.models import User

        self.assertEqual(User.objects.get(email='new.author@example.org').portal, PUBLISHING)


class AuthorPublicPageTests(TestCase):
    def setUp(self):
        from publishing.models import AuthorProfile

        self.author = make_user('ada@example.org', portal=PUBLISHING, full_name='Ada Author')
        AuthorProfile.objects.create(user=self.author, affiliation='Test University', orcid='0000-0002-1825-0097')
        self.journal = make_journal()

    def _public_slugs(self):
        from publishing.profiles import ensure_public_slug, public_author_profiles

        return [ensure_public_slug(p) for p in public_author_profiles()]

    def test_no_public_page_until_an_article_is_published(self):
        from publishing.models import Manuscript

        make_manuscript(self.journal, self.author, status=Manuscript.Status.ACCEPTED)
        self.assertEqual(self._public_slugs(), [])
        sitemap = self.client.get('/sitemap.xml').content.decode()
        self.assertNotIn('/publishing/authors/', sitemap)

    def test_published_author_gets_an_indexable_page(self):
        manuscript = make_manuscript(self.journal, self.author, title='Glucose Forecasting in Clinics')
        publication = make_publication(manuscript)
        slug = self._public_slugs()[0]
        response = self.client.get(f'/publishing/authors/{slug}/')
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Glucose Forecasting in Clinics')
        self.assertContains(response, '"@type":"ProfilePage"')
        self.assertNotContains(response, 'noindex')
        self.assertIn(f'/publishing/authors/{slug}/', self.client.get('/sitemap.xml').content.decode())
        # The article page links the author's name to the public page.
        self.assertContains(self.client.get(publication.get_absolute_url()), f'/publishing/authors/{slug}/')

    def test_author_can_switch_the_public_page_off(self):
        make_publication(make_manuscript(self.journal, self.author))
        slug = self._public_slugs()[0]
        self.author.publishing_profile.public_profile_enabled = False
        self.author.publishing_profile.save()
        self.assertEqual(self.client.get(f'/publishing/authors/{slug}/').status_code, 404)


class ArticleMetadataTests(TestCase):
    def test_article_page_carries_scholarly_metadata(self):
        author = make_user(portal=PUBLISHING)
        publication = make_publication(make_manuscript(make_journal(), author, keywords='diabetes, CGM'))
        publication.source_representation_json = {'references': ['Smith J. A study. J Test. 2020;1:1-2.']}
        publication.save()
        html = self.client.get(publication.get_absolute_url()).content.decode()
        self.assertIn('<meta name="citation_reference" content="Smith J. A study. J Test. 2020;1:1-2.">', html)
        self.assertIn('name="citation_language" content="en"', html)
        self.assertIn('name="DC.title"', html)
        self.assertIn('property="article:tag" content="diabetes"', html)
        scripts = [chunk.split('</script>')[0] for chunk in html.split('<script type="application/ld+json">')[1:]]
        data = next(d for d in map(json.loads, scripts) if d.get('@type') == 'ScholarlyArticle')
        self.assertEqual(data['isPartOf']['isPartOf']['isPartOf']['@type'], 'Periodical')
        self.assertEqual(data['license'], 'https://creativecommons.org/licenses/by/4.0/')
        self.assertEqual(data['citation'][0]['name'], 'Smith J. A study. J Test. 2020;1:1-2.')

    def test_issue_pages_are_in_the_sitemap(self):
        publication = make_publication(make_manuscript(make_journal(), make_user(portal=PUBLISHING)), volume='3', issue='2')
        sitemap = self.client.get('/sitemap.xml').content.decode()
        self.assertIn(f'/publishing/journals/{publication.journal.slug}/volume/3/issue/2/', sitemap)


class InternPublicPageTests(TestCase):
    def setUp(self):
        from internships.models import InternshipProfile

        self.dept, self.program, self.opp = make_internship_setup()
        self.person = make_user('intern@example.org', portal=INTERNSHIPS, full_name='Wanjiru Kamau')
        InternshipProfile.objects.create(user=self.person, institution='JKUAT', skills_csv='Python, SQL', phone='0700000000')

    def _slugs(self):
        from internships.profiles import ensure_public_slug, public_intern_profiles

        return [ensure_public_slug(p) for p in public_intern_profiles()]

    def test_applicant_has_no_public_page(self):
        make_application(self.opp, self.person)
        self.assertEqual(self._slugs(), [])
        self.assertNotIn('/internships/interns/', self.client.get('/sitemap.xml').content.decode())

    def test_accepted_intern_page_is_public_without_private_details(self):
        from internships.models import InternshipEnrollment

        InternshipEnrollment.objects.create(intern=self.person, title='Data intern', department=self.dept, opportunity=self.opp)
        slug = self._slugs()[0]
        response = self.client.get(f'/internships/interns/{slug}/')
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Wanjiru Kamau')
        self.assertContains(response, 'Python')
        self.assertNotContains(response, '0700000000')
        self.assertIn(f'/internships/interns/{slug}/', self.client.get('/sitemap.xml').content.decode())

    def test_terminated_intern_page_is_withdrawn(self):
        from internships.models import InternshipEnrollment

        InternshipEnrollment.objects.create(
            intern=self.person, title='Data intern', department=self.dept, status=InternshipEnrollment.Status.TERMINATED
        )
        self.assertEqual(self._slugs(), [])

    def test_draft_opportunity_is_not_public(self):
        from internships.models import InternshipOpportunity

        self.opp.status = InternshipOpportunity.Status.DRAFT
        self.opp.save()
        self.assertEqual(self.client.get(f'/internships/opportunities/{self.opp.slug}/').status_code, 404)


class ProfilePhotoTests(TestCase):
    def setUp(self):
        self.media = tempfile.mkdtemp()
        self.override = override_settings(MEDIA_ROOT=self.media)
        self.override.enable()
        self.author = make_user('photo@example.org', portal=PUBLISHING)
        self.client.force_login(self.author)

    def tearDown(self):
        self.override.disable()
        shutil.rmtree(self.media, ignore_errors=True)

    def test_upload_is_cropped_re_encoded_and_stripped_of_metadata(self):
        from PIL import Image

        upload = SimpleUploadedFile('me.jpg', png_with_exif(), content_type='image/jpeg')
        response = self.client.post('/publishing/portal/author/profile/photo/', {'photo': upload})
        self.assertEqual(response.status_code, 302)
        self.author.refresh_from_db()
        with self.author.profile_photo.open('rb') as handle:
            image = Image.open(handle)
            self.assertEqual(image.format, 'JPEG')
            self.assertEqual(image.size, (600, 600))
            self.assertFalse(image.getexif())
        own = self.client.get('/publishing/portal/author/profile/photo.jpg')
        self.assertEqual(own.status_code, 200)
        self.assertIn('noindex', own['X-Robots-Tag'])

    def test_non_image_is_rejected(self):
        upload = SimpleUploadedFile('me.jpg', b'%PDF-1.4 not an image', content_type='image/jpeg')
        self.client.post('/publishing/portal/author/profile/photo/', {'photo': upload})
        self.author.refresh_from_db()
        self.assertFalse(self.author.profile_photo)

    def test_unpublished_author_photo_is_not_public(self):
        from publishing.models import AuthorProfile

        profile = AuthorProfile.objects.create(user=self.author, public_slug='photo-author')
        self.client.post('/publishing/portal/author/profile/photo/', {'photo': SimpleUploadedFile('a.jpg', png_with_exif())})
        self.client.logout()
        self.assertEqual(self.client.get(f'/publishing/authors/{profile.public_slug}/photo.jpg').status_code, 404)


class SelfDeleteTests(TestCase):
    def setUp(self):
        from internships.models import InternshipProfile

        self.person = make_user('leaver@example.org', portal=INTERNSHIPS, full_name='Leaving Person')
        InternshipProfile.objects.create(user=self.person, phone='0711111111', bio='Hello')
        self.client.force_login(self.person)

    def test_wrong_password_or_missing_word_keeps_the_account(self):
        self.client.post('/internships/portal/account/delete/', {'password': 'wrong', 'confirm': 'DELETE'})
        self.client.post('/internships/portal/account/delete/', {'password': PASSWORD, 'confirm': 'delete'})
        self.person.refresh_from_db()
        self.assertTrue(self.person.is_active)
        self.assertEqual(self.person.email, 'leaver@example.org')

    def test_confirmed_deletion_erases_and_signs_out(self):
        from django.core import mail

        from security_ops.models import DataSubjectRequest

        response = self.client.post('/internships/portal/account/delete/', {'password': PASSWORD, 'confirm': 'DELETE'})
        self.assertRedirects(response, '/internships/', fetch_redirect_response=False)
        self.person.refresh_from_db()
        self.assertFalse(self.person.is_active)
        self.assertTrue(self.person.email.endswith('@erased.invalid'))
        self.assertEqual(self.person.internship_profile.phone, '')
        dsr = DataSubjectRequest.objects.get(subject_email='leaver@example.org')
        self.assertEqual(dsr.status, DataSubjectRequest.Status.COMPLETED)
        self.assertEqual(mail.outbox[-1].to, ['leaver@example.org'])
        self.assertEqual(self.client.get('/internships/portal/profile/').status_code, 302)

    def test_an_unconfirmed_address_opens_and_deletes_nothing_of_its_owner(self):
        from security_ops.models import DataSubjectRequest
        from website.models import Inquiry

        inquiry = Inquiry.objects.create(full_name='The Owner', email=self.person.email, subject='Hello', message='Private')
        type(self.person).objects.filter(pk=self.person.pk).update(email_verified_at=None)
        page = self.client.get('/internships/portal/account/delete/')
        self.assertNotContains(page, 'Website inquiries')
        self.assertContains(page, 'only this account')
        self.client.post('/internships/portal/account/delete/', {'password': PASSWORD, 'confirm': 'DELETE'})
        self.person.refresh_from_db()
        self.assertFalse(self.person.is_active)
        self.assertEqual(self.person.internship_profile.phone, '')
        inquiry.refresh_from_db()
        self.assertEqual(inquiry.message, 'Private')
        self.assertIn('never confirmed', DataSubjectRequest.objects.get(subject_email='leaver@example.org').notes)

    def test_a_confirmed_address_names_the_records_under_it(self):
        from website.models import Inquiry

        Inquiry.objects.create(full_name='Leaving Person', email=self.person.email, subject='Hello', message='Private')
        self.assertContains(self.client.get('/internships/portal/account/delete/'), 'Website inquiries')
        self.client.post('/internships/portal/account/delete/', {'password': PASSWORD, 'confirm': 'DELETE'})
        self.assertFalse(Inquiry.objects.exists())

    def test_staff_cannot_self_delete(self):
        staff = make_user('boss@example.org', is_staff=True)
        self.client.force_login(staff)
        response = self.client.post('/publishing/portal/account/delete/', {'password': PASSWORD, 'confirm': 'DELETE'})
        self.assertContains(response, 'cannot be deleted here')
        staff.refresh_from_db()
        self.assertTrue(staff.is_active)
