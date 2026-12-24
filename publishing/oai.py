"""
OAI-PMH 2.0 data provider for published journal articles: ``oai_dc`` (Dublin Core) and ``jats`` (the whole article).

Lets research harvesters and indexes (BASE, CORE, OpenAIRE, institutional repositories, OAI-aware
discovery services) collect article metadata automatically. Implements all six verbs, journal sets
(``journal:<CODE>``), selective harvesting by ``from``/``until``/``set``, signed resumption tokens and
the protocol's error codes. Specification: https://www.openarchives.org/OAI/openarchivesprotocol.html
"""

from __future__ import annotations

import xml.etree.ElementTree as ET
from datetime import UTC, datetime, time

from django.conf import settings
from django.core import signing
from django.http import HttpResponse
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods

from multition.addresses import main_url
from multition.plain_text import without_control_characters
from publishing import jats
from publishing.models import Journal, PublicationRecord

OAI_NS = 'http://www.openarchives.org/OAI/2.0/'
OAI_DC_NS = 'http://www.openarchives.org/OAI/2.0/oai_dc/'
DC_NS = 'http://purl.org/dc/elements/1.1/'
XSI_NS = 'http://www.w3.org/2001/XMLSchema-instance'
ET.register_namespace('', OAI_NS)
ET.register_namespace('oai_dc', OAI_DC_NS)
ET.register_namespace('dc', DC_NS)
ET.register_namespace('xsi', XSI_NS)

PAGE_SIZE = 100
TOKEN_SALT = 'publishing.oai.resumption.v1'
TOKEN_MAX_AGE = 24 * 3600
EARLIEST_FALLBACK = datetime(2024, 1, 1, tzinfo=UTC)

LICENSE_URLS = {
    'cc by 4.0': 'https://creativecommons.org/licenses/by/4.0/',
    'cc by-sa 4.0': 'https://creativecommons.org/licenses/by-sa/4.0/',
    'cc by-nc 4.0': 'https://creativecommons.org/licenses/by-nc/4.0/',
    'cc by-nc-nd 4.0': 'https://creativecommons.org/licenses/by-nc-nd/4.0/',
    'cc0': 'https://creativecommons.org/publicdomain/zero/1.0/',
}


class OAIError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def _domain() -> str:
    return getattr(settings, 'MULTITION_SITE', {}).get('DOMAIN', 'multition.com')


def _identifier(pub: PublicationRecord) -> str:
    return f'oai:{_domain()}:article/{pub.article_number}'


def _fmt(dt: datetime) -> str:
    return dt.astimezone(UTC).strftime('%Y-%m-%dT%H:%M:%SZ')


def _parse_datestamp(raw: str, *, end_of_day: bool) -> datetime:
    try:
        if len(raw) == 10:
            d = datetime.strptime(raw, '%Y-%m-%d').date()
            return datetime.combine(d, time.max if end_of_day else time.min, tzinfo=UTC)
        if len(raw) == 20 and raw.endswith('Z'):
            return datetime.strptime(raw, '%Y-%m-%dT%H:%M:%SZ').replace(tzinfo=UTC)
    except ValueError:
        pass
    raise OAIError('badArgument', f'Illegal date "{raw}". Use YYYY-MM-DD or YYYY-MM-DDThh:mm:ssZ.')


def _published():
    return (
        PublicationRecord.objects.public()
        .select_related('journal', 'manuscript', 'brand_template')
        .prefetch_related('manuscript__authors', 'pictures')
        .order_by('updated_at', 'pk')
    )


def _license_url(name: str) -> str:
    key = (name or '').lower().replace('international', '').strip()
    return LICENSE_URLS.get(key, name or '')


def _dc(parent: ET.Element, pub: PublicationRecord, request) -> None:
    ms = pub.manuscript
    dc = ET.SubElement(parent, f'{{{OAI_DC_NS}}}dc')
    dc.set(f'{{{XSI_NS}}}schemaLocation', f'{OAI_DC_NS} http://www.openarchives.org/OAI/2.0/oai_dc.xsd')

    def add(tag: str, value: str):
        value = without_control_characters(value or '').strip()
        if value:
            ET.SubElement(dc, f'{{{DC_NS}}}{tag}').text = value

    add('title', ms.title)
    for author in sorted(ms.credited_authors, key=lambda a: a.order):
        add('creator', author.full_name)
    for kw in (ms.keywords or '').replace(';', ',').split(','):
        add('subject', kw)
    add('description', ms.abstract)
    publisher = getattr(pub.brand_template, 'publisher_name', '') if pub.brand_template_id else ''
    add('publisher', publisher or getattr(settings, 'MULTITION_SITE', {}).get('COMPANY_NAME', ''))
    if pub.publication_date:
        add('date', pub.publication_date.isoformat())
    add('type', 'Text')
    add('type', 'info:eu-repo/semantics/article')
    add('format', 'application/pdf')
    add('identifier', main_url(request, reverse('publishing:article_detail', kwargs={'slug': ms.slug})))
    if pub.doi and pub.doi_status == PublicationRecord.DOIStatus.REGISTERED:
        add('identifier', f'https://doi.org/{pub.doi}')
    issn = pub.journal.issn_electronic or pub.journal.issn_print
    source = f'{pub.journal.title}, Vol. {pub.volume}, Issue {pub.issue}'
    if pub.page_range:
        source += f', pp. {pub.page_range}'
    if issn:
        source += f' (ISSN {issn})'
    add('source', source)
    add('language', 'en')
    add('rights', _license_url(pub.journal.license_name))
    if pub.notice_type and pub.notice_type != PublicationRecord.NoticeType.NONE:
        add('relation', f'{pub.get_notice_type_display()}: {pub.notice_text[:300]}')


def _jats(parent: ET.Element, pub: PublicationRecord, request) -> None:
    slug = {'slug': pub.manuscript.slug}
    article = jats.article_element(
        pub, main_url(request, reverse('publishing:article_detail', kwargs=slug)),
        main_url(request, reverse('publishing:article_download_pdf', kwargs=slug)),
    )
    for element in article.iter():
        element.tag = f'{{{jats.NAMESPACE}}}{element.tag}'
    parent.append(article)


# Prefix: the writer, the schema and the namespace.
FORMATS = {
    'oai_dc': (_dc, 'http://www.openarchives.org/OAI/2.0/oai_dc.xsd', OAI_DC_NS),
    'jats': (_jats, jats.SCHEMA, jats.NAMESPACE),
}


def _writer(params: dict):
    try:
        return FORMATS[params.get('metadataPrefix')][0]
    except KeyError:
        raise OAIError('cannotDisseminateFormat', f'The formats are {", ".join(FORMATS)}.') from None


def _header(parent: ET.Element, pub: PublicationRecord) -> None:
    header = ET.SubElement(parent, f'{{{OAI_NS}}}header')
    ET.SubElement(header, f'{{{OAI_NS}}}identifier').text = _identifier(pub)
    ET.SubElement(header, f'{{{OAI_NS}}}datestamp').text = _fmt(pub.updated_at)
    ET.SubElement(header, f'{{{OAI_NS}}}setSpec').text = f'journal:{pub.journal.code}'


def _envelope(request, params: dict) -> tuple[ET.Element, ET.Element]:
    root = ET.Element(f'{{{OAI_NS}}}OAI-PMH')
    root.set(
        f'{{{XSI_NS}}}schemaLocation',
        f'{OAI_NS} http://www.openarchives.org/OAI/2.0/OAI-PMH.xsd',
    )
    ET.SubElement(root, f'{{{OAI_NS}}}responseDate').text = _fmt(timezone.now())
    req = ET.SubElement(root, f'{{{OAI_NS}}}request')
    req.text = main_url(request, request.path)
    for k, v in params.items():
        if k in {'verb', 'identifier', 'metadataPrefix', 'from', 'until', 'set', 'resumptionToken'}:
            req.set(k, v)
    return root, req


def _xml_response(root: ET.Element) -> HttpResponse:
    body = b'<?xml version="1.0" encoding="UTF-8"?>\n' + ET.tostring(root, encoding='utf-8')
    return HttpResponse(body, content_type='text/xml; charset=utf-8')


def _check_args(params: dict, allowed: set[str], required: set[str] = frozenset()) -> None:
    extra = set(params) - allowed - {'verb'}
    if extra:
        raise OAIError('badArgument', f'Illegal argument(s): {", ".join(sorted(extra))}.')
    missing = required - set(params)
    if missing:
        raise OAIError('badArgument', f'Missing required argument(s): {", ".join(sorted(missing))}.')


def _selection(params: dict):
    qs = _published()
    _writer(params)
    start = end = None
    if params.get('from'):
        start = _parse_datestamp(params['from'], end_of_day=False)
        qs = qs.filter(updated_at__gte=start)
    if params.get('until'):
        end = _parse_datestamp(params['until'], end_of_day=True)
        qs = qs.filter(updated_at__lte=end)
    if params.get('from') and params.get('until') and len(params['from']) != len(params['until']):
        raise OAIError('badArgument', '"from" and "until" must use the same granularity.')
    if start and end and start > end:
        raise OAIError('badArgument', '"from" is after "until".')
    if params.get('set'):
        spec = params['set']
        if not spec.startswith('journal:'):
            raise OAIError('badArgument', f'Unknown set "{spec}".')
        qs = qs.filter(journal__code=spec.split(':', 1)[1])
    return qs


def _list(request, params: dict, *, headers_only: bool) -> HttpResponse:
    if 'resumptionToken' in params:
        _check_args(params, {'resumptionToken'})
        try:
            state = signing.loads(params['resumptionToken'], salt=TOKEN_SALT, max_age=TOKEN_MAX_AGE)
        except signing.BadSignature:
            raise OAIError('badResumptionToken', 'The resumption token is invalid or has expired.') from None
        selection_params = state['p']
        offset = int(state['o'])
    else:
        _check_args(params, {'metadataPrefix', 'from', 'until', 'set'}, {'metadataPrefix'})
        selection_params = {k: params[k] for k in ('metadataPrefix', 'from', 'until', 'set') if k in params}
        offset = 0

    qs = _selection(selection_params)
    write = _writer(selection_params)
    total = qs.count()
    page = list(qs[offset : offset + PAGE_SIZE])
    if not page:
        raise OAIError('noRecordsMatch', 'No records match the request.')

    root, _ = _envelope(request, params)
    container = ET.SubElement(root, f'{{{OAI_NS}}}{"ListIdentifiers" if headers_only else "ListRecords"}')
    for pub in page:
        if headers_only:
            _header(container, pub)
        else:
            record = ET.SubElement(container, f'{{{OAI_NS}}}record')
            _header(record, pub)
            write(ET.SubElement(record, f'{{{OAI_NS}}}metadata'), pub, request)
    next_offset = offset + len(page)
    if next_offset < total or 'resumptionToken' in params:
        token_el = ET.SubElement(container, f'{{{OAI_NS}}}resumptionToken')
        token_el.set('completeListSize', str(total))
        token_el.set('cursor', str(offset))
        if next_offset < total:
            token_el.text = signing.dumps({'p': selection_params, 'o': next_offset}, salt=TOKEN_SALT, compress=True)
    return _xml_response(root)


def _handle(request, params: dict) -> HttpResponse:
    verb = params.get('verb', '')
    if verb == 'Identify':
        _check_args(params, set())
        root, _ = _envelope(request, params)
        ident = ET.SubElement(root, f'{{{OAI_NS}}}Identify')
        earliest = _published().order_by('updated_at').values_list('updated_at', flat=True).first() or EARLIEST_FALLBACK
        site = getattr(settings, 'MULTITION_SITE', {})
        for tag, text in (
            ('repositoryName', f'{site.get("COMPANY_NAME", "Multition")} Academic Publishing'),
            ('baseURL', main_url(request, request.path)),
            ('protocolVersion', '2.0'),
            ('adminEmail', site.get('CONTACT_EMAIL', '')),
            ('earliestDatestamp', _fmt(earliest)),
            ('deletedRecord', 'no'),
            ('granularity', 'YYYY-MM-DDThh:mm:ssZ'),
        ):
            ET.SubElement(ident, f'{{{OAI_NS}}}{tag}').text = text
        return _xml_response(root)

    if verb == 'ListMetadataFormats':
        _check_args(params, {'identifier'})
        if 'identifier' in params and not _find(params['identifier']):
            raise OAIError('idDoesNotExist', 'Unknown identifier.')
        root, _ = _envelope(request, params)
        formats = ET.SubElement(root, f'{{{OAI_NS}}}ListMetadataFormats')
        for prefix, (_, schema, namespace) in FORMATS.items():
            fmt = ET.SubElement(formats, f'{{{OAI_NS}}}metadataFormat')
            ET.SubElement(fmt, f'{{{OAI_NS}}}metadataPrefix').text = prefix
            ET.SubElement(fmt, f'{{{OAI_NS}}}schema').text = schema
            ET.SubElement(fmt, f'{{{OAI_NS}}}metadataNamespace').text = namespace
        return _xml_response(root)

    if verb == 'ListSets':
        _check_args(params, {'resumptionToken'})
        if 'resumptionToken' in params:
            raise OAIError('badResumptionToken', 'ListSets does not use resumption tokens.')
        root, _ = _envelope(request, params)
        sets = ET.SubElement(root, f'{{{OAI_NS}}}ListSets')
        for journal in Journal.objects.public().order_by('code'):
            s = ET.SubElement(sets, f'{{{OAI_NS}}}set')
            ET.SubElement(s, f'{{{OAI_NS}}}setSpec').text = f'journal:{journal.code}'
            ET.SubElement(s, f'{{{OAI_NS}}}setName').text = journal.title
        return _xml_response(root)

    if verb == 'GetRecord':
        _check_args(params, {'identifier', 'metadataPrefix'}, {'identifier', 'metadataPrefix'})
        write = _writer(params)
        pub = _find(params['identifier'])
        if not pub:
            raise OAIError('idDoesNotExist', 'Unknown identifier.')
        root, _ = _envelope(request, params)
        record = ET.SubElement(ET.SubElement(root, f'{{{OAI_NS}}}GetRecord'), f'{{{OAI_NS}}}record')
        _header(record, pub)
        write(ET.SubElement(record, f'{{{OAI_NS}}}metadata'), pub, request)
        return _xml_response(root)

    if verb == 'ListIdentifiers':
        return _list(request, params, headers_only=True)
    if verb == 'ListRecords':
        return _list(request, params, headers_only=False)

    raise OAIError('badVerb', 'Missing or illegal verb.')


def _find(identifier: str) -> PublicationRecord | None:
    prefix = f'oai:{_domain()}:article/'
    if not identifier.startswith(prefix):
        return None
    return _published().filter(article_number=identifier[len(prefix) :]).first()


@csrf_exempt
@require_http_methods(['GET', 'POST'])
def oai_pmh_view(request):
    source = request.GET if request.method == 'GET' else request.POST
    params = {}
    for key in source:
        values = source.getlist(key)
        if len(values) > 1:
            root, _ = _envelope(request, {})
            err = ET.SubElement(root, f'{{{OAI_NS}}}error')
            err.set('code', 'badArgument')
            err.text = f'Argument "{key}" is repeated.'
            return _xml_response(root)
        params[key] = values[0]
    try:
        return _handle(request, params)
    except OAIError as exc:
        root, req = _envelope(request, params if exc.code not in {'badVerb', 'badArgument'} else {})
        err = ET.SubElement(root, f'{{{OAI_NS}}}error')
        err.set('code', exc.code)
        err.text = exc.message
        return _xml_response(root)
