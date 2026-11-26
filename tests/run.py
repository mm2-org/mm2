#!/usr/bin/env python3
"""Build the working tree into a scratch prefix and run the test suites.

Usage: python3 tests/run.py
[--suite py3syntax|selftest|legacy|e2e|unit|all] ...
"""
from __future__ import print_function

import argparse
import fcntl
import os
import re
import shutil
import subprocess
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from mmtest.partition import partition  # noqa: E402
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                'tools'))
import py3syntax  # noqa: E402

TESTS = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.dirname(TESTS)
SUITES = ['py3syntax', 'selftest', 'legacy', 'e2e', 'unit']
PARALLEL_SUITES = ['e2e', 'unit']
MAX_AUTO_JOBS = 32



class StepFailed(Exception):
    pass



def parse_jobs(value):
    if value == 'auto':
        return min(MAX_AUTO_JOBS, os.cpu_count() or 1)
    try:
        n = int(value)
    except ValueError:
        n = 0
    if n < 1:
        raise argparse.ArgumentTypeError(
            "must be a positive integer or 'auto'")
    return n



def parse_args(argv):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--python', default='/usr/bin/python2',
                    help='the Python that Mailman is built for and run '
                    'with; default %(default)s')
    ap.add_argument('--build-dir',
                    help='where to build and install Mailman; default '
                    '$TMPDIR/mailman-tests/<basename of --python>')
    ap.add_argument('--no-build', action='store_true',
                    help='reuse the installs of an earlier run and rebuild '
                    'only an unfinished one (the test mm_cfg.py and the '
                    'site hooks are always refreshed)')
    ap.add_argument('--suite', default='all',
                    choices=SUITES + ['all'],
                    help="the suite to run; 'all' (the default) runs "
                    "those that exist")
    ap.add_argument('-k', dest='substr', metavar='SUBSTR',
                    help='run only the tests whose id (module.Class.test) '
                    'contains SUBSTR (not for the legacy suite)')
    ap.add_argument('--coverage', action='store_true',
                    help='record line coverage in every process and write '
                    '$BUILD/coverage-report.txt')
    ap.add_argument('--record', action='store_true',
                    help='write the golden files instead of comparing '
                    'with them')
    ap.add_argument('-j', '--jobs', type=parse_jobs, default=1,
                    help="run the e2e and unit suites in this many parallel "
                    "workers, each with its own install ('auto': "
                    "min(%d, cpu count)); default 1" % MAX_AUTO_JOBS)
    ap.add_argument('-v', dest='verbose', action='store_true',
                    help='print the name of every test (not for the legacy '
                    'suite)')
    args = ap.parse_args(argv)
    if not args.build_dir:
        tmp = os.environ.get('TMPDIR') or '/tmp'
        args.build_dir = os.path.join(tmp, 'mailman-tests',
                                      os.path.basename(args.python))
    args.build_dir = os.path.abspath(args.build_dir)
    return args



def inst_path(args, worker):
    """Install prefix of worker 1..jobs.

    With --jobs 1 the one install stays $BUILD/inst, as it always was.
    With more jobs every worker (worker 1 included) gets $BUILD/inst-<n>, so
    that the install of a serial run is never mistaken for a worker's.
    """
    if args.jobs == 1:
        return os.path.join(args.build_dir, 'inst')
    return os.path.join(args.build_dir, 'inst-%d' % worker)



def make_env(args, worker=1):
    build = args.build_dir
    pypath = [os.path.join(build, 'site'), TESTS]
    env = dict(os.environ)
    env['MMTEST_PREFIX'] = inst_path(args, worker)
    env['PYTHONDONTWRITEBYTECODE'] = '1'
    env['MMTEST_SRC'] = SRC
    env['MMTEST_PYTHON'] = args.python
    env['PYTHONPATH'] = os.pathsep.join(pypath)
    if args.record:
        env['MMTEST_RECORD'] = '1'
    if args.coverage:
        env['MMTEST_COVERAGE_DIR'] = os.path.join(build, 'coverage')
    return env



def lock_build_dir(build):
    """Hold an exclusive lock on $BUILD/.lock for the life of the process."""
    if not os.path.isdir(build):
        os.makedirs(build)
    fp = open(os.path.join(build, '.lock'), 'w')
    try:
        fcntl.flock(fp, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except (IOError, OSError):
        fp.close()
        return None
    return fp



def step(build, name, cmd, env, cwd, quiet=False):
    """Run one build step, logging to $BUILD/logs/<name>.log."""
    logdir = os.path.join(build, 'logs')
    if not os.path.isdir(logdir):
        os.makedirs(logdir)
    log = os.path.join(logdir, name + '.log')
    if not quiet:
        print('==> %s' % name)
    with open(log, 'wb') as fp:
        rc = subprocess.call(cmd, cwd=cwd, env=env, stdout=fp,
                             stderr=subprocess.STDOUT)
    if rc != 0:
        with open(log, 'rb') as fp:
            tail = fp.read().decode('utf-8', 'replace').splitlines()[-40:]
        print('\n'.join(tail))
        raise StepFailed('step %s failed (rc=%d), log: %s' % (name, rc, log))



def copy_tree(build):
    dest = os.path.join(build, 'src')
    if os.path.isdir(dest):
        shutil.rmtree(dest)
    out = subprocess.check_output(
        ['git', 'ls-files', '-co', '--exclude-standard', '-z'], cwd=SRC)
    for rel in out.decode('utf-8', 'surrogateescape').split('\0'):
        if not rel:
            continue
        s = os.path.join(SRC, rel)
        if not os.path.lexists(s) or os.path.isdir(s) and \
                not os.path.islink(s):
            # deleted in the working tree, or a submodule
            continue
        d = os.path.join(dest, rel)
        if not os.path.isdir(os.path.dirname(d)):
            os.makedirs(os.path.dirname(d))
        if os.path.islink(s):
            os.symlink(os.readlink(s), d)
        else:
            shutil.copy2(s, d)
    return dest



def is_built(inst):
    """An install counts only if its last build step wrote the marker."""
    return os.path.isfile(os.path.join(inst, '.built'))



def install_site(args):
    """Copy the sitecustomize hooks; cheap, so also done with --no-build."""
    site = os.path.join(args.build_dir, 'site')
    if not os.path.isdir(site):
        os.makedirs(site)
    shutil.copy(os.path.join(TESTS, 'mmtest', 'site', 'sitecustomize.py'),
                site)
    for i in range(1, args.jobs + 1):
        cfg = os.path.join(inst_path(args, i), 'Mailman', 'mm_cfg.py')
        if os.path.isdir(os.path.dirname(cfg)):
            shutil.copy(os.path.join(TESTS, 'mmtest', 'cfg', 'mm_cfg.py'),
                        cfg)



def build_env(args, worker, tmp):
    """The environment of the build steps: their temporary files go to tmp."""
    env = make_env(args, worker)
    env['TMPDIR'] = tmp
    return env



def build_worker(args, worker, src, user, group, tmp):
    """Configure, make and install one tree; src must be its own copy."""
    build = args.build_dir
    env = build_env(args, worker, tmp)
    inst = inst_path(args, worker)
    quiet = args.jobs > 1
    sfx = '' if args.jobs == 1 else '-%d' % worker
    step(build, 'configure' + sfx, [
        './configure',
        '--prefix=' + inst,
        '--with-var-prefix=' + os.path.join(inst, 'var'),
        '--with-python=' + args.python,
        '--with-username=' + user,
        '--with-groupname=' + group,
        '--with-mailhost=localhost.localdomain',
        '--with-urlhost=localhost.localdomain',
        '--without-permcheck'], env, src, quiet)
    step(build, 'make' + sfx, ['make'], env, src, quiet)
    step(build, 'install' + sfx, ['make', 'install'], env, src, quiet)
    # As the installation instructions say: make install leaves the
    # directories without the set-group-id bit that check_perms wants.
    step(build, 'check_perms' + sfx,
         [args.python, os.path.join(inst, 'bin', 'check_perms'), '-f'],
         env, inst, quiet)
    shutil.copy(os.path.join(TESTS, 'mmtest', 'cfg', 'mm_cfg.py'),
                os.path.join(inst, 'Mailman', 'mm_cfg.py'))
    step(build, 'mmsitepass' + sfx,
         [args.python, os.path.join(inst, 'bin', 'mmsitepass'), 'sitepw'],
         env, inst, quiet)
    step(build, 'newlist' + sfx,
         [args.python, os.path.join(inst, 'bin', 'newlist'), '-q', 'mailman',
          'site-owner@localhost.localdomain', 'sitepw'], env, inst,
         quiet)
    shutil.copytree(os.path.join(inst, 'var'),
                    os.path.join(inst, 'var.pristine'), symlinks=True)
    with open(os.path.join(inst, '.built'), 'w') as fp:
        fp.write('ok\n')



def build_tree(args):
    """Build the installs that are needed, in parallel when jobs > 1.

    The source is copied and autoreconf run once; every extra worker then
    gets its own copy of that tree, since configure and make are not safe to
    run twice in one tree.  --no-build builds only installs without .built.
    """
    build = args.build_dir
    workers = list(range(1, args.jobs + 1))
    if args.no_build:
        workers = [i for i in workers if not is_built(inst_path(args, i))]
    if not workers:
        install_site(args)
        return
    for i in workers:
        if os.path.lexists(inst_path(args, i)):
            shutil.rmtree(inst_path(args, i))
    install_site(args)
    src = copy_tree(build)
    user = subprocess.check_output(['id', '-un']).decode().strip()
    group = subprocess.check_output(['id', '-gn']).decode().strip()
    # Temporary files of the build steps go to $BUILD/tmp, made afresh for
    # every build and removed once it has succeeded.
    tmp = os.path.join(build, 'tmp')
    if os.path.isdir(tmp):
        shutil.rmtree(tmp)
    os.makedirs(tmp)
    step(build, 'autoreconf', ['autoreconf', '-fi'],
         build_env(args, workers[0], tmp), src)
    if args.jobs > 1:
        print('==> building %d installs in parallel (logs: %s)' % (
            len(workers), os.path.join(build, 'logs', '*-<n>.log')))
    errors = []

    def job(i):
        try:
            tree = src
            if args.jobs > 1:
                tree = os.path.join(build, 'src-%d' % i)
                if os.path.isdir(tree):
                    shutil.rmtree(tree)
                shutil.copytree(src, tree, symlinks=True)
            build_worker(args, i, tree, user, group, tmp)
        # reported below, after all threads finish
        except Exception as e:
            errors.append(e)

    threads = [threading.Thread(target=job, args=(i,)) for i in workers]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    if errors:
        raise errors[0]
    shutil.rmtree(tmp)



def runner_cmd(args, name, *extra):
    cmd = [args.python, '-m', 'mmtest.runner', '--suite', name]
    if args.substr:
        cmd += ['-k', args.substr]
    if args.verbose:
        cmd.append('-v')
    return cmd + list(extra)



def read_timings(build):
    out = {}
    try:
        with open(os.path.join(build, 'timings.txt')) as fp:
            for line in fp:
                parts = line.split()
                if len(parts) == 2:
                    out[parts[0]] = float(parts[1])
    except (IOError, OSError, ValueError):
        pass
    return out



def update_timings(build, files):
    """Merge per-worker timing files into $BUILD/timings.txt."""
    timings = read_timings(build)
    for path in files:
        if os.path.isfile(path):
            with open(path) as fp:
                for line in fp:
                    parts = line.split()
                    if len(parts) == 2:
                        timings[parts[0]] = float(parts[1])
    with open(os.path.join(build, 'timings.txt'), 'w') as fp:
        for cid in sorted(timings):
            fp.write('%s %.3f\n' % (cid, timings[cid]))



def run_serial(args, env, name):
    inst = inst_path(args, 1)
    extra = []
    if name == 'legacy':
        cmd = [args.python, os.path.join(TESTS, 'testall.py')]
        cwd = inst
        # The legacy tests do a bare `import paths`, which lives in bin/.
        env = dict(env)
        env['PYTHONPATH'] = os.pathsep.join(
            [os.path.join(inst, 'bin'), env['PYTHONPATH']])
    else:
        if name in PARALLEL_SUITES:
            tfile = os.path.join(args.build_dir, 'logs',
                                 'timings-%s.txt' % name)
            if not os.path.isdir(os.path.dirname(tfile)):
                os.makedirs(os.path.dirname(tfile))
            extra = ['--timings-out', tfile]
        cmd = runner_cmd(args, name, *extra)
        cwd = TESTS if name == 'selftest' else inst
    print('==> suite %s' % name)
    sys.stdout.flush()
    ok = subprocess.call(cmd, cwd=cwd, env=env) == 0
    if extra:
        update_timings(args.build_dir, [extra[1]])
    return ok


SUMMARY_KEYS = ['failures', 'errors', 'skipped', 'expected failures',
                'unexpected successes']



def parse_log(path):
    """Return (tests run, {counter: n}, failed, failure text) of a log."""
    with open(path, 'rb') as fp:
        lines = fp.read().decode('utf-8', 'replace').splitlines()
    ran = None
    for idx, line in enumerate(lines):
        m = re.match(r'^Ran (\d+) tests? in ', line)
        if m:
            ran = int(m.group(1))
            ran_idx = idx
    if ran is None:
        return None, {}, True, '\n'.join(lines[-40:])
    counts = {}
    failed = False
    for line in lines[ran_idx + 1:]:
        m = re.match(r'^(OK|FAILED)(?: \((.*)\))?$', line)
        if m:
            failed = m.group(1) == 'FAILED'
            for part in (m.group(2) or '').split(', '):
                k, _, v = part.partition('=')
                if v.isdigit():
                    counts[k] = counts.get(k, 0) + int(v)
    text = ''
    if failed:
        first = [i for i, l in enumerate(lines[:ran_idx])
                 if l == '=' * 70]
        if first:
            text = '\n'.join(lines[first[0]:ran_idx - 1])
    return ran, counts, failed, text



def run_parallel(args, name):
    """Run one suite in args.jobs workers; return True if all passed."""
    build = args.build_dir
    logdir = os.path.join(build, 'logs')
    if not os.path.isdir(logdir):
        os.makedirs(logdir)
    env1 = make_env(args, 1)
    listing = subprocess.Popen(
        runner_cmd(args, name, '--list-classes'), cwd=inst_path(args, 1),
        env=env1, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    out, err = listing.communicate()
    print('==> suite %s (%d workers)' % (name, args.jobs))
    if listing.returncode != 0:
        print(err.decode('utf-8', 'replace'))
        return False
    counts = {}
    for line in out.decode('utf-8').splitlines():
        cid, _, n = line.rpartition(' ')
        counts[cid] = int(n)
    if not counts:
        print('no tests in suite %s' % name)
        return True
    bins = [b for b in partition(sorted(counts), args.jobs,
                                 read_timings(build)) if b]
    procs = []
    start = time.time()
    for idx, classes in enumerate(bins, 1):
        base = os.path.join(logdir, '%s-%d' % (name, idx))
        with open(base + '.classes', 'w') as fp:
            fp.write(''.join(c + '\n' for c in classes))
        log = open(os.path.join(logdir, 'worker-%s-%d.log' % (name, idx)),
                   'wb')
        cmd = runner_cmd(args, name, '--classes-file', base + '.classes',
                         '--timings-out', base + '.timings')
        procs.append((idx, classes, base, log, subprocess.Popen(
            cmd, cwd=inst_path(args, idx), env=make_env(args, idx),
            stdout=log, stderr=subprocess.STDOUT)))
    rcs = [(p[4].wait(), p[3].close())[0] for p in procs]
    wall = time.time() - start
    update_timings(build, [p[2] + '.timings' for p in procs])
    total = 0
    merged = {}
    ok = True
    expected = sum(counts.values())
    failure_texts = []
    for (idx, classes, base, log, _), rc in zip(procs, rcs):
        logname = os.path.join(logdir, 'worker-%s-%d.log' % (name, idx))
        ran, cnt, failed, text = parse_log(logname)
        if ran is not None:
            total += ran
        for k, v in cnt.items():
            merged[k] = merged.get(k, 0) + v
        notrun = set(classes)
        if os.path.isfile(base + '.timings'):
            with open(base + '.timings') as fp:
                notrun -= set(l.split()[0] for l in fp if l.strip())
        if rc != 0 or failed or ran is None or notrun:
            ok = False
            failure_texts.append((logname, text, ran is None, sorted(notrun)))
    if total != expected:
        ok = False
    for logname, text, crashed, notrun in failure_texts:
        print('\n' + '#' * 70)
        print('worker log: %s' % logname)
        if crashed:
            print('worker produced no test summary (crashed?); log tail:')
        if text:
            print(text)
        if notrun:
            print('classes not run: %s' % ', '.join(notrun))
    print('\n' + '-' * 70)
    print('Ran %d test%s in %.3fs\n' % (total, '' if total == 1 else 's',
                                         wall))
    if total != expected:
        print('expected %d tests, workers ran %d' % (expected, total))
    parts = ['%s=%d' % (k, merged[k]) for k in SUMMARY_KEYS if merged.get(k)]
    bad = [k for k in ('failures', 'errors') if merged.get(k)]
    if ok:
        print('OK' + (' (%s)' % ', '.join(parts) if parts else ''))
    else:
        print('FAILED' + (' (%s)' % ', '.join(parts) if bad else ''))
        print('logs: %s' % os.path.join(logdir, 'worker-%s-*.log' % name))
    return ok


REQUIRED_MODULES = ('distutils', 'json', 'dns.resolver')



def check_python(args):
    """Return an error message when --python lacks a required module."""
    missing = []
    for mod in REQUIRED_MODULES:
        rc = subprocess.call([args.python, '-c', 'import ' + mod],
                             stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL)
        if rc != 0:
            missing.append(mod)
    if missing:
        return '%s cannot import %s; see tests/README' % (
            args.python, ', '.join(missing))
    return None



def write_coverage_report(args, env, covdir):
    if not os.path.isdir(covdir):
        print('no coverage data recorded')
        return
    cmd = [args.python, os.path.join(TESTS, 'tools', 'covreport.py'),
           '--coverage-dir', covdir]
    for i in range(1, args.jobs + 1):
        cmd += ['--prefix', inst_path(args, i)]
    out = subprocess.check_output(cmd, env=env)
    report = os.path.join(args.build_dir, 'coverage-report.txt')
    with open(report, 'wb') as fp:
        fp.write(out)
    print(out.decode('utf-8', 'replace'), end='')
    print('(saved to %s)' % report)



def main(argv=None):
    args = parse_args(argv if argv is not None else sys.argv[1:])
    env = make_env(args)
    if args.suite == 'all':
        # Only `all` skips suites whose directory does not exist yet.
        names = [n for n in SUITES if n == 'py3syntax' or os.path.exists(
            os.path.join(TESTS, 'testall.py' if n == 'legacy' else n))]
    else:
        names = [args.suite]
    needs_build = any(n not in ('py3syntax', 'selftest') for n in names)
    lock = None
    if needs_build:
        error = check_python(args)
        if error:
            print(error)
            return 1
        lock = lock_build_dir(args.build_dir)
        if lock is None:
            print('another run.py is using build dir %s (it holds %s); '
                  'wait for it or use --build-dir' % (
                      args.build_dir,
                      os.path.join(args.build_dir, '.lock')))
            return 1
    try:
        if needs_build:
            build_tree(args)
    except StepFailed as e:
        print(e)
        return 1
    covdir = env.get('MMTEST_COVERAGE_DIR')
    if covdir and os.path.isdir(covdir):
        shutil.rmtree(covdir)
    ok = True
    for n in names:
        if n == 'py3syntax':
            print('==> suite %s' % n)
            sys.stdout.flush()
            ok = py3syntax.main([]) == 0 and ok
        elif args.jobs > 1 and n in PARALLEL_SUITES:
            ok = run_parallel(args, n) and ok
        else:
            ok = run_serial(args, env, n) and ok
    if covdir:
        write_coverage_report(args, env, covdir)
    return 0 if ok else 1


if __name__ == '__main__':
    sys.exit(main())
