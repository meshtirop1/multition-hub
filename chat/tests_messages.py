"""Writing, taking back, limits, emails, and how long messages are kept."""

import json
import time
import uuid
from datetime import timedelta
from unittest import mock

from django.conf import settings
from django.core import mail
from django.db import IntegrityError
from django.test import Client, override_settings
from django.urls import reverse
from django.utils import timezone

from accounts.models import AuditEvent, User
from accounts.portals import INTERNSHIPS, PUBLISHING
from chat import conversations as chat
from chat.models import Conversation, Message, ReadMark
from chat.privacy import delete_old_messages
from chat.tasks import tell_about_unread
from chat.testing import AUTHOR_NAMES, JSON, ChatSetUp
from internships.models import InternshipEnrollment, InternshipProfile
from multition.testing import make_user
from publishing.models import Manuscript, PeerReview
from security_ops.privacy import collect_personal_data, plan_or_execute_erasure
from security_ops.retention import apply_retention


def age(message, **ago):
    Message.objects.filter(pk=message.pk).update(created_at=timezone.now() - timedelta(**ago))


class WritingTests(ChatSetUp):
    def test_a_message_is_shown_as_plain_text(self):
        body = '<script>alert(1)</script> <img src=x onerror=alert(2)> "\' {{ 7|add:7 }} https://example.org/a\nnew line'
        self.assertEqual(self.write(self.intern, self.enrollment, body).status_code, 200)
        self.assertEqual(Message.objects.get().body, body)
        for response in (self.as_person(self.supervisor).get(self.address(self.enrollment)), self.news(self.supervisor, self.enrollment)):
            text = response.content.decode() if 'html' in response['Content-Type'] else response.json()['html']
            self.assertIn('&lt;script&gt;alert(1)&lt;/script&gt; &lt;img src=x onerror=alert(2)&gt; &quot;&#x27; {{ 7|add:7 }} https://example.org/a\nnew line', text)
            for bad in ('<script>alert', '<img src=x', 'href="https://example.org'):
                self.assertNotIn(bad, text)
        policy = self.as_person(self.supervisor).get(self.address(self.enrollment))['Content-Security-Policy']
        self.assertIn("script-src 'self';", policy)

    def test_a_name_is_escaped_too(self):
        User.objects.filter(pk=self.intern.pk).update(full_name='<b>Ines</b>')
        self.write(self.intern, self.enrollment)
        self.assertIn('&lt;b&gt;Ines&lt;/b&gt;, intern', self.news(self.supervisor, self.enrollment).json()['html'])

    def test_without_javascript_the_form_sends_and_the_page_shows_the_message(self):
        response = self.write(self.intern, self.enrollment, 'By form', json=False)
        self.assertRedirects(response, self.address(self.enrollment) + '#latest', fetch_redirect_response=False)
        page = self.as_person(self.intern).get(self.address(self.enrollment))
        self.assertContains(page, 'By form')
        self.assertContains(page, 'name="client_key"')

    def test_a_refused_text_is_not_lost(self):
        page = self.write(self.intern, self.enrollment, 'x' * 4001, json=False)
        self.assertEqual(page.status_code, 400)
        self.assertContains(page, 'x' * 4001, status_code=400)
        self.assertContains(page, 'A message can have 4,000 characters. This one has 4,001.', status_code=400)
        InternshipEnrollment.objects.filter(pk=self.enrollment.pk).update(status=InternshipEnrollment.Status.COMPLETED)
        self.assertContains(self.write(self.intern, self.enrollment, 'Too late', json=False), 'Too late', status_code=409)

    def test_length_and_empty_messages(self):
        line_breaks = '\r\n'.join(['a' * 1999, 'b' * 2000])
        self.assertEqual(self.write(self.intern, self.enrollment, line_breaks).status_code, 200)
        self.assertEqual(len(Message.objects.get().body), 4000)
        for body in ('', '   \n ', '\x00', 'x' * 4001):
            self.assertEqual(self.write(self.intern, self.enrollment, body).status_code, 400)
        self.write(self.intern, self.enrollment, 'a\x00b')
        self.assertEqual(Message.objects.last().body, 'ab')
        self.assertEqual(Message.objects.count(), 2)

    def test_numbers_of_patients_are_refused(self):
        response = self.write(self.intern, self.enrollment, 'See MRN: 1234567')
        self.assertIn(response.status_code, (400, 403))
        self.assertFalse(Message.objects.exists())

    def test_the_security_filter_still_reads_what_the_page_sends(self):
        """The page sends an ordinary form, which the filter reads. Its answer is not JSON, and the page says so."""
        body = 'body=%3Cscript%3Ealert(1)%3C%2Fscript%3E&client_key=' + uuid.uuid4().hex
        response = self.as_person(self.intern).post(
            self.address(self.enrollment), body, content_type='application/x-www-form-urlencoded', headers=JSON
        )
        self.assertEqual(response.status_code, 403)
        self.assertNotIn('json', response['Content-Type'])

    def test_a_form_from_another_site_is_refused(self):
        strict = Client(enforce_csrf_checks=True)
        strict.force_login(self.intern)
        for address in (self.address(self.enrollment), self.address(self.enrollment, 'take_back', 1)):
            self.assertEqual(strict.post(address, {'body': 'x', 'client_key': uuid.uuid4().hex}).status_code, 403)

    def test_only_the_right_methods(self):
        browser = self.as_person(self.intern)
        self.assertEqual(browser.get(self.address(self.enrollment, 'take_back', 1)).status_code, 405)
        self.assertEqual(browser.post(self.address(self.enrollment, 'news')).status_code, 405)
        self.assertEqual(browser.delete(self.address(self.enrollment)).status_code, 405)

    def test_nothing_is_kept_in_a_cache(self):
        for response in (self.as_person(self.intern).get(self.address(self.enrollment)), self.news(self.intern, self.enrollment)):
            self.assertIn('no-store', response['Cache-Control'])


class SentTwiceTests(ChatSetUp):
    def test_the_same_message_is_stored_once(self):
        key = uuid.uuid4()
        for json_answer in (True, True, False):
            self.assertIn(self.write(self.intern, self.enrollment, 'Once', key, json=json_answer).status_code, (200, 302))
        self.assertEqual(Message.objects.count(), 1)
        self.assertEqual(Conversation.objects.get().last_number, 1)

    def test_two_at_the_same_moment(self):
        """The second one passes the first look and then meets the rule of the database."""
        key = uuid.uuid4()
        self.write(self.intern, self.enrollment, 'Once', key)
        seat = chat.enter(INTERNSHIPS, self.intern, self.enrollment.pk)
        real, looks = chat._sent_before, []

        def late(*args):
            looks.append(1)
            return None if len(looks) == 1 else real(*args)

        with mock.patch.object(chat, '_sent_before', late):
            self.assertEqual(chat.send(seat, 'Once', key).number, 1)
        self.assertEqual(len(looks), 2)
        self.assertEqual((Message.objects.count(), Conversation.objects.get().last_number), (1, 1))

    def test_the_database_refuses_a_second_row(self):
        self.write(self.intern, self.enrollment)
        first = Message.objects.get()
        with self.assertRaises(IntegrityError):
            Message.objects.create(conversation=first.conversation, number=2, author=first.author, client_key=first.client_key)

    def test_another_text_with_an_old_key_is_not_dropped_in_silence(self):
        key = uuid.uuid4()
        self.write(self.intern, self.enrollment, 'First', key)
        page = self.write(self.intern, self.enrollment, 'Second', key, json=False)
        self.assertContains(page, 'Second', status_code=400)
        self.assertNotContains(page, f'value="{key}"', status_code=400)

    def test_the_same_key_of_somebody_else_is_another_message(self):
        key = uuid.uuid4()
        self.write(self.intern, self.enrollment, 'Mine', key)
        self.write(self.supervisor, self.enrollment, 'Yours', key)
        self.assertEqual(Message.objects.count(), 2)

    def test_a_missing_or_wrong_key(self):
        for key in ('', 'abc'):
            response = self.as_person(self.intern).post(self.address(self.enrollment), {'body': 'x', 'client_key': key}, headers=JSON)
            self.assertEqual(response.status_code, 400)


@override_settings(CHAT_MESSAGES_PER_MINUTE=3)
class LimitTests(ChatSetUp):
    def test_messages_for_each_minute(self):
        key = uuid.uuid4()
        self.write(self.supervisor, self.enrollment, 'Again', key)
        self.write(self.supervisor, self.enrollment)
        mine = self.make_enrollment(make_user(), supervisor=self.supervisor)
        self.assertEqual(self.write(self.supervisor, mine).status_code, 200)
        for record in (self.enrollment, mine):  # The limit counts all conversations of the person.
            self.assertEqual(self.write(self.supervisor, record).status_code, 429)
        self.assertEqual(self.write(self.supervisor, self.enrollment, 'Again', key).status_code, 200)
        self.assertEqual(self.write(self.intern, self.enrollment).status_code, 200)
        self.assertEqual(Conversation.objects.get(record_id=self.enrollment.pk).last_number, 3)
        for message in Message.objects.all():
            age(message, minutes=2)
        self.assertEqual(self.write(self.supervisor, self.enrollment).status_code, 200)


class ReadingTests(ChatSetUp):
    def fill(self, count, record=None):
        record = record or self.enrollment
        conversation = Conversation.objects.create(
            portal=INTERNSHIPS, record_id=record.pk, last_number=count, last_message_at=timezone.now()
        )
        Message.objects.bulk_create(
            Message(conversation=conversation, number=n, author=self.intern, body=f'text-{n}-', client_key=uuid.uuid4())
            for n in range(1, count + 1)
        )
        return conversation

    def test_old_messages_come_in_pages(self):
        self.fill(120)
        browser = self.as_person(self.supervisor)
        page = browser.get(self.address(self.enrollment))
        self.assertContains(page, 'class="chat-line', count=50)
        self.assertContains(page, 'text-120-')
        self.assertContains(page, '?before=71')
        page = browser.get(self.address(self.enrollment), {'before': 71})
        self.assertContains(page, 'text-70-')
        self.assertNotContains(page, 'data-chat ')
        page = browser.get(self.address(self.enrollment), {'before': 21})
        self.assertContains(page, 'class="chat-line', count=20)
        self.assertNotContains(page, 'Older messages')

    def test_news_after_a_number(self):
        self.fill(300)
        answer = self.news(self.supervisor, self.enrollment, 299).json()
        self.assertEqual((answer['last'], answer['more'], answer['closed']), (300, False, ''))
        self.assertIn('text-300-', answer['html'])
        self.assertNotIn('text-299-', answer['html'])
        answer = self.news(self.supervisor, self.enrollment, 0).json()
        self.assertEqual((answer['last'], answer['more']), (250, True))
        self.assertEqual(self.news(self.supervisor, self.enrollment, 300).json()['html'], '')

    def test_strange_numbers_do_no_harm(self):
        self.fill(3)
        for text in ('abc', '-1', '', '\u00b2', '1.5', '9' * 9, '9' * 10, '9' * 60):
            self.assertEqual(self.news(self.supervisor, self.enrollment, text).status_code, 200, text)
            self.assertEqual(self.as_person(self.supervisor).get(self.address(self.enrollment), {'before': text}).status_code, 200, text)
        self.assertEqual(self.as_person(self.intern).post(
            self.address(self.enrollment, 'take_back', int('9' * 30)), headers=JSON
        ).status_code, 400)
        self.assertEqual(ReadMark.objects.get(person=self.supervisor).read_until, 3)

    def test_an_old_page_does_not_make_new_messages_unread_again(self):
        self.fill(60)
        browser = self.as_person(self.supervisor)
        browser.get(self.address(self.enrollment))
        browser.get(self.address(self.enrollment), {'before': 11})
        self.news(self.supervisor, self.enrollment, 0)
        self.assertEqual(ReadMark.objects.get(person=self.supervisor).read_until, 60)

    def test_asking_by_itself_does_not_keep_somebody_signed_in(self):
        browser = self.as_person(self.intern, INTERNSHIPS)
        browser.get(self.address(self.enrollment))
        session = browser.session
        session['last_activity_ts'] = long_ago = int(time.time()) - settings.SESSION_IDLE_TIMEOUT_SECONDS + 60
        session.save()
        browser.get(self.address(self.enrollment, 'news'), headers={'X-Background-Request': '1', **JSON})
        self.assertEqual(browser.session['last_activity_ts'], long_ago)
        session['last_activity_ts'] = long_ago - 120
        session.save()
        response = browser.get(self.address(self.enrollment, 'news'), headers={'X-Background-Request': '1', **JSON})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(browser.get(self.address(self.enrollment, 'news'), headers=JSON).status_code, 401)

    def test_a_person_at_work_stays_signed_in(self):
        browser = self.as_person(self.intern, INTERNSHIPS)
        browser.get(self.address(self.enrollment))
        session = browser.session
        session['last_activity_ts'] = before = int(time.time()) - 600
        session.save()
        browser.get(self.address(self.enrollment))
        self.assertGreater(browser.session['last_activity_ts'], before)


class TakeBackTests(ChatSetUp):
    def setUp(self):
        self.write(self.reviewer, self.review, 'regretted-words')
        self.message = Message.objects.get()

    def take_back(self, person, number=1, headers=JSON):
        return self.as_person(person).post(self.address(self.review, 'take_back', number), headers=headers)

    def test_the_text_goes_and_the_place_stays(self):
        self.assertContains(self.as_person(self.reviewer).get(self.address(self.review)), 'data-take-back')
        self.assertIn('Message removed', self.take_back(self.reviewer).json()['html'])
        self.message.refresh_from_db()
        self.assertEqual(self.message.body, '')
        page = self.as_person(self.editor).get(self.address(self.review))
        self.assertContains(page, 'Message removed')
        self.assertNotContains(page, 'regretted-words')
        event = AuditEvent.objects.get(action='publishing.review_chat.message_taken_back')
        self.assertEqual(event.actor, self.reviewer)
        self.assertNotIn('regretted-words', json.dumps(event.metadata))
        self.assertEqual(self.take_back(self.reviewer).status_code, 200)  # A second click.
        self.assertEqual(AuditEvent.objects.filter(action='publishing.review_chat.message_taken_back').count(), 1)

    def test_an_open_page_learns_it(self):
        self.write(self.editor, self.review, 'Answer')
        self.take_back(self.reviewer)
        answer = self.news(self.editor, self.review, 2).json()
        self.assertEqual(answer['last'], 2)
        self.assertIn('id="m-1"', answer['html'])
        self.assertIn('Message removed', answer['html'])

    def test_only_the_own_message_and_only_for_15_minutes(self):
        for person in (self.editor, self.colleague):
            self.assertNotContains(self.as_person(person).get(self.address(self.review)), 'data-take-back')
            self.assertEqual(self.take_back(person).status_code, 400)
        self.assertEqual(self.take_back(self.second_reviewer).status_code, 404)
        age(self.message, minutes=16)
        self.assertNotContains(self.as_person(self.reviewer).get(self.address(self.review)), 'data-take-back')
        self.assertEqual(self.take_back(self.reviewer).status_code, 400)
        self.assertEqual(self.take_back(self.reviewer, headers={}).status_code, 302)
        self.message.refresh_from_db()
        self.assertEqual(self.message.body, 'regretted-words')

    def test_a_removed_message_is_not_unread(self):
        self.assertEqual(chat.unread_total(PUBLISHING, self.editor), 1)
        self.take_back(self.reviewer)
        self.assertEqual(chat.unread_total(PUBLISHING, self.editor), 0)


@override_settings(SITE_BASE_URL='https://example.test', EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend')
class EmailTests(ChatSetUp):
    def recipients(self):
        tell_about_unread()
        found = sorted(address for message in mail.outbox for address in message.to)
        self.sent = list(mail.outbox)
        mail.outbox.clear()
        return found

    def old_message(self, person, record, body='secret-words', **ago):
        self.write(person, record, body)
        message = Message.objects.latest('pk')
        age(message, **(ago or {'minutes': 16}))
        return message

    def test_after_15_minutes_everybody_who_has_not_read_it(self):
        message = self.old_message(self.intern, self.enrollment, minutes=14)
        self.assertEqual(self.recipients(), [])
        age(message, minutes=15, seconds=5)
        self.as_person(self.mentor).get(self.address(self.enrollment))
        self.assertEqual(self.recipients(), [self.supervisor.email])
        self.assertEqual(self.recipients(), [])
        email = self.sent[0] if self.sent else None
        self.assertIsNone(email)

    def test_an_email_says_nothing_about_the_message(self):
        self.old_message(self.reviewer, self.review)
        self.old_message(self.intern, self.enrollment)
        self.old_message(self.editor, self.second_review)
        self.assertEqual(self.recipients(), sorted([
            self.editor.email, self.supervisor.email, self.mentor.email, self.second_reviewer.email,
        ]))
        for email in self.sent:
            text = email.subject + email.body
            for word in ('secret-words', 'Rita', 'Ines', 'Edda Editor wrote', 'Leaves and rust', *AUTHOR_NAMES):
                self.assertNotIn(word, text)
        by_person = {email.to[0]: email.body for email in self.sent}
        self.assertIn('https://example.test' + self.address(self.review), by_person[self.editor.email])
        self.assertIn('https://example.test' + self.address(self.enrollment), by_person[self.mentor.email])
        self.assertNotIn('Edda', by_person[self.second_reviewer.email])

    def test_at_most_one_in_an_hour_for_each_conversation(self):
        self.old_message(self.intern, self.enrollment)
        self.assertEqual(len(self.recipients()), 2)
        self.old_message(self.intern, self.enrollment)
        self.assertEqual(self.recipients(), [])
        ReadMark.objects.update(mailed_at=timezone.now() - timedelta(minutes=61))
        self.assertEqual(len(self.recipients()), 2)
        ReadMark.objects.update(mailed_at=timezone.now() - timedelta(minutes=61))
        self.assertEqual(self.recipients(), [])  # Nothing new since then.

    def test_nobody_without_access_gets_one(self):
        self.old_message(self.intern, self.enrollment)
        successor = make_user('nora@example.org')
        InternshipEnrollment.objects.filter(pk=self.enrollment.pk).update(supervisor=successor, mentor=None)
        self.assertEqual(self.recipients(), [successor.email])
        # The handling editor turns out to be an author, so a colleague hears instead.
        Manuscript.objects.filter(pk=self.paper.pk).update(submitting_author=self.editor)
        self.old_message(self.reviewer, self.review)
        self.assertEqual(self.recipients(), [self.colleague.email])
        self.colleague.role_assignments.update(revoked_at=timezone.now())
        self.old_message(self.second_reviewer, self.second_review)
        self.assertEqual(self.recipients(), [])

    def test_a_paper_without_an_editor(self):
        Manuscript.objects.filter(pk=self.paper.pk).update(assigned_editor=None)
        PeerReview.objects.update(assigned_by=None)
        self.old_message(self.reviewer, self.review)
        self.assertEqual(self.recipients(), sorted([self.editor.email, self.colleague.email]))

    def test_taken_back_very_old_and_unwanted(self):
        self.old_message(self.intern, self.enrollment, days=3)
        message = self.old_message(self.intern, self.enrollment)
        Message.objects.filter(pk=message.pk).update(removed_at=timezone.now(), body='')
        self.assertEqual(self.recipients(), [])
        InternshipProfile.objects.create(user=self.mentor, email_notifications_enabled=False)
        self.old_message(self.intern, self.enrollment)
        self.assertEqual(self.recipients(), [self.supervisor.email])

    def test_an_email_that_fails_is_tried_again_an_hour_later(self):
        self.old_message(self.supervisor, self.make_enrollment(make_user('solo@example.org'), supervisor=self.supervisor))
        with mock.patch('chat.notices._deliver_email', return_value=False):
            self.assertEqual(tell_about_unread(), 0)
        self.assertEqual(self.recipients(), [])
        ReadMark.objects.update(mailed_at=timezone.now() - timedelta(minutes=61))
        self.assertEqual(self.recipients(), ['solo@example.org'])


class PersonalDataTests(ChatSetUp):
    def test_an_export_has_only_what_the_person_wrote(self):
        self.write(self.reviewer, self.review, 'Words of the reviewer')
        self.write(self.editor, self.review, 'Words of the editor')
        section = collect_personal_data(self.reviewer.email)['sections']['chat_messages']
        text = json.dumps(section)
        self.assertIn('Words of the reviewer', text)
        for word in ('Words of the editor', str(self.editor.pk), self.editor.email, *AUTHOR_NAMES):
            self.assertNotIn(word, text)
        everything = json.dumps(collect_personal_data(self.author.email), default=str)
        for word in ('Words of the', str(self.review.pk), 'Rita Reviewer', 'chat_messages'):
            self.assertNotIn(word, everything)

    def test_erasure_removes_the_words_and_keeps_the_place(self):
        self.write(self.reviewer, self.review, 'Words of the reviewer')
        self.write(self.editor, self.review, 'Words of the editor')
        self.as_person(self.reviewer).get(self.address(self.review))
        plan = plan_or_execute_erasure(self.reviewer.email, execute=False)
        self.assertEqual(plan.delete['Messages in the portals (the words; an empty place stays)'], 1)
        self.assertEqual(Message.objects.filter(body='').count(), 0)
        plan_or_execute_erasure(self.reviewer.email, execute=True)
        self.assertEqual(list(Message.objects.order_by('number').values_list('body', flat=True)), ['', 'Words of the editor'])
        self.assertFalse(ReadMark.objects.filter(person=self.reviewer).exists())
        page = self.as_person(self.editor).get(self.address(self.review))
        self.assertContains(page, 'Erased user')
        self.assertNotContains(page, 'Rita Reviewer')

    @override_settings(CHAT_RETENTION_DAYS=100)
    def test_old_messages_are_deleted(self):
        self.write(self.intern, self.enrollment, 'Old')
        old = Message.objects.get()
        self.write(self.supervisor, self.enrollment, 'New')
        self.write(self.reviewer, self.review, 'Forgotten')
        for message in (old, Message.objects.get(body='Forgotten')):
            age(message, days=101)
        Conversation.objects.filter(portal=PUBLISHING).update(last_message_at=timezone.now() - timedelta(days=101))
        self.assertEqual(apply_retention(dry_run=True)['chat_messages_deleted'], 2)
        self.assertEqual(Message.objects.count(), 3)
        self.assertEqual(apply_retention()['chat_messages_deleted'], 2)
        self.assertEqual(Message.objects.get().body, 'New')
        self.assertEqual(Conversation.objects.get().portal, INTERNSHIPS)
        self.write(self.supervisor, self.enrollment, 'Next')
        self.assertEqual(Message.objects.get(body='Next').number, 3)
        with override_settings(CHAT_RETENTION_DAYS=0):
            Message.objects.update(created_at=timezone.now() - timedelta(days=9999))
            self.assertEqual(delete_old_messages(), 0)

    def test_a_deleted_account_leaves_no_name(self):
        mentor = make_user('gone@example.org', full_name='Gone Mentor')
        InternshipEnrollment.objects.filter(pk=self.enrollment.pk).update(mentor=mentor)
        self.write(mentor, self.enrollment, 'Still here')
        User.objects.get(pk=mentor.pk).delete()
        page = self.as_person(self.intern).get(self.address(self.enrollment))
        self.assertContains(page, 'Deleted account')
        self.assertContains(page, 'Still here')


class OnePlaceTests(ChatSetUp):
    def test_the_old_box_is_gone_and_the_pages_lead_to_the_messages(self):
        page = self.as_person(self.intern).get(reverse('internships:intern_dashboard'))
        self.assertNotContains(page, 'send_direct_message')
        self.assertContains(page, self.address(self.enrollment))
        supervisor_page = reverse('internships:supervisor_intern_detail', args=[self.enrollment.reference_number])
        self.assertContains(self.as_person(self.supervisor).get(supervisor_page), self.address(self.enrollment))
