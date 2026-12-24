"""Place every existing account in the portal it is actually used for."""

from django.db import migrations


def assign_portals(apps, schema_editor):
    User = apps.get_model('accounts', 'User')
    UserRoleAssignment = apps.get_model('accounts', 'UserRoleAssignment')
    AuthorProfile = apps.get_model('publishing', 'AuthorProfile')
    Manuscript = apps.get_model('publishing', 'Manuscript')
    PeerReview = apps.get_model('publishing', 'PeerReview')
    InternshipProfile = apps.get_model('internships', 'InternshipProfile')
    InternshipApplication = apps.get_model('internships', 'InternshipApplication')
    InternshipEnrollment = apps.get_model('internships', 'InternshipEnrollment')

    staff_ids = set(User.objects.filter(is_staff=True).values_list('id', flat=True))
    staff_ids |= set(User.objects.filter(is_superuser=True).values_list('id', flat=True))
    staff_ids |= set(UserRoleAssignment.objects.filter(revoked_at__isnull=True).values_list('user_id', flat=True))

    publishing_active = set(Manuscript.objects.values_list('submitting_author_id', flat=True))
    publishing_active |= set(PeerReview.objects.values_list('reviewer_id', flat=True))
    publishing_active |= set(
        AuthorProfile.objects.filter(is_editor=True).values_list('user_id', flat=True)
    ) | set(AuthorProfile.objects.filter(is_editor_in_chief=True).values_list('user_id', flat=True))
    publishing_active |= set(AuthorProfile.objects.filter(is_reviewer=True).values_list('user_id', flat=True))
    publishing_active |= set(AuthorProfile.objects.filter(is_publisher=True).values_list('user_id', flat=True))

    internship_active = set(InternshipApplication.objects.values_list('applicant_id', flat=True))
    internship_active |= set(InternshipEnrollment.objects.values_list('intern_id', flat=True))
    for flag in ('is_supervisor', 'is_mentor', 'is_recruitment_officer', 'is_coordinator', 'is_director'):
        internship_active |= set(InternshipProfile.objects.filter(**{flag: True}).values_list('user_id', flat=True))

    author_created = dict(AuthorProfile.objects.values_list('user_id', 'created_at'))
    intern_created = dict(InternshipProfile.objects.values_list('user_id', 'updated_at'))

    for user in User.objects.all().only('id'):
        uid = user.id
        if uid in staff_ids:
            portal = 'workspace'
        else:
            pub = uid in publishing_active
            ims = uid in internship_active
            if pub and not ims:
                portal = 'publishing'
            elif ims and not pub:
                portal = 'internships'
            else:
                # Used in both or neither: the portal the person signed up on first wins.
                a, i = author_created.get(uid), intern_created.get(uid)
                if a and (not i or a <= i):
                    portal = 'publishing'
                elif i:
                    portal = 'internships'
                else:
                    portal = 'workspace'
        User.objects.filter(pk=uid).update(portal=portal)


class Migration(migrations.Migration):
    dependencies = [
        ('accounts', '0005_user_portal_and_photo'),
        ('publishing', '0006_author_orcid_verified'),
        ('internships', '0002_application_paystack_reference'),
    ]

    operations = [migrations.RunPython(assign_portals, migrations.RunPython.noop)]
