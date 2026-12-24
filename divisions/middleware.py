from divisions.services import one_snapshot


class DivisionSnapshotMiddleware:
    """Every part of a page sees the same divisions, for one cache read. See ``divisions.services``."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        with one_snapshot():
            return self.get_response(request)
