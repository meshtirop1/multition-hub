"""
Messages between an intern and the supervisor move to the chat app, so there is one place for them.

Each message keeps its text, author and time. The key of the new message is the id of the old one, so every message can
be traced, and none can be moved twice. The people of the enrollment have read the old messages: nobody gets an email
about them. A message that belongs to no enrollment was never on a page. It stays where it is.
"""

import uuid

from django.db import migrations, models

KINDS = ('direct', 'announcement')
PORTAL = 'internships'


def move(apps, schema_editor):
    Comment = apps.get_model('internships', 'WorkspaceComment')
    Enrollment = apps.get_model('internships', 'InternshipEnrollment')
    Conversation = apps.get_model('chat', 'Conversation')
    Message = apps.get_model('chat', 'Message')
    ReadMark = apps.get_model('chat', 'ReadMark')

    old = Comment.objects.filter(channel_type__in=KINDS, enrollment__isnull=False)
    enrollments = Enrollment.objects.filter(pk__in=old.order_by().values('enrollment'))
    for pk, *people in list(enrollments.values_list('pk', 'intern_id', 'supervisor_id', 'mentor_id')):
        conversation, _ = Conversation.objects.get_or_create(portal=PORTAL, record_id=pk)
        comments = list(old.filter(enrollment_id=pk).order_by('created_at', 'pk'))
        Message.objects.bulk_create([
            Message(
                conversation=conversation, number=number, author_id=comment.author_id, body=comment.body,
                client_key=comment.pk, created_at=comment.created_at,
            )
            for number, comment in enumerate(comments, start=conversation.last_number + 1)
        ], batch_size=500)
        conversation.last_number += len(comments)
        conversation.last_message_at = max(filter(None, (conversation.last_message_at, comments[-1].created_at)))
        conversation.save()
        for person in {person for person in people if person}:
            ReadMark.objects.update_or_create(
                conversation=conversation, person_id=person, defaults={'read_until': conversation.last_number}
            )
        moved = Message.objects.filter(conversation=conversation, client_key__in=[comment.pk for comment in comments])
        if moved.count() != len(comments):
            raise RuntimeError('Not every message arrived in the chat, so nothing was changed.')
        old.filter(enrollment_id=pk).delete()


def move_back(apps, schema_editor):
    """Messages that were taken back, or whose author has no account any more, have no place in the old table."""
    Comment = apps.get_model('internships', 'WorkspaceComment')
    Enrollment = apps.get_model('internships', 'InternshipEnrollment')
    Conversation = apps.get_model('chat', 'Conversation')
    Message = apps.get_model('chat', 'Message')

    interns = dict(Enrollment.objects.values_list('pk', 'intern_id'))
    messages = Message.objects.filter(
        conversation__portal=PORTAL, removed_at__isnull=True, author__isnull=False
    ).select_related('conversation')
    for message in list(messages.order_by('conversation', 'number')):
        enrollment = message.conversation.record_id
        if enrollment not in interns:
            continue
        comment = Comment.objects.create(
            pk=uuid.uuid4() if Comment.objects.filter(pk=message.client_key).exists() else message.client_key,
            enrollment_id=enrollment, author_id=message.author_id, body=message.body,
            channel_type='direct' if message.author_id == interns[enrollment] else 'announcement',
        )
        Comment.objects.filter(pk=comment.pk).update(created_at=message.created_at)
        message.delete()
    Conversation.objects.filter(portal=PORTAL, messages__isnull=True).delete()


class Migration(migrations.Migration):

    dependencies = [
        ('chat', '0001_initial'),
        ('internships', '0009_undo_waiting_applications'),
    ]

    operations = [
        migrations.RunPython(move, move_back),
        migrations.AlterField(
            model_name='workspacecomment',
            name='channel_type',
            field=models.CharField(
                choices=[('project', 'Project Discussion'), ('task', 'Task Comment')], default='project', max_length=20
            ),
        ),
    ]
