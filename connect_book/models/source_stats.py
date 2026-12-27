"""Offline counts for installed Connect addons. Never return paths or source."""
from functools import lru_cache
import os

from odoo.tools.cloc import Cloc


_LANGUAGES = {'.py': 'python', '.xml': 'xml', '.js': 'js', '.mjs': 'js', '.cjs': 'js'}
_EXCLUDE = {'docs', 'deploy', 'node_modules', 'vendor', 'static/lib', 'static/src/lib'}


@lru_cache(maxsize=4096)
def _lines(path, extension, size, mtime_ns):
    """Include the file revision in the cache key, also on live mounts."""
    if not size:
        return 0
    with open(path, encoding='utf-8') as source:
        count, _ = Cloc().parse(source.read(), extension)
    return count if count >= 0 else None


def source_stats(root):
    counts = dict(lines=0, python=0, xml=0, js=0)
    # A missing or unreadable source must never prevent access to a guide.
    def inaccessible(error):
        counts['lines'] = None

    for folder, dirs, files in os.walk(root, onerror=inaccessible):
        dirs[:] = [name for name in dirs if not name.startswith('.')
                   and name not in _EXCLUDE
                   and os.path.relpath(os.path.join(folder, name), root) not in _EXCLUDE]
        for name in files:
            extension = os.path.splitext(name)[1]
            language = _LANGUAGES.get(extension)
            if not language or name.startswith('.') or '.min.' in name:
                continue
            path = os.path.join(folder, name)
            if os.path.islink(path) or not os.path.isfile(path):
                continue
            counts[language] += 1
            if counts['lines'] is None:
                continue
            try:
                stat = os.stat(path)
                lines = _lines(path, '.js' if language == 'js' else extension,
                               stat.st_size, stat.st_mtime_ns)
                counts['lines'] = counts['lines'] + lines if lines is not None else None
            except (OSError, UnicodeError, RecursionError):
                counts['lines'] = None
    return counts
