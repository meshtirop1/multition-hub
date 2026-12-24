"""Product and news lists of one division. Called through the division registry, see docs/DIVISIONS.md."""

from divisions.listing import render_module_list
from divisions.registry import Module
from website.cms import get_cms_context
from website.models import NewsArticle, Product


def products(request, division):
    records = Product.objects.public().filter(division=division)
    authorized = records.filter(maturity_stage=Product.MaturityStage.AUTHORIZED).exists()
    return render_module_list(
        request,
        division,
        Module.PRODUCTS,
        'website/division_products.html',
        records=records.only('name', 'slug', 'tagline', 'maturity_stage', 'claim_boundary').order_by(
            'display_order', 'name', 'pk'
        ),
        heading='Products, at their real stage',
        description=f'What {division.full_name} is building, how far each product has come and what may be said about it.',
        link=lambda product: (product.name, product.get_absolute_url()),
        context={
            'none_authorized': not authorized,
            # The meaning of each stage is edited in Admin, Site Pages, Solutions & Products. The table speaks
            # about clinical approval, so only regulated divisions show it.
            'stage_sections': (
                get_cms_context('technologies')['cms_groups'].get('taxonomy', []) if division.is_regulated else []
            ),
        },
    )


def news(request, division):
    return render_module_list(
        request,
        division,
        Module.NEWS,
        'website/division_news.html',
        records=NewsArticle.objects.public()
        .filter(division=division)
        .defer('body')
        .order_by('-published_at', '-created_at', 'pk'),
        heading='News',
        description=f'Announcements, events and research summaries from {division.full_name}.',
        link=lambda article: (article.title, article.get_absolute_url()),
    )
