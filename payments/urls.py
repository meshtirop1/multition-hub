from django.urls import path

from payments import fee_views, views

app_name = 'payments'

urlpatterns = [
    path('', views.finance_overview_view, name='finance_overview'),
    path('ledger.csv', views.finance_ledger_csv_view, name='finance_ledger_csv'),
    path('fees/', fee_views.fee_rules_view, name='fee_rules'),
    path('applications/', fee_views.application_fees_view, name='application_fees'),
    path('issues/', fee_views.payment_issues_view, name='issues'),
]
