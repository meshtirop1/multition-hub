"""
The pages of annotators. ``multition.urls`` includes them twice: in the workspace and in the internship portal.

``{% url 'labelling:...' %}`` stays in the portal of the page it is on.
"""

from django.urls import path

from annotation import labelling_views as views

app_name = 'labelling'

urlpatterns = [
    path('', views.work_view, name='work'),
    path('<uuid:pk>/', views.screen_view, name='screen'),
    path('<uuid:pk>/next/', views.next_view, name='next'),
    path('<uuid:pk>/guide/', views.guide_view, name='guide'),
    path('<uuid:pk>/numbers/', views.numbers_view, name='numbers'),
    path('tasks/<uuid:pk>/content/', views.content_view, name='content'),
    path('tasks/<uuid:pk>/save/', views.save_view, name='save'),
    path('tasks/<uuid:pk>/ask/', views.ask_view, name='ask'),
    path('tasks/<uuid:pk>/keep/', views.keep_view, name='keep'),
]
