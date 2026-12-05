# -*- coding: utf-8 -*-
"""bin/update on files that the upgrade snapshots do not have.

The snapshots of tests/fixtures/upgrade start at 2.1.3, so the code of
bin/update for older data is reached only with hand-made files: the
queue files of 2.0 (.msg/.db pairs in qfiles/) and of 2.1.0-2.1.4
(.pck/.db pairs, message objects pickled with the email 2.5.4 classes),
the pending databases of 2.0 (data/pending_subscriptions.db) and 2.1.4
(data/pending.pck), written once by tests/tools/mkoldfmt.py under
Python 2 (tests/fixtures/oldfmt/, see MANIFEST.txt there); the files of
a 1.0/2.0 installation in $prefix that bin/update moves or removes
(templates, html archives, old modules), made here as plain files; and
the version checks of calcversions() and the main block.

Each test copies its files into a fresh install, runs bin/update -f (or
without -f for the version checks) and compares the output, and what is
left on disk, with goldens under tests/golden/upgrade/bin_update/.
Paths, dates, cookies, queue file names and the version under test are
masked.  bin/update visits the lists in directory order, so its blocks
per list are sorted.  Files a test puts into $prefix (outside var/) are
removed again by a cleanup.

ArchiveUpdateTest runs bin/update on a snapshot, for the archives of
its lists.

Bugs found here are in tests/KNOWN-BUGS.
"""
from __future__ import print_function

import collections
import hashlib
import io
import os
import pickle
import re
import shutil
import signal
import socket
import stat
import subprocess
import time
import unittest

from mmtest import env
from mmtest.admin import CGIBase
from mmtest.clibase import have_utf8_locale
from mmtest.compat import to_bytes, to_text
from mmtest.golden import assert_golden
from mmtest.mailflow import HOST
from mmtest.normalize import normalize_message, normalize_text
from mmtest.upgrade import UpgradeBase, hex_version

OLDFMT = os.path.join(env.SRC, 'tests', 'fixtures', 'oldfmt')

# Queue file names: received time (as repr() of a float) + sha1.
QFILE = re.compile(r'\d{9,10}\.\d+\+[0-9a-f]{40}')

# The members of the list the fixtures name (tests/tools/mkoldfmt.py).
MEMBERS = ('alice@example.com', 'bob@example.com')



# The cookies of data/pending.pck: mkoldfmt.py cookie_214(n).
def cookie_214(n):
    return hashlib.sha1(to_bytes('pending %d' % n)).hexdigest()



def sort_list_blocks(text):
    """bin/update's output with its blocks per list (from "Updating
    mailing list: " to the next one, or to "Updating Usenet
    watermarks") in sorted order."""
    marker = u'Updating mailing list: '
    end = u'Updating Usenet watermarks'
    if marker not in text:
        return text
    head, rest = text.split(marker, 1)
    body, sep, tail = (marker + rest).partition(end)
    blocks = [marker + b for b in body.split(marker) if b]
    return head + u''.join(sorted(blocks)) + sep + tail



class BinUpdateTest(CGIBase):
    def setUp(self):
        super(BinUpdateTest, self).setUp()
        if not have_utf8_locale():
            self.fail('the locale C.UTF-8 is not installed; these tests '
                      'run the tools with LC_ALL=C.UTF-8')
        self.env['LC_ALL'] = 'C.UTF-8'
        self.env['LANG'] = 'C.UTF-8'
        self.env['TZ'] = 'UTC'

    # -- helpers -----------------------------------------------------------

    def current_hex(self):
        path = os.path.join(env.PREFIX, 'Mailman', 'Version.py')
        with io.open(path, encoding='utf-8') as f:
            m = re.search(r"^VERSION = '([\d.]+)'", f.read(), re.M)
        return hex_version(m.group(1))

    def make_oldlist(self):
        """The list that the fixtures' queue files and pending records
        name, with the members alice and bob."""
        self.create_list('oldlist')
        self.subscribe('oldlist', *MEMBERS)

    def var(self, *parts):
        return os.path.join(env.VAR, *parts)

    def prefix(self, *parts):
        return os.path.join(env.PREFIX, *parts)

    def install(self, fixture, dest):
        """Copy tests/fixtures/oldfmt/<fixture> (a file, or the content
        of a directory) to var/<dest>."""
        src = os.path.join(OLDFMT, fixture)
        dest = self.var(dest)
        if os.path.isfile(src):
            shutil.copy(src, dest)
            return
        for root, dirs, files in os.walk(src):
            target = os.path.join(dest, os.path.relpath(root, src))
            if not os.path.isdir(target):
                os.makedirs(target)
            for name in files:
                shutil.copy(os.path.join(root, name), target)

    def write(self, path, data, mode=None):
        """Write a file (text as UTF-8), making its directory."""
        if not os.path.isdir(os.path.dirname(path)):
            os.makedirs(os.path.dirname(path))
        with open(path, 'wb') as f:
            f.write(to_bytes(data))
        if mode is not None:
            os.chmod(path, mode)

    def remove_later(self, path):
        """Remove ``path`` (file or tree, in $prefix) after the test."""
        def remove():
            if os.path.isdir(path) and not os.path.islink(path):
                shutil.rmtree(path)
            elif os.path.lexists(path):
                os.remove(path)
        self.addCleanup(remove)

    def update(self, *args):
        """Run bin/update; return (result, its output masked and with the
        list blocks sorted)."""
        res = self.run_bin('update', *args)
        # Queue file names first: normalize_text masks their sha1.
        text = normalize_text(QFILE.sub(u'<QFILE>', res.out + res.err))
        text = text.replace(self.current_hex(), u'<HEX_VERSION>')
        return res, sort_list_blocks(text)

    def golden(self, name, text):
        assert_golden(self, 'upgrade/bin_update/' + name, text)

    def queue_files(self):
        """{queue: sorted names} of every file under var/qfiles."""
        found = {}
        base = self.var('qfiles')
        for root, dirs, files in os.walk(base):
            for name in files:
                rel = os.path.relpath(root, base)
                found.setdefault(rel, []).append(name)
        return dict((k, sorted(v)) for k, v in found.items())

    def queue_listing(self, mask_received=False):
        """Every queue file with what bin/dumpdb shows of it, sorted
        (the names hold the time of queueing).  ``mask_received`` masks
        the received_time that bin/update gives messages without one
        (those of 2.0): the time it ran."""
        entries = []
        base = self.var('qfiles')
        for queue, names in sorted(self.queue_files().items()):
            for name in names:
                path = os.path.join(base, queue, name)
                if name.endswith('.pck'):
                    res = self.run_bin('dumpdb', path)
                    self.assert_ok(res)
                    shown = res.out
                else:
                    shown = u'(not dumped)\n'
                text = u'%s/%s\n%s' % (queue, name, shown)
                text = normalize_text(QFILE.sub(u'<QFILE>', text))
                if mask_received:
                    text = re.sub(r"('received_time': )\d{10}\.\d+",
                                  r'\1<TIME>', text)
                entries.append(text.rstrip(u'\n') + u'\n')
        return u'\n'.join(sorted(entries))

    def delivered_text(self, msgs):
        texts = []
        for m in msgs:
            rcpts = u', '.join(sorted(to_text(r) for r in m.rcpttos))
            texts.append(u'mailfrom: %s\nrcpttos: %s\n%s' % (
                to_text(m.mailfrom), rcpts, normalize_message(m.data)))
        return u'\n'.join(sorted(texts))

    def mode(self, path):
        return u'%04o' % stat.S_IMODE(os.lstat(path).st_mode)

    def tree(self, top):
        """``top`` and everything under it, one "mode path" line each, the
        paths relative to $prefix."""
        paths = [top]
        for root, dirs, files in os.walk(top):
            paths.extend(os.path.join(root, name) for name in dirs + files)
        lines = [u'%s %s %s' % (u'd' if os.path.isdir(path) else u'f',
                                self.mode(path),
                                os.path.relpath(path, env.PREFIX))
                 for path in paths]
        return u'\n'.join(sorted(lines)) + u'\n'

    def pending_lines(self, listname):
        """The pending confirmations of a list as
        mmtest.wltools.dump_upgrade_state shows them."""
        state = self.dump_state(listname)
        section = state.split(u'pending confirmations:\n', 1)[1]
        section = section.split(u'bounce info:\n', 1)[0]
        return section

    def dump_state(self, listname):
        return self._withlist('dump_upgrade_state', listname).out

    def pending_cookies(self, listname):
        out = self._withlist('pending_cookies', listname).out
        return sorted(tuple(l.split()) for l in out.splitlines()
                      if l.strip())

    # -- queue files -------------------------------------------------------

    def test_qfiles_20_pairs(self):
        # 2.0 queued every message in qfiles/ itself, as <sha>.msg (text)
        # and <sha>.db (marshal metadata with 'filebase', version 2).
        # bin/update moves the pairs to qfiles/in, then reads each pair
        # (the old Switchboard's code: version 2 drops 'filebase',
        # 'rejection-notice' becomes 'rejection_notice'), parses the text
        # and queues it in today's format.  The leftover .msg.tmp is not
        # a pair; it stays and is reported as not a directory.
        self.make_oldlist()
        self.install('qfiles-2.0', 'qfiles')
        res, text = self.update('-f')
        self.assertEqual(res.rc, 0, text)
        self.assertEqual(res.err, u'')
        files = self.queue_files()
        self.assertEqual(sorted(files), ['.', 'in'])
        self.assertEqual(files['.'],
                         ['48150b250e678ea7fffb9a53287d8aed95541744.msg.tmp'])
        self.assertEqual(len(files['in']), 3)
        queues = self.queue_listing(mask_received=True)
        # The runners deliver all three: the post and the approved post
        # through today's pipeline, the retried one with the rest of its
        # 2.0 pipeline (SMTPDirect, AfterDelivery, Acknowledge) to the
        # recipient that had failed.
        os.remove(self.var('qfiles', files['.'][0]))
        msgs = self.sent()
        self.golden('qfiles_20', u'update:\n%s\nqueues:\n%s\ndelivered:\n%s'
                    % (text, queues, self.delivered_text(msgs)))
        self.assertEqual(self.queue_files(), {})

    def test_qfiles_20_retry_decorated_twice(self):
        # See KNOWN-BUGS, "A 2.0 message queued for a retry gets a second
        # footer".  2.0's Decorate handler ran before SMTPDirect; today's
        # SMTPDirect decorates the message itself.
        self.make_oldlist()
        self.install('qfiles-2.0', 'qfiles')
        self.assert_ok(self.run_bin('update', '-f'))
        retried = [m for m in self.sent() if b'Retried by Mailman 2.0'
                   in m.data]
        self.assertEqual(len(retried), 1)
        self.assertEqual(retried[0].data.count(b'Oldlist mailing list'), 2)

    @unittest.expectedFailure
    def test_qfiles_20_retry_decorated_once(self):
        # See KNOWN-BUGS, "A 2.0 message queued for a retry gets a second
        # footer".
        self.make_oldlist()
        self.install('qfiles-2.0', 'qfiles')
        self.assert_ok(self.run_bin('update', '-f'))
        retried = [m for m in self.sent() if b'Retried by Mailman 2.0'
                   in m.data]
        self.assertEqual(len(retried), 1)
        self.assertEqual(retried[0].data.count(b'Oldlist mailing list'), 1)

    def test_qfiles_21_pairs(self):
        # 2.1.0-2.1.4 queued a message object as <time>+<sha>.pck (a
        # pickle of Mailman.Message.Message or UserNotification, with
        # email 2.5.4 Header and Charset instances) and its metadata as
        # <time>+<sha>.db (marshal, received_time as a string).
        # bin/update queues each pair again in today's single .pck format
        # in the same queue.  It also removes the .bak files a 2.1.9 bug
        # left, removes an empty .pck file with a warning, and leaves
        # qfiles/bad alone.
        self.make_oldlist()
        self.install('qfiles-2.1', 'qfiles')
        empty = self.var('qfiles', 'in',
                         '1075000200.5+' + 'e' * 40 + '.pck')
        self.write(empty, b'')
        bad = self.var('qfiles', 'bad', '1075000300.5+' + 'b' * 40 + '.psv')
        self.write(bad, b'not a pickle')
        res, text = self.update('-f')
        self.assertEqual(res.rc, 0, text)
        self.assertEqual(res.err, u'')
        files = self.queue_files()
        self.assertEqual(sorted(files), ['bad', 'out', 'virgin'])
        self.assertEqual(files['bad'], [os.path.basename(bad)])
        for queue in ('out', 'virgin'):
            self.assertEqual(len(files[queue]), 1, queue)
            self.assertTrue(files[queue][0].endswith('.pck'), queue)
        queues = self.queue_listing()
        # ext_read() turned the stored repr() strings back into floats.
        self.assertIn(u"'received_time': 1075000000.25,", queues)
        self.assertIn(u"'received_time': 1075000100.25,", queues)
        os.remove(bad)
        msgs = self.sent()
        self.golden('qfiles_21', u'update:\n%s\nqueues:\n%s\ndelivered:\n%s'
                    % (text, queues, self.delivered_text(msgs)))
        self.assertEqual(self.queue_files(), {})

    def queue_contents(self):
        """{path: bytes} of every file under var/qfiles."""
        found = {}
        for root, dirs, files in os.walk(self.var('qfiles')):
            for name in files:
                with open(os.path.join(root, name), 'rb') as f:
                    found[os.path.join(root, name)] = f.read()
        return found

    def install_old_entries(self):
        """The pairs of 2.1.4, and an entry as 2.1.5 to 2.1.39 write it
        (one .pck, metadata version 3) in the shunt queue."""
        self.make_oldlist()
        self.install('qfiles-2.1', 'qfiles')
        shunt = self.var('qfiles', 'shunt')
        os.makedirs(shunt)
        shutil.copy(
            os.path.join(env.SRC, 'tests', 'fixtures', 'py2', 'qfile.pck'),
            os.path.join(shunt, '1764072000.5+%s.pck' % ('6' * 40)))

    def test_current_queue_entries_are_left_alone(self):
        # The first run queues the old entries again in today's format;
        # the second finds them in it and rewrites nothing.
        self.install_old_entries()
        self.allow_shunt = True
        old = self.queue_contents()
        res, text = self.update('-f')
        self.assertEqual((res.rc, res.err), (0, u''), text)
        converted = self.queue_contents()
        self.assertEqual(len(converted), 3)
        self.assertFalse(set(converted) & set(old))
        for path, data in converted.items():
            self.assertEqual(data[:2], b'\x80\x04', path)
            self.assertIn(u"'version': 4", self.run_bin('dumpdb', path).out)
        res, text = self.update('-f')
        self.assertEqual((res.rc, res.err), (0, u''), text)
        self.assertEqual(self.queue_contents(), converted)

    def test_queue_entries_are_kept_until_queued_again(self):
        # bin/update fails where it queues an entry again (a full
        # disk).  The files of the entry are still there, and the next
        # run converts them: the messages are delivered.
        self.install_old_entries()
        def entries():
            # (Not the .bak file that a bug of 2.1.9 left, which
            # bin/update removes.)
            return dict((path, data) for path, data
                        in self.queue_contents().items()
                        if not path.endswith('.bak'))
        old = entries()
        self.assertEqual(len(old), 5)
        res = self.run_cmd(['-c', '''
import errno, runpy, sys
sys.path.insert(0, %r)
import paths
from Mailman.Queue.Switchboard import Switchboard
def enqueue(self, *args, **kws):
    raise OSError(errno.ENOSPC, 'No space left on device')
Switchboard.enqueue = enqueue
sys.argv = [%r, '-f']
runpy.run_path(sys.argv[0], run_name='__main__')
''' % (self.prefix('bin'), env.bin_path('update'))])
        self.assertEqual(res.rc, 1, res.out + res.err)
        self.assertIn(u'No space left on device', res.err)
        self.assertEqual(entries(), old)
        res, text = self.update('-f')
        self.assertEqual((res.rc, res.err), (0, u''), text)
        self.assertEqual(len(self.queue_contents()), 3)
        os.remove(self.var('qfiles', 'shunt',
                           self.queue_files()['shunt'][0]))
        msgs = self.sent()
        self.assertEqual(sorted(sorted(m.rcpttos) for m in msgs),
                         [['alice@example.com', 'bob@example.com'],
                          ['bob@example.com']])
        self.assertEqual(self.queue_files(), {})

    # -- pending databases -------------------------------------------------

    def test_pending_20(self):
        # 2.0's pending subscriptions: cookie (an int) -> (address,
        # password, digest, time).  bin/update turns each into a
        # SUBSCRIPTION with a UserDesc (no name, the server language) and
        # pends it to every list the address is not a member of, under the
        # old cookie as a string.  The file is removed.
        self.make_oldlist()
        self.install('pending_subscriptions.db', 'data')
        res, text = self.update('-f')
        self.assertEqual(res.rc, 0, text)
        self.assertEqual(res.err, u'')
        self.assertIn(u'Updating Mailman 2.0 pending_subscriptions.db '
                      u'database\n', text)
        self.assertFalse(os.path.exists(
            self.var('data', 'pending_subscriptions.db')))
        pending = u''.join(u'%s:\n%s' % (l, self.pending_lines(l))
                           for l in ('mailman', 'oldlist'))
        self.golden('pending_20', u'update:\n%s\npending:\n%s'
                    % (text, pending))
        self.assertEqual(self.pending_cookies('oldlist'), [('S', '123456')])
        self.assertEqual(self.pending_cookies('mailman'),
                         [('S', '123456'), ('S', '234567')])
        # The confirmation of the old cookie works.
        page, params = self.confirm_form('oldlist', '123456')
        res = self.request('confirm', 'oldlist', method='POST',
                           params=params + [('submit', 'Subscribe')])
        self.assertIn(u'Subscription request confirmed', res.text)
        self.assertIn('victor@example.com', self.members('oldlist'))
        self.assertEqual(self.pending_cookies('oldlist'), [])
        self.sent()

    def test_pending_214(self):
        # 2.1.0-2.1.4 kept the pending confirmations of all lists in
        # data/pending.pck.  bin/update re-pends each record (with a new
        # eviction time) to the lists it can belong to: a subscription to
        # every list the address is not a member of, an unsubscription
        # or change of address to every list it is a member of, a
        # re-enable to the list it names, a held message to a list that
        # holds a request with its id (the second record with the same
        # id is dropped with a warning; one whose id no list holds is
        # dropped silently).  A record that is not a sequence is
        # reported and dropped.
        self.make_oldlist()
        self.create_list('other')
        self.subscribe('other', 'carol@example.com')
        # Request 1 of the list other: a held non-member post.
        self.post('other', self.raw(u'Held.\n', sender='out@example.org',
                                    to='other@' + HOST))
        self.sent()
        self.install('pending.pck', 'data')
        res, text = self.update('-f')
        self.assertEqual(res.rc, 0, text)
        self.assertEqual(res.err, u'')
        # Its messages come in the order of the records in a dict.
        head, sep, rest = text.partition(
            u'Updating Mailman 2.1.4 pending.pck database\n')
        block, sep2, tail = rest.partition(u'updating old qfiles\n')
        self.assertTrue(sep and sep2, text)
        text = head + sep + u''.join(sorted(block.splitlines(True))) + \
            sep2 + tail
        self.assertEqual(block.count(u'\n'), 2, block)
        self.assertIn(u'WARNING: Ignoring duplicate pending ID: 1.\n', block)
        self.assertIn(u'Ignoring bad pended data: <HEX40>: ()\n', block)
        self.assertFalse(os.path.exists(self.var('data', 'pending.pck')))
        pending = u''.join(u'%s:\n%s' % (l, self.pending_lines(l))
                           for l in ('mailman', 'oldlist', 'other'))
        self.golden('pending_214', u'update:\n%s\npending:\n%s'
                    % (text, pending))
        c = cookie_214
        self.assertEqual(self.pending_cookies('oldlist'), sorted([
            ('S', c(0)), ('U', c(2)), ('C', c(3)), ('E', c(4))]))
        # Holding the post pended a notice of its own; one of the two 2.1.4
        # records for request 1 joins it.
        held = [x[1] for x in self.pending_cookies('other') if x[0] == 'H']
        self.assertEqual(len(held), 2)
        self.assertEqual(len([x for x in held if x in (c(5), c(6))]), 1)
        self.assertEqual(sorted(x for x in self.pending_cookies('other')
                                if x[0] != 'H'),
                         sorted([('S', c(0)), ('S', c(1))]))
        # The subscription of victor, a 2.1.4 UserDesc, is confirmed.
        page, params = self.confirm_form('oldlist', c(0))
        self.assertEqual(dict(params)['realname'], 'Victor Old')
        res = self.request('confirm', 'oldlist', method='POST',
                           params=params + [('submit', 'Subscribe')])
        self.assertIn(u'Subscription request confirmed', res.text)
        self.assertIn('victor@example.com', self.members('oldlist'))
        self.sent()

    # -- files in $prefix --------------------------------------------------

    def test_language_templates_moved(self):
        # Templates of 2.0 lived in templates/ and lists/<list>/ (and
        # those of 1.0b4 and older in templates/<list>/), which 2.1 no
        # longer searches (Utils.findtext).  bin/update moves the
        # templates/<list>/ files to lists/<list>/ unless one exists
        # there, and then, for every template name of templates/en/ that
        # templates/ still has, removes the copies of that templates/
        # file in lists/<list>/, lists/<list>/en/ and the .prev backups,
        # and the templates/ file itself.  A copy that differs (a list's
        # customization) is left where 2.1 does not look, as Utils.py
        # says bin/update cannot move it.  Nothing else is moved.  The
        # lists are updated in the order of their names, and the
        # templates/ file is gone after the first one, the site list
        # mailman: oldlist keeps its copies (see KNOWN-BUGS, "bin/update
        # removes the 2.0 templates of the first list only").
        self.make_oldlist()
        templates = self.prefix('templates')
        listdir = self.var('lists', 'oldlist')
        with open(os.path.join(templates, 'en', 'options.html'), 'rb') as f:
            options_en = f.read()
        old = b'<html>listinfo of Mailman 2.0</html>\n'
        old_sub = b'<html>subscribe of Mailman 2.0</html>\n'
        made = {
            os.path.join(templates, 'listinfo.html'): old,
            os.path.join(templates, 'listinfo.html.prev'): old,
            os.path.join(templates, 'subscribe.html'): old_sub,
            os.path.join(templates, 'options.html.prev'): b'old options\n',
            os.path.join(templates, 'oldlist', 'roster.html'):
                b'<html>roster of oldlist, Mailman 1.0b4</html>\n',
            os.path.join(templates, 'oldlist', 'listinfo.html'):
                b'<html>listinfo of oldlist, Mailman 1.0b4</html>\n',
            os.path.join(listdir, 'listinfo.html'): old,
            os.path.join(listdir, 'listinfo.html.prev'): old,
            os.path.join(listdir, 'en', 'listinfo.html'): old,
            os.path.join(listdir, 'subscribe.html'):
                b'<html>subscribe of oldlist</html>\n',
            os.path.join(listdir, 'en', 'options.html'): options_en,
        }
        for path in made:
            self.assertFalse(os.path.exists(path), path)
        self.remove_later(os.path.join(templates, 'oldlist'))
        for path, data in sorted(made.items()):
            if path.startswith(templates + os.sep):
                self.remove_later(path)
            self.write(path, data)
        res, text = self.update('-f')
        self.assertEqual(res.rc, 0, text)
        self.assertEqual(res.err, u'')

        def listing(top):
            lines = []
            for root, dirs, files in os.walk(top):
                for name in files:
                    path = os.path.join(root, name)
                    if os.path.dirname(path) == os.path.join(templates, 'en'):
                        continue
                    if path.startswith(templates) and \
                            os.path.basename(root) != 'oldlist' and \
                            root != templates:
                        continue
                    if name.endswith('.pck') or name.endswith('.last'):
                        continue
                    with open(path, 'rb') as f:
                        data = f.read()
                    if data == options_en:
                        shown = u'(a copy of templates/en/options.html)'
                    else:
                        shown = to_text(data).strip()
                    lines.append(u'%s: %s' % (
                        os.path.relpath(path, env.PREFIX), shown))
            return u'\n'.join(sorted(lines)) + u'\n'
        self.golden('templates', u'update:\n%s\nfiles:\n%s%s' % (
            text, listing(templates), listing(listdir)))
        self.assertFalse(os.path.exists(os.path.join(templates,
                                                     'listinfo.html')))
        self.assertTrue(os.path.exists(os.path.join(listdir, 'roster.html')))
        self.assertTrue(os.path.exists(os.path.join(listdir,
                                                    'subscribe.html')))

    @unittest.expectedFailure
    def test_language_templates_of_every_list_removed(self):
        # See KNOWN-BUGS, "bin/update removes the 2.0 templates of the
        # first list only".
        self.make_oldlist()
        templates = self.prefix('templates')
        listdir = self.var('lists', 'oldlist')
        old = b'<html>listinfo of Mailman 2.0</html>\n'
        self.remove_later(os.path.join(templates, 'listinfo.html'))
        self.write(os.path.join(templates, 'listinfo.html'), old)
        self.write(os.path.join(listdir, 'en', 'listinfo.html'), old)
        res, text = self.update('-f')
        self.assertEqual(res.rc, 0, text)
        self.assertFalse(os.path.exists(os.path.join(templates,
                                                     'listinfo.html')))
        self.assertFalse(os.path.exists(os.path.join(listdir, 'en',
                                                     'listinfo.html')))

    def html_archive(self):
        """A pre-1.0b6 archive layout for oldlist: the html archive in
        $prefix/public_html/archives/oldlist, the mbox as the file
        var/archives/private/oldlist (where today's html archive is),
        and a directory of no list in public_html/archives.  Everything
        is private to the owner (modes 0700/0600) before bin/update.
        The file in database/ is not an index, so the archive has no
        volume to convert."""
        top = self.prefix('public_html')
        self.assertFalse(os.path.exists(top))
        self.remove_later(top)
        arch = os.path.join(top, 'archives')
        mbox = (u'From alice@example.com Mon Jan 28 10:00:00 2002\n'
                u'From: alice@example.com\nSubject: Archived by 1.0b5\n\n'
                u'An archived post.\n\n')
        for path in ('oldlist/index.html', 'oldlist/2002-January/000001.html',
                     'oldlist/database/old',
                     'stale/index.html'):
            self.write(os.path.join(arch, path), u'old\n', 0o600)
        for root, dirs, files in os.walk(arch):
            os.chmod(root, 0o700)
        shutil.rmtree(self.var('archives', 'private', 'oldlist'))
        os.remove(self.var('archives', 'public', 'oldlist'))
        self.write(self.var('archives', 'private', 'oldlist'), mbox, 0o600)
        return arch, mbox

    def test_archive_path_fixer(self):
        # When $prefix/public_html/archives exists, bin/update first sets
        # the modes of everything under it (archive_path_fixer):
        # directories 02775, "database" directories 02770, files 0664.
        # Then, per list, the old private mbox file
        # var/archives/private/<list> is moved into
        # var/archives/private/<list>.mbox/ and the html archive
        # public_html/archives/<list> into its place (mode 02775).
        self.make_oldlist()
        arch, mbox = self.html_archive()
        res, text = self.update('-f')
        self.assertEqual(res.rc, 0, text)
        self.assertEqual(res.err, u'')
        self.assertFalse(os.path.exists(os.path.join(arch, 'oldlist')))
        private = self.var('archives', 'private')
        self.assertEqual(self.mode(os.path.join(arch, 'stale')), u'2775')
        self.assertEqual(self.mode(os.path.join(private, 'oldlist')),
                         u'2775')
        self.assertEqual(self.mode(os.path.join(private, 'oldlist',
                                                'database')), u'2770')
        self.assertEqual(self.mode(os.path.join(private, 'oldlist',
                                                'index.html')), u'0664')
        # The mbox is moved to <list>.mbox/<list>; see
        # test_old_mbox_is_archived.
        with io.open(os.path.join(private, 'oldlist.mbox', 'oldlist'),
                     encoding='utf-8') as f:
            self.assertEqual(f.read(), mbox)
        self.golden('archive_path_fixer', u'update:\n%s\nfiles:\n%s%s' % (
            text, self.tree(arch),
            self.tree(os.path.join(private, 'oldlist')) +
            self.tree(os.path.join(private, 'oldlist.mbox'))))

    @unittest.expectedFailure
    def test_old_mbox_is_archived(self):
        # See KNOWN-BUGS, "bin/update moves an old mbox where nothing
        # reads it".  Today's archiver appends to, and bin/arch reads,
        # <list>.mbox/<list>.mbox.
        self.make_oldlist()
        arch, mbox = self.html_archive()
        res, text = self.update('-f')
        self.assertEqual(res.rc, 0, text)
        path = self.var('archives', 'private', 'oldlist.mbox',
                        'oldlist.mbox')
        with io.open(path, encoding='utf-8') as f:
            self.assertIn(u'Subject: Archived by 1.0b5', f.read())

    # Files of 1.0-2.0 installations that bin/update removes
    # (remove_old_sources), with the byte-compiled files it removes too.
    OLD_SOURCES = (
        'Mailman/Archiver.py', 'Mailman/Archiver.pyc',
        'Mailman/HyperArch.py', 'Mailman/HyperDatabase.py',
        'Mailman/pipermail.py', 'Mailman/pipermail.pyc',
        'Mailman/smtplib.py', 'Mailman/Cookie.py', 'bin/update_to_10b6',
        'scripts/mailcmd', 'scripts/mailowner', 'mail/wrapper',
        'Mailman/pythonlib/StringIO.py', 'cgi-bin/archives')
    # 2.0's Mailman/MailCommandHandler.py (see KNOWN-BUGS).
    MAIL_COMMAND_HANDLER = ('Mailman/MailCommandHandler.py',
                            'Mailman/MailCommandHandler.pyc')

    def make_old_sources(self):
        for rel in self.OLD_SOURCES + self.MAIL_COMMAND_HANDLER:
            path = self.prefix(*rel.split('/'))
            self.assertFalse(os.path.exists(path), path)
            self.remove_later(path)
            self.write(path, u'# old\n')
        self.remove_later(self.prefix('Mailman', 'pythonlib'))

    def test_old_sources_removed(self):
        # remove_old_sources() runs first, before bin/update looks for
        # lists; the directory Mailman/pythonlib goes with everything
        # under it.  Mailman/MailCommandHandler.py of 2.0 stays.
        self.make_oldlist()
        self.make_old_sources()
        res, text = self.update('-f')
        self.assertEqual(res.rc, 0, text)
        self.assertEqual(res.err, u'')
        for rel in self.OLD_SOURCES:
            self.assertFalse(os.path.exists(self.prefix(*rel.split('/'))),
                             rel)
        self.assertFalse(os.path.exists(self.prefix('Mailman', 'pythonlib')))
        for rel in self.MAIL_COMMAND_HANDLER:
            self.assertTrue(os.path.exists(self.prefix(*rel.split('/'))),
                            rel)
        self.golden('old_sources', text)

    @unittest.expectedFailure
    def test_old_mail_command_handler_removed(self):
        # See KNOWN-BUGS, "bin/update does not remove 2.0's
        # MailCommandHandler.py".
        self.make_oldlist()
        self.make_old_sources()
        res, text = self.update('-f')
        self.assertEqual(res.rc, 0, text)
        for rel in self.MAIL_COMMAND_HANDLER:
            self.assertFalse(os.path.exists(self.prefix(*rel.split('/'))),
                             rel)

    # -- versions ----------------------------------------------------------

    def test_notfresh_and_downgrade(self):
        # calcversions(): without data/last_mailman_version the
        # installation is fresh (0) when var/logs is empty, else
        # "not fresh" (-1), and bin/update prints a note about 1.0b9 at
        # the end.  A newer last_mailman_version is refused without -f
        # and nothing is changed; with -f bin/update runs.  After a run
        # the file holds today's version.
        self.make_oldlist()
        lmv = self.var('data', 'last_mailman_version')
        logs = self.var('logs')

        def recorded():
            with io.open(lmv) as f:
                return f.read()
        sections = []
        os.remove(lmv)
        for name in os.listdir(logs):
            os.remove(os.path.join(logs, name))
        res, text = self.update()
        self.assertEqual(res.rc, 0, text)
        self.assertEqual(recorded(), self.current_hex() + u'\n')
        sections.append(u'fresh:\n' + text)
        os.remove(lmv)
        self.write(os.path.join(logs, 'vette'), u'an old log line\n')
        res, text = self.update()
        self.assertEqual(res.rc, 0, text)
        self.assertIn(u'NOTE NOTE NOTE', text)
        self.assertEqual(recorded(), self.current_hex() + u'\n')
        sections.append(u'not fresh:\n' + text)
        newer = hex_version('3.0.0')
        self.write(lmv, newer + u'\n')
        before = self.dump_state('oldlist')
        res, text = self.update()
        self.assertEqual(res.rc, 1, text)
        self.assertEqual(recorded(), newer + u'\n')
        self.assertEqual(self.dump_state('oldlist'), before)
        sections.append(u'downgrade:\n' + text)
        res, text = self.update('--force')
        self.assertEqual(res.rc, 0, text)
        self.assertEqual(recorded(), self.current_hex() + u'\n')
        sections.append(u'downgrade forced:\n' + text)
        self.golden('versions', u'\n'.join(sections))

    # -- corners of dolist() and main() ------------------------------------

    def hold_list_lock(self, listname):
        """Make the lock of ``listname`` look held by another process of
        this host (it expires in a day): the claim file holding its own
        path, linked as the lock."""
        lock = self.var('locks', listname + '.lock')
        claim = '%s.%s.%d.0' % (lock, socket.gethostname(), os.getppid())
        self.write(claim, claim)
        os.link(claim, lock)
        future = time.time() + 86400
        os.utime(lock, (future, future))

    def write_marshal(self, path, value):
        """Write ``value`` (a repr) in the format of Python 2's marshal
        (version 2, Python 2.7's default)."""
        res = self.run_cmd(['-c', 'import marshal; marshal.dump(%s, '
                            'open(%r, "wb"), 2)' % (value, path)])
        self.assert_ok(res)

    def test_locked_list(self):
        # A list whose lock cannot be had in half a second is skipped,
        # also for the Usenet watermarks, and the version is not
        # recorded, so that the next run tries again.
        self.make_oldlist()
        lmv = self.var('data', 'last_mailman_version')
        with io.open(lmv) as f:
            before = f.read()
        self.write_marshal(self.var('data', 'gate_watermarks'),
                           "{'oldlist': 7}")
        self.hold_list_lock('oldlist')
        self.allow_errors = True    # bin/update's stderr is logged
        res, text = self.update('-f')
        self.assertEqual(res.rc, 0, text)
        self.assertEqual(res.err, u'WARNING: could not acquire lock for '
                         u'list: oldlist\n' * 2)
        self.assertIn(u'Updating mailing list: oldlist\n\n'
                      u'Updating Usenet watermarks\n', text)
        self.assertIn(u'\nERROR:\n\nThe locks for some lists could not be '
                      u'acquired.', text)
        self.assertIn(u're-run "make update" manually.', text)
        with io.open(lmv) as f:
            self.assertEqual(f.read(), before)
        # The watermarks file is gone all the same.
        self.assertFalse(os.path.exists(self.var('data', 'gate_watermarks')))

    def test_gate_watermarks(self):
        # data/gate_watermarks of 1.0 and 2.0 goes into the lists; 0
        # (nothing gated yet) becomes None, and a list that is gone is
        # skipped.
        self.make_oldlist()
        self.create_list('zero')
        self.write_marshal(self.var('data', 'gate_watermarks'),
                           "{'oldlist': 7, 'zero': 0, 'gone': 3}")
        res, text = self.update('-f')
        self.assertEqual((res.rc, res.err), (0, u''), text)
        self.assertIn(u'Updating Usenet watermarks\n- usenet watermarks '
                      u'updated and gate_watermarks removed\n', text)
        self.assertFalse(os.path.exists(self.var('data', 'gate_watermarks')))
        self.assertIn(u"'usenet_watermark': 7,", self.dump('oldlist'))
        self.assertIn(u"'usenet_watermark': None,", self.dump('zero'))

    def test_bybounce_without_bounce_info(self):
        # Some 2.1 betas disabled members by bounce without keeping the
        # bounce information: bin/update enables them again.
        self.make_oldlist()
        self.set_delivery_status('oldlist', MEMBERS[0], 'BYBOUNCE')
        self.set_delivery_status('oldlist', MEMBERS[1], 'BYUSER')
        res, text = self.update('-f')
        self.assertEqual((res.rc, res.err), (0, u''), text)
        self.assertIn(u'Resetting 1 BYBOUNCEs disabled addrs with no bounce '
                      u'info\n', text)
        status = re.search(r"'delivery_status': \{(.*?)\}",
                           self.dump('oldlist'), re.S).group(1)
        self.assertNotIn(MEMBERS[0], status)
        self.assertIn(MEMBERS[1], status)

    def old_mbox(self, listname, where):
        """An old archives/<where>/<list> mbox file in place of what
        newlist made there."""
        path = self.var('archives', where, listname)
        if os.path.islink(path) or os.path.isfile(path):
            os.remove(path)
        elif os.path.isdir(path):
            shutil.rmtree(path)
        self.write(path, u'From old %s\n\n' % where)
        return path

    def test_public_and_private_mbox_of_a_public_list(self):
        self.make_oldlist()
        pri = self.old_mbox('oldlist', 'private')
        self.old_mbox('oldlist', 'public')
        res, text = self.update('-f')
        self.assertEqual((res.rc, res.err), (0, u''), text)
        # C_() cannot interpolate this message (it has %s, not %(name)s)
        # and leaves it alone; the % after it fills it in.
        self.assertIn(u'oldlist has both public and private mbox archives.  '
                      u'Since this list\ncurrently uses public archiving',
                      text)
        self.assertTrue(os.path.isfile(pri + '.preb6'))
        mbox = self.var('archives', 'private', 'oldlist.mbox', 'oldlist')
        with open(mbox) as f:
            self.assertEqual(f.read(), 'From old public\n\n')

    def test_public_and_private_mbox_of_a_private_list(self):
        # See KNOWN-BUGS: "bin/update crashes on the two mboxes of a
        # private list".
        self.make_oldlist()
        self.configure('oldlist', archive_private=1)
        pri = self.old_mbox('oldlist', 'private')
        pub = self.old_mbox('oldlist', 'public')
        self.allow_errors = True
        res, text = self.update('-f')
        self.assertEqual(res.rc, 1, text)
        self.assertIn(u'TypeError: not all arguments converted during '
                      u'string formatting', res.err)
        self.assertTrue(os.path.isfile(pri))
        self.assertTrue(os.path.isfile(pub))

    @unittest.expectedFailure
    def test_public_and_private_mbox_of_a_private_list_updated(self):
        # See KNOWN-BUGS: "bin/update crashes on the two mboxes of a
        # private list".
        self.make_oldlist()
        self.configure('oldlist', archive_private=1)
        self.old_mbox('oldlist', 'private')
        pub = self.old_mbox('oldlist', 'public')
        self.allow_errors = True
        res, text = self.update('-f')
        self.assertEqual(res.rc, 0, text)
        self.assertTrue(os.path.isfile(pub + '.preb6'))

    def test_odd_files_in_the_archives(self):
        self.make_oldlist()
        # The mbox directory is a file: it is moved aside.
        mboxdir = self.var('archives', 'private', 'oldlist.mbox')
        shutil.rmtree(mboxdir)
        self.write(mboxdir, u'in the way\n')
        # Where the old mboxes were, a FIFO (neither file nor directory)
        # and a public mbox file.
        pri = self.var('archives', 'private', 'oldlist')
        shutil.rmtree(pri)
        os.mkfifo(pri)
        self.old_mbox('oldlist', 'public')
        res, text = self.update('-f')
        self.assertEqual((res.rc, res.err), (0, u''), text)
        # (text has the paths masked)
        out = res.out
        self.assertIn(u'For some reason, %s exists as a file.  This won\'t '
                      u'work with\nb6, so I\'m renaming it to %s.tmp and '
                      u'proceeding.' % (mboxdir, mboxdir), out)
        self.assertTrue(os.path.isdir(mboxdir))
        with open(mboxdir + '.tmp') as f:
            self.assertEqual(f.read(), 'in the way\n')
        away = pri + '.mm_install-dunno_what_this_was_but_its_in_the_way'
        self.assertIn(u'    unknown file in the way, moving\n        %s\n'
                      u'    to\n        %s\n' % (pri, away), out)
        self.assertTrue(stat.S_ISFIFO(os.stat(away).st_mode))
        with open(os.path.join(mboxdir, 'oldlist')) as f:
            self.assertEqual(f.read(), 'From old public\n\n')

    def test_odd_public_mbox(self):
        self.make_oldlist()
        pub = self.var('archives', 'public', 'oldlist')
        os.remove(pub)
        os.mkfifo(pub)
        res, text = self.update('-f')
        self.assertEqual((res.rc, res.err), (0, u''), text)
        # (text has the paths masked)
        out = res.out
        away = pub + '.mm_install-dunno_what_this_was_but_its_in_the_way'
        self.assertIn(u'    unknown file in the way, moving\n        %s\n'
                      u'    to\n        %s\n' % (pub, away), out)

    def test_site_templates_recoded_to_utf8(self):
        # Mailman 2.1 kept the site's own templates in the charset of
        # their language, Russian in KOI8-R and Romanian in ISO-8859-2
        # before 2.1.19; they are recoded to UTF-8.  Files that are
        # UTF-8 already are left, and so is everything on a site of
        # mailman2-python3, which kept them in UTF-8.
        ru = u'<p>Добро пожаловать</p>\n'
        ro = u'<p>Bine aţi venit, Ştefan</p>\n'
        de = u'<p>Grüße</p>\n'
        ja = u'<p>ようこそ</p>\n'
        files = {
            ('site', 'ru', 'listinfo.html'): (ru, 'koi8-r'),
            ('site', 'ru', 'utf8.html'): (ru, 'utf-8'),
            ('lists.example.com', 'ro', 'subscribe.html'):
                (ro, 'iso-8859-2'),
            ('site', 'de', 'listinfo.html'): (de, 'iso-8859-1'),
            ('lists.example.com', 'ja', 'listinfo.html'): (ja, 'euc-jp'),
        }
        for top in ('site', 'lists.example.com'):
            self.remove_later(self.prefix('templates', top))
        lmv = self.var('data', 'last_mailman_version')

        def update(version):
            self.write(lmv, version + u'\n')
            for parts, (text, charset) in files.items():
                self.write(self.prefix('templates', *parts),
                           text.encode(charset), 0o664)
            res, text = self.update()
            self.assertEqual(res.rc, 0, text)
            return text

        def recoded(*parts):
            # Whether the file is files[parts] recoded to UTF-8.
            with open(self.prefix('templates', *parts), 'rb') as f:
                data = f.read()
            text, charset = files[parts]
            self.assertIn(data, (text.encode(charset), text.encode('utf-8')))
            return data != text.encode(charset)
        # mailman2-python3.
        text = update(hex_version('2.2.0'))
        self.assertNotIn(u'Recoded', text)
        self.assertFalse(any(recoded(*parts) for parts in files))
        # 2.1.19 and later: Russian and Romanian are UTF-8 already.
        text = update(hex_version('2.1.19'))
        self.assertEqual([parts for parts in sorted(files)
                          if recoded(*parts)],
                         [('lists.example.com', 'ja', 'listinfo.html'),
                          ('site', 'de', 'listinfo.html')])
        self.assertEqual(text.count(u'Recoded'), 2, text)
        # 2.1.18.
        text = update(hex_version('2.1.18'))
        self.assertEqual([parts for parts in sorted(files)
                          if recoded(*parts)],
                         [parts for parts in sorted(files)
                          if parts[2] != 'utf8.html'])
        mode = os.stat(self.prefix('templates', 'site', 'ru',
                                   'listinfo.html')).st_mode
        self.assertEqual(stat.S_IMODE(mode), 0o664)
        self.assertEqual(text.count(u'Recoded'), 4, text)
        self.assertIn(u'templates/site/ru/listinfo.html from koi8-r to '
                      u'utf-8', text)
        self.assertIn(u'templates/lists.example.com/ro/subscribe.html from '
                      u'iso-8859-2 to utf-8', text)
        self.assertIn(u'templates/lists.example.com/ja/listinfo.html from '
                      u'euc-jp to utf-8', text)
        # No temporary file is left.
        self.assertEqual(sorted(os.listdir(self.prefix('templates', 'site',
                                                       'ru'))),
                         ['listinfo.html', 'utf8.html'])
        # Run again (-f, the version is today's): nothing changes.
        res, text = self.update('-f')
        self.assertEqual(res.rc, 0, text)
        self.assertNotIn(u'Recoded', text)
        self.assertTrue(recoded('site', 'ru', 'listinfo.html'))

    def test_b4_templates_left_alone(self):
        # templates/<list>/ of <= 2.0b4: a template that the list has
        # already, and a dangling symbolic link, stay where they are.
        self.make_oldlist()
        b4 = self.prefix('templates', 'oldlist')
        self.remove_later(b4)
        os.mkdir(b4)
        self.write(os.path.join(b4, 'listinfo.html'), u'old\n')
        self.write(self.var('lists', 'oldlist', 'listinfo.html'), u'new\n')
        os.symlink('nowhere', os.path.join(b4, 'gone.txt'))
        res, text = self.update('-f')
        self.assertEqual((res.rc, res.err), (0, u''), text)
        # (text has the paths masked)
        out = res.out
        self.assertIn(u'- This list looks like it might have <= b4 list '
                      u'templates around\n', text)
        self.assertIn(u'- both %s and %s exist, leaving untouched' % (
            os.path.join(b4, 'listinfo.html'),
            self.var('lists', 'oldlist', 'listinfo.html')), out)
        self.assertIn(u"- %s doesn't exist, leaving untouched" %
                      os.path.join(b4, 'gone.txt'), out)

    def test_old_sources_that_cannot_be_removed(self):
        # A file in a directory bin/update cannot write to, and a .pyc
        # that is a directory: it says so and goes on.
        self.make_oldlist()
        scripts = self.prefix('scripts')
        mailcmd = os.path.join(scripts, 'mailcmd')
        self.remove_later(mailcmd)
        self.write(mailcmd, u'# old\n')
        cookie = self.prefix('Mailman', 'Cookie.py')
        pyc = cookie + 'c'
        self.remove_later(cookie)
        self.remove_later(pyc)
        self.write(cookie, u'# old\n')
        os.mkdir(pyc)
        old = stat.S_IMODE(os.stat(scripts).st_mode)
        os.chmod(scripts, 0o555)
        self.addCleanup(os.chmod, scripts, old)
        res, text = self.update('-f')
        os.chmod(scripts, old)
        self.assertEqual((res.rc, res.err), (0, u''), text)
        # (text has the paths masked)
        out = res.out
        self.assertIn(u"Warning: couldn't remove %s -- [Errno 13] "
                      u"Permission denied: '%s'" % (mailcmd, mailcmd), out)
        self.assertTrue(os.path.exists(mailcmd))
        self.assertIn(u"couldn't remove old file %s -- [Errno 21] Is a "
                      u"directory: '%s'" % (pyc, pyc), out)
        self.assertFalse(os.path.exists(cookie))

    def test_odd_queue_files(self):
        # A file where a queue directory should be, and a .pck of 2.1.5
        # or later with only the message in it (no metadata pickle).
        self.make_oldlist()
        stray = self.var('qfiles', 'stray')
        self.write(stray, u'not a queue\n')
        pck = self.var('qfiles', 'in', '1000000000.0+' + 'a' * 40 + '.pck')
        self.write(pck, u'')
        res = self.run_cmd(['-c', 'import pickle; f = open(%r, "wb"); '
                            'pickle.dump("From: x@example.com\\n\\nhi\\n", '
                            'f, 1)' % pck])
        self.assert_ok(res)
        res, text = self.update('-f')
        self.assertEqual((res.rc, res.err), (0, u''), text)
        # (text has the paths masked)
        out = res.out
        self.assertIn(u'Warning!  Not a directory: %s\n' % stray, out)
        # The message is queued again, with empty metadata.
        self.assertFalse(os.path.exists(pck))
        self.assertEqual(len(self.queue_files().get('in', [])), 1)

    def test_unreadable_files_are_kept(self):
        # Queue files and databases that cannot be read are reported and
        # left where they are, with the files that belong to them; the
        # rest of the upgrade goes on and the version is recorded.
        self.make_oldlist()
        qin = self.var('qfiles', 'in')
        kept = []
        # A message pickle that is not one, with its metadata.
        base = os.path.join(qin, '1075000000.5+' + 'a' * 40)
        self.write(base + '.pck', b'garbage\n')
        self.write_marshal(base + '.db', "{'listname': 'oldlist'}")
        kept += [base + '.pck', base + '.db']
        # Metadata that is not marshal data, with its message.
        base = os.path.join(qin, '1075000001.5+' + 'b' * 40)
        self.write(base + '.db', b'\x00\x01')
        self.write(base + '.msg', u'From: x@example.com\n\nhi\n')
        kept += [base + '.db', base + '.msg']
        # A message followed by something that is not a pickle.
        pck = os.path.join(qin, '1075000002.5+' + 'c' * 40 + '.pck')
        self.assert_ok(self.run_cmd([
            '-c', 'import pickle; f = open(%r, "wb"); '
            'pickle.dump("From: x@example.com\\n\\nhi\\n", f, 1); '
            'f.write(b"garbage\\n")' % pck]))
        kept.append(pck)
        for name in ('pending_subscriptions.db', 'pending.pck',
                     'gate_watermarks'):
            self.write(self.var('data', name), b'\x00garbage\n')
            kept.append(self.var('data', name))
        res, text = self.update('-f')
        self.assertEqual((res.rc, res.err), (0, u''), text)
        for path in kept:
            self.assertTrue(os.path.exists(path), path)
        for path in [kept[0], kept[2]] + kept[4:]:
            self.assertIn(u'Warning!  Cannot read %s, leaving it in place: '
                          % path, res.out)
        self.assertIn(u'Updating Mailman 2.0 pending_subscriptions.db '
                      u'database\n', text)
        self.assertIn(u'Updating Mailman 2.1.4 pending.pck database\n', text)
        self.assertEqual(sorted(self.queue_files()['in']),
                         sorted(os.path.basename(p) for p in kept[:5]))
        with io.open(self.var('data', 'last_mailman_version')) as f:
            self.assertEqual(f.read().strip(), self.current_hex())

    def list_locks(self):
        return sorted(n for n in os.listdir(self.var('locks'))
                      if not n.startswith('master-qrunner'))

    def test_unreadable_list_files_are_kept(self):
        # A list with a database that cannot be read is reported and
        # left, without its lock; the lists after it are converted, the
        # rest of the upgrade goes on, and the version is not recorded.
        # the unreadable files are logged
        self.allow_errors = True
        for name in ('aaa', 'badcfg', 'badpend', 'badreq', 'zzz'):
            self.make_python2_list(name)
        bad = [self.var('lists', 'badcfg', 'config.pck'),
               self.var('lists', 'badpend', 'pending.pck'),
               self.var('lists', 'badreq', 'request.pck')]
        self.assertFalse(os.path.exists(bad[0] + '.last'))
        for path in bad:
            self.write(path, b'garbage\n')
        # The 2.1.4 confirmations are for every list.
        self.install('pending.pck', 'data')
        lmv = self.var('data', 'last_mailman_version')
        with io.open(lmv) as f:
            before = f.read()
        for run in (1, 2):
            res, text = self.update('-f')
            self.assertEqual((res.rc, res.err), (0, u''), text)
            for path in bad:
                self.assertIn(u'Warning!  Cannot read %s, leaving it in '
                              u'place: ' % path, res.out)
                with open(path, 'rb') as f:
                    self.assertEqual(f.read(), b'garbage\n')
            self.assertEqual(self.list_locks(), [])
            for name in ('aaa', 'badpend', 'badreq', 'zzz'):
                self.assertEqual(
                    self.stored(name, 'config.pck')['data_version'], 114)
            for marker in (u'Updating mailing list: zzz\n',
                           u'Updating Usenet watermarks\n',
                           u'Updating Mailman 2.1.4 pending.pck database\n',
                           u'updating old qfiles\n'):
                self.assertIn(marker, text)
            # The lists that can be read have their confirmations; the
            # site-wide database stays for the others.
            for name in ('aaa', 'zzz'):
                self.assertIn(cookie_214(0), self.stored(name, 'pending.pck'))
            self.assertTrue(os.path.exists(self.var('data', 'pending.pck')))
            self.assertIn(u'\nERROR:\n\nFiles of these lists could not be '
                          u'read: badcfg, badpend, badreq\n', text)
            self.assertNotIn(u'The locks for some lists', text)
            with io.open(lmv) as f:
                self.assertEqual(f.read(), before)

    def test_refused_config_is_not_replaced_by_the_last_one(self):
        # config.pck holds an instance of a class that Mailman does not
        # read, and config.pck.last an older state that it does.  The
        # list is reported and left; bin/update does not go back to the
        # older state, as a load outside it does.
        # the unreadable file is logged
        self.allow_errors = True
        self.make_python2_list('aaa')
        last = self.make_python2_list('refused', description=b'older')
        path = self.var('lists', 'refused', 'config.pck')
        self.write(path + '.last', last)
        refused = pickle.dumps({'description': 'newer',
                                'extended': collections.OrderedDict()}, 2)
        self.write(path, refused)
        before = self.list_files('refused')
        res, text = self.update('-f')
        self.assertEqual((res.rc, res.err), (0, u''), text)
        self.assertIn(u'Warning!  Cannot read %s, leaving it in place: '
                      % path, res.out)
        self.assertIn(u'\nERROR:\n\nFiles of these lists could not be '
                      u'read: refused\n', text)
        self.assertEqual(self.list_files('refused'), before)
        with open(path + '.last', 'rb') as f:
            self.assertEqual(f.read(), last)
        self.assertEqual(set(os.listdir(os.path.dirname(path))),
                         set(os.path.basename(p) for p in before)
                         | set(['config.pck.last']))
        self.assertEqual(self.list_locks(), [])
        self.assertEqual(self.stored('aaa', 'config.pck')['data_version'],
                         114)
        # Mailman itself takes the older state, as 2.1.39 does for a
        # damaged file.
        self.assert_ok(self.run_bin('list_lists'))
        self.assertEqual(
            self.stored('refused', 'config.pck')['description'], u'older')
        with open(path + '.corrupt', 'rb') as f:
            self.assertEqual(f.read(), refused)

    # -- data of Python 2 --------------------------------------------------

    def make_python2_list(self, name, language='en', **values):
        """A list whose config.pck holds the strings as the byte strings
        of Python 2 (pickle protocol 3 writes bytes as Mailman reads a
        Python 2 str), with data_version 112 and ``values`` on top.
        Return the bytes of the file."""
        self.create_list(name)
        path = self.var('lists', name, 'config.pck')
        with open(path, 'rb') as f:
            config = pickle.load(f)

        def py2(value):
            if isinstance(value, str):
                return value.encode('ascii')
            if isinstance(value, (list, tuple)):
                return type(value)(py2(v) for v in value)
            if isinstance(value, dict):
                return dict((py2(k), py2(v)) for k, v in value.items())
            return value
        config = py2(config)
        config[b'data_version'] = 112
        config[b'preferred_language'] = language.encode('ascii')
        config[b'available_languages'] = [b'en', language.encode('ascii')]
        for key, value in values.items():
            config[key.encode('ascii')] = value
        data = pickle.dumps(config, 3)
        self.write(path, data)
        return data

    def list_files(self, *listnames):
        """{path: bytes} of every file of the lists, but config.pck.last
        (the configuration before the last save)."""
        found = {}
        for listname in listnames:
            for root, dirs, files in os.walk(self.var('lists', listname)):
                for name in files:
                    if name != 'config.pck.last':
                        path = os.path.join(root, name)
                        with open(path, 'rb') as f:
                            found[path] = f.read()
        return found

    def stored(self, listname, name):
        with open(self.var('lists', listname, name), 'rb') as f:
            data = f.read()
        self.assertEqual(data[:2], b'\x80\x04', (listname, name))
        return pickle.loads(data)

    def test_bytes_that_are_not_text_are_reported(self):
        # Latin-1 bytes in a Japanese list (EUC-JP): the list is
        # converted, the bytes are kept as surrogate escapes, and
        # bin/update names the list and the attribute, once.
        self.allow_errors = True
        self.make_python2_list('undecoded', 'ja', description=b'caf\xe9',
                               info=b'ascii')
        self.make_python2_list(
            'decoded', 'ja',
            description=u'\u30c6\u30b9\u30c8'.encode('euc-jp'))
        res, text = self.update('-f')
        self.assertEqual((res.rc, res.err), (0, u''), text)
        warning = (u'Warning!  List undecoded: description holds bytes '
                   u'that are not euc-jp text; they are kept as they are\n')
        self.assertIn(u'Updating mailing list: undecoded\n' + warning,
                      res.out)
        self.assertEqual(res.out.count(u'Warning!'), 1, res.out)
        self.assertIn(u'undecoded: description holds bytes that are not '
                      u'euc-jp text', self.log('error'))
        config = self.stored('undecoded', 'config.pck')
        self.assertEqual(config['data_version'], 114)
        self.assertEqual(config['description'], u'caf\udce9')
        self.assertEqual(self.stored('decoded', 'config.pck')['description'],
                         u'\u30c6\u30b9\u30c8')
        # A second run decodes nothing again: no file changes and
        # nothing is reported.
        before = self.list_files('undecoded', 'decoded', 'mailman')
        log = self.log('error')
        res, text = self.update('-f')
        self.assertEqual((res.rc, res.err), (0, u''), text)
        self.assertNotIn(u'Warning!', res.out)
        self.assertEqual(self.log('error'), log)
        self.assertEqual(self.list_files('undecoded', 'decoded', 'mailman'),
                         before)
        for listname in ('undecoded', 'decoded'):
            with open(self.var('lists', listname, 'config.pck.last'),
                      'rb') as f:
                self.assertEqual(f.read(), before[self.var(
                    'lists', listname, 'config.pck')])

    def make_old_russian_list(self, name):
        """The list russian of data_version 107, with the full name
        ``name`` in KOI8-R in a pending and in a held subscription."""
        koi8 = name.encode('koi8-r')
        self.make_python2_list('russian', 'ru', data_version=107,
                               description=koi8)
        listdir = self.var('lists', 'russian')
        self.assert_ok(self.run_cmd(['-c', '''
import pickle, sys, time
sys.path.insert(0, %r)
import paths
from Mailman.UserDesc import UserDesc
ud = UserDesc()
ud.__dict__.update(address=b'a@example.com', fullname=%r, password=b'pw',
                   digest=0, language=b'ru')
with open(%r, 'wb') as fp:
    pickle.dump({b'c1': (b'S', ud), b'version': 2,
                 b'evictions': {b'c1': time.time() + 3600}}, fp, 3)
with open(%r, 'wb') as fp:
    pickle.dump({1: (2, (2.5, b'b@example.com', %r, b'pw', 0, b'ru')),
                 b'version': (0, 1)}, fp, 3)
''' % (self.prefix('bin'), koi8, os.path.join(listdir, 'pending.pck'),
       os.path.join(listdir, 'request.pck'), koi8)]))

    def test_old_russian_list_keeps_its_charset(self):
        # Russian text was KOI8-R before data_version 108.  bin/update
        # reads the pending and the requests database of such a list
        # that way too, although only its configuration says how old it
        # is.
        name = u'\u0418\u0432\u0430\u043d \u041f\u0435\u0442\u0440\u043e\u0432'
        self.make_old_russian_list(name)
        listdir = self.var('lists', 'russian')
        res, text = self.update('-f')
        self.assertEqual((res.rc, res.err), (0, u''), text)
        self.assertNotIn(u'Warning!', res.out)
        config = self.stored('russian', 'config.pck')
        self.assertEqual((config['data_version'], config['description']),
                         (114, name))
        requests = self.stored('russian', 'request.pck')
        self.assertEqual(requests, {
            1: (2, (2.5, 'b@example.com', name, 'pw', 0, 'ru')),
            'version': (0, 2)})
        with open(os.path.join(listdir, 'pending.pck'), 'rb') as f:
            self.assertEqual(f.read(2), b'\x80\x04')
        state = self.dump_state('russian')
        self.assertIn(u'  1 subscription address=b@example.com fullname=%s '
                      % name, state)
        self.assertIn(u'  <CONFIRM> S (UserDesc(address=a@example.com, '
                      u'fullname=%s, ' % name, state)

    def test_pending_214_names_in_the_charset_of_each_list(self):
        # The site-wide database of 2.1.4 does not say which list a
        # subscription is for: the full name is read for each list in
        # the charset the list had then (KOI8-R for a Russian one).
        german, russian = u'J\xfcrgen', (u'Иван '
                                         u'Петров')
        self.make_python2_list('german', 'de', data_version=88)
        self.make_python2_list('russian', 'ru', data_version=88)
        self.assert_ok(self.run_cmd(['-c', '''
import pickle, sys
sys.path.insert(0, %r)
import paths
from Mailman.UserDesc import UserDesc
db = {b'evictions': {}, b'version': 1}
for cookie, address, fullname in ((b'c1', b'j@example.com', %r),
                                  (b'c2', b'i@example.com', %r)):
    ud = UserDesc()
    ud.__dict__.update(address=address, fullname=fullname, password=b'pw',
                       digest=0, language=b'en')
    db[cookie] = (b'S', ud)
    db[b'evictions'][cookie] = 1075000000.0
with open(%r, 'wb') as fp:
    pickle.dump(db, fp, 3)
''' % (self.prefix('bin'), german.encode('iso-8859-1'),
       russian.encode('koi8-r'), self.var('data', 'pending.pck'))]))
        res, text = self.update('-f')
        self.assertEqual((res.rc, res.err), (0, u''), text)
        self.assertFalse(os.path.exists(self.var('data', 'pending.pck')))
        self.assertEqual(
            self.stored('german', 'pending.pck')['c1'][1].fullname, german)
        self.assertEqual(
            self.stored('russian', 'pending.pck')['c2'][1].fullname, russian)

    def test_killed_inside_a_list_and_run_again(self):
        # bin/update dies after the requests and pending databases of a
        # pre-108 Russian list are rewritten and before its
        # configuration (still saying how old they are) is saved.  With
        # the stale lock removed, the next run ends where an
        # uninterrupted upgrade does.
        name = u'Иван Петров'
        self.make_old_russian_list(name)
        self.make_python2_list('zzz')
        listdir = self.var('lists')
        saved = listdir + '.saved'
        shutil.copytree(listdir, saved)
        self.addCleanup(shutil.rmtree, saved, True)
        res = self.run_cmd(['-c', '''
import os, runpy, signal, sys
sys.path.insert(0, %r)
import paths
from Mailman.MailList import MailList
save = MailList.Save
def Save(self):
    if self.internal_name() == 'russian':
        os.kill(os.getpid(), signal.SIGKILL)
    save(self)
MailList.Save = Save
sys.argv = [%r, '-f']
runpy.run_path(sys.argv[0], run_name='__main__')
''' % (self.prefix('bin'), env.bin_path('update'))])
        self.assertEqual(res.rc, -signal.SIGKILL, res.out + res.err)
        # Killed between the databases and the configuration.
        self.assertEqual(self.stored('russian', 'request.pck')['version'],
                         (0, 2))
        with open(os.path.join(listdir, 'russian', 'config.pck'), 'rb') as f:
            self.assertEqual(pickle.load(f)[b'data_version'], 107)
        self.assertEqual(self.list_locks()[:1], ['russian.lock'])
        for lock in self.list_locks():
            os.remove(self.var('locks', lock))
        res, text = self.update('-f')
        self.assertEqual((res.rc, res.err), (0, u''), text)
        interrupted = self.list_files('russian', 'zzz')
        shutil.rmtree(listdir)
        shutil.copytree(saved, listdir)
        res, text = self.update('-f')
        self.assertEqual((res.rc, res.err), (0, u''), text)
        self.assertEqual(interrupted, self.list_files('russian', 'zzz'))
        self.assertEqual(self.stored('russian', 'request.pck')[1][1][2], name)
        self.assertEqual(
            self.stored('russian', 'pending.pck')['c1'][1].fullname, name)

    def test_killed_and_run_again(self):
        # bin/update is killed while it waits for the held requests of
        # the last list (a FIFO nobody writes to; the configurations are
        # all read before, for their regular expressions).  The first
        # list is converted by then; the next run converts the other and
        # leaves the first as it is.
        self.make_python2_list('first', description=b'caf\xe9')
        self.make_python2_list('last', description=b'caf\xe9')
        path = self.var('lists', 'last', 'request.pck')
        if os.path.exists(path):
            os.remove(path)
        os.mkfifo(path)
        e = dict(self.env, PYTHONUNBUFFERED='1')
        p = subprocess.Popen([env.PYTHON, env.bin_path('update'), '-f'],
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                             env=e)
        try:
            lines = []
            for line in iter(p.stdout.readline, b''):
                lines.append(line)
                if line == b'Updating mailing list: last\n':
                    break
            self.assertEqual(lines[-1:], [b'Updating mailing list: last\n'],
                             (lines, p.poll()))
        finally:
            p.kill()
            p.communicate()
        self.assertEqual(p.returncode, -signal.SIGKILL)
        self.assertEqual(self.stored('first', 'config.pck')['description'],
                         u'caf\xe9')
        os.remove(path)
        before = self.list_files('first')
        res, text = self.update('-f')
        self.assertEqual((res.rc, res.err), (0, u''), text)
        self.assertEqual(self.list_files('first'), before)
        config = self.stored('last', 'config.pck')
        self.assertEqual((config['data_version'], config['description']),
                         (114, u'caf\xe9'))

    # -- site files: mm_cfg.py and extend.py ---------------------------------

    def site_file(self, path, data):
        """Write a site's file; put back what was there (or remove it)
        after the test."""
        if os.path.exists(path):
            with open(path, 'rb') as f:
                self.addCleanup(self.write, path, f.read())
        else:
            self.remove_later(path)
        self.write(path, data)

    def read(self, path):
        with open(path, 'rb') as f:
            return f.read()

    def test_mm_cfg_is_left_alone(self):
        # Its "from Defaults import *", which Python 2 resolved inside the
        # package, keeps working as it is.
        cfg = self.prefix('Mailman', 'mm_cfg.py')
        orig = self.read(cfg)
        self.assertIn(b'from Defaults import *\n', orig)
        res, text = self.update('-f')
        self.assertEqual((res.rc, res.err), (0, u''), text)
        self.assertEqual(self.read(cfg), orig)

    def test_mm_cfg_of_python2_syntax(self):
        cfg = self.prefix('Mailman', 'mm_cfg.py')
        self.site_file(cfg, self.read(cfg) + b'print "site"\n')
        self.allow_errors = True
        res, text = self.update('-f')
        self.assertEqual(res.rc, 1, text)
        self.assertNotIn(u'Traceback', res.err)
        self.assertIn(u'ERROR: Python 3 cannot compile %s:\n' % cfg, res.err)
        self.assertIn(u'Convert it to Python 3 syntax (see UPGRADING)',
                      res.err)
        self.assertEqual(res.out, u'')

    def test_extend_py_of_python2_syntax(self):
        # Every such file is named, and nothing is upgraded.
        self.make_oldlist()
        self.create_list('other')
        bad = [self.var('lists', name, 'extend.py')
               for name in ('oldlist', 'other')]
        self.site_file(bad[0], b'def extend(mlist):\n    print "x"\n')
        self.site_file(bad[1], b'mode = 0755\n')
        lmv = self.var('data', 'last_mailman_version')
        os.remove(lmv)
        self.allow_errors = True
        res, text = self.update('-f')
        self.assertEqual(res.rc, 1, text)
        self.assertNotIn(u'Traceback', res.err)
        for path in bad:
            self.assertIn(u'ERROR: Python 3 cannot compile %s:\n' % path,
                          res.err)
        self.assertNotIn(u'Updating mailing list', res.out)
        self.assertFalse(os.path.exists(lmv))

    # -- regular expressions that Python 3 cannot compile -------------------

    def test_patterns_python3_cannot_compile(self):
        # Each is named, and nothing is upgraded or changed: correcting
        # them is the admin's job.
        self.make_python2_list(
            'pats',
            header_filter_rules=[(b'^subject: ok\n# x(?i)\n^x-spam: y(?i)',
                                  3, False)],
            topics=[(b'T', b'\\yes', b'', False)],
            ban_list=[b'^b(?i)@', b'plain(?i)@example.com'],
            acceptable_aliases=b'(?i)fine\nalias(?i)\n',
            bounce_matching_headers=b'From: (?i)ok\nTo: t(?i)\n')
        self.make_python2_list('good', header_filter_rules=[
            (b'(?i)^subject: ok', 3, False)])
        cfg = self.prefix('Mailman', 'mm_cfg.py')
        self.site_file(cfg, self.read(cfg)
                       + b"KNOWN_SPAMMERS = [('from', 'k(?i)')]\n")
        lmv = self.var('data', 'last_mailman_version')
        os.remove(lmv)
        before = self.list_files('pats', 'good')
        self.allow_errors = True
        res, text = self.update('-f')
        self.assertEqual(res.rc, 1, text)
        self.assertNotIn(u'Traceback', res.err)
        self.assertEqual(res.out, u'')
        self.assertIn(u'ERROR: Python 3 cannot compile these regular '
                      u'expressions, which Python 2 accepted:\n', res.err)
        bad = [line.strip() for line in
               res.err.split(u'Nothing has been upgraded.')[0].splitlines()
               if line.startswith(u'    ') and not line.startswith(u'     ')]
        self.assertEqual(bad, [
            u"mm_cfg.py, KNOWN_SPAMMERS: 'k(?i)'",
            u"list pats, header_filter_rules: '^x-spam: y(?i)'",
            u"list pats, topics: '\\\\yes'",
            u"list pats, ban_list: '^b(?i)@'",
            u"list pats, acceptable_aliases: 'alias(?i)'",
            u"list pats, bounce_matching_headers: 't(?i)'"])
        # What to do about both kinds.
        advice = self.advice(res.err)
        self.assertIn(u'Nothing has been upgraded. Correct the patterns of '
                      u'mm_cfg.py in that file. Correct the patterns of a '
                      u"list with this version's bin/config_list, keeping "
                      u'Mailman stopped: bin/config_list -o FILE LISTNAME ',
                      advice)
        self.assertEqual(self.list_files('pats', 'good'), before)
        self.assertFalse(os.path.exists(lmv))

    def advice(self, err):
        """What bin/update says to do, on one line."""
        return u' '.join(err[err.index(u'Nothing has been upgraded.'):]
                         .split())

    def test_patterns_of_mm_cfg_only(self):
        # Nothing is said about the lists when theirs are fine.
        self.make_python2_list('good', header_filter_rules=[
            (b'(?i)^subject: ok', 3, False)])
        cfg = self.prefix('Mailman', 'mm_cfg.py')
        self.site_file(cfg, self.read(cfg)
                       + b"KNOWN_SPAMMERS = [('from', 'k\\y')]\n")
        self.allow_errors = True
        res, text = self.update('-f')
        self.assertEqual(res.rc, 1, text)
        self.assertIn(u"    mm_cfg.py, KNOWN_SPAMMERS: 'k\\\\y'\n", res.err)
        self.assertEqual(self.advice(res.err), (
            u'Nothing has been upgraded. Correct the patterns of mm_cfg.py '
            u'in that file. Then run bin/update again.'))

    def test_patterns_corrected_with_config_list(self):
        # What bin/update tells the admin to do: write the list out with
        # bin/config_list -o, correct the file, read it with -i and run
        # bin/update again.  Topics of before data_version 106 are
        # stored stripped by then, and are checked as they are.
        self.make_python2_list(
            'pats', data_version=105,
            header_filter_rules=[(b'^x-spam: y(?i)', 3, False)],
            topics=[(b'T', b'\\yes  # verbose\n | a\\ b', b'', False)],
            ban_list=[b'^b(?i)@'])
        lmv = self.var('data', 'last_mailman_version')
        os.remove(lmv)
        self.allow_errors = True
        res, text = self.update('-f')
        self.assertEqual(res.rc, 1, text)
        # Nothing is said about mm_cfg.py: its patterns are fine.
        self.assertEqual(self.advice(res.err), (
            u'Nothing has been upgraded. Correct the patterns of a list '
            u"with this version's bin/config_list, keeping Mailman stopped: "
            u'bin/config_list -o FILE LISTNAME '
            u'(edit FILE: correct the patterns) '
            u'bin/config_list -i FILE LISTNAME '
            u'Then run bin/update again; it checks all the patterns again '
            u'before it upgrades anything else. '
            u'bin/config_list -o upgrades the list as it reads it: from '
            u'then on the old Mailman can read the list only from your '
            u'backup. It prints the warnings bin/update would have printed '
            u'for the list, and bin/update will not repeat them. See '
            u'UPGRADING.'))
        self.assertIn(u'\n\n    bin/config_list -o FILE LISTNAME\n',
                      res.err)
        res = self.run_bin('config_list', '-o', '-', 'pats')
        self.assert_ok(res)
        self.assertEqual(res.err, u'')
        source = res.out
        for old, new in ((u"'^x-spam: y(?i)'", u"'^x-spam: y'"),
                         (u"'\\\\yes|a\\\\ b'", u"'yes|a\\\\ b'"),
                         (u"'^b(?i)@'", u"'^b@'")):
            self.assertIn(old, source)
            source = source.replace(old, new)
        cfg = self.var('data', 'pats.cfg')
        self.remove_later(cfg)
        self.write(cfg, source)
        res = self.run_bin('config_list', '-i', cfg, 'pats')
        self.assert_ok(res)
        self.assertEqual(res.err, u'')
        res, text = self.update('-f')
        self.assertEqual((res.rc, res.err), (0, u''), text)
        self.assertIn(u'Updating mailing list: pats\n', res.out)
        config = self.stored('pats', 'config.pck')
        self.assertEqual(config['topics'], [('T', 'yes|a\\ b', '', False)])
        self.assertEqual(config['ban_list'], ['^b@'])
        self.assertTrue(os.path.exists(lmv))

    def test_config_list_tells_what_the_upgrade_found(self):
        # bin/config_list upgrades the list it opens, so bin/update has
        # nothing to say about it afterwards: config_list prints the
        # warnings, on stderr.
        self.allow_errors = True
        self.make_python2_list('undecoded', 'ja', description=b'caf\xe9')
        template = self.var('lists', 'undecoded', 'ja', 'listinfo.html')
        ja = u'<p>ようこそ</p>\n'
        self.write(template, ja.encode('euc-jp'))
        res = self.run_bin('config_list', '-o', '-', 'undecoded')
        self.assert_ok(res)
        self.assertEqual(res.err, (
            u'Warning!  List undecoded: description holds bytes that are '
            u'not euc-jp text; they are kept as they are\n'
            u'Recoded %s from euc-jp to utf-8\n') % template)
        self.assertIn(u"description = 'caf\\udce9'\n", res.out)
        self.assertEqual(self.read(template), ja.encode('utf-8'))
        self.assertIn(u'undecoded: description holds bytes that are not '
                      u'euc-jp text', self.log('error'))
        # Once.
        res = self.run_bin('config_list', '-o', '-', 'undecoded')
        self.assert_ok(res)
        self.assertEqual(res.err, u'')
        res, text = self.update('-f')
        self.assertEqual((res.rc, res.err), (0, u''), text)
        self.assertNotIn(u'Warning!', res.out)
        self.assertNotIn(u'Recoded', res.out)

    def test_no_lists(self):
        self.assert_ok(self.run_bin('rmlist', '-a', 'mailman'))
        res, text = self.update('-f')
        self.assertEqual((res.rc, res.err), (0, u''), text)
        self.assertTrue(text.rstrip().endswith(
            u'no lists == nothing to do, exiting'), text)

    def test_arguments_and_missing_logs(self):
        self.allow_errors = True
        res, text = self.update('extra')
        self.assertEqual(res.rc, 1)
        self.assertEqual(res.err.splitlines()[-1],
                         u"Unexpected arguments: ['extra']")
        # Without last_mailman_version and without var/logs, the
        # installation counts as fresh.
        os.remove(self.var('data', 'last_mailman_version'))
        shutil.rmtree(self.var('logs'))
        res, text = self.update()
        self.assertEqual(res.rc, 0, text)
        self.assertNotIn(u'NOTE NOTE NOTE', text)
        self.assertIn(u'Upgrading from version 0x0 to ', text)



class ArchiveUpdateTest(UpgradeBase):
    """bin/update converts the archive databases of every list, so that
    no archive waits for its list's next post."""

    SNAPSHOT = '2.1.39'

    def archives(self):
        """Every file under var/archives/private: path -> bytes."""
        top = os.path.join(env.VAR, 'archives', 'private')
        found = {}
        for root, dirs, files in os.walk(top):
            for name in files:
                path = os.path.join(root, name)
                with open(path, 'rb') as f:
                    found[os.path.relpath(path, top)] = f.read()
        return found

    def is_database(self, path):
        return (os.path.basename(path) == 'pipermail.pck'
                or os.path.basename(os.path.dirname(path)) == 'database')

    def assert_converted(self, before, after, lists):
        """The database files of the lists are protocol 4 pickles with
        version 1, the articles too; nothing else of ``before`` changed
        and no file was added."""
        self.assertEqual(sorted(after), sorted(before))
        converted = set()
        for path, data in sorted(after.items()):
            listname = path.split(os.sep)[0]
            if listname not in lists or not self.is_database(path):
                self.assertEqual(data, before[path], path)
                continue
            self.assertEqual(data[:2], b'\x80\x04', path)
            value = pickle.loads(data)
            self.assertEqual(value['version'], 1, path)
            if path.endswith('-article'):
                self.assertTrue(value['data'], path)
                for article in value['data'].values():
                    self.assertEqual(article[:2], b'\x80\x04', path)
            converted.add(listname)
        self.assertEqual(sorted(converted), sorted(lists))

    def test_archives_are_converted_once(self):
        lists = self.archived_lists()
        self.assertGreaterEqual(len(lists), 3)
        before = self.archives()
        self.assert_ok(self.run_update('-f'))
        after = self.archives()
        self.assert_converted(before, after, lists)
        # Lists without an archive get none.
        for listname in self.lists():
            if listname not in lists:
                self.assertFalse([p for p in after if self.is_database(p)
                                  and p.split(os.sep)[0] == listname])
        self.assert_ok(self.run_update('-f'))
        self.assertEqual(self.archives(), after)

    def test_archive_that_cannot_be_converted_is_a_warning(self):
        lists = self.archived_lists()
        bad = lists[0]
        path = os.path.join(env.VAR, 'archives', 'private', bad,
                            'pipermail.pck')
        with open(path, 'wb') as f:
            f.write(b'garbage\n')
        before = self.archives()
        res = self.run_update('-f')
        self.assert_ok(res)
        self.assertIn(u'Warning!  The archive of list %s was not converted: '
                      u'archive state %s cannot be read' % (bad, path),
                      res.out)
        self.assert_converted(before, self.archives(), lists[1:])



class ArchiveUpdate213Test(ArchiveUpdateTest):
    SNAPSHOT = '2.1.3'
