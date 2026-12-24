"""Workspace pages for the releases of AI models, under /workspace/ai/."""

from django.urls import path

from ai_cloud import views

app_name = 'ai_cloud'

urlpatterns = [
    path('', views.release_list_view, name='releases'),
    path('new/', views.release_new_view, name='release_new'),
    path('releases/<uuid:pk>/', views.release_view, name='release'),
]
