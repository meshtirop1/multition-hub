from django.urls import path

from website import views
from website.feeds import PublicUpdatesFeed

app_name = 'website'

urlpatterns = [
    path('', views.home_view, name='home'),
    path('about/', views.about_view, name='about'),
    path('technologies/', views.technologies_moved_view, name='technologies'),
    path('technologies/<slug:slug>/', views.product_detail_view, name='product_detail'),
    path('research/', views.research_public_view, name='research'),
    path('partnerships/', views.partnerships_view, name='partnerships'),
    path('careers/', views.careers_list_view, name='careers'),
    path('careers/<slug:slug>/', views.career_detail_view, name='career_detail'),
    path('insights/', views.insights_list_view, name='insights'),
    path('insights/<slug:slug>/', views.insight_detail_view, name='insight_detail'),
    path('contact/', views.contact_view, name='contact'),
    path('legal/privacy/', views.legal_privacy_view, name='legal_privacy'),
    path('legal/terms/', views.legal_terms_view, name='legal_terms'),
    path('legal/accessibility/', views.legal_accessibility_view, name='legal_accessibility'),
    path('p/<slug:slug>/', views.custom_page_view, name='custom_page'),
    path('feed.xml', PublicUpdatesFeed(), name='rss_feed'),
    path('robots.txt', views.robots_txt_view, name='robots_txt'),
    path('<slug:name>.txt', views.indexnow_key_view, name='indexnow_key'),
    path('favicon.ico', views.favicon_ico_view, name='favicon_ico'),
]
