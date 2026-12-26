from django import forms

from accounts.models import User
from multition.uploads import check_upload
from website.models import CareerRole, Inquiry
from workspace.models import (
    ActionItem,
    Announcement,
    Applicant,
    BudgetCategory,
    Decision,
    Department,
    Document,
    DocumentVersion,
    Employee,
    ExpenseRecord,
    Meeting,
    Milestone,
    Project,
    ProjectMember,
    Task,
    TaskComment,
)


class DepartmentForm(forms.ModelForm):
    class Meta:
        model = Department
        fields = ['name', 'code', 'division', 'manager', 'cost_center', 'description']
        widgets = {
            'name': forms.TextInput(attrs={'class': 'form-control'}),
            'code': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'e.g. ENG'}),
            'division': forms.Select(attrs={'class': 'form-control'}),
            'manager': forms.Select(attrs={'class': 'form-control'}),
            'cost_center': forms.TextInput(attrs={'class': 'form-control'}),
            'description': forms.Textarea(attrs={'class': 'form-control', 'rows': 3}),
        }


class EmployeeForm(forms.ModelForm):
    class Meta:
        model = Employee
        fields = [
            'user',
            'employee_number',
            'full_name',
            'department',
            'title',
            'manager',
            'employment_status',
            'skills',
            'phone',
            'location',
            'start_date',
            'onboarding_completed',
        ]
        widgets = {
            'user': forms.Select(attrs={'class': 'form-control'}),
            'employee_number': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'MHT-001'}),
            'full_name': forms.TextInput(attrs={'class': 'form-control'}),
            'department': forms.Select(attrs={'class': 'form-control'}),
            'title': forms.TextInput(attrs={'class': 'form-control'}),
            'manager': forms.Select(attrs={'class': 'form-control'}),
            'employment_status': forms.Select(attrs={'class': 'form-control'}),
            'skills': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Python, Django, Clinical AI'}),
            'phone': forms.TextInput(attrs={'class': 'form-control'}),
            'location': forms.TextInput(attrs={'class': 'form-control'}),
            'start_date': forms.DateInput(attrs={'class': 'form-control', 'type': 'date'}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if not self.instance.pk:
            self.fields['user'].queryset = User.objects.filter(employee_profile__isnull=True)


class ProjectForm(forms.ModelForm):
    class Meta:
        model = Project
        fields = [
            'code',
            'name',
            'department',
            'owner',
            'sponsor',
            'priority',
            'status',
            'start_date',
            'target_end_date',
            'budget_reference',
            'objective',
            'risks_summary',
        ]
        widgets = {
            'code': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'PRJ-001'}),
            'name': forms.TextInput(attrs={'class': 'form-control'}),
            'department': forms.Select(attrs={'class': 'form-control'}),
            'owner': forms.Select(attrs={'class': 'form-control'}),
            'sponsor': forms.Select(attrs={'class': 'form-control'}),
            'priority': forms.Select(attrs={'class': 'form-control'}),
            'status': forms.Select(attrs={'class': 'form-control'}),
            'start_date': forms.DateInput(attrs={'class': 'form-control', 'type': 'date'}),
            'target_end_date': forms.DateInput(attrs={'class': 'form-control', 'type': 'date'}),
            'budget_reference': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'BUD-2026-Q1'}),
            'objective': forms.Textarea(attrs={'class': 'form-control', 'rows': 4}),
            'risks_summary': forms.Textarea(attrs={'class': 'form-control', 'rows': 3}),
        }


class ProjectMemberForm(forms.ModelForm):
    class Meta:
        model = ProjectMember
        fields = ['user', 'project_role', 'access_scope']
        widgets = {
            'user': forms.Select(attrs={'class': 'form-control'}),
            'project_role': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'e.g. ML Engineer'}),
            'access_scope': forms.Select(attrs={'class': 'form-control'}),
        }


class MilestoneForm(forms.ModelForm):
    class Meta:
        model = Milestone
        fields = ['title', 'target_date', 'status', 'description']
        widgets = {
            'title': forms.TextInput(attrs={'class': 'form-control'}),
            'target_date': forms.DateInput(attrs={'class': 'form-control', 'type': 'date'}),
            'status': forms.Select(attrs={'class': 'form-control'}),
            'description': forms.Textarea(attrs={'class': 'form-control', 'rows': 2}),
        }


class TaskForm(forms.ModelForm):
    class Meta:
        model = Task
        fields = ['project', 'milestone', 'title', 'assignee', 'priority', 'status', 'due_date', 'description']
        widgets = {
            'project': forms.Select(attrs={'class': 'form-control'}),
            'milestone': forms.Select(attrs={'class': 'form-control'}),
            'title': forms.TextInput(attrs={'class': 'form-control'}),
            'assignee': forms.Select(attrs={'class': 'form-control'}),
            'priority': forms.Select(attrs={'class': 'form-control'}),
            'status': forms.Select(attrs={'class': 'form-control'}),
            'due_date': forms.DateInput(attrs={'class': 'form-control', 'type': 'date'}),
            'description': forms.Textarea(attrs={'class': 'form-control', 'rows': 4}),
        }


class TaskCommentForm(forms.ModelForm):
    class Meta:
        model = TaskComment
        fields = ['body']
        labels = {'body': 'Add comment'}
        widgets = {
            'body': forms.Textarea(attrs={'class': 'form-control', 'rows': 3, 'placeholder': 'Record update, decision, or blocker...'}),
        }


class DocumentForm(forms.ModelForm):
    initial_file = forms.FileField(
        required=False,
        label='Initial document file (optional)',
        widget=forms.ClearableFileInput(attrs={'class': 'form-control'}),
    )
    storage_reference = forms.CharField(
        required=False,
        label='External storage reference (optional)',
        widget=forms.TextInput(attrs={'class': 'form-control', 'placeholder': 's3://bucket/path/file.pdf'}),
    )
    change_notes = forms.CharField(
        required=False,
        initial='Initial upload',
        widget=forms.TextInput(attrs={'class': 'form-control'}),
    )

    class Meta:
        model = Document
        fields = ['title', 'folder', 'category', 'project', 'classification', 'retention_months', 'description']
        widgets = {
            'title': forms.TextInput(attrs={'class': 'form-control'}),
            'folder': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Governance / SOPs'}),
            'category': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Policy, Architecture, Protocol'}),
            'project': forms.Select(attrs={'class': 'form-control'}),
            'classification': forms.Select(attrs={'class': 'form-control'}),
            'retention_months': forms.NumberInput(attrs={'class': 'form-control', 'min': 1, 'max': 240}),
            'description': forms.Textarea(attrs={'class': 'form-control', 'rows': 3}),
        }

    def clean_initial_file(self):
        check_upload(self.cleaned_data['initial_file'])
        return self.cleaned_data['initial_file']


class DocumentVersionForm(forms.ModelForm):
    class Meta:
        model = DocumentVersion
        fields = ['file', 'storage_reference', 'change_notes']
        widgets = {
            'file': forms.ClearableFileInput(attrs={'class': 'form-control'}),
            'storage_reference': forms.TextInput(attrs={'class': 'form-control'}),
            'change_notes': forms.Textarea(attrs={'class': 'form-control', 'rows': 2, 'placeholder': 'Summary of changes in this revision'}),
        }

    def clean_file(self):
        check_upload(self.cleaned_data['file'])
        return self.cleaned_data['file']


class AnnouncementForm(forms.ModelForm):
    class Meta:
        model = Announcement
        fields = ['title', 'body', 'is_pinned']
        widgets = {
            'title': forms.TextInput(attrs={'class': 'form-control'}),
            'body': forms.Textarea(attrs={'class': 'form-control', 'rows': 3}),
        }


class InquiryTriageForm(forms.ModelForm):
    class Meta:
        model = Inquiry
        fields = ['status', 'internal_notes']
        widgets = {
            'status': forms.Select(attrs={'class': 'form-control'}),
            'internal_notes': forms.Textarea(attrs={'class': 'form-control', 'rows': 4}),
        }


# =============================================================================
# Phase 2 & 3 Module Forms (Meetings, Recruitment, Finance)
# =============================================================================


class MeetingForm(forms.ModelForm):
    class Meta:
        model = Meeting
        fields = ['title', 'cadence', 'scheduled_for', 'project', 'participants', 'agenda', 'notes']
        widgets = {
            'title': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'e.g. Weekly Engineering & AI Research Sync'}),
            'cadence': forms.Select(attrs={'class': 'form-control'}),
            'scheduled_for': forms.DateTimeInput(attrs={'class': 'form-control', 'type': 'datetime-local'}),
            'project': forms.Select(attrs={'class': 'form-control'}),
            'participants': forms.SelectMultiple(attrs={'class': 'form-control', 'size': 4}),
            'agenda': forms.Textarea(attrs={'class': 'form-control', 'rows': 3}),
            'notes': forms.Textarea(attrs={'class': 'form-control', 'rows': 3}),
        }


class DecisionForm(forms.ModelForm):
    class Meta:
        model = Decision
        fields = ['title', 'owner', 'status', 'rationale']
        widgets = {
            'title': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Clear decision statement'}),
            'owner': forms.Select(attrs={'class': 'form-control'}),
            'status': forms.Select(attrs={'class': 'form-control'}),
            'rationale': forms.Textarea(attrs={'class': 'form-control', 'rows': 2}),
        }


class ActionItemForm(forms.ModelForm):
    class Meta:
        model = ActionItem
        fields = ['description', 'owner', 'due_date']
        widgets = {
            'description': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Specific follow-up action'}),
            'owner': forms.Select(attrs={'class': 'form-control'}),
            'due_date': forms.DateInput(attrs={'class': 'form-control', 'type': 'date'}),
        }


class CareerRoleCreateForm(forms.ModelForm):
    class Meta:
        model = CareerRole
        fields = ['slug', 'title', 'department', 'location', 'employment_type', 'summary', 'responsibilities', 'requirements', 'is_open']
        widgets = {
            'slug': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'clinical-ml-engineer'}),
            'title': forms.TextInput(attrs={'class': 'form-control'}),
            'department': forms.TextInput(attrs={'class': 'form-control'}),
            'location': forms.TextInput(attrs={'class': 'form-control'}),
            'employment_type': forms.Select(attrs={'class': 'form-control'}),
            'summary': forms.Textarea(attrs={'class': 'form-control', 'rows': 2}),
            'responsibilities': forms.Textarea(attrs={'class': 'form-control', 'rows': 2}),
            'requirements': forms.Textarea(attrs={'class': 'form-control', 'rows': 2}),
        }


class ApplicantForm(forms.ModelForm):
    class Meta:
        labels = {'portfolio_url': 'Portfolio URL'}
        model = Applicant
        fields = ['role', 'full_name', 'email', 'phone', 'portfolio_url', 'stage', 'retention_until', 'evaluation_notes']
        widgets = {
            'role': forms.Select(attrs={'class': 'form-control'}),
            'full_name': forms.TextInput(attrs={'class': 'form-control'}),
            'email': forms.EmailInput(attrs={'class': 'form-control'}),
            'phone': forms.TextInput(attrs={'class': 'form-control'}),
            'portfolio_url': forms.URLInput(attrs={'class': 'form-control'}),
            'stage': forms.Select(attrs={'class': 'form-control'}),
            'retention_until': forms.DateInput(attrs={'class': 'form-control', 'type': 'date'}),
            'evaluation_notes': forms.Textarea(attrs={'class': 'form-control', 'rows': 3}),
        }


class ApplicantUpdateForm(forms.ModelForm):
    class Meta:
        model = Applicant
        fields = ['stage', 'retention_until', 'evaluation_notes']
        widgets = {
            'stage': forms.Select(attrs={'class': 'form-control'}),
            'retention_until': forms.DateInput(attrs={'class': 'form-control', 'type': 'date'}),
            'evaluation_notes': forms.Textarea(attrs={'class': 'form-control', 'rows': 4}),
        }


class BudgetCategoryForm(forms.ModelForm):
    class Meta:
        model = BudgetCategory
        fields = ['code', 'name', 'fiscal_year', 'currency', 'planned_annual_amount', 'description']
        widgets = {
            'code': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'FIN-CLOUD'}),
            'name': forms.TextInput(attrs={'class': 'form-control'}),
            'fiscal_year': forms.NumberInput(attrs={'class': 'form-control'}),
            'currency': forms.TextInput(attrs={'class': 'form-control'}),
            'planned_annual_amount': forms.NumberInput(attrs={'class': 'form-control', 'step': '0.01'}),
            'description': forms.Textarea(attrs={'class': 'form-control', 'rows': 2}),
        }


class ExpenseRecordForm(forms.ModelForm):
    class Meta:
        model = ExpenseRecord
        fields = ['category', 'project', 'title', 'vendor', 'currency', 'amount', 'incurred_date', 'notes']
        widgets = {
            'category': forms.Select(attrs={'class': 'form-control'}),
            'project': forms.Select(attrs={'class': 'form-control'}),
            'title': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'e.g. Cloud staging hosting'}),
            'vendor': forms.TextInput(attrs={'class': 'form-control'}),
            'currency': forms.TextInput(attrs={'class': 'form-control'}),
            'amount': forms.NumberInput(attrs={'class': 'form-control', 'step': '0.01'}),
            'incurred_date': forms.DateInput(attrs={'class': 'form-control', 'type': 'date'}),
            'notes': forms.Textarea(attrs={'class': 'form-control', 'rows': 2}),
        }
