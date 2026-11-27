# -*- coding: utf-8 -*-
"""Tests of tests/tools/py3syntax.py, the Python 3 syntax check, and of
the source list that tests/tools/py2astdiff.py shares with it.  The
check is Python 3 only."""
from __future__ import print_function

import io
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

from mmtest.compat import PY2

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.dirname(os.path.dirname(HERE))
TOOLS = os.path.join(SRC, 'tests', 'tools')

py3syntax = None
if not PY2:
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        'py3syntax', os.path.join(TOOLS, 'py3syntax.py'))
    py3syntax = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(py3syntax)



def write(root, rel, text):
    path = os.path.join(root, *rel.split('/'))
    if not os.path.isdir(os.path.dirname(path)):
        os.makedirs(os.path.dirname(path))
    with io.open(path, 'w', encoding='utf-8') as f:
        f.write(text)



@unittest.skipIf(PY2, 'py3syntax.py is Python 3 only')
class Py3SyntaxTest(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix='py3syntax-test-')
        self.addCleanup(shutil.rmtree, self.root)
        write(self.root, 'Mailman/a.py', u"x = 1\nprint 'hi'\n")
        write(self.root, 'Mailman/ok.py', u"x = 1\n")
        write(self.root, 'Mailman/b.py.in', u"#! @PYTHON@\nx = '@VAR@'\n")
        write(self.root, 'bin/tool', u"#! @PYTHON@\nx = 1\n")
        write(self.root, 'scripts/post', u"# -*- python -*-\nx = 1\n")
        write(self.root, 'bin/Makefile.in', u"all:\n\ttrue\n")
        write(self.root, 'cron/crontab.in', u"0 0 * * * x\n")

    def test_sources_finds_the_three_kinds(self):
        self.assertEqual(
            py3syntax.sources(self.root),
            ['Mailman/a.py', 'Mailman/b.py.in', 'Mailman/ok.py',
             'bin/tool', 'scripts/post'])

    def test_unparsed_reports_line_and_message(self):
        self.assertEqual(list(py3syntax.unparsed(self.root)),
                         ['Mailman/a.py'])
        self.assertTrue(
            py3syntax.unparsed(self.root)['Mailman/a.py']
            .startswith('line 2: '))

    def test_check_ok_when_list_matches(self):
        self.assertEqual(py3syntax.check(self.root, ['Mailman/a.py']), [])

    def test_check_flags_unlisted_failure(self):
        self.assertIn('Mailman/a.py', py3syntax.check(self.root, [])[0])

    def test_check_flags_listed_file_that_parses(self):
        self.assertIn('Mailman/ok.py', py3syntax.check(
            self.root, ['Mailman/a.py', 'Mailman/ok.py'])[0])

    def test_check_flags_listed_file_that_is_gone(self):
        self.assertIn('Mailman/gone.py', py3syntax.check(
            self.root, ['Mailman/a.py', 'Mailman/gone.py'])[0])

    def test_invalid_escape_sequence_is_reported(self):
        write(self.root, 'Mailman/w.py', u"x = '\\s'\n")
        self.assertIn('invalid escape sequence',
                      py3syntax.unparsed(self.root)['Mailman/w.py'])

    def test_valid_escapes_are_not_reported(self):
        write(self.root, 'Mailman/w.py',
              u"x = r'\\s' + '\\\\s' + '\\n' + b'\\xA0'\n")
        self.assertNotIn('Mailman/w.py', py3syntax.unparsed(self.root))

    def test_update_keeps_comment_above_listed_entry(self):
        old = (py3syntax.HEADER + '# kept\n# for a reason\n'
               'Mailman/a.py\n# dropped with its entry\n'
               'Mailman/ok.py\n\n# detached\nbin/tool\n')
        new = py3syntax.render_list(
            old, {'Mailman/a.py': 'x', 'bin/tool': 'y', 'new': 'z'})
        self.assertEqual(
            new, py3syntax.HEADER + '# kept\n# for a reason\n'
            'Mailman/a.py\n# detached\nbin/tool\nnew\n')
        self.assertEqual(
            py3syntax.render_list(new, {'Mailman/a.py': 'x'}),
            py3syntax.HEADER + '# kept\n# for a reason\nMailman/a.py\n')

    def reported(self, text):
        write(self.root, 'Mailman/n.py', text)
        return py3syntax.unparsed(self.root).get('Mailman/n.py')

    def test_python2_except_with_tuple_target_is_reported(self):
        self.assertIsNotNone(self.reported(
            u"try:\n    pass\nexcept IOError, (code, msg):\n"
            u"    pass\n"))

    def test_except_with_tuple_of_classes_is_not_reported(self):
        self.assertIsNone(self.reported(
            u"try:\n    pass\nexcept (A, B):\n    pass\n"))

    def test_print_chevron_statements_are_reported(self):
        for text in (u"print >>fp, 'x'\n", u"print >>fp, 'x', 'y'\n",
                     u"print >>fp\n"):
            self.assertEqual(self.reported(text),
                             'line 1: print statement', text)

    def test_bare_print_statement_is_reported(self):
        self.assertEqual(self.reported(u"x = 1\nprint\n"),
                         'line 2: print statement')

    def test_print_calls_and_names_are_not_reported(self):
        self.assertIsNone(self.reported(u"print('x', file=fp)\n"))
        self.assertIsNone(self.reported(u"x = print\n"))

    def test_update_creates_a_missing_list_file(self):
        os.makedirs(os.path.join(self.root, 'tests', 'tools'))
        shutil.copy(os.path.join(TOOLS, 'py3syntax.py'),
                    os.path.join(self.root, 'tests', 'tools'))
        env = dict(os.environ, PYTHONDONTWRITEBYTECODE='1')
        proc = subprocess.run(
            [sys.executable,
             os.path.join(self.root, 'tests', 'tools', 'py3syntax.py'),
             '--update'], stdout=subprocess.PIPE, env=env)
        listed = os.path.join(self.root, 'tests', 'PY3-UNPARSED')
        self.assertTrue(os.path.exists(listed), proc.stdout)
        with open(listed) as fp:
            self.assertIn('Mailman/a.py\n', fp.read())

    def test_real_tree_matches_checked_in_list(self):
        self.assertEqual(
            py3syntax.check(SRC, py3syntax.read_list(SRC)), [])

    def test_py2astdiff_sees_the_same_sources(self):
        python2 = shutil.which('python2')
        if not python2:
            self.skipTest('no python2')
        out = subprocess.check_output(
            [python2, os.path.join(TOOLS, 'py2astdiff.py'),
             '--list-sources'], cwd=SRC)
        self.assertEqual(out.decode('utf-8').splitlines(),
                         py3syntax.sources(SRC))



@unittest.skipIf(PY2, 'py2astdiff.py is run by test_py3syntax under '
                 'Python 3 only')
class Py2AstDiffTest(unittest.TestCase):
    """Run py2astdiff.py with Python 2 on a throw-away git repository."""

    A = (u"import os\n"
         u"def f(x):\n"
         u"    if x <> 1:\n"
         u"        return 'one'\n"
         u"    return x\n")

    def setUp(self):
        self.python2 = shutil.which('python2')
        if not self.python2 or not shutil.which('git'):
            self.skipTest('no python2 or no git')
        self.root = tempfile.mkdtemp(prefix='py2astdiff-test-')
        self.addCleanup(shutil.rmtree, self.root)
        write(self.root, 'Mailman/a.py', self.A)
        write(self.root, 'Mailman/b.py', u"y = 2\n")
        write(self.root, 'bin/tool', u"#! @PYTHON@\nz = 3\n")
        self.git('init', '-q')
        self.git('add', '.')
        self.git('-c', 'user.name=t', '-c', 'user.email=t@example.com',
                 'commit', '-q', '-m', 'x')

    def git(self, *args):
        subprocess.check_call(('git',) + args, cwd=self.root)

    def run_tool(self, *args):
        proc = subprocess.run(
            [self.python2, os.path.join(TOOLS, 'py2astdiff.py'),
             '--root', self.root] + list(args),
            stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        return proc.returncode, proc.stdout.decode().split(), \
            proc.stderr.decode()

    def both(self):
        rc1, out1, _ = self.run_tool('HEAD')
        rc2, out2, _ = self.run_tool('HEAD', '--strings')
        self.assertEqual((rc1, rc2), (0, 0))
        return out1, out2

    def test_unchanged_tree_prints_nothing(self):
        self.assertEqual(self.both(), ([], []))

    def test_ne_operator_spelling_is_not_a_difference(self):
        write(self.root, 'Mailman/a.py', self.A.replace(u'<>', u'!='))
        self.assertEqual(self.both(), ([], []))

    def test_changed_string_is_printed_in_both_modes(self):
        write(self.root, 'Mailman/a.py', self.A.replace(u"'one'", u"'uno'"))
        self.assertEqual(self.both(), (['Mailman/a.py'], ['Mailman/a.py']))

    def test_changed_code_is_printed_without_strings_only(self):
        write(self.root, 'Mailman/a.py', self.A.replace(u'x <> 1', u'x < 1'))
        self.assertEqual(self.both(), (['Mailman/a.py'], []))

    def test_unicode_prefix_on_a_string_is_a_difference(self):
        write(self.root, 'Mailman/a.py', self.A.replace(u"'one'", u"u'one'"))
        self.assertEqual(self.both(), (['Mailman/a.py'], ['Mailman/a.py']))

    def test_deleted_source_is_printed(self):
        os.remove(os.path.join(self.root, 'Mailman', 'b.py'))
        self.assertEqual(self.both(), (['Mailman/b.py'], ['Mailman/b.py']))

    def test_source_that_stops_matching_is_printed(self):
        write(self.root, 'bin/tool', u"#! /bin/sh\nz = 3\n")
        self.assertEqual(self.both(), (['bin/tool'], ['bin/tool']))

    def test_new_source_is_printed(self):
        write(self.root, 'cron/new', u"#! /usr/bin/python\nq = 1\n")
        self.assertEqual(self.both(), (['cron/new'], ['cron/new']))

    def test_bad_revision_is_an_error(self):
        rc, out, err = self.run_tool('no-such-revision-xyz')
        self.assertEqual(rc, 2)
        self.assertEqual(out, [])
        self.assertIn('no-such-revision-xyz', err)
