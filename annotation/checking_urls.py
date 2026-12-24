"""The pages of checkers and clinicians, in the workspace only."""

from django.urls import path

from annotation import checking_views as views

app_name = 'checking'

urlpatterns = [
    path('', views.projects_view, name='projects'),
    path('<uuid:pk>/', views.project_view, name='project'),
    path('items/<uuid:pk>/', views.item_view, name='item'),
    path('items/<uuid:pk>/content/', views.content_view, name='content'),
    path('items/<uuid:pk>/settle/', views.settle_view, name='settle'),
    path('batches/<uuid:pk>/', views.batch_view, name='batch'),
    path('items/<uuid:pk>/known/', views.known_view, name='known'),
    path('items/<uuid:pk>/known/save/', views.save_known_view, name='save_known'),
]
