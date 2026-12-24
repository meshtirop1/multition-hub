"""
Labelling a client's images or texts, with a quality that can be proven.

An ``AnnotationProject`` belongs to one ``services.Engagement``. Its items come in batches, and each item gets one or
two ``Label`` rows from different people. The rules that must never break are database constraints as well:

- an item has at most two places, and every label on it takes one, so there is no room for a third
- a person has one row for an item, so nobody labels it twice
- a person holds one open claim in a project

Nothing in this file is safe to show to an annotator as it is. ``annotation.work`` hands out what they may see.
"""

from __future__ import annotations

import secrets
import uuid

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.db.models import F, Q
from django.utils import timezone

from divisions.theme import validate_hex_color

PLACES = (1, 2)
PERCENT = [MinValueValidator(0), MaxValueValidator(100)]


def _person():
    return models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')


def _percent_check(field: str, name: str, lowest: int = 0):
    return models.CheckConstraint(condition=Q(**{f'{field}__gte': lowest, f'{field}__lte': 100}), name=name)


def random_order() -> int:
    return secrets.randbelow(2**31)


# ------------------------------------------------------------------------------ the project and its guide


class AnnotationProject(models.Model):
    """One labelling job for a client. The name is read by annotators, so it never names the client."""

    class Kind(models.TextChoices):
        BOXES = 'boxes', 'Boxes on an image'
        IMAGE_CLASS = 'image_class', 'One class for an image'
        TEXT_CLASS = 'text_class', 'One class for a text'

    class Safeguard(models.TextChoices):
        """What somebody confirms by name before a batch opens. It follows from the division."""

        DEIDENTIFIED = 'deidentified', 'The data was de-identified before it was uploaded.'
        LOCATION_HIDDEN = 'location_hidden', 'The name and the location of the farm are hidden.'
        FACES_BLURRED = 'faces_blurred', 'Faces and number plates are blurred.'
        NOBODY_NAMED = 'nobody_named', 'No person, address or client can be recognised.'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    engagement = models.ForeignKey('services.Engagement', on_delete=models.PROTECT, related_name='annotation_projects')
    name = models.CharField(
        max_length=80, help_text='Annotators read this name. Do not write the name of the client, a person or a farm.'
    )
    kind = models.CharField(max_length=12, choices=Kind.choices)
    safeguard = models.CharField(max_length=16, choices=Safeguard.choices, editable=False)
    double_share = models.PositiveSmallIntegerField(
        'share labelled twice', default=100, validators=PERCENT,
        help_text='Percent of the items that two people label. It counts for batches that open later.',
    )
    pass_mark = models.PositiveSmallIntegerField(
        default=80, validators=[MinValueValidator(1), MaxValueValidator(100)],
        help_text='Percent an annotator needs in the test, and on known answers during the work.',
    )
    open_to_interns = models.BooleanField(default=False, help_text='A checker looks at every label of an intern.')
    stopped_at = models.DateTimeField(null=True, blank=True, help_text='While it is set nobody labels or decides.')
    stopped_by = _person()
    stop_reason = models.CharField(max_length=300, blank=True, help_text='For staff only.')
    created_by = _person()
    created_at = models.DateTimeField(default=timezone.now, editable=False)

    class Meta:
        verbose_name = 'annotation project'
        ordering = ['-created_at', 'pk']
        constraints = [
            _percent_check('double_share', 'annotation_double_share_percent'),
            _percent_check('pass_mark', 'annotation_pass_mark_percent', 1),
        ]

    def __str__(self):
        return self.name

    @property
    def needs_clinician(self) -> bool:
        return self.safeguard == self.Safeguard.DEIDENTIFIED

    @property
    def shows_images(self) -> bool:
        return self.kind != self.Kind.TEXT_CLASS


class LabelGuide(models.Model):
    """
    One version of the instructions and the labels. Only a draft can be edited.

    Work uses the version the client agreed to. A label keeps the version it was made with.
    """

    class Status(models.TextChoices):
        DRAFT = 'draft', 'Draft'
        WAITING = 'waiting', 'Waiting for the client'
        AGREED = 'agreed', 'Agreed'
        RETURNED = 'returned', 'Changes asked for by the client'
        REPLACED = 'replaced', 'Replaced by a newer version'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    project = models.ForeignKey(AnnotationProject, on_delete=models.PROTECT, related_name='guides')
    version = models.PositiveSmallIntegerField()
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.DRAFT)
    text = models.TextField('instructions', max_length=20000)
    written_by = _person()
    sent_at = models.DateTimeField(null=True, blank=True)
    agreed_by = _person()
    agreed_name = models.CharField(max_length=150, blank=True, help_text='The name the client typed when agreeing.')
    agreed_at = models.DateTimeField(null=True, blank=True)
    client_note = models.TextField(blank=True, max_length=5000)
    created_at = models.DateTimeField(default=timezone.now, editable=False)

    class Meta:
        verbose_name = 'label guide'
        ordering = ['-version']
        constraints = [
            models.UniqueConstraint(fields=['project', 'version'], name='annotation_guide_version_once'),
            *(
                models.UniqueConstraint(
                    fields=['project'], condition=Q(status=status), name=f'annotation_guide_one_{status}'
                )
                for status in ('draft', 'waiting', 'agreed')
            ),
        ]

    def __str__(self):
        return f'{self.project} guide {self.version}'

    def save(self, *args, **kwargs):
        # A second line of defence behind the steps: what a client saw stays as it was.
        if not self._state.adding:
            _refuse_unless_draft(self.pk)
        super().save(*args, **kwargs)


def _refuse_unless_draft(guide_id) -> None:
    status = LabelGuide.objects.filter(pk=guide_id).values_list('status', flat=True).first()
    if status not in (None, LabelGuide.Status.DRAFT):
        raise ValidationError('This version of the guide is closed. Make a new version instead.')


class LabelClass(models.Model):
    """One label of a guide. The code stays the same in every version, so a label can be renamed."""

    guide = models.ForeignKey(LabelGuide, on_delete=models.CASCADE, related_name='classes')
    code = models.SlugField(max_length=50)
    name = models.CharField(max_length=60)
    colour = models.CharField(max_length=7, validators=[validate_hex_color])
    position = models.PositiveSmallIntegerField()

    class Meta:
        verbose_name = 'label name'
        ordering = ['position']
        constraints = [
            models.UniqueConstraint(fields=['guide', field], name=f'annotation_class_{field}_once')
            for field in ('code', 'name', 'colour', 'position')
        ]

    def __str__(self):
        return self.name

    def save(self, *args, **kwargs):
        _refuse_unless_draft(self.guide_id)
        super().save(*args, **kwargs)

    @property
    def key(self) -> str:
        """The number key that chooses this label. Only the first nine have one."""
        return str(self.position) if self.position <= 9 else ''


# ------------------------------------------------------------------------------ batches and items


class Batch(models.Model):
    """A part of the items. Annotators see it only after somebody confirmed the safeguard by name."""

    class Status(models.TextChoices):
        PREPARING = 'preparing', 'Being prepared'
        OPEN = 'open', 'Open for labelling'
        DONE = 'done', 'Labelled'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    project = models.ForeignKey(AnnotationProject, on_delete=models.PROTECT, related_name='batches')
    number = models.PositiveSmallIntegerField()
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PREPARING)
    safeguard_name = models.CharField(max_length=150, blank=True, help_text='The full name of who confirmed it.')
    safeguard_by = _person()
    safeguard_at = models.DateTimeField(null=True, blank=True)
    created_by = _person()
    created_at = models.DateTimeField(default=timezone.now, editable=False)
    opened_at = models.DateTimeField(null=True, blank=True)
    done_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        verbose_name_plural = 'batches'
        ordering = ['number']
        constraints = [
            models.UniqueConstraint(fields=['project', 'number'], name='annotation_batch_number_once'),
            models.CheckConstraint(
                condition=Q(status='preparing') | (Q(safeguard_at__isnull=False) & ~Q(safeguard_name='')),
                name='annotation_batch_opens_after_safeguard',
            ),
        ]

    def __str__(self):
        return f'{self.project}, batch {self.number}'


def item_path(_instance, _filename) -> str:
    """Nothing in the path leads to the client, the project or the item."""
    return f'annotation_items/{secrets.token_hex(1)}/{secrets.token_hex(16)}.enc'


class Item(models.Model):
    """
    One image or text to label: our own clean copy of a file of the client, stored encrypted.

    ``use`` says whether the answer was known before. It is a secret from annotators, except that they know
    when they are taking the test.
    """

    class Use(models.TextChoices):
        WORK = 'work', 'To be labelled'
        TEST = 'test', 'Test before the work'
        HIDDEN = 'hidden', 'Hidden check during the work'

    class Status(models.TextChoices):
        PREPARING = 'preparing', 'Being prepared'
        REFUSED = 'refused', 'Cannot be used'
        OPEN = 'open', 'To be labelled'
        REVIEW = 'review', 'With a checker'
        DONE = 'done', 'Done'
        WITHDRAWN = 'withdrawn', 'Taken out'

    class Settled(models.TextChoices):
        """How the final answer came about."""

        KNOWN = 'known', 'Known before'
        SINGLE = 'single', 'Labelled once'
        AGREED = 'agreed', 'Two people agreed'
        CHECKER = 'checker', 'Decided by a checker'

    class Review(models.TextChoices):
        """Why a checker looks at it."""

        DISAGREE = 'disagree', 'The two answers differ'
        ASKED = 'asked', 'An annotator asked'
        INTERN = 'intern', 'Labelled by an intern'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    project = models.ForeignKey(AnnotationProject, on_delete=models.PROTECT, db_index=False, related_name='items')
    batch = models.ForeignKey(Batch, on_delete=models.PROTECT, db_index=False, related_name='items')
    source = models.ForeignKey('services.ProjectFile', on_delete=models.PROTECT, related_name='annotation_items')
    use = models.CharField(max_length=6, choices=Use.choices, default=Use.WORK)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PREPARING)
    problem = models.CharField(max_length=200, blank=True, help_text='Why it cannot be used, or was taken out.')
    random_order = models.PositiveIntegerField(default=random_order, editable=False)
    labels_wanted = models.PositiveSmallIntegerField(default=2, help_text='How many people label it: one or two.')

    stored = models.FileField(upload_to=item_path, max_length=120, blank=True)
    content_type = models.CharField(max_length=40, blank=True)
    width = models.PositiveIntegerField(default=0)
    height = models.PositiveIntegerField(default=0)
    source_orientation = models.PositiveSmallIntegerField(
        default=1, help_text='The EXIF orientation of the original. Our copy is already turned the right way up.'
    )

    final_answer = models.JSONField(null=True, blank=True)
    final_guide = models.ForeignKey(LabelGuide, on_delete=models.PROTECT, null=True, blank=True, related_name='+')
    settled = models.CharField(max_length=8, choices=Settled.choices, blank=True)
    review_reason = models.CharField(max_length=8, choices=Review.choices, blank=True)
    settled_by = _person()
    settled_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now, editable=False)

    class Meta:
        indexes = [
            models.Index(fields=['batch', 'status'], name='annotation_item_batch_idx'),
            models.Index(
                fields=['project', 'random_order'], condition=Q(status='open'), name='annotation_item_next_idx'
            ),
            models.Index(fields=['project', 'use', 'status'], name='annotation_item_use_idx'),
        ]
        constraints = [
            models.UniqueConstraint(fields=['project', 'source'], name='annotation_item_source_once'),
            models.CheckConstraint(
                condition=Q(labels_wanted__in=PLACES), name='annotation_item_one_or_two_labels'
            ),
            models.CheckConstraint(
                condition=(Q(status='done') & Q(final_answer__isnull=False) & ~Q(settled=''))
                | (~Q(status='done') & Q(final_answer__isnull=True)),
                name='annotation_item_done_with_answer',
            ),
            # An item with a known answer never waits for labels or a checker.
            models.CheckConstraint(
                condition=(Q(use='work') & ~Q(settled='known'))
                | (~Q(use='work') & Q(status='done', settled='known'))
                | (~Q(use='work') & Q(status='withdrawn')),
                name='annotation_item_known_answer',
            ),
        ]

    def __str__(self):
        return f'Item {self.pk}'


# ------------------------------------------------------------------------------ people and their labels


class ClinicianConfirmation(models.Model):
    """
    Somebody put their name under it that a person is a clinician. The system cannot check a licence.

    Without one the role of a clinician decides nothing, see ``annotation.access_rules``. It is never changed.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    project = models.ForeignKey(
        AnnotationProject, on_delete=models.PROTECT, related_name='clinician_confirmations'
    )
    clinician = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name='+')
    statement = models.TextField(help_text='The exact words that were confirmed.')
    confirmed_name = models.CharField(max_length=150, help_text='The full name that was typed.')
    confirmed_by = _person()
    confirmed_at = models.DateTimeField(default=timezone.now, editable=False)

    class Meta:
        ordering = ['-confirmed_at', 'pk']

    def __str__(self):
        return f'Confirmation {self.pk}'


class Annotator(models.Model):
    """How one person stands in one project. The right to label is a role, see ``annotation.access_rules``."""

    class Status(models.TextChoices):
        TESTING = 'testing', 'Taking the test'
        WORKING = 'working', 'Working'
        FAILED = 'failed', 'Did not pass the test'
        PAUSED = 'paused', 'Paused'

    # What the person may not learn from an export of their own data.
    WITHHELD_FROM_EXPORT = frozenset({'pause_note', 'counts_from'})
    WHY_WITHHELD = (
        'Some data about every place in a project is left out: notes for the checkers and dates used to check the '
        'quality of the work. The checks would no longer work if people knew about them. Every record leaves out the '
        'same data, whether there is a note or not.'
    )

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    project = models.ForeignKey(AnnotationProject, on_delete=models.PROTECT, db_index=False, related_name='annotators')
    person = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name='annotation_places')
    status = models.CharField(max_length=8, choices=Status.choices, default=Status.TESTING)
    attempt = models.PositiveSmallIntegerField(default=1, help_text='Which try of the test this is.')
    test_size = models.PositiveSmallIntegerField(default=0, help_text='Items in this try. 0 until it starts.')
    test_score = models.PositiveSmallIntegerField(null=True, blank=True, help_text='Percent in the last try.')
    counts_from = models.DateTimeField(
        null=True, blank=True, help_text='Known answers before this moment no longer count towards a pause.'
    )
    paused_at = models.DateTimeField(null=True, blank=True)
    pause_note = models.CharField(max_length=300, blank=True, help_text='For checkers and managers only.')
    # Refreshed once a night. Numbers that move with each answer would show which items are checks.
    shown_score = models.PositiveSmallIntegerField(null=True, blank=True)
    shown_accepted = models.PositiveIntegerField(default=0)
    shown_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now, editable=False)

    class Meta:
        ordering = ['created_at', 'pk']
        constraints = [
            models.UniqueConstraint(fields=['project', 'person'], name='annotation_annotator_once'),
        ]

    def __str__(self):
        return f'Annotator {self.pk}'


class Label(models.Model):
    """
    One person's work on one item, from the claim to the answer.

    The key of this row, never the key of the item, goes to the browser: two people who compare addresses must
    not find out that they had the same item.
    """

    class Status(models.TextChoices):
        CLAIMED = 'claimed', 'Being labelled'
        SAVED = 'saved', 'Labelled'
        ASKED = 'asked', 'Sent to a checker'
        RELEASED = 'released', 'Given back'

    # In an export, ``place`` alone would show which items had a known answer.
    WITHHELD_FROM_EXPORT = frozenset({'item', 'place', 'known', 'attempt', 'score', 'by_intern'})
    WHY_WITHHELD = (
        'Some data about every label is left out: which item it belongs to, and how it was used and compared to check '
        'the quality of the work. It would show how the checks are done and what other people answered. Every record '
        'leaves out the same data.'
    )

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    item = models.ForeignKey(Item, on_delete=models.PROTECT, db_index=False, related_name='labels')
    annotator = models.ForeignKey(Annotator, on_delete=models.PROTECT, db_index=False, related_name='labels')
    guide = models.ForeignKey(LabelGuide, on_delete=models.PROTECT, related_name='labels')
    known = models.BooleanField(help_text='The item has a known answer, so any number of people may label it.')
    place = models.PositiveSmallIntegerField(null=True, blank=True, help_text='1 or 2. Empty when nothing is held.')
    status = models.CharField(max_length=8, choices=Status.choices, default=Status.CLAIMED)
    claimed_at = models.DateTimeField(default=timezone.now)
    expires_at = models.DateTimeField()
    saved_at = models.DateTimeField(null=True, blank=True)
    answer = models.JSONField(null=True, blank=True)
    note = models.CharField(max_length=500, blank=True, help_text='What the annotator asked the checker.')
    by_intern = models.BooleanField(default=False)
    attempt = models.PositiveSmallIntegerField(null=True, blank=True, help_text='The try of the test it belongs to.')
    score = models.FloatField(null=True, blank=True, help_text='0 to 1, how close it is to the true answer.')

    class Meta:
        indexes = [
            models.Index(fields=['annotator', 'status', '-saved_at'], name='annotation_label_person_idx'),
            models.Index(fields=['expires_at'], condition=Q(status='claimed'), name='annotation_label_expiry_idx'),
        ]
        constraints = [
            models.UniqueConstraint(fields=['item', 'annotator'], name='annotation_label_once_per_person'),
            models.UniqueConstraint(
                fields=['item', 'place'], condition=Q(place__isnull=False), name='annotation_label_place_once'
            ),
            models.UniqueConstraint(
                fields=['annotator'], condition=Q(status='claimed'), name='annotation_label_one_claim'
            ),
            # With the constraint above this leaves no room for a third label. "Not empty" has to be said: a check
            # whose result is unknown, as for an empty place, lets the row through.
            models.CheckConstraint(
                condition=Q(known=False, place__isnull=False, place__in=PLACES) & ~Q(status='released')
                | Q(known=True, place__isnull=True)
                | Q(status='released', place__isnull=True),
                name='annotation_label_takes_a_place',
            ),
            models.CheckConstraint(
                condition=Q(status='saved', answer__isnull=False) | (~Q(status='saved') & Q(answer__isnull=True)),
                name='annotation_label_saved_with_answer',
            ),
            models.CheckConstraint(
                condition=Q(score__isnull=True) | Q(score__gte=0, score__lte=1), name='annotation_label_score_range'
            ),
        ]

    def __str__(self):
        return f'Label {self.pk}'


class Agreement(models.Model):
    """How well two people agree, for one batch or, without a batch, for the whole project. See docs/ANNOTATION.md."""

    class Method(models.TextChoices):
        KAPPA = 'kappa', "Fleiss' kappa"
        BOX_F1 = 'box_f1', 'F1 of matched boxes'

    project = models.ForeignKey(AnnotationProject, on_delete=models.PROTECT, db_index=False, related_name='agreements')
    batch = models.OneToOneField(Batch, on_delete=models.PROTECT, null=True, blank=True, related_name='agreement')
    method = models.CharField(max_length=8, choices=Method.choices)
    items = models.PositiveIntegerField(help_text='Items that two people labelled without a checker.')
    same = models.PositiveIntegerField(help_text='How many of them got the same answer twice.')
    score = models.FloatField(null=True, blank=True, help_text='Empty when it cannot be calculated.')
    calculated_at = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=['project'], condition=Q(batch__isnull=True), name='annotation_agreement_one_for_project'
            ),
            models.CheckConstraint(condition=Q(same__lte=F('items')), name='annotation_agreement_same_within_items'),
        ]
        indexes = [models.Index(fields=['project'], name='annotation_agreement_idx')]

    def __str__(self):
        return f'Agreement of {self.batch or self.project}'


# ------------------------------------------------------------------------------ the result


def result_path(_instance, _filename) -> str:
    return f'annotation_results/{secrets.token_hex(1)}/{secrets.token_hex(16)}.enc'


class Result(models.Model):
    """
    The final answers as one file for the client, made in the background and stored encrypted.

    The client can open it once it belongs to a delivery, until its last day. Then the file is deleted. The answers
    themselves stay, so it can be made again.
    """

    class Format(models.TextChoices):
        COCO = 'coco', 'COCO (JSON)'
        YOLO = 'yolo', 'YOLO (text files)'
        CSV = 'csv', 'CSV (table)'

    class Status(models.TextChoices):
        MAKING = 'making', 'Being made'
        READY = 'ready', 'Ready'
        FAILED = 'failed', 'Could not be made'
        REMOVED = 'removed', 'Deleted after its last day'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    project = models.ForeignKey(AnnotationProject, on_delete=models.PROTECT, db_index=False, related_name='results')
    number = models.PositiveSmallIntegerField()
    batch = models.ForeignKey(
        Batch, on_delete=models.PROTECT, null=True, blank=True, related_name='+',
        help_text='Empty for all finished batches.',
    )
    format = models.CharField(max_length=4, choices=Format.choices)
    status = models.CharField(max_length=8, choices=Status.choices, default=Status.MAKING)
    problem = models.CharField(max_length=200, blank=True)
    ends_on = models.DateField('last day', help_text='After this day the file is deleted.')
    requested_by = _person()
    requested_at = models.DateTimeField(default=timezone.now)
    ready_at = models.DateTimeField(null=True, blank=True)
    stored = models.FileField(upload_to=result_path, max_length=120, blank=True)
    size = models.PositiveBigIntegerField(default=0)
    sha256 = models.CharField(max_length=64, blank=True)
    items = models.PositiveIntegerField(default=0)
    delivery = models.ForeignKey(
        'services.Deliverable', on_delete=models.PROTECT, null=True, blank=True, related_name='+'
    )

    class Meta:
        verbose_name = 'result file'
        ordering = ['-number']
        constraints = [
            models.UniqueConstraint(fields=['project', 'number'], name='annotation_result_number_once'),
            models.CheckConstraint(
                condition=~Q(status='ready') | ~Q(stored=''), name='annotation_result_ready_with_file'
            ),
        ]
        indexes = [
            models.Index(fields=['ends_on'], condition=Q(status='ready'), name='annotation_result_end_idx'),
        ]

    def __str__(self):
        return f'{self.project}, result {self.number}'

    @property
    def can_be_opened(self) -> bool:
        return self.status == self.Status.READY and bool(self.stored) and self.ends_on >= timezone.localdate()
