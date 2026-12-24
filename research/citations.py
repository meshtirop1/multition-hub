"""
Citation exporters (BibTeX & RIS) for Module M8 & M13 and SVG QR label generator (segno) for Module M2 LIMS.
"""

from __future__ import annotations

import io
import re

import segno

from multition.plain_text import bibtex_text, ris_file
from research.models import LiteratureReference, ManuscriptSubmission


def generate_sample_qr_svg(value: str, scale: int = 3) -> str:
    """Generate a compact inline SVG QR code label for a LIMS biosample barcode."""
    qr = segno.make(value or 'MLT-SAMPLE', error='m')
    buf = io.BytesIO()
    qr.save(buf, kind='svg', scale=scale, border=1, dark='#102D43', light='#FFFFFF', xmldecl=False)
    return buf.getvalue().decode('utf-8')


def _cite_key(code: str, year: int, title: str) -> str:
    first_word = re.sub(r'[^a-z0-9]', '', (title or 'paper').lower().split()[0]) if title else 'paper'
    clean_code = re.sub(r'[^a-z0-9]', '', (code or 'mlt').lower())
    return f'{clean_code}_{year}_{first_word}'


def build_paper_bibtex(sub: ManuscriptSubmission) -> str:
    year = sub.published_at.year if sub.published_at else sub.created_at.year
    key = _cite_key(sub.submission_code, year, sub.title)
    authors_joined = ' and '.join(sub.author_list()) or sub.corresponding_email
    lines = [
        f'@article{{{key},',
        f'  title = {{{bibtex_text(sub.title)}}},',
        f'  author = {{{bibtex_text(authors_joined)}}},',
        f'  journal = {{Multition Research Institute Approved Papers}},',
        f'  year = {{{year}}},',
        f'  note = {{Submission {sub.submission_code}; License {sub.license_spdx}}},',
    ]
    if sub.public_doi:
        lines.append(f'  doi = {{{sub.public_doi}}},')
    if sub.keywords:
        lines.append(f'  keywords = {{{bibtex_text(sub.keywords)}}},')
    lines.append('}')
    return '\n'.join(lines) + '\n'


def build_paper_ris(sub: ManuscriptSubmission) -> str:
    year = sub.published_at.year if sub.published_at else sub.created_at.year
    lines = [
        'TY  - JOUR',
        f'TI  - {sub.title}',
    ]
    for author in sub.author_list():
        lines.append(f'AU  - {author}')
    lines.extend(
        [
            'JO  - Multition Research Institute Approved Papers',
            f'PY  - {year}',
            f'AB  - {sub.abstract}',
        ]
    )
    if sub.public_doi:
        lines.append(f'DO  - {sub.public_doi}')
    for kw in [k.strip() for k in sub.keywords.split(',') if k.strip()]:
        lines.append(f'KW  - {kw}')
    lines.append('ER  - ')
    return ris_file(lines)


def build_literature_bibtex(ref: LiteratureReference) -> str:
    key = _cite_key(ref.pmid or 'ref', ref.year, ref.title)
    lines = [
        f'@article{{{key},',
        f'  title = {{{bibtex_text(ref.title)}}},',
        f'  author = {{{bibtex_text(ref.authors)}}},',
        f'  journal = {{{bibtex_text(ref.journal) or "Preprint"}}},',
        f'  year = {{{ref.year}}},',
    ]
    if ref.doi:
        lines.append(f'  doi = {{{ref.doi}}},')
    if ref.pmid:
        lines.append(f'  pmid = {{{ref.pmid}}},')
    lines.append('}')
    return '\n'.join(lines) + '\n'
