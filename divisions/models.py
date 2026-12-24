from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.urls import reverse

from divisions.addresses import validate_slug_format, validate_slug_not_reserved
from divisions.registry import Module, regulated_checks
from divisions.theme import (
    DivisionTheme,
    tint_is_readable,
    validate_hex_color,
    validate_white_text_contrast,
)


class Division(models.Model):
    """
    A part of Multition with its own address, colours and modules.

    Read divisions through ``divisions.services``, which caches them. A division is not a client
    organization: staff can work across divisions, and data is separated by role.
    """

    class Status(models.TextChoices):
        DRAFT = 'draft', 'Draft (not public)'
        LIVE = 'live', 'Live'

    class Motif(models.TextChoices):
        PLAIN = 'plain', 'Plain, no drawing'
        SIGNAL = 'signal', 'Signal traces'
        FIELD = 'field', 'Field rows and contours'
        ROUTE = 'route', 'Routes and stops'
        TRAIL = 'trail', 'Hills and a trail'

    name = models.CharField(
        max_length=80,
        unique=True,
        help_text='Without the word Multition, for example "Health Tech". Pages add the group name where needed.',
    )
    nav_label = models.CharField('menu label', max_length=24, help_text='Short name for the top menu, for example "Health".')
    slug = models.SlugField(
        'address',
        max_length=40,
        unique=True,
        validators=[validate_slug_format, validate_slug_not_reserved],
        help_text='The division lives at /address/. It cannot change while the division is live.',
    )
    status = models.CharField(
        max_length=12,
        choices=Status.choices,
        default=Status.DRAFT,
        help_text='Visitors see only live divisions. The address of a draft shows "page not found".',
    )
    order = models.PositiveSmallIntegerField(default=10, help_text='Lower numbers come first in menus.')
    is_regulated = models.BooleanField(
        'regulated',
        default=False,
        help_text='Tick when the work needs extra legal or safety controls, such as patient data.',
    )
    color_main = models.CharField(
        'main colour',
        max_length=7,
        validators=[validate_hex_color, validate_white_text_contrast],
        help_text='For example #0B6668. White text on it must be easy to read.',
    )
    color_tint = models.CharField(
        'tint',
        max_length=7,
        validators=[validate_hex_color],
        help_text='A very light version of the main colour, for backgrounds. For example #EAF7F7.',
    )
    motif = models.CharField(
        'picture language',
        max_length=12,
        choices=Motif.choices,
        default=Motif.PLAIN,
        help_text='The kind of line drawing the division pages use.',
    )
    intro = models.CharField(
        'introduction',
        max_length=200,
        blank=True,
        help_text='One sentence for the division\'s panel on the group home page.',
    )
    highlights = models.TextField(
        blank=True,
        help_text='Short points under the introduction, one on each line. List only what the division really offers.',
    )
    manager = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='managed_divisions',
        help_text='The person who runs this division. This does not give them any permission.',
    )

    class Meta:
        ordering = ['order', 'name']

    def __str__(self):
        return self.name

    def clean(self):
        super().clean()
        errors = {}
        if self.pk and self.slug:
            saved = Division.objects.filter(pk=self.pk).values('slug', 'status').first()
            if saved and saved['status'] == self.Status.LIVE and saved['slug'] != self.slug:
                errors['slug'] = 'A live division keeps its address, because other sites link to it.'
        if problem := self.regulated_problem():
            errors['is_regulated'] = problem
        try:
            validate_hex_color(self.color_main)
            validate_white_text_contrast(self.color_main)
            validate_hex_color(self.color_tint)
        except ValidationError:
            pass  # Already reported on the field itself.
        else:
            if not tint_is_readable(self.color_main, self.color_tint):
                errors['color_tint'] = 'Text is too hard to read on this tint. Choose a lighter tint.'
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        if problem := self.regulated_problem():
            raise ValidationError({'is_regulated': problem})
        super().save(*args, **kwargs)

    def regulated_problem(self) -> str:
        """Why "regulated" cannot change now. Other apps have stricter rules for a regulated division."""
        stored = Division.objects.filter(pk=self.pk).values_list('is_regulated', flat=True).first() if self.pk else None
        if stored is None or stored == self.is_regulated:
            return ''
        return next((problem for check in regulated_checks if (problem := check(self))), '')

    def get_absolute_url(self):
        return reverse('divisions:home', kwargs={'division': self.slug})

    @property
    def full_name(self) -> str:
        return f'Multition {self.name}'

    @property
    def highlight_list(self) -> list[str]:
        return [line.strip() for line in self.highlights.splitlines() if line.strip()]

    @property
    def theme(self) -> DivisionTheme:
        return DivisionTheme(self.color_main, self.color_tint, self.motif)


class HomeBlock(models.Model):
    """
    A piece of text on a division's home page. ``divisions.home`` puts the blocks on the page.

    Products, journals and internships themselves come from their own apps; a block only holds the words
    around them.
    """

    class Section(models.TextChoices):
        HERO = 'hero', 'Opening: title and introduction'
        SERVICES = 'services', 'Services: section title'
        SERVICE = 'service', 'Services: one service'
        PRODUCTS = 'products', 'Products: title and text above the list'
        PROMISE = 'promise', 'Promise: privacy or safety'
        JOURNALS = 'journals', 'Journals: title and text beside the open journals'
        PLANNED_JOURNAL = 'planned_journal', 'Journal in preparation'
        INTERNSHIPS = 'internships', 'Internships: title and text'

    division = models.ForeignKey(Division, on_delete=models.CASCADE, related_name='home_blocks')
    section = models.CharField(
        max_length=16,
        choices=Section.choices,
        help_text='Add as many services as you need. Use every other section once.',
    )
    order = models.PositiveSmallIntegerField(default=100, help_text='Lower numbers come first in the list of services.')
    title = models.CharField(max_length=160)
    text = models.TextField(blank=True, help_text='Leave an empty line between paragraphs.')
    note = models.CharField(
        max_length=200,
        blank=True,
        help_text='For a service: a short remark. For a journal in preparation: the name of the journal.',
    )
    button = models.CharField(
        'button text', max_length=40, blank=True, help_text='Leave empty for the usual words. The link is set by the page.'
    )

    class Meta:
        ordering = ['order', 'pk']
        constraints = [
            models.UniqueConstraint(
                fields=['division', 'section'],
                condition=~models.Q(section='service'),
                name='divisions_home_section_once',
                violation_error_message='This section is already on the page. Only services can be added more than once.',
            ),
        ]
        verbose_name = 'home page text'
        verbose_name_plural = 'home page texts'

    def __str__(self):
        return f'{self.get_section_display()}: {self.title}'


class DivisionModule(models.Model):
    """One module switched on for one division. No row means the module is off."""

    division = models.ForeignKey(Division, on_delete=models.CASCADE, related_name='modules')
    module = models.CharField(max_length=16, choices=Module.choices)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['division', 'module'], name='divisions_module_once_per_division'),
        ]

    def __str__(self):
        return f'{self.division}: {self.get_module_display()}'
