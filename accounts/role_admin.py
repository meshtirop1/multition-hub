"""
The admin page for roles: grant, narrow, end, and find them by person or by place.

It asks ``accounts.role_services`` for every change. People see and change only the roles of places they
control, whatever Django permissions they have.
"""

from __future__ import annotations

from django import forms
from django.contrib import admin, messages
from django.contrib.admin.views.main import ChangeList
from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import Q

from accounts import role_services
from accounts.access import allowed, can, can_anywhere
from accounts.models import User, UserRoleAssignment
from accounts.role_registry import GROUP, GROUP_LABEL, places, roles
from accounts.role_rules import roles_to_hand_out

MANAGE_WORKSPACE = 'can_manage_users'


def controls_something(user) -> bool:
    if not user.is_authenticated:  # The admin asks this for its sign-in page too.
        return False
    return (
        any(can_anywhere(user, action) for action in {role.grant_action for role in roles.values()})
        or user.has_workspace_permission(MANAGE_WORKSPACE)
    )


def controlled_places(user) -> dict[str, dict[str, object]]:
    """``{action: {'journal:<id>': record, 'group:': None}}`` for each action that lets someone grant roles."""
    controlled = {}
    for action in {role.grant_action for role in roles.values()}:
        here = controlled[action] = {}
        if can(user, action):
            here[f'{GROUP}:'] = None
        kinds = {kind for role in roles.values() if role.grant_action == action for kind in role.places}
        for kind in kinds & set(places):
            for record in allowed(user, action, places[kind].model._default_manager.all()):
                here[f'{kind}:{record.pk}'] = record
    return controlled


def grants_in_reach(user, controlled=None) -> Q:
    """The grants a person may see: those of the places they control."""
    controlled = controlled_places(user) if controlled is None else controlled
    reach = Q(pk__in=[])
    for action, here in controlled.items():
        slugs = [role.slug for role in roles.values() if role.grant_action == action]
        if f'{GROUP}:' in here:
            reach |= Q(role__slug__in=slugs)  # Everywhere, also for a place that was deleted.
            continue
        for kind in places:
            ids = [key.partition(':')[2] for key in here if key.startswith(f'{kind}:')]
            if ids:
                reach |= Q(role__slug__in=slugs, scope_type=kind, scope_id__in=ids)
    if user.has_workspace_permission(MANAGE_WORKSPACE):
        reach |= ~Q(role__slug__in=roles)
    return reach


def place_choices(controlled) -> list:
    """One list of every place, grouped by kind, for a dropdown."""
    found = {}
    for here in controlled.values():
        found.update(here)
    choices = [(f'{GROUP}:', GROUP_LABEL)] if f'{GROUP}:' in found else []
    for kind in places.values():
        rows = sorted(
            ((key, str(record)) for key, record in found.items() if key.startswith(f'{kind.key}:')),
            key=lambda row: row[1].lower(),
        )
        if rows:
            choices.append((kind.label, rows))
    return choices


class GrantForm(forms.ModelForm):
    """Give a role."""

    person = forms.EmailField(
        label='Email address of the person',
        help_text='The account must exist. Someone with separate portal accounts needs the role on the account they use there.',
    )
    role_slug = forms.ChoiceField(label='Role')
    place = forms.ChoiceField(
        label='Where', help_text='The role counts here and in everything inside it. Choose the smallest place that fits.'
    )

    class Meta:
        model = UserRoleAssignment
        fields = ('starts_at', 'ends_at', 'note')

    request = None  # set by the admin

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.controlled = controlled_places(self.request.user)
        self.fields['place'].choices = [('', 'Choose a place'), *place_choices(self.controlled)]
        choices = [
            (role.slug, f'{role.name}: {role.description}')
            for role in roles.values()
            if self.controlled[role.grant_action]
        ]
        if self.request.user.has_workspace_permission(MANAGE_WORKSPACE):
            workspace = roles_to_hand_out(self.request.user).values_list('slug', 'name')
            choices = [('For a place', choices), ('Workspace, always for the whole group', list(workspace))]
            if f'{GROUP}:' not in dict(place_choices(self.controlled)):
                self.fields['place'].choices.insert(1, (f'{GROUP}:', GROUP_LABEL))
        self.fields['role_slug'].choices = [('', 'Choose a role'), *choices]

    def clean_person(self):
        person = User.objects.filter(email__iexact=self.cleaned_data['person'].strip()).first()
        if person is None:
            raise ValidationError('There is no account with this email address.')
        return person

    def clean(self):
        data = super().clean()
        if self.errors:
            return data
        kind, _, key = data['place'].partition(':')
        self.chosen = {
            'person': data['person'],
            'role': data['role_slug'],
            'place': role_services.find_place(kind, key),
            'by': self.request.user,
            'starts_at': data.get('starts_at'),
            'ends_at': data.get('ends_at'),
        }
        role_services.check_grant(**self.chosen)
        return data


class ChangeGrantForm(forms.ModelForm):
    """Change the dates of a role, or replace it by the same role in smaller places."""

    narrow_to = forms.MultipleChoiceField(
        label='Narrow to',
        required=False,
        help_text=(
            'Optional. Choose one or more smaller places. This role then ends, and the person gets the same role '
            'with the same dates in each place you chose.'
        ),
    )

    class Meta:
        model = UserRoleAssignment
        fields = ('starts_at', 'ends_at')

    request = None  # set by the admin

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if 'narrow_to' not in self.fields:
            return
        self.smaller = {}
        spec = roles.get(self.instance.role.slug)
        if spec is not None:
            try:
                self.smaller = role_services.smaller_places(self.instance)
            except ValidationError:
                pass  # The place is gone.
        if self.smaller:
            self.fields['narrow_to'].choices = place_choices({'': self.smaller})
        else:
            del self.fields['narrow_to']

    def clean(self):
        data = super().clean()
        if self.errors:
            return data
        if data.get('narrow_to') and {'starts_at', 'ends_at'} & set(self.changed_data):
            raise ValidationError('Change the dates or narrow the role, not both at once.')
        role_services.check_change(
            self.instance, by=self.request.user, starts_at=data.get('starts_at'), ends_at=data.get('ends_at')
        )
        for key in data.get('narrow_to') or ():
            role_services.check_grant(
                person=self.instance.user, role=self.instance.role.slug, place=self.smaller[key], by=self.request.user,
                starts_at=self.instance.starts_at, ends_at=self.instance.ends_at,
            )
        return data


class PlaceFilter(admin.SimpleListFilter):
    title = 'place'
    parameter_name = 'place'

    def lookups(self, request, model_admin):
        rows = []
        for value, label in place_choices(controlled_places(request.user)):
            rows += [(value, label)] if isinstance(label, str) else label
        return rows

    def queryset(self, request, queryset):
        if not self.value():
            return queryset
        kind, _, key = self.value().partition(':')
        return queryset.filter(scope_type=kind, scope_id=key)


class StatusFilter(admin.SimpleListFilter):
    title = 'status'
    parameter_name = 'status'

    def lookups(self, request, model_admin):
        return [('live', 'Active now'), ('ended', 'Ended')]

    def queryset(self, request, queryset):
        if self.value() == 'live':
            return queryset.live()
        if self.value() == 'ended':
            return queryset.exclude(pk__in=UserRoleAssignment.objects.not_ended().values('pk'))
        return queryset


class GrantChangeList(ChangeList):
    def get_results(self, request):
        super().get_results(request)
        self.result_list = role_services.name_places(list(self.result_list))


@admin.register(UserRoleAssignment)
class RoleGrantAdmin(admin.ModelAdmin):
    list_display = ('user', 'role', 'place_column', 'state', 'starts_at', 'ends_at', 'assigned_by', 'assigned_at', 'revoked_by')
    list_filter = (StatusFilter, PlaceFilter, 'role')
    list_select_related = ('user', 'role', 'assigned_by', 'revoked_by')
    search_fields = ('user__email', 'user__full_name', 'scope')
    actions = ['end_roles']

    @admin.display(description='Where')
    def place_column(self, grant):
        return getattr(grant, 'place_name', None) or role_services.name_places([grant])[0].place_name

    @admin.display(description='Status')
    def state(self, grant):
        return grant.status

    @admin.display(description='What the role allows')
    def role_allows(self, grant):
        spec = roles.get(grant.role.slug)
        return spec.description if spec else 'A workspace role. See Roles.'

    def get_changelist(self, request, **kwargs):
        return GrantChangeList

    def get_queryset(self, request):
        return super().get_queryset(request).filter(grants_in_reach(request.user))

    # Control over a place decides here, not the Django permissions of this model.
    def has_module_permission(self, request):
        return controls_something(request.user)

    def has_view_permission(self, request, obj=None):
        return controls_something(request.user) and (
            obj is None or UserRoleAssignment.objects.filter(grants_in_reach(request.user), pk=obj.pk).exists()
        )

    def has_add_permission(self, request):
        return controls_something(request.user)

    def has_change_permission(self, request, obj=None):
        if obj is None:
            return controls_something(request.user)
        return obj.status in ('active', 'not started') and role_services.may_change(request.user, obj)

    def has_delete_permission(self, request, obj=None):
        return False  # End it instead, so the history stays.

    def get_form(self, request, obj=None, change=False, **kwargs):
        if obj is not None and not self.has_change_permission(request, obj):
            return super().get_form(request, obj, change=change, **kwargs)
        base = ChangeGrantForm if obj is not None else GrantForm
        return type(base.__name__, (base,), {'request': request})

    def get_fieldsets(self, request, obj=None):
        if obj is None:
            return [(None, {'fields': ('person', 'role_slug', 'place', 'starts_at', 'ends_at', 'note')})]
        shown = ('user', 'role', 'role_allows', 'place_column', 'state')
        history = ('note', 'assigned_by', 'assigned_at', 'revoked_by', 'revoked_at')
        editable = ('starts_at', 'ends_at')
        if self.has_change_permission(request, obj) and self.get_form(request, obj)(instance=obj).fields.get('narrow_to'):
            editable += ('narrow_to',)
        return [(None, {'fields': shown}), ('Change', {'fields': editable}), ('History', {'fields': history})]

    def get_readonly_fields(self, request, obj=None):
        if obj is None:
            return ()
        fields = ('user', 'role', 'role_allows', 'place_column', 'state', 'note')
        return (*fields, 'assigned_by', 'assigned_at', 'revoked_by', 'revoked_at')

    def get_changeform_initial_data(self, request):
        # Links here carry an account id, never an email address.
        initial = {'place': request.GET.get('place', '')}
        try:
            person = User.objects.filter(pk=request.GET.get('person') or None).first()
        except ValidationError:
            person = None
        return {**initial, 'person': person.email} if person else initial

    def save_model(self, request, obj, form, change):
        if not change:
            grant = role_services.grant_role(**form.chosen, note=form.cleaned_data.get('note', ''), request=request)
            obj.__dict__.update(grant.__dict__)
            return
        chosen = form.cleaned_data.get('narrow_to')
        if chosen:
            role_services.narrow_grant(obj, [form.smaller[key] for key in chosen], by=request.user, request=request)
        elif form.changed_data:
            role_services.change_dates(
                obj, starts_at=obj.starts_at, ends_at=obj.ends_at, by=request.user, request=request
            )

    @admin.action(description='End the selected roles now', permissions=['change'])
    def end_roles(self, request, queryset):
        ended, refused = 0, []
        for grant in queryset.not_ended().select_related('role', 'user'):
            try:
                role_services.end_grant(grant, by=request.user, request=request)
                ended += 1
            except ValidationError as error:
                refused.append(f'{grant.user.email}: {error.messages[0]}')
        if ended:
            self.message_user(request, f'Ended {ended} roles. The people lose this access with their next click.')
        for text in refused:
            self.message_user(request, text, messages.ERROR)

    def changelist_view(self, request, extra_context=None):
        if not controls_something(request.user):
            raise PermissionDenied
        return super().changelist_view(request, extra_context)
