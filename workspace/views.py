from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import Q, Sum
from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from accounts.audit import events_visible_to, log_audit_event
from accounts.models import AuditEvent
from accounts.permissions import require_workspace_permission
from ai_cloud.gates import waiting_for
from multition.form_ids import own_ids
from multition.query_values import id_or_none, sent_object_or_404
from research.models import Dataset, ExperimentRun, ModelVersion, ResearchStudy
from website.models import CareerRole, Inquiry
from workspace.forms import (
    ActionItemForm,
    AnnouncementForm,
    ApplicantForm,
    ApplicantUpdateForm,
    BudgetCategoryForm,
    CareerRoleCreateForm,
    DecisionForm,
    DepartmentForm,
    DocumentForm,
    DocumentVersionForm,
    EmployeeForm,
    ExpenseRecordForm,
    InquiryTriageForm,
    MeetingForm,
    MilestoneForm,
    ProjectForm,
    ProjectMemberForm,
    TaskCommentForm,
    TaskForm,
)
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
    Notification,
    Project,
    ProjectMember,
    Task,
    notify_user,
)


def _visible_projects_for(user):
    return Project.objects.visible_to(user).select_related('owner', 'department')


def _visible_documents_for(user):
    return Document.objects.visible_to(user).select_related('owner', 'project')


@login_required
def dashboard_view(request):
    user = request.user
    projects = _visible_projects_for(user)
    my_tasks = (
        Task.objects.select_related('project', 'assignee')
        .filter(assignee=user)
        .exclude(status=Task.Status.DONE)[:8]
    )
    releases_to_sign = waiting_for(user)
    upcoming_milestones = (
        Milestone.objects.select_related('project')
        .filter(project__in=projects)
        .exclude(status=Milestone.Status.COMPLETED)
        .order_by('target_date')[:6]
    )
    announcements = Announcement.objects.select_related('author')[:5]
    recent_documents = _visible_documents_for(user)[:5]

    stats = {
        'active_projects': projects.filter(status__in=[Project.Status.APPROVED, Project.Status.ACTIVE]).count(),
        'my_open_tasks': Task.objects.filter(assignee=user).exclude(status=Task.Status.DONE).count() + len(releases_to_sign),
        'employees_count': Employee.objects.exclude(employment_status=Employee.EmploymentStatus.OFFBOARDED).count(),
        'documents_count': _visible_documents_for(user).count(),
        'new_inquiries': Inquiry.objects.filter(status=Inquiry.Status.NEW).count()
        if user.has_workspace_permission('can_manage_inquiries')
        else None,
        'studies_count': ResearchStudy.objects.count() if user.has_workspace_permission('can_access_research') else None,
        'datasets_count': Dataset.objects.count() if user.has_workspace_permission('can_access_research') else None,
        'experiments_count': ExperimentRun.objects.count() if user.has_workspace_permission('can_access_research') else None,
        'models_count': ModelVersion.objects.count() if user.has_workspace_permission('can_access_research') else None,
    }

    announcement_form = AnnouncementForm()
    return render(
        request,
        'workspace/dashboard.html',
        {
            'releases_to_sign': releases_to_sign,
            'stats': stats,
            'projects': projects[:6],
            'my_tasks': my_tasks,
            'upcoming_milestones': upcoming_milestones,
            'announcements': announcements,
            'recent_documents': recent_documents,
            'announcement_form': announcement_form,
        },
    )


@require_POST
@login_required
def create_announcement_view(request):
    if not (request.user.is_superuser or request.user.has_workspace_permission('can_manage_directory')):
        raise PermissionDenied('You do not have permission to post announcements.')
    form = AnnouncementForm(request.POST)
    if form.is_valid():
        ann = form.save(commit=False)
        ann.author = request.user
        ann.save()
        log_audit_event(
            action='workspace.announcement.created',
            resource_type='announcement',
            resource_id=str(ann.id),
            request=request,
        )
        messages.success(request, 'Announcement published to Workspace.')
    return redirect('workspace:dashboard')


@login_required
def directory_view(request):
    q = request.GET.get('q', '').strip()
    dept_id = request.GET.get('department', '').strip()
    status = request.GET.get('status', '').strip()

    employees = Employee.objects.select_related('user', 'department', 'manager')
    if q:
        employees = employees.filter(
            Q(full_name__icontains=q)
            | Q(employee_number__icontains=q)
            | Q(title__icontains=q)
            | Q(skills__icontains=q)
            | Q(user__email__icontains=q)
        )
    if dept_id:
        employees = employees.filter(department_id=id_or_none(Department, dept_id))
    if status:
        employees = employees.filter(employment_status=status)

    departments = Department.objects.select_related('manager').all()
    return render(
        request,
        'workspace/directory.html',
        {
            'employees': employees,
            'departments': departments,
            'q': q,
            'selected_department': dept_id,
            'selected_status': status,
            'status_choices': Employee.EmploymentStatus.choices,
            'can_manage_directory': request.user.has_workspace_permission('can_manage_directory'),
        },
    )


@require_workspace_permission('can_manage_directory', resource_type='employee')
def employee_create_view(request):
    form = EmployeeForm(request.POST or None)
    dept_form = DepartmentForm()
    if request.method == 'POST':
        if request.POST.get('form_type') == 'department':
            dept_form = DepartmentForm(request.POST)
            if dept_form.is_valid():
                dept = dept_form.save()
                log_audit_event(
                    action='department.created',
                    resource_type='department',
                    resource_id=str(dept.id),
                    request=request,
                    metadata={'code': dept.code},
                )
                messages.success(request, f'Department {dept.name} created.')
                return redirect('workspace:directory')
        elif form.is_valid():
            emp = form.save()
            log_audit_event(
                action='employee.created',
                resource_type='employee',
                resource_id=str(emp.id),
                request=request,
                metadata={'employee_number': emp.employee_number},
            )
            messages.success(request, f'Employee record for {emp.full_name} created.')
            return redirect('workspace:directory')

    return render(request, 'workspace/employee_form.html', own_ids(form=form, dept_form=dept_form))


@login_required
def project_list_view(request):
    q = request.GET.get('q', '').strip()
    status = request.GET.get('status', '').strip()
    projects = _visible_projects_for(request.user)
    if q:
        projects = projects.filter(Q(code__icontains=q) | Q(name__icontains=q) | Q(objective__icontains=q))
    if status:
        projects = projects.filter(status=status)

    return render(
        request,
        'workspace/projects_list.html',
        {
            'projects': projects,
            'q': q,
            'selected_status': status,
            'status_choices': Project.Status.choices,
        },
    )


@login_required
def project_create_view(request):
    form = ProjectForm(request.POST or None, initial={'owner': request.user, 'status': Project.Status.PROPOSED})
    if request.method == 'POST' and form.is_valid():
        project = form.save(commit=False)
        if not request.user.has_workspace_permission('can_approve_projects'):
            project.status = Project.Status.PROPOSED
        project.save()
        ProjectMember.objects.get_or_create(
            project=project,
            user=project.owner,
            defaults={'project_role': 'Project Owner', 'access_scope': ProjectMember.AccessScope.LEAD},
        )
        log_audit_event(
            action='project.created',
            resource_type='project',
            resource_id=str(project.id),
            request=request,
            metadata={'code': project.code, 'status': project.status},
        )
        messages.success(request, f'Project {project.code} created.')
        return redirect('workspace:project_detail', pk=project.pk)

    return render(request, 'workspace/project_form.html', {'form': form})


@login_required
def project_detail_view(request, pk):
    project = get_object_or_404(Project.objects.select_related('owner', 'sponsor', 'department'), pk=pk)
    if not project.can_user_view(request.user):
        log_audit_event(
            action='project.access.denied',
            resource_type='project',
            resource_id=str(project.id),
            outcome=AuditEvent.Outcome.DENIED,
            request=request,
        )
        raise PermissionDenied('You do not have access to this project.')

    milestone_form = MilestoneForm()
    member_form = ProjectMemberForm()
    can_manage_project = project.can_user_manage(request.user)

    if request.method == 'POST':
        action = request.POST.get('action')
        if action == 'approve_project':
            if not request.user.has_workspace_permission('can_approve_projects'):
                raise PermissionDenied('Only authorized managers can approve projects.')
            project.status = Project.Status.APPROVED
            project.save(update_fields=['status', 'updated_at'])
            log_audit_event(
                action='project.approved',
                resource_type='project',
                resource_id=str(project.id),
                request=request,
            )
            if project.owner and project.owner != request.user:
                notify_user(
                    project.owner,
                    title=f'Project approved: {project.code} - {project.name}',
                    body=f'Approved by {request.user.full_name or request.user.email}.',
                    category=Notification.Category.APPROVAL,
                    link_url=project.get_absolute_url(),
                )
            messages.success(request, f'Project {project.code} approved.')
            return redirect('workspace:project_detail', pk=project.pk)

        if action == 'activate_project':
            if not (
                request.user.has_workspace_permission('can_manage_projects')
                or project.owner_id == request.user.id
            ):
                raise PermissionDenied('Only the project owner or manager can activate this project.')
            if project.status not in {Project.Status.APPROVED, Project.Status.ON_HOLD}:
                messages.error(request, 'Only an approved project can be moved to Active.')
                return redirect('workspace:project_detail', pk=project.pk)
            project.status = Project.Status.ACTIVE
            project.save(update_fields=['status', 'updated_at'])
            log_audit_event(
                action='project.activated',
                resource_type='project',
                resource_id=str(project.id),
                request=request,
            )
            messages.success(request, f'Project {project.code} moved to Active.')
            return redirect('workspace:project_detail', pk=project.pk)

        if action in {'add_milestone', 'add_member'} and not can_manage_project:
            raise PermissionDenied('Only the project owner, a project lead or a project manager can change the plan or the team.')

        if action == 'add_milestone':
            milestone_form = MilestoneForm(request.POST)
            if milestone_form.is_valid():
                ms = milestone_form.save(commit=False)
                ms.project = project
                if ms.status == Milestone.Status.COMPLETED:
                    ms.completed_at = timezone.now()
                ms.save()
                log_audit_event(
                    action='milestone.created',
                    resource_type='milestone',
                    resource_id=str(ms.id),
                    request=request,
                    metadata={'project_code': project.code},
                )
                messages.success(request, 'Milestone added.')
                return redirect('workspace:project_detail', pk=project.pk)

        if action == 'add_member':
            member_form = ProjectMemberForm(request.POST)
            if member_form.is_valid():
                member, created = ProjectMember.objects.update_or_create(
                    project=project,
                    user=member_form.cleaned_data['user'],
                    defaults={
                        'project_role': member_form.cleaned_data['project_role'],
                        'access_scope': member_form.cleaned_data['access_scope'],
                    },
                )
                log_audit_event(
                    action='project.member.updated',
                    resource_type='project',
                    resource_id=str(project.id),
                    request=request,
                    metadata={'member_email': member.user.email, 'scope': member.access_scope},
                )
                messages.success(request, f'{member.user} updated on {project.code}.')
                return redirect('workspace:project_detail', pk=project.pk)

    tasks = project.tasks.select_related('assignee', 'milestone').all()
    milestones = project.milestones.all()
    members = project.members.select_related('user').all()
    documents = _visible_documents_for(request.user).filter(project=project)

    return render(
        request,
        'workspace/project_detail.html',
        {
            'project': project,
            'tasks': tasks,
            'milestones': milestones,
            'members': members,
            'documents': documents,
            'milestone_form': milestone_form,
            'member_form': member_form,
            'can_manage_project': can_manage_project,
            'can_approve': request.user.has_workspace_permission('can_approve_projects'),
        },
    )


@login_required
def task_list_view(request):
    visible_projects = _visible_projects_for(request.user)
    tasks = Task.objects.select_related('project', 'assignee', 'milestone').filter(project__in=visible_projects)

    status = request.GET.get('status', '').strip()
    priority = request.GET.get('priority', '').strip()
    scope = request.GET.get('scope', '').strip()
    q = request.GET.get('q', '').strip()

    if scope == 'mine':
        tasks = tasks.filter(assignee=request.user)
    if status:
        tasks = tasks.filter(status=status)
    if priority:
        tasks = tasks.filter(priority=priority)
    if q:
        tasks = tasks.filter(Q(title__icontains=q) | Q(project__code__icontains=q) | Q(description__icontains=q))

    return render(
        request,
        'workspace/tasks_list.html',
        {
            'tasks': tasks,
            'status_choices': Task.Status.choices,
            'priority_choices': Task.Priority.choices,
            'selected_status': status,
            'selected_priority': priority,
            'selected_scope': scope,
            'q': q,
        },
    )


@login_required
def task_create_view(request):
    visible_projects = _visible_projects_for(request.user)
    initial = {'assignee': request.user}
    project_pk = request.GET.get('project')
    if project_pk:
        proj = visible_projects.filter(pk=id_or_none(visible_projects.model, project_pk)).first()
        if proj:
            initial['project'] = proj

    form = TaskForm(request.POST or None, initial=initial)
    form.fields['project'].queryset = visible_projects
    form.fields['milestone'].queryset = Milestone.objects.filter(project__in=visible_projects)

    if request.method == 'POST' and form.is_valid():
        task = form.save(commit=False)
        if not task.project.can_user_contribute(request.user):
            raise PermissionDenied('You can look at this project but not add tasks to it.')
        task.creator = request.user
        task.save()
        log_audit_event(
            action='task.created',
            resource_type='task',
            resource_id=str(task.id),
            request=request,
            metadata={'project_code': task.project.code, 'priority': task.priority},
        )
        if task.assignee and task.assignee != request.user:
            notify_user(
                task.assignee,
                title=f'Task assigned: {task.title}',
                body=f'Project {task.project.code} · Priority: {task.get_priority_display()}',
                category=Notification.Category.TASK,
                link_url=task.get_absolute_url(),
            )
        messages.success(request, f'Task "{task.title}" created.')
        return redirect('workspace:task_detail', pk=task.pk)

    return render(request, 'workspace/task_form.html', {'form': form})


@login_required
def task_detail_view(request, pk):
    task = get_object_or_404(Task.objects.select_related('project', 'assignee', 'creator', 'milestone'), pk=pk)
    if not task.project.can_user_view(request.user):
        raise PermissionDenied('You do not have access to this task.')

    comment_form = TaskCommentForm()
    if request.method == 'POST':
        action = request.POST.get('action')
        if action == 'update_status':
            new_status = request.POST.get('status')
            if not task.can_user_edit(request.user):
                raise PermissionDenied('You can look at this task but not change it.')
            if new_status in dict(Task.Status.choices):
                old_status = task.status
                task.status = new_status
                task.save(update_fields=['status', 'updated_at'])
                log_audit_event(
                    action='task.status.updated',
                    resource_type='task',
                    resource_id=str(task.id),
                    request=request,
                    metadata={'from': old_status, 'to': new_status},
                )
                messages.success(request, f'Task status updated to {task.get_status_display()}.')
            return redirect('workspace:task_detail', pk=task.pk)

        if action == 'add_comment':
            comment_form = TaskCommentForm(request.POST)
            if comment_form.is_valid():
                comment = comment_form.save(commit=False)
                comment.task = task
                comment.author = request.user
                comment.save()
                messages.success(request, 'Comment posted.')
                return redirect('workspace:task_detail', pk=task.pk)

    return render(
        request,
        'workspace/task_detail.html',
        {
            'task': task,
            'comments': task.comments.select_related('author').all(),
            'comment_form': comment_form,
            'status_choices': Task.Status.choices,
        },
    )


@login_required
def document_list_view(request):
    q = request.GET.get('q', '').strip()
    classification = request.GET.get('classification', '').strip()
    status = request.GET.get('status', '').strip()

    documents = _visible_documents_for(request.user)
    if q:
        documents = documents.filter(
            Q(title__icontains=q) | Q(folder__icontains=q) | Q(category__icontains=q)
        )
    if classification:
        documents = documents.filter(classification=classification)
    if status:
        documents = documents.filter(status=status)

    return render(
        request,
        'workspace/documents_list.html',
        {
            'documents': documents,
            'q': q,
            'selected_classification': classification,
            'selected_status': status,
            'classification_choices': Document.Classification.choices,
            'status_choices': Document.Status.choices,
        },
    )


@login_required
def document_create_view(request):
    form = DocumentForm(request.POST or None, request.FILES or None)
    form.fields['project'].queryset = _visible_projects_for(request.user)

    if request.method == 'POST' and form.is_valid():
        doc = form.save(commit=False)
        doc.owner = request.user
        doc.save()
        DocumentVersion.objects.create(
            document=doc,
            version_number=1,
            file=form.cleaned_data.get('initial_file'),
            storage_reference=form.cleaned_data.get('storage_reference', ''),
            change_notes=form.cleaned_data.get('change_notes') or 'Initial upload',
            uploaded_by=request.user,
        )
        log_audit_event(
            action='document.created',
            resource_type='document',
            resource_id=str(doc.id),
            request=request,
            metadata={'classification': doc.classification, 'folder': doc.folder},
        )
        messages.success(request, f'Document "{doc.title}" registered (v1).')
        return redirect('workspace:document_detail', pk=doc.pk)

    return render(request, 'workspace/document_form.html', {'form': form})


@login_required
def document_detail_view(request, pk):
    document = get_object_or_404(Document.objects.select_related('owner', 'project'), pk=pk)
    if not document.can_user_access(request.user):
        log_audit_event(
            action='document.access.denied',
            resource_type='document',
            resource_id=str(document.id),
            outcome=AuditEvent.Outcome.DENIED,
            request=request,
            metadata={'classification': document.classification},
        )
        raise PermissionDenied('You do not have permission to view this document.')

    version_form = DocumentVersionForm()
    if request.method == 'POST':
        action = request.POST.get('action')
        if action == 'upload_version':
            version_form = DocumentVersionForm(request.POST, request.FILES)
            if version_form.is_valid():
                latest = document.latest_version
                next_num = (latest.version_number + 1) if latest else 1
                ver = version_form.save(commit=False)
                ver.document = document
                ver.version_number = next_num
                ver.uploaded_by = request.user
                ver.save()
                document.status = Document.Status.IN_REVIEW
                document.save(update_fields=['status', 'updated_at'])
                log_audit_event(
                    action='document.version.uploaded',
                    resource_type='document',
                    resource_id=str(document.id),
                    request=request,
                    metadata={'version': ver.version_number, 'checksum': ver.sha256_checksum[:12]},
                )
                messages.success(request, f'Uploaded version v{ver.version_number}.')
                return redirect('workspace:document_detail', pk=document.pk)

        if action == 'approve_version':
            if not request.user.has_workspace_permission('can_approve_documents'):
                raise PermissionDenied('You do not have permission to approve documents.')
            version_id = request.POST.get('version_id')
            ver = sent_object_or_404(DocumentVersion, version_id, document=document)
            ver.approved_by = request.user
            ver.approved_at = timezone.now()
            ver.save(update_fields=['approved_by', 'approved_at'])
            document.status = Document.Status.APPROVED
            document.save(update_fields=['status', 'updated_at'])
            log_audit_event(
                action='document.version.approved',
                resource_type='document',
                resource_id=str(document.id),
                request=request,
                metadata={'version': ver.version_number},
            )
            if document.owner and document.owner != request.user:
                notify_user(
                    document.owner,
                    title=f'Document approved: {document.title} (v{ver.version_number})',
                    body=f'Approved by {request.user.full_name or request.user.email}.',
                    category=Notification.Category.APPROVAL,
                    link_url=document.get_absolute_url(),
                )
            messages.success(request, f'Version v{ver.version_number} approved.')
            return redirect('workspace:document_detail', pk=document.pk)

    return render(
        request,
        'workspace/document_detail.html',
        {
            'document': document,
            'versions': document.versions.select_related('uploaded_by', 'approved_by').all(),
            'version_form': version_form,
            'can_approve': request.user.has_workspace_permission('can_approve_documents'),
        },
    )


@login_required
def document_download_view(request, pk, version_id):
    document = get_object_or_404(Document, pk=pk)
    if not document.can_user_access(request.user):
        log_audit_event(
            action='document.download.denied',
            resource_type='document',
            resource_id=str(document.id),
            outcome=AuditEvent.Outcome.DENIED,
            request=request,
        )
        raise PermissionDenied('You do not have permission to download this document.')

    version = get_object_or_404(DocumentVersion, pk=version_id, document=document)
    if not version.file:
        raise Http404('No uploaded file attached to this version.')

    log_audit_event(
        action='document.downloaded',
        resource_type='document',
        resource_id=str(document.id),
        request=request,
        metadata={'version': version.version_number, 'classification': document.classification},
    )
    return FileResponse(version.file.open('rb'), as_attachment=True, filename=version.file.name.split('/')[-1])


@require_workspace_permission('can_manage_inquiries', resource_type='inquiry')
def inquiries_list_view(request):
    status = request.GET.get('status', '').strip()
    inquiry_type = request.GET.get('type', '').strip()
    inquiries = Inquiry.objects.select_related('related_product', 'related_career').all()
    if status:
        inquiries = inquiries.filter(status=status)
    if inquiry_type:
        inquiries = inquiries.filter(inquiry_type=inquiry_type)

    return render(
        request,
        'workspace/inquiries_list.html',
        {
            'inquiries': inquiries,
            'status_choices': Inquiry.Status.choices,
            'type_choices': Inquiry.InquiryType.choices,
            'selected_status': status,
            'selected_type': inquiry_type,
        },
    )


@require_workspace_permission('can_manage_inquiries', resource_type='inquiry')
def inquiry_detail_view(request, pk):
    inquiry = get_object_or_404(Inquiry.objects.select_related('related_product', 'related_career'), pk=pk)
    form = InquiryTriageForm(request.POST or None, instance=inquiry)
    if request.method == 'POST' and form.is_valid():
        form.save()
        log_audit_event(
            action='inquiry.triaged',
            resource_type='inquiry',
            resource_id=str(inquiry.id),
            request=request,
            metadata={'status': inquiry.status},
        )
        messages.success(request, 'Inquiry triage status updated.')
        return redirect('workspace:inquiry_detail', pk=inquiry.pk)

    return render(request, 'workspace/inquiry_detail.html', {'inquiry': inquiry, 'form': form})


@require_workspace_permission('can_view_audit_logs', resource_type='audit')
def audit_log_view(request):
    q = request.GET.get('q', '').strip()
    outcome = request.GET.get('outcome', '').strip()
    events = events_visible_to(request.user).select_related('actor')
    if q:
        events = events.filter(
            Q(action__icontains=q)
            | Q(actor_email__icontains=q)
            | Q(resource_type__icontains=q)
            | Q(request_id__icontains=q)
        )
    if outcome:
        events = events.filter(outcome=outcome)

    return render(
        request,
        'workspace/audit_log.html',
        {
            'events': events[:150],
            'q': q,
            'selected_outcome': outcome,
            'outcome_choices': AuditEvent.Outcome.choices,
        },
    )


# =============================================================================
# Phase 2 & 3 Views: Notifications, Meetings & Decisions, Recruitment, Finance
# =============================================================================


@login_required
def notifications_view(request):
    if request.method == 'POST':
        action = request.POST.get('action')
        if action == 'mark_all_read':
            Notification.objects.filter(recipient=request.user, is_read=False).update(is_read=True)
            messages.success(request, 'All notifications marked as read.')
        elif action == 'mark_read':
            notif_id = request.POST.get('notification_id')
            Notification.objects.filter(pk=id_or_none(Notification, notif_id), recipient=request.user).update(is_read=True)
        return redirect('workspace:notifications')

    notifications = Notification.objects.filter(recipient=request.user)[:60]
    return render(request, 'workspace/notifications.html', {'notifications': notifications})


@login_required
def meetings_list_view(request):
    cadence = request.GET.get('cadence', '').strip()
    meetings = Meeting.objects.select_related('chair', 'project').all()
    if cadence:
        meetings = meetings.filter(cadence=cadence)

    form = MeetingForm(request.POST or None)
    form.fields['project'].queryset = _visible_projects_for(request.user)
    if request.method == 'POST' and form.is_valid():
        meeting = form.save(commit=False)
        meeting.chair = request.user
        meeting.save()
        form.save_m2m()
        meeting.participants.add(request.user)
        log_audit_event(
            action='meeting.created',
            resource_type='meeting',
            resource_id=str(meeting.id),
            request=request,
            metadata={'cadence': meeting.cadence},
        )
        for participant in meeting.participants.exclude(pk=request.user.pk):
            notify_user(
                participant,
                title=f'Meeting scheduled: {meeting.title}',
                body=f'{meeting.get_cadence_display()} on {meeting.scheduled_for:%Y-%m-%d %H:%M}.',
                category=Notification.Category.MEETING,
                link_url=meeting.get_absolute_url(),
            )
        messages.success(request, f'Meeting "{meeting.title}" recorded.')
        return redirect('workspace:meeting_detail', pk=meeting.pk)

    recent_decisions = Decision.objects.select_related('meeting', 'owner')[:8]
    return render(
        request,
        'workspace/meetings_list.html',
        {
            'meetings': meetings,
            'recent_decisions': recent_decisions,
            'form': form,
            'cadence_choices': Meeting.Cadence.choices,
            'selected_cadence': cadence,
        },
    )


@login_required
def meeting_detail_view(request, pk):
    meeting = get_object_or_404(Meeting.objects.select_related('chair', 'project'), pk=pk)
    decision_form = DecisionForm(initial={'owner': request.user})
    action_form = ActionItemForm(initial={'owner': request.user})

    if request.method == 'POST':
        action = request.POST.get('action')
        if action == 'add_decision':
            decision_form = DecisionForm(request.POST)
            if decision_form.is_valid():
                dec = decision_form.save(commit=False)
                dec.meeting = meeting
                dec.save()
                log_audit_event(
                    action='meeting.decision.recorded',
                    resource_type='meeting',
                    resource_id=str(meeting.id),
                    request=request,
                    metadata={'decision': dec.title, 'status': dec.status},
                )
                messages.success(request, 'Decision recorded.')
                return redirect('workspace:meeting_detail', pk=meeting.pk)

        elif action == 'add_action_item':
            action_form = ActionItemForm(request.POST)
            if action_form.is_valid():
                item = action_form.save(commit=False)
                item.meeting = meeting
                item.save()
                if item.owner and item.owner != request.user:
                    notify_user(
                        item.owner,
                        title=f'Action item assigned: {item.description[:80]}',
                        body=f'From meeting "{meeting.title}"',
                        category=Notification.Category.MEETING,
                        link_url=meeting.get_absolute_url(),
                    )
                messages.success(request, 'Action item added.')
                return redirect('workspace:meeting_detail', pk=meeting.pk)

        elif action == 'toggle_action_item':
            item_id = request.POST.get('item_id')
            item = sent_object_or_404(ActionItem, item_id, meeting=meeting)
            item.is_completed = not item.is_completed
            item.completed_at = timezone.now() if item.is_completed else None
            item.save(update_fields=['is_completed', 'completed_at'])
            messages.info(request, 'Action item updated.')
            return redirect('workspace:meeting_detail', pk=meeting.pk)

    return render(
        request,
        'workspace/meeting_detail.html',
        {
            'meeting': meeting,
            'participants': meeting.participants.all(),
            'decisions': meeting.decisions.select_related('owner').all(),
            'action_items': meeting.action_items.select_related('owner').all(),
            **own_ids(decision_form=decision_form, action_form=action_form),
        },
    )


@require_workspace_permission('can_manage_recruitment', resource_type='recruitment')
def recruitment_list_view(request):
    stage = request.GET.get('stage', '').strip()
    applicants = Applicant.objects.select_related('role').all()
    if stage:
        applicants = applicants.filter(stage=stage)

    applicant_form = ApplicantForm()
    role_form = CareerRoleCreateForm()

    if request.method == 'POST':
        form_type = request.POST.get('form_type')
        if form_type == 'career_role':
            role_form = CareerRoleCreateForm(request.POST)
            if role_form.is_valid():
                role = role_form.save()
                log_audit_event(
                    action='recruitment.role.created',
                    resource_type='career_role',
                    resource_id=str(role.id),
                    request=request,
                    metadata={'slug': role.slug, 'is_open': role.is_open},
                )
                messages.success(request, f'Vacancy "{role.title}" created.')
                return redirect('workspace:recruitment_list')
        else:
            applicant_form = ApplicantForm(request.POST)
            if applicant_form.is_valid():
                app = applicant_form.save()
                log_audit_event(
                    action='recruitment.applicant.created',
                    resource_type='applicant',
                    resource_id=str(app.id),
                    request=request,
                    metadata={'stage': app.stage},
                )
                messages.success(request, f'Applicant "{app.full_name}" added to pipeline.')
                return redirect('workspace:applicant_detail', pk=app.pk)

    roles = CareerRole.objects.all()
    return render(
        request,
        'workspace/recruitment_list.html',
        {
            'applicants': applicants,
            'roles': roles,
            'stage_choices': Applicant.Stage.choices,
            'selected_stage': stage,
            'applicant_form': applicant_form,
            'role_form': role_form,
        },
    )


@require_workspace_permission('can_manage_recruitment', resource_type='recruitment')
def applicant_detail_view(request, pk):
    applicant = get_object_or_404(Applicant.objects.select_related('role', 'source_inquiry'), pk=pk)
    form = ApplicantUpdateForm(request.POST or None, instance=applicant)
    if request.method == 'POST' and form.is_valid():
        old_stage = applicant.stage
        form.save()
        log_audit_event(
            action='recruitment.applicant.updated',
            resource_type='applicant',
            resource_id=str(applicant.id),
            request=request,
            metadata={'from_stage': old_stage, 'to_stage': applicant.stage},
        )
        messages.success(request, f'Applicant updated to stage: {applicant.get_stage_display()}.')
        return redirect('workspace:applicant_detail', pk=applicant.pk)

    return render(request, 'workspace/applicant_detail.html', {'applicant': applicant, 'form': form})


@transaction.atomic
def _decide_expense(request, action):
    """Approve, reject or pay an expense. Whoever sent it may take it back, but somebody else approves it."""
    # The lock lets two decisions at the same moment follow each other, so that only the first one counts.
    exp = sent_object_or_404(ExpenseRecord.objects.select_for_update(), request.POST.get('expense_id'))
    wanted = ExpenseRecord.Status.APPROVED if action == 'mark_paid' else ExpenseRecord.Status.SUBMITTED
    if exp.status != wanted:
        messages.error(request, 'This expense has already been decided. Reload the page to see its state.')
        return
    if action == 'approve_expense' and exp.needs_someone_else(request.user):
        log_audit_event(
            action='finance.expense.own_approval_refused',
            resource_type='expense',
            resource_id=str(exp.id),
            outcome=AuditEvent.Outcome.DENIED,
            request=request,
        )
        messages.error(request, 'You sent this expense yourself, so somebody else has to approve it.')
        return
    if action == 'mark_paid' and not exp.second_person_approved:
        messages.error(request, 'This expense was not approved by a second person, so it cannot be paid.')
        return
    if action == 'approve_expense':
        exp.status = ExpenseRecord.Status.APPROVED
        exp.approved_by = request.user
        exp.approved_at = timezone.now()
        verb = 'approved'
    elif action == 'reject_expense':
        exp.status = ExpenseRecord.Status.REJECTED
        exp.approved_by = request.user
        exp.approved_at = timezone.now()
        verb = 'rejected'
    else:
        exp.status = ExpenseRecord.Status.PAID
        verb = 'marked paid'
    exp.save(update_fields=['status', 'approved_by', 'approved_at'])
    log_audit_event(
        action=f'finance.expense.{exp.status}',
        resource_type='expense',
        resource_id=str(exp.id),
        request=request,
        metadata={'amount': str(exp.amount), 'currency': exp.currency},
    )
    if exp.submitted_by != request.user:
        notify_user(
            exp.submitted_by,
            title=f'Expense {verb}: {exp.title}',
            body=f'{exp.currency} {exp.amount} ({exp.category.name})',
            category=Notification.Category.FINANCE,
            link_url='/workspace/finance/',
        )
    messages.success(request, f'Expense "{exp.title}" {verb}.')


@require_workspace_permission('can_access_finance', resource_type='finance')
def finance_dashboard_view(request):
    categories = BudgetCategory.objects.all()
    expenses = ExpenseRecord.objects.select_related('category', 'project', 'submitted_by', 'approved_by').all()

    category_form = BudgetCategoryForm()
    expense_form = ExpenseRecordForm()
    expense_form.fields['project'].queryset = _visible_projects_for(request.user)

    if request.method == 'POST':
        action = request.POST.get('action')
        if action == 'create_category':
            category_form = BudgetCategoryForm(request.POST)
            if category_form.is_valid():
                cat = category_form.save()
                log_audit_event(
                    action='finance.budget_category.created',
                    resource_type='budget_category',
                    resource_id=str(cat.id),
                    request=request,
                    metadata={'code': cat.code},
                )
                messages.success(request, f'Budget category {cat.code} created.')
                return redirect('workspace:finance_dashboard')

        elif action == 'submit_expense':
            expense_form = ExpenseRecordForm(request.POST)
            expense_form.fields['project'].queryset = _visible_projects_for(request.user)
            if expense_form.is_valid():
                exp = expense_form.save(commit=False)
                exp.submitted_by = request.user
                exp.save()
                log_audit_event(
                    action='finance.expense.submitted',
                    resource_type='expense',
                    resource_id=str(exp.id),
                    request=request,
                    metadata={'category': exp.category.code, 'amount': str(exp.amount), 'currency': exp.currency},
                )
                messages.success(request, f'Expense "{exp.title}" submitted for approval.')
                return redirect('workspace:finance_dashboard')

        elif action in {'approve_expense', 'reject_expense', 'mark_paid'}:
            if not request.user.has_workspace_permission('can_approve_expenses'):
                log_audit_event(
                    action='permission.denied.can_approve_expenses',
                    resource_type='finance',
                    outcome=AuditEvent.Outcome.DENIED,
                    request=request,
                )
                raise PermissionDenied('Only authorized finance approvers can change expense approval status.')
            _decide_expense(request, action)
            return redirect('workspace:finance_dashboard')

    total_planned = categories.aggregate(total=Sum('planned_annual_amount'))['total'] or 0
    total_approved = (
        expenses.filter(status__in=[ExpenseRecord.Status.APPROVED, ExpenseRecord.Status.PAID]).aggregate(
            total=Sum('amount')
        )['total']
        or 0
    )
    pending_count = expenses.filter(status=ExpenseRecord.Status.SUBMITTED).count()
    shown = list(expenses[:50])
    for expense in shown:
        expense.is_own = expense.needs_someone_else(request.user)

    return render(
        request,
        'workspace/finance_dashboard.html',
        {
            'categories': categories,
            'expenses': shown,
            'total_planned': total_planned,
            'total_approved': total_approved,
            'pending_count': pending_count,
            **own_ids(category_form=category_form, expense_form=expense_form),
            'can_approve_expenses': request.user.has_workspace_permission('can_approve_expenses'),
        },
    )

