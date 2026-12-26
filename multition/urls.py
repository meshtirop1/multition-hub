from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.contrib.sitemaps.views import sitemap
from django.urls import include, path

from accounts.views import workspace_login_view
from divisions.sitemaps import DivisionSitemap
from website.sitemaps import (
    ApprovedPaperSitemap,
    CareerRoleSitemap,
    CustomSitePageSitemap,
    DivisionModuleSitemap,
    InternProfileSitemap,
    InternshipOpportunitySitemap,
    NewsArticleSitemap,
    PortalLandingSitemap,
    ProductSitemap,
    PublishingArticleSitemap,
    PublishingAuthorSitemap,
    PublishingIssueSitemap,
    PublishingJournalSitemap,
    ResearchCallSitemap,
    ServiceOfferingSitemap,
    StaticWebsiteSitemap,
)

admin.site.site_header = 'Multition Health Tech - Administration'
admin.site.site_title = 'Multition Health Tech Admin'
admin.site.index_title = 'Platform Governance & Content Management'

sitemaps = {
    'static': StaticWebsiteSitemap,
    'divisions': DivisionSitemap,
    'portals': PortalLandingSitemap,
    'division-modules': DivisionModuleSitemap,
    'pages': CustomSitePageSitemap,
    'services': ServiceOfferingSitemap,
    'products': ProductSitemap,
    'insights': NewsArticleSitemap,
    'careers': CareerRoleSitemap,
    'papers': ApprovedPaperSitemap,
    'calls': ResearchCallSitemap,
    'journals': PublishingJournalSitemap,
    'articles': PublishingArticleSitemap,
    'internships': InternshipOpportunitySitemap,
    'journal-issues': PublishingIssueSitemap,
    'authors': PublishingAuthorSitemap,
    'interns': InternProfileSitemap,
}

urlpatterns = [
    # The admin has no sign-in of its own, so the limits and the second factor of the workspace hold there too.
    path('admin/login/', workspace_login_view),
    path('admin/', admin.site.urls),
    path('sitemap.xml', sitemap, {'sitemaps': sitemaps}, name='django.contrib.sitemaps.views.sitemap'),
    path('api/v1/', include('api.urls')),
    path('publishing/portal/messages/', include('chat.urls', namespace='publishing_chat')),
    path('publishing/', include('publishing.urls')),
    path('internships/portal/labelling/', include('annotation.labelling_urls', namespace='intern_labelling')),
    path('internships/portal/messages/', include('chat.urls', namespace='internships_chat')),
    path('internships/', include('internships.urls')),
    path('partner-portal/', include('research.partner_urls')),
    path('account/', include('accounts.public_urls')),
    path('workspace/', include('accounts.urls')),
    path('workspace/research/', include('research.urls')),
    path('workspace/deployments/', include('deployments.urls')),
    path('workspace/security-ops/', include('security_ops.urls')),
    path('workspace/payments/', include('payments.urls')),
    path('workspace/labelling/', include('annotation.labelling_urls', namespace='labelling')),
    path('workspace/checking/', include('annotation.checking_urls')),
    path('workspace/annotation/', include('annotation.desk_urls')),
    path('workspace/services/', include('services.urls')),
    path('workspace/ai/', include('ai_cloud.urls')),
    path('workspace/', include('workspace.urls')),
    path('', include('research.public_urls')),
    path('', include('website.urls')),
    # Last on purpose: a division can never take an address that already exists.
    path('', include('services.public_urls')),
    path('', include('divisions.urls')),
]

if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
