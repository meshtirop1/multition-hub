"""
Public Research Institute Views (Modules M11, M12, M13, M14):
- /papers/                     : Public Approved Papers Library (ONLY approved & published papers, NEVER under_review!)
- /papers/<slug>/              : Approved Paper detail with Validation Badge, Google Scholar Highwire meta tags,
                                 visible correction/retraction banner, and BibTeX/RIS citation downloads.
- /papers/<slug>/cite.bib      : BibTeX export
- /papers/<slug>/cite.ris      : RIS export
- /research/calls/             : Public Call for Researchers & Abstract Calls
- /research/calls/<slug>/apply/: Public Researcher Application form
- /research/submit/            : Leads to the form of the journals (papers sent here earlier stay on the research desk)
"""

from __future__ import annotations

import hmac
from decimal import Decimal

from django.conf import settings
from django.contrib import messages
from django.core.paginator import Paginator
from django.db.models import Q
from django.http import Http404, HttpResponse, HttpResponsePermanentRedirect
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse

from accounts.audit import log_audit_event
from divisions.services import division_frame
from multition.addresses import main_url
from research.calls import attach_open_journals, journal_of, open_call
from research.citations import build_paper_bibtex, build_paper_ris
from multition.query_values import year_or_none
from research.institute_forms import ResearcherApplicationForm
from research.models import (
    FeeRule,
    ManuscriptSubmission,
    PaymentTransaction,
    ResearchCall,
)
from payments import discounts
from payments.fee_rules import is_finance
from research.desk_rules import fees_hidden_from
from research.paystack import (
    apply_discount_code,
    discount_key,
    generate_payment_reference,
    get_applicable_fee_rule,
    get_payable_fee_amount,
    initialize_paystack_transaction,
    is_fee_satisfied,
)
from payments import paystack as paystack_core
from publishing.services.rate_limit import check_rate_limit
from website.cms import get_cms_context
from website.seo import (
    build_item_list_schema,
    build_page_seo_bundle,
    build_scholarly_article_schema,
    build_webpage_schema,
    list_page_seo,
    page_title,
)

PAPERS_PER_PAGE = 20


def _approved_papers_queryset():
    """
    Strict M13 visibility rule:
    Only papers explicitly published (or formally retracted with visible notice) appear publicly.
    Draft, fee_pending, submitted, screening, under_review, revision_requested, approved-unpaid,
    and rejected papers are NEVER returned here.
    """
    return (
        ManuscriptSubmission.objects.public()
        .select_related('call', 'related_study', 'linked_workflow_run', 'moved_to__manuscript__publication_record')
        .order_by('-published_at')
    )


def _for_readers(papers):
    """
    The pages read ``paper.doi``, so an invented one is taken off here. A moved paper shows the notice and the DOI
    its journal shows now. These copies are never saved.
    """
    papers = list(papers)
    for paper in papers:
        paper.show_what_the_journal_says()
        paper.doi = paper.public_doi
    return papers


def _moved(paper, page: str):
    """
    Lead an old address to the article in the journal, for good. Browsers keep it for an hour only, so that a move
    can still be undone.
    """
    response = HttpResponsePermanentRedirect(reverse(page, kwargs={'slug': paper.article.manuscript.slug}))
    response['Cache-Control'] = 'public, max-age=3600'
    return response


def approved_papers_list_view(request):
    qs = _approved_papers_queryset()
    q = request.GET.get('q', '').strip()
    field_filter = request.GET.get('field', '').strip()
    year_filter = request.GET.get('year', '').strip()

    if q:
        qs = qs.filter(
            Q(title__icontains=q)
            | Q(abstract__icontains=q)
            | Q(authors_text__icontains=q)
            | Q(keywords__icontains=q)
            | Q(doi__icontains=q)
            | Q(moved_to__manuscript__publication_record__doi__icontains=q)
        )
    if field_filter:
        qs = qs.filter(field__iexact=field_filter)
    if year_or_none(year_filter):
        qs = qs.filter(published_at__year=year_or_none(year_filter))

    papers = Paginator(qs.order_by('-published_at', 'pk'), PAPERS_PER_PAGE).get_page(request.GET.get('page'))
    papers.object_list = _for_readers(papers.object_list)
    params = request.GET.copy()
    params.pop('page', None)

    published = _approved_papers_queryset().order_by()
    fields = sorted(published.exclude(field='').values_list('field', flat=True).distinct())
    years = [moment.year for moment in published.datetimes('published_at', 'year', order='DESC')]
    cms_ctx = get_cms_context('papers')
    page = cms_ctx.get('cms_page')
    seo_ctx = build_page_seo_bundle(
        request,
        title=page.meta_title if page and page.meta_title else 'Papers | Multition',
        description=(
            page.meta_description
            if page and page.meta_description
            else 'Papers published by the Multition Research Institute.'
        ),
        breadcrumbs=[
            ('Research', reverse('website:research')),
            ('Papers', reverse('research_public:papers_list')),
        ],
        schemas=[
            build_webpage_schema(
                request,
                title='Papers of the Multition Research Institute',
                description='Papers published by the Multition Research Institute.',
                page_type='CollectionPage',
                date_modified=page.updated_at if page else None,
            ),
            build_item_list_schema(
                request,
                'Papers',
                [(paper.title, paper.get_absolute_url()) for paper in papers],
            ),
        ],
    )

    seo_ctx['page_seo'].update(list_page_seo(request, papers, seo_ctx['page_seo']['title']))
    return render(
        request,
        'research/public_papers_list.html',
        {
            'papers': papers.object_list,
            'page_obj': papers,
            'list_url': request.path,
            'pagination_query': params.urlencode(),
            'query': q,
            'field_filter': field_filter,
            'year_filter': year_filter,
            'fields': fields,
            'years': years,
            **cms_ctx,
            **seo_ctx,
        },
    )


def approved_paper_detail_view(request, slug):
    paper = get_object_or_404(_approved_papers_queryset(), slug=slug)
    if paper.article:
        return _moved(paper, 'publishing:article_detail')
    paper = _for_readers([paper])[0]
    authors = paper.author_list()
    seo_ctx = build_page_seo_bundle(
        request,
        title=page_title(paper.title, 'Multition Research Institute', 'Multition'),
        description=paper.abstract[:220],
        og_type='article',
        breadcrumbs=[
            ('Research', reverse('website:research')),
            ('Papers', reverse('research_public:papers_list')),
            (paper.title, paper.get_absolute_url()),
        ],
        schemas=[build_scholarly_article_schema(request, paper, authors)],
    )
    return render(
        request,
        'research/public_paper_detail.html',
        {
            **division_frame(paper.related_study.division_id if paper.related_study_id else None),
            'paper': paper,
            'authors': authors,
            'validation_checks': paper.validation_checks_summary(),
            'bibtex_preview': build_paper_bibtex(paper),
            **seo_ctx,
        },
    )


def approved_paper_bibtex_view(request, slug):
    paper = get_object_or_404(_approved_papers_queryset(), slug=slug)
    if paper.article:
        return _moved(paper, 'publishing:article_cite_bibtex')
    resp = HttpResponse(build_paper_bibtex(paper), content_type='application/x-bibtex; charset=utf-8')
    resp['Content-Disposition'] = f'attachment; filename="{paper.submission_code}.bib"'
    return resp


def approved_paper_ris_view(request, slug):
    paper = get_object_or_404(_approved_papers_queryset(), slug=slug)
    if paper.article:
        return _moved(paper, 'publishing:article_cite_ris')
    resp = HttpResponse(build_paper_ris(paper), content_type='application/x-research-info-systems; charset=utf-8')
    resp['Content-Disposition'] = f'attachment; filename="{paper.submission_code}.ris"'
    return resp


def public_calls_list_view(request):
    calls = attach_open_journals(
        ResearchCall.objects.filter(is_open=True).select_related('journal__division').order_by('deadline', '-created_at')
    )
    cms_ctx = get_cms_context('calls')
    page = cms_ctx.get('cms_page')
    seo_ctx = build_page_seo_bundle(
        request,
        title=page.meta_title if page and page.meta_title else 'Open Calls for Researchers | Multition',
        description=(
            page.meta_description
            if page and page.meta_description
            else 'Open research fellowships, tracks, and abstract calls at Multition Research Institute.'
        ),
        breadcrumbs=[
            ('Research', reverse('website:research')),
            ('Open Calls', reverse('research_public:calls_list')),
        ],
        schemas=[
            build_webpage_schema(
                request,
                title='Open Calls for Researchers',
                description='Open fellowships and research manuscript calls.',
                page_type='CollectionPage',
                date_modified=page.updated_at if page else None,
            ),
            build_item_list_schema(
                request,
                'Open Research Calls',
                [(c.title, reverse('research_public:call_apply', kwargs={'slug': c.slug})) for c in calls],
            ),
        ],
    )
    return render(
        request,
        'research/public_calls_list.html',
        {'calls': calls, **cms_ctx, **seo_ctx},
    )


def public_call_apply_view(request, slug):
    call = get_object_or_404(ResearchCall, slug=slug, is_open=True)
    form = ResearcherApplicationForm(request.POST or None)
    if request.method == 'POST' and form.is_valid() and not check_rate_limit(
        request, scope='research-application', limit=20, window_seconds=3600, by_address=True
    )[0]:
        form.add_error(None, 'You have sent several requests in a short time. Please try again later.')
    elif request.method == 'POST' and form.is_valid():
        app = form.save(commit=False)
        app.call = call
        app.save()
        log_audit_event(
            action='research.public_call.applied',
            resource_type='researcher_application',
            resource_id=str(app.id),
            request=request,
            metadata={'call_slug': call.slug, 'affiliation': app.affiliation},
        )
        messages.success(
            request,
            f'Thank you, {app.full_name}. Your application for "{call.title}" has been received for screening.',
        )
        return redirect('research_public:calls_list')

    seo_ctx = build_page_seo_bundle(
        request,
        title=page_title(call.title, 'Apply | Multition', 'Apply', always=True),
        description=call.description[:220],
        breadcrumbs=[
            ('Research', reverse('website:research')),
            ('Open Calls', reverse('research_public:calls_list')),
            (call.title, reverse('research_public:call_apply', kwargs={'slug': call.slug})),
        ],
        schemas=[
            build_webpage_schema(
                request,
                title=call.title,
                description=call.description[:220],
                page_type='WebPage',
            )
        ],
    )
    return render(request, 'research/public_call_apply.html', {'call': call, 'form': form, **seo_ctx})


def public_manuscript_submit_view(request):
    """Papers go to a journal now. The old address stays, and keeps the call the visitor came from."""
    call = open_call(request.GET.get('call', '').strip())
    if request.method == 'POST':
        messages.info(request, 'Papers are now sent to one of our journals. Please send yours with this form.')
    if call and not journal_of(call):
        messages.info(request, 'This call has no journal that takes papers now. Choose the journal that fits your paper.')
    if not request.user.is_authenticated:
        messages.info(request, 'Sign in or create an account to send a paper and to follow its review.')
    target = reverse('publishing:submit_manuscript')
    return redirect(f'{target}?call={call.slug}' if call else target)


def _can_access_submission_checkout(request, sub: ManuscriptSubmission, token: str | None) -> bool:
    """Private author page: secret link token, the corresponding author's own account, or finance staff."""
    if token and hmac.compare_digest(str(token), sub.access_token):
        return True
    user = request.user
    if not user.is_authenticated:
        return False
    if sub.corresponding_author_id and sub.corresponding_author_id == user.pk:
        return True
    # Editors never see whether an author has paid, and neither does finance staff who review this paper.
    return is_finance(user) and not ManuscriptSubmission.objects.filter(fees_hidden_from(user), pk=sub.pk).exists()


def submission_checkout_view(request, code, token=None):
    """
    Private author submission tracker & Paystack USD checkout (Module M14).
    Reachable only with the secret link emailed at submission, as the corresponding author, or as
    finance staff. Anyone else gets a 404 so submission codes cannot be probed.
    """
    sub = get_object_or_404(ManuscriptSubmission.objects.select_related('call'), submission_code=code)
    if not _can_access_submission_checkout(request, sub, token):
        raise Http404('Submission not found.')

    page_url = sub.get_checkout_url()
    mode = paystack_core.payment_mode()
    contact_email = settings.MULTITION_SITE.get('CONTACT_EMAIL', '')

    # Payer returning from Paystack checkout: confirm server-to-server before showing "paid".
    returned_ref = (request.GET.get('reference') or request.GET.get('trxref') or '').strip()
    if request.method == 'GET' and returned_ref:
        if sub.payments.filter(Q(reference=returned_ref) | Q(paystack_reference=returned_ref)).exists():
            ok, msg = paystack_core.confirm_reference(returned_ref, request=request)
            (messages.success if ok else messages.info)(request, msg)
        return redirect(page_url)

    if request.method == 'POST':
        action = request.POST.get('action')
        if action == 'apply_discount_code':
            payer = request.user if request.user.is_authenticated else None
            ok, msg = apply_discount_code(
                sub, request.POST.get('fee_type', ''), request.POST.get('discount_code', ''), payer_user=payer, request=request
            )
            (messages.success if ok else messages.error)(request, msg)
            return redirect(page_url)

        if action == 'init_paystack':
            fee_type = request.POST.get('fee_type', '')
            if fee_type not in FeeRule.FeeType.values:
                messages.error(request, 'Unknown fee type.')
                return redirect(page_url)
            amount = get_payable_fee_amount(sub, fee_type)
            if amount <= Decimal('0.00') or is_fee_satisfied(sub, fee_type):
                messages.info(request, 'No payment is due for this fee.')
                return redirect(page_url)
            if mode == 'unavailable':
                messages.error(
                    request,
                    f'Online payment is not available yet. Please contact {contact_email} to arrange payment or a waiver.',
                )
                return redirect(page_url)

            rule = get_applicable_fee_rule(sub, fee_type)
            tx = PaymentTransaction.objects.create(
                reference=generate_payment_reference('MLT-PAY'),
                submission=sub,
                fee_rule=rule,
                fee_type=fee_type,
                payer_email=sub.corresponding_email,
                payer_user=request.user if request.user.is_authenticated else sub.corresponding_author,
                amount_usd=amount,
                currency='USD',
                status=PaymentTransaction.Status.PENDING,
            )
            init_res = initialize_paystack_transaction(tx, callback_url=main_url(request, page_url))
            if init_res.get('mode') == 'live' and init_res.get('authorization_url'):
                return redirect(init_res['authorization_url'])
            if init_res.get('mode') == 'sandbox':
                messages.info(
                    request,
                    f'Local sandbox checkout created (Ref: {tx.reference}). Use the simulate button below; no real money moves.',
                )
            else:
                tx.status = PaymentTransaction.Status.FAILED
                tx.save(update_fields=['status'])
                messages.error(request, f'Could not start Paystack checkout: {init_res.get("error", "unknown error")}')
            return redirect(page_url)

        if action == 'sandbox_confirm_webhook':
            if not paystack_core.sandbox_enabled():
                raise Http404('Sandbox payments are disabled on this server.')
            tx = get_object_or_404(
                PaymentTransaction,
                reference=request.POST.get('reference'),
                submission=sub,
                status=PaymentTransaction.Status.PENDING,
            )
            ok, msg = paystack_core.simulate_sandbox_success(tx.reference, tx.amount_usd, tx.currency, request=request)
            (messages.success if ok else messages.error)(request, f'Sandbox: {msg}')
            return redirect(page_url)

    sub_fee_amt = get_payable_fee_amount(sub, FeeRule.FeeType.ABSTRACT_SUBMISSION)
    pub_fee_amt = get_payable_fee_amount(sub, FeeRule.FeeType.PUBLICATION_FEE)
    return render(
        request,
        'research/public_submission_checkout.html',
        {
            'submission': sub,
            'payments': sub.payments.all(),
            'sub_fee_amt': sub_fee_amt,
            'pub_fee_amt': pub_fee_amt,
            'sub_fee_ok': is_fee_satisfied(sub, FeeRule.FeeType.ABSTRACT_SUBMISSION),
            'pub_fee_ok': is_fee_satisfied(sub, FeeRule.FeeType.PUBLICATION_FEE),
            'sub_fee_discount': discounts.redemption_for(discount_key(sub, FeeRule.FeeType.ABSTRACT_SUBMISSION)),
            'pub_fee_discount': discounts.redemption_for(discount_key(sub, FeeRule.FeeType.PUBLICATION_FEE)),
            'is_sandbox': mode == 'sandbox',
            'payments_unavailable': mode == 'unavailable',
            'contact_email': contact_email,
        },
    )
