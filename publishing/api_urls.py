from django.urls import include, path
from rest_framework.routers import SimpleRouter

from publishing import api

router = SimpleRouter()
router.register(r'journals', api.PublicJournalViewSet, basename='api-publishing-journals')
router.register(r'templates', api.PublicTemplateViewSet, basename='api-publishing-templates')
router.register(r'publications', api.PublicPublicationViewSet, basename='api-publishing-publications')
router.register(r'manuscripts', api.ScopedManuscriptViewSet, basename='api-publishing-manuscripts')
router.register(r'reviews', api.ScopedPeerReviewViewSet, basename='api-publishing-reviews')

urlpatterns = [
    path('dashboard-stats/', api.publishing_dashboard_stats_api, name='api-publishing-stats'),
    path('', include(router.urls)),
]
