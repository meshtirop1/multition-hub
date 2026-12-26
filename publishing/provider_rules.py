"""
Which outside services the publishing platform signs in to, and with which key.

The address and the name of the key are settings in the admin, so they are checked against this list when they
are saved and again whenever they are used.
"""

from __future__ import annotations

import urllib.request
from urllib.parse import urlsplit

CROSSREF = 'doi_crossref'
CROSSREF_HOSTS = ('doi.crossref.org', 'test.crossref.org')
KEY_VARIABLES = {
    'ai_detection': ('PUBLISHING_AI_DETECTOR_API_KEY', 'PUBLISHING_AI_API_KEY'),
    'plagiarism_similarity': ('PUBLISHING_SIMILARITY_API_KEY',),
    CROSSREF: ('PUBLISHING_CROSSREF_API_KEY',),
}


def _address_problem(service_type: str, address: str) -> str:
    try:
        parts = urlsplit(address)
        host, port = parts.hostname, parts.port
    except ValueError:
        return 'Enter a full address, such as https://api.example.org/check.'
    if parts.scheme != 'https' or not host or '@' in parts.netloc:
        return 'Enter an https address without a user name or password in it.'
    if service_type == CROSSREF:
        plain = port in (None, 443) and parts.path in ('', '/') and not parts.query and not parts.fragment
        if host not in CROSSREF_HOSTS or not plain:
            return f'Use one of these: {", ".join(f"https://{name}" for name in CROSSREF_HOSTS)}.'
    return ''


def provider_problems(service_type: str, address: str, key_variable: str) -> dict[str, str]:
    """``{field: what is wrong}``. Empty fields are fine: the service is then simply not connected."""
    problems = {}
    address, key_variable = (address or '').strip(), (key_variable or '').strip()
    if address and (problem := _address_problem(service_type, address)):
        problems['api_base_url'] = problem
    names = KEY_VARIABLES.get(service_type, ())
    if key_variable and key_variable not in names:
        problems['api_key_env_var'] = f'Use one of these names: {", ".join(names) or "(none)"}.'
    return problems


class _NoRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None  # The answer is then raised as an HTTPError.


_opener = urllib.request.build_opener(_NoRedirects)


def open_without_redirects(request, *, timeout: int):
    """Like ``urlopen``, but a request with a key goes to the address it was made for and nowhere else."""
    return _opener.open(request, timeout=timeout)
