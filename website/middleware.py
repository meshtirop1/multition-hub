"""SEO HTTP header governance middleware.

Enforces strict `X-Robots-Tag` protection across all sensitive, internal, authenticated,
API, checkout, and media routes so search engines never index private or operational data,
while keeping public indexable pages cleanly crawlable.
"""

SENSITIVE_PATH_PREFIXES = (
    '/admin/',
    '/workspace/',
    '/partner-portal/',
    '/api/',
    '/research/submissions/',
    '/publishing/portal/',
    '/publishing/login/',
    '/publishing/register/',
    '/publishing/account/',
    '/publishing/webhooks/',
    '/publishing/coauthor-confirm/',
    '/internships/portal/',
    '/internships/login/',
    '/internships/register/',
    '/internships/account/',
    '/internships/webhooks/',
    '/account/',
    '/media/',
)


class SeoHeadersMiddleware:
    """Attach strict X-Robots-Tag headers to sensitive and query-filtered routes."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        path = request.path or '/'

        if any(path.startswith(prefix) for prefix in SENSITIVE_PATH_PREFIXES) or path in (
            '/admin',
            '/workspace',
            '/partner-portal',
        ):
            response['X-Robots-Tag'] = 'noindex, nofollow, noarchive, nosnippet'
        elif robots := getattr(request, 'robots', ''):
            response.setdefault('X-Robots-Tag', robots)
        elif request.GET and not path.startswith('/static/'):
            # Prevent crawl-budget duplication on search/filter query URLs (?q=, ?category=, ?product=)
            response.setdefault('X-Robots-Tag', 'noindex, follow')

        return response
