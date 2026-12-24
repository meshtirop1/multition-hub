from __future__ import annotations

import json

from django import forms
from django.core.validators import RegexValidator

from accounts.access import allowed
from ai_cloud import files, shapes
from ai_cloud.access_rules import PROPOSE_CONTRACT, REGISTER
from ai_cloud.models import ModelRelease, ReleaseContract
from deployments.models import ModelPackage
from divisions.models import Division
from research.models import ModelVersion
from services.states import StepRefused

LABEL = RegexValidator(r'^[0-9A-Za-z][0-9A-Za-z.-]*$', 'Use letters, digits, dots and hyphens, for example 1.2')
SHAPE_HELP = (
    'A list of fields. Types: number, whole, yes_no, choice, table. Example: '
    '[{"name": "age", "type": "whole", "min": 18, "max": 110, "unit": "years"}]'
)


def _look(form) -> None:
    for field in form.fields.values():
        field.widget.attrs.setdefault('class', 'form-control')


class ShapeField(forms.CharField):
    widget = forms.Textarea(attrs={'rows': 8, 'spellcheck': 'false', 'class': 'form-control font-mono'})

    def __init__(self, *, is_output: bool = False, **options):
        self.is_output = is_output
        super().__init__(max_length=20_000, **options)

    def clean(self, value):
        try:
            shape = json.loads(super().clean(value))
            shapes.check_shape(shape, is_output=self.is_output)
        except shapes.ShapeError as problem:
            raise forms.ValidationError(str(problem)) from None
        except (ValueError, RecursionError):
            raise forms.ValidationError('This is not valid JSON.') from None
        return shape


class TestModelForm(forms.Form):
    division = forms.ModelChoiceField(queryset=Division.objects.none())
    label = forms.CharField(max_length=20, validators=[LABEL], help_text='A new one for each release, for example 1.2')

    def __init__(self, *args, person, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['division'].queryset = allowed(person, REGISTER, Division.objects.all())
        _look(self)


class ReleaseForm(forms.ModelForm):
    model_id = forms.CharField(
        label='Model ID in the AI model registry', max_length=60, help_text='As written there, for example table-model'
    )
    model_version = forms.CharField(label='Version in the registry', max_length=32)
    upload = forms.FileField(
        label='Model file', widget=forms.ClearableFileInput(attrs={'accept': '.onnx'}),
        help_text=f'One .onnx file of at most {files.MAX_BYTES // (1024 * 1024)} MB.',
    )
    input_shape = ShapeField(label='Input', help_text=SHAPE_HELP)
    output_shape = ShapeField(
        label='Output', is_output=True,
        help_text='The same types. No field may repeat the name of an input, and there is no free text.',
    )

    field_order = ['package', 'label', 'model_id', 'model_version', 'upload', 'input_shape', 'output_shape']

    class Meta:
        model = ModelRelease
        fields = ['package', 'label', 'notice', 'max_rows', 'time_limit_ms', 'keep_result_hours']
        labels = {
            'notice': 'Intended use', 'max_rows': 'Most rows in one call', 'time_limit_ms': 'Time limit in milliseconds',
            'keep_result_hours': 'Hours to keep an answer',
        }
        help_texts = {
            'label': 'A new one for each release, for example 1.2',
            'notice': 'What it may be used for, and what not. It goes with every answer.',
            'keep_result_hours': 'Encrypted. 0 keeps nothing.',
        }
        widgets = {'notice': forms.Textarea(attrs={'rows': 3})}

    def __init__(self, *args, person, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['label'].validators.append(LABEL)
        self.fields['package'].queryset = allowed(person, REGISTER, ModelPackage.objects.filter(
            artifact_format=ModelPackage.ArtifactFormat.ONNX
        ).exclude(modality=ModelPackage.Modality.TECHNICAL_TEST))
        _look(self)

    def clean_upload(self):
        try:
            return files.take(self.cleaned_data['upload'])
        except StepRefused as refusal:
            raise forms.ValidationError(str(refusal)) from None

    def clean(self):
        data = super().clean()
        if data.get('model_id') and data.get('model_version'):
            found = ModelVersion.objects.filter(model_id=data['model_id'], version=data['model_version'])[:2]
            if len(found) != 1:
                self.add_error('model_version', 'The registry does not have exactly one model with this ID and version.')
            else:
                data['version_row'] = found[0]
        return data

    def _post_clean(self):
        """The service function builds the release. It needs the cleaned values, not a half filled record."""

    def details(self) -> dict:
        names = (*self.Meta.fields, 'input_shape', 'output_shape')
        return {name: self.cleaned_data[name] for name in names if name != 'package'}


class TestedForm(forms.Form):
    result = forms.CharField(
        label='What the test showed', max_length=1800, widget=forms.Textarea(attrs={'rows': 4}),
        help_text='The data, the numbers, and where the full report is. No data about people.',
    )
    groups = forms.CharField(
        label='The same for each group', max_length=1800, widget=forms.Textarea(attrs={'rows': 4}),
        help_text='For people by age, sex, site or device, and for everything else by place, season or type. If there are no groups, write why.',
    )
    gives_nothing_back = forms.BooleanField(label='I checked that no output gives an input back under another name.')

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for name in ('result', 'groups'):
            self.fields[name].widget.attrs['class'] = 'form-control'

    @property
    def evidence(self) -> str:
        data = self.cleaned_data
        return f'Result: {data["result"]}\n\nGroups: {data["groups"]}\n\nNo output gives an input back.'


class EvidenceForm(forms.Form):
    note = forms.CharField(
        label='What your signature rests on', max_length=2000, widget=forms.Textarea(attrs={'rows': 3}),
        help_text='What you looked at, or where it can be found. No data about people.',
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        _look(self)

    @property
    def evidence(self) -> str:
        return self.cleaned_data['note']


class WhyForm(EvidenceForm):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['note'].label = 'Why'
        self.fields['note'].help_text = 'This stays on the page. The release cannot be started again.'


class ReleaseOfPackage(forms.ModelChoiceField):
    def label_from_instance(self, release):
        return f'{release} ({release.package.division.name})'


class ContractForm(forms.ModelForm):
    release = ReleaseOfPackage(
        queryset=ModelRelease.objects.none(), help_text='Only approved releases of the technical test model.'
    )
    client_code = forms.CharField(max_length=40, help_text='Exactly as on the page of the client, for example CLI-LAB-001')

    field_order = ['client_code', 'release', 'first_day', 'last_day', 'calls_each_month']

    class Meta:
        model = ReleaseContract
        fields = ['release', 'first_day', 'last_day', 'calls_each_month']
        help_texts = {
            'last_day': 'This day is still included.',
            'calls_each_month': 'Only answered calls count. After the last one, calls are refused until the next month.',
        }
        widgets = {name: forms.DateInput(attrs={'type': 'date'}, format='%Y-%m-%d') for name in ('first_day', 'last_day')}

    def __init__(self, *args, person, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['release'].queryset = allowed(person, PROPOSE_CONTRACT, ModelRelease.objects.filter(
            is_test=True, stage=ModelRelease.Stage.APPROVED,
            package__modality=ModelPackage.Modality.TECHNICAL_TEST,
        ).select_related('package__division'))
        _look(self)

    def _post_clean(self):
        """The service function builds the contract."""


class ClosingForm(EvidenceForm):
    note = forms.CharField(label='Why', max_length=500, widget=forms.Textarea(attrs={'rows': 3}))
