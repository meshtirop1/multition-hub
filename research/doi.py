"""
The desk used to make up a DOI for every paper under 10.5555, the prefix Crossref keeps for tests. Such a DOI
never leads anywhere. The stored value stays, so that an old citation can still be found, but nobody sees it.
"""

import re

_LEAD = re.compile(r'^\s*(?:https?://(?:dx\.)?doi\.org/|doi:)?\s*', re.IGNORECASE)


def is_invented(doi: str) -> bool:
    return _LEAD.sub('', doi or '').startswith('10.5555/')
