"""Who gets into which conversation, through every address, and what each of them learns there."""

import uuid

from django.apps import apps
from django.contrib import admin
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import get_resolver, reverse
from django.utils import timezone

from accounts.access import can
from accounts.audit import events_visible_to, log_audit_event
from accounts.models import PARTNER_ROLE, AuditEvent, Role, User, UserRoleAssignment
from accounts.portals import INTERNSHIPS, PORTAL_LOGIN_URLS, PUBLISHING
from chat import urls
from chat.channels import ONLY_READS
from chat.conversations import conversations_of, unread_total
from chat.models import Conversation, Message, ReadMark
from chat.testing import AUTHOR_NAMES, JSON, ChatSetUp
from internships.models import InternshipEnrollment
from multition.testing import grant, make_user
from multition.tests_portal_look import Fields
from publishing.access_rules import (
    ADMINISTRATOR,
    EDITOR_IN_CHIEF,
    HANDLE_PAPER,
    PRODUCTION_EDITOR,
    REVIEWER,
)
from publishing.chat_rules import conversations
from publishing.models import Journal, Manuscript, ManuscriptAuthor, PeerReview


class AddressTests(ChatSetUp):
    def setUp(self):
        for record, person in ((self.review, self.reviewer), (self.enrollment, self.intern)):
            self.assertEqual(self.write(person, record, 'words-of-the-conversation').status_code, 200)

    def everything(self, browser, record, headers=None):
        """The answer of every address that names a conversation."""
        yield 'open', browser.get(self.address(record), headers=headers)
        yield 'older', browser.get(self.address(record), {'before': 5}, headers=headers)
        yield 'news', browser.get(self.address(record, 'news'), {'after': 0}, headers=headers)
        yield 'send', browser.post(self.address(record), {'body': 'x', 'client_key': '0' * 32}, headers=headers)
        yield 'take back', browser.post(self.address(record, 'take_back', 1), headers=headers)

    def assertShut(self, person, record, portal=None):
        for headers in ({}, JSON):
            for name, response in self.everything(self.as_person(person, portal), record, headers):
                with self.subTest(person=str(person), address=name, headers=headers):
                    self.assertEqual(response.status_code, 404)
                    self.assertNotIn(b'words-of-the-conversation', response.content)
        self.assertEqual(Message.objects.count(), 2)
        self.assertFalse(Message.objects.filter(removed_at__isnull=False).exists())

    def assertOpen(self, person, record):
        response = self.as_person(person).get(self.address(record))
        self.assertContains(response, 'words-of-the-conversation')
        self.assertContains(self.news(person, record), 'words-of-the-conversation')

    def test_every_address_is_covered_here(self):
        self.assertEqual({pattern.name for pattern in urls.urlpatterns}, {'conversations', 'conversation', 'news', 'take_back'})

    def test_the_right_people_get_in(self):
        for person in (self.reviewer, self.editor, self.colleague):
            self.assertOpen(person, self.review)
        for person in (self.intern, self.supervisor, self.mentor):
            self.assertOpen(person, self.enrollment)

    def test_nobody_else_opens_the_conversation_of_a_review(self):
        partner = make_user('partner@example.org')
        partner_role = make_user('production@example.org')
        grant(partner_role, PRODUCTION_EDITOR, self.journal)
        finance = make_user('money@example.org')
        grant(finance, ADMINISTRATOR, self.journal)
        pool = make_user('pool@example.org')
        grant(pool, REVIEWER, self.journal)
        for person in (
            self.second_reviewer, self.author, self.co_author, self.far_editor, partner, partner_role, finance, pool,
            self.supervisor, make_user(is_staff=True),
        ):
            self.assertShut(person, self.review)

    def test_nobody_else_opens_the_conversation_of_an_intern(self):
        for person in (
            self.other_intern, self.other_enrollment.supervisor, self.reviewer, self.editor, self.author,
            make_user('applicant@example.org', portal=INTERNSHIPS),
        ):
            self.assertShut(person, self.enrollment)

    def test_a_partner_account_gets_nothing(self):
        partner = make_user('clinic@example.org')
        role, _ = Role.objects.get_or_create(slug=PARTNER_ROLE, defaults={'name': 'Partner', 'can_access_partner_portal': True})
        UserRoleAssignment.objects.create(user=partner, role=role)
        self.assertTrue(User.objects.get(pk=partner.pk).is_partner_only)
        for record in (self.review, self.enrollment):
            self.assertShut(partner, record)
        for portal in (PUBLISHING, INTERNSHIPS):
            self.assertNotContains(self.as_person(partner).get(reverse(f'{portal}_chat:conversations')), 'chat-list')

    def test_visitors_are_asked_to_sign_in_to_the_right_portal(self):
        for record, portal in ((self.review, PUBLISHING), (self.enrollment, INTERNSHIPS)):
            for name, response in self.everything(self.as_person(None), record):
                self.assertTrue(response.url.startswith(PORTAL_LOGIN_URLS[portal]), name)
            for name, response in self.everything(self.as_person(None), record, JSON):
                self.assertEqual((name, response.status_code), (name, 401))
            self.assertEqual(self.as_person(None).get(reverse(f'{portal}_chat:conversations')).status_code, 302)

    def test_the_session_of_the_other_portal_opens_nothing(self):
        for record, person, other in ((self.review, self.reviewer, INTERNSHIPS), (self.enrollment, self.supervisor, PUBLISHING)):
            for wrong in (other, 'workspace'):
                for name, response in self.everything(self.as_person(person, wrong), record):
                    self.assertEqual((name, response.status_code), (name, 302))

    def test_an_address_never_finds_a_conversation_of_the_other_portal(self):
        """Also for somebody who may open both, with a session in both."""
        both = make_user(is_superuser=True, is_staff=True)
        for portal, record in ((INTERNSHIPS, self.review), (PUBLISHING, self.enrollment)):
            address = reverse(f'{portal}_chat:conversation', args=[record.pk])
            self.assertEqual(self.as_person(both).get(address).status_code, 404)

    def test_there_is_no_other_address(self):
        found = [str(pattern.pattern) for pattern in get_resolver().url_patterns if getattr(pattern, 'app_name', '') == 'chat']
        self.assertEqual(found, ['publishing/portal/messages/', 'internships/portal/messages/'])

    def test_the_admin_and_the_api_know_no_conversations(self):
        self.assertFalse([model for model in apps.get_app_config('chat').get_models() if model in admin.site._registry])


class ConflictTests(ChatSetUp):
    def setUp(self):
        self.write(self.reviewer, self.review, 'words-of-the-conversation')

    def learns_nothing(self, person):
        self.assertEqual(self.as_person(person).get(self.address(self.review)).status_code, 404)
        self.assertEqual(self.news(person, self.review).status_code, 404)
        listed = self.as_person(person).get(reverse('publishing_chat:conversations'))
        self.assertNotContains(listed, str(self.review.pk))
        self.assertNotContains(listed, 'Rita Reviewer, reviewer')
        person = User.objects.get(pk=person.pk)
        self.assertFalse(conversations_of(PUBLISHING, person).filter(pk=self.review.pk).exists())
        self.assertEqual(unread_total(PUBLISHING, person), 0)

    def test_an_editor_who_wrote_the_paper(self):
        ManuscriptAuthor.objects.create(
            manuscript=self.paper, order=3, full_name='Carl', affiliation='A', city='N', country='K', email=self.colleague.email
        )
        self.learns_nothing(self.colleague)

    def test_a_superuser_and_a_chief_who_wrote_the_paper(self):
        for person in (make_user(is_superuser=True, is_staff=True), make_user()):
            grant(person, EDITOR_IN_CHIEF)
            Manuscript.objects.filter(pk=self.paper.pk).update(submitting_author=person)
            self.learns_nothing(person)

    def test_an_editor_who_reviews_or_is_invited_sees_only_their_own_conversation(self):
        for status in (PeerReview.Status.ASSIGNED, PeerReview.Status.ACCEPTED, PeerReview.Status.COMPLETED):
            with self.subTest(status):
                PeerReview.objects.filter(reviewer=self.colleague).delete()
                own = self.make_review(self.colleague, status)
                self.learns_nothing(self.colleague)
                self.assertEqual(self.as_person(self.colleague).get(self.address(own)).status_code, 200)
        self.assertFalse(conversations(self.colleague).exclude(pk=own.pk).exists())

    def test_somebody_who_becomes_an_author_loses_even_their_own_review(self):
        ManuscriptAuthor.objects.create(
            manuscript=self.paper, order=3, full_name='Rita', affiliation='A', city='N', country='K', email=self.reviewer.email
        )
        self.learns_nothing(self.reviewer)

    def test_the_editorial_page_links_only_to_what_opens(self):
        page = self.as_person(self.colleague).get(reverse('publishing:editorial_manage', args=[self.paper.manuscript_number]))
        self.assertContains(page, self.address(self.review))
        self.make_review(self.colleague, PeerReview.Status.ASSIGNED)
        self.assertTrue(can(self.colleague, HANDLE_PAPER, self.paper))
        page = self.as_person(self.colleague).get(reverse('publishing:editorial_manage', args=[self.paper.manuscript_number]))
        self.assertNotContains(page, '/portal/messages/' + str(self.review.pk))

    def test_a_list_and_a_single_page_always_agree(self):
        for person in (self.reviewer, self.second_reviewer, self.editor, self.colleague, self.far_editor, self.author):
            listed = set(conversations_of(PUBLISHING, person).values_list('pk', flat=True))
            for review in (self.review, self.second_review):
                status = self.as_person(person).get(self.address(review)).status_code
                self.assertEqual(status == 200, review.pk in listed, (person, review))

    def test_the_audit_log_keeps_the_secret(self):
        number = Message.objects.get().number
        self.as_person(self.reviewer).post(self.address(self.review, 'take_back', number))
        boss = make_user(is_superuser=True, is_staff=True)
        self.as_person(boss).get(self.address(self.review))
        self.write(self.editor, self.review, 'Answer')
        self.as_person(self.editor).post(self.address(self.review, 'take_back', 2))
        log_audit_event(
            action='security.waf.blocked', resource_type='http_request', resource_id=self.address(self.review), actor=self.editor
        )
        about = AuditEvent.objects.filter(resource_id__contains=str(self.review.pk))
        self.assertGreaterEqual(about.count(), 4)
        invited = self.colleague
        self.make_review(invited, PeerReview.Status.ASSIGNED)
        for person in (self.author, self.co_author, self.second_reviewer, invited):
            self.as_person(person).get(self.address(self.review))  # Their own refused visit must not tell them either.
            seen = events_visible_to(User.objects.get(pk=person.pk)).filter(pk__in=about.values('pk'))
            self.assertEqual({event.action for event in seen} - {'publishing.review_chat.refused'}, set(), person)
        seen = events_visible_to(self.reviewer).filter(pk__in=about.values('pk'))
        self.assertEqual({event.actor for event in seen}, {self.reviewer})
        self.assertGreaterEqual(events_visible_to(self.far_editor).filter(pk__in=about.values('pk')).count(), 4)

    def test_a_refusal_is_recorded_in_the_same_words_for_a_real_and_a_made_up_address(self):
        made_up = uuid.uuid4()
        for pk in (self.review.pk, made_up):
            self.as_person(self.author).get(reverse('publishing_chat:conversation', args=[pk]))
        real, other = AuditEvent.objects.filter(actor=self.author, outcome='denied').order_by('pk')
        for field in ('action', 'resource_type', 'metadata', 'outcome'):
            self.assertEqual(getattr(real, field), getattr(other, field), field)

    def test_a_visit_only_as_superuser_is_recorded(self):
        boss = make_user(is_superuser=True, is_staff=True)
        seen = AuditEvent.objects.filter(action='publishing.review_chat.opened_by_other')
        self.assertEqual(self.news(boss, self.review).status_code, 200)
        self.assertEqual(seen.count(), 1)
        self.as_person(boss).get(self.address(self.review))
        self.assertEqual(seen.count(), 2)
        self.as_person(self.editor).get(self.address(self.review))
        self.assertEqual(seen.count(), 2)
        self.assertFalse(ReadMark.objects.filter(person=boss).exists())
        self.assertEqual(unread_total(PUBLISHING, boss), 0)


    def test_who_has_no_part_in_it_reads_and_does_not_write(self):
        boss = make_user(is_superuser=True, is_staff=True)
        for person, record in ((self.reviewer, self.review), (self.intern, self.enrollment)):
            with self.subTest(record):
                before = AuditEvent.objects.filter(action__endswith='.opened_by_other').count()
                page = self.as_person(boss).get(self.address(record))  # Also when nobody wrote anything yet.
                self.assertContains(page, ONLY_READS)
                self.assertNotContains(page, 'name="body"')
                self.assertEqual(AuditEvent.objects.filter(action__endswith='.opened_by_other').count(), before + 1)
                self.assertEqual(self.write(boss, record, 'From above').status_code, 409)
                self.assertEqual(self.news(boss, record).json()['closed'], ONLY_READS)
                self.assertEqual(self.write(person, record, 'From inside').status_code, 200)
        self.assertFalse(Message.objects.filter(author=boss).exists())


class BlindingTests(ChatSetUp):
    def test_no_answer_to_a_reviewer_names_an_author_or_an_editor(self):
        self.write(self.reviewer, self.review, 'Question')
        self.write(self.editor, self.review, 'Answer')
        self.write(self.colleague, self.review, 'Second answer')
        browser = self.as_person(self.reviewer)
        answers = [
            browser.get(self.address(self.review)),
            browser.get(self.address(self.review), {'before': 3}),
            self.news(self.reviewer, self.review),
            self.write(self.reviewer, self.review, 'More'),
            self.write(self.reviewer, self.review, ''),
            self.write(self.reviewer, self.review, '', json=False),
            browser.get(reverse('publishing_chat:conversations')),
            browser.post(self.address(self.review, 'take_back', 1), headers=JSON),
            browser.get(reverse('publishing:reviewer_dashboard')),
            browser.get(reverse('publishing:reviewer_evaluate', args=[self.review.pk])),
        ]
        for response in answers:
            text = response.content.decode() + str(response.headers)
            for name in (*AUTHOR_NAMES, 'Edda', 'Carl', 'edda@', 'carl@', str(self.editor.pk), str(self.author.pk)):
                self.assertNotIn(name, text)
        self.assertContains(answers[0], '<strong>Editor</strong>', count=2)
        self.assertContains(answers[0], 'Do not write anything here that shows the authors who you are.')
        self.assertContains(answers[0], 'Nothing in this conversation goes to the authors.')

    def test_editors_see_each_other_and_the_reviewer_and_are_warned(self):
        self.write(self.reviewer, self.review, 'Question')
        self.write(self.editor, self.review, 'Answer')
        page = self.as_person(self.colleague).get(self.address(self.review))
        self.assertContains(page, 'Rita Reviewer, reviewer')
        self.assertContains(page, 'Edda Editor, editor')
        self.assertContains(page, 'Do not name the authors or their institutions.')
        Journal.objects.update(review_model=Journal.ReviewModel.SINGLE_BLIND)
        self.assertNotContains(self.as_person(self.colleague).get(self.address(self.review)), 'Do not name the authors')

    def test_a_message_reaches_no_page_of_the_author(self):
        self.write(self.reviewer, self.review, 'words-of-the-conversation')
        browser = self.as_person(self.author)
        for address in (
            reverse('publishing:author_dashboard'), reverse('publishing:manuscript_detail', args=[self.paper.manuscript_number]),
            reverse('publishing_chat:conversations'),
        ):
            page = browser.get(address)
            self.assertNotContains(page, 'words-of-the-conversation')
            self.assertNotContains(page, 'Rita Reviewer')
            self.assertNotContains(page, str(self.review.pk))


class ChangeTests(ChatSetUp):
    def test_a_replaced_supervisor_loses_access_at_once_and_the_new_one_sees_everything(self):
        self.write(self.supervisor, self.enrollment, 'Before the change')
        browser = self.as_person(self.supervisor)
        self.assertEqual(browser.get(self.address(self.enrollment, 'news')).status_code, 200)
        successor = make_user(full_name='Nora New')
        InternshipEnrollment.objects.filter(pk=self.enrollment.pk).update(supervisor=successor)
        self.assertEqual(browser.get(self.address(self.enrollment, 'news')).status_code, 404)
        self.assertEqual(self.write(self.supervisor, self.enrollment).status_code, 404)
        self.assertNotContains(browser.get(reverse('internships_chat:conversations')), 'Ines Intern')
        self.assertContains(self.as_person(successor).get(self.address(self.enrollment)), 'Before the change')

    def test_an_editor_without_the_role_loses_access_at_once(self):
        self.write(self.editor, self.review)
        self.colleague.role_assignments.update(revoked_at=timezone.now())
        self.assertEqual(self.news(self.colleague, self.review).status_code, 404)

    def test_an_ended_internship_can_be_read_but_not_continued(self):
        self.write(self.intern, self.enrollment, 'Early words')
        for status in (InternshipEnrollment.Status.COMPLETED, InternshipEnrollment.Status.ALUMNI, InternshipEnrollment.Status.TERMINATED):
            with self.subTest(status):
                InternshipEnrollment.objects.filter(pk=self.enrollment.pk).update(status=status)
                self.assertRefusesWriting(self.intern, self.enrollment)
        for status in (InternshipEnrollment.Status.PAUSED, InternshipEnrollment.Status.COMPLETION_REQUESTED):
            InternshipEnrollment.objects.filter(pk=self.enrollment.pk).update(status=status)
            self.assertEqual(self.write(self.intern, self.enrollment).status_code, 200)

    def test_a_decided_paper_and_a_declined_review_can_be_read_but_not_continued(self):
        self.write(self.reviewer, self.review, 'Early words')
        for status in set(Manuscript.Status) - set(Manuscript.UNDECIDED):
            with self.subTest(status):
                Manuscript.objects.filter(pk=self.paper.pk).update(status=status)
                self.assertRefusesWriting(self.reviewer, self.review)
                self.assertRefusesWriting(self.editor, self.review)
        Manuscript.objects.filter(pk=self.paper.pk).update(status=Manuscript.Status.UNDER_REVIEW)
        self.assertEqual(self.write(self.reviewer, self.review).status_code, 200)
        PeerReview.objects.filter(pk=self.review.pk).update(status=PeerReview.Status.DECLINED)
        self.assertRefusesWriting(self.reviewer, self.review)

    def assertRefusesWriting(self, person, record):
        before = Message.objects.count()
        page = self.as_person(person).get(self.address(record))
        self.assertContains(page, 'Early words')
        self.assertContains(page, 'no more messages can be sent')
        self.assertNotContains(page, '<textarea')
        self.assertNotContains(page, 'data-take-back')
        self.assertEqual(self.write(person, record).status_code, 409)
        self.assertEqual(self.write(person, record, json=False).status_code, 409)
        self.assertEqual(self.as_person(person).post(self.address(record, 'take_back', 1), headers=JSON).status_code, 409)
        self.assertIn('no more messages', self.news(person, record).json()['closed'])
        self.assertEqual(Message.objects.count(), before)
        self.assertEqual(Message.objects.get(conversation__record_id=record.pk, number=1).body, 'Early words')

    def test_a_conversation_goes_with_its_record(self):
        self.write(self.reviewer, self.review)
        self.write(self.intern, self.enrollment)
        PeerReview.objects.filter(pk=self.review.pk).delete()
        self.assertEqual(list(Conversation.objects.values_list('record_id', flat=True)), [self.enrollment.pk])


class ListTests(ChatSetUp):
    def test_the_menu_and_the_list_show_the_unread_number(self):
        for n in range(3):
            self.write(self.intern, self.enrollment, f'Message {n}')
        page = self.as_person(self.supervisor).get(reverse('internships:supervisor_dashboard'))
        self.assertContains(page, 'Messages <span class="app-count">3</span>')
        self.assertContains(self.as_person(self.supervisor).get(reverse('internships_chat:conversations')), '3 unread')
        self.as_person(self.supervisor).get(self.address(self.enrollment))
        self.assertEqual(unread_total(INTERNSHIPS, self.supervisor), 0)
        self.write(self.supervisor, self.enrollment, 'My own is never unread', json=False)
        self.assertEqual(unread_total(INTERNSHIPS, self.supervisor), 0)
        self.assertEqual(unread_total(INTERNSHIPS, self.mentor), 4)
        self.assertEqual(unread_total(INTERNSHIPS, self.other_intern), 0)

    def test_only_people_with_conversations_see_the_menu(self):
        self.assertNotContains(self.as_person(self.author).get(reverse('publishing:author_dashboard')), '/portal/messages/')
        applicant = make_user(portal=INTERNSHIPS)
        self.assertNotContains(self.as_person(applicant).get(reverse('internships:applicant_dashboard')), '/portal/messages/')
        for person, page in ((self.reviewer, 'publishing:author_dashboard'), (self.intern, 'internships:intern_dashboard')):
            self.assertContains(self.as_person(person).get(reverse(page)), 'Messages</a>')

    def test_the_unread_number_is_one_query(self):
        with self.assertNumQueries(1):
            unread_total(INTERNSHIPS, self.supervisor)

    def queries(self, person, address):
        browser = self.as_person(person)
        browser.get(address)
        with CaptureQueriesContext(connection) as queries:
            self.assertEqual(browser.get(address).status_code, 200)
        return len(queries)

    def test_the_lists_need_the_same_number_of_queries_for_many_conversations(self):
        self.write(self.reviewer, self.review)
        self.write(self.intern, self.enrollment)
        lists = [(self.editor, reverse('publishing_chat:conversations')), (self.supervisor, reverse('internships_chat:conversations'))]
        few = [self.queries(*row) for row in lists]
        for _ in range(8):
            self.write(self.editor, self.make_review(make_user()))
            intern = make_user()
            self.write(intern, self.make_enrollment(intern, supervisor=self.supervisor))
        self.assertEqual([self.queries(*row) for row in lists], few)

    def test_asking_for_news_is_cheap(self):
        for person, record in ((self.reviewer, self.review), (self.supervisor, self.enrollment)):
            self.write(person, record)
            browser = self.as_person(person)
            address = self.address(record, 'news') + '?after=1'
            browser.get(address)
            with CaptureQueriesContext(connection) as queries:
                self.assertEqual(browser.get(address, headers={'X-Background-Request': '1', **JSON}).json()['html'], '')
            self.assertLessEqual(len(queries), 9, [query['sql'][:90] for query in queries])
            self.assertFalse([query for query in queries if not query['sql'].startswith('SELECT')])

    def test_a_long_list_has_pages(self):
        for _ in range(26):
            self.make_review(make_user())
        browser = self.as_person(self.editor)
        address = reverse('publishing_chat:conversations')
        self.assertContains(browser.get(address), 'Page 1 of 2')
        self.assertContains(browser.get(address, {'page': 2}), 'Previous')
        self.assertEqual(browser.get(address, {'page': 'abc'}).status_code, 200)

    def test_pages_have_one_main_heading_and_named_fields(self):
        self.write(self.intern, self.enrollment)
        self.write(self.reviewer, self.review)
        for person, record in ((self.intern, self.enrollment), (self.reviewer, self.review), (self.editor, self.review)):
            portal = PUBLISHING if record is self.review else INTERNSHIPS
            for address in (self.address(record), self.address(record) + '?before=2', reverse(f'{portal}_chat:conversations')):
                page = Fields(self.as_person(person).get(address).content.decode())
                self.assertEqual((page.headings, page.without_name, page.twice), (1, [], []), address)
