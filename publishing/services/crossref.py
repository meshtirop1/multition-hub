"""Crossref DOI registration: metadata deposit XML, upload, and asynchronous result checks.

Crossref processes deposits in a queue. Uploading only means Crossref received the file, so a
publication moves to ``submitted`` after upload and to ``registered`` only once the submission
log reports success for its DOI. Nothing here ever marks a DOI registered without that report.

Connection settings live on the Admin ``ExternalProviderConfig`` row for ``doi_crossref``:

* ``api_base_url``: ``https://test.crossref.org`` while testing, ``https://doi.crossref.org`` live.
* ``account_identifier``: the Crossref role username issued with the membership.
* ``api_key_env_var``: the name of the environment variable holding that role's password
  (``PUBLISHING_CROSSREF_API_KEY`` by default). The password itself is never stored in the database.
"""

from __future__ import annotations

import re
import urllib.error
import urllib.parse
import urllib.request
import uuid
import xml.etree.ElementTree as ET
from dataclasses import dataclass

from django.conf import settings
from django.urls import reverse
from django.utils import timezone

from multition.plain_text import without_control_characters
from publishing.models import ExternalProviderConfig, PublicationRecord
from publishing.provider_rules import open_without_redirects
from publishing.seo import article_license_name, license_url

SCHEMA_VERSION = '5.3.1'
CR_NS = f'http://www.crossref.org/schema/{SCHEMA_VERSION}'
JATS_NS = 'http://www.ncbi.nlm.nih.gov/JATS1'
AI_NS = 'http://www.crossref.org/AccessIndicators.xsd'
XSI_NS = 'http://www.w3.org/2001/XMLSchema-instance'
SCHEMA_LOCATION = f'{CR_NS} https://www.crossref.org/schemas/crossref{SCHEMA_VERSION}.xsd'

ET.register_namespace('', CR_NS)
ET.register_namespace('jats', JATS_NS)
ET.register_namespace('ai', AI_NS)
ET.register_namespace('xsi', XSI_NS)

HTTP_TIMEOUT_SECONDS = 30
ORCID_RE = re.compile(r'(\d{4}-\d{4}-\d{4}-\d{3}[\dX])$')
DOI_RE = re.compile(r'^10\.\d{4,9}/\S+$')
PAGES_RE = re.compile(r'\s*([A-Za-z]?\d+)\s*(?:[-\u2013]\s*([A-Za-z]?\d+))?\s*')


class CrossrefNotConfigured(Exception):
    """Raised when the Crossref connection, prefix, or site address is missing."""


@dataclass(frozen=True)
class CrossrefConnection:
    base_url: str
    username: str
    password: str

    @property
    def is_test_system(self) -> bool:
        return 'test.crossref.org' in self.base_url


def get_connection() -> CrossrefConnection:
    config = ExternalProviderConfig.objects.filter(service_type=ExternalProviderConfig.ServiceType.DOI_CROSSREF).first()
    if config is None or not config.is_enabled:
        raise CrossrefNotConfigured('Crossref is not enabled in Admin (External Provider Configs, DOI Registration Agency).')
    if problems := config.setting_problems():
        raise CrossrefNotConfigured(' '.join(problems.values()))
    base_url = (config.api_base_url or '').strip().rstrip('/')
    if not base_url:
        raise CrossrefNotConfigured('Set the Crossref API base URL to https://test.crossref.org or https://doi.crossref.org.')
    username = (config.account_identifier or '').strip()
    if not username:
        raise CrossrefNotConfigured('Set the Crossref role username in the provider\'s account identifier field.')
    password = config.get_api_key()
    if not password:
        raise CrossrefNotConfigured(f'Set the Crossref role password in the {config.api_key_env_var or "API key"} environment variable.')
    return CrossrefConnection(base_url=base_url, username=username, password=password)


def is_connected() -> bool:
    try:
        get_connection()
    except CrossrefNotConfigured:
        return False
    return True


# --------------------------------------------------------------------------------------------
# DOI and URL helpers
# --------------------------------------------------------------------------------------------


def _prefix(journal) -> str:
    return (journal.doi_prefix or '').strip().rstrip('/')


def journal_doi(journal) -> str:
    """Title-level DOI for a journal, used by Crossref when the journal has no ISSN yet."""
    return f'{_prefix(journal)}/{journal.code.lower()}'


def article_doi(publication: PublicationRecord) -> str:
    return publication.doi or f'{_prefix(publication.journal)}/{publication.journal.code.lower()}.{publication.article_number.lower()}'


def _site_url(path: str) -> str:
    base = (getattr(settings, 'SITE_BASE_URL', '') or '').strip().rstrip('/')
    if not base.startswith('https://'):
        raise CrossrefNotConfigured('SITE_BASE_URL must be the public https:// address of the site before DOIs can be deposited.')
    return f'{base}{path}'


def split_name(full_name: str) -> tuple[str, str]:
    """Split a display name into (given names, surname); Crossref requires a surname."""
    cleaned = re.sub(r'^(Dr|Prof|Professor|Eng|Mr|Mrs|Ms|Mx)\.?\s+', '', (full_name or '').strip(), flags=re.IGNORECASE)
    parts = cleaned.split()
    if not parts:
        return '', ''
    if len(parts) == 1:
        return '', parts[0]
    return ' '.join(parts[:-1]), parts[-1]


def normalize_orcid(value: str) -> str:
    match = ORCID_RE.search((value or '').strip().upper())
    return f'https://orcid.org/{match.group(1)}' if match else ''


# --------------------------------------------------------------------------------------------
# Deposit XML
# --------------------------------------------------------------------------------------------


def _sub(parent, tag, text=None, ns=CR_NS, **attrs):
    element = ET.SubElement(parent, f'{{{ns}}}{tag}', {k: str(v) for k, v in attrs.items()})
    if text is not None:
        element.text = without_control_characters(str(text))
    return element


def _date(parent, tag, value):
    node = _sub(parent, tag, media_type='online')
    _sub(node, 'month', f'{value.month:02d}')
    _sub(node, 'day', f'{value.day:02d}')
    _sub(node, 'year', value.year)
    return node


def _pages(parent, page_range: str):
    match = PAGES_RE.fullmatch(page_range or '')
    if not match:
        return
    pages = _sub(parent, 'pages')
    _sub(pages, 'first_page', match.group(1))
    if match.group(2):
        _sub(pages, 'last_page', match.group(2))


def build_deposit_xml(publication: PublicationRecord, *, batch_id: str, timestamp: int) -> bytes:
    """Build a Crossref 5.3.1 journal article deposit for one publication."""
    journal = publication.journal
    manuscript = publication.manuscript
    if not _prefix(journal):
        raise CrossrefNotConfigured(f'{journal.code} has no DOI prefix yet.')
    pub_date = publication.publication_date or timezone.now().date()

    root = ET.Element(
        f'{{{CR_NS}}}doi_batch',
        {'version': SCHEMA_VERSION, f'{{{XSI_NS}}}schemaLocation': SCHEMA_LOCATION},
    )
    head = _sub(root, 'head')
    _sub(head, 'doi_batch_id', batch_id)
    _sub(head, 'timestamp', timestamp)
    depositor = _sub(head, 'depositor')
    _sub(depositor, 'depositor_name', settings.CROSSREF_DEPOSITOR_NAME)
    _sub(depositor, 'email_address', settings.CROSSREF_DEPOSITOR_EMAIL)
    _sub(head, 'registrant', settings.CROSSREF_DEPOSITOR_NAME)

    body = _sub(root, 'body')
    journal_node = _sub(body, 'journal')

    meta = _sub(journal_node, 'journal_metadata', language='en')
    _sub(meta, 'full_title', journal.title)
    if journal.short_title:
        _sub(meta, 'abbrev_title', journal.short_title)
    if journal.issn_electronic:
        _sub(meta, 'issn', journal.issn_electronic.strip(), media_type='electronic')
    if journal.issn_print:
        _sub(meta, 'issn', journal.issn_print.strip(), media_type='print')
    journal_doi_data = _sub(meta, 'doi_data')
    _sub(journal_doi_data, 'doi', journal_doi(journal))
    _sub(journal_doi_data, 'resource', _site_url(reverse('publishing:journal_detail', kwargs={'slug': journal.slug})))

    issue = _sub(journal_node, 'journal_issue')
    _date(issue, 'publication_date', pub_date)
    if publication.volume:
        volume = _sub(issue, 'journal_volume')
        _sub(volume, 'volume', publication.volume)
    if publication.issue:
        _sub(issue, 'issue', publication.issue)

    article = _sub(journal_node, 'journal_article', publication_type='full_text', language='en')
    titles = _sub(article, 'titles')
    _sub(titles, 'title', manuscript.title)

    authors = manuscript.credited_authors
    if authors:
        contributors = _sub(article, 'contributors')
        for index, author in enumerate(authors):
            given, surname = split_name(author.full_name)
            person = _sub(
                contributors,
                'person_name',
                sequence='first' if index == 0 else 'additional',
                contributor_role='author',
            )
            if given:
                _sub(person, 'given_name', given)
            _sub(person, 'surname', surname or author.full_name)
            institution_name = ', '.join(p for p in (author.department, author.affiliation) if p).strip()
            if institution_name:
                affiliations = _sub(person, 'affiliations')
                institution = _sub(affiliations, 'institution')
                _sub(institution, 'institution_name', institution_name)
                if author.country:
                    _sub(institution, 'institution_place', ', '.join(p for p in (author.city, author.country) if p))
            orcid = normalize_orcid(author.orcid)
            if orcid:
                _sub(person, 'ORCID', orcid, authenticated='false')

    if manuscript.abstract:
        abstract = _sub(article, 'abstract', ns=JATS_NS)
        _sub(abstract, 'p', manuscript.abstract.strip(), ns=JATS_NS)

    _date(article, 'publication_date', pub_date)
    _pages(article, publication.page_range)
    publisher_item = _sub(article, 'publisher_item')
    _sub(publisher_item, 'item_number', publication.article_number, item_number_type='article_number')

    licence = license_url(article_license_name(publication))
    if licence or journal.open_access_model == 'open_access':
        program = _sub(article, 'program', ns=AI_NS, name='AccessIndicators')
        if journal.open_access_model == 'open_access':
            _sub(program, 'free_to_read', ns=AI_NS)
        if licence:
            _sub(program, 'license_ref', licence, ns=AI_NS, applies_to='vor')

    doi_data = _sub(article, 'doi_data')
    _sub(doi_data, 'doi', article_doi(publication))
    _sub(doi_data, 'resource', _site_url(publication.get_absolute_url()))

    return ET.tostring(root, encoding='utf-8', xml_declaration=True)


# --------------------------------------------------------------------------------------------
# Upload and result checks
# --------------------------------------------------------------------------------------------


def _multipart(fields: dict[str, str], file_field: str, filename: str, content: bytes) -> tuple[bytes, str]:
    boundary = f'----multition{uuid.uuid4().hex}'
    lines: list[bytes] = []
    for name, value in fields.items():
        lines += [
            f'--{boundary}'.encode(),
            f'Content-Disposition: form-data; name="{name}"'.encode(),
            b'',
            value.encode('utf-8'),
        ]
    lines += [
        f'--{boundary}'.encode(),
        f'Content-Disposition: form-data; name="{file_field}"; filename="{filename}"'.encode(),
        b'Content-Type: application/xml',
        b'',
        content,
        f'--{boundary}--'.encode(),
        b'',
    ]
    return b'\r\n'.join(lines), f'multipart/form-data; boundary={boundary}'


def upload_deposit(connection: CrossrefConnection, xml_bytes: bytes, batch_id: str) -> str:
    """Upload a deposit file. Returns Crossref's acknowledgement text; raises on rejection."""
    body, content_type = _multipart(
        {'operation': 'doMDUpload', 'login_id': connection.username, 'login_passwd': connection.password},
        'fname',
        f'{batch_id}.xml',
        xml_bytes,
    )
    request = urllib.request.Request(
        f'{connection.base_url}/servlet/deposit',
        data=body,
        headers={'Content-Type': content_type, 'User-Agent': 'MultitionPublishing/1.0 (Crossref deposit)'},
        method='POST',
    )
    with open_without_redirects(request, timeout=HTTP_TIMEOUT_SECONDS) as response:
        text = response.read().decode('utf-8', errors='replace')
    if 'SUCCESS' not in text.upper() or 'FAILURE' in text.upper():
        raise ValueError(f'Crossref did not accept the upload: {_plain(text)[:300]}')
    return _plain(text)[:300]


def fetch_submission_result(connection: CrossrefConnection, batch_id: str) -> bytes:
    data = urllib.parse.urlencode(
        {'usr': connection.username, 'pwd': connection.password, 'doi_batch_id': batch_id, 'type': 'result'}
    ).encode()
    request = urllib.request.Request(
        f'{connection.base_url}/servlet/submissionDownload',
        data=data,
        headers={'User-Agent': 'MultitionPublishing/1.0 (Crossref status)'},
        method='POST',
    )
    with open_without_redirects(request, timeout=HTTP_TIMEOUT_SECONDS) as response:
        return response.read()


def parse_submission_result(raw: bytes, doi: str) -> dict:
    """Read a Crossref submission log.

    Returns ``{'state': 'pending' | 'success' | 'failure', 'message': str}``.
    """
    try:
        root = ET.fromstring(raw)
    except ET.ParseError:
        return {'state': 'pending', 'message': 'Crossref has not published a result log for this batch yet.'}
    if not root.tag.endswith('doi_batch_diagnostic'):
        return {'state': 'pending', 'message': 'Crossref returned an unexpected response; will check again.'}
    batch_status = (root.get('status') or '').lower()
    if batch_status != 'completed':
        return {'state': 'pending', 'message': f'Crossref batch status: {batch_status or "queued"}.'}
    records = [node for node in root.iter() if node.tag.endswith('record_diagnostic')]
    for record in records:
        record_doi = next((c.text or '' for c in record if c.tag.endswith('doi')), '')
        message = next((c.text or '' for c in record if c.tag.endswith('msg')), '')
        if record_doi and record_doi.lower() != doi.lower():
            continue
        if (record.get('status') or '').lower() == 'success':
            return {'state': 'success', 'message': message.strip() or 'Successfully registered.'}
        return {'state': 'failure', 'message': message.strip() or 'Crossref rejected the deposit.'}
    return {'state': 'failure', 'message': 'Crossref finished the batch without a result for this DOI.'}


def _plain(text: str) -> str:
    return ' '.join(re.sub(r'<[^>]+>', ' ', text).split())


# --------------------------------------------------------------------------------------------
# Publication workflow
# --------------------------------------------------------------------------------------------


def _save(publication: PublicationRecord, log: dict) -> dict:
    history = list((publication.doi_registration_log or {}).get('history', []))[-9:]
    previous = {k: v for k, v in (publication.doi_registration_log or {}).items() if k != 'history'}
    if previous:
        history.append(previous)
    publication.doi_registration_log = {**log, 'history': history}
    publication.save(update_fields=['doi', 'doi_status', 'doi_registration_log', 'updated_at'])
    return log


def deposit_publication(publication: PublicationRecord) -> dict:
    """Send a published article's metadata to Crossref. Re-depositing a registered DOI updates its metadata."""
    now = timezone.now()
    base = {'timestamp': now.isoformat(), 'provider': 'Crossref'}
    if not publication.is_published:
        return {**base, 'status': 'skipped', 'reason': 'Publish the article first: Crossref needs its public page to exist.'}
    try:
        connection = get_connection()
        doi = article_doi(publication)
        if not DOI_RE.match(doi):
            raise CrossrefNotConfigured(f'"{doi}" is not a valid DOI; check the journal DOI prefix.')
        publication.doi = doi
        batch_id = f'{publication.article_number}-{now:%Y%m%d%H%M%S}-{uuid.uuid4().hex[:6]}'
        xml_bytes = build_deposit_xml(publication, batch_id=batch_id, timestamp=int(now.timestamp() * 1000))
    except CrossrefNotConfigured as exc:
        return {**base, 'status': 'not_configured', 'reason': str(exc)}

    try:
        acknowledgement = upload_deposit(connection, xml_bytes, batch_id)
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        if publication.doi_status != PublicationRecord.DOIStatus.REGISTERED:
            publication.doi_status = PublicationRecord.DOIStatus.FAILED
        return _save(publication, {**base, 'status': 'failed', 'doi': doi, 'error': str(exc)[:500]})

    was_registered = publication.doi_status == PublicationRecord.DOIStatus.REGISTERED
    if not was_registered:
        publication.doi_status = PublicationRecord.DOIStatus.SUBMITTED
    return _save(
        publication,
        {
            **base,
            'status': 'submitted',
            'doi': doi,
            'batch_id': batch_id,
            'test_system': connection.is_test_system,
            'metadata_update': was_registered,
            'acknowledgement': acknowledgement,
        },
    )


def check_publication_deposit(publication: PublicationRecord) -> dict:
    """Look up the latest deposit's result and record success or failure."""
    log = publication.doi_registration_log or {}
    batch_id = log.get('batch_id')
    if log.get('status') != 'submitted' or not batch_id:
        return {'state': 'nothing_to_check'}
    try:
        connection = get_connection()
        raw = fetch_submission_result(connection, batch_id)
    except CrossrefNotConfigured as exc:
        return {'state': 'pending', 'message': str(exc)}
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        return {'state': 'pending', 'message': f'Could not reach Crossref: {exc}'}

    result = parse_submission_result(raw, log.get('doi') or publication.doi)
    if result['state'] == 'pending':
        return result
    now = timezone.now().isoformat()
    if result['state'] == 'success':
        publication.doi = log.get('doi') or publication.doi
        publication.doi_status = PublicationRecord.DOIStatus.REGISTERED
        _save(publication, {**log, 'status': 'registered', 'confirmed_at': now, 'agency_message': result['message']})
    else:
        if not log.get('metadata_update'):
            publication.doi_status = PublicationRecord.DOIStatus.FAILED
        _save(publication, {**log, 'status': 'failed', 'checked_at': now, 'error': result['message']})
    return result


def check_pending_deposits(limit: int = 50) -> dict:
    counts = {'checked': 0, 'registered': 0, 'failed': 0, 'pending': 0}
    pending = PublicationRecord.objects.filter(doi_registration_log__status='submitted').select_related('journal')[:limit]
    for publication in pending:
        result = check_publication_deposit(publication)
        counts['checked'] += 1
        state = result.get('state')
        if state == 'success':
            counts['registered'] += 1
        elif state == 'failure':
            counts['failed'] += 1
        else:
            counts['pending'] += 1
    return counts
