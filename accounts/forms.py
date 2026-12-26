from django import forms
from django.contrib.auth import authenticate
from django.contrib.auth.password_validation import validate_password

from accounts.portals import WORKSPACE, can_sign_in
from accounts.models import Role, User
from accounts.role_rules import roles_to_hand_out
from multition.plain_text import refuse_addresses, refuse_control_characters


class WorkspaceLoginForm(forms.Form):
    email = forms.EmailField(
        label='Work email',
        widget=forms.EmailInput(
            attrs={
                'autocomplete': 'email',
                'placeholder': 'name@multition.com',
                'class': 'form-control',
            }
        ),
    )
    password = forms.CharField(
        label='Password',
        widget=forms.PasswordInput(
            attrs={
                'autocomplete': 'current-password',
                'placeholder': 'Enter your password',
                'class': 'form-control',
            }
        ),
    )

    def __init__(self, request=None, *args, **kwargs):
        self.request = request
        self.user_cache = None
        super().__init__(*args, **kwargs)

    def clean(self):
        cleaned = super().clean()
        email = (cleaned.get('email') or '').strip().lower()
        password = cleaned.get('password')
        if email and password:
            self.user_cache = authenticate(self.request, username=email, password=password)
            if self.user_cache is None:
                raise forms.ValidationError('Invalid email address or password.')
            if not self.user_cache.is_active:
                raise forms.ValidationError('This account is deactivated. Contact your administrator.')
            if not self.user_cache.is_superuser and not can_sign_in(self.user_cache, WORKSPACE):
                raise forms.ValidationError(
                    'This is a publishing or internship portal account. Sign in on that portal instead; '
                    'the workspace is for Multition staff and partners.'
                )
        return cleaned

    def get_user(self):
        return self.user_cache


class InviteUserForm(forms.Form):
    email = forms.EmailField(widget=forms.EmailInput(attrs={'class': 'form-control'}))
    full_name = forms.CharField(
        max_length=150, widget=forms.TextInput(attrs={'class': 'form-control'}), validators=[refuse_control_characters, refuse_addresses]
    )
    role = forms.ModelChoiceField(
        queryset=Role.objects.none(),
        widget=forms.Select(attrs={'class': 'form-control'}),
    )
    scope = forms.CharField(
        max_length=120,
        initial='organization',
        widget=forms.TextInput(attrs={'class': 'form-control'}),
    )

    def __init__(self, *args, by, **kwargs):
        super().__init__(*args, **kwargs)
        # Roles for a journal or division are granted in the admin, by someone who controls that place.
        self.fields['role'].queryset = roles_to_hand_out(by)

    def clean_email(self):
        email = self.cleaned_data['email'].strip().lower()
        self.invited_before = User.objects.filter(email=email).first()
        if self.invited_before and not self._can_invite_again(self.invited_before):
            raise forms.ValidationError('A user with this email already exists.')
        return email

    def _can_invite_again(self, user) -> bool:
        """Never for an account with a role that the inviter could not give."""
        held = set(user.role_assignments.not_ended().values_list('role_id', flat=True))
        return (
            user.can_be_invited_again and user.portal == WORKSPACE
            and held <= set(self.fields['role'].queryset.values_list('pk', flat=True))
        )


class AcceptInvitationForm(forms.Form):
    password1 = forms.CharField(
        label='New password',
        widget=forms.PasswordInput(attrs={'class': 'form-control', 'autocomplete': 'new-password'}),
    )
    password2 = forms.CharField(
        label='Confirm password',
        widget=forms.PasswordInput(attrs={'class': 'form-control', 'autocomplete': 'new-password'}),
    )

    def clean(self):
        cleaned = super().clean()
        p1 = cleaned.get('password1')
        p2 = cleaned.get('password2')
        if p1 and p2 and p1 != p2:
            raise forms.ValidationError('Passwords do not match.')
        if p1:
            validate_password(p1)
        return cleaned
