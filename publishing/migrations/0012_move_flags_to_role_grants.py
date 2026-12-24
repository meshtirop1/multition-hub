"""
Turn the publishing flags on author profiles, and the workspace roles that opened publishing, into grants.

Everybody who works on papers today keeps doing so in every journal that exists now. The owner narrows this
afterwards, see docs/ROLES.md. ``planned_grants`` reads only columns that exist before the release, so
``manage.py check_role_move`` can show the result without changing anything.
"""

from django.db import migrations
from django.utils import timezone

NOTE = 'Moved from the publishing flags at the release of roles per journal.'

EDITOR = 'publishing-editor'
EDITOR_IN_CHIEF = 'publishing-editor-in-chief'
PRODUCTION_EDITOR = 'publishing-production-editor'
REVIEWER = 'publishing-reviewer'
ADMINISTRATOR = 'publishing-administrator'

NAMES = {
    EDITOR: 'Handling editor',
    EDITOR_IN_CHIEF: 'Editor-in-chief',
    PRODUCTION_EDITOR: 'Production editor',
    REVIEWER: 'Journal reviewer',
    ADMINISTRATOR: 'Publishing administrator',
}


def planned_roles(AuthorProfile, UserRoleAssignment):
    """``{user id: set of role slugs}``. The administrator role is for the whole group, the others per journal."""
    planned = {}
    flags = ('is_editor_in_chief', 'is_editor', 'is_publisher', 'is_reviewer')
    for user, chief, editor, publisher, reviewer in AuthorProfile.objects.filter(user__is_active=True).values_list(
        'user_id', *flags
    ):
        slugs = planned.setdefault(user, set())
        if chief:
            slugs.add(EDITOR_IN_CHIEF)
        elif editor:
            slugs.add(EDITOR)
        if publisher:
            slugs.add(PRODUCTION_EDITOR)
        if reviewer:
            slugs.add(REVIEWER)
    # A superuser can do all this anyway, so only the flags above count for them.
    workspace = UserRoleAssignment.objects.filter(
        revoked_at__isnull=True, user__is_active=True, user__is_superuser=False
    ).order_by()
    for permission, slug in (
        ('can_manage_research', EDITOR),
        ('can_approve_documents', PRODUCTION_EDITOR),
        ('can_manage_users', ADMINISTRATOR),
    ):
        for user in workspace.filter(**{f'role__{permission}': True}).values_list('user_id', flat=True):
            slugs = planned.setdefault(user, set())
            if slug == EDITOR and EDITOR_IN_CHIEF in slugs:
                continue
            slugs.add(slug)
    return {user: slugs for user, slugs in planned.items() if slugs}


def move(apps, schema_editor):
    Role = apps.get_model('accounts', 'Role')
    Grant = apps.get_model('accounts', 'UserRoleAssignment')
    planned = planned_roles(apps.get_model('publishing', 'AuthorProfile'), Grant)
    if not planned:
        return
    roles = {}
    for slug in sorted(set().union(*planned.values())):
        name = NAMES[slug]
        if Role.objects.filter(name=name).exclude(slug=slug).exists():
            name = f'{name} ({slug})'
        roles[slug], _ = Role.objects.get_or_create(slug=slug, defaults={'name': name})
    journals = list(apps.get_model('publishing', 'Journal').objects.order_by('pk').values_list('pk', 'code', 'title'))
    held = set(Grant.objects.filter(revoked_at__isnull=True).values_list('user_id', 'role__slug', 'scope_id'))
    grants = []
    for user, slugs in planned.items():
        for slug in sorted(slugs):
            if slug == ADMINISTRATOR:
                if (user, slug, '') in held:
                    continue
                grants.append(Grant(user_id=user, role=roles[slug], scope='The whole group', note=NOTE))
                continue
            grants += [
                Grant(
                    user_id=user, role=roles[slug], scope_type='journal', scope_id=str(pk),
                    scope=f'{code} - {title}'[:120], note=NOTE,
                )
                for pk, code, title in journals
                if (user, slug, str(pk)) not in held
            ]
    Grant.objects.bulk_create(grants, batch_size=500)


def undo(apps, schema_editor):
    """
    The flags are still there, so only the open grants made here go. Grants made by people stay, and so do
    ended ones, because they are the record of who had access.
    """
    apps.get_model('accounts', 'UserRoleAssignment').objects.filter(
        note=NOTE, assigned_by__isnull=True, revoked_at__isnull=True
    ).exclude(ends_at__lte=timezone.now()).delete()


class Migration(migrations.Migration):

    dependencies = [
        ('accounts', '0007_scoped_role_grants'),
        ('publishing', '0011_division_required'),
    ]

    operations = [migrations.RunPython(move, undo)]
