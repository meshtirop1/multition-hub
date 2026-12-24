from django.utils.functional import SimpleLazyObject

from website.models import SitePage, SiteSettings
from website.navigation import SiteFrame, products_url
from website.seo import build_base_seo

APP_NAMESPACE_TO_ASSET_APP = {
    'website': 'website',
    'accounts': 'accounts',
    'workspace': 'workspace',
    'research': 'research',
    'research_public': 'research',
    'partner_portal': 'research',
    'publishing': 'publishing',
    'internships': 'internships',
    'deployments': 'deployments',
    'security_ops': 'security_ops',
    'api': 'api',
    'services': 'services',
    'service_pages': 'services',
    'ai_cloud': 'services',  # Its pages use the same parts.
    'labelling': 'annotation',
    'checking': 'annotation',
    'annotation': 'annotation',
    'chat': 'chat',
}

KNOWN_ASSET_APPS = frozenset(APP_NAMESPACE_TO_ASSET_APP.values())


def resolve_app_assets(request):
    """Map the active Django route to its owning app's CSS and JS asset paths."""
    match = getattr(request, 'resolver_match', None)
    if not match:
        return None

    app_name = None
    for candidate in (match.namespace, match.app_name):
        if candidate and candidate in APP_NAMESPACE_TO_ASSET_APP:
            app_name = APP_NAMESPACE_TO_ASSET_APP[candidate]
            break

    if not app_name and getattr(match, 'func', None):
        top_module = getattr(match.func, '__module__', '').split('.')[0]
        if top_module in KNOWN_ASSET_APPS:
            app_name = top_module

    if not app_name:
        return None

    return {
        'app': app_name,
        'css': f'{app_name}/css/{app_name}.css',
        'js': f'{app_name}/js/{app_name}.js',
    }


def site_metadata(request):
    site_settings = SiteSettings.load()
    site_dict = site_settings.as_site_dict()
    try:
        custom_pages = list(
            SitePage.objects.filter(is_custom_page=True, is_published=True).only(
                'slug', 'nav_label', 'route_path'
            )
        )
    except Exception:
        custom_pages = []
    return {
        'SITE': site_dict,
        'SITE_SETTINGS': site_settings,
        'CUSTOM_SITE_PAGES': custom_pages,
        # Only the pages that print it ask for it. An error page must also work while the database is down.
        'SEO': SimpleLazyObject(lambda: build_base_seo(request, site_dict)),
        'APP_ASSETS': resolve_app_assets(request),
        'SITE_FRAME': SiteFrame(request),
        'PRODUCTS_URL': SimpleLazyObject(products_url),
    }
