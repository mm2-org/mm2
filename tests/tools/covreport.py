#!/usr/bin/env python
"""Merge coverage pickles and print a per-subsystem report.

    covreport.py --prefix P [--prefix P2 ...] --coverage-dir D [--missing]
                 [--json OUT] [--lcov OUT --src SRCDIR]

With several --prefix values (one install per parallel worker) the first is
canonical: hits recorded under the other prefixes are mapped onto it before
merging, so the report equals that of a serial run.

--lcov writes the hits in LCOV format, for coverage trackers, with every
installed file named by the source file under SRCDIR it was installed
from (X or X.in); files not installed from the source tree are left out.

Runs under the Python being tested.
"""
from __future__ import print_function

import glob
import io
import json
import optparse
import os
import pickle
import sys
import trace

TOP_DIRS = ['bin', 'cron', 'scripts']



def source_files(prefix):
    """Yield (subsystem, absolute path) for every measured file."""
    for dirpath, dirnames, filenames in os.walk(os.path.join(prefix,
                                                             'Mailman')):
        dirnames[:] = sorted(d for d in dirnames if d != 'pythonlib')
        rel = os.path.relpath(dirpath, os.path.join(prefix, 'Mailman'))
        sub = 'core' if rel == '.' else rel.split(os.sep)[0]
        for f in sorted(filenames):
            if f.endswith('.py'):
                yield sub, os.path.join(dirpath, f)
    for top in TOP_DIRS:
        d = os.path.join(prefix, top)
        if not os.path.isdir(d):
            continue
        for f in sorted(os.listdir(d)):
            p = os.path.join(d, f)
            if os.path.isfile(p) and not f.endswith(('.pyc', '.pyo')) \
                    and not f.startswith('.'):
                yield top, p



def canonical(fn, prefix, aliases):
    """Map a path under one of the alias prefixes onto `prefix`."""
    for alias in aliases:
        if fn.startswith(alias + os.sep):
            return prefix + fn[len(alias):]
    return fn



def load_counts(covdir, prefix=None, aliases=()):
    merged = {}
    for path in glob.glob(os.path.join(covdir, 'cov-*.pickle')):
        with open(path, 'rb') as fp:
            for (fn, lineno), n in pickle.load(fp).items():
                key = (canonical(fn, prefix, aliases), lineno)
                merged[key] = merged.get(key, 0) + n
    hit = {}
    for (fn, lineno), n in merged.items():
        hit.setdefault(fn, set()).add(lineno)
    return hit


# Private, and renamed so, in Python 3.
find_executable_linenos = getattr(trace, 'find_executable_linenos', None) \
    or trace._find_executable_linenos



def executable_lines(path):
    try:
        # Python 3 also gives 0 (the start of a module) and None.
        return set(n for n in find_executable_linenos(path) if n)
    except (SyntaxError, IOError, OSError, TypeError):
        return set()



def ranges(nums):
    out = []
    for n in sorted(nums):
        if out and out[-1][1] == n - 1:
            out[-1][1] = n
        else:
            out.append([n, n])
    return ['%d' % a if a == b else '%d-%d' % (a, b) for a, b in out]



def collect(prefix, covdir, aliases=()):
    hits = load_counts(covdir, prefix, aliases)
    subs = {}
    files = {}
    order = []
    for sub, path in source_files(prefix):
        lines = executable_lines(path)
        got = lines & hits.get(os.path.abspath(path), set())
        if sub not in subs:
            subs[sub] = {'lines': 0, 'hit': 0}
            order.append(sub)
        subs[sub]['lines'] += len(lines)
        subs[sub]['hit'] += len(got)
        files[path] = {'lines': len(lines), 'hit': len(got),
                       'missing': ranges(lines - got), 'sub': sub,
                       'linenos': lines, 'hitnos': got}
    return subs, order, files



def sort_subsystems(order):
    pkgs = sorted(s for s in order if s not in TOP_DIRS and s != 'core')
    return [s for s in ['core'] + pkgs + TOP_DIRS if s in order]



def pct(hit, lines):
    return 100.0 * hit / lines if lines else 0.0



def format_table(subs, order, files):
    rows = []
    total = {'lines': 0, 'hit': 0}
    for sub in sort_subsystems(order):
        s = subs[sub]
        touched = sum(1 for f in files.values()
                      if f['sub'] == sub and f['hit'])
        nfiles = sum(1 for f in files.values() if f['sub'] == sub)
        rows.append((sub, s['lines'], s['hit'],
                     '%.0f%%' % pct(s['hit'], s['lines']),
                     '%d/%d' % (touched, nfiles)))
        total['lines'] += s['lines']
        total['hit'] += s['hit']
    nt = sum(1 for f in files.values() if f['hit'])
    rows.append(('TOTAL', total['lines'], total['hit'],
                 '%.0f%%' % pct(total['hit'], total['lines']),
                 '%d/%d' % (nt, len(files))))
    head = ('subsystem', 'lines', 'hit', 'cov', 'modules-touched')
    fmt = '%-12s %7s %7s %5s %16s'
    out = [fmt % head]
    out += [fmt % r for r in rows]
    return '\n'.join(out)



def format_missing(prefix, files):
    out = []
    for path in sorted(files):
        f = files[path]
        if f['missing']:
            out.append('%s: %s' % (os.path.relpath(path, prefix),
                                   ', '.join(f['missing'])))
    return '\n'.join(out)



def format_lcov(prefix, src, files):
    out = []
    for path in sorted(files):
        rel = os.path.relpath(path, prefix)
        for name in (rel, rel + '.in'):
            if os.path.isfile(os.path.join(src, name)):
                break
        else:
            continue
        f = files[path]
        out.append('SF:%s' % name)
        out += ['DA:%d,%d' % (n, n in f['hitnos'])
                for n in sorted(f['linenos'])]
        out += ['LF:%d' % f['lines'], 'LH:%d' % f['hit'], 'end_of_record']
    return u''.join(u'%s\n' % line for line in out)



def main(argv=None):
    op = optparse.OptionParser()
    op.add_option('--prefix', action='append', default=[])
    op.add_option('--coverage-dir', dest='covdir')
    op.add_option('--missing', action='store_true')
    op.add_option('--json', dest='json_out')
    op.add_option('--lcov', dest='lcov_out')
    op.add_option('--src')
    opts, args = op.parse_args(argv)
    if not opts.prefix or not opts.covdir:
        op.error('--prefix and --coverage-dir are required')
    if bool(opts.lcov_out) != bool(opts.src):
        op.error('--lcov and --src go together')
    prefixes = [os.path.abspath(p) for p in opts.prefix]
    prefix = prefixes[0]
    subs, order, files = collect(prefix, opts.covdir, prefixes[1:])
    print(format_table(subs, order, files))
    if opts.missing:
        print()
        print(format_missing(prefix, files))
    if opts.json_out:
        doc = dict(subs)
        doc['files'] = dict(
            (p, {'lines': f['lines'], 'hit': f['hit'],
                 'missing': f['missing']}) for p, f in files.items())
        with io.open(opts.json_out, 'w', encoding='utf-8') as fp:
            fp.write(u'%s\n' % json.dumps(doc, sort_keys=True))
    if opts.lcov_out:
        with io.open(opts.lcov_out, 'w', encoding='utf-8') as fp:
            fp.write(format_lcov(prefix, opts.src, files))
    return 0


if __name__ == '__main__':
    sys.exit(main())
