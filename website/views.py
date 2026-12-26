import logging

from django.conf import settings
from django.contrib import messages
from django.core.mail import send_mail
from django.core.paginator import Paginator
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone

from accounts.audit import log_audit_event
from deployments.billing import any_package_for_sale
from divisions.registry import Module
from divisions.services import contact_form_url, division_frame, live_division, live_divisions, module_is_on, published_module_url
from multition.addresses import main_url
from research.models import Publication, ResearchStudy
from publishing.models import Journal
from publishing.services.rate_limit import check_rate_limit
from publishing.services.reading_help import journals_that_offer_it
from website import indexnow
from website.cms import get_cms_context
from website.forms import CareerInquiryForm, ContactInquiryForm, PartnershipInquiryForm
from website.home import home_paths, models_link
from website.models import CareerRole, Inquiry, NewsArticle, Product, SitePage
from website.seo import (
    build_item_list_schema,
    build_job_posting_schema,
    build_news_article_schema,
    build_page_seo_bundle,
    build_product_schema,
    build_webpage_schema,
    list_page_seo,
    page_title,
)


def _cms_page_seo(request, cms_ctx: dict, *, fallback_title: str, page_type: str = 'WebPage', breadcrumbs=None, extra_schemas=None):
    page = cms_ctx.get('cms_page')
    title = page.meta_title if page and page.meta_title else fallback_title
    description = (
        page.meta_description
        if page and page.meta_description
        else (page.lead_paragraph[:240] if page and page.lead_paragraph else '')
    )
    schemas = [
        build_webpage_schema(
            request,
            title=title,
            description=description,
            page_type=page_type,
            date_modified=page.updated_at if page else None,
        )
    ]
    if extra_schemas:
        schemas.extend(extra_schemas)
    return build_page_seo_bundle(
        request,
        title=title,
        description=description,
        breadcrumbs=breadcrumbs,
        schemas=schemas,
    )


logger = logging.getLogger(__name__)

LIST_PAGE_SIZE = 20


def _notify_inquiry(inquiry: Inquiry, request):
    """Send internal notification via Django email backend and log non-sensitive audit record."""
    log_audit_event(
        action='website.inquiry.submitted',
        resource_type='inquiry',
        resource_id=str(inquiry.id),
        request=request,
        metadata={'inquiry_type': inquiry.inquiry_type, 'organization': inquiry.organization},
    )
    try:
        send_mail(
            subject=f'[Multition Website] {inquiry.get_inquiry_type_display()}: {inquiry.subject}',
            message=(
                f'New inquiry received via the Multition Health Tech website.\n\n'
                f'Type: {inquiry.get_inquiry_type_display()}\n'
                f'Name: {inquiry.full_name}\n'
                f'Email: {inquiry.email}\n'
                f'Organization: {inquiry.organization or "-"}\n'
                f'Role: {inquiry.role_title or "-"}\n'
                f'Division: {inquiry.division.name if inquiry.division else "-"}\n'
                f'Product: {inquiry.related_product.name if inquiry.related_product else "-"}\n\n'
                f'Message:\n{inquiry.message}\n'
            ),
            from_email=settings.DEFAULT_FROM_EMAIL,
            recipient_list=[settings.MULTITION_CONTACT_INBOX],
            fail_silently=False,
        )
    except Exception as exc:
        logger.warning('Website inquiry notification email failed for inquiry %s: %s', inquiry.id, exc)


def _may_send(request, key: str, cooldown_seconds: int = 20) -> bool:
    """The session stops a double click. The address counts too, because a visitor can leave the cookie out."""
    last_ts = request.session.get(key)
    now_ts = int(timezone.now().timestamp())
    if last_ts and (now_ts - int(last_ts)) < cooldown_seconds:
        return False
    if not check_rate_limit(request, scope='website-inquiry', limit=20, window_seconds=3600, by_address=True)[0]:
        return False
    request.session[key] = now_ts
    return True


def home_view(request):
    cms_ctx = get_cms_context('home')
    seo_ctx = _cms_page_seo(
        request,
        cms_ctx,
        fallback_title='Multition | Research, software and AI from Nairobi, Kenya',
    )
    models = models_link()
    context = {
        'divisions': live_divisions(),
        'paths': home_paths(cms_ctx['cms_groups'].get('paths', []), models['url']),
        'models_link': models,
        'models_for_sale': any_package_for_sale(),
        # A medical product counts even when it has no public page: the sentence is about all of our work.
        'cleared_device_exists': Product.objects.filter(
            division__is_regulated=True, maturity_stage=Product.MaturityStage.AUTHORIZED
        ).exists(),
        'latest_insights': NewsArticle.objects.public()[:3],
        **cms_ctx,
        **seo_ctx,
    }
    return render(request, 'website/home.html', context)


def about_view(request):
    cms_ctx = get_cms_context('about')
    seo_ctx = _cms_page_seo(
        request,
        cms_ctx,
        fallback_title='About | Multition',
        page_type='AboutPage',
        breadcrumbs=[('About', reverse('website:about'))],
    )
    return render(request, 'website/about.html', {**cms_ctx, **seo_ctx})


def technologies_moved_view(request):
    """/technologies/ listed the products of Health before divisions existed, so it leads to them for good."""
    target = published_module_url('health', Module.PRODUCTS)
    if not target:
        # Nothing to show there today. Temporary, so browsers do not remember it.
        return redirect('website:home')
    if request.META.get('QUERY_STRING'):
        target = f"{target}?{request.META['QUERY_STRING']}"
    return redirect(target, permanent=True)


def product_detail_view(request, slug):
    product = get_object_or_404(Product.objects.public().select_related('division'), slug=slug)
    division = product.division
    division_products_url = published_module_url(division.slug, Module.PRODUCTS)
    other_products = Product.objects.public().filter(division=division).exclude(pk=product.pk)
    # The partnerships page speaks about hospitals and clinical data. Other divisions use the contact form.
    if division.is_regulated:
        discuss_url = f"{reverse('website:partnerships')}?product={product.slug}"
    else:
        discuss_url = contact_form_url(division, product=product.slug)
    seo_ctx = build_page_seo_bundle(
        request,
        title=f'{product.name} | {division.full_name}',
        description=product.tagline,
        breadcrumbs=[
            *([(f'{division.name} products', division_products_url)] if division_products_url else []),
            (product.name, product.get_absolute_url()),
        ],
        schemas=[build_product_schema(request, product)],
    )
    return render(
        request,
        'website/product_detail.html',
        {
            'product': product,
            'products_url': division_products_url,
            'discuss_url': discuss_url,
            **division_frame(product.division_id),
            'other_products': other_products,
            **seo_ctx,
        },
    )


def research_public_view(request):
    public_studies = ResearchStudy.objects.public()[:LIST_PAGE_SIZE]
    public_publications = Publication.objects.public()[:LIST_PAGE_SIZE]
    cms_ctx = get_cms_context('research')
    seo_ctx = _cms_page_seo(
        request,
        cms_ctx,
        fallback_title='Research | Multition',
        page_type='CollectionPage',
        breadcrumbs=[('Research', reverse('website:research'))],
    )
    return render(
        request,
        'website/research.html',
        {
            'public_studies': public_studies,
            'public_publications': public_publications,
            **cms_ctx,
            **seo_ctx,
        },
    )


def partnerships_view(request):
    initial = {}
    product_slug = request.GET.get('product')
    if product_slug:
        prod = Product.objects.public().filter(slug=product_slug).first()
        if prod:
            initial['related_product'] = prod

    form = PartnershipInquiryForm(request.POST or None, initial=initial)
    if request.method == 'POST' and form.is_valid():
        if not _may_send(request, 'last_partnership_submit'):
            messages.warning(request, 'You have sent several messages in a short time. Please try again later.')
        else:
            inquiry = form.save(commit=False)
            inquiry.inquiry_type = (
                Inquiry.InquiryType.PILOT if inquiry.related_product else Inquiry.InquiryType.PARTNERSHIP
            )
            inquiry.save()
            _notify_inquiry(inquiry, request)
            messages.success(
                request,
                'Thank you. We have your message and will answer by email.',
            )
            return redirect('website:partnerships')

    cms_ctx = get_cms_context('partnerships')
    seo_ctx = _cms_page_seo(
        request,
        cms_ctx,
        fallback_title='Partnerships | Multition',
        page_type='WebPage',
        breadcrumbs=[('Partnerships', reverse('website:partnerships'))],
    )
    return render(request, 'website/partnerships.html', {'form': form, **cms_ctx, **seo_ctx})


def careers_list_view(request):
    open_roles = CareerRole.objects.filter(is_open=True)
    form = CareerInquiryForm(request.POST or None)
    if request.method == 'POST' and form.is_valid():
        if not _may_send(request, 'last_career_submit'):
            messages.warning(request, 'You have sent several messages in a short time. Please try again later.')
        else:
            inquiry = form.save(commit=False)
            inquiry.inquiry_type = Inquiry.InquiryType.CAREERS
            inquiry.save()
            _notify_inquiry(inquiry, request)
            messages.success(
                request,
                'Thank you. We have your message and will write to you if we have a role for you.',
            )
            return redirect('website:careers')

    cms_ctx = get_cms_context('careers')
    seo_ctx = _cms_page_seo(
        request,
        cms_ctx,
        fallback_title='Careers | Multition',
        page_type='CollectionPage',
        breadcrumbs=[('Careers', reverse('website:careers'))],
        extra_schemas=[
            build_item_list_schema(
                request,
                'Open roles at Multition',
                [(r.title, r.get_absolute_url()) for r in open_roles],
            )
        ],
    )
    return render(
        request,
        'website/careers.html',
        {'open_roles': open_roles, 'form': form, **cms_ctx, **seo_ctx},
    )


def career_detail_view(request, slug):
    role = get_object_or_404(CareerRole, slug=slug, is_open=True)
    form = CareerInquiryForm(
        request.POST or None,
        initial={'role_title': role.title, 'subject': f'Application: {role.title}'},
    )
    if request.method == 'POST' and form.is_valid():
        if not _may_send(request, 'last_career_submit'):
            messages.warning(request, 'You have sent several messages in a short time. Please try again later.')
        else:
            inquiry = form.save(commit=False)
            inquiry.inquiry_type = Inquiry.InquiryType.CAREERS
            inquiry.related_career = role
            inquiry.save()
            _notify_inquiry(inquiry, request)
            messages.success(request, f'Thank you. We have your application for {role.title}.')
            return redirect('website:career_detail', slug=role.slug)

    seo_ctx = build_page_seo_bundle(
        request,
        title=page_title(role.title, 'Careers | Multition', always=True),
        description=role.summary[:240],
        breadcrumbs=[
            ('Careers', reverse('website:careers')),
            (role.title, role.get_absolute_url()),
        ],
        schemas=[build_job_posting_schema(request, role)],
    )
    return render(request, 'website/career_detail.html', {'role': role, 'form': form, **seo_ctx})


def insights_list_view(request):
    # An unknown category shows all news.
    label = dict(NewsArticle.Category.choices).get(request.GET.get('category', ''), '')
    category = request.GET['category'] if label else ''
    articles = NewsArticle.objects.public()
    if category:
        articles = articles.filter(category=category)
    page = Paginator(articles, LIST_PAGE_SIZE).get_page(request.GET.get('page'))
    cms_ctx = get_cms_context('insights')
    seo_ctx = _cms_page_seo(
        request,
        cms_ctx,
        fallback_title='News | Multition',
        page_type='CollectionPage',
        breadcrumbs=[('News', reverse('website:insights'))],
        extra_schemas=[
            build_item_list_schema(
                request,
                'News of Multition',
                [(article.title, article.get_absolute_url()) for article in page],
            )
        ],
    )
    seo_ctx['page_seo'].update(list_page_seo(request, page, seo_ctx['page_seo']['title']))
    return render(
        request,
        'website/insights.html',
        {
            'page_obj': page,
            'list_url': request.path,
            'pagination_query': f'category={category}' if category else '',
            'active_category': category,
            'active_label': label,
            'categories': NewsArticle.Category.choices,
            **cms_ctx,
            **seo_ctx,
        },
    )


def insight_detail_view(request, slug):
    article = get_object_or_404(NewsArticle.objects.public(), slug=slug)
    recent_articles = NewsArticle.objects.public().exclude(pk=article.pk)[:3]
    seo_ctx = build_page_seo_bundle(
        request,
        title=page_title(article.title, 'News | Multition', 'Multition'),
        description=article.summary,
        og_type='article',
        breadcrumbs=[
            ('News', reverse('website:insights')),
            (article.title, article.get_absolute_url()),
        ],
        schemas=[build_news_article_schema(request, article)],
    )
    return render(
        request,
        'website/insight_detail.html',
        {'article': article, 'recent_articles': recent_articles, **seo_ctx},
    )


# Subjects a link to the contact form can ask for with ?topic=
CONTACT_TOPICS = {'editorial-board': 'Editorial board', 'data-labelling': 'Data labelling'}


def _contact_initial(request, division, products) -> dict:
    """What the address says about the message: ``product``, ``division`` and ``topic``, all optional."""
    product = products.filter(slug=request.GET.get('product', '')).first()
    if product:
        return {'related_product': product, 'inquiry_type': Inquiry.InquiryType.PILOT}
    topic = CONTACT_TOPICS.get(request.GET.get('topic', ''), '')
    if division is None:
        return {'subject': topic}
    if not topic and not module_is_on(division, Module.SERVICES):
        return {'subject': f'Question: {division.name}'}
    return {
        'subject': f"{topic or 'Service request'}: {division.name}",
        'inquiry_type': Inquiry.InquiryType.PARTNERSHIP,
    }


def contact_view(request):
    # "Request a service" buttons add the division. The form posts back to the same address and keeps it. The
    # page says where the message goes, so the form then offers only the products of that division.
    division = live_division(request.GET.get('division', ''))
    products = Product.objects.public()
    if division:
        products = products.filter(division=division)

    form = ContactInquiryForm(
        request.POST or None,
        initial=_contact_initial(request, division, products),
        products=products,
        division=division,
    )
    if request.method == 'POST' and form.is_valid():
        if not _may_send(request, 'last_contact_submit'):
            messages.warning(request, 'You have sent several messages in a short time. Please try again later.')
        else:
            inquiry = form.save(commit=False)
            if division:
                inquiry.division = division
            inquiry.save()
            _notify_inquiry(inquiry, request)
            messages.success(
                request,
                'Thank you. We have your message and will answer by email.',
            )
            return redirect('website:contact')

    cms_ctx = get_cms_context('contact')
    seo_ctx = _cms_page_seo(
        request,
        cms_ctx,
        fallback_title='Contact | Multition',
        page_type='ContactPage',
        breadcrumbs=[('Contact', reverse('website:contact'))],
    )
    return render(request, 'website/contact.html', {'form': form, 'request_division': division, **cms_ctx, **seo_ctx})


def legal_privacy_view(request):
    cms_ctx = get_cms_context('legal-privacy')
    seo_ctx = _cms_page_seo(
        request,
        cms_ctx,
        fallback_title='Privacy policy | Multition',
        page_type='WebPage',
        breadcrumbs=[('Privacy Policy', reverse('website:legal_privacy'))],
    )
    return render(request, 'website/legal_privacy.html', {
        **cms_ctx, **seo_ctx,
        'journals_with_reading_help': journals_that_offer_it(Journal.objects.public()),
        'reading_help_days': settings.PUBLISHING_READING_HELP_DAYS_KEPT,
    })


def legal_terms_view(request):
    cms_ctx = get_cms_context('legal-terms')
    seo_ctx = _cms_page_seo(
        request,
        cms_ctx,
        fallback_title='Terms of use | Multition',
        page_type='WebPage',
        breadcrumbs=[('Terms of Use', reverse('website:legal_terms'))],
    )
    return render(request, 'website/legal_terms.html', {**cms_ctx, **seo_ctx})


def legal_accessibility_view(request):
    cms_ctx = get_cms_context('legal-accessibility')
    seo_ctx = _cms_page_seo(
        request,
        cms_ctx,
        fallback_title='Accessibility Statement | Multition',
        page_type='WebPage',
        breadcrumbs=[('Accessibility Statement', reverse('website:legal_accessibility'))],
    )
    return render(request, 'website/legal_accessibility.html', {**cms_ctx, **seo_ctx})


def custom_page_view(request, slug):
    page = get_object_or_404(SitePage.objects.prefetch_related('sections'), slug=slug, is_published=True)
    ordered_sections = [s for s in page.sections.all() if s.is_published]
    cms_ctx = {'cms_page': page, 'cms_ordered_sections': ordered_sections}
    seo_ctx = _cms_page_seo(
        request,
        cms_ctx,
        fallback_title=page.headline,
        page_type='WebPage',
        breadcrumbs=[(page.nav_label, page.get_absolute_url())],
    )
    return render(request, 'website/custom_page.html', {**cms_ctx, **seo_ctx})


def robots_txt_view(request):
    """Strict crawler policy: allow all public content, disallow all sensitive/internal paths."""
    lines = [
        'User-agent: *',
        'Allow: /',
        'Disallow: /admin/',
        'Disallow: /workspace/',
        'Disallow: /partner-portal/',
        'Disallow: /api/',
        'Disallow: /research/submissions/',
        'Disallow: /publishing/portal/',
        'Disallow: /publishing/login/',
        'Disallow: /publishing/register/',
        'Disallow: /internships/portal/',
        'Disallow: /internships/login/',
        'Disallow: /internships/register/',
        'Disallow: /internships/webhooks/',
        'Disallow: /internships/account/',
        'Disallow: /publishing/account/',
        'Disallow: /publishing/webhooks/',
        'Disallow: /publishing/logout/',
        'Disallow: /internships/logout/',
        'Disallow: /media/',
        '',
        f'Sitemap: {main_url(request, "/sitemap.xml")}',
    ]
    return HttpResponse('\n'.join(lines) + '\n', content_type='text/plain; charset=utf-8')


def indexnow_key_view(request, name):
    """The file that proves to Bing and the others that the messages of website/indexnow.py come from this site."""
    if not indexnow.key() or name != indexnow.key():
        raise Http404('No such page.')
    return HttpResponse(name, content_type='text/plain; charset=utf-8')


def favicon_ico_view(request):
    """Serve the icon at /favicon.ico, the address search engines and browsers try first."""
    icon = settings.BASE_DIR / 'static' / 'img' / 'favicon.ico'
    response = HttpResponse(icon.read_bytes(), content_type='image/x-icon')
    response['Cache-Control'] = 'public, max-age=86400'
    return response
