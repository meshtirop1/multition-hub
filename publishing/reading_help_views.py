"""The box with reading help on the page of a review. The rules are in ``services/reading_help.py``."""

from __future__ import annotations

from django.contrib.auth.decorators import login_required
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache

from publishing.models import PeerReview
from publishing.portal_views import LOGIN_URL
from publishing.services import reading_help


@login_required(login_url=LOGIN_URL)
@never_cache
def reading_help_view(request, review_id):
    """
    A press on the button, or a script that asks how far it is.

    The script gets only the box. Without it, both lead back to the page of the review.
    """
    review = get_object_or_404(
        PeerReview.objects.select_related('reviewer', 'manuscript__journal', 'manuscript_version'),
        pk=review_id,
        reviewer=request.user,
    )
    if not review.is_open:
        return redirect('publishing:reviewer_dashboard')
    if request.method == 'POST':
        reading_help.ask(review)
    if request.headers.get('X-Requested-With') != 'fetch':
        return redirect(reverse('publishing:reviewer_evaluate', args=[review.pk]) + '#reading-help')
    return render(request, 'publishing/_reading_help.html', {'review': review, 'reading_help': reading_help.box_for(review)})
