from django.urls import path

from research import institute_views, views

app_name = 'research'

urlpatterns = [
    path('', views.research_overview_view, name='overview'),
    path('studies/', views.studies_list_view, name='studies_list'),
    path('studies/<uuid:pk>/', views.study_detail_view, name='study_detail'),
    path('datasets/', views.datasets_list_view, name='datasets_list'),
    path('datasets/export.csv', views.datasets_export_csv_view, name='datasets_export_csv'),
    path('datasets/<uuid:pk>/', views.dataset_detail_view, name='dataset_detail'),
    path('datasets/<uuid:pk>/statement.json', views.dataset_statement_json_view, name='dataset_statement_json'),
    path('experiments/', views.experiments_list_view, name='experiments_list'),
    path('models/', views.models_list_view, name='models_list'),
    path('models/<uuid:pk>/', views.model_detail_view, name='model_detail'),
    path('models/<uuid:pk>/export.json', views.model_card_json_view, name='model_card_json'),
    path('publications/', views.publications_list_view, name='publications_list'),
    path('partners/', views.partner_access_manage_view, name='partner_access_manage'),
    # Research Institute Platform Modules (M1-M14)
    path('lims/', institute_views.lims_eln_view, name='lims_eln'),
    path('access-requests/', institute_views.access_and_references_view, name='access_and_references'),
    path('pipelines/', institute_views.pipelines_hub_view, name='pipelines_hub'),
    path('lineage/', institute_views.lineage_and_visuals_view, name='lineage_visuals'),
    path('knowledge/', institute_views.knowledge_hub_view, name='knowledge_hub'),
    path('knowledge/literature/<uuid:pk>/cite.bib', institute_views.literature_bibtex_view, name='literature_bibtex'),
    path('grants/', institute_views.grants_hub_view, name='grants_hub'),
    path('calls/', institute_views.calls_manage_view, name='calls_manage'),
    path('submissions/', institute_views.submissions_desk_view, name='submissions_desk'),
    path('submissions/<uuid:pk>/', institute_views.submission_detail_view, name='submission_detail'),
    path('payments/', institute_views.payments_ledger_view, name='payments_ledger'),
    path('payments/export.csv', institute_views.payments_export_csv_view, name='payments_export_csv'),
]
