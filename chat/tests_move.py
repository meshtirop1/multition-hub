"""The messages between interns and supervisors move to the chat, with nothing lost."""

from datetime import timedelta
from importlib import import_module

from django.apps import apps
from django.core import mail
from django.utils import timezone

from chat.models import Conversation, Message, ReadMark
from chat.notices import tell_about_unread
from chat.testing import ChatSetUp
from internships.models import InternProject, InternshipEnrollment, WorkspaceComment
from multition.testing import make_user

FIELDS = ('pk', 'channel_type', 'enrollment_id', 'author_id', 'body', 'created_at')


class MoveTests(ChatSetUp):
    def setUp(self):
        self.migration = import_module('internships.migrations.0011_move_messages_to_chat')
        start = timezone.now() - timedelta(days=40)
        former = make_user('former@example.org', full_name='Fred Former')
        project = InternProject.objects.create(
            title='P', department=self.department, supervisor=self.supervisor, start_date=start.date(),
        )
        self.rows = [
            self.comment('direct', self.enrollment, self.intern, 'Second', start + timedelta(hours=2)),
            self.comment('announcement', self.enrollment, former, 'First <b>', start),
            self.comment('direct', self.enrollment, self.intern, 'x' * 9000, start + timedelta(days=39, hours=23)),
            self.comment('direct', self.other_enrollment, self.other_intern, 'Of another intern', start),
            self.comment('announcement', self.enrollment, self.mentor, 'Same time', start + timedelta(hours=3)),
            self.comment('announcement', self.enrollment, self.supervisor, 'Same time', start + timedelta(hours=3)),
        ]
        self.stay = [
            self.comment('project', None, self.intern, 'In a project', start, project=project),
            self.comment('direct', None, self.intern, 'Belongs to nobody', start),
        ]

    def comment(self, kind, enrollment, author, body, at, **extra):
        row = WorkspaceComment.objects.create(channel_type=kind, enrollment=enrollment, author=author, body=body, **extra)
        WorkspaceComment.objects.filter(pk=row.pk).update(created_at=at)
        return row.pk

    def table(self):
        return set(WorkspaceComment.objects.values_list(*FIELDS))

    def test_every_message_arrives_with_its_text_author_and_time(self):
        before = {row[0]: row for row in self.table()}
        self.migration.move(apps, None)
        self.assertEqual({row[0] for row in self.table()}, set(self.stay))
        moved = {message.client_key: message for message in Message.objects.select_related('conversation')}
        self.assertEqual(set(moved), set(self.rows))
        for pk, message in moved.items():
            _, _, enrollment, author, body, at = before[pk]
            self.assertEqual(
                (message.conversation.record_id, message.author_id, message.body, message.created_at), (enrollment, author, body, at)
            )
        conversation = Conversation.objects.get(record_id=self.enrollment.pk)
        texts = list(conversation.messages.order_by('number').values_list('number', 'body'))
        self.assertEqual([number for number, _ in texts], [1, 2, 3, 4, 5])
        self.assertEqual([body[:9] for _, body in texts], ['First <b>', 'Second', 'Same time', 'Same time', 'x' * 9])
        self.assertEqual(conversation.last_number, 5)
        self.assertEqual(conversation.last_message_at, before[self.rows[2]][5])

    def test_the_moved_messages_are_on_the_page_and_nobody_gets_an_email(self):
        self.migration.move(apps, None)
        page = self.as_person(self.intern).get(self.address(self.enrollment))
        self.assertContains(page, 'First &lt;b&gt;')
        self.assertContains(page, 'Fred Former')
        self.assertContains(page, 'x' * 9000)
        self.assertEqual(tell_about_unread(), 0)
        self.assertEqual(mail.outbox, [])
        self.assertEqual(ReadMark.objects.filter(conversation__record_id=self.enrollment.pk, read_until=5).count(), 3)
        self.assertEqual(self.write(self.supervisor, self.enrollment, 'Next').status_code, 200)
        self.assertEqual(Message.objects.get(body='Next').number, 6)

    def test_going_back_and_forward_again_loses_nothing(self):
        before = self.table()
        self.migration.move(apps, None)
        self.migration.move_back(apps, None)
        # The kind is worked out from the author, which is how the pages set it.
        self.assertEqual(self.table(), before)
        self.assertFalse(Conversation.objects.exists())
        self.migration.move(apps, None)
        self.migration.move(apps, None)
        self.assertEqual(Message.objects.count(), len(self.rows))

    def test_a_database_without_messages(self):
        WorkspaceComment.objects.all().delete()
        self.migration.move(apps, None)
        self.assertFalse(Conversation.objects.exists())
        self.assertTrue(InternshipEnrollment.objects.exists())
