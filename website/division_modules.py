"""Tells the division registry which divisions have public products and news."""

from divisions.registry import register_module
from website.models import NewsArticle, Product


def divisions_with_products():
    return Product.objects.filter(is_published=True).order_by().values_list('division_id', flat=True).distinct()


def divisions_with_news():
    return NewsArticle.objects.filter(is_published=True).order_by().values_list('division_id', flat=True).distinct()


def register():
    register_module('products', published_division_ids=divisions_with_products, watches=[Product])
    register_module('news', published_division_ids=divisions_with_news, watches=[NewsArticle])
