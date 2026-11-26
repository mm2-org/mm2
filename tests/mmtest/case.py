"""MailmanTestCase: base class for black-box tests of the installed Mailman.

Everything goes through subprocesses and files on disk; Mailman itself is
never imported here.
"""
from __future__ import print_function

import collections
import io
import os
import re
import subprocess
import tempfile
import unittest

from mmtest import env
from mmtest.env import PYTHON
from mmtest.compat import to_bytes, to_text
from mmtest.smtpsink import SMTPSink

Result = collections.namedtuple('Result', 'rc out err out_bytes')



class MailmanTestCase(unittest.TestCase):
    allow_errors = False

    def setUp(self):
        env.reset_var()
        self.smtp = SMTPSink()
        port = self.smtp.start()
        self.addCleanup(self._stop_sink)
        self.env = dict(os.environ)
        self.env['MMTEST_SMTP_PORT'] = str(port)

    def _stop_sink(self):
        if self.smtp is not None:
            self.smtp.stop()
            self.smtp = None

    def tearDown(self):
        # The sink itself is stopped by a cleanup, which runs even when
        # this method fails.
        if not self.allow_errors:
            content = self.log('error')
            if content:
                self.fail('var/logs/error is not empty:\n' + content)

    # -- running commands -------------------------------------------------

    def run_cmd(self, argv, stdin=None, env=None, cwd=None):
        p = subprocess.Popen(
            [PYTHON] +
            list(argv),
            stdin=subprocess.PIPE if stdin is not None else None,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            env=self.env if env is None else env, cwd=cwd)
        out, err = p.communicate(stdin)
        return Result(p.returncode, to_text(out, errors='replace'),
                      to_text(err, errors='replace'), out)

    def run_bin(self, name, *args, **kw):
        return self.run_cmd([env.bin_path(name)] + list(args), **kw)

    def run_cron(self, name, *args, **kw):
        return self.run_cmd([env.cron_path(name)] + list(args), **kw)

    def run_script(self, name, *args, **kw):
        return self.run_cmd([env.script_path(name)] + list(args), **kw)

    def assert_ok(self, result):
        if result.rc != 0:
            self.fail('command failed with rc=%s\nstdout:\n%s\nstderr:\n%s' %
                      (result.rc, result.out, result.err))

    # -- list helpers -----------------------------------------------------

    def create_list(self, name='test', owner='owner@example.com',
                    password='adminpw', language='en', **attrs):
        self.assert_ok(self.run_bin(
            'newlist', '-q', '-l', language, name, owner, password))
        if attrs:
            self.configure(name, **attrs)
        # newlist mails the owner; that is not what the test is about.
        self.smtp.clear()
        return name

    def configure(self, listname, **attrs):
        """Set list attributes (text values as unicode) with
        bin/config_list -i."""
        lines = [u'# -*- coding: utf-8 -*-']
        for key in sorted(attrs):
            lines.append(u'%s = %s' % (key, repr(attrs[key])))
        fd, path = tempfile.mkstemp(suffix='.py')
        try:
            with os.fdopen(fd, 'wb') as f:
                f.write(to_bytes(u'\n'.join(lines) + u'\n'))
            self.assert_ok(self.run_bin('config_list', '-i', path, listname))
        finally:
            os.remove(path)

    def subscribe(self, listname, *addresses, **kw):
        digest = kw.pop('digest', False)
        realnames = kw.pop('realnames', None) or {}
        # add_members stores the names as the bytes it reads, so they must
        # be in the list's charset to display properly.
        charset = kw.pop('charset', 'utf-8')
        assert not kw, 'unexpected arguments: %r' % (kw,)
        lines = []
        for addr in addresses:
            if addr in realnames:
                lines.append(u'%s <%s>' % (to_text(realnames[addr]), addr))
            else:
                lines.append(to_text(addr))
        # add_members cannot read both files from stdin: one kind per call.
        args = ['-d' if digest else '-r', '-']
        args += ['-w', 'n', '-a', 'n', listname]
        data = (u'\n'.join(lines) + u'\n').encode(charset)
        self.assert_ok(self.run_bin('add_members', *args, stdin=data))

    def _withlist(self, func, listname, *args):
        """Run mmtest.wltools.<func> inside bin/withlist."""
        env = dict(self.env)
        tests_dir = os.path.dirname(os.path.dirname(
            os.path.abspath(__file__)))
        env['PYTHONPATH'] = os.pathsep.join(
            [tests_dir] + ([env['PYTHONPATH']] if env.get('PYTHONPATH')
                           else []))
        res = self.run_bin(
            'withlist', '-l', '-q', '-r', 'mmtest.wltools.' + func,
            listname, *args, env=env)
        self.assert_ok(res)
        return res

    def set_member_option(self, listname, address, option, value=1):
        """Set a per-member flag ('Moderate', 'AcknowledgePosts',
        'DontReceiveOwnPosts', ...) through bin/withlist; no command line
        tool does this.  The helper runs in the withlist subprocess."""
        self._withlist('set_member_option', listname, address, option,
                       str(int(value)))

    def set_delivery_status(self, listname, address, status):
        """Set a member's delivery status to ENABLED, BYUSER, BYADMIN,
        BYBOUNCE or UNKNOWN through bin/withlist."""
        self._withlist('set_delivery_status', listname, address, status)

    def add_raw_member(self, listname, address, digest=False, text=False):
        """Put an address into the member dictionaries without the checks
        of the subscription code: an invalid address, or (``text``) one
        stored as a unicode object (``address`` is encoded as UTF-8 on the
        way to the withlist subprocess)."""
        self._withlist('add_raw_member', listname, to_bytes(address),
                       str(int(digest)), str(int(text)))

    def set_member_password(self, listname, address, password):
        """Give a member a known password (add_members makes random ones)
        through bin/withlist."""
        self._withlist('set_member_password', listname, address, password)

    def remove_member_password(self, listname, address):
        """Make a member password-less through bin/withlist."""
        self._withlist('remove_member_password', listname, address)

    def age_bounce_info(self, listname, address, days):
        """Make the member's last recorded bounce ``days`` days old through
        bin/withlist, instead of waiting for time to pass."""
        self._withlist('age_bounce_info', listname, address, str(int(days)))

    def age_requests(self, listname, days):
        """Make the list's held messages and pending subscriptions ``days``
        days old through bin/withlist."""
        self._withlist('age_requests', listname, str(int(days)))

    def set_member_topics(self, listname, address, *topics):
        """Set the topics a member is interested in (names of the list's
        topics); no command line tool does this."""
        self._withlist('set_member_topics', listname, address,
                       ','.join(topics))

    def member_info(self, listname, address):
        """What the list stores about a member, as a dict of text values:
        ``options`` (comma separated names of the member's option
        flags that are set), ``delivery`` (ENABLED, BYUSER, ...),
        ``language``, ``topics`` (comma separated), ``name_type`` and
        ``name_hex`` (see mmtest.wltools.member_info).  Read through
        bin/withlist."""
        res = self._withlist('member_info', listname, address)
        info = {}
        for line in res.out.splitlines():
            if '=' in line:
                key, value = line.split('=', 1)
                info[key] = value
        return info

    def list_config(self, listname):
        res = self.run_bin('config_list', '-o', '-', listname)
        self.assert_ok(res)
        ns = {}
        # Compile bytes so that a coding cookie in the output is honoured.
        data = res.out_bytes
        try:
            code = compile(data, '<config_list %s>' % listname, 'exec')
        except SyntaxError:
            # For a Japanese list config_list declares euc-jp but writes its
            # header comment in UTF-8 (see KNOWN-BUGS, entry
            # 'config_list -o writes a header in another charset than it
            # declares').  Read the file as bytes: Python 2 keeps the
            # values of byte string literals as they are.
            data = re.sub(br'(coding[:=]\s*)[-\w.]+', br'\1latin-1', data,
                          count=1)
            code = compile(data, '<config_list %s>' % listname, 'exec')
        exec(code, ns)
        return dict((k, v) for k, v in ns.items() if not k.startswith('__'))

    def list_state(self, listname, *keys):
        """Integer attributes of a list that config_list does not export
        (``volume``, ``next_digest_number``, ...), read from config.pck with
        bin/dumpdb.  Returns a tuple in the order of ``keys``."""
        path = os.path.join(env.VAR, 'lists', listname, 'config.pck')
        res = self.run_bin('dumpdb', path)
        self.assert_ok(res)
        values = []
        for key in keys:
            found = re.findall(r"^\s*'%s': (-?\d+),?$" % re.escape(key),
                               res.out, re.M)
            self.assertEqual(len(found), 1, '%s in %s' % (key, path))
            values.append(int(found[0]))
        return tuple(values)

    def members(self, listname, kind='all'):
        args = {'all': [], 'regular': ['-r'], 'digest': ['-d']}[kind]
        res = self.run_bin('list_members', *(args + [listname]))
        self.assert_ok(res)
        return sorted(l.strip().lower() for l in res.out.splitlines()
                      if l.strip())

    def log(self, name):
        path = os.path.join(env.VAR, 'logs', name)
        if not os.path.exists(path):
            return u''
        with io.open(path, encoding='utf-8', errors='replace') as f:
            return f.read()
