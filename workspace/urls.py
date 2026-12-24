from django.urls import path

from workspace import views

app_name = 'workspace'

urlpatterns = [
    path('', views.dashboard_view, name='dashboard'),
    path('announcements/create/', views.create_announcement_view, name='create_announcement'),
    path('notifications/', views.notifications_view, name='notifications'),
    path('directory/', views.directory_view, name='directory'),
    path('directory/new/', views.employee_create_view, name='employee_create'),
    path('projects/', views.project_list_view, name='projects_list'),
    path('projects/new/', views.project_create_view, name='project_create'),
    path('projects/<uuid:pk>/', views.project_detail_view, name='project_detail'),
    path('tasks/', views.task_list_view, name='tasks_list'),
    path('tasks/new/', views.task_create_view, name='task_create'),
    path('tasks/<uuid:pk>/', views.task_detail_view, name='task_detail'),
    path('documents/', views.document_list_view, name='documents_list'),
    path('documents/new/', views.document_create_view, name='document_create'),
    path('documents/<uuid:pk>/', views.document_detail_view, name='document_detail'),
    path('documents/<uuid:pk>/download/<int:version_id>/', views.document_download_view, name='document_download'),
    path('meetings/', views.meetings_list_view, name='meetings_list'),
    path('meetings/<uuid:pk>/', views.meeting_detail_view, name='meeting_detail'),
    path('recruitment/', views.recruitment_list_view, name='recruitment_list'),
    path('recruitment/<uuid:pk>/', views.applicant_detail_view, name='applicant_detail'),
    path('finance/', views.finance_dashboard_view, name='finance_dashboard'),
    path('inquiries/', views.inquiries_list_view, name='inquiries_list'),
    path('inquiries/<int:pk>/', views.inquiry_detail_view, name='inquiry_detail'),
    path('audit/', views.audit_log_view, name='audit_log'),
]
