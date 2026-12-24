"""The pages of coordinators and division managers, in the workspace only."""

from django.urls import path

from annotation import desk_views as views

app_name = 'annotation'

urlpatterns = [
    path('', views.projects_view, name='projects'),
    path('new/<uuid:pk>/', views.new_view, name='new'),
    path('<uuid:pk>/', views.project_view, name='project'),
    path('<uuid:pk>/guide/', views.guide_view, name='guide'),
    path('<uuid:pk>/guide/write/', views.write_guide_view, name='write_guide'),
    path('batches/<uuid:pk>/', views.batch_view, name='batch'),
    path('items/<uuid:pk>/', views.item_view, name='item'),
    path('items/<uuid:pk>/content/', views.content_view, name='content'),
    path('results/<uuid:pk>/', views.result_view, name='result'),
]
