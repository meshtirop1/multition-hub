"""
Show what the move from publishing flags to roles per journal does. Reads only.

Run it before ``migrate``, with the new code in place, to see who gets which role and who loses access. It
works again afterwards, and then also counts the grants that were made.
"""

from importlib import import_module

from django.core.management.base import BaseCommand
from django.db import connection
from django.db.migrations.recorder import MigrationRecorder
from django.db.models import Count, Q

from accounts.models import User, UserRoleAssignment
from publishing.models import AuthorProfile, Journal, Manuscript

MIGRATION = '0012_move_flags_to_role_grants'


class Command(BaseCommand):
    help = 'Show who gets which publishing role from the old flags, and who loses access. Changes nothing.'

    def handle(self, *args, **options):
        move = import_module(f'publishing.migrations.{MIGRATION}')
        planned = move.planned_roles(AuthorProfile, UserRoleAssignment)
        journals = Journal.objects.count()
        done = (
            MigrationRecorder(connection).applied_migrations().keys() >= {('publishing', MIGRATION)}
        )
        self.stdout.write('The move is done. The old flags said:' if done else 'Dry run. The move will do this:')

        emails = dict(User.objects.filter(pk__in=planned).values_list('pk', 'email'))
        for user, slugs in sorted(planned.items(), key=lambda item: emails[item[0]]):
            for slug in sorted(slugs):
                place = 'the whole group' if slug == move.ADMINISTRATOR else f'each of {journals} journals'
                self.stdout.write(f'  {emails[user]}: {move.NAMES[slug]}, {place}')
        if not planned:
            self.stdout.write('  Nobody has a publishing flag.')

        opens_papers = {move.EDITOR, move.EDITOR_IN_CHIEF, move.PRODUCTION_EDITOR}
        keeps_papers = [user for user, slugs in planned.items() if slugs & opens_papers]
        administrators = [user for user, slugs in planned.items() if move.ADMINISTRATOR in slugs]
        losing = (
            User.objects.filter(Q(is_staff=True) | Q(pk__in=administrators), is_active=True, is_superuser=False)
            .exclude(pk__in=keeps_papers)
            .order_by('email')
        )
        assigned = dict(
            Manuscript.objects.filter(assigned_editor__in=losing)
            .order_by().values_list('assigned_editor').annotate(total=Count('pk'))
        )
        self.stdout.write('\nPeople who could open every paper and no longer can:')
        for user in losing:
            fees = 'keeps totals and fees' if user.pk in administrators else 'also loses totals and fees'
            papers = assigned.get(user.pk, 0)
            handles = f'; is the handling editor of {papers} papers, so grant an editor role' if papers else ''
            self.stdout.write(f'  {user.email}: {fees}{handles}')
        if not losing:
            self.stdout.write('  Nobody.')

        if done:
            made = UserRoleAssignment.objects.filter(note=move.NOTE)
            self.stdout.write(f'\nGrants made by the move: {made.count()}, still open: {made.live().count()}.')
        else:
            self.stdout.write('\nNothing was changed. Run "manage.py migrate" to do the move.')
