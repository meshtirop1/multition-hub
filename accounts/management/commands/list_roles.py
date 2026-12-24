"""List who can do what, and where. Reads only."""

from django.core.management.base import BaseCommand

from accounts.models import User, UserRoleAssignment
from accounts.role_registry import roles
from accounts.role_services import name_places


class Command(BaseCommand):
    help = 'List the roles people hold for a journal, a division or the whole group, with what each role allows.'

    def add_arguments(self, parser):
        parser.add_argument('--person', help='Only this email address.')
        parser.add_argument('--ended', action='store_true', help='Also show roles that ended or have not started.')

    def handle(self, *args, **options):
        grants = UserRoleAssignment.objects.all() if options['ended'] else UserRoleAssignment.objects.live()
        grants = grants.filter(role__slug__in=roles).select_related('user', 'role')
        if options['person']:
            grants = grants.filter(user__email__iexact=options['person'].strip())
        rows = name_places(list(grants.order_by('user__email', 'role__slug', 'scope')))
        for grant in rows:
            state = '' if grant.user.is_active else ' (account switched off)'
            until = f' until {grant.ends_at:%Y-%m-%d}' if grant.ends_at else ''
            self.stdout.write(f'{grant.user.email}{state}: {roles[grant.role.slug].name}, {grant.place_name}, {grant.status}{until}')
        self.stdout.write(f'{len(rows)} roles for a place.')

        used = {grant.role.slug for grant in rows}
        if used:
            self.stdout.write('\nWhat these roles allow:')
        for slug in sorted(used):
            self.stdout.write(f'  {roles[slug].name}: {", ".join(sorted(roles[slug].actions))}')

        if not options['person']:
            self.stdout.write('\nSuperusers, who can do all of this except handle their own papers:')
            for email in User.objects.filter(is_superuser=True, is_active=True).values_list('email', flat=True):
                self.stdout.write(f'  {email}')
