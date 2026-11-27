import contextlib
import io
import os
import shutil
import subprocess
import sys
import signal
import tempfile
import textwrap
import threading
import time
import unittest

from mmtest import runner
from mmtest.failing import check, read_list, write_list

CASES = '''
import time
import unittest


class PassTest(unittest.TestCase):
    def test_ok(self):
        pass


class FailTest(unittest.TestCase):
    def test_fails(self):
        self.fail('on purpose')

    def test_errors(self):
        raise RuntimeError('on purpose')


class SleepTest(unittest.TestCase):
    def test_sleeps(self):
        # The timeout must not be swallowed by a broad except.
        try:
            time.sleep(30)
        except Exception:
            time.sleep(30)


class SetupTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        raise RuntimeError('on purpose')

    def test_never_runs(self):
        pass
'''
PREFIX = 'fakesuite.test_cases.'
OK = PREFIX + 'PassTest.test_ok'
FAILS = PREFIX + 'FailTest.test_fails'
ERRORS = PREFIX + 'FailTest.test_errors'
SLEEPS = PREFIX + 'SleepTest.test_sleeps'
SETUP = 'setUpClass (%sSetupTest)' % PREFIX
BROKEN = 'fakesuite.test_broken'
SUBTESTS = '''
import unittest


class SubTest(unittest.TestCase):
    def test_subs(self):
        for i in range(2):
            with self.subTest(i=i):
                self.assertEqual(i, 0)
'''
XFAIL = '''
import unittest


class XfailTest(unittest.TestCase):
    @unittest.expectedFailure
    def test_known_bug(self):
        self.fail('on purpose')

    def test_ok(self):
        pass
'''
XFAILS = 'xfsuite.test_xf.XfailTest.test_known_bug'
SUBTEST = 'subsuite.test_sub.SubTest.test_subs'
HAS_SUBTEST = hasattr(unittest.TestCase, 'subTest')
DRIVER = ('import sys; import mmtest.runner as r; '
          'r.TESTS_DIR = sys.argv[1]; sys.exit(r.main(sys.argv[2:]))')



class ListFileTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir)
        self.path = os.path.join(self.dir, 'list')

    def test_round_trip_is_sorted(self):
        write_list(self.path, ['b.test', 'a.test', 'build:newlist'],
                   'first line\n\nthird')
        with open(self.path) as fp:
            lines = fp.read().splitlines()
        self.assertEqual(lines, ['# first line', '#', '# third',
                                 'a.test', 'b.test', 'build:newlist'])
        self.assertEqual(read_list(self.path),
                         set(['a.test', 'b.test', 'build:newlist']))

    def test_comments_and_blank_lines_are_ignored(self):
        with open(self.path, 'w') as fp:
            fp.write('# comment\n\n  \na.test\n  # indented comment\n'
                     'b.test  \n')
        self.assertEqual(read_list(self.path), set(['a.test', 'b.test']))

    def test_missing_file_is_empty(self):
        self.assertEqual(read_list(self.path), set())



class CheckTest(unittest.TestCase):
    def test_nothing_wrong(self):
        self.assertEqual(
            check(set(['a']), {'a': 'fail', 'b': 'pass', 'c': 'skip'}, True),
            [])

    def test_unlisted_failure(self):
        msgs = check(set(), {'a': 'fail', 'b': 'pass'}, False)
        self.assertEqual(len(msgs), 1)
        self.assertIn('a', msgs[0])
        self.assertIn('failed', msgs[0])

    def test_listed_pass(self):
        msgs = check(set(['a']), {'a': 'pass'}, False)
        self.assertEqual(len(msgs), 1)
        self.assertIn('a', msgs[0])
        self.assertIn('passed', msgs[0])

    def test_listed_not_run_only_when_complete(self):
        self.assertEqual(check(set(['a']), {}, False), [])
        msgs = check(set(['a']), {}, True)
        self.assertEqual(len(msgs), 1)
        self.assertIn('not run', msgs[0])

    def test_xfail_is_treated_like_a_pass(self):
        self.assertEqual(check(set(), {'a': 'xfail'}, True), [])
        msgs = check(set(['a']), {'a': 'xfail'}, False)
        self.assertEqual(len(msgs), 1)
        self.assertIn('passed', msgs[0])

    def test_listed_skip_is_fine(self):
        self.assertEqual(check(set(['a']), {'a': 'skip'}, True), [])



class RunnerTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.mkdtemp()
        for dirname, files in (
                ('fakesuite', (('__init__.py', ''),
                               ('test_cases.py', textwrap.dedent(CASES)),
                               ('test_broken.py', 'def (:\n'))),
                ('subsuite', (('__init__.py', ''),
                              ('test_sub.py', textwrap.dedent(SUBTESTS)))),
                ('xfsuite', (('__init__.py', ''),
                             ('test_xf.py', textwrap.dedent(XFAIL))))):
            suite = os.path.join(cls.dir, dirname)
            os.mkdir(suite)
            for name, text in files:
                with open(os.path.join(suite, name), 'w') as fp:
                    fp.write(text)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.dir)

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp)
        self.list = os.path.join(self.tmp, 'list')
        self.outcomes = os.path.join(self.tmp, 'outcomes')

    def run_runner(self, listed, *extra, **kw):
        """Run the fake suite; return (status, output, outcomes)."""
        suite = kw.get('suite', 'fakesuite')
        write_list(self.list, listed, 'test')
        env = dict(os.environ)
        env['PYTHONPATH'] = runner.TESTS_DIR
        env['PYTHONDONTWRITEBYTECODE'] = '1'
        proc = subprocess.Popen(
            [sys.executable, '-c', DRIVER, self.dir, '--suite', suite,
             '--failing-list', self.list, '--outcomes-out', self.outcomes]
            + list(extra), cwd=self.tmp, env=env,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        out = proc.communicate()[0].decode('utf-8', 'replace')
        outcomes = {}
        with open(self.outcomes) as fp:
            for line in fp:
                ident, _, outcome = line.rstrip('\n').partition('\t')
                outcomes[ident] = outcome
        return proc.returncode, out, outcomes

    def failing_ids(self):
        # The id of the module that does not import differs between
        # Python 2.7 and 3, so take it from a run.
        rc, out, outcomes = self.run_runner([], '-k', 'test_broken')
        self.assertEqual(list(outcomes.values()), ['fail'])
        return [FAILS, ERRORS, SETUP, list(outcomes)[0]]

    def test_exact_list_passes(self):
        listed = self.failing_ids() + [SLEEPS]
        rc, out, outcomes = self.run_runner(listed, '--test-timeout', '1')
        self.assertEqual(rc, 0, out)
        self.assertEqual(outcomes[OK], 'pass')
        self.assertEqual(sorted(i for i in outcomes
                                if outcomes[i] == 'fail'), sorted(listed))

    def test_listed_pass_fails_the_run(self):
        listed = self.failing_ids() + [SLEEPS, OK]
        rc, out, outcomes = self.run_runner(listed, '--test-timeout', '1')
        self.assertEqual(rc, 1)
        self.assertIn(OK, out)

    def test_unlisted_failure_fails_the_run(self):
        listed = [i for i in self.failing_ids() if i != ERRORS] + [SLEEPS]
        rc, out, outcomes = self.run_runner(listed, '--test-timeout', '1')
        self.assertEqual(rc, 1)
        self.assertEqual(outcomes[ERRORS], 'fail')

    def test_timeout_ends_the_test_as_an_error(self):
        rc, out, outcomes = self.run_runner([], '-k', 'test_sleeps',
                                            '--test-timeout', '1')
        self.assertEqual(rc, 1)
        self.assertEqual(outcomes, {SLEEPS: 'fail'})
        self.assertIn('timed out', out)

    def test_outcomes_hold_one_line_per_test(self):
        rc, out, outcomes = self.run_runner([], '--test-timeout', '1')
        self.assertEqual(rc, 1)
        with open(self.outcomes) as fp:
            lines = fp.read().splitlines()
        self.assertEqual(len(lines), 6)
        self.assertEqual(len(set(l.split('\t')[0] for l in lines)), 6)
        self.assertEqual(sorted(outcomes.values()),
                         ['fail'] * 5 + ['pass'])

    def test_skip_listed_does_not_run_listed_tests(self):
        # A failing setUpClass cannot be skipped, so it stays listed.
        rc, out, outcomes = self.run_runner(
            [FAILS, ERRORS, SLEEPS, SETUP], '--skip-listed',
            '-k', 'test_cases.')
        self.assertEqual(rc, 0, out)
        self.assertNotIn(FAILS, outcomes)
        self.assertNotIn(SLEEPS, outcomes)
        self.assertEqual(outcomes[OK], 'pass')

    def test_list_classes_counts_only_what_skip_listed_will_run(self):
        # A class whose tests are all listed must not be reported at
        # all; SetupTest stays, because its setUpClass cannot be skipped.
        listed = self.failing_ids() + [SLEEPS]
        write_list(self.list, listed, 'test')
        env = dict(os.environ)
        env['PYTHONPATH'] = runner.TESTS_DIR
        env['PYTHONDONTWRITEBYTECODE'] = '1'

        def classes(*extra):
            out = subprocess.check_output(
                [sys.executable, '-c', DRIVER, self.dir, '--suite',
                 'fakesuite', '--list-classes'] + list(extra),
                cwd=self.tmp, env=env)
            return out.decode().splitlines()

        everything = classes()
        self.assertIn('fakesuite.test_cases.FailTest 2', everything)
        self.assertEqual(
            classes('--skip-listed', '--failing-list', self.list),
            ['fakesuite.test_cases.PassTest 1',
             'fakesuite.test_cases.SetupTest 1'])

    def test_expected_failure_of_the_test_itself_is_xfail(self):
        rc, out, outcomes = self.run_runner([], suite='xfsuite')
        self.assertEqual(rc, 0, out)
        self.assertEqual(outcomes, {XFAILS: 'xfail',
                                    'xfsuite.test_xf.XfailTest.test_ok':
                                    'pass'})

    def test_listed_failure_is_fail_not_xfail(self):
        rc, out, outcomes = self.run_runner([FAILS], '-k', 'test_fails')
        self.assertEqual(rc, 0, out)
        self.assertEqual(outcomes, {FAILS: 'fail'})

    @unittest.skipUnless(HAS_SUBTEST, 'unittest has no subTest before 3.4')
    def test_failing_subtest_fails_the_run(self):
        rc, out, outcomes = self.run_runner([], suite='subsuite')
        self.assertEqual(rc, 1, out)
        self.assertEqual(outcomes, {SUBTEST: 'fail'})

    @unittest.skipUnless(HAS_SUBTEST, 'unittest has no subTest before 3.4')
    def test_listed_failing_subtest_is_expected(self):
        rc, out, outcomes = self.run_runner([SUBTEST], suite='subsuite')
        self.assertEqual(rc, 0, out)
        self.assertEqual(outcomes, {SUBTEST: 'fail'})



@unittest.skipIf(sys.version_info[0] < 3, 'run.py needs Python 3')
class RunPyTest(unittest.TestCase):
    """finish_list, tolerant_step and the options of run.py."""

    def setUp(self):
        import run
        self.run = run
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp)
        self.failing = os.path.join(self.tmp, 'PY3-FAILING')
        old = run.FAILING
        run.FAILING = self.failing
        self.addCleanup(setattr, run, 'FAILING', old)

    def args(self, listed=(), **kw):
        values = dict(failing=set(listed), update_failing=False,
                      build_outcomes={}, build_lock=threading.Lock(),
                      crashed=[], broken=[], substr=None, suite='all',
                      skip_listed=False, no_build=False, no_list=False)
        values.update(kw)
        return self.run.argparse.Namespace(**values)

    def finish(self, args, outcomes):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = self.run.finish_list(args, outcomes, True)
        return rc, out.getvalue()

    def step(self, args, rc, name='newlist'):
        cmd = [sys.executable, '-c', 'raise SystemExit(%d)' % rc]
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.run.tolerant_step(args, name, self.tmp, '', cmd,
                                   dict(os.environ), self.tmp, True)

    def test_listed_step_failing_goes_on(self):
        args = self.args(['build:newlist'])
        self.step(args, 1)
        self.assertEqual(args.build_outcomes, {'build:newlist': 'fail'})
        rc, out = self.finish(args, {})
        self.assertEqual(rc, 0, out)

    def test_listed_step_succeeding_is_an_error(self):
        args = self.args(['build:newlist'])
        self.step(args, 0)
        rc, out = self.finish(args, {})
        self.assertEqual(rc, 1)
        self.assertIn('passed, but in the failing list: build:newlist', out)

    def test_listed_update_step_failing_goes_on(self):
        args = self.args(['build:update'])
        self.step(args, 1, 'update')
        self.assertEqual(args.build_outcomes, {'build:update': 'fail'})
        rc, out = self.finish(args, {})
        self.assertEqual(rc, 0, out)

    def test_listed_update_step_succeeding_is_an_error(self):
        args = self.args(['build:update'])
        self.step(args, 0, 'update')
        rc, out = self.finish(args, {})
        self.assertEqual(rc, 1)
        self.assertIn('passed, but in the failing list: build:update', out)

    def test_unlisted_update_step_failing_stops_the_build(self):
        with self.assertRaises(self.run.StepFailed):
            self.step(self.args(), 1, 'update')

    def test_update_step_log_is_named_like_the_others(self):
        self.step(self.args(), 0, 'update')
        self.assertTrue(os.path.exists(
            os.path.join(self.tmp, 'logs', 'update.log')))

    def test_python_defaults_to_python3(self):
        self.assertEqual(self.run.parse_args([]).python, '/usr/bin/python3')
        self.assertEqual(self.run.REQUIRED_MODULES, ('json', 'dns.resolver'))
        self.assertIn('update', self.run.TOLERATED_STEPS)

    def test_unlisted_step_failing_stops_the_build(self):
        args = self.args()
        with self.assertRaises(self.run.StepFailed):
            self.step(args, 1)

    def test_update_failing_tolerates_a_failing_step(self):
        args = self.args(update_failing=True)
        self.step(args, 1)
        self.assertEqual(args.build_outcomes, {'build:newlist': 'fail'})

    def test_update_failing_writes_failed_ids_and_steps(self):
        args = self.args(['gone.Test.test_gone'], update_failing=True,
                         build_outcomes={'build:newlist': 'fail',
                                         'build:mmsitepass': 'pass'})
        rc, out = self.finish(args, {'b.T.test_b': 'fail',
                                     'a.T.test_a': 'fail',
                                     'c.T.test_c': 'pass',
                                     'd.T.test_d': 'skip'})
        self.assertEqual(rc, 0)
        self.assertEqual(read_list(self.failing),
                         set(['a.T.test_a', 'b.T.test_b', 'build:newlist']))

    def test_update_failing_keeps_steps_when_no_build_ran(self):
        args = self.args(['build:newlist', 'x.T.test_x'],
                         update_failing=True)
        rc, out = self.finish(args, {'a.T.test_a': 'fail'})
        self.assertEqual(rc, 0)
        self.assertEqual(read_list(self.failing),
                         set(['a.T.test_a', 'build:newlist']))

    def test_update_failing_reports_what_it_added_and_removed(self):
        args = self.args(['kept.T.test_k', 'fixed.T.test_f', 'build:newlist'],
                         update_failing=True)
        rc, out = self.finish(args, {'kept.T.test_k': 'fail',
                                     'broke.T.test_b': 'fail'})
        self.assertEqual(rc, 0)
        self.assertIn('added: 1\n  broke.T.test_b\n', out)
        self.assertIn('removed: 1\n  fixed.T.test_f\n', out)
        self.assertNotIn('  kept.T.test_k', out)
        self.assertIn('WARNING: 1 entries were added', out)

    def test_update_failing_does_not_warn_when_it_only_removes(self):
        args = self.args(['kept.T.test_k', 'fixed.T.test_f'],
                         update_failing=True)
        rc, out = self.finish(args, {'kept.T.test_k': 'fail'})
        self.assertEqual(rc, 0)
        self.assertIn('added: 0\n', out)
        self.assertIn('removed: 1\n  fixed.T.test_f\n', out)
        self.assertNotIn('WARNING', out)

    def test_update_failing_caps_the_ids_it_prints(self):
        args = self.args(update_failing=True)
        outcomes = dict(('a.T.test_%03d' % i, 'fail') for i in range(100))
        rc, out = self.finish(args, outcomes)
        self.assertEqual(rc, 0)
        self.assertIn('added: 100\n', out)
        self.assertIn('a.T.test_000', out)
        self.assertNotIn('a.T.test_099', out)
        self.assertIn('... and 70 more', out)
        self.assertEqual(len(read_list(self.failing)), 100)

    def test_update_failing_refuses_a_failing_selftest(self):
        args = self.args(['x.T.test_x'], update_failing=True)
        rc, out = self.finish(args, {'selftest.test_a.T.test_one': 'fail',
                                     'a.T.test_a': 'fail'})
        self.assertEqual(rc, 1)
        self.assertIn('selftest.test_a.T.test_one', out)
        self.assertFalse(os.path.exists(self.failing))

    def test_update_failing_refuses_a_failing_py3syntax(self):
        args = self.args(update_failing=True, broken=['suite py3syntax'])
        rc, out = self.finish(args, {'a.T.test_a': 'fail'})
        self.assertEqual(rc, 1)
        self.assertIn('suite py3syntax', out)
        self.assertFalse(os.path.exists(self.failing))

    def test_listed_step_prints_one_line_not_the_log(self):
        args = self.args(['build:newlist'])
        cmd = [sys.executable, '-c',
               'import sys\n'
               'for i in range(50): print("log line", i)\n'
               'sys.exit(1)']
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.run.tolerant_step(args, 'newlist', self.tmp, '-3', cmd,
                                   dict(os.environ), self.tmp, True)
        lines = out.getvalue().splitlines()
        self.assertEqual(len(lines), 1, lines)
        self.assertIn('build:newlist failed as listed', lines[0])
        self.assertIn(os.path.join(self.tmp, 'logs', 'newlist-3.log'),
                      lines[0])

    def test_unlisted_step_prints_the_end_of_the_log(self):
        cmd = [sys.executable, '-c',
               'import sys\n'
               'for i in range(50): print("log line", i)\n'
               'sys.exit(1)']
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            with self.assertRaises(self.run.StepFailed):
                self.run.tolerant_step(self.args(), 'newlist', self.tmp, '',
                                       cmd, dict(os.environ), self.tmp, True)
        self.assertIn('log line 49', out.getvalue())
        self.assertNotIn('log line 9\n', out.getvalue())

    def test_no_list_is_refused_with_update_failing_and_skip_listed(self):
        for extra in ('--update-failing', '--skip-listed'):
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                with self.assertRaises(SystemExit):
                    self.run.parse_args(['--no-list', extra])
            self.assertIn('--no-list cannot be used with ' + extra,
                          err.getvalue())

    def test_no_list_passes_no_list_to_the_runner(self):
        with open(self.failing, 'w') as fp:
            fp.write('x.T.test_x\n')
        args = self.run.parse_args(['--no-list'])
        self.assertFalse(self.run.use_list(args))
        base = os.path.join(self.tmp, 'serial-unit')
        self.assertEqual(self.run.list_options(args, base), ([], None))
        seen = []

        class Stop(Exception):
            pass

        def start_runner(args, cmd, **kw):
            seen.append(cmd)
            raise Stop()

        args.failing, args.crashed = set(), []
        args.build_outcomes = {}
        old = self.run.start_runner
        self.run.start_runner = start_runner
        try:
            with self.assertRaises(Stop):
                self.run.run_parallel(args, 'unit')
        finally:
            self.run.start_runner = old
        self.assertIn('--list-classes', seen[0])
        self.assertNotIn('--failing-list', seen[0])
        # The default still uses the list.
        args = self.run.parse_args([])
        self.assertTrue(self.run.use_list(args))

    def test_no_list_still_tolerates_the_listed_build_steps(self):
        args = self.args(['build:newlist'], no_list=True)
        self.step(args, 1)
        self.assertEqual(args.build_outcomes, {'build:newlist': 'fail'})
        with self.assertRaises(self.run.StepFailed):
            self.step(args, 1, 'update')

    def test_update_failing_refuses_after_a_crash(self):
        args = self.args(update_failing=True, crashed=['suite unit worker 2'])
        rc, out = self.finish(args, {'a.T.test_a': 'fail'})
        self.assertEqual(rc, 1)
        self.assertIn('suite unit worker 2', out)
        self.assertFalse(os.path.exists(self.failing))

    def test_listed_ids_not_run_are_reported_only_in_a_full_run(self):
        rc, out = self.finish(self.args(['x.T.test_x']), {})
        self.assertEqual(rc, 1)
        self.assertIn('not run: x.T.test_x', out)
        for kw in (dict(substr='x'), dict(suite='unit'),
                   dict(skip_listed=True)):
            rc, out = self.finish(self.args(['x.T.test_x'], **kw), {})
            self.assertEqual(rc, 0, out)

    def test_listed_build_steps_are_not_checked_without_a_build(self):
        rc, out = self.finish(self.args(['build:newlist']), {})
        self.assertEqual(rc, 0, out)

    def test_update_failing_is_refused_with_other_options(self):
        for extra in (['-k', 'x'], ['--suite', 'unit'], ['--skip-listed']):
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                with self.assertRaises(SystemExit):
                    self.run.parse_args(['--update-failing'] + extra)
            self.assertIn('--update-failing cannot be used', err.getvalue())

    def test_skip_listed_reaches_the_runner(self):
        args = self.run.parse_args(['--skip-listed'])
        self.assertIn('--skip-listed', self.run.runner_cmd(args, 'unit'))
        args = self.run.parse_args([])
        self.assertNotIn('--skip-listed', self.run.runner_cmd(args, 'unit'))

    def test_parallel_listing_gets_the_list_with_skip_listed(self):
        # The listing must count what the workers will run, so it needs
        # the list as much as they do.
        with open(self.failing, 'w') as fp:
            fp.write('x.T.test_x\n')
        seen = []

        class Stop(Exception):
            pass

        def start_runner(args, cmd, **kw):
            seen.append(cmd)
            raise Stop()

        for skip in (True, False):
            del seen[:]
            args = self.run.parse_args(['--skip-listed'] if skip else [])
            args.failing, args.crashed = set(), []
            args.build_outcomes = {}
            old = self.run.start_runner
            self.run.start_runner = start_runner
            try:
                with self.assertRaises(Stop):
                    self.run.run_parallel(args, 'unit')
            finally:
                self.run.start_runner = old
            self.assertIn('--list-classes', seen[0])
            self.assertEqual('--skip-listed' in seen[0], skip)
            at = seen[0].index('--failing-list')
            self.assertEqual(seen[0][at + 1], self.failing)

    def test_stale_outcomes_file_is_removed(self):
        args = self.args()
        base = os.path.join(self.tmp, 'serial-unit')
        with open(base + '.outcomes', 'w') as fp:
            fp.write('stale.T.test_stale\tfail\n')
        with open(self.failing, 'w') as fp:
            fp.write('')
        opts, out = self.run.list_options(args, base)
        self.assertEqual(out, base + '.outcomes')
        self.assertFalse(os.path.exists(out))

    def test_runner_that_lasts_too_long_is_killed(self):
        proc = self.run.subprocess.Popen(
            [sys.executable, '-c', 'import time; time.sleep(60)'],
            start_new_session=True)
        rc, killed = self.run.wait_or_kill(proc, self.run.time.time() + 1)
        self.assertTrue(killed)
        self.assertNotEqual(rc, 0)
        proc = self.run.subprocess.Popen([sys.executable, '-c', 'pass'])
        self.assertEqual(self.run.wait_or_kill(proc, None), (0, False))


STANDIN = '''
import os
import sys
sys.path.insert(0, sys.argv[1])
import run

args = run.parse_args([])


def work():
    cmd = ['sh', '-c', 'sleep 300 & echo $! > "$0"; wait', sys.argv[2]]
    proc = run.start_runner(args, cmd)
    print('started', flush=True)
    if sys.argv[3] == 'raise':
        while not (os.path.exists(sys.argv[2]) and
                   os.path.getsize(sys.argv[2])):
            pass
        raise RuntimeError('on purpose')
    return run.wait_or_kill(proc, None)[0]


sys.exit(run.guarded(work))
'''


SIGNALS = (signal.SIGTERM, signal.SIGINT, signal.SIGHUP)



@unittest.skipIf(sys.version_info[0] < 3, 'run.py needs Python 3')
class InterruptTest(unittest.TestCase):
    """run.py takes the processes it started down with it."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp)
        self.pidfile = os.path.join(self.tmp, 'pid')
        self.script = os.path.join(self.tmp, 'standin.py')
        with open(self.script, 'w') as fp:
            fp.write(STANDIN)

    def alive(self, pid):
        try:
            with open('/proc/%d/stat' % pid) as fp:
                return fp.read().rpartition(')')[2].split()[0] != 'Z'
        except (IOError, OSError):
            return False

    def start(self, mode, ignore=None):
        def preexec():
            # Whatever this process got (nohup ignores SIGHUP), the
            # stand-in starts with the dispositions the test wants.
            for sig in SIGNALS:
                signal.signal(sig, signal.SIG_IGN if sig == ignore else
                              signal.SIG_DFL)
        proc = subprocess.Popen(
            [sys.executable, self.script, os.path.dirname(
                os.path.dirname(os.path.abspath(__file__))),
             self.pidfile, mode],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            preexec_fn=preexec)
        self.addCleanup(proc.stdout.close)
        self.addCleanup(proc.stderr.close)
        line = proc.stdout.readline()
        if line != b'started\n':
            proc.kill()
            self.fail('stand-in did not start: %s' % proc.stderr.read())
        deadline = time.time() + 10
        while time.time() < deadline:
            if os.path.exists(self.pidfile) and os.path.getsize(
                    self.pidfile):
                break
            time.sleep(0.05)
        with open(self.pidfile) as fp:
            pid = int(fp.read())

        def cleanup():
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass
            if proc.poll() is None:
                proc.kill()
                proc.wait()
        self.addCleanup(cleanup)
        return proc, pid

    def gone(self, pid):
        deadline = time.time() + 10
        while time.time() < deadline and self.alive(pid):
            time.sleep(0.05)
        return not self.alive(pid)

    def test_signals_stop_the_children_and_give_the_usual_status(self):
        for sig, status in ((signal.SIGTERM, 143), (signal.SIGINT, 130),
                            (signal.SIGHUP, 129)):
            proc, pid = self.start('wait')
            self.assertTrue(self.alive(pid))
            proc.send_signal(sig)
            self.assertEqual(proc.wait(timeout=30), status, sig)
            self.assertTrue(self.gone(pid), sig)
            os.remove(self.pidfile)

    def test_an_exception_stops_the_children_too(self):
        proc, pid = self.start('raise')
        self.assertEqual(proc.wait(timeout=30), 1)
        self.assertTrue(self.gone(pid))

    def test_an_ignored_signal_is_left_alone(self):
        # As under nohup, or for a job a non-interactive shell started in
        # the background: the signal stays ignored, and the run goes on
        # until something else (here SIGTERM) stops it.
        for sig in (signal.SIGHUP, signal.SIGINT):
            proc, pid = self.start('wait', ignore=sig)
            proc.send_signal(sig)
            proc.send_signal(signal.SIGTERM)
            self.assertEqual(proc.wait(timeout=30), 143, sig)
            self.assertTrue(self.gone(pid), sig)
            os.remove(self.pidfile)

    def test_more_signals_while_stopping_change_nothing(self):
        proc, pid = self.start('wait')
        for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
            proc.send_signal(sig)
        status = proc.wait(timeout=30)
        # The child shares the stand-in's stderr: read it only once the
        # child is gone.
        self.assertTrue(self.gone(pid))
        err = proc.stderr.read()
        self.assertIn(status, (129, 130, 143), err)
        self.assertNotIn(b'Traceback', err)

    def run_standin(self, text, *argv):
        script = os.path.join(self.tmp, 'standin2.py')
        with open(script, 'w') as fp:
            fp.write(text)
        env = dict(os.environ)
        env['PATH'] = os.pathsep.join([self.bin, env.get('PATH', '')])
        proc = subprocess.Popen(
            [sys.executable, script, os.path.dirname(
                os.path.dirname(os.path.abspath(__file__)))] + list(argv),
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env,
            preexec_fn=lambda: [signal.signal(sig, signal.SIG_DFL)
                                for sig in SIGNALS])

        def cleanup():
            if proc.poll() is None:
                proc.kill()
                proc.communicate()
        self.addCleanup(cleanup)
        return proc

    def wait_for(self, proc, paths):
        deadline = time.time() + 30
        while time.time() < deadline and proc.poll() is None:
            if all(os.path.exists(p) and os.path.getsize(p) for p in paths):
                return
            time.sleep(0.05)
        proc.kill()
        out, err = proc.communicate()
        self.fail('stand-in did not get there: %s%s' % (out, err))

    def fake_build(self):
        """A source tree and a PATH of stand-ins for autoreconf and make
        whose "make update" sleeps, as a hanging step would."""
        self.bin = os.path.join(self.tmp, 'bin')
        src = os.path.join(self.tmp, 'src')
        os.makedirs(self.bin)
        os.makedirs(src)
        scripts = {
            os.path.join(self.bin, 'autoreconf'): '#!/bin/sh\nexit 0\n',
            os.path.join(src, 'configure'): '#!/bin/sh\nexit 0\n',
            os.path.join(self.bin, 'make'): textwrap.dedent('''\
                #!/bin/sh
                case "$1" in
                doinstall)
                    mkdir -p "$MMTEST_PREFIX/bin" "$MMTEST_PREFIX/Mailman" \\
                        "$MMTEST_PREFIX/var"
                    for s in check_perms mmsitepass newlist; do
                        echo 'raise SystemExit(1)' > "$MMTEST_PREFIX/bin/$s"
                    done;;
                update)
                    echo $$ > "$MMTEST_PREFIX.updating"
                    exec sleep 300;;
                esac
                exit 0
                ''')}
        for path, text in scripts.items():
            with open(path, 'w') as fp:
                fp.write(text)
            os.chmod(path, 0o755)
        failing = os.path.join(self.tmp, 'PY3-FAILING')
        write_list(failing, ['build:update', 'build:check_perms',
                             'build:mmsitepass', 'build:newlist'], '')
        return src, failing

    def test_an_interrupted_build_is_not_finished(self):
        src, failing = self.fake_build()
        for jobs in (1, 2):
            build = os.path.join(self.tmp, 'build-%d' % jobs)
            proc = self.run_standin(BUILD_STANDIN, build, src, str(jobs),
                                    failing)
            insts = ([os.path.join(build, 'inst')] if jobs == 1 else
                     [os.path.join(build, 'inst-%d' % i)
                      for i in range(1, jobs + 1)])
            self.wait_for(proc, [i + '.updating' for i in insts])
            proc.send_signal(signal.SIGTERM)
            out, err = proc.communicate(timeout=60)
            out = out.decode()
            self.assertEqual(proc.returncode, 143, (out, err))
            self.assertNotIn('failed as listed', out)
            self.assertIn('build threads left: 0\n', out)
            self.assertIn('build outcomes: []\n', out)
            for inst in insts:
                self.assertFalse(os.path.exists(os.path.join(inst, '.built')),
                                 out)
                with open(inst + '.updating') as fp:
                    self.assertTrue(self.gone(int(fp.read())))

    def test_the_build_dir_stays_locked_until_the_children_are_gone(self):
        self.bin = self.tmp
        build = os.path.join(self.tmp, 'build')
        proc = self.run_standin(LOCK_STANDIN, build)
        self.wait_for(proc, [os.path.join(build, 'pid')])
        proc.send_signal(signal.SIGTERM)
        out, err = proc.communicate(timeout=60)
        self.assertEqual(proc.returncode, 143, (out, err))
        self.assertIn(b'kill_started: lock held\n', out)


# Runs the real build functions over the fake build of fake_build().
BUILD_STANDIN = '''
import os
import sys
import threading
sys.path.insert(0, sys.argv[1])
import run

build, src, jobs, run.FAILING = sys.argv[2:6]
run.check_python = lambda args: None
run.copy_tree = lambda build: src
args = run.parse_args(['--build-dir', build, '--python', sys.executable,
                       '--suite', 'unit', '--jobs', jobs])
rc = run.guarded(lambda: run.run_all(args))
others = [t for t in threading.enumerate() if t is not threading.main_thread()]
print('build threads left: %d' % len(others))
# Whatever a thread still does must not finish the build either.
for t in others:
    t.join(30)
print('build outcomes: %r' % sorted(args.build_outcomes.items()))
sys.exit(rc)
'''

# A build that only waits, under run.main and its lock.
LOCK_STANDIN = '''
import os
import sys
sys.path.insert(0, sys.argv[1])
import run

build = sys.argv[2]
run.check_python = lambda args: None
run.FAILING = os.path.join(build, 'no-such-list')


def build_tree(args):
    proc = run.spawn(['sleep', '300'])
    with open(os.path.join(build, 'pid'), 'w') as fp:
        fp.write('%d\\n' % proc.pid)
    proc.wait()


def kill_started(*a, **kw):
    fp = run.lock_build_dir(build)
    print('kill_started: lock %s' % ('held' if fp is None else 'free'),
          flush=True)
    if fp is not None:
        fp.close()
    return real_kill_started(*a, **kw)


real_kill_started = run.kill_started
run.build_tree = build_tree
run.kill_started = kill_started
sys.exit(run.main(['--build-dir', build, '--python', sys.executable,
                   '--suite', 'unit']))
'''
