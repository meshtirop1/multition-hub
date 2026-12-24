"""
Who may do what with AI releases. Registered with ``accounts.role_registry`` when the app starts.

Each gate is signed by another person. That is a limit and not a role, so it also counts for superusers.
"""

from __future__ import annotations

from django.db.models import Q

from accounts.access import live_grants
from accounts.role_registry import roles, roles_with

OPEN = 'ai_cloud.open_release'
REGISTER = 'ai_cloud.register_release'
TEST = 'ai_cloud.test_release'
APPROVE = 'ai_cloud.approve_release'
SIGN_CLINICAL = 'ai_cloud.sign_clinical'
PUT_TO_USE = 'ai_cloud.put_to_use'
LOOK_AFTER = 'ai_cloud.look_after_release'
OPEN_CONTRACT = 'ai_cloud.open_contract'
PROPOSE_CONTRACT = 'ai_cloud.propose_contract'
APPROVE_CONTRACT = 'ai_cloud.approve_contract'
GRANT_ROLES = 'ai_cloud.grant_roles'
# No role holds this one, so only a superuser appoints clinical signers.
APPOINT = 'ai_cloud.appoint'

ENGINEER = 'ai-model-engineer'
TESTER = 'ai-model-tester'
APPROVER = 'ai-research-lead'
CLINICAL_SIGNER = 'ai-clinical-signer'


def is_person(person, path: str) -> Q:
    """Also the other accounts with the same address: people have separate ones for each portal."""
    rule = Q(**{path: person})
    return rule | Q(**{f'{path}__email__iexact': person.email}) if person.email else rule


def _signed(person, *gates) -> Q:
    from ai_cloud.models import GateDecision

    rows = GateDecision._base_manager.filter(is_person(person, 'person'), gate__in=gates)
    return Q(pk__in=rows.values('release'))


def _had_a_part(person, *paths) -> Q:
    from ai_cloud.models import ModelRelease

    rule = Q()
    for path in paths:
        rule |= is_person(person, path)
    # By key, because a release without a model version would drop out of a plain "not".
    return Q(pk__in=ModelRelease._base_manager.filter(rule).values('pk'))


def release_limits(person, action):
    from ai_cloud.models import GateDecision

    gate = GateDecision.Gate
    makers = ('registered_by', 'model_version__owner', 'model_version__training_run__created_by')
    if action == REGISTER:
        return ~Q(registered_by=person)  # Who brought the file signs for it.
    if action == TEST:
        return _had_a_part(person, *makers)
    if action == APPROVE:
        return _had_a_part(person, *makers) | _signed(person, gate.TESTED)
    if action == SIGN_CLINICAL:
        return _had_a_part(person, *makers) | _signed(person, gate.TESTED, gate.APPROVED)
    if action == PUT_TO_USE:
        return _had_a_part(person, 'registered_by')
    return None


def contract_limits(person, action):
    """Nobody approves an own proposal, not even a superuser or somebody with a second account."""
    return is_person(person, 'proposed_by') if action == APPROVE_CONTRACT else None


def role_of(person, action: str) -> str:
    """The name of the role in which somebody signs, for the record."""
    slugs = roles_with(action)
    held = {grant.role.slug for grant in live_grants(person)} & slugs
    return ', '.join(sorted(roles[slug].name for slug in held)) or 'Superuser without the role'


def register() -> None:
    from accounts.role_catalogue import DIVISION_MANAGER
    from accounts.role_registry import extend_role, register_actions, register_role, register_subject
    from ai_cloud.models import ModelRelease, ReleaseContract
    from deployments.models import ModelPackage

    register_subject(ModelPackage, path='division', place='division')
    register_subject(ModelRelease, path='package__division', place='division', limits=release_limits)
    register_subject(
        ReleaseContract, path='release__package__division', place='division', limits=contract_limits
    )
    register_actions('ai_cloud', {
        OPEN: 'Open the releases of AI models, with who signed what.',
        REGISTER: 'Register a new release and sign for its file.',
        TEST: 'Sign the test of a release that somebody else made.',
        APPROVE: 'Approve a release that others made and tested.',
        SIGN_CLINICAL: 'Sign the clinical part of an approval.',
        PUT_TO_USE: 'Put an approved release to use.',
        LOOK_AFTER: 'Stop a release, and have its file checked again.',
        OPEN_CONTRACT: 'Open the contracts of clients for releases, and their calls. No input or answer is shown.',
        PROPOSE_CONTRACT: 'Propose a contract for a release, and end one.',
        APPROVE_CONTRACT: 'Approve a contract that somebody else proposed.',
        GRANT_ROLES: 'Appoint engineers, testers and approvers of AI models.',
        APPOINT: 'Appoint clinical signers.',
    })
    everybody = {OPEN, LOOK_AFTER}
    with_clients = {OPEN_CONTRACT, PROPOSE_CONTRACT, APPROVE_CONTRACT}
    extend_role(DIVISION_MANAGER, everybody | with_clients | {PUT_TO_USE, GRANT_ROLES})
    for slug, name, action, description, grant_action in (
        (ENGINEER, 'AI model engineer', REGISTER, 'Registers releases of AI models. Never tests or approves them.', GRANT_ROLES),
        (TESTER, 'AI model tester', TEST, 'Tests releases that somebody else made.', GRANT_ROLES),
        (APPROVER, 'AI research lead', APPROVE, 'Approves releases that others made and tested.', GRANT_ROLES),
        (
            CLINICAL_SIGNER, 'AI clinical signer', SIGN_CLINICAL,
            'Signs the clinical part of an approval in a regulated division, as the fourth person.', APPOINT,
        ),
    ):
        register_role(
            slug, name=name, description=description, places=('division',), actions=everybody | {action},
            grant_action=grant_action,
        )
    extend_role(APPROVER, with_clients)
