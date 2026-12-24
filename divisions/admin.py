from django import forms
from django.contrib import admin
from django.core.exceptions import ValidationError
from django.utils.html import format_html

from accounts.audit import log_audit_event
from divisions.models import Division, HomeBlock
from divisions.registry import Module
from divisions.services import set_division_modules
from divisions.theme import HEX_COLOR


class DivisionForm(forms.ModelForm):
    modules = forms.MultipleChoiceField(
        label='Switched-on modules',
        choices=Module.choices,
        required=False,
        widget=forms.CheckboxSelectMultiple,
        initial=Module.values,
        help_text='A module with nothing published stays hidden, so it is safe to leave them all on.',
    )

    class Meta:
        model = Division
        fields = '__all__'

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance.pk:
            self.initial['modules'] = list(self.instance.modules.values_list('module', flat=True))


class HomeBlockFormSet(forms.BaseInlineFormSet):
    def clean(self):
        super().clean()
        seen = set()
        for form in self.forms:
            values = getattr(form, 'cleaned_data', None) or {}
            section = values.get('section')
            if not section or values.get('DELETE') or section == HomeBlock.Section.SERVICE:
                continue
            if section in seen:
                label = HomeBlock.Section(section).label
                raise ValidationError(f'"{label}" is there twice. Only services can be added more than once.')
            seen.add(section)


class HomeBlockInline(admin.StackedInline):
    model = HomeBlock
    formset = HomeBlockFormSet
    extra = 0
    classes = ('collapse',)
    fields = (('section', 'order'), 'title', 'text', 'note', 'button')


@admin.register(Division)
class DivisionAdmin(admin.ModelAdmin):
    form = DivisionForm
    inlines = (HomeBlockInline,)
    list_display = ('name', 'address', 'status', 'order', 'is_regulated', 'colours', 'manager')
    list_filter = ('status', 'is_regulated')
    list_select_related = ('manager',)
    search_fields = ('name', 'nav_label', 'slug')
    autocomplete_fields = ('manager',)
    fieldsets = (
        ('Name and address', {'fields': ('name', 'nav_label', 'slug', 'status', 'order')}),
        ('Group home page', {'fields': ('intro', 'highlights')}),
        ('Colours and pictures', {'fields': ('color_main', 'color_tint', 'motif')}),
        ('Modules', {'fields': ('modules',)}),
        ('Management', {
            'fields': ('manager', 'is_regulated'),
            'description': (
                'A regulated division lists only AI models that work on medical data, and a clinical signer signs each '
                'of their releases. Every other division lists no medical AI model.'
            ),
        }),
    )

    def save_model(self, request, obj, form, change):
        super().save_model(request, obj, form, change)
        if change and 'is_regulated' in form.changed_data:
            log_audit_event(
                action='divisions.regulated_changed', resource_type='division', resource_id=str(obj.pk),
                request=request, metadata={'division': obj.slug, 'is_regulated': obj.is_regulated},
            )

    @admin.display(description='Address', ordering='slug')
    def address(self, obj):
        return f'/{obj.slug}/'

    @admin.display(description='Colours')
    def colours(self, obj):
        if not (HEX_COLOR.fullmatch(obj.color_main) and HEX_COLOR.fullmatch(obj.color_tint)):
            return 'Not valid'
        return format_html(
            '<span style="background:{0};color:#FFFFFF;padding:2px 8px">{0}</span> '
            '<span style="background:{1};color:{0};padding:2px 8px">{1}</span>',
            obj.color_main,
            obj.color_tint,
        )

    def save_related(self, request, form, formsets, change):
        super().save_related(request, form, formsets, change)
        set_division_modules(form.instance, form.cleaned_data['modules'])
