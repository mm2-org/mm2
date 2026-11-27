#!/usr/bin/env python3
"""Build the working tree into a scratch prefix and run the test suites.

Usage: python3 tests/run.py
[--suite py3syntax|selftest|legacy|e2e|unit|typecheck|all] ...
"""
from __future__ import print_function

import argparse
import fcntl
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from mmtest import env as mmenv  # noqa: E402
from mmtest.failing import check, read_list, write_list  # noqa: E402
from mmtest.partition import partition  # noqa: E402
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                'tools'))
import py3syntax  # noqa: E402

TESTS = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.dirname(TESTS)
SUITES = ['py3syntax', 'selftest', 'legacy', 'e2e', 'unit', 'typecheck']
PARALLEL_SUITES = ['e2e', 'unit']
MAX_AUTO_JOBS = 32
FAILING = os.path.join(TESTS, 'PY3-FAILING')
FAILING_HEADER = '''Tests that are expected to fail; see "Failing list" in
tests/README.  Written by run.py --update-failing; do not edit by hand.'''
TOLERATED_STEPS = ('update', 'check_perms', 'mmsitepass', 'newlist')
TEST_TIMEOUT = 300
# With the failing list, a runner process that lasts longer than this is
# killed.  A healthy full run of one suite in one process takes well under
# an hour; this only catches a hang outside the reach of --test-timeout
# (module import, setUpModule, setUpClass, tearDownClass).
RUNNER_TIMEOUT = 7200



class StepFailed(Exception):
    pass



class Stopped(Exception):
    """run.py is stopping: a build step was killed or not started.  Not a
    StepFailed, so that no step is tolerated or recorded as failed."""



class Terminated(BaseException):
    """run.py was sent a signal; not an Exception, so that nothing in the
    way catches it (like the test time limit)."""

    def __init__(self, signum):
        BaseException.__init__(self, signum)
        self.signum = signum


# The processes that run.py started, each the leader of a process group of
# its own, and the lock of the list.  When run.py ends, interrupted or
# not, guarded() kills the groups: the runners, and what the tests started
# under them (queue runners, mailmanctl, fake servers).  Once STOPPING is
# set, nothing new is started and no build step counts as done.
STARTED = []
STARTED_LOCK = threading.Lock()
STOPPING = []
# The build threads, which guarded() waits for before it returns.
BUILD_THREADS = []
HANDLED_SIGNALS = (signal.SIGTERM, signal.SIGINT, signal.SIGHUP)
# The signals guarded() got; only the first one raises Terminated.
SIGNALLED = []
# Non-empty while the main thread starts and registers a process; a signal
# then waits in DEFERRED until the process is registered.
HOLD = []
DEFERRED = []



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
    ap.add_argument('--python', default='/usr/bin/python3',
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
                    '$BUILD/coverage-report.txt and $BUILD/coverage.lcov')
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
    ap.add_argument('--update-failing', action='store_true',
                    help='run as usual, then rewrite %s from the tests and '
                    'build steps that failed, print the entries added and '
                    'removed, and exit 0; not when a selftest or py3syntax '
                    'failed' % FAILING)
    ap.add_argument('--skip-listed', action='store_true',
                    help='do not run the tests listed in %s' % FAILING)
    ap.add_argument('--no-list', action='store_true',
                    help='ignore %s: run every suite as if the file did '
                    'not exist, so that the failures are reported with '
                    'their tracebacks (build steps listed there as build:* '
                    'are still tolerated, so that the build completes); '
                    'with --suite and -k, the way to see why a listed test '
                    'fails' % FAILING)
    ap.add_argument('--runner-timeout', type=int, default=RUNNER_TIMEOUT,
                    metavar='SECONDS',
                    help='with %s, kill a test runner process that lasts '
                    'longer than this; default %%(default)d' % FAILING)
    args = ap.parse_args(argv)
    if args.update_failing and (args.substr or args.suite != 'all'):
        ap.error('--update-failing cannot be used with -k or --suite')
    if args.update_failing and args.skip_listed:
        ap.error('--update-failing cannot be used with --skip-listed')
    if args.no_list and args.update_failing:
        ap.error('--no-list cannot be used with --update-failing')
    if args.no_list and args.skip_listed:
        ap.error('--no-list cannot be used with --skip-listed')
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



def step(build, name, cmd, env, cwd, quiet=False, tail=True):
    """Run one build step, logging to $BUILD/logs/<name>.log; a failure
    prints the end of the log unless tail is false."""
    logdir = os.path.join(build, 'logs')
    if not os.path.isdir(logdir):
        os.makedirs(logdir)
    log = os.path.join(logdir, name + '.log')
    if not quiet:
        print('==> %s' % name)
    with open(log, 'wb') as fp:
        proc = spawn(cmd, cwd=cwd, env=env, stdout=fp,
                     stderr=subprocess.STDOUT)
        rc = proc.wait()
        forget(proc)
    if STOPPING:
        # Killed by kill_started, or finished just as it ran: either way
        # the build is not going to be finished.
        raise Stopped('step %s: run.py is stopping' % name)
    if rc != 0:
        if tail:
            with open(log, 'rb') as fp:
                lines = fp.read().decode('utf-8', 'replace').splitlines()
            print('\n'.join(lines[-40:]))
        raise StepFailed('step %s failed (rc=%d), log: %s' % (name, rc, log))



def tolerant_step(args, name, build, sfx, cmd, env, cwd, quiet):
    """Run a build step that the failing list may allow to fail.

    The outcome goes to args.build_outcomes as 'build:<name>'.  A failure
    stops the build unless the step is listed (or the list is being
    rewritten); a tolerated failure prints one line, not the log's tail.
    """
    ident = 'build:' + name
    tolerated = ident in args.failing or args.update_failing
    try:
        step(build, name + sfx, cmd, env, cwd, quiet, tail=not tolerated)
    except StepFailed:
        with args.build_lock:
            args.build_outcomes[ident] = 'fail'
        if not tolerated:
            raise
        # One line: a build of many workers would print a traceback each.
        print('%s failed%s; log: %s' % (
            ident, ' as listed' if ident in args.failing else
            ' (going on, for --update-failing)',
            os.path.join(build, 'logs', name + sfx + '.log')))
    else:
        with args.build_lock:
            args.build_outcomes.setdefault(ident, 'pass')



def spawn(cmd, **kw):
    """Popen in a process group of its own, which guarded() will kill."""
    main = threading.current_thread() is threading.main_thread()
    try:
        with STARTED_LOCK:
            if STOPPING:
                raise Stopped('not starting %s: run.py is stopping' % cmd[0])
            # In the main thread a signal (handled there) must not come
            # between the start and the registration: on_signal defers it.
            if main:
                HOLD.append(True)
            try:
                proc = subprocess.Popen(cmd, start_new_session=True, **kw)
                STARTED.append(proc)
            finally:
                if main:
                    HOLD.pop()
    finally:
        if main and DEFERRED:
            raise Terminated(DEFERRED.pop())
    return proc



def forget(proc):
    with STARTED_LOCK:
        if proc in STARTED:
            STARTED.remove(proc)



def kill_started(grace=3.0):
    """Kill the process group of every process that is still registered:
    SIGTERM, then SIGKILL for what is left after grace seconds."""
    with STARTED_LOCK:
        STOPPING.append(True)
        procs = list(STARTED)
        del STARTED[:]

    def signal_all(sig):
        for proc in procs:
            try:
                os.killpg(proc.pid, sig)
            except OSError:
                pass

    def groups_left():
        # The leader is ours: reap it, or its group would stay (as a
        # zombie) for ever.
        left = 0
        for proc in procs:
            proc.poll()
            try:
                os.killpg(proc.pid, 0)
                left += 1
            except OSError:
                pass
        return left

    signal_all(signal.SIGTERM)
    deadline = time.time() + grace
    while groups_left() and time.time() < deadline:
        time.sleep(0.05)
    signal_all(signal.SIGKILL)
    for proc in procs:
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            pass



def on_signal(signum, frame):
    if SIGNALLED:
        # already stopping
        return
    SIGNALLED.append(signum)
    if HOLD:
        DEFERRED.append(signum)
    else:
        raise Terminated(signum)



def guarded(func):
    """Return func(); when run.py gets SIGTERM, SIGINT or SIGHUP, or func
    raises, first kill the processes that run.py started and wait for the
    build threads.  A signal ends with the conventional status, 128 + the
    signal number.  A signal that is ignored on entry (nohup) stays so."""
    old = {}
    for sig in HANDLED_SIGNALS:
        if signal.getsignal(sig) != signal.SIG_IGN:
            old[sig] = signal.signal(sig, on_signal)
    try:
        try:
            return func()
        except Terminated as e:
            for sig in old:
                signal.signal(sig, signal.SIG_IGN)
            print('\nrun.py: got %s; stopping the test processes' %
                  signal.Signals(e.signum).name, file=sys.stderr)
            return 128 + e.signum
        finally:
            for sig in old:
                signal.signal(sig, signal.SIG_IGN)
            kill_started()
            # They cannot start anything now, and their steps end at once.
            for t in list(BUILD_THREADS):
                t.join(60)
    finally:
        for sig, handler_ in old.items():
            signal.signal(sig, handler_)
        if not any(t.is_alive() for t in BUILD_THREADS):
            del BUILD_THREADS[:]
            del STOPPING[:]
        del SIGNALLED[:]
        del DEFERRED[:]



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
    step(build, 'install' + sfx, ['make', 'doinstall'], env, src, quiet)
    # make install is doinstall and then update, which runs bin/update.
    tolerant_step(args, 'update', build, sfx, ['make', 'update'], env, src,
                  quiet)
    # As the installation instructions say: make install (doinstall and
    # update) leaves the directories without the set-group-id bit that
    # check_perms wants.
    tolerant_step(args, 'check_perms', build, sfx,
                  [args.python, os.path.join(inst, 'bin', 'check_perms'),
                   '-f'], env, inst, quiet)
    shutil.copy(os.path.join(TESTS, 'mmtest', 'cfg', 'mm_cfg.py'),
                os.path.join(inst, 'Mailman', 'mm_cfg.py'))
    tolerant_step(args, 'mmsitepass', build, sfx,
                  [args.python, os.path.join(inst, 'bin', 'mmsitepass'),
                   'sitepw'], env, inst, quiet)
    tolerant_step(args, 'newlist', build, sfx,
                  [args.python, os.path.join(inst, 'bin', 'newlist'), '-q',
                   'mailman', 'site-owner@localhost.localdomain', 'sitepw'],
                  env, inst, quiet)
    shutil.copytree(os.path.join(inst, 'var'),
                    os.path.join(inst, 'var.pristine'), symlinks=True)
    with STARTED_LOCK:
        if STOPPING:
            raise Stopped('not finishing %s: run.py is stopping' % inst)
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

    threads = [threading.Thread(target=job, args=(i,), daemon=True)
               for i in workers]
    BUILD_THREADS.extend(threads)
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    del BUILD_THREADS[:]
    if errors:
        raise errors[0]
    shutil.rmtree(tmp)



def runner_cmd(args, name, *extra):
    cmd = [args.python, '-m', 'mmtest.runner', '--suite', name]
    if args.substr:
        cmd += ['-k', args.substr]
    if args.verbose:
        cmd.append('-v')
    if args.skip_listed:
        cmd.append('--skip-listed')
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



def list_options(args, base):
    """The runner options that go with the failing list, and the file the
    outcomes will be in; empty without the list."""
    if not use_list(args):
        return [], None
    out = base + '.outcomes'
    # A stale file of an earlier run must never be taken for this one's.
    if os.path.lexists(out):
        os.remove(out)
    return ['--failing-list', FAILING, '--outcomes-out', out,
            '--test-timeout', str(TEST_TIMEOUT)], out



def use_list(args):
    return not args.no_list and (os.path.exists(FAILING) or
                                 args.update_failing)



def wait_or_kill(proc, deadline):
    """Wait for proc until deadline (None: for ever); kill its process
    group when that passes.  Return (returncode, killed)."""
    timeout = None if deadline is None else max(0, deadline - time.time())
    try:
        rc, killed = proc.wait(timeout=timeout), False
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            proc.kill()
        rc, killed = proc.wait(), True
    forget(proc)
    return rc, killed



def start_runner(args, cmd, **kw):
    """Popen a test runner in a process group of its own, so that
    wait_or_kill and guarded can kill it with whatever it started."""
    return spawn(cmd, **kw)



def deadline_of(args):
    return time.time() + args.runner_timeout if use_list(args) else None



def read_outcomes(path, into):
    if path and os.path.isfile(path):
        with open(path, 'rb') as fp:
            for line in fp.read().decode('utf-8').splitlines():
                ident, _, outcome = line.partition('\t')
                if outcome:
                    if into.get(ident) != 'fail':
                        into[ident] = outcome



def run_serial(args, env, name, outcomes=None):
    inst = inst_path(args, 1)
    extra = []
    lopts, ofile = list_options(
        args, os.path.join(args.build_dir, 'logs', 'serial-%s' % name))
    if ofile and not os.path.isdir(os.path.dirname(ofile)):
        os.makedirs(os.path.dirname(ofile))
    if name == 'legacy':
        cwd = inst
        # The legacy tests count the files of the queues and expect them
        # empty, but the install keeps what the tests of an earlier run
        # (the e2e and unit tests reset var/ before each test, not after)
        # left in var/: start from the var/ of the build.
        mmenv.reset_var(inst)
        # The legacy tests do a bare `import paths`, which lives in bin/.
        env = dict(env)
        env['PYTHONPATH'] = os.pathsep.join(
            [os.path.join(inst, 'bin'), env['PYTHONPATH']])
        if lopts or args.no_list:
            # Through the runner, which gives the legacy tests ids and
            # tracebacks for a module that does not import.
            cmd = runner_cmd(args, name, *lopts)
        else:
            cmd = [args.python, os.path.join(TESTS, 'testall.py')]
    else:
        if name in PARALLEL_SUITES:
            tfile = os.path.join(args.build_dir, 'logs',
                                 'timings-%s.txt' % name)
            if not os.path.isdir(os.path.dirname(tfile)):
                os.makedirs(os.path.dirname(tfile))
            extra = ['--timings-out', tfile]
        cmd = runner_cmd(args, name, *(extra + lopts))
        cwd = TESTS if name == 'selftest' else inst
    print('==> suite %s' % name)
    sys.stdout.flush()
    proc = start_runner(args, cmd, cwd=cwd, env=env)
    rc, killed = wait_or_kill(proc, deadline_of(args))
    ok = rc == 0
    if killed:
        print('suite %s: runner killed after %d seconds' % (
            name, args.runner_timeout))
    if ofile and (killed or not os.path.isfile(ofile)):
        args.crashed.append('suite %s' % name)
        ok = False
    read_outcomes(ofile, outcomes if outcomes is not None else {})
    if extra:
        update_timings(args.build_dir, [extra[1]])
    return ok



def has_mypy(args):
    return subprocess.call([args.python, '-c', 'import mypy'],
                           stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL) == 0



def run_typecheck(args):
    """mypy over the install, which has the generated Mailman/Defaults.py.

    Its files are copies of the tree's, at the same relative paths.  The
    paths.py of bin, cron and scripts are left out: three modules of one
    name, generated, and imported for their side effect only.
    """
    inst = inst_path(args, 1)
    files = [p for p in py3syntax.sources(inst)
             if os.path.basename(p) != 'paths.py']
    print('==> suite typecheck')
    sys.stdout.flush()
    return subprocess.call(
        [args.python, '-m', 'mypy', '--config-file',
         os.path.join(SRC, 'mypy.ini'), '--cache-dir',
         os.path.join(args.build_dir, 'mypy-cache')] + files, cwd=inst) == 0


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



def run_parallel(args, name, outcomes=None):
    """Run one suite in args.jobs workers; return True if all passed."""
    build = args.build_dir
    logdir = os.path.join(build, 'logs')
    if not os.path.isdir(logdir):
        os.makedirs(logdir)
    env1 = make_env(args, 1)
    # The listing must count what the workers will run: with --skip-listed
    # that is what the list leaves, so it needs the list as they do.
    lopts = ['--failing-list', FAILING] if use_list(args) else []
    listing = start_runner(
        args, runner_cmd(args, name, '--list-classes', *lopts),
        cwd=inst_path(args, 1), env=env1, stdout=subprocess.PIPE,
        stderr=subprocess.PIPE)
    try:
        out, err = listing.communicate(
            timeout=args.runner_timeout if use_list(args) else None)
    except subprocess.TimeoutExpired:
        os.killpg(listing.pid, signal.SIGKILL)
        out, err = listing.communicate()
        err += ('\nlisting killed after %d seconds' %
                args.runner_timeout).encode()
    forget(listing)
    print('==> suite %s (%d workers)' % (name, args.jobs))
    if listing.returncode != 0:
        print(err.decode('utf-8', 'replace'))
        args.crashed.append('suite %s (listing)' % name)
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
        lopts, _ = list_options(args, base)
        cmd = runner_cmd(args, name, '--classes-file', base + '.classes',
                         '--timings-out', base + '.timings', *lopts)
        procs.append((idx, classes, base, log, start_runner(
            args, cmd, cwd=inst_path(args, idx), env=make_env(args, idx),
            stdout=log, stderr=subprocess.STDOUT)))
    deadline = deadline_of(args)
    waited = [wait_or_kill(p[4], deadline) for p in procs]
    for p in procs:
        p[3].close()
    rcs = [w[0] for w in waited]
    for p, (rc, killed) in zip(procs, waited):
        if killed:
            print('suite %s worker %d: killed after %d seconds' % (
                name, p[0], args.runner_timeout))
        if killed or (use_list(args) and
                      not os.path.isfile(p[2] + '.outcomes')):
            args.crashed.append('suite %s worker %d' % (name, p[0]))
    wall = time.time() - start
    update_timings(build, [p[2] + '.timings' for p in procs])
    for p in procs:
        read_outcomes(p[2] + '.outcomes',
                      outcomes if outcomes is not None else {})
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


REQUIRED_MODULES = ('json', 'dns.resolver')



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
           '--coverage-dir', covdir, '--src', SRC,
           '--lcov', os.path.join(args.build_dir, 'coverage.lcov')]
    for i in range(1, args.jobs + 1):
        cmd += ['--prefix', inst_path(args, i)]
    out = subprocess.check_output(cmd, env=env)
    report = os.path.join(args.build_dir, 'coverage-report.txt')
    with open(report, 'wb') as fp:
        fp.write(out)
    print(out.decode('utf-8', 'replace'), end='')
    print('(saved to %s)' % report)


MAX_IDS = 30



def report_changes(what, ids):
    """Print how many entries of the failing list were added or removed,
    and the first MAX_IDS of them."""
    print('%s: %d' % (what, len(ids)))
    for ident in sorted(ids)[:MAX_IDS]:
        print('  ' + ident)
    if len(ids) > MAX_IDS:
        print('  ... and %d more' % (len(ids) - MAX_IDS))



def finish_list(args, outcomes, ok):
    """Check the merged outcomes against the failing list, or rewrite it."""
    outcomes = dict(outcomes)
    listed = set(args.failing)
    if args.build_outcomes:
        outcomes.update(args.build_outcomes)
    else:
        # No build step ran, so nothing can be said of the listed ones.
        listed = set(i for i in listed if not i.startswith('build:'))
    if args.update_failing:
        if args.crashed:
            print('not rewriting %s: %s crashed or was killed' % (
                FAILING, ', '.join(args.crashed)))
            return 1
        # Selftests are fixed, never listed.
        broken = list(args.broken) + sorted(
            i for i, o in outcomes.items()
            if o == 'fail' and i.startswith('selftest.'))
        if broken:
            print('not rewriting %s: these failed, and the selftest and '
                  'py3syntax suites must pass:' % FAILING)
            for ident in broken[:MAX_IDS]:
                print('  ' + ident)
            if len(broken) > MAX_IDS:
                print('  ... and %d more' % (len(broken) - MAX_IDS))
            return 1
        entries = set(i for i, o in outcomes.items() if o == 'fail')
        if not args.build_outcomes:
            entries |= set(i for i in args.failing
                           if i.startswith('build:'))
        write_list(FAILING, entries, FAILING_HEADER)
        print('wrote %d entries to %s' % (len(entries), FAILING))
        report_changes('added', entries - set(args.failing))
        report_changes('removed', set(args.failing) - entries)
        if entries - set(args.failing):
            print('WARNING: %d entries were added: tests that passed or '
                  'did not exist before now fail.  A commit may only '
                  'remove lines from %s (see "Failing list" in '
                  'tests/README); find out why before committing it.' % (
                      len(entries - set(args.failing)), FAILING))
        return 0
    complete = (not args.substr and args.suite == 'all' and
                not args.skip_listed)
    messages = check(listed, outcomes, complete)
    if messages:
        print('\n' + '#' * 70)
        print('the failing list (%s) does not match this run:' % FAILING)
        for m in messages:
            print('  ' + m)
    return 0 if ok and not messages else 1



def main(argv=None):
    args = parse_args(argv if argv is not None else sys.argv[1:])
    args.lock = None
    try:
        return guarded(lambda: run_all(args))
    finally:
        # Released only now that guarded() has killed what run.py started,
        # not when the frame of run_all goes.
        if args.lock is not None:
            args.lock.close()



def run_all(args):
    args.failing = read_list(FAILING)
    args.build_outcomes = {}
    args.crashed = []
    args.broken = []
    args.build_lock = threading.Lock()
    env = make_env(args)
    if args.suite == 'all':
        # Only `all` skips suites whose directory does not exist yet.
        names = [n for n in SUITES if n == 'py3syntax' or os.path.exists(
            os.path.join(TESTS, 'testall.py' if n == 'legacy' else n))]
        if has_mypy(args):
            names.append('typecheck')
        else:
            print('skipping suite typecheck: %s cannot import mypy' %
                  args.python)
    else:
        names = [args.suite]
    needs_build = any(n not in ('py3syntax', 'selftest') for n in names)
    if needs_build:
        error = check_python(args)
        if error:
            print(error)
            return 1
        # Kept in args, not in a local, which a signal would let go of
        # before guarded() has stopped the processes; main() releases it.
        args.lock = lock_build_dir(args.build_dir)
        if args.lock is None:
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
    outcomes = {}
    for n in names:
        if n == 'py3syntax':
            print('==> suite %s' % n)
            sys.stdout.flush()
            if py3syntax.main([]) != 0:
                args.broken.append('suite py3syntax')
                ok = False
        elif n == 'typecheck':
            if not run_typecheck(args):
                args.broken.append('suite typecheck')
                ok = False
        elif args.jobs > 1 and n in PARALLEL_SUITES:
            ok = run_parallel(args, n, outcomes) and ok
        else:
            ok = run_serial(args, env, n, outcomes) and ok
    if covdir:
        write_coverage_report(args, env, covdir)
    if use_list(args):
        return finish_list(args, outcomes, ok)
    return 0 if ok else 1


if __name__ == '__main__':
    sys.exit(main())
