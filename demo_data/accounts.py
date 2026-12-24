"""
Demo accounts: one or more per role, all on the reserved ``demo.multition.test`` domain.

Passwords are never stored in the repository. The command takes one from ``--password`` or the
``DEMO_SEED_PASSWORD`` environment variable, or generates a random one and prints it once. An
existing account keeps its password unless ``--reset-passwords`` is passed.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from accounts.models import User
from demo_data.runner import DEMO_DOMAIN


@dataclass(frozen=True)
class DemoAccount:
    key: str
    local_part: str
    full_name: str
    area: str
    role: str
    author_profile: dict = field(default_factory=dict)
    ims_profile: dict = field(default_factory=dict)
    user_fields: dict = field(default_factory=dict)
    journal_roles: tuple[str, ...] = ()
    group_roles: tuple[str, ...] = ()
    # The scenario makes this account by an invitation, as for a real client. Here it is only looked up.
    invited: bool = False

    @property
    def email(self) -> str:
        return f"{self.local_part}@{DEMO_DOMAIN}"

    @property
    def portal(self) -> str:
        """Publishing and internship accounts belong to their own portal; everyone else is staff."""
        from accounts.portals import INTERNSHIPS, PUBLISHING, WORKSPACE

        return {"Publishing": PUBLISHING, "Internships": INTERNSHIPS}.get(self.area, WORKSPACE)


PUBLISHING_ACCOUNTS = [
    DemoAccount(
        "author",
        "amani.otieno",
        "Dr. Amani Otieno",
        "Publishing",
        "Author",
        author_profile={
            "affiliation": "University of Nairobi",
            "department": "Department of Clinical Medicine",
            "city": "Nairobi",
            "country": "Kenya",
        },
    ),
    DemoAccount(
        "author2",
        "kwame.mensah",
        "Dr. Kwame Mensah",
        "Publishing",
        "Author",
        author_profile={
            "affiliation": "Korle Bu Teaching Hospital",
            "department": "Cardiology",
            "city": "Accra",
            "country": "Ghana",
        },
    ),
    DemoAccount(
        "author3",
        "zawadi.kimaro",
        "Zawadi Kimaro",
        "Publishing",
        "Author (student)",
        author_profile={
            "affiliation": "Muhimbili University of Health and Allied Sciences",
            "department": "Biomedical Engineering",
            "city": "Dar es Salaam",
            "country": "Tanzania",
        },
    ),
    DemoAccount(
        "reviewer",
        "grace.wanjiru",
        "Dr. Grace Wanjiru",
        "Publishing",
        "Peer reviewer",
        journal_roles=("publishing-reviewer",),
        author_profile={
            "affiliation": "Kenyatta National Hospital",
            "reviewer_expertise": "ECG interpretation, arrhythmia, clinical validation",
        },
    ),
    DemoAccount(
        "reviewer2",
        "peter.kamau",
        "Dr. Peter Kamau",
        "Publishing",
        "Peer reviewer",
        journal_roles=("publishing-reviewer",),
        author_profile={
            "affiliation": "Aga Khan University Hospital",
            "reviewer_expertise": "Diabetes, continuous glucose monitoring, biostatistics",
        },
    ),
    DemoAccount(
        "reviewer3",
        "aisha.bello",
        "Dr. Aisha Bello",
        "Publishing",
        "Peer reviewer",
        journal_roles=("publishing-reviewer",),
        author_profile={
            "affiliation": "Lagos University Teaching Hospital",
            "reviewer_expertise": "Medical imaging, model calibration, fairness",
        },
    ),
    DemoAccount(
        "editor",
        "esther.mwangi",
        "Prof. Esther Mwangi",
        "Publishing",
        "Handling editor",
        author_profile={"affiliation": "Multition Editorial Board"},
        journal_roles=("publishing-editor",),
    ),
    DemoAccount(
        "eic",
        "samuel.okello",
        "Prof. Samuel Okello",
        "Publishing",
        "Editor-in-chief",
        author_profile={"affiliation": "Multition Editorial Board"},
        journal_roles=("publishing-editor-in-chief",),
    ),
    DemoAccount(
        "publisher",
        "john.ouma",
        "John Ouma",
        "Publishing",
        "Publisher (production)",
        author_profile={"affiliation": "Multition Academic Press"},
        journal_roles=("publishing-production-editor",),
    ),
]

INTERNSHIP_ACCOUNTS = [
    DemoAccount(
        "recruiter",
        "faith.achieng",
        "Faith Achieng",
        "Internships",
        "Recruitment officer",
        ims_profile={"is_recruitment_officer": True},
    ),
    DemoAccount(
        "supervisor",
        "brian.kiprop",
        "Dr. Brian Kiprop",
        "Internships",
        "Supervisor",
        ims_profile={"is_supervisor": True},
    ),
    DemoAccount(
        "mentor",
        "mercy.njeri",
        "Mercy Njeri",
        "Internships",
        "Mentor",
        ims_profile={"is_mentor": True},
    ),
    DemoAccount(
        "coordinator",
        "daniel.mutua",
        "Daniel Mutua",
        "Internships",
        "Programme coordinator",
        ims_profile={"is_coordinator": True},
    ),
    DemoAccount(
        "director",
        "ruth.wambui",
        "Dr. Ruth Wambui",
        "Internships",
        "Programme director",
        ims_profile={"is_coordinator": True, "is_director": True},
    ),
    DemoAccount(
        "intern_active",
        "wanjiku.chebet",
        "Wanjiku Chebet",
        "Internships",
        "Intern (active)",
    ),
    DemoAccount(
        "intern_onboarding",
        "tendai.moyo",
        "Tendai Moyo",
        "Internships",
        "Intern (onboarding)",
    ),
    DemoAccount(
        "intern_alumni",
        "yusuf.abdi",
        "Yusuf Abdi",
        "Internships",
        "Alumnus (certified)",
    ),
    DemoAccount(
        "applicant_paid",
        "neema.laizer",
        "Neema Laizer",
        "Internships",
        "Applicant (fee paid, in review)",
    ),
    DemoAccount(
        "applicant_unpaid",
        "kofi.asante",
        "Kofi Asante",
        "Internships",
        "Applicant (fee unpaid)",
    ),
    DemoAccount(
        "applicant_draft",
        "halima.said",
        "Halima Said",
        "Internships",
        "Applicant (draft)",
    ),
    DemoAccount(
        "applicant_interview",
        "joseph.mwale",
        "Joseph Mwale",
        "Internships",
        "Applicant (interview booked)",
    ),
    DemoAccount(
        "applicant_offer",
        "esi.boateng",
        "Esi Boateng",
        "Internships",
        "Applicant (offer pending)",
    ),
    DemoAccount(
        "applicant_rejected",
        "musa.diallo",
        "Musa Diallo",
        "Internships",
        "Applicant (not selected)",
    ),
    DemoAccount(
        "applicant_withdrawn",
        "amina.yusuf",
        "Amina Yusuf",
        "Internships",
        "Applicant (withdrew)",
    ),
]


def all_accounts() -> list[DemoAccount]:
    from demo_data.scenarios.annotation import ANNOTATION_ACCOUNTS
    from demo_data.scenarios.services import SERVICES_ACCOUNTS
    from demo_data.scenarios.staff import STAFF_ACCOUNTS

    return [*STAFF_ACCOUNTS, *SERVICES_ACCOUNTS, *ANNOTATION_ACCOUNTS, *PUBLISHING_ACCOUNTS, *INTERNSHIP_ACCOUNTS]


# Accounts created by ``seed_multition --demo``. The demo seed creates them with the same password as
# every other demo account, so one password works everywhere. Real people's accounts are never listed
# here and never touched.
LEGACY_SEED_EMAILS = (
    "admin@multitionhealth.com",
    "research@multitionhealth.com",
    "partner@demo-hospital.org",
    "editorial-seed@multitionhealth.com",  # seed_publishing creates it without a usable password
)


def align_legacy_seed_passwords(ctx, *, reset_passwords: bool) -> int:
    """Give the older seed accounts the demo password if they have none, or all of them on request."""
    changed = 0
    for user in User.objects.filter(email__in=LEGACY_SEED_EMAILS):
        no_password = not user.password or not user.has_usable_password()
        if reset_passwords or no_password:
            user.set_password(ctx.password)
            user.save(update_fields=["password"])
            changed += 1
    return changed


def grant_demo_roles(user, spec: DemoAccount) -> None:
    """Journal roles count in every demo journal. A role someone already holds stays as it is."""
    from accounts.models import UserRoleAssignment
    from accounts.role_services import grant_role
    from publishing.models import Journal

    held = set(
        UserRoleAssignment.objects.not_ended().filter(user=user).values_list("role__slug", "scope_id")
    )
    wanted = [(slug, None) for slug in spec.group_roles]
    if spec.journal_roles:
        wanted += [(slug, journal) for journal in Journal.objects.all() for slug in spec.journal_roles]
    for slug, place in wanted:
        if (slug, str(place.pk) if place else "") not in held:
            grant_role(user, slug, place, note="Demo data.")


def ensure_accounts(ctx, accounts: list[DemoAccount], *, reset_passwords: bool) -> int:
    """Create or refresh every demo account and its portal profile. Returns how many were created."""
    from internships.models import InternshipProfile
    from publishing.models import AuthorProfile

    created_count = 0
    for spec in accounts:
        user = User.objects.filter(email=spec.email).first()
        if user is None and spec.invited:
            continue
        if user is None:
            user = User.objects.create_user(
                email=spec.email,
                password=ctx.password,
                full_name=spec.full_name,
                portal=spec.portal,
                **spec.user_fields,
            )
            created_count += 1
        else:
            changed = []
            if user.portal != spec.portal:
                user.portal = spec.portal
                changed.append("portal")
            for name, value in spec.user_fields.items():
                if getattr(user, name) != value:
                    setattr(user, name, value)
                    changed.append(name)
            if reset_passwords:
                user.set_password(ctx.password)
                changed.append("password")
            if changed:
                user.save()
        if spec.author_profile:
            AuthorProfile.objects.update_or_create(
                user=user, defaults=spec.author_profile
            )
        grant_demo_roles(user, spec)
        if spec.ims_profile:
            InternshipProfile.objects.update_or_create(
                user=user, defaults=spec.ims_profile
            )
        if spec.key in DEMO_PHOTO_KEYS and not user.profile_photo:
            give_demo_photo(user)
        ctx.users[spec.key] = user
    return created_count


# Accounts that get a generated profile picture, so pages show both pictures and initials.
DEMO_PHOTO_KEYS = {"author", "author2", "editor", "intern_active", "intern_alumni", "supervisor", "ceo"}

_PHOTO_COLOURS = [(155, 45, 48), (31, 122, 90), (22, 32, 43), (176, 120, 38), (64, 84, 160), (120, 60, 120)]


def give_demo_photo(user) -> None:
    """A plain generated portrait card (initials on colour), stored like a real upload."""
    import io

    from PIL import Image, ImageDraw, ImageFont

    from accounts.profile_media import initials, process_profile_photo

    colour = _PHOTO_COLOURS[sum(map(ord, user.email)) % len(_PHOTO_COLOURS)]
    image = Image.new("RGB", (600, 600), colour)
    draw = ImageDraw.Draw(image)
    try:
        font = ImageFont.load_default(size=220)
    except TypeError:  # Pillow before 10.1 has no sized default font
        font = ImageFont.load_default()
    text = initials(user.full_name)
    box = draw.textbbox((0, 0), text, font=font)
    draw.text(((600 - (box[2] - box[0])) / 2 - box[0], (600 - (box[3] - box[1])) / 2 - box[1]), text, fill=(255, 255, 255), font=font)
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    buffer.seek(0)
    user.profile_photo.save("photo.jpg", process_profile_photo(buffer), save=False)
    user.save(update_fields=["profile_photo"])
