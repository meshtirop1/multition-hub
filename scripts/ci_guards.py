"""
Multition Health Tech Automated CI Compliance & Quality Guards.

Checks enforced on every pull request and push:
  1. Zero <div> tags across every template, and no JavaScript that creates <div> elements.
  2. Zero em or en dashes (U+2014, U+2013 or their HTML entities) across repository code, templates, and docs.
  3. Public API documentation (/api/v1/docs/) remains hidden by default in settings and Nginx configs.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

TEXT_EXTENSIONS = {
    '.py', '.html', '.css', '.js', '.md', '.yml', '.yaml',
    '.conf', '.toml', '.txt', '.sh', '.json', '.env',
}
SKIP_DIRS = {
    '.git', '.venv', 'venv', '__pycache__', 'staticfiles',
    'node_modules', '.mypy_cache', '.pytest_cache', 'backups',
}
DIV_PATTERN = re.compile(r'<\s*/?\s*div\b', re.IGNORECASE)


def check_public_templates_zero_div() -> list[str]:
    """No <div> anywhere: every template (public, portals, staff workspace) and no JS that creates one."""
    errors: list[str] = []
    templates = sorted((ROOT / 'templates').rglob('*.html'))
    if not templates:
        return ['No templates found to audit.']
    for path in templates:
        matches = DIV_PATTERN.findall(path.read_text(encoding='utf-8', errors='ignore'))
        if matches:
            errors.append(f'Template {path.relative_to(ROOT)} contains {len(matches)} forbidden <div> tag(s).')
    for js in ROOT.rglob('*.js'):
        if any(part in SKIP_DIRS for part in js.parts):
            continue
        text = js.read_text(encoding='utf-8', errors='ignore')
        if re.search(r"createElement\(\s*['\"]div['\"]\s*\)", text) or re.search(r'<div', text):
            errors.append(f'Script {js.relative_to(ROOT)} creates <div> elements; use semantic elements instead.')
    return errors


def check_zero_em_dashes() -> list[str]:
    errors: list[str] = []
    self_path = Path(__file__).resolve()
    em_char = '\u2014'
    en_char = '\u2013'
    em_entity = '&' + 'mdash;'
    en_entity = '&' + 'ndash;'

    for path in ROOT.rglob('*'):
        if not path.is_file():
            continue
        if path.resolve() == self_path:
            continue
        if any(part in SKIP_DIRS for part in path.parts):
            continue
        if path.suffix.lower() not in TEXT_EXTENSIONS:
            continue
        try:
            text = path.read_text(encoding='utf-8')
        except UnicodeDecodeError:
            continue
        lowered = text.lower()
        if em_char in text or en_char in text or em_entity in lowered or en_entity in lowered:
            rel = path.relative_to(ROOT)
            errors.append(f'Em or en dash detected in {rel}. Use hyphens, "to", colons, or commas instead.')
    return errors


def check_api_docs_hidden() -> list[str]:
    errors: list[str] = []
    settings_path = ROOT / 'multition' / 'settings.py'
    settings_text = settings_path.read_text(encoding='utf-8')
    if "os.environ.get('MULTITION_ENABLE_API_DOCS', 'false')" not in settings_text:
        errors.append('multition/settings.py must default MULTITION_ENABLE_API_DOCS to false.')
    if "'SERVE_PUBLIC': False" not in settings_text:
        errors.append('multition/settings.py must keep SPECTACULAR_SETTINGS SERVE_PUBLIC = False.')

    for nginx_file in (ROOT / 'docker' / 'nginx' / 'default.conf', ROOT / 'docker' / 'nginx' / 'tls.conf'):
        if nginx_file.is_file():
            txt = nginx_file.read_text(encoding='utf-8')
            if 'location ^~ /api/v1/docs/' not in txt or 'return 404;' not in txt:
                errors.append(f'{nginx_file.relative_to(ROOT)} must block /api/v1/docs/ with return 404.')
    return errors


def run_all_guards() -> tuple[bool, list[str]]:
    all_errors: list[str] = []
    all_errors.extend(check_public_templates_zero_div())
    all_errors.extend(check_zero_em_dashes())
    all_errors.extend(check_api_docs_hidden())
    return (len(all_errors) == 0), all_errors


def main() -> int:
    ok, errors = run_all_guards()
    if ok:
        print('[PASS] All Multition CI compliance guards succeeded (0 <div> in templates and scripts, 0 em/en dashes, /api/v1/docs/ hidden).')
        return 0
    print('[FAIL] Multition CI compliance guard violations found:', file=sys.stderr)
    for err in errors:
        print(f'  - {err}', file=sys.stderr)
    return 1


if __name__ == '__main__':
    raise SystemExit(main())
