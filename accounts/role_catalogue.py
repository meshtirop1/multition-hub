"""The places and roles that belong to no single app. Apps add their own in a module of their own."""

from accounts.role_registry import GROUP, register_actions, register_place, register_role

DIVISION_MANAGER = 'division-manager'
MANAGE_DIVISION_ROLES = 'accounts.grant_roles'


def register() -> None:
    # Divisions know nothing about roles, so the place is described here.
    from divisions.models import Division

    register_place('division', label='Division', model=Division)
    register_actions('accounts', {MANAGE_DIVISION_ROLES: 'Appoint the manager of a division.'})
    register_role(
        DIVISION_MANAGER,
        name='Division manager',
        description=(
            'Runs a division: grants the roles of its journals and sees its reports. Opens no papers and takes '
            'no part in decisions about them.'
        ),
        places=('division', GROUP),
        actions=(MANAGE_DIVISION_ROLES,),
        grant_action=MANAGE_DIVISION_ROLES,
    )
