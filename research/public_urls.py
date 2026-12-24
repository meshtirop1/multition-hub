from django.urls import path

from research import public_views

app_name = 'research_public'

urlpatterns = [
    path('papers/', public_views.approved_papers_list_view, name='papers_list'),
    path('papers/<slug:slug>/', public_views.approved_paper_detail_view, name='paper_detail'),
    path('papers/<slug:slug>/cite.bib', public_views.approved_paper_bibtex_view, name='paper_bibtex'),
    path('papers/<slug:slug>/cite.ris', public_views.approved_paper_ris_view, name='paper_ris'),
    path('research/calls/', public_views.public_calls_list_view, name='calls_list'),
    path('research/calls/<slug:slug>/apply/', public_views.public_call_apply_view, name='call_apply'),
    path('research/submit/', public_views.public_manuscript_submit_view, name='submit_manuscript'),
    path('research/submissions/<str:code>/checkout/', public_views.submission_checkout_view, name='submission_checkout'),
    path(
        'research/submissions/<str:code>/checkout/<str:token>/',
        public_views.submission_checkout_view,
        name='submission_checkout_private',
    ),
]
