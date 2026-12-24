from django.urls import path

from accounts import verification_views

app_name = 'account'

urlpatterns = [
    path('verify-email/resend/', verification_views.resend_verification_view, name='resend_verification'),
    path('verify-email/<str:token>/', verification_views.verify_email_view, name='verify_email'),
]
