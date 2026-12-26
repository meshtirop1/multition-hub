import secrets
import uuid
from datetime import timedelta

from django.contrib.auth.models import AbstractBaseUser, BaseUserManager, PermissionsMixin
from django.db import models
from django.utils import timezone

from accounts.portals import PORTAL_CHOICES, WORKSPACE
from multition.plain_text import refuse_control_characters

PARTNER_ROLE = 'clinical-validation-partner'
INVITATION_DAYS = 7


def profile_photo_path(instance, filename):
    return f'profiles/photos/{instance.pk}/{secrets.token_hex(8)}.jpg'


class UserManager(BaseUserManager):
    def create_user(self, email, password=None, **extra_fields):
        if not email:
            raise ValueError('Users must have an email address.')
        email = self.normalize_email(email).lower()
        # Accounts created by staff, invitations, seeds and management commands are trusted as verified.
        # Self-service sign-up passes email_verified=False and must confirm the address by email.
        if extra_fields.pop('email_verified', True):
            extra_fields.setdefault('email_verified_at', timezone.now())
        user = self.model(email=email, **extra_fields)
        if password:
            user.set_password(password)
        else:
            user.set_unusable_password()
        user.save(using=self._db)
        return user

    def create_superuser(self, email, password=None, **extra_fields):
        extra_fields.setdefault('is_staff', True)
        extra_fields.setdefault('is_superuser', True)
        extra_fields.setdefault('is_active', True)

        if not extra_fields.get('is_staff'):
            raise ValueError('Superuser must have is_staff=True.')
        if not extra_fields.get('is_superuser'):
            raise ValueError('Superuser must have is_superuser=True.')
        return self.create_user(email, password, **extra_fields)


class User(AbstractBaseUser, PermissionsMixin):
    """Email-authenticated user for Multition Workspace and Research Platform."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    email = models.EmailField(unique=True)
    full_name = models.CharField(max_length=150, blank=True, validators=[refuse_control_characters])
    is_active = models.BooleanField(default=True)
    is_staff = models.BooleanField(default=False)
    mfa_enabled = models.BooleanField(
        default=False,
        help_text='Indicates whether RFC 6238 TOTP MFA has been enrolled for this account.',
    )
    totp_secret = models.CharField(
        max_length=64,
        blank=True,
        help_text='Base32-encoded TOTP secret for authenticator app verification.',
    )
    mfa_recovery_hashes = models.JSONField(
        default=list,
        blank=True,
        help_text='Salted hashes of unused single-use MFA recovery codes.',
    )
    mfa_enrolled_at = models.DateTimeField(null=True, blank=True)
    invitation_token = models.CharField(max_length=64, blank=True, db_index=True)
    invited_at = models.DateTimeField(null=True, blank=True)
    invitation_accepted_at = models.DateTimeField(null=True, blank=True)
    date_joined = models.DateTimeField(default=timezone.now)
    email_verified_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text='When the user proved they control this email address. Empty means unverified.',
    )
    portal = models.CharField(
        max_length=20,
        choices=PORTAL_CHOICES,
        default=WORKSPACE,
        db_index=True,
        help_text=(
            'The portal this account belongs to. Publishing and internship accounts can only sign in to their '
            'own portal; staff accounts can sign in to every portal, one session per portal.'
        ),
    )
    profile_photo = models.ImageField(
        upload_to=profile_photo_path,
        blank=True,
        help_text='Square profile picture, re-encoded on upload so camera metadata (such as location) is removed.',
    )

    objects = UserManager()

    USERNAME_FIELD = 'email'
    REQUIRED_FIELDS = ['full_name']

    class Meta:
        ordering = ['email']

    def __str__(self):
        return self.full_name or self.email

    def generate_invitation(self):
        self.invitation_token = secrets.token_urlsafe(32)
        self.invited_at = timezone.now()
        self.save(update_fields=['invitation_token', 'invited_at'])
        return self.invitation_token

    @property
    def invitation_is_open(self) -> bool:
        return bool(
            self.invitation_token and self.invited_at and not self.invitation_accepted_at
            and timezone.now() < self.invited_at + timedelta(days=INVITATION_DAYS)
        )

    @property
    def can_be_invited_again(self) -> bool:
        """Somebody was invited and never chose a password."""
        return bool(
            self.is_active and self.invitation_token and not self.invitation_accepted_at
            and not self.has_usable_password() and not self.is_staff and not self.is_superuser
        )

    @property
    def active_roles(self):
        """
        Workspace roles: those granted for the whole group.

        The ``can_*`` switches on a role say nothing about a place, so a role granted for one journal or
        division never turns them on. Ask ``accounts.access.can`` about records that belong to a place.
        """
        from accounts.role_registry import roles

        return Role.objects.filter(
            pk__in=UserRoleAssignment.objects.live().filter(user=self, scope_type='group').values('role')
        ).exclude(slug__in=roles)  # What those allow is in code. A switch on their row means nothing.

    @property
    def is_email_verified(self) -> bool:
        return self.email_verified_at is not None

    @property
    def has_totp_enrolled(self) -> bool:
        return bool(self.mfa_enabled and self.totp_secret)

    @property
    def is_privileged(self) -> bool:
        if self.is_superuser or self.is_staff:
            return True
        return self.active_roles.filter(
            models.Q(can_manage_users=True)
            | models.Q(can_access_finance=True)
            | models.Q(can_approve_expenses=True)
            | models.Q(can_view_audit_logs=True)
            | models.Q(can_access_restricted_documents=True)
            | models.Q(can_restore_backups=True)
        ).exists()

    @property
    def is_partner_only(self) -> bool:
        """
        True if the user is an external partner or belongs to a client, and has no internal role.

        A client role counts by itself, however it was granted, and somebody who was only ever a client stays
        outside after the role has ended.
        """
        if self.is_superuser or self.is_staff:
            return False
        roles = list(self.active_roles)
        if roles:
            return all(r.can_access_partner_portal and r.slug == PARTNER_ROLE for r in roles)
        if self.portal != WORKSPACE:
            return False  # These accounts never open the workspace, see ``accounts.portals``.
        from accounts.access import live_grants
        from accounts.role_registry import roles as registered

        outside = {PARTNER_ROLE, *(spec.slug for spec in registered.values() if spec.outside)}
        held = {grant.role.slug for grant in live_grants(self)} or set(
            self.role_assignments.values_list('role__slug', flat=True)
        )
        return bool(held) and held <= outside

    def has_workspace_permission(self, perm_field: str) -> bool:
        if not self.is_active:
            return False
        if self.is_superuser:
            return True
        return self.active_roles.filter(**{perm_field: True}).exists()


class Role(models.Model):
    """RBAC role definition matching Section 6.2 of the Multition Software Plan."""

    slug = models.SlugField(max_length=64, unique=True)
    name = models.CharField(max_length=100, unique=True)
    description = models.TextField(blank=True)

    # Granular module permissions
    can_manage_users = models.BooleanField(default=False)
    can_manage_directory = models.BooleanField(default=False)
    can_manage_projects = models.BooleanField(default=False)
    can_approve_projects = models.BooleanField(default=False)
    can_manage_documents = models.BooleanField(default=False)
    can_approve_documents = models.BooleanField(default=False)
    can_access_restricted_documents = models.BooleanField(default=False)
    can_access_research = models.BooleanField(default=False)
    can_manage_research = models.BooleanField(default=False)
    can_manage_inquiries = models.BooleanField(default=False)
    can_manage_recruitment = models.BooleanField(default=False)
    can_access_finance = models.BooleanField(default=False)
    can_approve_expenses = models.BooleanField(default=False)
    can_view_audit_logs = models.BooleanField(default=False)
    can_access_partner_portal = models.BooleanField(default=False)
    can_restore_backups = models.BooleanField(default=False)

    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['name']

    def __str__(self):
        return self.name


class RoleGrantQuerySet(models.QuerySet):
    def not_ended(self):
        """Live grants and grants that start later."""
        return self.filter(revoked_at__isnull=True).exclude(ends_at__lte=timezone.now())

    def live(self):
        return self.not_ended().exclude(starts_at__gt=timezone.now())


class UserRoleAssignment(models.Model):
    """
    One role granted to one person for one place, kept after it ends for accountability.

    ``scope_type`` and ``scope_id`` name the place: a kind from ``accounts.role_registry`` and the key of
    the record. Grant, change and end grants through ``accounts.role_services``, which records who did it.
    """

    WITHHELD_FROM_EXPORT = frozenset({'note'})
    WHY_WITHHELD = 'Notes of the staff member who gave the role are left out, because they can name other people.'

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name='role_assignments')
    role = models.ForeignKey(Role, on_delete=models.PROTECT, related_name='assignments')
    scope_type = models.CharField(
        'kind of place',
        max_length=20,
        default='group',
        help_text='What the role is granted for: the whole group, a division, a journal and so on.',
    )
    scope_id = models.CharField(
        'place', max_length=64, blank=True, help_text='The key of that record. Empty for the whole group.'
    )
    scope = models.CharField(
        'place name',
        max_length=120,
        default='organization',
        help_text='A name or note for people to read. It gives no access by itself.',
    )
    starts_at = models.DateTimeField('starts', null=True, blank=True, help_text='Empty means at once.')
    ends_at = models.DateTimeField('ends', null=True, blank=True, help_text='Empty means until someone ends it.')
    assigned_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='granted_role_assignments',
    )
    assigned_at = models.DateTimeField(auto_now_add=True)
    revoked_at = models.DateTimeField(null=True, blank=True)
    revoked_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='revoked_role_assignments',
    )
    note = models.CharField(max_length=300, blank=True, help_text='Why the role was granted or ended.')

    objects = RoleGrantQuerySet.as_manager()

    class Meta:
        ordering = ['-assigned_at']
        verbose_name = 'role grant'
        verbose_name_plural = 'role grants'
        indexes = [
            models.Index(fields=['user', 'revoked_at'], name='accounts_grant_user_idx'),
            models.Index(fields=['scope_type', 'scope_id'], name='accounts_grant_place_idx'),
        ]
        constraints = [
            models.CheckConstraint(
                condition=(models.Q(scope_type='group') & models.Q(scope_id=''))
                | (~models.Q(scope_type='group') & ~models.Q(scope_id='')),
                name='accounts_grant_names_its_place',
            ),
            models.CheckConstraint(
                condition=models.Q(starts_at__isnull=True)
                | models.Q(ends_at__isnull=True)
                | models.Q(ends_at__gt=models.F('starts_at')),
                name='accounts_grant_ends_after_start',
            ),
            # Older workspace grants can exist twice, so only grants for a place are held to this.
            models.UniqueConstraint(
                fields=['user', 'role', 'scope_type', 'scope_id'],
                condition=models.Q(revoked_at__isnull=True) & ~models.Q(scope_type='group'),
                name='accounts_grant_once_per_place',
            ),
        ]

    def __str__(self):
        return f'{self.user.email} -> {self.role.name} ({self.status})'

    def is_live_at(self, moment) -> bool:
        return (
            self.revoked_at is None
            and (self.starts_at is None or self.starts_at <= moment)
            and (self.ends_at is None or self.ends_at > moment)
        )

    @property
    def status(self) -> str:
        now = timezone.now()
        if self.revoked_at:
            return 'revoked'
        if self.ends_at and self.ends_at <= now:
            return 'expired'
        return 'active' if self.is_live_at(now) else 'not started'


class AuditEvent(models.Model):
    """Security and operational audit log (Section 10.1 & 11.1)."""

    WITHHELD_FROM_EXPORT = frozenset({'metadata'})
    WHY_WITHHELD = 'The technical details of each act are left out, because they can name other people.'

    class Outcome(models.TextChoices):
        SUCCESS = 'success', 'Success'
        DENIED = 'denied', 'Denied'
        FAILURE = 'failure', 'Failure'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    actor = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='audit_events',
    )
    actor_email = models.CharField(max_length=255, blank=True)
    action = models.CharField(max_length=120, db_index=True)
    resource_type = models.CharField(max_length=100, db_index=True)
    resource_id = models.CharField(max_length=100, blank=True)
    outcome = models.CharField(max_length=16, choices=Outcome.choices, default=Outcome.SUCCESS)
    request_id = models.CharField(max_length=64, blank=True, db_index=True)
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    metadata = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['action', 'created_at']),
            models.Index(fields=['resource_type', 'resource_id']),
        ]

    def __str__(self):
        return f'[{self.created_at:%Y-%m-%d %H:%M}] {self.action} ({self.outcome})'
