"""
Multition Health Tech Automated CI Compliance & Quality Guards.

Checks enforced on every pull request and push:
  1. Zero <div> tags across every template, and no JavaScript that creates <div> elements.
  2. Zero em or en dashes (U+2014, U+2013 or their HTML entities) across repository code, templates, and docs.
  3. Public API documentation (/api/v1/docs/) remains hidden by default in settings and Nginx configs.
  4. Model files are never read with pickle or its relatives, and model_runtime/ uses nothing from the website.
  5. Tools from other people in the workflows, and base images, are named by fingerprint, so nobody can swap them.
"""

from __future__ import annotations

import ast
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
# Written in two parts, so that this file does not find itself.
MERGE_MARKERS = ('<' * 7 + ' ', '>' * 7 + ' ')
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
        if any(line.startswith(MERGE_MARKERS) for line in text.splitlines()):
            errors.append(f'Marker of an unfinished merge in {path.relative_to(ROOT)}.')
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


# These can run code that is hidden in a file.
UNSAFE_READERS = {'cloudpickle', 'dill', 'joblib', 'keras', 'marshal', 'pickle', 'shelve', 'tensorflow', 'torch'}
RUNTIME_PACKAGES = {'model_runtime', 'numpy', 'onnxruntime'}
# The checks of the runtime write their model files with this. The service itself does not use it.
CHECK_PACKAGES = {'ml_pipelines'}


def check_model_files_are_only_data() -> list[str]:
    errors: list[str] = []
    for folder in ('model_runtime', 'ai_cloud'):
        for path in sorted((ROOT / folder).rglob('*.py')):
            if any(part in SKIP_DIRS for part in path.relative_to(ROOT).parts):
                continue
            tree = ast.parse(path.read_text(encoding='utf-8'))
            used = _imported_packages(tree)
            rel = path.relative_to(ROOT)
            if unsafe := used & UNSAFE_READERS:
                errors.append(f'{rel} imports {", ".join(sorted(unsafe))}, which can run code from a file.')
            if any(isinstance(node, ast.keyword) and node.arg == 'allow_pickle' for node in ast.walk(tree)):
                errors.append(f'{rel} uses allow_pickle, which can run code from a file.')
            if folder == 'model_runtime':
                allowed = RUNTIME_PACKAGES | set(sys.stdlib_module_names)
                if path.stem.startswith(('check_', 'tests_', 'measure_')):
                    allowed |= CHECK_PACKAGES
                if other := used - allowed:
                    errors.append(f'{rel} imports {", ".join(sorted(other))}. The runtime stands on its own.')
    return errors


def _imported_packages(tree: ast.AST) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names |= {alias.name.partition('.')[0] for alias in node.names}
        elif isinstance(node, ast.ImportFrom) and not node.level:
            names.add((node.module or '').partition('.')[0])
    return names


PINNED_TOOL = re.compile(r'^[\w.-]+/[\w./-]+@[0-9a-f]{40}$')
PINNED_IMAGE = re.compile(r'@sha256:[0-9a-f]{64}$')


def check_build_tools_are_pinned(root: Path = ROOT) -> list[str]:
    errors: list[str] = []
    for path in sorted((root / '.github' / 'workflows').glob('*.y*ml')):
        for tool in re.findall(r'^\s*(?:-\s+)?uses:\s*[\'"]?([^\s\'"#]+)', path.read_text(encoding='utf-8'), re.MULTILINE):
            if not tool.startswith('./') and not PINNED_TOOL.match(tool):
                errors.append(f'{path.name} uses {tool}. Name it by the 40 characters of its commit, with the version as a comment.')
    for path in sorted(root.rglob('Dockerfile*')):
        if any(part in SKIP_DIRS for part in path.relative_to(root).parts):
            continue
        stages: set[str] = set()
        for image, stage in re.findall(r'^FROM\s+(?:--\S+\s+)*(\S+)(?:\s+AS\s+(\S+))?', path.read_text(encoding='utf-8'), re.MULTILINE | re.IGNORECASE):
            if image not in stages and not PINNED_IMAGE.search(image):
                errors.append(f'{path.relative_to(root)} starts from {image}. Add the sha256 of the image.')
            stages.add(stage)
    return errors


def run_all_guards() -> tuple[bool, list[str]]:
    all_errors: list[str] = []
    all_errors.extend(check_public_templates_zero_div())
    all_errors.extend(check_zero_em_dashes())
    all_errors.extend(check_api_docs_hidden())
    all_errors.extend(check_model_files_are_only_data())
    all_errors.extend(check_build_tools_are_pinned())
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
