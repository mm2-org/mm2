# -*- coding: utf-8 -*-
"""bin/check_perms and bin/transcheck: the checks the other tests of
test_bin_admin do not reach.

check_perms.  It walks the whole install (var.pristine included) and,
with -f, changes the modes it finds wrong.  The tests break one file or
directory of each kind it knows about, look at what it reports, let -f
fix it and check the modes.  var/ is a fresh copy for every test; the
files of $prefix outside var/ that a test changes (cgi-bin, mail,
var.pristine) get their modes back in a cleanup.  The install's own
complaint about var.pristine/archives/private (0771 there, see
test_bin_admin's check_perms_clean golden) is left out of the
comparisons.  check_perms runs as the user of the install, so it cannot
change a file's group: the bad-group check is reached by configuring
another MAILMAN_GROUP (MMTEST_MAILMAN_GROUP).

transcheck.  It reads templates/<lang>/, templates/en/ and
messages/<lang>/LC_MESSAGES/mailman.po relative to the current
directory, so the tests give it a made-up language in a temporary tree,
with good and bad translations of each kind.  Its output comes in
directory order: it is compared as a sorted set of blocks (a "checking"
line with the lines under it, those sorted too, as they come from a
dict).
"""
from __future__ import print_function

import grp
import os
import pwd
import stat
import unittest

from mmtest import env
from e2e.test_bin_admin import AdminBase

# What check_perms says about the install itself.
PRISTINE_PRIVATE = os.path.join(env.PREFIX, 'var.pristine', 'archives',
                                'private')



def mode(path):
    return stat.S_IMODE(os.stat(path).st_mode)



class CheckPermsTest(AdminBase):
    def setUp(self):
        super(CheckPermsTest, self).setUp()
        self.snapshot_pristine()
        self.create_list('test', owner='owner@example.com')

    def keep_mode(self, path):
        """Put the mode of ``path`` (outside var/) back after the test."""
        old = mode(path)
        self.addCleanup(os.chmod, path, old)

    def snapshot_pristine(self):
        """-f also changes var.pristine (see test_bin_admin)."""
        for dirpath, dirnames, filenames in os.walk(
                os.path.join(env.PREFIX, 'var.pristine')):
            for name in [dirpath] + [os.path.join(dirpath, n)
                                     for n in dirnames + filenames]:
                if not os.path.islink(name):
                    self.keep_mode(name)

    def check(self, *args, **kw):
        res = self.run_bin('check_perms', *args, **kw)
        self.assertEqual(res.rc, 0, res.err)
        self.assertEqual(res.err, u'')
        return res

    def complaints(self, res):
        """The lines of the report, without the one about the install
        itself, the verbose lines and the o+x warning."""
        out = []
        skip = 0
        for line in res.out.splitlines():
            if skip:
                skip -= 1
                continue
            if line.startswith(u'Warning: Private archive directory'):
                skip = 3
                continue
            if line.startswith(u'directory permissions') and \
                    line.endswith(PRISTINE_PRIVATE):
                continue
            out.append(line)
        return out

    def var(self, *parts):
        return os.path.join(env.VAR, *parts)

    def test_each_kind_of_bad_mode_reported_and_fixed(self):
        config = self.var('lists', 'test', 'config.pck')
        os.chmod(config, 0o600)
        mbox = self.var('archives', 'private', 'test.mbox', 'test.mbox')
        with open(mbox, 'w') as f:
            f.write('From nobody\n')
        os.chmod(mbox, 0o600)
        db = self.var('archives', 'private', 'test', 'database')
        os.mkdir(db)
        os.chmod(db, 0o2775)
        article = os.path.join(db, '2026-November-article')
        with open(article, 'w'):
            pass
        os.chmod(article, 0o640)
        private = self.var('archives', 'private')
        os.chmod(private, 0o2775)
        source = self.var('data', 'extra.py')
        with open(source, 'w'):
            pass
        os.chmod(source, 0o600)
        # (the runners make their queue directories as 02770)
        qdir = self.var('qfiles', 'in')
        os.mkdir(qdir)
        os.chmod(qdir, 0o2700)
        creator = self.var('data', 'creator.pw')
        with open(creator, 'w') as f:
            f.write('x\n')
        os.chmod(creator, 0o644)
        logs = self.var('logs')
        os.chmod(logs, 0o2755)
        datadir = self.var('data', 'sub')
        os.mkdir(datadir)
        os.chmod(datadir, 0o2700)
        # Not looked at: a stray file in lists/ and in archives/private/.
        with open(self.var('lists', 'README'), 'w'):
            pass
        with open(self.var('archives', 'private', 'stray.txt'), 'w'):
            pass

        res = self.check()
        self.maxDiff = None
        expected = [
            u'directory must be at least 02775: %s' % logs,
            # (a top directory under $prefix is reported twice: as a
            # top directory and as a subdirectory)
            u'directory permissions must be 02775: %s' % logs,
            u'directory permissions must be 02775: %s' % datadir,
            u'directory permissions must be 02770: %s' % qdir,
            u'source perms must be 0644: %s' % source,
            u'article db files must be 0660: %s' % article,
            u'%s must not be other-readable' % private,
            # (the mbox line is printed as two items: a second, empty
            # line follows it)
            u'mbox file must be at least 0660: %s' % mbox,
            u'',
            u'%s "other" perms must be 000' % db,
            u'file permissions must be at least 660: %s' % config,
            u'%s permissions must be exactly 0640 (got 0100644)' % creator,
            u'Problems found: 12',
            u'Re-run as %s (or root) with -f flag to fix' % self.user(),
        ]
        self.assertEqual(sorted(self.complaints(res)), sorted(expected),
                         res.out)
        # The private archive directory is still other-executable.
        self.assertIn(u'Warning: Private archive directory is '
                      u'other-executable (o+x).', res.out)

        res = self.check('-f')
        fixed = [l for l in self.complaints(res) if l.endswith(u'(fixing)')]
        # Each complaint ends with "(fixing)"; for the mbox file it is a
        # line of its own.
        self.assertIn(u'mbox file must be at least 0660: %s' % mbox,
                      res.out)
        self.assertEqual(len(fixed), 11, res.out)
        self.assertEqual(mode(config) & 0o660, 0o660)
        self.assertEqual(mode(mbox) & 0o660, 0o660)
        self.assertEqual(mode(db) & 0o007, 0)
        self.assertEqual(mode(article) & 0o660, 0o660)
        self.assertEqual(mode(private) & 0o004, 0)
        self.assertEqual(mode(source), 0o644)
        self.assertEqual(mode(qdir), 0o2770)
        self.assertEqual(mode(creator), 0o640)
        self.assertEqual(mode(logs), 0o2775)
        self.assertEqual(mode(datadir), 0o2775)
        res = self.check()
        self.assertIn(u'No problems found\n', res.out)

    def test_set_gid_programs(self):
        cgi = os.path.join(env.PREFIX, 'cgi-bin', 'listinfo')
        wrapper = os.path.join(env.PREFIX, 'mail', 'mailman')
        for path in (cgi, wrapper):
            self.keep_mode(path)
            os.chmod(path, mode(path) & ~stat.S_ISGID)
        # A CGI that is not group-executable need not be set-gid.
        roster = os.path.join(env.PREFIX, 'cgi-bin', 'roster')
        self.keep_mode(roster)
        os.chmod(roster, 0o700)
        res = self.check()
        self.assertIn(u'%s must be set-gid\n' % cgi, res.out)
        self.assertNotIn(roster + u' must', res.out)
        # The wrapper's complaint is printed without its newline when
        # nothing is fixed: the next line is appended to it.
        self.assertIn(u'%s must be set-gid Problems found: 3\n' % wrapper,
                      res.out)
        res = self.check('-f')
        self.assertIn(u'%s must be set-gid (fixing)\n' % cgi, res.out)
        self.assertIn(u'%s must be set-gid (fixing)\n' % wrapper, res.out)
        self.assertTrue(mode(cgi) & stat.S_ISGID)
        self.assertTrue(mode(wrapper) & stat.S_ISGID)

    @unittest.expectedFailure
    def test_set_gid_wrapper_complaint_ends_its_line(self):
        # See KNOWN-BUGS: "check_perms runs the wrapper's complaint into
        # the next line".
        wrapper = os.path.join(env.PREFIX, 'mail', 'mailman')
        self.keep_mode(wrapper)
        os.chmod(wrapper, mode(wrapper) & ~stat.S_ISGID)
        res = self.check()
        self.assertIn(u'%s must be set-gid\n' % wrapper, res.out)

    def other_group(self):
        mine = os.getgid()
        for g in grp.getgrall():
            if g.gr_gid != mine and g.gr_gid not in os.getgroups():
                return g
        self.skipTest('no group that the test user is not in')

    @unittest.skipIf(os.geteuid() == 0, 'root may change the group: -f '
                     'would give the install the other group')
    def test_bad_group(self):
        g = self.other_group()
        self.env['MMTEST_MAILMAN_GROUP'] = g.gr_name
        mygroup = grp.getgrgid(os.getgid()).gr_name
        adm = self.var('data', 'adm.pw')
        res = self.check()
        self.assertIn(u'%s bad group (has: %s, expected %s)\n' % (
            adm, mygroup, g.gr_name), res.out)
        # Every file and directory under the top directories is reported,
        # but not $prefix itself.
        bad = [l for l in res.out.splitlines() if u' bad group ' in l]
        names = [l.split(u' bad group')[0] for l in bad]
        self.assertIn(env.VAR, names)
        self.assertNotIn(env.PREFIX, names)
        last = res.out.splitlines()[-2]
        self.assertTrue(last.startswith(u'Problems found: '), last)
        self.assertGreaterEqual(int(last.split()[-1]), len(bad))
        # -f cannot chown as the user of the install: it dies at the
        # first file.
        self.allow_errors = True
        res = self.run_bin('check_perms', '-f')
        self.assertEqual(res.rc, 1)
        self.assertIn(u'bad group (has: %s, expected %s) (fixing)' % (
            mygroup, g.gr_name), res.out)
        self.assertEqual(len([l for l in res.out.splitlines()
                              if u' bad group ' in l]), 1)
        # (Python 3 names the subclass of OSError)
        self.assertIn(u'PermissionError: [Errno 1] Operation not permitted',
                      res.err)

    def test_missing_top_directory(self):
        logs = self.var('logs')
        os.rename(logs, logs + '.away')
        res = self.check()
        self.assertIn(u'WARNING: directory does not exist: %s\n' % logs,
                      res.out)
        os.rename(logs + '.away', logs)

    def test_mta_without_checkperms(self):
        # MTA/Manual has no checkperms(): nothing more is checked.
        self.env['MMTEST_MTA'] = 'Manual'
        res = self.check()
        self.assertEqual(self.complaints(res)[-2:], [
            u'Problems found: 1',
            u'Re-run as %s (or root) with -f flag to fix' % self.user()])

    def test_install_compiles_the_scripts_directories(self):
        # make install compiles the modules of bin/, cron/ and scripts/
        # (paths.py at least), so that the commands, cron jobs and
        # wrappers find their __pycache__ made by the install, with the
        # modes check_perms wants, instead of making it with their umask.
        import importlib.util
        for d in ('Mailman', 'bin', 'cron', 'scripts'):
            source = os.path.join(env.PREFIX, d, 'paths.py'
                                  if d != 'Mailman' else 'Defaults.py')
            pyc = importlib.util.cache_from_source(source)
            self.assertTrue(os.path.isfile(pyc), pyc)
            self.assertEqual(mode(os.path.dirname(pyc)) & 0o2775, 0o2775,
                             pyc)

    def test_usage_and_source_directory(self):
        res = self.run_bin('check_perms', '-h')
        self.assertEqual((res.rc, res.err), (0, u''))
        self.assertTrue(res.out.startswith(
            u'Check the permissions for the Mailman installation.'), res.out)
        # Run from the source tree, it has no paths module.
        res = self.run_cmd([os.path.join(env.SRC, 'bin', 'check_perms')],
                           cwd=self.tmpdir)
        self.assertEqual(res.rc, 1)
        self.assertTrue(res.out.startswith(u'Could not import paths!\n\n'
                                           u'This probably means'), res.out)
        self.assertIn(u"ModuleNotFoundError: No module named 'paths'",
                      res.err)

    @staticmethod
    def user():
        return pwd.getpwuid(os.getuid()).pw_name


# A made-up language "xx": the English originals and the translations.
EN = {
    'good.txt': u'Hello %(name)s, 100%% sure.\n',
    'bad.txt': u'%(a)s and %(b)s and %(a)s\n',
    'page.html': u'<MM-Form-Start>%(x)s<MM-Form-End>\n',
    'readme': u'not a template\n',
}
XX = {
    'good.txt': u'Hallo %(name)s, 100%% sicher.\n',
    # %(b)s missing, one %(a)s too many, %(c)s unknown
    'bad.txt': u'%(a)s %(a)s %(a)s %(c)s\n',
    # an <MM-> tag missing
    'page.html': u'<MM-Form-Start>%(x)s\n',
    'orphan.txt': u'no original\n',
    'readme': u'skipped\n',
}
PO = u'''\
# A comment
#
#: Mailman/Foo.py:1 Mailman/Bar.py:2
msgid "Hello %(name)s"
msgstr "Hallo %(name)s"

#: Mailman/Foo.py:3
msgid ""
"%(count)d of %s "
"with \\"quotes\\"\\n"
msgstr ""
"%s von %(count)d "
"mit \\"Anf\\u00fchrungszeichen\\"\\n"

#: Mailman/Foo.py:4
msgid "%(a)s and %(b)s"
msgstr "%(a)s und %(a)s %(z)s"

#: Mailman/Foo.py:5
msgid "untranslated %(a)s"
msgstr ""

msgid "last %d\\t"
msgstr "letzte\\t"'''



class TranscheckTest(AdminBase):
    def make_tree(self, po=PO):
        top = os.path.join(self.tmpdir, 'tree')
        for lang, files in (('en', EN), ('xx', XX)):
            d = os.path.join(top, 'templates', lang)
            os.makedirs(d)
            for name, text in files.items():
                with open(os.path.join(d, name), 'wb') as f:
                    f.write(text.encode('utf-8'))
        d = os.path.join(top, 'messages', 'xx', 'LC_MESSAGES')
        os.makedirs(d)
        with open(os.path.join(d, 'mailman.po'), 'wb') as f:
            f.write(po.encode('utf-8'))
        return top

    def blocks(self, text):
        """The output as sorted blocks: a header line and its (sorted)
        lines."""
        blocks = []
        for line in text.splitlines():
            if line.startswith(u' - ') and blocks:
                blocks[-1][1].append(line)
            else:
                blocks.append((line, []))
        return sorted(u'\n'.join([h] + sorted(ls)) for h, ls in blocks)

    def test_translations_checked(self):
        top = self.make_tree()
        res = self.run_cmd([env.bin_path('transcheck'), 'xx'], cwd=top)
        self.assertEqual((res.rc, res.err), (0, u''))
        # (the line numbers of the catalog are those the parser has
        # counted when it finishes the entry: a little past it)
        self.maxDiff = None
        self.assertEqual(self.blocks(res.out), sorted([
            u'TXT  checking templates/xx/good.txt... ',
            u'TXT  checking templates/xx/bad.txt... \n'
            u' - %(c)s was not found\n'
            u' - Too few %(b)s\n'
            u' - Too much %(a)s',
            u'HTML checking templates/xx/page.html... \n'
            u' - Too few <MM-Form-End>',
            u"TXT  checking templates/xx/orphan.txt... \n"
            u" - Can'open original file templates/en/orphan.txt",
            u'PO   checking messages/xx/LC_MESSAGES/mailman.po... \n'
            u" - near line 19 ['Mailman/Foo.py:4']: %(z)s was not found\n"
            u" - near line 19 ['Mailman/Foo.py:4']: Too few %(b)s\n"
            u" - near line 19 ['Mailman/Foo.py:4']: Too much %(a)s\n"
            u' - near line 24 []: Too few %d',
        ]))
        res = self.run_cmd([env.bin_path('transcheck'), '-q', 'xx'], cwd=top)
        self.assertEqual(res.out, u'9 warnings in 4 files\n')

    def test_po_file_ending_inside_strings(self):
        # A msgid cut short ends the scan of the file; a msgstr cut short
        # is still checked.
        top = self.make_tree(po=u'msgid "a %s"\nmsgstr "b')
        res = self.run_cmd([env.bin_path('transcheck'), '-q', 'xx'], cwd=top)
        self.assertEqual(res.out, u'6 warnings in 4 files\n')
        top2 = os.path.join(self.tmpdir, 'two')
        os.rename(top, top2)
        top = self.make_tree(po=u'msgid "a %s')
        res = self.run_cmd([env.bin_path('transcheck'), '-q', 'xx'], cwd=top)
        self.assertEqual(res.out, u'5 warnings in 3 files\n')

    def test_usage(self):
        # The usage text starts with an empty line.
        res = self.run_bin('transcheck', '-h')
        self.assertEqual((res.rc, res.err), (0, u''))
        self.assertTrue(res.out.startswith(u'\nCheck a given Mailman '
                                           u'translation'), res.out)
        self.allow_errors = True
        res = self.run_bin('transcheck', '--bogus')
        self.assertEqual((res.rc, res.out), (1, u''))
        self.assertTrue(res.err.startswith(u'\nCheck a given'), res.err)
        self.assertEqual(res.err.splitlines()[-1],
                         u'option --bogus not recognized')


if __name__ == '__main__':
    unittest.main()
