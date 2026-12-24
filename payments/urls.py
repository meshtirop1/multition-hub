from django.urls import path

from payments import views

app_name = 'payments'

urlpatterns = [
    path('', views.finance_overview_view, name='finance_overview'),
    path('ledger.csv', views.finance_ledger_csv_view, name='finance_ledger_csv'),
]
