"""Workspace pages for the releases of AI models and the contracts for them, under /workspace/ai/."""

from django.urls import path

from ai_cloud import contract_views, views

app_name = 'ai_cloud'

urlpatterns = [
    path('', views.release_list_view, name='releases'),
    path('new/', views.release_new_view, name='release_new'),
    path('releases/<uuid:pk>/', views.release_view, name='release'),
    path('contracts/', contract_views.contract_list_view, name='contracts'),
    path('contracts/new/', contract_views.contract_new_view, name='contract_new'),
    path('contracts/<uuid:pk>/', contract_views.contract_view, name='contract'),
]
