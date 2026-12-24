from django import forms
from django.contrib import admin
from django.utils.html import format_html

from divisions.models import Division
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


@admin.register(Division)
class DivisionAdmin(admin.ModelAdmin):
    form = DivisionForm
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
        ('Management', {'fields': ('manager', 'is_regulated')}),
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
