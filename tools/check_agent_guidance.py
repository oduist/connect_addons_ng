"""Check repository guidance, decisions, test imports and prompt lists offline."""

import ast
import re
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
DECISIONS = ROOT / 'specs/decisions'
LINK = re.compile(r'\]\(([^\s)#]+)(?:#[^)]*)?\)')
ADR_PATH = re.compile(r'\bdecisions/(\d{3}-[a-zA-Z0-9-]+\.md)\b')
ADR_LINK = re.compile(r'\[ADR-(\d{3})\]\(([^)#]+\.md)')


def check_decisions():
    seen = {}
    for path in sorted(DECISIONS.glob('*.md')):
        if path.name == 'README.md':
            continue
        if not re.fullmatch(r'\d{3}-[a-z0-9-]+\.md', path.name):
            yield f'Invalid decision filename: {path.name}'
            continue
        number = path.name[:3]
        if number in seen:
            yield f'Duplicate ADR-{number}: {seen[number]} and {path.name}'
        seen[number] = path.name
        title = path.read_text(encoding='utf-8').lstrip().partition('\n')[0]
        if not re.match(rf'^#\s+(?:ADR[- ]?)?{number}\b', title):
            yield f'{path.name}: title must start with its decision number'


def check_links(path):
    if not path.is_file():
        yield f'Missing {path.relative_to(ROOT)}'
        return
    for line_no, line in enumerate(path.read_text(encoding='utf-8').splitlines(), 1):
        for target in LINK.findall(line):
            if '://' not in target and not (path.parent / target).exists():
                yield f'{path.relative_to(ROOT)}:{line_no}: missing {target}'


def check_tests(module):
    tests = module / 'tests'
    names = {path.stem for path in tests.glob('test_*.py')}
    if not names:
        return
    init = tests / '__init__.py'
    if not init.is_file():
        yield f'Missing {init.relative_to(ROOT)}'
        return
    tree = ast.parse(init.read_text(encoding='utf-8'), filename=str(init))
    imports = {
        alias.name
        for node in tree.body
        if isinstance(node, ast.ImportFrom) and node.level == 1 and node.module is None
        for alias in node.names
    }
    for missing in sorted(names - imports):
        yield f'{init.relative_to(ROOT)}: missing import for {missing}'


def prompt_languages(path):
    """Read the literal choices without importing the Odoo registry."""
    tree = ast.parse(path.read_text(encoding='utf-8'), filename=str(path))
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == '_get_language_selection':
            for statement in node.body:
                if isinstance(statement, ast.Return):
                    return ast.literal_eval(statement.value)
            raise ValueError(f'{path}: expected a literal prompt language list')
    return None


def check_repository():
    yield from check_decisions()
    yield from check_links(ROOT / 'AGENTS.md')
    yield from check_links(ROOT / 'portal/AGENTS.md')
    expected = prompt_languages(ROOT / 'connect/models/user.py')
    if not expected:
        yield 'Missing core prompt language list'
    for manifest in sorted(ROOT.glob('connect*/__manifest__.py')):
        module = manifest.parent
        yield from check_links(module / 'AGENTS.md')
        for guide in module.glob('*/AGENTS.md'):
            yield from check_links(guide)
        yield from check_tests(module)
        for path in module.glob('models/*callflow.py'):
            languages = prompt_languages(path)
            if languages is not None and languages != expected:
                yield f'{path.relative_to(ROOT)}: prompt languages differ from connect.user'
    for path in (ROOT / 'specs').rglob('*.md'):
        text = path.read_text(encoding='utf-8')
        for name in ADR_PATH.findall(text):
            if not (DECISIONS / name).is_file():
                yield f'{path.relative_to(ROOT)}: unknown decision file {name}'
        for label, link in ADR_LINK.findall(text):
            target = path.parent / link
            if target.name[:3] != label or not target.is_file():
                yield f'{path.relative_to(ROOT)}: invalid ADR-{label} link to {target.name}'


if __name__ == '__main__':
    errors = list(check_repository())
    if errors:
        raise SystemExit('\n'.join(errors))
    print('Module guides, local links, decisions, Odoo test imports and prompt lists passed.')
