"""Division pages. Included last in the project, so they can never take an address that already exists."""

from django.urls import path, register_converter

from divisions import views
from divisions.converters import DivisionModuleConverter, LiveDivisionConverter

register_converter(LiveDivisionConverter, 'division')
register_converter(DivisionModuleConverter, 'division_module')

app_name = 'divisions'

urlpatterns = [
    path('<division:division>/', views.division_home_view, name='home'),
    path('<division:division>/<division_module:module>/', views.division_module_view, name='module'),
]
