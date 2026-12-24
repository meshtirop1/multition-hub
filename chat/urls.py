"""
The pages of the chat. ``multition.urls`` includes them twice: in the publishing and in the internship portal.

Each address has the session and the conversations of its own portal. ``{% url 'chat:...' %}`` stays in the portal of
the page it is on.
"""

from django.urls import path

from chat import views

app_name = 'chat'

urlpatterns = [
    path('', views.conversations_view, name='conversations'),
    path('<uuid:record_id>/', views.conversation_view, name='conversation'),
    path('<uuid:record_id>/news/', views.news_view, name='news'),
    path('<uuid:record_id>/<int:number>/take-back/', views.take_back_view, name='take_back'),
]
