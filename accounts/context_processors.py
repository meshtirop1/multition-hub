def email_verification(request):
    user = getattr(request, 'user', None)
    pending = bool(user is not None and user.is_authenticated and not getattr(user, 'is_email_verified', True))
    return {'EMAIL_VERIFICATION_PENDING': pending}
