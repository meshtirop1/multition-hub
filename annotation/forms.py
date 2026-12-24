"""The forms of the manager and of the client. The rules are in the steps, which check everything again."""

from __future__ import annotations

from datetime import timedelta

from django import forms
from django.utils import timezone

from annotation import export
from annotation.access_rules import ANNOTATOR, CHECKER
from annotation.guides import MAX_LABELS
from annotation.models import AnnotationProject, LabelClass, LabelGuide, Result
from annotation.projects import CLINICIAN_STATEMENT
from services.forms import FilesField

# Far apart from each other, also for most people who see fewer colours. A new guide begins with them.
COLOURS = (
    '#D55E00', '#0072B2', '#F0E442', '#009E73', '#CC79A7', '#56B4E9', '#E69F00', '#000000', '#7F3C8D', '#8C564B',
    '#FFFFFF', '#1B4D3E', '#B00020', '#A6D854', '#5C5C5C', '#FFB6C1',
)
FULL_NAME = {'label': 'Your full name', 'max_length': 150}


class _Form(forms.Form):
    """The look of the other forms on the site. Checkboxes keep their own."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            if not isinstance(field.widget, (forms.CheckboxInput, forms.CheckboxSelectMultiple, forms.HiddenInput)):
                field.widget.attrs.setdefault('class', 'form-control')


def _date(**options):
    return forms.DateField(widget=forms.DateInput(attrs={'type': 'date'}, format='%Y-%m-%d'), **options)


def _reason(label: str, longest: int = 300, **options):
    return forms.CharField(label=label, max_length=longest, widget=forms.Textarea(attrs={'rows': 2}), **options)


# ------------------------------------------------------------------------------ the project


def _field(name: str, **options):
    return AnnotationProject._meta.get_field(name).formfield(**options)


class SettingsForm(_Form):
    name = _field('name')
    double_share = _field('double_share', label='Share labelled twice, in percent')
    pass_mark = _field('pass_mark', label='Pass mark, in percent')
    open_to_interns = _field('open_to_interns', label='Interns may label here')


class ProjectForm(SettingsForm):
    kind = forms.ChoiceField(
        label='What is labelled', choices=AnnotationProject.Kind.choices, help_text='This cannot be changed later.'
    )
    field_order = ['name', 'kind']


class StopForm(_Form):
    reason = _reason('Why does the work stop?', help_text='Only staff can read it.')


class MemberForm(_Form):
    email = forms.EmailField(label='Email of the person')
    role = forms.ChoiceField(label='Role', choices=[(ANNOTATOR, 'Annotator'), (CHECKER, 'Checker')])


class ClinicianForm(_Form):
    email = forms.EmailField(label='Email of the clinician')
    agree = forms.BooleanField(label=CLINICIAN_STATEMENT)
    confirmed_name = forms.CharField(
        **FULL_NAME, help_text='We keep your name, the time and the sentence above with this project.'
    )


# ------------------------------------------------------------------------------ the guide


class GuideForm(_Form):
    text = forms.CharField(
        label='Instructions', max_length=LabelGuide._meta.get_field('text').max_length,
        widget=forms.Textarea(attrs={'rows': 12}),
        help_text='What to mark, what to leave out, and what to do in doubt. Do not write the name of the client.',
    )


class LabelForm(_Form):
    name = forms.CharField(label='Name', max_length=LabelClass._meta.get_field('name').max_length, required=False)
    colour = forms.CharField(label='Colour', max_length=7, widget=forms.TextInput(attrs={'type': 'color'}))
    code = forms.CharField(widget=forms.HiddenInput, required=False, max_length=50)

    def __init__(self, *args, position: int = 1, **kwargs):
        super().__init__(*args, **kwargs)
        self.position = position


class _LabelRows(forms.BaseFormSet):
    def get_form_kwargs(self, index):
        return {**super().get_form_kwargs(index), 'position': (index or 0) + 1}

    def add_fields(self, form, index):
        super().add_fields(form, index)
        form.fields['DELETE'].label = 'Take this label out'
        if not (form['code'].value() or form['name'].value()):
            del form.fields['DELETE']  # An empty row is left out anyway.

    def clean(self):
        for form in self.forms:
            data = form.cleaned_data if form.is_valid() else {}
            if data.get('code') and not data.get('name') and not data.get('DELETE'):
                form.add_error('name', 'Write a name, or take the label out.')

    def labels(self) -> list[dict]:
        """The rows with a name, in the order of the number keys."""
        return [
            {key: form.cleaned_data[key] for key in ('name', 'colour', 'code')}
            for form in self.forms if form.cleaned_data.get('name') and not form.cleaned_data.get('DELETE')
        ]


def label_rows(data=None, *, guide: LabelGuide | None = None):
    """The labels of the guide, and some empty rows. Saving the draft gives more of them."""
    rows = [{'name': row.name, 'colour': row.colour, 'code': row.code} for row in guide.classes.all()] if guide else []
    taken = {row['colour'].upper() for row in rows}
    free = [colour for colour in COLOURS if colour not in taken]
    empty = min(max(3, 6 - len(rows)), MAX_LABELS - len(rows))
    rows += [{'name': '', 'colour': free[number % len(free)], 'code': ''} for number in range(empty)]
    factory = forms.formset_factory(
        LabelForm, formset=_LabelRows, extra=0, can_delete=True, max_num=MAX_LABELS, validate_max=True
    )
    return factory(data, initial=rows, prefix='labels')


# ------------------------------------------------------------------------------ batches


class ItemUploadForm(_Form):
    """The same field and the same checks as in the client space, for the types that can become items."""

    files = FilesField(label='Files')

    def __init__(self, *args, project: AnnotationProject, **kwargs):
        super().__init__(*args, **kwargs)
        self.endings = ('.jpg', '.jpeg', '.png') if project.shows_images else ('.txt',)
        self.fields['files'].widget.attrs['accept'] = ','.join(self.endings)
        self.fields['files'].help_text = (
            f'Up to 10 files at once, 25 MB together. Types: {", ".join(self.endings)}. They are checked for malware first.'
        )

    def clean_files(self):
        files = self.cleaned_data['files']
        if any(not (file.name or '').lower().endswith(self.endings) for file in files):
            raise forms.ValidationError(f'Only these types can be labelled here: {", ".join(self.endings)}.')
        return files


class SafeguardForm(_Form):
    agree = forms.BooleanField()
    full_name = forms.CharField(**FULL_NAME)

    def __init__(self, *args, project: AnnotationProject, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['agree'].label = f'I looked at the items of this batch. {project.get_safeguard_display()}'


class CloseForm(_Form):
    reason = _reason('Why does it close early?', 200)


class WithdrawForm(_Form):
    reason = _reason('Why is it taken out?', 200, help_text='For example: a face can be seen. Only staff can read it.')


# ------------------------------------------------------------------------------ results


def _tomorrow() -> str:
    return (timezone.localdate() + timedelta(days=1)).isoformat()


class LastDayForm(_Form):
    ends_on = _date(label='Last day', help_text='After this day the file is deleted. It can be made again.')

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['ends_on'].widget.attrs['min'] = _tomorrow()


class ResultForm(LastDayForm):
    file_format = forms.ChoiceField(label='Format')
    batch = forms.ModelChoiceField(
        None, label='Batch', required=False, empty_label='All finished batches', blank=True
    )
    field_order = ['file_format', 'batch', 'ends_on']

    def __init__(self, *args, project: AnnotationProject, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['file_format'].choices = [
            (value, Result.Format(value).label) for value in export.formats_for(project.kind)
        ]
        self.fields['batch'].queryset = project.batches.filter(status='done').select_related('project')
        self.fields['batch'].label_from_instance = lambda batch: f'Batch {batch.number}'


class DeliverForm(_Form):
    milestone = forms.ModelChoiceField(None, label='Milestone', empty_label=None)
    results = forms.ModelMultipleChoiceField(None, label='Files', widget=forms.CheckboxSelectMultiple)
    note = forms.CharField(
        label='What do you deliver?', max_length=4000, widget=forms.Textarea(attrs={'rows': 3}),
        help_text='The client reads this. The page and the last day of the files are added.',
    )

    def __init__(self, *args, project: AnnotationProject, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['milestone'].queryset = project.engagement.milestones.filter(status__in=('planned', 'changes'))
        self.fields['milestone'].label_from_instance = lambda row: f'{row.position}. {row.title}'
        self.fields['results'].queryset = project.results.filter(
            status=Result.Status.READY, delivery__isnull=True, ends_on__gte=timezone.localdate()
        )
        self.fields['results'].label_from_instance = lambda row: (
            f'File {row.number}: {row.get_format_display()}, {row.items} items'
        )


# ------------------------------------------------------------------------------ the client


class AgreeForm(_Form):
    agree = forms.BooleanField(label='I read this version, and I may agree to it for my organization.')
    full_name = forms.CharField(**FULL_NAME)


class ChangesForm(_Form):
    note = forms.CharField(label='What should change?', max_length=5000, widget=forms.Textarea(attrs={'rows': 4}))
