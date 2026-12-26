"""Validated forms for all Multition Internship Management System workflows."""

from __future__ import annotations

from django import forms
from django.contrib.auth import authenticate
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError

from accounts.models import User
from internships.models import (
    AttendanceRecord,
    InternEvaluation,
    InternProject,
    InternshipApplication,
    InternshipOffer,
    InternshipOpportunity,
    InternshipProfile,
    InternTask,
    InterviewSchedule,
    IssuedCertificate,
    LearningResource,
    LeaveRequest,
    MentoringSession,
    ProjectMilestone,
    WeeklyReport,
)
from internships.services.workflows import (
    ALLOWED_APPLICATION_EXTENSIONS,
    ALLOWED_SUBMISSION_EXTENSIONS,
    validate_ims_upload,
)
from multition.plain_text import refuse_addresses, refuse_control_characters


class ApplicantRegistrationForm(forms.Form):
    full_name = forms.CharField(max_length=150, label='Full Legal Name', validators=[refuse_control_characters, refuse_addresses])
    email = forms.EmailField(label='Email Address')
    phone = forms.CharField(max_length=40, required=False, label='Phone Number')
    country = forms.CharField(max_length=100, required=False, label='Country of Residence')
    institution = forms.CharField(max_length=180, required=False, label='University / Institution')
    password1 = forms.CharField(widget=forms.PasswordInput, label='Password (minimum 10 characters)')
    password2 = forms.CharField(widget=forms.PasswordInput, label='Confirm Password')

    def clean_email(self):
        email = self.cleaned_data['email'].strip().lower()
        existing = User.objects.filter(email__iexact=email).first()
        if existing is not None:
            from accounts.portals import INTERNSHIPS, email_taken_message

            raise ValidationError(email_taken_message(existing, INTERNSHIPS))
        return email

    def clean(self):
        cleaned = super().clean()
        p1 = cleaned.get('password1')
        p2 = cleaned.get('password2')
        if p1 and p2 and p1 != p2:
            self.add_error('password2', 'Passwords do not match.')
        elif p1:
            validate_password(p1)
        return cleaned


class IMSLoginForm(forms.Form):
    email = forms.EmailField(label='Email Address')
    password = forms.CharField(widget=forms.PasswordInput, label='Password')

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
                raise ValidationError('Invalid email address or password.')
            if not self.user_cache.is_active:
                raise ValidationError('This account is inactive.')
            from accounts.portals import INTERNSHIPS, can_sign_in, wrong_portal_message

            if not can_sign_in(self.user_cache, INTERNSHIPS):
                raise ValidationError(wrong_portal_message(self.user_cache, INTERNSHIPS))
        return cleaned

    def get_user(self):
        return self.user_cache


class InternshipProfileForm(forms.ModelForm):
    full_name = forms.CharField(max_length=150, label='Full Legal Name', validators=[refuse_control_characters, refuse_addresses])

    class Meta:
        labels = {
            'portfolio_url': 'Portfolio URL',
            'github_url': 'GitHub URL',
            'linkedin_url': 'LinkedIn URL',
            'public_profile_enabled': 'Show my public intern page once I am accepted as an intern',
        }
        model = InternshipProfile
        fields = [
            'phone',
            'country',
            'location',
            'time_zone',
            'institution',
            'course_specialization',
            'academic_level',
            'graduation_status',
            'skills_csv',
            'professional_interests',
            'portfolio_url',
            'github_url',
            'linkedin_url',
            'emergency_contact_name',
            'emergency_contact_phone',
            'bio',
            'email_notifications_enabled',
            'public_profile_enabled',
        ]
        widgets = {
            'professional_interests': forms.Textarea(attrs={'rows': 2}),
            'bio': forms.Textarea(attrs={'rows': 3}),
        }


class InternshipOpportunityForm(forms.ModelForm):
    class Meta:
        model = InternshipOpportunity
        fields = [
            'title',
            'program',
            'department',
            'category',
            'visibility',
            'invitation_code',
            'status',
            'technical_specialization',
            'description',
            'objectives',
            'responsibilities',
            'expected_learning_outcomes',
            'required_skills',
            'academic_qualifications',
            'eligibility_requirements',
            'interview_requirements',
            'available_positions',
            'open_date',
            'close_date',
            'expected_start_date',
            'expected_end_date',
            'duration_label',
            'work_arrangement',
            'location',
            'time_zone',
            'working_hours',
            'compensation_type',
            'compensation_details',
            'allow_resubmission',
            'assigned_recruitment_officer',
            'default_supervisor',
        ]
        widgets = {
            'open_date': forms.DateInput(attrs={'type': 'date'}),
            'close_date': forms.DateInput(attrs={'type': 'date'}),
            'expected_start_date': forms.DateInput(attrs={'type': 'date'}),
            'expected_end_date': forms.DateInput(attrs={'type': 'date'}),
            'description': forms.Textarea(attrs={'rows': 4}),
            'objectives': forms.Textarea(attrs={'rows': 3}),
            'responsibilities': forms.Textarea(attrs={'rows': 3}),
            'expected_learning_outcomes': forms.Textarea(attrs={'rows': 3}),
            'required_skills': forms.Textarea(attrs={'rows': 2}),
            'academic_qualifications': forms.Textarea(attrs={'rows': 2}),
            'eligibility_requirements': forms.Textarea(attrs={'rows': 2}),
            'interview_requirements': forms.Textarea(attrs={'rows': 2}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Cancelling has its own form with a reason, because it is final.
        self.fields['status'].choices = [
            choice for choice in self.fields['status'].choices if choice[0] != InternshipOpportunity.Status.CANCELLED
        ]


class InternshipApplicationForm(forms.ModelForm):
    cv_file = forms.FileField(required=False, label='CV / Resume (PDF/DOC/DOCX)')
    cover_letter_file = forms.FileField(required=False, label='Cover Letter (PDF/DOC/DOCX)')
    transcript_file = forms.FileField(required=False, label='Academic Transcript (optional PDF/DOCX/Image)')
    portfolio_file = forms.FileField(required=False, label='Portfolio / Supporting Document (optional)')

    class Meta:
        labels = {'portfolio_url': 'Portfolio URL', 'github_url': 'GitHub URL'}
        model = InternshipApplication
        fields = [
            'full_legal_name',
            'email',
            'phone',
            'country',
            'location',
            'time_zone',
            'educational_background',
            'institution',
            'course_specialization',
            'academic_level',
            'relevant_experience',
            'technical_skills',
            'professional_interests',
            'motivation_statement',
            'availability',
            'preferred_category',
            'portfolio_url',
            'github_url',
            'payment_method',
            'payment_reference',
        ]
        widgets = {
            'educational_background': forms.Textarea(attrs={'rows': 3}),
            'relevant_experience': forms.Textarea(attrs={'rows': 3}),
            'technical_skills': forms.Textarea(attrs={'rows': 2}),
            'professional_interests': forms.Textarea(attrs={'rows': 2}),
            'motivation_statement': forms.Textarea(attrs={'rows': 4}),
        }

    def __init__(self, *args, is_draft: bool = False, has_existing_cv: bool = False, **kwargs):
        self.is_draft = is_draft
        self.has_existing_cv = has_existing_cv
        super().__init__(*args, **kwargs)
        if not self.is_draft:
            for fld in ('full_legal_name', 'email', 'institution', 'technical_skills', 'motivation_statement'):
                self.fields[fld].required = True
        else:
            for fld in self.fields:
                if fld not in ('full_legal_name', 'email'):
                    self.fields[fld].required = False

    def _check_doc(self, name: str):
        f = self.cleaned_data.get(name)
        if f:
            validate_ims_upload(f, allowed_extensions=ALLOWED_APPLICATION_EXTENSIONS)
        return f

    def clean_cv_file(self):
        f = self._check_doc('cv_file')
        if not self.is_draft and not f and not self.has_existing_cv:
            raise ValidationError('Please upload your CV / Resume before submitting your application.')
        return f

    def clean_cover_letter_file(self):
        return self._check_doc('cover_letter_file')

    def clean_transcript_file(self):
        return self._check_doc('transcript_file')

    def clean_portfolio_file(self):
        return self._check_doc('portfolio_file')


class InterviewScheduleForm(forms.ModelForm):
    class Meta:
        labels = {'location_or_url': 'Location or meeting link'}
        model = InterviewSchedule
        fields = [
            'interview_type',
            'scheduled_at',
            'time_zone',
            'location_or_url',
            'panel_members',
            'questions_text',
        ]
        widgets = {
            'scheduled_at': forms.DateTimeInput(attrs={'type': 'datetime-local'}),
            'questions_text': forms.Textarea(attrs={'rows': 3}),
        }


class InternshipOfferForm(forms.ModelForm):
    class Meta:
        model = InternshipOffer
        fields = [
            'department',
            'supervisor',
            'work_arrangement',
            'start_date',
            'end_date',
            'compensation_summary',
            'terms_and_conditions',
            'agreement_version',
            'acceptance_deadline',
        ]
        widgets = {
            'start_date': forms.DateInput(attrs={'type': 'date'}),
            'end_date': forms.DateInput(attrs={'type': 'date'}),
            'acceptance_deadline': forms.DateInput(attrs={'type': 'date'}),
            'terms_and_conditions': forms.Textarea(attrs={'rows': 4}),
        }


class InternProjectForm(forms.ModelForm):
    class Meta:
        model = InternProject
        fields = [
            'title',
            'department',
            'supervisor',
            'mentor',
            'category',
            'priority',
            'start_date',
            'target_completion_date',
            'required_technologies',
            'description',
            'objectives',
            'expected_outcomes',
            'completion_criteria',
            'instructions_file',
            'status',
        ]
        widgets = {
            'start_date': forms.DateInput(attrs={'type': 'date'}),
            'target_completion_date': forms.DateInput(attrs={'type': 'date'}),
            'description': forms.Textarea(attrs={'rows': 3}),
            'objectives': forms.Textarea(attrs={'rows': 3}),
            'expected_outcomes': forms.Textarea(attrs={'rows': 2}),
            'completion_criteria': forms.Textarea(attrs={'rows': 2}),
        }

    def clean_instructions_file(self):
        f = self.cleaned_data.get('instructions_file')
        if f:
            validate_ims_upload(f, allowed_extensions=ALLOWED_SUBMISSION_EXTENSIONS)
        return f


class ProjectMilestoneForm(forms.ModelForm):
    class Meta:
        model = ProjectMilestone
        fields = ['title', 'description', 'deliverable_description', 'due_date', 'weight_pct']
        widgets = {
            'due_date': forms.DateInput(attrs={'type': 'date'}),
            'description': forms.Textarea(attrs={'rows': 2}),
            'deliverable_description': forms.Textarea(attrs={'rows': 2}),
        }


class InternTaskForm(forms.ModelForm):
    class Meta:
        model = InternTask
        fields = [
            'assigned_enrollment',
            'milestone',
            'parent_task',
            'depends_on',
            'title',
            'priority',
            'start_date',
            'due_date',
            'estimated_hours',
            'description',
            'instructions',
            'required_deliverables',
            'acceptance_criteria',
            'supporting_file',
            'is_recurring',
            'recurrence_rule',
        ]
        widgets = {
            'start_date': forms.DateInput(attrs={'type': 'date'}),
            'due_date': forms.DateInput(attrs={'type': 'date'}),
            'description': forms.Textarea(attrs={'rows': 3}),
            'instructions': forms.Textarea(attrs={'rows': 2}),
            'required_deliverables': forms.Textarea(attrs={'rows': 2}),
            'acceptance_criteria': forms.Textarea(attrs={'rows': 2}),
        }

    def clean_supporting_file(self):
        f = self.cleaned_data.get('supporting_file')
        if f:
            validate_ims_upload(f, allowed_extensions=ALLOWED_SUBMISSION_EXTENSIONS)
        return f


class WorkSubmissionForm(forms.Form):
    title = forms.CharField(max_length=200, label='Submission Title')
    description = forms.CharField(widget=forms.Textarea(attrs={'rows': 4}), label='Work Summary & Deliverable Notes')
    repository_url = forms.URLField(required=False, label='GitHub / GitLab Repository or PR URL')
    demo_video_url = forms.URLField(required=False, label='Video / Demonstration URL')
    external_links = forms.CharField(
        required=False,
        widget=forms.Textarea(attrs={'rows': 2}),
        label='Additional Resource Links (one per line)',
    )
    intern_comments = forms.CharField(
        required=False,
        widget=forms.Textarea(attrs={'rows': 2}),
        label='Comments to Supervisor',
    )
    contribution_declaration = forms.CharField(
        required=False,
        widget=forms.Textarea(attrs={'rows': 2}),
        label='Individual / Team Contribution Declaration',
    )


class WeeklyReportForm(forms.ModelForm):
    class Meta:
        model = WeeklyReport
        fields = [
            'period_start',
            'period_end',
            'tasks_completed',
            'tasks_in_progress',
            'work_submitted_summary',
            'skills_learned',
            'challenges_encountered',
            'solutions_attempted',
            'hours_worked',
            'work_links',
            'next_period_plans',
            'support_needed',
        ]
        widgets = {
            'period_start': forms.DateInput(attrs={'type': 'date'}),
            'period_end': forms.DateInput(attrs={'type': 'date'}),
            'tasks_completed': forms.Textarea(attrs={'rows': 3}),
            'tasks_in_progress': forms.Textarea(attrs={'rows': 2}),
            'work_submitted_summary': forms.Textarea(attrs={'rows': 2}),
            'skills_learned': forms.Textarea(attrs={'rows': 2}),
            'challenges_encountered': forms.Textarea(attrs={'rows': 2}),
            'solutions_attempted': forms.Textarea(attrs={'rows': 2}),
            'work_links': forms.Textarea(attrs={'rows': 2}),
            'next_period_plans': forms.Textarea(attrs={'rows': 2}),
            'support_needed': forms.Textarea(attrs={'rows': 2}),
        }


class AttendanceRecordForm(forms.ModelForm):
    class Meta:
        model = AttendanceRecord
        fields = ['work_date', 'check_in', 'check_out', 'hours_logged', 'status', 'notes']
        widgets = {
            'work_date': forms.DateInput(attrs={'type': 'date'}),
            'check_in': forms.TimeInput(attrs={'type': 'time'}),
            'check_out': forms.TimeInput(attrs={'type': 'time'}),
            'notes': forms.Textarea(attrs={'rows': 2}),
        }


class LearningCompletionForm(forms.Form):
    skills_gained = forms.CharField(required=False, max_length=240)
    assessment_score = forms.DecimalField(required=False, min_value=0, max_value=100, max_digits=5, decimal_places=2)


class LeaveRequestForm(forms.ModelForm):
    class Meta:
        model = LeaveRequest
        fields = ['start_date', 'end_date', 'reason']
        widgets = {
            'start_date': forms.DateInput(attrs={'type': 'date'}),
            'end_date': forms.DateInput(attrs={'type': 'date'}),
            'reason': forms.Textarea(attrs={'rows': 2}),
        }


class LearningResourceForm(forms.ModelForm):
    class Meta:
        labels = {'external_url': 'External link'}
        model = LearningResource
        fields = ['program', 'project', 'title', 'resource_type', 'description', 'external_url', 'resource_file', 'skill_tag', 'is_mandatory']
        widgets = {'description': forms.Textarea(attrs={'rows': 2})}

    def clean_resource_file(self):
        f = self.cleaned_data.get('resource_file')
        if f:
            validate_ims_upload(f, allowed_extensions=ALLOWED_SUBMISSION_EXTENSIONS)
        return f


class MentoringSessionForm(forms.ModelForm):
    class Meta:
        model = MentoringSession
        fields = ['project', 'session_date', 'topic', 'summary', 'action_items']
        widgets = {
            'session_date': forms.DateTimeInput(attrs={'type': 'datetime-local'}),
            'summary': forms.Textarea(attrs={'rows': 3}),
            'action_items': forms.Textarea(attrs={'rows': 2}),
        }
