from divisions.registry import Module
from divisions.services import live_division


class LiveDivisionConverter:
    """Matches the address of a live division and hands the view that Division."""

    regex = '[a-z][a-z0-9-]*'

    def to_python(self, value):
        division = live_division(value)
        if division is None:
            raise ValueError
        return division

    def to_url(self, value):
        return getattr(value, 'slug', value)


class DivisionModuleConverter:
    regex = '|'.join(module.url_segment for module in Module)

    def to_python(self, value):
        return Module(value.replace('-', '_'))

    def to_url(self, value):
        return Module(value).url_segment
