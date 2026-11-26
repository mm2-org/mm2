#!/usr/bin/env python2
"""Print the sources whose Python 2 syntax tree changed since a revision.

Usage: python2 tests/tools/py2astdiff.py [--root DIR] REV [--strings]
       python2 tests/tools/py2astdiff.py [--root DIR] --list-sources

For every source of the working tree or of REV, prints the path when
ast.dump(ast.parse(...)) of the file at REV (git show REV:path) differs
from the working tree's.  With --strings it compares instead the sorted
lists of all string literals (type and value), so that a rewrite inside
a string, a docstring or a usage text shows up even where a test would
never notice.  The exit status is 0 either way.  A source that is new
since REV, deleted since, or no longer matches the rule of what a source
is, or that does not parse, is printed too.  An unknown REV is an error:
message on stderr, exit status 2.  --root DIR (default: the tree this
file is in) names another git work tree, for the selftests.

Python 2.7 only.  The rule for what a source is is the one of
py3syntax.py (which is Python 3 only and cannot be imported here), and
test_py3syntax.py checks that both give the same list.
"""
from __future__ import print_function

import ast
import os
import re
import subprocess
import sys

TOOLS = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.dirname(os.path.dirname(TOOLS))
DIRS = ('Mailman', 'bin', 'cron', 'scripts', 'misc', 'contrib')
SHEBANG = re.compile(br'^#! *(@PYTHON@|\S*python)')
MODELINE = b'-*- python -*-'



def _matches(name, first):
    if name.endswith('.py') or name.endswith('.py.in'):
        return True
    return bool(SHEBANG.match(first)) or MODELINE in first



def _is_source(path, name):
    if os.path.islink(path) or not os.path.isfile(path):
        return False
    if name.endswith('.py') or name.endswith('.py.in'):
        return True
    with open(path, 'rb') as fp:
        first = fp.readline(1024)
    return _matches(name, first)



def sources(root):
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



def git(root, *args):
    proc = subprocess.Popen(('git',) + args, cwd=root,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    out, err = proc.communicate()
    return proc.returncode, out, err



def old_version(root, rev, rel):
    """The file at rev, or None if it did not exist there."""
    rc, out, _ = git(root, 'show', '%s:%s' % (rev, rel))
    return out if rc == 0 else None



def old_sources(root, rev):
    """The sources at rev, by the same rule, from git's copy."""
    rc, out, err = git(root, 'ls-tree', '-r', '-z', rev, '--', *DIRS)
    if rc != 0:
        raise ValueError(err.strip())
    found = []
    for entry in out.split(b'\0'):
        if not entry:
            continue
        info, _, rel = entry.partition(b'\t')
        if info.split()[0] == b'120000':  # a symbolic link
            continue
        rel = rel.decode('utf-8')
        name = os.path.basename(rel)
        if name.endswith('.py') or name.endswith('.py.in'):
            found.append(rel)
            continue
        data = old_version(root, rev, rel)
        if data is not None and _matches(name, data.split(b'\n', 1)[0]):
            found.append(rel)
    return sorted(found)



def parse(data, rel):
    return ast.parse(data, rel)



def strings(tree):
    return sorted((type(n.s).__name__, n.s) for n in ast.walk(tree)
                  if isinstance(n, ast.Str))



def differs(root, rev, rel, only_strings):
    old = old_version(root, rev, rel)
    path = os.path.join(root, rel)
    if old is None or not os.path.isfile(path):
        return True
    with open(path, 'rb') as fp:
        new = fp.read()
    try:
        a, b = parse(old, rel), parse(new, rel)
    except (SyntaxError, TypeError, ValueError):
        return True
    if only_strings:
        return strings(a) != strings(b)
    return ast.dump(a) != ast.dump(b)



def main(argv):
    args = argv[1:]
    only_strings = '--strings' in args
    args = [a for a in args if a != '--strings']
    root = SRC
    if '--root' in args:
        i = args.index('--root')
        if i + 1 >= len(args):
            print('--root needs a directory', file=sys.stderr)
            return 2
        root = os.path.abspath(args[i + 1])
        del args[i:i + 2]
    if args == ['--list-sources']:
        for rel in sources(root):
            print(rel)
        return 0
    if len(args) != 1 or args[0].startswith('-'):
        print(__doc__.split('\n\n')[1], file=sys.stderr)
        return 2
    rev = args[0]
    try:
        old = old_sources(root, rev)
    except ValueError as e:
        print('py2astdiff: bad revision %r: %s' % (rev, e), file=sys.stderr)
        return 2
    new = sources(root)
    for rel in sorted(set(old) | set(new)):
        if (rel in old) != (rel in new) or \
                differs(root, rev, rel, only_strings):
            print(rel)
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv))
