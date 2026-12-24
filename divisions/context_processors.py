from divisions.services import live_divisions


def divisions(request):
    """``LIVE_DIVISIONS`` for menus. Templates call the function, so pages that do not use it pay nothing."""
    return {'LIVE_DIVISIONS': live_divisions}
