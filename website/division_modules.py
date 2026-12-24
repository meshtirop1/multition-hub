"""Tells the division registry which divisions have public products and news."""

from divisions.registry import Highlight, register_module
from website.models import NewsArticle, Product


def divisions_with_products():
    return Product.objects.filter(is_published=True).order_by().values_list('division_id', flat=True).distinct()


def divisions_with_news():
    return NewsArticle.objects.filter(is_published=True).order_by().values_list('division_id', flat=True).distinct()


def product_highlights(division_id, limit):
    products = Product.objects.filter(is_published=True, division_id=division_id)
    return [
        Highlight(product.name, product.get_absolute_url(), product.technology_area, product.get_maturity_stage_display())
        for product in products.only('slug', 'name', 'technology_area', 'maturity_stage')[:limit]
    ]


def register():
    register_module(
        'products',
        published_division_ids=divisions_with_products,
        watches=[Product],
        highlights=product_highlights,
        view='website.division_views.products',
    )
    register_module(
        'news',
        published_division_ids=divisions_with_news,
        watches=[NewsArticle],
        view='website.division_views.news',
    )
