"""
What an AI model package may be, and what stays once people signed for one of its releases. Superusers are no exception.

- The kind of data fits the division (``deployments.kinds``). Asked at every save, so also when one of them changes.
- A package that was used does not cross the line between medical and not medical.
- From the first signature on a release, what the release is known by stays. The linked model version and the checksum
  can then only move to those of a release of this package that passed every gate.
"""

from __future__ import annotations

from django.core.exceptions import ValidationError

from accounts.audit import log_audit_event
from accounts.models import AuditEvent
from deployments import kinds

# What people read when they sign a release.
SIGNED = {
    'division': 'division', 'code': 'code', 'name': 'name', 'modality': 'kind of data', 'artifact_format': 'file format',
}
LINK = {'model_version': 'model version', 'artifact_sha256': 'checksum of the file'}
# A change of one of these is written down with who made it.
WATCHED = (*SIGNED, *LINK, 'release_tag', 'regulatory_stage', 'is_for_sale', 'is_active')

SIGNED_STAYS = (
    'People signed for a release of this package, so this cannot be changed any more. Make a new package instead.'
)
LINK_FOLLOWS_RELEASES = (
    'People signed for a release of this package. Its model version and checksum can only be those of a release of this '
    'package that passed every gate.'
)
USED_STAYS = (
    'This package has licences or results, so it cannot change between medical and not medical. Make a new package.'
)
ONLY_MEDICAL_STAGE = 'This stage is for medical models only.'
NO_EDGE_LICENCE = 'The edge program answers with medical rules, so only a package with a medical kind of data can have a licence.'


class SignedStays(ValidationError):
    """Somebody tried to change what others signed."""


def _attname(model, name: str) -> str:
    return model._meta.get_field(name).attname


def is_signed(package) -> bool:
    """Whether anybody decided on a release of this package, also when the decision was no."""
    return package.releases.filter(decisions__isnull=False).exists()


def changed_fields(package, names=WATCHED) -> list[str]:
    """Which of the fields differ from the database. Empty for a new package."""
    stored = _stored(package)
    return [name for name in names if stored and stored[name] != getattr(package, _attname(type(package), name))]


def _stored(package, *, lock: bool = False) -> dict | None:
    rows = type(package)._base_manager.filter(pk=package.pk)
    return (rows.select_for_update() if lock else rows).values(*WATCHED).first()


def check(package, *, lock: bool = False) -> None:
    """Every ``clean`` and every ``save`` of a package passes here. ``lock`` needs a transaction."""
    stored = _stored(package, lock=lock)
    if problem := kinds.division_problem(package.division, package.modality):
        raise ValidationError({'modality': problem})
    if (
        package.regulatory_stage == package.RegulatoryStage.CLINICAL_ASSISTIVE
        and not kinds.is_medical(package.modality)
    ):
        raise ValidationError({'regulatory_stage': ONLY_MEDICAL_STAGE})
    if stored is None:
        return
    changed = [
        name for name in (*SIGNED, *LINK) if stored[name] != getattr(package, _attname(type(package), name))
    ]
    if not changed:
        return
    if kinds.is_medical(stored['modality']) != kinds.is_medical(package.modality) and (
        package.licenses.exists() or package.inference_jobs.exists()
    ):
        raise ValidationError({'modality': USED_STAYS})
    if not is_signed(package):
        return
    if fixed := [name for name in changed if name in SIGNED]:
        raise SignedStays(dict.fromkeys(fixed, SIGNED_STAYS))
    if not _is_approved_release(package):
        raise SignedStays(dict.fromkeys(changed, LINK_FOLLOWS_RELEASES))


def _is_approved_release(package) -> bool:
    return package.model_version_id is not None and package.releases.filter(
        stage='approved', model_version=package.model_version_id, sha256=package.artifact_sha256.lower()
    ).exists()


def refuse_update(queryset, names) -> None:
    """``QuerySet.update`` does not call ``save``, so what has to be checked cannot go through it."""
    def named(fields):
        return any(name in names or _attname(queryset.model, name) in names for name in fields)

    if named(('division', 'modality', 'regulatory_stage')):
        raise ValidationError('Save each package on its own, so that its division, kind of data and stage are checked.')
    if named((*SIGNED, *LINK)) and queryset.filter(releases__decisions__isnull=False).exists():
        raise SignedStays(SIGNED_STAYS)


def write_down_refusal(package, refusal: SignedStays) -> None:
    log_audit_event(
        action='deployments.signed_change_refused', resource_type='modelpackage', resource_id=str(package.pk),
        outcome=AuditEvent.Outcome.DENIED, metadata={'fields': sorted(refusal.message_dict)},
    )


def write_down_change(package, names: list[str], *, request) -> None:
    if names:
        log_audit_event(
            action='deployments.package_changed', resource_type='modelpackage', resource_id=str(package.pk),
            request=request, metadata={'package': package.code, 'fields': names},
        )


def regulated_problem(division) -> str:
    """Why "regulated" cannot be switched for this division. Asked by ``divisions`` before it saves the change."""
    used = division.model_packages.order_by().values_list('modality', flat=True).distinct()
    if any(kinds.division_problem(division, kind) for kind in used):
        return 'This division has AI model packages whose kind of data would not fit any more. Move or change them first.'
    return ''
