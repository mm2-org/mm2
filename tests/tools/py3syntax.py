#!/usr/bin/env python3
"""Check that the Python sources of Mailman parse under Python 3.

Usage: python3 tests/tools/py3syntax.py [--update] [--list-sources]
                                        [--verbose]

The sources are every *.py and *.py.in file under Mailman, bin, cron,
scripts, misc and contrib, plus every other regular file in those
directories whose first line is a Python shebang (#! @PYTHON@ or
#! .../python) or contains "-*- python -*-" (bin/*, cron/*, scripts/*).
The .in templates are parsed as they are, without substituting @VAR@.

tests/PY3-UNPARSED lists the sources that do not parse yet.  It may only
shrink: a source that does not parse and is not listed, and a listed
source that parses or is gone, are both failures.  --update rewrites the
list from the tree, keeping the "#" lines directly above an entry that
is still listed.

tests/tools/py2astdiff.py implements the same sources() rule for Python
2.7, which cannot import this module; test_py3syntax.py checks that the
two agree.
"""
from __future__ import print_function

import argparse
import os
import re
import sys
import warnings

TOOLS = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.dirname(os.path.dirname(TOOLS))
LIST = os.path.join('tests', 'PY3-UNPARSED')
DIRS = ('Mailman', 'bin', 'cron', 'scripts', 'misc', 'contrib')
SHEBANG = re.compile(br'^#! *(@PYTHON@|\S*python)')
MODELINE = b'-*- python -*-'
HEADER = """\
# The sources that do not parse under Python 3 yet, one path per line.
# This list may only shrink.  Regenerate it with
#     python3 tests/tools/py3syntax.py --update
# and read "git diff tests/PY3-UNPARSED": lines are only removed.
"""



def _is_source(path, name):
    if os.path.islink(path) or not os.path.isfile(path):
        return False
    if name.endswith('.py') or name.endswith('.py.in'):
        return True
    with open(path, 'rb') as fp:
        first = fp.readline(1024)
    return bool(SHEBANG.match(first)) or MODELINE in first



def sources(root):
    """Sorted paths, relative to root, of the Python sources."""
    found = []
    for top in DIRS:
        for dirpath, dirnames, filenames in os.walk(os.path.join(root, top)):
            dirnames.sort()
            for name in filenames:
                path = os.path.join(dirpath, name)
                if _is_source(path, name):
                    found.append(os.path.relpath(path, root)
                                 .replace(os.sep, '/'))
    return sorted(found)



def unparsed(root):
    """Map each source that Python 3 rejects to "line N: message"."""
    bad = {}
    for rel in sources(root):
        with open(os.path.join(root, rel), 'rb') as fp:
            data = fp.read()
        try:
            with warnings.catch_warnings():
                warnings.simplefilter('ignore')
                compile(data, rel, 'exec', dont_inherit=True)
        except SyntaxError as e:
            bad[rel] = 'line %s: %s' % (e.lineno, e.msg)
        # e.g. a null byte in the source
        except ValueError as e:
            bad[rel] = 'line 0: %s' % e
    return bad



def read_list(root):
    """The paths in tests/PY3-UNPARSED, without comments and blanks."""
    listed = []
    with open(os.path.join(root, LIST), encoding='utf-8') as fp:
        for line in fp:
            line = line.strip()
            if line and not line.startswith('#'):
                listed.append(line)
    return listed



def render_list(old, bad):
    """The text of tests/PY3-UNPARSED for the sources in bad: HEADER,
    then one path per line, each with the "#" comment lines that stood
    directly above it in old (the previous text of the file)."""
    if old.startswith(HEADER):
        old = old[len(HEADER):]
    comments = {}
    pending = []
    for line in old.splitlines():
        line = line.strip()
        if line.startswith('#'):
            pending.append(line)
        else:
            if line:
                comments[line] = pending
            pending = []
    out = HEADER
    for rel in sorted(bad):
        for line in comments.get(rel, []):
            out += line + '\n'
        out += rel + '\n'
    return out



def check(root, listed):
    """Return the problems: an empty list when the tree matches listed."""
    bad = unparsed(root)
    known = set(sources(root))
    problems = []
    for rel in sorted(bad):
        if rel not in listed:
            problems.append('%s: does not parse and is not listed: %s'
                            % (rel, bad[rel]))
    for rel in sorted(set(listed)):
        if rel not in known:
            problems.append('%s: listed in %s but is not a source any more'
                            % (rel, LIST))
        elif rel not in bad:
            problems.append('%s: listed in %s but parses now; remove it '
                            '(--update)' % (rel, LIST))
    return problems



def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    ap.add_argument('--update', action='store_true',
                    help='rewrite %s from the tree' % LIST)
    ap.add_argument('--list-sources', action='store_true',
                    help='print the sources, one per line, and exit')
    ap.add_argument('--verbose', action='store_true',
                    help='also print every source that does not parse, '
                    'with its message')
    args = ap.parse_args(argv)
    if args.list_sources:
        for rel in sources(SRC):
            print(rel)
        return 0
    if args.update:
        path = os.path.join(SRC, LIST)
        old = ''
        if os.path.exists(path):
            with open(path, encoding='utf-8') as fp:
                old = fp.read()
        with open(path, 'w', encoding='utf-8') as fp:
            fp.write(render_list(old, unparsed(SRC)))
    if args.verbose:
        for rel, msg in sorted(unparsed(SRC).items()):
            print('%s: %s' % (rel, msg))
    listed = read_list(SRC)
    problems = check(SRC, listed)
    for problem in problems:
        print(problem)
    if problems:
        print('py3syntax: FAILED')
        return 1
    print('py3syntax: OK (%d unparsed listed)' % len(set(listed)))
    return 0


if __name__ == '__main__':
    sys.exit(main())
