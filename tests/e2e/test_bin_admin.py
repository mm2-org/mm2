# -*- coding: utf-8 -*-
"""Command-line tools for configuration and administration: newlist, rmlist,
config_list, withlist (with fix_url.py and convert.py),
dumpdb, export.py, check_db, check_perms, mmsitepass, genaliases (and
MTA/Postfix, MTA/Manual), version, mailman-config, update, transcheck,
inject, discard, show_qfiles, qrunner and mailmanctl.

Output of a tool that is longer than a few lines is compared with
tests/golden/bin/admin_<scenario>.txt; mail the tools send with
tests/golden/mail/bin_admin_<scenario>[_<n>].txt.

Locale.  See mmtest.clibase: the tools run with LC_ALL=C.UTF-8.

Order.  Outputs whose order comes from the directory (check_db -a,
withlist -a, transcheck, check_perms) are compared as sorted sets of lines;
goldens of those tools contain one entry of each kind.

Prompts.  mmsitepass and newlist read from the terminal when they are not
given everything on the command line (getpass tries /dev/tty first), so
the tests run such tools in a new session (``run_detached``) and give them
input on stdin.

Daemons.  The mailmanctl test starts the real master qrunner and stops it
again in a cleanup, killing leftovers by pid as a last resort.

Bugs found here are in tests/KNOWN-BUGS.
"""
from __future__ import print_function

import ast
import io
import os
import re
import signal
import socket
import stat
import subprocess
import time
import unittest

from mmtest import env
from mmtest.clibase import CLIBase
from mmtest.compat import to_bytes, to_text
from mmtest.mailflow import HOST

OWNER = 'owner@example.com'
A = 'a@example.com'

# Run a tool in a new session, so that it has no controlling terminal:
# argv is [tool, args...] (the interpreter runs the wrapper).
_DETACH = ('import os, sys; os.setsid(); '
           'os.execv(sys.executable, [sys.executable] + sys.argv[1:])')

# What a tool prints for a mistake on the command line: its usage text, then
# the message.
USAGE_FIRST = {
    'newlist': 'Create a new, unpopulated mailing list.',
    'rmlist': 'Remove the components of a mailing list with impunity - '
              'beware!',
    'config_list': 'Configure a list from a text file description.',
    'withlist': 'General framework for interacting with a mailing list '
                'object.',
    'dumpdb': "Dump the contents of any Mailman `database' file.",
    'check_db': "Check a list's config database file for integrity.",
    'mmsitepass': 'Set the site password, prompting from the terminal.',
    'genaliases': 'Regenerate Mailman specific aliases from scratch.',
    'inject': "Inject a message from a file into Mailman's incoming queue.",
    'show_qfiles': 'Show the contents of one or more Mailman queue files.',
    'qrunner': 'Run one or more qrunners, once or repeatedly.',
    'mailmanctl': "Primary start-up and shutdown script for Mailman's "
                  "qrunner daemon.",
    'transcheck': 'Check a given Mailman translation, making sure that '
                  'variables and',
}

TIMESTAMP = (r'\d{10}\.\d+\+[0-9a-f]{40}', '<QFILE>')



class AdminBase(CLIBase):
    golden_prefix = 'bin/admin_'

    def run_detached(self, name, *args, **kw):
        return self.run_cmd(['-c', _DETACH, env.bin_path(name)] +
                            list(args), **kw)

    def assert_usage(self, res, tool, message=None, rc=1, stream='err'):
        """The tool printed its usage text (and ``message`` as the last
        line) on stderr, nothing on stdout, and exited with ``rc``."""
        self.assertEqual(res.rc, rc, res.err)
        out, other = (res.err, res.out) if stream == 'err' else (
            res.out, res.err)
        self.assertEqual(other, u'')
        self.assertTrue(out.startswith(USAGE_FIRST[tool]), out[:200])
        if message is not None:
            self.assertEqual(out.rstrip(u'\n').split(u'\n')[-1], message)

    def lines(self, res):
        return res.out.splitlines()

    def py2(self, code):
        """Run Python ``code`` with the interpreter of the install (to
        write marshal and pickle files); the output is returned."""
        res = self.run_cmd(['-c', code])
        self.assert_ok(res)
        return res.out

    def list_attr(self, listname, key):
        """A simple attribute of a list that config_list does not export
        (web_page_url, use_dollar_strings, ...), as read from the dump of
        config.pck: a string, number or boolean."""
        out = self.dump(listname)
        found = re.findall(r"^    '%s': (.*?),?$" % re.escape(key), out,
                           re.M)
        self.assertEqual(len(found), 1, '%s in the dump of %s' % (
            key, listname))
        return ast.literal_eval(found[0])

    def held_files(self):
        base = os.path.join(env.VAR, 'data')
        return sorted(f for f in os.listdir(base)
                      if f.startswith('heldmsg-'))

    def post_nonmember(self, listname='test', sender='stranger@example.com'):
        """Post as a non-member: the default action holds the message."""
        raw = self.make_message(sender=sender, to='%s@%s' % (listname, HOST))
        self.assert_ok(self.post(listname, raw))
        self.drain()



class NewlistTest(AdminBase):
    def test_newlist_options_and_errors(self):
        # -u and -e: the web and mail hosts of the list.
        res = self.run_ok('newlist', '-q', '-u', 'www.foo.example', '-e',
                          'mail.foo.example', 'NewOne', OWNER, 'pw')
        self.assertEqual(res.out, u'')
        cfg = self.list_config('newone')
        self.assertEqual(cfg['host_name'], 'mail.foo.example')
        self.assertEqual(self.list_attr('newone', 'web_page_url'),
                         'http://www.foo.example/mailman/')
        self.assertEqual(cfg['real_name'], 'Newone')
        self.assertEqual(cfg['owner'], [OWNER])
        self.assertEqual(cfg['preferred_language'], 'en')
        # Name@urlhost spells both hosts; -u and -e have precedence.
        self.run_ok('newlist', '-q', 'Two@other.example', OWNER, 'pw')
        cfg = self.list_config('two')
        self.assertEqual(cfg['host_name'], 'other.example')
        self.assertEqual(self.list_attr('two', 'web_page_url'),
                         'http://other.example/mailman/')
        self.run_ok('newlist', '-q', '-e', 'mx.example', 'three@other.example',
                    OWNER, 'pw')
        self.assertEqual(self.list_config('three')['host_name'],
                         'mx.example')
        self.run_ok('newlist', '-q', '-u', 'web.example', 'four@other.example',
                    OWNER, 'pw')
        self.assertEqual(self.list_attr('four', 'web_page_url'),
                         'http://web.example/mailman/')
        # The defaults.
        self.run_ok('newlist', '-q', 'Plain', OWNER, 'pw')
        cfg = self.list_config('plain')
        self.assertEqual(cfg['host_name'], HOST)
        self.assertEqual(self.list_attr('plain', 'web_page_url'),
                         'http://%s/mailman/' % HOST)
        # The language of the list; the site default stays available.
        self.run_ok('newlist', '-q', '-l', 'de', 'deutsch', OWNER, 'pw')
        self.assertEqual(self.list_config('deutsch')['preferred_language'],
                         'de')
        self.run_ok('newlist', '-q', '--language=ja', 'nihongo', OWNER, 'pw')
        self.assertEqual(self.list_config('nihongo')['preferred_language'],
                         'ja')
        self.assertEqual(sorted(self.run_ok('list_lists', '-b').out.split()),
                         ['deutsch', 'four', 'mailman', 'newone', 'nihongo',
                          'plain', 'three', 'two'])
        # No mail without -a or prompting, and none with -q.
        self.drain()
        self.assertEqual(self.delivered(), [])

        # -a: no prompt, but the owner gets the notice (with the password
        # the list was created with).
        res = self.run_ok('newlist', '-a', 'notified', OWNER, 'listpw1')
        self.assertEqual(res.out, u'')
        msgs = self.sent()
        self.assertEqual([m.rcpttos for m in msgs], [[OWNER]])
        self.assertIn(b'listpw1', msgs[0].data)
        self.assert_delivered_golden('bin_admin_newlist_notice', msgs[0])
        # Without -q and -a the tool asks (on stdout) and waits for enter.
        res = self.run_ok('newlist', 'prompted', OWNER, 'listpw2',
                          stdin=b'\n')
        self.assertEqual(res.out.strip(),
                         u'Hit enter to notify prompted owner...')
        msgs = self.sent()
        self.assertEqual([m.rcpttos for m in msgs], [[OWNER]])
        self.assertIn(b'listpw2', msgs[0].data)
        # In the language of the list.
        self.run_ok('newlist', '-a', '-l', 'de', 'deutsch2', OWNER, 'pw3')
        msgs = self.sent()
        self.assertEqual([m.rcpttos for m in msgs], [[OWNER]])
        self.assert_delivered_golden('bin_admin_newlist_notice_de', msgs[0])

        # Prompts for the missing arguments (read from the terminal when
        # there is one, hence the new session).
        res = self.run_detached('newlist', '-q', stdin=(
            b'asked\n' + to_bytes(OWNER) + b'\nasked-pw\n'))
        self.assertEqual(res.rc, 0, res.err)
        self.assertEqual(self.list_config('asked')['owner'], [OWNER])
        self.assertIn(u'Enter the name of the list: ', res.out)
        self.assertIn(u'Enter the email of the person running the list: ',
                      res.out)

        # Mistakes: the usage text and a message on stderr, rc 1.
        self.allow_errors = True
        for argv, message in [
                (['newlist', '-q', 'bad name', OWNER, 'pw'],
                 u'Illegal list name: bad name'),
                (['newlist', '-q', 'sec@ond@x', OWNER, 'pw'],
                 u'Illegal list name: sec@ond@x'),
                (['newlist', '-q', 'mailman', OWNER, 'pw'],
                 u'List already exists: mailman'),
                (['newlist', '-q', 'Newone', OWNER, 'pw'],
                 u'List already exists: newone'),
                (['newlist', '-q', '-l', 'zz', 'x1', OWNER, 'pw'],
                 u'Unknown language: zz'),
                (['newlist', '-q', 'x2', 'owner', 'pw'],
                 u'Bad owner email address: owner - owner addresses need '
                 u'to be fully-qualified names like "owner@example.com", '
                 u'not just "owner".'),
                (['newlist', '-q', 'x3', OWNER, '   '],
                 u'The list password cannot be empty'),
                (['newlist', '--bogus'], u'option --bogus not recognized'),
        ]:
            res = self.run_bin(*argv)
            self.assert_usage(res, 'newlist', message)
        # Nothing was created by the failures.
        self.assertEqual(
            sorted(self.run_ok('list_lists', '-b').out.split()),
            ['asked', 'deutsch', 'deutsch2', 'four', 'mailman', 'newone',
             'nihongo', 'notified', 'plain', 'prompted', 'three', 'two'])
        res = self.run_bin('newlist', '-h')
        self.assert_usage(res, 'newlist', rc=0, stream='out')
        self.golden('newlist_help', res.out)



class RmlistTest(AdminBase):
    def archive_paths(self, name):
        base = os.path.join(env.VAR, 'archives')
        return [os.path.join(base, 'private', name),
                os.path.join(base, 'private', name + '.mbox'),
                os.path.join(base, 'public', name),
                os.path.join(base, 'public', name + '.mbox')]

    def test_rmlist_with_archives(self):
        self.create_list('test', owner=OWNER)
        self.create_list('other', owner=OWNER)
        self.subscribe('test', A)
        raw = self.make_message(sender=A)
        self.flow('test', raw)
        archived = [p for p in self.archive_paths('test')
                    if os.path.lexists(p)]
        self.assertTrue(archived, 'the message was not archived')
        lockfile = os.path.join(env.VAR, 'locks', 'test.lock.junk')
        with open(lockfile, 'w') as f:
            f.write('x')
        self.post_nonmember('test')
        held = self.held_files()
        self.assertTrue(any(h.startswith('heldmsg-test-') for h in held),
                        held)
        self.post_nonmember('other')
        listdir = os.path.join(env.VAR, 'lists', 'test')
        self.assertTrue(os.path.isdir(listdir))

        # Without -a: the list goes, its archives stay.
        res = self.run_ok('rmlist', 'TEST')
        self.golden('rmlist_without_archives', res.out)
        self.assertFalse(os.path.exists(listdir))
        self.assertFalse(os.path.exists(lockfile))
        self.assertEqual(
            [h for h in self.held_files() if h.startswith('heldmsg-test-')],
            [])
        self.assertTrue(any(h.startswith('heldmsg-other-')
                            for h in self.held_files()))
        for path in archived:
            self.assertTrue(os.path.lexists(path), path)
        self.assertTrue(os.path.isdir(os.path.join(
            env.VAR, 'lists', 'other')))
        # The list is gone for the other tools.
        res = self.run_bin('list_members', 'test')
        self.assertNotEqual(res.rc, 0)
        self.assertEqual(sorted(self.run_ok('list_lists', '-b').out.split()),
                         ['mailman', 'other'])

        # Again: an error, and nothing happens to the archives.
        res = self.run_bin('rmlist', 'test')
        self.assert_usage(
            res, 'rmlist',
            u'No such list (or list already deleted): test')
        for path in archived:
            self.assertTrue(os.path.lexists(path), path)
        # With -a the residual archives of the deleted list go.
        res = self.run_ok('rmlist', '-a', 'test')
        self.golden('rmlist_residual_archives', res.out)
        for path in self.archive_paths('test'):
            self.assertFalse(os.path.lexists(path), path)

        # With -a for an existing list: the list and its archives.
        self.flow('other', self.make_message(
            sender=A, to='other@' + HOST))
        res = self.run_bin('rmlist', '--archives', 'other')
        self.assert_ok(res)
        self.golden('rmlist_with_archives', res.out)
        self.assertFalse(os.path.isdir(os.path.join(
            env.VAR, 'lists', 'other')))
        for path in self.archive_paths('other'):
            self.assertFalse(os.path.lexists(path), path)
        self.assertEqual(
            [h for h in self.held_files() if h.startswith('heldmsg-other-')],
            [])
        # The site list is untouched.
        self.assertEqual(self.run_ok('list_lists', '-b').out.split(),
                         ['mailman'])
        # Without the list name, or with two: usage.
        self.allow_errors = True
        self.assert_usage(self.run_bin('rmlist'), 'rmlist')
        self.assert_usage(self.run_bin('rmlist', 'a', 'b'), 'rmlist')
        # -h without a list name is a mistake as well.
        self.assert_usage(self.run_bin('rmlist', '-h'), 'rmlist')
        res = self.run_bin('rmlist', '-h', 'test')
        self.assert_usage(res, 'rmlist', rc=0, stream='out')



class ConfigListTest(AdminBase):
    def output(self, listname):
        res = self.run_ok('config_list', '-o', '-', listname)
        return self.mask_capture_time(res.out)

    @staticmethod
    def mask_capture_time(text):
        # "## captured on <date>": the time of the export.
        return re.sub(r'(?m)^(## captured on ).*$', r'\1<DATE>', text)

    def test_config_list_roundtrip(self):
        self.create_list('rone', owner=OWNER)
        self.configure('rone', description=u'D\xe9crit', max_message_size=7,
                       subject_prefix=u'[One] ',
                       msg_footer=u'-- \nfooter %(real_name)s\n')
        first = self.output('rone')
        # The export names the list in its header.
        self.assertIn('## "rone" mailing list configuration settings', first)
        path = self.write('rone.cfg', first)
        # A fresh list: after importing, it exports a different text (the
        # name, and bool values come back as integers).
        self.create_list('rtwo', owner='other@example.com')
        res = self.run_bin('config_list', '-i', path, 'rtwo')
        self.assertEqual(res.rc, 0, res.err)
        # (the real name may only differ in case: the imported one is
        # refused, with a message that has HTML in it)
        self.assertEqual(
            res.err, u"<b>real_name</b> attribute not\n            "
            u"changed!  It must differ from the list's name by case\n"
            u"            only.\n")
        second = self.output('rtwo')
        self.assertNotEqual(first, second)
        # Second generation: identical but for the name.
        self.create_list('rthree', owner=OWNER)
        self.assert_ok(self.run_bin('config_list', '-i',
                                    self.write('rtwo.cfg', second), 'rthree'))
        third = self.output('rthree')
        self.assert_same_text(self.normalize_names(second, 'rtwo'),
                              self.normalize_names(third, 'rthree'))
        # The values of the first list arrived.
        cfg = self.list_config('rthree')
        self.assertEqual(cfg['description'], u'D\xe9crit')
        self.assertEqual(cfg['max_message_size'], 7)
        self.assertEqual(cfg['subject_prefix'], '[One] ')
        self.assertEqual(cfg['msg_footer'], '-- \nfooter %(real_name)s')
        # The owner of "rtwo" was replaced by the imported one.
        self.assertEqual(cfg['owner'], [OWNER])
        self.assertEqual(self.list_config('rtwo')['owner'], [OWNER])

        # -o to a file instead of stdout.
        out = os.path.join(self.tmpdir, 'out.cfg')
        self.run_ok('config_list', '-o', out, 'rone')
        with open(out, 'rb') as f:
            self.assertEqual(self.mask_capture_time(to_text(f.read())), first)

    def assert_same_config(self, listname, before):
        self.assert_same_text(before, self.output(listname))

    def assert_same_text(self, before, after):
        if after != before:
            import difflib
            self.fail(u''.join(list(difflib.unified_diff(
                before.splitlines(True), after.splitlines(True)))[:30]))

    def normalize_names(self, text, name):
        return text.replace(name, '<LIST>').replace(
            name.capitalize(), '<List>')

    def test_config_list_checked_mode_and_errors(self):
        self.create_list('one', owner=OWNER)
        before = self.output('one')
        cfg = self.write('c.cfg', u"description = 'changed'\nbogus = 1\n"
                         u"max_message_size = 5\n")
        # -c checks only: nothing is changed, unknown attributes reported.
        res = self.run_bin('config_list', '-c', '-i', cfg, 'one')
        self.assertEqual(res.rc, 0)
        self.assertEqual(res.out, u'')
        self.assertEqual(res.err, u'attribute "bogus" ignored\n')
        self.assert_same_config('one', before)
        # -v says what changed, and -c still changes nothing.
        res = self.run_bin('config_list', '-c', '-v', '-i', cfg, 'one')
        # (in the order of the attributes in the dictionary of the file)
        self.assertEqual(
            sorted(res.err.splitlines()),
            [u'attribute "bogus" ignored',
             u'attribute "description" changed',
             u'attribute "max_message_size" changed'])
        self.assert_same_config('one', before)
        # Without -c the change is made.
        res = self.run_bin('config_list', '-i', cfg, 'one')
        self.assertEqual(res.err, u'attribute "bogus" ignored\n')
        conf = self.list_config('one')
        self.assertEqual(conf['description'], 'changed')
        self.assertEqual(conf['max_message_size'], 5)
        self.assertNotIn('bogus', conf)

        # Errors.
        self.allow_errors = True
        res = self.run_bin('config_list', '-i', self.write(
            'syntax.cfg', u'x = (\n'), 'one')
        self.assertNotEqual(res.rc, 0)
        self.assertIn(u'SyntaxError: invalid syntax', res.err)
        res = self.run_bin('config_list', '-i',
                           os.path.join(self.tmpdir, 'missing'), 'one')
        self.assertNotEqual(res.rc, 0)
        self.assertIn(u'IOError: [Errno 2] No such file or directory',
                      res.err)
        res = self.run_bin('config_list', '-i', cfg, 'nosuch')
        self.assert_usage(res, 'config_list', u'No such list "nosuch"')
        self.assert_usage(self.run_bin('config_list', 'one'),
                          'config_list', u'One of -i or -o is required')
        self.assert_usage(
            self.run_bin('config_list', '-i', cfg, '-o', '-', 'one'),
            'config_list', u'Only one of -i or -o is allowed')
        # A value of the wrong type is a traceback and leaves the list as
        # it was.
        res = self.run_bin('config_list', '-i', self.write(
            'type.cfg', u'real_name = 1\n'), 'one')
        self.assertNotEqual(res.rc, 0)
        self.assertIn(u"AttributeError: 'int' object has no attribute "
                      u"'lower'", res.err)
        self.assertEqual(self.list_config('one')['real_name'], 'One')
        # A file with a non-ASCII byte and no coding line.
        res = self.run_bin('config_list', '-i', self.write(
            'latin.cfg', b"description = 'caf\xe9'\n"), 'one')
        self.assertNotEqual(res.rc, 0)
        self.assertIn(u"SyntaxError: Non-ASCII character '\\xe9'", res.err)
        # ...and with the coding line it works.
        res = self.run_bin('config_list', '-i', self.write(
            'latin2.cfg', b"# -*- coding: latin-1 -*-\n"
            b"description = 'caf\xe9'\n"), 'one')
        self.assertEqual(res.rc, 0, res.err)
        self.assertEqual(self.list_config('one')['description'],
                         b'caf\xe9')



class WithlistTest(AdminBase):
    MODULE = u'''\
from __future__ import print_function


def show(mlist, *args):
    if mlist is None:
        print('no list; args=%r' % (args,))
        return None
    print('list=%s locked=%s args=%r' % (
        mlist.internal_name(), mlist.Locked(), args))
    if mlist.Locked():
        mlist.description = u'set by the helper'
        mlist.Save()
    return 42


def forget(mlist):
    # Changes the list but does not save it.
    mlist.description = u'never saved'
'''

    def setUp(self):
        super(WithlistTest, self).setUp()
        self.helpers = os.path.join(self.tmpdir, 'helpers')
        os.mkdir(self.helpers)
        with open(os.path.join(self.helpers, 'mmhelper.py'), 'wb') as f:
            f.write(to_bytes(self.MODULE))
        self.helper_env = dict(self.env)
        self.helper_env['PYTHONPATH'] = os.pathsep.join(
            [self.helpers] + ([self.env['PYTHONPATH']]
                              if self.env.get('PYTHONPATH') else []))

    def withlist(self, *args, **kw):
        kw.setdefault('env', self.helper_env)
        return self.run_bin('withlist', *args, **kw)

    def test_withlist_run(self):
        self.create_list('test', owner=OWNER)
        self.create_list('other', owner=OWNER)
        # Unlocked: the helper sees the list; status messages on stderr.
        res = self.withlist('-r', 'mmhelper.show', 'TEST', 'a', 'b')
        self.assertEqual(res.rc, 0, res.err)
        self.assertEqual(res.out,
                         u"list=test locked=False args=('a', 'b')\n")
        self.assertEqual(res.err, u'Importing mmhelper...\n'
                         u'Running mmhelper.show()...\n'
                         u'Loading list test (unlocked)\nFinalizing\n')
        self.assertEqual(self.list_config('test')['description'], '')
        # -l: locked, so that the helper can save; unlocked on exit.
        res = self.withlist('-l', '-r', 'mmhelper.show', 'test')
        self.assertEqual(res.rc, 0, res.err)
        self.assertEqual(res.out, u"list=test locked=True args=()\n")
        self.assertEqual(res.err, u'Importing mmhelper...\n'
                         u'Running mmhelper.show()...\n'
                         u'Loading list test (locked)\n'
                         u'Unlocking (but not saving) list: test\n'
                         u'Finalizing\n')
        self.assertEqual(self.list_config('test')['description'],
                         'set by the helper')
        self.assertEqual(
            [f for f in os.listdir(os.path.join(env.VAR, 'locks'))
             if f.startswith('test.')], [])
        # A locked list that is not saved by the helper is not saved.
        res = self.withlist('-l', '-q', '-r', 'mmhelper.forget', 'test')
        self.assertEqual((res.rc, res.out, res.err), (0, u'', u''))
        self.assertEqual(self.list_config('test')['description'],
                         'set by the helper')
        # -q: no status messages.
        res = self.withlist('-q', '-r', 'mmhelper.show', 'test')
        self.assertEqual((res.rc, res.err), (0, u''))
        # All lists (the order is the directory's).
        res = self.withlist('-q', '-a', '-r', 'mmhelper.show', 'x')
        self.assertEqual(res.rc, 0, res.err)
        self.assertEqual(sorted(self.lines(res)), [
            u"list=mailman locked=False args=('x',)",
            u"list=other locked=False args=('x',)",
            u"list=test locked=False args=('x',)"])
        # An unknown list: the helper gets None.
        res = self.withlist('-q', '-r', 'mmhelper.show', 'nosuch', 'y')
        self.assertEqual(res.rc, 0)
        self.assertEqual(res.out, u"no list; args=('y',)\n")
        self.assertEqual(res.err, u'Unknown list: nosuch\n')

    def test_withlist_interactive_and_errors(self):
        self.create_list('test', owner=OWNER)
        # Interactive: commands from stdin, the list is `m'.
        res = self.withlist('-q', 'test', stdin=b'print(m.real_name)\n'
                            b'print(r)\n')
        self.assertEqual(res.rc, 0, res.err)
        self.assertIn(u'Test\n', res.out)
        self.assertIn(u'The variable `m\' is the test MailList instance',
                      res.err)
        # -i after -r: the result is `r'.
        res = self.withlist('-q', '-i', '-r', 'mmhelper.show', 'test',
                            stdin=b'print(r)\n')
        self.assertEqual(res.rc, 0, res.err)
        self.assertIn(u'42', res.out)
        # No list name with -i: warns and continues.
        res = self.withlist('-q', '-i', stdin=b'')
        self.assertEqual(res.rc, 0, res.err)
        self.assertIn(u'No list name supplied.', res.out)
        # Mistakes.
        self.allow_errors = True
        self.assert_usage(self.withlist('-q'), 'withlist',
                          u'No list name supplied.')
        self.assert_usage(self.withlist('-q', '-a'), 'withlist',
                          u'--all requires --run')
        res = self.withlist('-q', '-r', 'mmhelper.nosuch', 'test')
        self.assertEqual(res.rc, 1)
        self.assertIn(u"AttributeError: 'module' object has no attribute "
                      u"'nosuch'", res.err)
        res = self.withlist('-q', '-r', 'nosuchmodule.f', 'test')
        self.assertEqual(res.rc, 1)
        self.assertIn(u'ImportError: No module named nosuchmodule', res.err)
        self.assert_usage(self.withlist('-h'), 'withlist', rc=0,
                          stream='out')

    def test_fix_url(self):
        self.create_list('test', owner=OWNER)
        self.configure('test', web_page_url='http://old.example/mailman/',
                       host_name='old.example')
        res = self.withlist('-l', '-r', 'fix_url', 'test', '-v')
        self.assertEqual(res.rc, 0, res.err)
        self.golden('fix_url_verbose', res.out)
        cfg = self.list_config('test')
        self.assertEqual(self.list_attr('test', 'web_page_url'),
                         'http://%s/mailman/' % HOST)
        self.assertEqual(cfg['host_name'], HOST)
        # -u: the lists of another virtual host.
        res = self.withlist('-l', '-q', '-r', 'fix_url', 'test', '-u',
                            'www.moved.example')
        self.assertEqual(res.rc, 0, res.err)
        self.assertEqual(res.out, u'Saving list\n')
        cfg = self.list_config('test')
        self.assertEqual(self.list_attr('test', 'web_page_url'),
                         'http://www.moved.example/mailman/')
        self.assertEqual(cfg['host_name'], 'www.moved.example')
        # Unlocked: fix_url locks the list itself.
        res = self.withlist('-q', '-r', 'fix_url', 'test', '--urlhost',
                            'again.example', '--verbose')
        self.assertEqual(res.rc, 0, res.err)
        self.assertEqual(self.lines(res), [
            u'Locking list',
            u'Setting web_page_url to: http://again.example/mailman/',
            u'Setting host_name to: again.example', u'Saving list'])
        # Standalone: its help text.
        res = self.run_cmd([os.path.join(env.PREFIX, 'bin', 'fix_url.py')])
        self.assertEqual(res.rc, 0)
        self.assertTrue(res.out.startswith(
            u"Reset a list's web_page_url attribute to the default setting."))
        # A bad option.
        res = self.withlist('-l', '-q', '-r', 'fix_url', 'test', '-z')
        self.assertEqual(res.rc, 1)
        self.assertIn(u'option -z not recognized', res.out)

    def test_convert(self):
        self.create_list('test', owner=OWNER)
        self.subscribe('test', A, 'b@example.com')
        self.configure('test', msg_footer=u'-- \n%(real_name)s list\n'
                       u'100%% sure\n', use_dollar_strings=0)
        res = self.withlist('-l', '-q', '-r', 'convert', 'test')
        self.assertEqual(res.rc, 0, res.err)
        self.assertEqual(res.out, u'Saving list\n')
        cfg = self.list_config('test')
        self.assertEqual(self.list_attr('test', 'use_dollar_strings'), 1)
        self.assertEqual(cfg['msg_footer'],
                         '-- \n$real_name list\n100% sure')
        res = self.run_cmd([os.path.join(env.PREFIX, 'bin', 'convert.py')])
        self.assertEqual(res.rc, 0)
        self.golden('convert_help', res.out)



class DbToolsTest(AdminBase):
    def test_dumpdb_pickle_and_marshal(self):
        pck = os.path.join(self.tmpdir, 'data.pck')
        db = os.path.join(self.tmpdir, 'data.db')
        other = os.path.join(self.tmpdir, 'data.dat')
        self.py2('import cPickle, marshal\n'
                 'obj = {"a": [1, 2], "b": u"x", "c": (3,)}\n'
                 'cPickle.dump(obj, open(%r, "wb"))\n'
                 'marshal.dump(obj, open(%r, "wb"))\n'
                 'marshal.dump(obj, open(%r, "wb"))\n' % (pck, db, other))
        res = self.run_ok('dumpdb', pck)
        self.golden('dumpdb_pickle', res.out)
        res = self.run_ok('dumpdb', db)
        self.golden('dumpdb_marshal', res.out)
        # Other suffixes need a switch.
        self.allow_errors = True
        res = self.run_bin('dumpdb', other)
        self.assertEqual(res.rc, 1)
        self.assertIn(u'Please specify either -p or -m.', res.err)
        res = self.run_ok('dumpdb', '-m', other)
        self.assertIn(u'[----- start marshal file -----]', res.out)
        self.assertIn(u"'a': [1, 2]", res.out)
        # -p on a marshal file is an error from the unpickler.
        res = self.run_bin('dumpdb', '-p', db)
        self.assertNotEqual(res.rc, 0)
        self.assertIn(u'UnpicklingError', res.err)
        # -n: no pretty printing.
        res = self.run_ok('dumpdb', '-n', pck)
        self.assertEqual(res.out, u'')
        # A queue file has two objects (the message and its metadata).
        raw = self.make_message(sender=A)
        msgfile = self.write('m.txt', raw)
        self.create_list('test', owner=OWNER)
        self.drain()      # makes all the queue directories
        self.run_ok('inject', '-l', 'test', '-q', 'virgin', msgfile)
        qdir = os.path.join(env.VAR, 'qfiles', 'virgin')
        qfile = [f for f in os.listdir(qdir) if f.endswith('.pck')][0]
        res = self.run_ok('dumpdb', os.path.join(qdir, qfile))
        self.assertIn(u'<----- start object 1 ----->', res.out)
        self.assertIn(u'<----- start object 2 ----->', res.out)
        self.assertIn(u"'listname': 'test'", res.out)
        self.assertIn(u'Subject: Hello', res.out)
        # The list configuration.
        res = self.run_ok('dumpdb', os.path.join(
            env.VAR, 'lists', 'test', 'config.pck'))
        self.assertIn(u"'owner': ['owner@example.com']", res.out)
        # Errors: no file, a missing file.
        res = self.run_bin('dumpdb')
        self.assertEqual(res.rc, 1)
        self.assertTrue(res.err.rstrip().endswith(u'No filename given.'))
        res = self.run_bin('dumpdb', os.path.join(self.tmpdir, 'no.pck'))
        self.assertNotEqual(res.rc, 0)
        self.assertIn(u'IOError: [Errno 2] No such file or directory',
                      res.err)
        res = self.run_bin('dumpdb', '-h')
        self.assert_usage(res, 'dumpdb', rc=0, stream='out')

    def test_check_db(self):
        self.create_list('one', owner=OWNER)
        self.create_list('two', owner=OWNER)
        res = self.run_ok('check_db', 'one')
        self.assertEqual(res.out, u'')
        res = self.run_ok('check_db', '-v', 'one')
        self.golden('check_db_verbose', res.out)
        # -a covers every list (order: the directory's).
        res = self.run_ok('check_db', '-a', '-v')
        self.assertEqual(sorted(l for l in self.lines(res)
                                if l.startswith('List:')),
                         [u'List: mailman', u'List: one', u'List: two'])
        # Corrupt copies are reported, even without -v.
        lists = os.path.join(env.VAR, 'lists', 'two')
        with open(os.path.join(lists, 'config.pck.last'), 'wb') as f:
            f.write(b'garbage\n')
        with open(os.path.join(lists, 'config.db'), 'wb') as f:
            f.write(b'\x00\x01')
        res = self.run_ok('check_db', 'two')
        self.assertEqual(res.rc, 0)
        self.golden('check_db_corrupt', res.out)
        self.assertEqual(self.run_ok('check_db', 'one').out, u'')
        # No lists: nothing to do; an unknown list is named.
        self.assertEqual(self.run_ok('check_db').out, u'Nothing to do.\n')
        self.assertEqual(self.run_ok('check_db', 'nosuch').out,
                         u'No list named: nosuch\n')
        res = self.run_bin('check_db', '-h')
        self.assert_usage(res, 'check_db', rc=0, stream='out')

    def export_list(self, description):
        self.create_list('test', owner=OWNER, password='exportpw')
        self.configure('test', description=description,
                       real_name=u'Test', info=u'line one\nline two\n')
        self.subscribe('test', A, realnames={A: u'Andrew A'})
        self.subscribe('test', 'b@example.com', digest=True)
        self.subscribe('test', 'c@example.com', digest=True)
        self.set_member_option('test', 'c@example.com', 'DisableMime', 0)
        self.set_delivery_status('test', 'c@example.com', 'BYADMIN')
        self.set_member_password('test', A, 'apw')
        self.set_member_password('test', 'b@example.com', 'bpw')
        self.set_member_password('test', 'c@example.com', 'cpw')

    @staticmethod
    def sort_flag_runs(xml):
        """The member flags, and the attributes of the elements, come in
        the order of a dictionary: sort each run of flags and the
        attributes of every element."""
        def sort_attrs(mo):
            attrs = re.findall(r'[\w:]+="[^"]*"', mo.group(2))
            return u'<%s %s%s>' % (mo.group(1), u' '.join(sorted(attrs)),
                                   mo.group(3))
        xml = re.sub(r'<(\w+) ((?:[\w:]+="[^"]*" ?)+)(/?)>', sort_attrs, xml)
        flag = re.compile(r'^\s+<(\w+)>(True|False)</\1>$')
        out, run = [], []
        for line in xml.split(u'\n'):
            if flag.match(line):
                run.append(line)
                continue
            out.extend(sorted(run))
            run = []
            out.append(line)
        return u'\n'.join(out + sorted(run))

    def test_export_xml(self):
        # ASCII only: stdout takes that (see the tests below for the rest).
        self.export_list(u'Resume & <tags>')
        res = self.run_ok('export.py', '-l', 'test')
        xml = res.out
        self.assertTrue(xml.startswith(u'<?xml version="1.0" '
                                       u'encoding="UTF-8"?>\n'))
        self.assertIn(u'Resume &amp; &lt;tags&gt;', xml)
        self.assertIn(u'Andrew A', xml)
        self.assertEqual(xml.count(u'<member id='), 3)
        self.golden('export_xml', self.sort_flag_runs(xml))
        self.assertEqual(
            [re.sub(r' changed="[^"]*"', '', t) for t in
             re.findall(r'<delivery [^>]*>', self.sort_flag_runs(xml))],
            [u'<delivery delivery="regular" status="enabled"/>',
             u'<delivery delivery="plain" status="enabled"/>',
             u'<delivery delivery="mime" reason="byadmin" '
             u'status="disabled"/>'])
        self.assertEqual(re.findall(r'<member id="([^"]*)"', xml),
                         [A, 'b@example.com', 'c@example.com'])
        # The password schemes.
        res = self.run_ok('export.py', '-P')
        self.assertIn(u'PLAIN', res.out.split())
        self.assertIn(u'SSHA', res.out.split())
        plain = self.run_ok('export.py', '-l', 'test', '-p', 'plain').out
        self.assertIn(u'<password>{PLAIN}apw</password>', plain)
        none = self.run_ok('export.py', '-l', 'test', '-p', 'NONE').out
        self.assertNotIn(u'apw', none)
        ssha = self.run_ok('export.py', '-l', 'test', '-p', 'ssha').out
        self.assertEqual(len(re.findall(r'<password>\{SSHA\}[A-Za-z0-9+/=]+'
                                        r'</password>', ssha)), 3)
        self.assertNotIn(u'apw', ssha)
        # All lists, and an unknown one.
        res = self.run_ok('export.py')
        self.assertEqual(sorted(re.findall(r'<list name="([^"]*)"',
                                           res.out)), ['mailman', 'test'])
        res = self.run_bin('export.py', '-l', 'nosuch')
        self.assertEqual(res.rc, 0)
        self.assertEqual(res.out.count(u'<list '), 0)
        self.assertEqual(res.err, u'No such list: nosuch\n')
        self.allow_errors = True
        res = self.run_bin('export.py', '-p', 'bogus')
        self.assertEqual(res.rc, 2)
        self.assertIn(u'Invalid password scheme', res.err)
        res = self.run_bin('export.py', 'extra')
        self.assertEqual(res.rc, 2)
        self.assertIn(u'Unexpected arguments', res.err)

    def test_export_xml_to_file(self):
        # -o writes UTF-8 through codecs: it takes text values (also the
        # stdout of the previous test, for the rest of the list).
        self.export_list(u'R\xe9sum\xe9 & <tags>')
        out = os.path.join(self.tmpdir, 'out.xml')
        res = self.run_ok('export.py', '-l', 'test', '-o', out)
        self.assertEqual(res.out, u'')
        with open(out, 'rb') as f:
            data = f.read()
        self.assertIn(to_bytes(u'R\xe9sum\xe9 &amp; &lt;tags&gt;'), data)
        self.assertEqual(data.count(b'<member id='), 3)
        self.assertTrue(data.startswith(b'<?xml version="1.0" '
                                        b'encoding="UTF-8"?>\n'))

    def test_export_xml_charset_mismatches(self):
        # Today export.py cannot write non-ASCII text values to stdout
        # (the pipe has no encoding), and fails on non-ASCII byte strings
        # (such as the real names add_members stores) in both modes: see
        # KNOWN-BUGS, entry 'export.py fails on non-ASCII values'.
        self.export_list(u'R\xe9sum\xe9')
        self.allow_errors = True
        res = self.run_bin('export.py', '-l', 'test')
        self.assertEqual(res.rc, 1)
        self.assertIn(u'UnicodeEncodeError', res.err)
        self.create_list('bytes', owner=OWNER)
        self.configure('bytes', description=to_bytes(u'R\xe9sum\xe9'))
        out = os.path.join(self.tmpdir, 'bytes.xml')
        for args in (['-o', out], []):
            res = self.run_bin('export.py', '-l', 'bytes', *args)
            self.assertEqual(res.rc, 1)
            self.assertIn(u'UnicodeDecodeError', res.err)

    @unittest.expectedFailure
    def test_export_xml_writes_text_to_stdout(self):
        # See KNOWN-BUGS: export.py fails on non-ASCII values.
        self.export_list(u'R\xe9sum\xe9')
        res = self.run_bin('export.py', '-l', 'test')
        self.assertEqual(res.rc, 0, res.err)

    @unittest.expectedFailure
    def test_export_xml_writes_bytes(self):
        # See KNOWN-BUGS: export.py fails on non-ASCII values.
        self.create_list('bytes', owner=OWNER)
        self.configure('bytes', description=to_bytes(u'R\xe9sum\xe9'))
        res = self.run_bin('export.py', '-l', 'bytes')
        self.assertEqual(res.rc, 0, res.err)



class PermsAndPasswordTest(AdminBase):
    def setUp(self):
        super(PermsAndPasswordTest, self).setUp()
        self.tmp_pass = None

    def snapshot_pristine(self):
        """check_perms looks at the whole install, var.pristine included,
        and with -f changes what it finds: put the modes back afterwards,
        or later tests see the changed copy."""
        top = os.path.join(env.PREFIX, 'var.pristine')
        modes = []
        for dirpath, dirnames, filenames in os.walk(top):
            for name in dirnames + filenames:
                path = os.path.join(dirpath, name)
                if not os.path.islink(path):
                    modes.append((path, stat.S_IMODE(
                        os.stat(path).st_mode)))
        modes.append((top, stat.S_IMODE(os.stat(top).st_mode)))

        def restore():
            for path, mode in modes:
                if os.path.exists(path):
                    os.chmod(path, mode)
        self.addCleanup(restore)

    def test_check_perms_reports(self):
        # Run as the user of the install, so that it can only report (-f
        # needs to be root to change groups).
        self.snapshot_pristine()
        data = os.path.join(env.VAR, 'data')
        # (the test install writes the site password file as 0660)
        os.chmod(os.path.join(data, 'adm.pw'), 0o640)
        res = self.run_ok('check_perms')
        # The install is made with a group-writable umask: the only
        # complaint is about the private archive directory of
        # var.pristine (0771), and the warning that the private archives
        # are other-executable.  The user name is masked.
        self.golden('check_perms_clean',
                    res.out.replace(u' as %s ' % self.user(), u' as <USER> '))
        # Break things: a group-unwritable directory, a world-readable
        # password file.
        os.mkdir(os.path.join(data, 'locked'))
        os.chmod(os.path.join(data, 'locked'), 0o755)
        os.chmod(os.path.join(data, 'adm.pw'), 0o666)
        res = self.run_ok('check_perms')
        out = [l for l in self.lines(res)
               if not l.startswith(u' ') and not l.startswith(u'Warning')]
        self.assertEqual(sorted(out), sorted([
            u'directory permissions must be 02775: %s' % os.path.join(
                env.PREFIX, 'var.pristine', 'archives', 'private'),
            u'directory permissions must be 02775: %s' % os.path.join(
                data, 'locked'),
            u'%s permissions must be exactly 0640 (got 0100666)' %
            os.path.join(data, 'adm.pw'),
            u'Problems found: 3',
            u'Re-run as %s (or root) with -f flag to fix' % self.user()]))
        # -f as the owner fixes what chmod can (not the group).
        res = self.run_ok('check_perms', '-f')
        self.assertEqual(res.rc, 0)
        fixing = sorted(l for l in self.lines(res) if u'(fixing)' in l)
        self.assertEqual(len(fixing), 3, res.out)
        self.assertEqual(stat.S_IMODE(os.stat(
            os.path.join(data, 'adm.pw')).st_mode), 0o640)
        self.assertEqual(stat.S_IMODE(os.stat(
            os.path.join(data, 'locked')).st_mode) & 0o2775, 0o2775)
        res = self.run_ok('check_perms')
        self.assertIn(u'No problems found\n', res.out)
        res = self.run_bin('check_perms', '-q')
        self.assertNotEqual(res.rc, 0)
        self.assertIn(u'Usage:', res.err + res.out)

    @staticmethod
    def user():
        import pwd
        return pwd.getpwuid(os.getuid()).pw_name

    def test_mmsitepass_site_and_creator(self):
        data = os.path.join(env.VAR, 'data')
        creator = os.path.join(data, 'creator.pw')
        self.assertFalse(os.path.exists(creator))
        before = open(os.path.join(data, 'adm.pw'), 'rb').read()
        res = self.run_ok('mmsitepass', 'newsitepw')
        self.assertEqual(res.out, u'Password changed.\n')
        after = open(os.path.join(data, 'adm.pw'), 'rb').read()
        self.assertNotEqual(before, after)
        import hashlib
        self.assertEqual(after.strip(),
                         to_bytes(hashlib.sha1(b'newsitepw').hexdigest()))
        self.assertEqual(stat.S_IMODE(os.stat(
            os.path.join(data, 'adm.pw')).st_mode) & 0o007, 0)
        # The list creator password goes to its own file.
        res = self.run_ok('mmsitepass', '-c', 'creatorpw')
        self.assertEqual(res.out, u'Password changed.\n')
        with open(creator, 'rb') as f:
            self.assertEqual(f.read().strip(), to_bytes(
                hashlib.sha1(b'creatorpw').hexdigest()))
        self.assertEqual(open(os.path.join(data, 'adm.pw'), 'rb').read(),
                         after)
        self.assertEqual(stat.S_IMODE(os.stat(creator).st_mode) & 0o007, 0)
        # The site password is accepted by lists; the creator password is
        # not a list password.
        self.create_list('test', owner=OWNER)
        self.assertEqual(self.password_ok('test', 'newsitepw'), u'1')
        self.assertEqual(self.password_ok('test', 'nonsense'), u'0')
        self.assertEqual(self.password_ok('test', 'creatorpw'), u'0')
        self.assertEqual(self.creator_ok('creatorpw'), u'1')
        self.assertEqual(self.creator_ok('newsitepw'), u'0')
        # Prompting: both entries must match.
        res = self.run_detached('mmsitepass', stdin=b'promptpw\npromptpw\n')
        self.assertEqual(res.rc, 0, res.err)
        self.assertIn(u'Password changed.', res.out)
        self.assertEqual(self.password_ok('test', 'promptpw'), u'1')
        res = self.run_detached('mmsitepass', stdin=b'one\ntwo\n')
        self.assertEqual(res.rc, 1)
        self.assertIn(u'Passwords do not match; no changes made.', res.out)
        self.assertEqual(self.password_ok('test', 'promptpw'), u'1')
        self.assertEqual(self.password_ok('test', 'one'), u'0')
        # The creator prompt names the password.
        res = self.run_detached('mmsitepass', '-c', stdin=b'c\nc\n')
        self.assertIn(u'New list creator password: ', res.err)
        # Help.
        res = self.run_bin('mmsitepass', '-h')
        self.assert_usage(res, 'mmsitepass', rc=0, stream='out')
        self.allow_errors = True
        res = self.run_bin('mmsitepass', '-z', 'x')
        self.assert_usage(res, 'mmsitepass', u'option -z not recognized')

    def password_ok(self, listname, password):
        """1 when the password is accepted as a site administrator
        password for the list (the list's own password included)."""
        res = self._withlist('check_site_password', listname, password)
        return res.out.strip()

    def creator_ok(self, password):
        res = self._withlist('check_creator_password', 'mailman', password)
        return res.out.strip()



class MtaTest(AdminBase):
    def stanza_mask(self):
        return [(r'(?m)^# CREATED: .*$', '# CREATED: <DATE>')]

    def mask(self, text):
        for regex, repl in self.stanza_mask():
            text = re.sub(regex, repl, text)
        return text

    @staticmethod
    def sorted_stanzas(text):
        """The stanzas of lists come in the order of the lists directory:
        sort them (the header stays first)."""
        # (re.split does not split at empty matches on Python 2)
        starts = [m.start() for m in
                  re.finditer(r'(?m)^(?:# STANZA START|## )', text)]
        parts = [text[a:b] for a, b in zip(starts, starts[1:] + [len(text)])]
        return text[:starts[0]] + u''.join(sorted(parts))

    def aliases(self):
        with open(os.path.join(env.VAR, 'data', 'aliases'), 'rb') as f:
            return self.mask(to_text(f.read()))

    def test_genaliases_without_mta(self):
        self.allow_errors = True
        res = self.run_bin('genaliases')
        self.assertEqual(res.rc, 2)
        self.assertTrue(res.err.startswith(USAGE_FIRST['genaliases']))
        self.assertTrue(res.err.rstrip().endswith(
            u"genaliases can't do anything useful with mm_cfg.MTA = None."))
        res = self.run_bin('genaliases', '-h')
        self.assertEqual(res.rc, 0)
        self.assertTrue(res.out.startswith(USAGE_FIRST['genaliases']))

    def use_postfix(self, rc=0):
        """MTA = 'Postfix' with mmtest/fakepostfix.py as postalias and
        postmap; the calls are logged in var/postfix-calls."""
        fake = os.path.join(env.SRC, 'tests', 'mmtest', 'fakepostfix.py')
        self.env['MMTEST_MTA'] = 'Postfix'
        self.env['MMTEST_POSTFIX_ALIAS_CMD'] = '%s %s postalias' % (
            env.PYTHON, fake)
        self.env['MMTEST_POSTFIX_MAP_CMD'] = '%s %s postmap' % (
            env.PYTHON, fake)
        self.env['MMTEST_POSTFIX_LOG'] = os.path.join(env.VAR,
                                                      'postfix-calls')
        if rc:
            self.env['MMTEST_POSTFIX_RC'] = str(rc)

    def postfix_calls(self):
        path = os.path.join(env.VAR, 'postfix-calls')
        if not os.path.exists(path):
            return []
        with io.open(path, encoding='utf-8') as f:
            return [l.replace(env.VAR, u'<VAR>') for l in f.read().split()]

    def test_genaliases_postfix(self):
        self.use_postfix()
        alias_call = [u'postalias', u'<VAR>/data/aliases']
        self.create_list('test', owner=OWNER)
        self.create_list('zebra', owner=OWNER)
        # The Postfix module writes the alias file and runs postalias on it
        # whenever a list is made.
        created = self.aliases()
        self.assertEqual(self.postfix_calls(), alias_call * 2)
        res = self.run_bin('genaliases')
        self.assertEqual((res.rc, res.out, res.err), (0, u'', u''))
        self.assertEqual(self.postfix_calls(), alias_call * 3)
        text = self.aliases()
        self.golden('genaliases_postfix_aliases', self.sorted_stanzas(text))
        # Lists in the file are those of the site; every list has a stanza
        # of ten addresses; creation made the same stanzas.
        stanzas = re.findall(r'# STANZA START: (\S+)', text)
        self.assertEqual(sorted(stanzas), ['mailman', 'test', 'zebra'])
        self.assertEqual(sorted(re.findall(r'# STANZA START: (\S+)', created)),
                         ['test', 'zebra'])
        # The map postalias wrote (0600 here) is made group-writable and
        # world-readable, like the alias file; there is no virtual map.
        for name in ('aliases', 'aliases.db'):
            mode = stat.S_IMODE(os.stat(os.path.join(
                env.VAR, 'data', name)).st_mode)
            self.assertEqual(mode & 0o664, 0o664, name)
        self.assertFalse(os.path.exists(os.path.join(
            env.VAR, 'data', 'virtual-mailman')))
        res = self.run_bin('genaliases', '-q')
        self.assertEqual(res.rc, 0)
        self.assertEqual(self.aliases(), text)
        # rmlist takes the stanza out again.
        res = self.run_bin('rmlist', 'zebra')
        self.assertEqual(res.rc, 0)
        self.assertEqual(sorted(re.findall(
            r'# STANZA START: (\S+)', self.aliases())), ['mailman', 'test'])
        self.assertEqual(self.postfix_calls(), alias_call * 5)

    def test_genaliases_postfix_command_fails(self):
        self.allow_errors = True
        self.create_list('test', owner=OWNER)
        self.use_postfix(rc=1)
        res = self.run_bin('genaliases')
        # The failure is not caught: a traceback and a logged error.
        self.assertEqual(res.rc, 1)
        self.assertIn(u'RuntimeError: command failed: ', res.err)
        self.assertIn(u'(status: 1, Operation not permitted)', res.err)
        self.assertIn(u'command failed: ', self.log('error'))
        self.assertEqual(self.postfix_calls(),
                         [u'postalias', u'<VAR>/data/aliases'])

    def test_genaliases_manual(self):
        self.env['MMTEST_MTA'] = 'Manual'
        res = self.run_ok('newlist', '-q', 'test', OWNER, 'pw')
        self.golden('newlist_manual', res.out)
        res = self.run_ok('genaliases')
        self.golden('genaliases_manual', self.sorted_stanzas(res.out))
        res = self.run_ok('genaliases', '-q')
        self.assertIn(u'## mailman mailing list', res.out)
        res = self.run_ok('rmlist', 'test')
        self.golden('rmlist_manual', res.out)
        self.assertFalse(os.path.exists(os.path.join(
            env.VAR, 'data', 'aliases')))



class InfoToolsTest(AdminBase):
    def test_version_and_mailman_config(self):
        res = self.run_ok('version')
        self.assertTrue(re.match(r'^Using Mailman version: 2\.1\.\d+\n$',
                                 res.out), res.out)
        res = self.run_ok('mailman-config')
        masked = re.sub(r'(?m)^Build Date:.*$', 'Build Date:      <DATE>',
                        res.out)
        # (configure picks the wrapper groups from the groups that exist on
        # the build machine)
        masked = re.sub(r'(?m)^(mailman_user|mailman_group|mail_group|'
                        r'cgi_group):( +).*$', r'\1:\2<NAME>', masked)
        masked = re.sub(r'--with-python=\S+', '--with-python=<PYTHON>', masked)
        masked = re.sub(r'--with-username=\S+ --with-groupname=\S+',
                        '--with-username=<NAME> --with-groupname=<NAME>',
                        masked)
        masked = re.sub(r'Mailman version: \S+', 'Mailman version: <VER>',
                        masked)
        self.golden('mailman_config', masked)
        self.assertEqual(res.rc, 0)
        self.assertIn(u'prefix:          %s\n' % env.PREFIX, res.out)
        self.assertIn(u'var_prefix:      %s\n' % env.VAR, res.out)

    def test_update_on_fresh_install(self):
        data = os.path.join(env.VAR, 'data', 'last_mailman_version')
        with io.open(data, encoding='ascii') as f:
            version = f.read().strip()
        res = self.run_ok('update')
        self.assertEqual(res.out, u'No updates are necessary.\n')
        # -f forces the upgrade steps, for the site list as well.
        res = self.run_ok('update', '-f')
        self.assertEqual(res.rc, 0)
        self.golden('update_force', res.out.replace(version, '<VERSION>'))
        with io.open(data, encoding='ascii') as f:
            self.assertEqual(f.read().strip(), version)
        # A list made later is updated too.
        self.create_list('test', owner=OWNER)
        res = self.run_ok('update', '-f')
        self.assertIn(u'Updating mailing list: test', res.out)
        res = self.run_bin('update', '-h')
        self.assertEqual(res.rc, 0)
        self.assertTrue(res.out.startswith(u'Perform all necessary '
                                           u'upgrades.'))
        res = self.run_bin('update', '-x')
        self.assertEqual(res.rc, 1)
        self.assertTrue(res.err.rstrip().endswith(
            u'option -x not recognized'))

    @unittest.expectedFailure
    def test_transcheck_unknown_language_is_reported(self):
        # See KNOWN-BUGS: transcheck crashes on an unknown language.
        res = self.run_cmd([env.bin_path('transcheck'), 'xx'],
                           cwd=env.PREFIX)
        self.assertNotIn(u'Traceback', res.err)

    def test_transcheck(self):
        # It reads templates/ and messages/ relative to the current
        # directory.
        res = self.run_cmd([env.bin_path('transcheck'), 'pt_BR'],
                           cwd=env.PREFIX)
        self.assertEqual(res.rc, 0, res.err)
        out = self.lines(res)
        interesting = sorted(l for l in out if u' checking ' not in l)
        self.golden('transcheck_pt_BR', u'\n'.join(interesting) + u'\n')
        self.assertTrue(any(l.startswith(u'PO   checking messages/pt_BR/'
                                         u'LC_MESSAGES/mailman.po')
                            for l in out))
        self.assertTrue(any(l.startswith(u'TXT  checking templates/pt_BR/')
                            for l in out))
        res = self.run_cmd([env.bin_path('transcheck'), '-q', 'pt_BR'],
                           cwd=env.PREFIX)
        self.assertEqual(res.out.splitlines()[-1], u'1 warnings in 1 files')
        res = self.run_cmd([env.bin_path('transcheck'), '-q', 'de'],
                           cwd=env.PREFIX)
        self.assertEqual(res.out, u'0 warnings in 0 files\n')
        # Usage mistakes.
        self.allow_errors = True
        res = self.run_cmd([env.bin_path('transcheck')], cwd=env.PREFIX)
        self.assertEqual(res.rc, 1)
        self.assertIn(USAGE_FIRST['transcheck'], res.err)
        # An unknown language (or running from another directory): the
        # message is followed by a traceback (see KNOWN-BUGS, entry
        # 'transcheck crashes on an unknown language').
        res = self.run_cmd([env.bin_path('transcheck'), 'xx'], cwd=self.tmpdir)
        self.assertEqual(res.rc, 1)
        self.assertIn(u"can't open templates/xx/", res.out)
        self.assertIn(u'UnboundLocalError', res.err)



class QueueToolsTest(AdminBase):
    def test_inject_queues(self):
        self.create_list('test', owner=OWNER)
        self.subscribe('test', A)
        self.subscribe('test', 'b@example.com')
        self.drain()      # makes all the queue directories
        msgfile = self.write('m.txt', self.make_message(sender=A))
        # From a file; the message lands in the incoming queue.
        res = self.run_ok('inject', '-l', 'test', msgfile)
        self.assertEqual(res.out, u'')
        self.assertEqual(len(self.queue('in')), 1)
        # From stdin, to a named queue.
        res = self.run_ok('inject', '--listname=test', '--queue=virgin',
                          stdin=self.make_message(sender=A))
        self.assertEqual(len(self.queue('virgin')), 1)
        # What was queued, with show_qfiles; the name masked.
        qfile = os.path.join(env.VAR, 'qfiles', 'in', self.queue('in')[0])
        res = self.run_ok('show_qfiles', qfile)
        self.golden('show_qfiles', re.sub(TIMESTAMP[0], TIMESTAMP[1],
                                          res.out))
        res = self.run_ok('show_qfiles', '-q', qfile)
        self.assertNotIn(u'====>', res.out)
        self.assertIn(u'\nFrom: a@example.com\n', res.out)
        self.assertTrue(res.out.startswith(u'Content-Type: '), res.out)
        # The injected message is posted as any other.
        self.drain()
        self.assertEqual(sorted(r for m in self.delivered()
                                for r in m.rcpttos),
                         [A, 'b@example.com'])
        self.smtp.clear()
        self.assertEqual(self.queue('in'), [])
        # Mistakes.
        self.allow_errors = True
        res = self.run_bin('inject', '-l', 'nosuch', msgfile)
        self.assert_usage(res, 'inject', u'No such list: nosuch')
        res = self.run_bin('inject', msgfile)
        self.assert_usage(res, 'inject', u'A list name is required')
        res = self.run_bin('inject', '-l', 'test', '-q', 'nosuchqueue',
                           msgfile)
        self.assert_usage(res, 'inject', u'Bad queue directory: %s' %
                          os.path.join(env.VAR, 'qfiles', 'nosuchqueue'))
        res = self.run_bin('inject', '-l', 'test',
                           os.path.join(self.tmpdir, 'missing'))
        self.assertNotEqual(res.rc, 0)
        self.assertIn(u'IOError: [Errno 2] No such file or directory',
                      res.err)
        res = self.run_bin('inject', '-h')
        self.assert_usage(res, 'inject', rc=0, stream='out')
        self.assert_usage(self.run_bin('show_qfiles'), 'show_qfiles',
                          u'Not enough arguments')
        res = self.run_bin('show_qfiles', os.path.join(self.tmpdir, 'no'))
        self.assertNotEqual(res.rc, 0)
        self.assertIn(u'IOError', res.err)
        self.assertEqual(self.run_bin('show_qfiles', '-h').rc, 0)
        self.assertEqual(self.run_bin('show_qfiles', '-h').out[:20],
                         USAGE_FIRST['show_qfiles'][:20])
        self.assertEqual(self.smtp.messages, [])

    def test_discard(self):
        self.create_list('test', owner=OWNER)
        self.post_nonmember('test', 'one@example.com')
        self.post_nonmember('test', 'two@example.com')
        held = self.held_files()
        self.assertEqual(sorted(h for h in held if h.endswith('.pck')),
                         ['heldmsg-test-1.pck', 'heldmsg-test-2.pck'])
        self.smtp.clear()
        paths = [os.path.join(env.VAR, 'data', h) for h in held
                 if h.endswith('.pck')]
        # Held messages are discarded by naming their files.
        res = self.run_ok('discard', paths[0])
        self.assertEqual(res.out, u'Discarded held msg #1 for list test\n')
        self.assertEqual(sorted(h for h in self.held_files()
                                if h.endswith('.pck')),
                         ['heldmsg-test-2.pck'])
        res = self.run_ok('discard', '-q', paths[1])
        self.assertEqual(res.out, u'')
        self.assertEqual(self.held_files(), [])
        # No mail goes to the poster or anybody else.
        self.drain()
        self.assertEqual(self.delivered(), [])
        # Things that are not held messages are skipped with a notice, an
        # id that is not held is an error.
        res = self.run_bin('discard', os.path.join(self.tmpdir, 'x.txt'))
        self.assertEqual((res.rc, res.out, res.err),
                         (0, u'', u'Ignoring non-held message: %s\n' %
                          os.path.join(self.tmpdir, 'x.txt')))
        self.assertEqual(self.run_ok('discard').out, u'Nothing to do.\n')
        self.allow_errors = True
        res = self.run_bin('discard', os.path.join(
            env.VAR, 'data', 'heldmsg-test-9.pck'))
        self.assertNotEqual(res.rc, 0)
        self.assertTrue(res.err.rstrip().endswith(u'KeyError: 9'), res.err)
        res = self.run_bin('discard', '-h')
        self.assertEqual(res.rc, 0)
        self.assertTrue(res.out.startswith(u'Discard held messages.'))

    def test_qrunner_list_and_once(self):
        res = self.run_ok('qrunner', '-l')
        self.golden('qrunner_list', res.out)
        self.create_list('test', owner=OWNER)
        self.subscribe('test', A)
        raw = self.make_message(sender=A)
        self.assert_ok(self.post('test', raw))
        # The message is in the incoming queue, and one pass of the right
        # runner takes it on to the next queue.
        self.assertEqual(len(self.queue('in')), 1)
        res = self.run_ok('qrunner', '-r', 'Incoming', '-o')
        self.assertEqual(res.out, u'')
        self.assertEqual(self.queue('in'), [])
        self.assertTrue(self.queue('out') or self.queue('archive') or
                        self.queue('news'), os.listdir(os.path.join(
                            env.VAR, 'qfiles')))
        self.assertEqual(self.delivered(), [])
        # A runner for another queue leaves it alone.
        before = self.queue('out')
        self.assertTrue(before)
        res = self.run_ok('qrunner', '-r', 'Bounce', '-o')
        self.assertEqual(self.queue('out'), before)
        self.assertEqual(self.delivered(), [])
        # Slices: with 2 slices, both are needed to take everything.
        res = self.run_ok('qrunner', '-r', 'Outgoing:0:2', '-r',
                          'Outgoing:1:2', '-o', '-v')
        self.assertEqual(self.queue('out'), [])
        self.assertEqual([m.rcpttos for m in self.delivered()], [[A]])
        self.smtp.clear()
        # The runner names are case sensitive and checked.
        self.allow_errors = True
        res = self.run_bin('qrunner', '-r', 'Bogus', '-o')
        self.assertEqual(res.rc, 1)
        self.assertTrue(res.err.rstrip().endswith(
            u'No module named BogusRunner'))
        res = self.run_bin('qrunner', '-o')
        self.assert_usage(res, 'qrunner', u'No runner name given.')
        # (a slice beyond the range is not checked; it just runs)
        res = self.run_bin('qrunner', '-r', 'Incoming:3:2', '-o')
        self.assertEqual(res.rc, 0)
        res = self.run_bin('qrunner', '-h')
        self.assert_usage(res, 'qrunner', rc=0, stream='out')



class MailmanctlTest(AdminBase):
    def processes(self):
        """{pid: argv} of the running qrunner processes of this install."""
        found = {}
        qrunner = to_bytes(env.bin_path('qrunner'))
        for name in os.listdir('/proc'):
            if not name.isdigit():
                continue
            try:
                with open('/proc/%s/cmdline' % name, 'rb') as f:
                    argv = f.read().split(b'\0')
            except (IOError, OSError):
                continue
            if qrunner in argv:
                found[int(name)] = [to_text(a) for a in argv if a]
        return found

    def master_pid(self):
        path = os.path.join(env.VAR, 'data', 'master-qrunner.pid')
        try:
            with open(path) as f:
                return int(f.read().strip())
        except (IOError, OSError, ValueError):
            return None

    def alive(self, pid):
        try:
            os.kill(pid, 0)
        except OSError:
            return False
        # A zombie child of this test is not alive either.
        try:
            with open('/proc/%d/stat' % pid) as f:
                return f.read().split(')')[-1].split()[0] != 'Z'
        except (IOError, OSError):
            return False

    def wait_for(self, what, func, timeout=30):
        deadline = time.time() + timeout
        while True:
            value = func()
            if value:
                return value
            if time.time() > deadline:
                self.fail('timeout (%ds) waiting for %s; qrunner processes: '
                          '%r' % (timeout, what, sorted(
                              self.processes().values())))
            time.sleep(0.1)

    def cleanup_daemons(self):
        """Stop the master qrunner whatever the test did; kill what is
        left (nothing may outlive the test)."""
        master = self.master_pid()
        if master is not None or self.processes():
            self.run_bin('mailmanctl', '-q', 'stop')
            deadline = time.time() + 15
            while time.time() < deadline and (
                    self.processes() or (master and self.alive(master))):
                time.sleep(0.1)
        left = list(self.processes())
        if master and self.alive(master):
            left.append(master)
        for pid in left:
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass
        deadline = time.time() + 10
        while time.time() < deadline and any(self.alive(p) for p in left):
            time.sleep(0.05)

    def runner_names(self):
        res = self.run_ok('qrunner', '-l')
        return [l.split()[0] for l in self.lines(res)
                if not l.startswith(u'All')]

    def runner_set(self, procs):
        return sorted(a[2] for a in procs.values() if len(a) > 3)

    def test_mailmanctl_start_stop(self):
        self.addCleanup(self.cleanup_daemons)
        self.create_list('test', owner=OWNER)
        self.subscribe('test', A)
        names = self.runner_names()
        self.assertEqual(len(names), 8)

        # Not running.
        self.assertEqual(self.processes(), {})
        self.assertIsNone(self.master_pid())

        # Start: the master and one process per queue.
        res = self.run_bin('mailmanctl', 'start')
        self.assertEqual((res.rc, res.out, res.err),
                         (0, u"Starting Mailman's master qrunner.\n", u''))
        master = self.wait_for('the pid file', self.master_pid)
        expected = sorted('--runner=%sRunner:0:1' % n for n in names)
        procs = self.wait_for(
            'the qrunners', lambda: (lambda p: p if len(p) == 8 and
                                     self.runner_set(p) == expected
                                     else None)(self.processes()))
        self.assertEqual(sorted(a[-1] for a in procs.values()), ['-s'] * 8)
        self.assertTrue(self.alive(master))
        self.assertNotIn(master, procs)
        for pid in procs:
            self.assertEqual(self.parent(pid), master)

        # Starting again is refused.
        res = self.run_bin('mailmanctl', 'start')
        self.assertEqual(res.rc, 0)
        self.assertEqual(res.out, u'')
        self.assertIn(u'another\nmaster qrunner is already running.',
                      res.err)
        self.assertEqual(self.master_pid(), master)
        self.assertEqual(set(self.processes()), set(procs))
        # (what the tool prints on stderr is logged in logs/error as well)
        self.allow_errors = True
        self.assertIn(u'master qrunner is already running.',
                      self.log('error'))

        # The daemons deliver mail without anybody running the queues.
        self.assert_ok(self.post('test', self.make_message(sender=A)))
        msgs = self.wait_for('the delivery',
                             lambda: list(self.smtp.messages))
        self.assertEqual([m.rcpttos for m in msgs], [[A]])
        self.wait_for('empty queues', lambda: not self._busy_queues())
        self.smtp.clear()

        # reopen: the master and its children close and reopen the logs.
        res = self.run_bin('mailmanctl', 'reopen')
        self.assertEqual((res.rc, res.out), (0, u'Re-opening all log files\n'))
        self.wait_for('the log message', lambda:
                      u'Master watcher caught SIGHUP.  Re-opening log files.'
                      in self.log('qrunner'))
        self.assertEqual(set(self.processes()), set(procs))
        self.assertEqual(self.master_pid(), master)

        # restart: new qrunner processes under the same master.
        res = self.run_bin('mailmanctl', 'restart')
        self.assertEqual((res.rc, res.out),
                         (0, u"Restarting Mailman's master qrunner\n"))

        def restarted():
            now = self.processes()
            if len(now) == 8 and not set(now) & set(procs) and \
                    self.runner_set(now) == expected:
                return now
        newprocs = self.wait_for('the restarted qrunners', restarted)
        self.assertEqual(self.master_pid(), master)
        self.assertTrue(self.alive(master))
        self.assertIn(u'Master watcher caught SIGINT.  Restarting.',
                      self.log('qrunner'))
        # ...and they work.
        self.assert_ok(self.post('test', self.make_message(sender=A)))
        msgs = self.wait_for('the delivery after restart',
                             lambda: list(self.smtp.messages))
        self.assertEqual([m.rcpttos for m in msgs], [[A]])
        self.wait_for('empty queues', lambda: not self._busy_queues())
        self.smtp.clear()

        # stop: everything exits.
        res = self.run_bin('mailmanctl', 'stop')
        self.assertEqual((res.rc, res.out),
                         (0, u"Shutting down Mailman's master qrunner\n"))
        self.wait_for('all processes to exit', lambda: not self.processes()
                      and not self.alive(master))
        self.assertIn(u'Master watcher caught SIGTERM.  Exiting.',
                      self.log('qrunner'))
        self.assertFalse(os.path.exists(os.path.join(
            env.VAR, 'locks', 'master-qrunner.lock')))
        self.assertNotIn(u'Traceback', self.log('error'))
        # Stopping what is not running: the stale pid file is dealt with.
        self.assertEqual(self.master_pid(), master)
        self.coverage_of_daemons(master, list(procs) + list(newprocs))
        res = self.run_bin('mailmanctl', 'stop')
        self.assertEqual(res.rc, 0)
        self.assertIn(u'No child with pid: %d' % master, res.err)
        self.assertIn(u'Stale pid file removed.', res.err)
        self.assertIsNone(self.master_pid())
        res = self.run_bin('mailmanctl', 'stop')
        self.assertIn(u'PID unreadable in: ', res.err)
        self.assertIn(u'Is qrunner even running?', res.err)

    def parent(self, pid):
        with open('/proc/%d/stat' % pid) as f:
            return int(f.read().split(')')[-1].split()[1])

    def coverage_of_daemons(self, master, pids):
        """When the run records coverage, every daemon that was stopped
        (SIGTERM, not SIGKILL) has written its counts."""
        covdir = os.environ.get('MMTEST_COVERAGE_DIR')
        if not covdir:
            return
        for pid in [master] + pids:
            def written(pid=pid):
                prefix = 'cov-%d-' % pid
                return [f for f in os.listdir(covdir)
                        if f.startswith(prefix) and f.endswith('.pickle')]
            self.wait_for('the coverage counts of pid %d' % pid, written,
                          timeout=10)

    def test_mailmanctl_usage_and_errors(self):
        self.allow_errors = True
        res = self.run_bin('mailmanctl')
        self.assert_usage(res, 'mailmanctl', u'No command given.')
        res = self.run_bin('mailmanctl', 'start', 'stop')
        self.assert_usage(res, 'mailmanctl', u'Bad command: start, stop')
        res = self.run_bin('mailmanctl', '-h')
        self.assert_usage(res, 'mailmanctl', rc=0, stream='out')
        # -u: no check of the user, a warning instead.
        res = self.run_bin('mailmanctl', '-u', 'reopen')
        self.assertEqual(res.out, u'Warning!  You may encounter permission '
                         u'problems.\nRe-opening all log files\n')
        self.assertIn(u'Is qrunner even running?', res.err)
        res = self.run_bin('mailmanctl', 'nonsense')
        self.assertEqual(res.rc, 0)
        self.assertEqual(self.processes(), {})
        # Without the site list nothing starts.
        self.assert_ok(self.run_bin('rmlist', '-a', 'mailman'))
        res = self.run_bin('mailmanctl', 'start')
        self.assertEqual((res.rc, res.out, res.err),
                         (1, u'', u'Site list is missing: mailman\n'))
        self.assertIn(u'Site list is missing: mailman',
                      self.log('error'))
        self.assertEqual(self.processes(), {})
        self.assertIsNone(self.master_pid())

    # -- the master lock, crashed runners, signals --------------------------

    LOCK = os.path.join(env.VAR, 'locks', 'master-qrunner')

    def make_master_lock(self, host, pid):
        """A master lock as a master on ``host`` with ``pid`` leaves it: the
        claim file <lock>.<host>.<pid> holding its own path, linked as the
        lock, which expires in a day (so that LockFile does not break it
        by itself)."""
        claim = '%s.%s.%d' % (self.LOCK, host, pid)
        with open(claim, 'w') as f:
            f.write(claim)
        os.link(claim, self.LOCK)
        future = time.time() + 86400
        os.utime(self.LOCK, (future, future))
        return claim

    def dead_pid(self):
        p = subprocess.Popen(['true'])
        p.wait()
        return p.pid

    def wait_for_runner(self, name, other_than=()):
        """Pid of the running qrunner for queue ``name`` (not one of
        ``other_than``)."""
        arg = '--runner=%sRunner:0:1' % name

        def find():
            for pid, argv in self.processes().items():
                if arg in argv and pid not in other_than and \
                        self.alive(pid):
                    return pid
        return self.wait_for('the %s runner' % name, find)

    def test_mailmanctl_stale_lock(self):
        self.addCleanup(self.cleanup_daemons)
        self.allow_errors = True    # mailmanctl's stderr is logged
        claim = self.make_master_lock(socket.gethostname(), self.dead_pid())
        res = self.run_bin('mailmanctl', 'start')
        self.assertEqual((res.rc, res.out), (0, u''))
        self.assertEqual(res.err, u'The master qrunner lock could not be '
                         u'acquired.  It appears as though there is\na stale '
                         u'master qrunner lock.  Try re-running mailmanctl '
                         u'with the -s flag.\n\n')
        self.assertEqual(self.processes(), {})
        self.assertTrue(os.path.exists(claim))
        # -s removes it and starts.
        res = self.run_bin('mailmanctl', '-s', 'start')
        self.assertEqual((res.rc, res.out, res.err),
                         (0, u"Starting Mailman's master qrunner.\n", u''))
        self.assertFalse(os.path.exists(claim))
        master = self.wait_for('the pid file', self.master_pid)
        self.wait_for('the qrunners', lambda: len(self.processes()) == 8)
        # The lock now names the new master.
        with open(self.LOCK) as f:
            self.assertTrue(f.read().endswith('.%d' % master))

    def test_mailmanctl_lock_of_another_host(self):
        self.allow_errors = True
        claim = self.make_master_lock('elsewhere.example.com', 12345)
        expected = (
            u'The master qrunner lock could not be acquired, because it '
            u'appears as if some\nprocess on some other host may have '
            u"acquired it.  We can't test for stale\nlocks across host "
            u"boundaries, so you'll have to do this manually.  Or, if you\n"
            u'know the lock is stale, re-run mailmanctl with the -s flag.\n'
            u'\nLock file: %s\nLock host: elsewhere.example.com\n\n'
            u'Exiting.\n' % self.LOCK)
        # -s does not help across hosts.
        for args in (['start'], ['-s', 'start']):
            res = self.run_bin('mailmanctl', *args)
            self.assertEqual((res.rc, res.out, res.err), (0, u'', expected))
            self.assertEqual(self.processes(), {})
        self.assertTrue(os.path.exists(claim))

    def kill_runner(self, name, sig, restarted, seen=()):
        """Send ``sig`` to the runner of queue ``name`` (not one of the
        dead pids ``seen``); returns its pid, and the pid of the new one if
        ``restarted``."""
        pid = self.wait_for_runner(name, seen)
        os.kill(pid, sig)
        self.wait_for('pid %d to exit' % pid, lambda: not self.alive(pid))
        if not restarted:
            return pid, None
        return pid, self.wait_for_runner(name, list(seen) + [pid])

    def exit_line(self, pid, sig, sts, name, restarting):
        return (u'Master qrunner detected subprocess exit\n(pid: %d, sig: '
                u'%s, sts: %s, class: %sRunner, slice: 1/1) %s\n' % (
                    pid, sig, sts, name, restarting))

    def test_mailmanctl_restarts_runners(self):
        self.addCleanup(self.cleanup_daemons)
        res = self.run_bin('mailmanctl', '-q', 'start')
        self.assertEqual((res.rc, res.out, res.err), (0, u'', u''))
        master = self.wait_for('the pid file', self.master_pid)
        self.wait_for('the qrunners', lambda: len(self.processes()) == 8)
        # A runner that crashes is restarted ...
        old, new = self.kill_runner('Incoming', signal.SIGKILL, True)
        self.wait_for('the log line', lambda: self.exit_line(
            old, 9, None, 'Incoming', u'[restarting]') in self.log('qrunner'))
        # ... ten times; the eleventh time it is left dead.
        dead = [old]
        for i in range(9):
            old, new = self.kill_runner('Incoming', signal.SIGKILL, True,
                                        seen=dead)
            dead.append(old)
        old, _ = self.kill_runner('Incoming', signal.SIGKILL, False,
                                  seen=dead)
        self.wait_for('the limit', lambda: (
            u'Qrunner IncomingRunner reached maximum restart limit of 10, '
            u'not restarting.\n') in self.log('qrunner'))
        time.sleep(0.5)
        self.assertNotIn(u'--runner=IncomingRunner:0:1', [
            a for argv in self.processes().values() for a in argv])
        # A runner stopped with SIGINT is restarted (without counting it),
        # one stopped with SIGTERM is not.
        old, new = self.kill_runner('Arch', signal.SIGINT, True)
        self.wait_for('the log line', lambda: self.exit_line(
            old, None, 2, 'Arch', u'[restarting]') in self.log('qrunner'))
        old, _ = self.kill_runner('News', signal.SIGTERM, False)
        self.wait_for('the log line', lambda: self.exit_line(
            old, None, 15, 'News', u'') in self.log('qrunner'))
        self.assertEqual(len(self.processes()), 6)
        # SIGALRM, sent once a day, makes the master refresh its lock.
        soon = time.time() + 60
        os.utime(self.LOCK, (soon, soon))
        os.kill(master, signal.SIGALRM)
        self.wait_for('the refreshed lock', lambda: os.stat(
            self.LOCK).st_mtime > time.time() + 86400)
        self.assertTrue(self.alive(master))
        # -q: the commands print nothing.
        before = set(self.processes())
        for command in ('reopen', 'restart', 'stop'):
            res = self.run_bin('mailmanctl', '-q', command)
            self.assertEqual((res.rc, res.out, res.err), (0, u'', u''))
            if command == 'restart':
                # The master restarts each runner when it has reaped it;
                # one it reaps after it has passed SIGTERM on to its
                # runners would be started anew and keep it running, so
                # stop only once the restart is over.
                self.wait_for('the restarted qrunners', lambda: (
                    lambda now: len(now) == 6 and not now & before)(
                        set(self.processes())))
        self.wait_for('all processes to exit', lambda: not self.processes()
                      and not self.alive(master))

    def test_mailmanctl_no_restart(self):
        self.addCleanup(self.cleanup_daemons)
        res = self.run_bin('mailmanctl', '-n', 'start')
        self.assertEqual(res.rc, 0)
        master = self.wait_for('the pid file', self.master_pid)
        self.wait_for('the qrunners', lambda: len(self.processes()) == 8)
        old, _ = self.kill_runner('Incoming', signal.SIGKILL, False)
        self.wait_for('the log line', lambda: self.exit_line(
            old, 9, None, 'Incoming', u'') in self.log('qrunner'))
        time.sleep(0.5)
        self.assertEqual(len(self.processes()), 7)
        # Without runners the master exits and gives up the lock; its pid
        # file is left behind.
        for pid in self.processes():
            os.kill(pid, signal.SIGKILL)
        self.wait_for('the master to exit', lambda: not self.alive(master))
        self.assertFalse(os.path.exists(self.LOCK))
        self.assertEqual(self.master_pid(), master)

    @unittest.skipIf(os.geteuid() == 0, 'root passes the user check')
    def test_mailmanctl_user_check(self):
        self.allow_errors = True
        self.env['MMTEST_MAILMAN_USER'] = 'root'
        res = self.run_bin('mailmanctl', 'start')
        self.assert_usage(res, 'mailmanctl', u'Run this program as root or '
                          u'as the root user, or use -u.')
        res = self.run_bin('mailmanctl', '--bogus')
        self.assert_usage(res, 'mailmanctl', u'option --bogus not recognized')


if __name__ == '__main__':
    unittest.main()
