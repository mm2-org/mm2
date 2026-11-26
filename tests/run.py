#!/usr/bin/env python3
"""Build the working tree into a scratch prefix and run the test suites.

Usage: python3 tests/run.py [--suite selftest|legacy|e2e|unit|all] ...
"""
from __future__ import print_function

import argparse
import os
import shutil
import subprocess
import sys

TESTS = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.dirname(TESTS)
SUITES = ['selftest', 'legacy', 'e2e', 'unit']



class StepFailed(Exception):
    pass



def parse_args(argv):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--python', default='/usr/bin/python2',
                    help='the Python that Mailman is built for and run '
                    'with; default %(default)s')
    ap.add_argument('--build-dir',
                    help='where to build and install Mailman; default '
                    '$TMPDIR/mailman-tests/<basename of --python>')
    ap.add_argument('--no-build', action='store_true',
                    help='reuse the install of an earlier run (only the '
                    'test mm_cfg.py and the site hooks are refreshed)')
    ap.add_argument('--suite', default='all',
                    choices=SUITES + ['all'],
                    help="the suite to run; 'all' (the default) runs "
                    "those that exist")
    ap.add_argument('-k', dest='substr', metavar='SUBSTR',
                    help='run only the tests whose id (module.Class.test) '
                    'contains SUBSTR (not for the legacy suite)')
    ap.add_argument('--record', action='store_true',
                    help='write the golden files instead of comparing '
                    'with them')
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



def make_env(args):
    build = args.build_dir
    pypath = [os.path.join(build, 'site'), TESTS]
    env = dict(os.environ)
    env['MMTEST_PREFIX'] = os.path.join(build, 'inst')
    env['PYTHONDONTWRITEBYTECODE'] = '1'
    env['MMTEST_SRC'] = SRC
    env['MMTEST_PYTHON'] = args.python
    env['PYTHONPATH'] = os.pathsep.join(pypath)
    if args.record:
        env['MMTEST_RECORD'] = '1'
    return env



def step(build, name, cmd, env, cwd):
    """Run one build step, logging to $BUILD/logs/<name>.log."""
    logdir = os.path.join(build, 'logs')
    if not os.path.isdir(logdir):
        os.makedirs(logdir)
    log = os.path.join(logdir, name + '.log')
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



def install_site(build):
    """Copy the sitecustomize hooks; cheap, so also done with --no-build."""
    site = os.path.join(build, 'site')
    if not os.path.isdir(site):
        os.makedirs(site)
    shutil.copy(os.path.join(TESTS, 'mmtest', 'site', 'sitecustomize.py'),
                site)
    cfg = os.path.join(build, 'inst', 'Mailman', 'mm_cfg.py')
    if os.path.isdir(os.path.dirname(cfg)):
        shutil.copy(os.path.join(TESTS, 'mmtest', 'cfg', 'mm_cfg.py'), cfg)



def build_tree(args, env):
    build = args.build_dir
    inst = os.path.join(build, 'inst')
    if args.no_build and os.path.isdir(inst):
        install_site(build)
        return
    if os.path.isdir(inst):
        shutil.rmtree(inst)
    site = os.path.join(build, 'site')
    if os.path.isdir(site):
        shutil.rmtree(site)
    src = copy_tree(build)
    user = subprocess.check_output(['id', '-un']).decode().strip()
    group = subprocess.check_output(['id', '-gn']).decode().strip()
    # Temporary files of the build steps go to $BUILD/tmp, made afresh for
    # every build and removed once it has succeeded.
    tmp = os.path.join(build, 'tmp')
    if os.path.isdir(tmp):
        shutil.rmtree(tmp)
    os.makedirs(tmp)
    benv = dict(env, TMPDIR=tmp)
    step(build, 'autoreconf', ['autoreconf', '-fi'], benv, src)
    step(build, 'configure', [
        './configure',
        '--prefix=' + inst,
        '--with-var-prefix=' + os.path.join(inst, 'var'),
        '--with-python=' + args.python,
        '--with-username=' + user,
        '--with-groupname=' + group,
        '--with-mailhost=localhost.localdomain',
        '--with-urlhost=localhost.localdomain',
        '--without-permcheck'], benv, src)
    step(build, 'make', ['make'], benv, src)
    step(build, 'install', ['make', 'install'], benv, src)
    # As the installation instructions say: make install leaves the
    # directories without the set-group-id bit that check_perms wants.
    step(build, 'check_perms',
         [args.python, os.path.join(inst, 'bin', 'check_perms'), '-f'],
         benv, inst)
    shutil.copy(os.path.join(TESTS, 'mmtest', 'cfg', 'mm_cfg.py'),
                os.path.join(inst, 'Mailman', 'mm_cfg.py'))
    install_site(build)
    step(build, 'mmsitepass',
         [args.python, os.path.join(inst, 'bin', 'mmsitepass'), 'sitepw'],
         benv, inst)
    step(build, 'newlist',
         [args.python, os.path.join(inst, 'bin', 'newlist'), '-q', 'mailman',
          'site-owner@localhost.localdomain', 'sitepw'], benv, inst)
    shutil.rmtree(tmp)
    pristine = os.path.join(inst, 'var.pristine')
    shutil.copytree(os.path.join(inst, 'var'), pristine, symlinks=True)



def run_suite(args, env, name):
    inst = os.path.join(args.build_dir, 'inst')
    if name == 'legacy':
        cmd = [args.python, os.path.join(TESTS, 'testall.py')]
        cwd = inst
        # The legacy tests do a bare `import paths`, which lives in bin/.
        env = dict(env)
        env['PYTHONPATH'] = os.pathsep.join(
            [os.path.join(inst, 'bin'), env['PYTHONPATH']])
    else:
        cmd = [args.python, '-m', 'mmtest.runner', '--suite', name]
        if args.substr:
            cmd += ['-k', args.substr]
        if args.verbose:
            cmd.append('-v')
        cwd = TESTS if name == 'selftest' else inst
    print('==> suite %s' % name)
    sys.stdout.flush()
    return subprocess.call(cmd, cwd=cwd, env=env) == 0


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



def main(argv=None):
    args = parse_args(argv if argv is not None else sys.argv[1:])
    env = make_env(args)
    if args.suite == 'all':
        # Only `all` skips suites whose directory does not exist yet.
        names = [n for n in SUITES if os.path.exists(
            os.path.join(TESTS, 'testall.py' if n == 'legacy' else n))]
    else:
        names = [args.suite]
    if any(n != 'selftest' for n in names):
        error = check_python(args)
        if error:
            print(error)
            return 1
    try:
        if any(n != 'selftest' for n in names):
            build_tree(args, env)
    except StepFailed as e:
        print(e)
        return 1
    ok = True
    for n in names:
        ok = run_suite(args, env, n) and ok
    return 0 if ok else 1


if __name__ == '__main__':
    sys.exit(main())
