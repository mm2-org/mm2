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

Bugs found here are in tests/KNOWN-BUGS.
"""
from __future__ import print_function

import hashlib
import io
import os
import re
import shutil
import socket
import stat
import time
import unittest

from mmtest import env
from mmtest.admin import CGIBase
from mmtest.clibase import have_utf8_locale
from mmtest.compat import to_bytes, to_text
from mmtest.golden import assert_golden
from mmtest.mailflow import HOST
from mmtest.normalize import normalize_message, normalize_text
from mmtest.upgrade import hex_version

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
        # says bin/update cannot move it.  Nothing else is moved.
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

    def html_archive(self):
        """A pre-1.0b6 archive layout for oldlist: the html archive in
        $prefix/public_html/archives/oldlist, the mbox as the file
        var/archives/private/oldlist (where today's html archive is),
        and a directory of no list in public_html/archives.  Everything
        is private to the owner (modes 0700/0600) before bin/update."""
        top = self.prefix('public_html')
        self.assertFalse(os.path.exists(top))
        self.remove_later(top)
        arch = os.path.join(top, 'archives')
        mbox = (u'From alice@example.com Mon Jan 28 10:00:00 2002\n'
                u'From: alice@example.com\nSubject: Archived by 1.0b5\n\n'
                u'An archived post.\n\n')
        for path in ('oldlist/index.html', 'oldlist/2002-January/000001.html',
                     'oldlist/database/2002-January-date',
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
        """Write ``value`` (a repr) with Python 2's marshal."""
        res = self.run_cmd(['-c', 'import marshal; marshal.dump(%s, '
                            'open(%r, "wb"))' % (value, path)])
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

    @unittest.skipIf(os.geteuid() == 0, 'root may remove the files')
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
        res = self.run_cmd(['-c', 'import cPickle; f = open(%r, "wb"); '
                            'cPickle.dump("From: x@example.com\\n\\nhi\\n", '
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
