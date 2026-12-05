# -*- coding: utf-8 -*-
"""Upgrading the data of older Mailman 2.1 releases.

Each class unpacks one snapshot of tests/fixtures/upgrade (the lists/,
archives/, data/ and qfiles/ directories that an old release wrote for
the scenario of tests/tools/oldinst_scenario.py) into the install, runs
bin/update and then uses the upgraded lists the way a site would: the
command-line tools, the admindb, confirm and listinfo CGIs, the queue
runners and the archiver.  The tests are in ``UpgradeTests``; a class per
snapshot combines them with mmtest.upgrade.UpgradeBase, which reads what
the snapshot holds from its manifest, and with the mixins for what
differs between releases: the charset of Russian (``Koi8RussianTests``,
``Utf8RussianTests``), what bin/update does to the queued message
(``QueueUpdateTests``, ``QueueDeliveredTests``), the site-wide pending
database of the releases before 2.1.5 (``SitePendingTests``) and data
that carries the version of the release under test, so that bin/update
sees nothing to do (``CurrentDataTests``).

Goldens are under tests/golden/upgrade/<release>/.  Values that change
when a snapshot is regenerated are masked: times, cookies, queue file
names and the version of Mailman under test.  The stored times are moved
to the present after bin/update (UpgradeBase.upgrade), so the tests do
not depend on the age of the snapshot.

Order.  bin/update, bin/check_db and bin/genaliases visit the lists in
directory order, so their per-list blocks are compared sorted.

Bugs found here are in tests/KNOWN-BUGS.
"""
from __future__ import print_function

import binascii
import email
import hashlib
import io
import os
import pickle
import re
import unittest

from mmtest import env
from mmtest.compat import to_text
from mmtest.mailflow import HOST
from mmtest.normalize import (decode_rfc2047, normalize_archive_html,
                              normalize_message)
from mmtest.admin import edit
from mmtest.upgrade import RUSSIAN_POSTERS, UpgradeBase, scenario

SC = scenario()

# The settings of the russian list that hold the scenario's Russian text.
RUSSIAN_SETTINGS = (
    'description', 'info', 'welcome_msg', 'msg_header', 'msg_footer',
    'digest_header', 'digest_footer', 'autoresponse_postings_text',
    'autoresponse_admin_text', 'autoresponse_request_text')

# The queue file names hold the time a message was queued and a hash.
QFILE = (r'\d{10}\.\d+\+[0-9a-f]{40}', '<QFILE>')

# The time a pipermail page was written, in the list's language: the line
# after the date of the last message (normalize_archive_html knows only
# the English "Archived on:").
ARCHIVED_ON = re.compile(
    r'(<a name="end"><b>[^<]*</b></a>\s*<i>[^<]*</i><br>\s*'
    r'<b>[^<]*</b> <i>)[^<]*', re.I)

# The list_members variants whose output the members goldens show (not
# "-d", which takes the list name "plain" for its optional argument).
MEMBER_VARIANTS = [
    ['-f', '-p'], ['-r'], ['--digest'], ['--digest=mime'], ['--digest=plain'],
    ['--nomail'], ['--nomail=byuser'], ['--nomail=byadmin'],
    ['--nomail=bybounce'], ['--nomail=enabled'], ['-m'], ['-i'], ['-u']]



class _Stub(object):
    def __init__(self, *args):
        pass



class _Unpickler(pickle.Unpickler):
    """Reads a file of Mailman without Mailman: an instance of any class
    becomes a _Stub with its attributes."""

    def find_class(self, module, name):
        return _Stub



def bytes_in(value):
    """The byte strings in a value read by _Unpickler."""
    if isinstance(value, bytes):
        return [value]
    if isinstance(value, dict):
        value = list(value.keys()) + list(value.values())
    elif isinstance(value, _Stub):
        value = list(value.__dict__.values())
    if isinstance(value, (list, tuple)):
        return [b for item in value for b in bytes_in(item)]
    return []



def sort_blocks(text, marker, end=None):
    """``text`` with its blocks sorted: a block starts with a line that
    begins with ``marker`` and runs to the next one, or to ``end`` (the
    start of a line after the last block).  The text before the first
    block and from ``end`` on stays where it is."""
    tail = u''
    if end is not None and end in text:
        i = text.index(end)
        text, tail = text[:i], text[i:]
    parts = (u'\n' + text).split(u'\n' + marker)
    head = parts[0][1:]
    if head:
        head += u'\n'
    # Blocks are separated by a blank line or by nothing.
    sep = u'\n\n' if u'\n\n' + marker in text else u'\n'
    blocks = sorted((marker + p).rstrip(u'\n') for p in parts[1:])
    return head + sep.join(blocks) + (sep if tail else u'\n') + tail



def config_values(out_bytes):
    """The settings in ``config_list -o`` output, without the comments
    and blank lines between them, decoded with the charset the output
    declares."""
    m = re.search(br'coding[:=]\s*([-\w.]+)', out_bytes[:200])
    text = out_bytes.decode(m.group(1).decode('ascii') if m else 'utf-8')
    kept = []
    in_string = False
    for line in text.split(u'\n'):
        if in_string or (line.strip() and not line.startswith(u'#')):
            kept.append(line)
        if line.count(u'"""') % 2:
            in_string = not in_string
    return u'\n'.join(kept) + u'\n'



class UpgradeTests(object):
    """The tests run on every snapshot (mixed into a UpgradeBase
    subclass)."""

    def admin_cookies(self, listname):
        return self.admin_login(listname, SC.LIST_PASSWORD)

    def with_subject(self, msgs, subject):
        """The messages whose decoded Subject contains ``subject``."""
        found = []
        for m in msgs:
            heads = to_text(m.data.split(b'\n\n', 1)[0], 'latin-1')
            subj = re.search(r'^Subject:(.*(?:\n[ \t].*)*)', heads,
                             re.M | re.I)
            if subj and subject in decode_rfc2047(subj.group(1)):
                found.append(m)
        return found

    # -- bin/update --------------------------------------------------------

    def test_update_output(self):
        res = self.run_update()
        self.assertEqual(res.rc, 0, res.out + res.err)
        self.assertEqual(res.err, u'')
        if self.is_current():
            # Data of the release under test: nothing to do (see
            # test_loads_without_update).
            self.assertEqual(res.out, u'No updates are necessary.\n')
            self.golden('update', res.out)
            self.assertEqual(self.log('error'), u'')
            return
        first = res.out.split(u'\n', 1)[0]
        m = re.match(r'Upgrading from version (0x[0-9a-f]+) to '
                     r'(0x[0-9a-f]+)$', first)
        self.assertTrue(m, first)
        self.assertEqual(m.group(1), self.release_hex())
        # The version it upgrades to is recorded for the next run.
        with io.open(os.path.join(env.VAR, 'data',
                                  'last_mailman_version')) as f:
            self.assertEqual(f.read().strip(), m.group(2))
        text = res.out.replace(m.group(2), u'<HEX_VERSION>', 1)
        self.golden('update', sort_blocks(
            text, u'Updating mailing list: ', u'Updating Usenet watermarks'))
        self.assertEqual(self.log('error'), u'')

    def test_update_twice(self):
        self.upgrade()
        before = self.list_files_digest()
        res = self.run_update()
        self.assert_ok(res)
        self.assertEqual(res.err, u'')
        self.golden('update_again', res.out)
        self.assertEqual(self.list_files_digest(), before)

    def test_update_forced_on_upgraded_data(self):
        # bin/update --force on data that is current already changes no
        # setting, member or request.
        self.upgrade()
        before = dict((l, (self.config_text(l), self.dump_state(l)))
                      for l in self.lists())
        res = self.run_update('--force')
        self.assert_ok(res)
        self.assertEqual(res.err, u'')
        for l in self.lists():
            self.assertEqual((self.config_text(l), self.dump_state(l)),
                             before[l], l)

    def test_stored_files_are_converted(self):
        # bin/update leaves the configuration, the pending and the
        # requests database of every list as pickles of Python 3 with
        # today's versions and no byte string of Python 2 (the message
        # of a bounce probe is stored as bytes); the held messages are
        # not rewritten.
        held = dict((name, self.snapshot_file(name))
                    for name in self.manifest()[1]
                    if name.startswith('data/heldmsg-'))
        self.assertTrue(held)
        self.assert_ok(self.run_update('--force'))
        for listname in self.lists():
            # A list that never pended anything has no pending.pck.
            stored = {'pending.pck': {'version': 3}}
            for name in ('config.pck', 'pending.pck', 'request.pck'):
                path = os.path.join(env.VAR, 'lists', listname, name)
                if name in stored and not os.path.exists(path):
                    continue
                with open(path, 'rb') as f:
                    self.assertEqual(f.read(2), b'\x80\x04', path)
                    f.seek(0)
                    stored[name] = _Unpickler(f).load()
            self.assertEqual(stored['config.pck']['data_version'], 114)
            self.assertEqual(stored['pending.pck']['version'], 3)
            self.assertEqual(stored['request.pck']['version'], (0, 2))
            self.assertEqual(bytes_in(stored['config.pck']), [], listname)
            self.assertEqual(bytes_in(stored['request.pck']), [], listname)
            probes = [v[2] for v in stored['pending.pck'].values()
                      if isinstance(v, tuple) and v[:1] == ('P',)]
            self.assertEqual(sorted(bytes_in(stored['pending.pck'])),
                             sorted(probes), listname)
        for name, data in held.items():
            with open(os.path.join(env.VAR, name), 'rb') as f:
                self.assertEqual(f.read(), data, name)
        self.assertEqual(self.log('error'), u'')

    def test_dumpdb_reads_old_and_new_files(self):
        # Every pickle and marshal file of the snapshot, and what
        # bin/update makes of them.
        def dump(path, *args):
            res = self.run_bin('dumpdb', *(args + (path,)))
            self.assertEqual((res.rc, res.err), (0, u''), path)
            self.assertIn(u'<----- start object 1 ----->\n', res.out, path)
            self.assertTrue(res.out.endswith(u' file -----]\n'), path)
            return res.out
        old = sorted(name for name in self.manifest()[1]
                     if name.endswith(('.pck', '.db')))
        for kind in ('lists/russian/config.', 'lists/rich/request.',
                     'qfiles/shunt/', 'data/heldmsg-', 'archives/private/'):
            self.assertTrue([n for n in old if n.startswith(kind)], kind)
        for name in old:
            dump(os.path.join(env.VAR, name))
        # A byte string of Python 2 shows as bytes, the text it became
        # as text; mailman2-python3 stored text.
        config = [n for n in old if n.startswith('lists/russian/config.')][0]
        description = SC.RUSSIAN['description']
        shown = dump(os.path.join(env.VAR, config))
        if self.MM2PY3:
            self.assertIn(u"'description': '%s'" % description, shown)
            self.assertNotIn(u"b'", shown)
        else:
            self.assertIn(u"b'description': b'", shown)
            self.assertNotIn(description, shown)
        self.assert_ok(self.run_update('--force'))
        new = []
        for top in ('lists', 'data', 'qfiles'):
            for root, dirs, files in os.walk(os.path.join(env.VAR, top)):
                new.extend(os.path.join(root, name) for name in files
                           if name.endswith(('.pck', '.db')))
        self.assertGreaterEqual(len(new), 3 * len(self.lists()))
        for path in new:
            dump(path)
        shown = dump(os.path.join(env.VAR, 'lists', 'russian', 'config.pck'))
        self.assertIn(u"'description': '%s'" % description, shown)
        self.assertNotIn(u"b'", shown)
        # A file that cannot be read ends in a traceback, as it always
        # did.
        path = os.path.join(env.VAR, 'lists', 'russian', 'config.pck')
        with open(path, 'rb') as f:
            data = f.read()
        with open(path + '.cut', 'wb') as f:
            f.write(data[:len(data) // 2])
        res = self.run_bin('dumpdb', '-p', path + '.cut')
        self.assertNotEqual(res.rc, 0)
        self.assertIn(u'CorruptDataError', res.err)
        self.assertEqual(self.log('error'), u'')

    def list_files_digest(self):
        """{path: sha1} of every file under var/lists."""
        found = {}
        base = os.path.join(env.VAR, 'lists')
        for root, dirs, files in os.walk(base):
            for name in files:
                path = os.path.join(root, name)
                with open(path, 'rb') as f:
                    found[os.path.relpath(path, base)] = hashlib.sha1(
                        f.read()).hexdigest()
        return found

    # -- what the lists keep -----------------------------------------------

    def config_text(self, listname):
        res = self.run_bin('config_list', '-o', '-', listname)
        self.assert_ok(res)
        self.assertEqual(res.err, u'')
        return config_values(res.out_bytes)

    def test_config_of_each_list(self):
        self.upgrade()
        for listname in self.lists():
            text = self.config_text(listname)
            self.golden('config_' + listname, text)
        # The text in the old charsets reads as it was written.
        russian = self.list_config('russian')
        for key in ('description', 'welcome_msg', 'digest_footer',
                    'autoresponse_postings_text'):
            self.assertEqual(russian[key], SC.RUSSIAN[key], key)
        rich = self.config_text('rich')
        self.assertIn(SC.GERMAN['description'], rich)
        self.assertIn(SC.JAPANESE_NCR, rich)
        # The header filter rules, where the release had them.
        rules = re.search(r'^header_filter_rules = (.*)$', rich, re.M)
        self.assertEqual(rules.group(1) != u'[]',
                         self.has_step('rich/header_filter_rules'))

    def test_members_of_each_list(self):
        self.upgrade()
        for listname in self.lists():
            parts = []
            for args in MEMBER_VARIANTS:
                res = self.run_bin('list_members', *(args + [listname]))
                self.assert_ok(res)
                self.assertEqual(res.err, u'')
                parts.append(u'$ list_members %s' % u' '.join(args))
                parts.extend(sorted(res.out.splitlines()))
            self.golden('members_' + listname, u'\n'.join(parts))

    def test_state(self):
        self.upgrade()
        states = dict((l, self.dump_state(l)) for l in self.lists())
        if self.site_pending():
            states = self.without_shared_held_ids(states)
        for listname in self.lists():
            self.golden('state_' + listname, states[listname])
        # The names that bin/add_members stored as bytes in the old
        # charset read correctly in the new one.
        state = self.dump_state('russian')
        for addr, name, flags, password in SC.CLI_MEMBERS['russian']:
            self.assertIn(u'  %s name=%s ' % (addr, name), state)
        # Those names (byte strings in KOI8-R where the release used
        # it) and the names that the scenario stored the way the mass
        # subscription page does (as unicode) are the same text now.
        names = [m[:2] for m in SC.CLI_MEMBERS['russian']] + [
            m[:2] for m in SC.MEMBERS['russian']]
        for addr, name in names:
            info = self.member_info('russian', addr)
            self.assertEqual(info['name_type'], 'str', addr)
            self.assertEqual(info['name_hex'], to_text(
                binascii.hexlify(name.encode('utf-8'))), addr)
        # The bounce probe still waits, where the release sent one.
        self.assertEqual(u'> P (grace@example.com, ' in
                         self.dump_state('rich'),
                         self.has_step('rich/bounce-probe'))

    def without_shared_held_ids(self, states):
        """``states`` (list: dump_state text) without the pending
        confirmations of held messages whose request id several lists
        hold.  When bin/update splits a site-wide pending.pck (see
        SitePendingTests), such an entry goes to the first of those lists
        in directory order, which differs between file systems."""
        lists_of = {}
        for listname, state in states.items():
            for rid in re.findall(r'^  (\d+) message ', state, re.M):
                lists_of.setdefault(rid, []).append(listname)
        shared = sorted(r for r, ls in lists_of.items() if len(ls) > 1)
        result = {}
        for listname, state in states.items():
            mine = [r for r in shared if listname in lists_of[r]]
            for rid in mine:
                state = state.replace(u'  <CONFIRM> H (%s)\n' % rid, u'')
                state += u'(a held message confirmation of request %s, ' \
                         u'which another list holds too, is not shown)\n' % rid
            result[listname] = state
        return result

    def test_mixed_case_member(self):
        # A member subscribed as Bob.Upper@Example.COM is found by every
        # tool, whatever the case of the address given.
        self.upgrade()
        addr = 'Bob.Upper@Example.COM'
        res = self.run_bin('find_member', 'bob.upper@example.com')
        self.assert_ok(res)
        self.assertIn(u'rich', res.out)
        for given in (addr, addr.lower()):
            page = self.request('options', 'rich/' + given, method='POST',
                                params=[('password', 'bob-pw')])
            self.assertEqual(page.status, 200)
            self.assertTrue(page.cookies, given)
            self.assertTrue([f for f in page.forms()
                             if 'newpw' in f['fields']], given)
        # Its posts are member posts: delivered, not held.
        self.drop_queued()
        raw = self.raw(u'Hello from Bob\n', sender='bob.upper@EXAMPLE.com',
                       to='rich@' + HOST, subject=u'Case test')
        msgs = self.flow('rich', raw)
        self.assertTrue(self.with_subject(msgs, u'Case test'),
                        [m.rcpttos for m in msgs])
        self.assertNotIn(u'Case test', self.dump_state('rich'))

    # -- requests ----------------------------------------------------------

    def test_held_requests_page(self):
        self.upgrade()
        pages = {}
        for listname in ('rich', 'russian'):
            cookies = self.admin_cookies(listname)
            page = self.request('admindb', listname, cookies=cookies,
                                extra_env={'QUERY_STRING': 'details=all'})
            self.assertEqual(page.status, 200)
            self.page_golden('admindb_' + listname, page)
            pages[listname] = page, cookies
        page, cookies = pages['russian']
        self.assertIn(SC.RUSSIAN['subject_held'], page.text)
        self.drop_queued()
        # Approve the held post of russian: it goes to the members.
        rids = re.findall(r'^  (\d+) message ', self.dump_state('russian'),
                          re.M)
        self.assertEqual(len(rids), 1, rids)
        rid = rids[0]
        form = page.forms()[0]
        self.assertIn(rid, [k for k, v in form['pairs']])
        pairs = [(k, v) for k, v in form['pairs'] if k != rid] + [
            (rid, str(self.mm_constant('APPROVE')))]
        m = re.search(r'admindb/([^?]*)', form['action'])
        res = self.request('admindb', m.group(1), method='POST',
                           params=pairs, cookies=cookies)
        self.assertEqual(res.status, 200)
        self.assertNotIn(SC.RUSSIAN['subject_held'], res.text)
        msgs = self.sent()
        # One post, in one envelope per top level domain.
        approved = self.with_subject(msgs, SC.RUSSIAN['subject_held'])
        self.assertEqual(len(approved), len(msgs))
        regular = [m[0] for m in SC.MEMBERS['russian']] + [
            m[0] for m in SC.CLI_MEMBERS['russian']]
        digest = [m[0] for m in SC.MEMBERS['russian'] if 'digest' in m[3]] + [
            m[0] for m in SC.CLI_MEMBERS['russian'] if 'digest' in m[2]]
        self.assertEqual(
            sorted(r for m in approved for r in m.rcpttos),
            sorted(a.lower() for a in regular if a not in digest))
        self.assertEqual(len(set(normalize_message(m.data)
                                 for m in approved)), 1)
        self.mail_golden('approved_russian', sorted(
            approved, key=lambda m: sorted(m.rcpttos))[0])
        self.assertNotIn(u' message ', self.dump_state('russian'))

    def test_pending_confirmation(self):
        self.upgrade()
        self.drop_queued()
        cookies = dict(self.pending_cookies('plain'))
        self.assertEqual(sorted(cookies), ['C', 'S', 'U'])
        addr, name, password = SC.PENDING_SUBSCRIPTION
        page, params = self.confirm_form('plain', cookies['S'])
        self.assertEqual(page.forms()[0]['fields']['realname'], name)
        res = self.request('confirm', 'plain', method='POST',
                           params=params + [('submit', 'Subscribe')])
        self.assertIn(u'Subscription request confirmed', res.text)
        self.page_golden('confirm_subscription', res)
        self.assertIn(addr, self.members('plain'))
        self.assertEqual(self.member_info('plain', addr)['name_hex'],
                         to_text(binascii.hexlify(name.encode('utf-8'))))
        # The unsubscription and the change of address are confirmed too.
        _, params = self.confirm_form('plain', cookies['U'])
        res = self.request('confirm', 'plain', method='POST',
                           params=params + [('submit', 'Unsubscribe')])
        self.assertIn(u'Unsubscription request confirmed', res.text)
        _, params = self.confirm_form('plain', cookies['C'])
        res = self.request('confirm', 'plain', method='POST',
                           params=params + [('submit', 'Change address')])
        self.assertIn(u'Change of address request confirmed', res.text)
        old, new = SC.PENDING_ADDRESS_CHANGE
        members = self.members('plain')
        self.assertNotIn(SC.PENDING_UNSUBSCRIPTION, members)
        self.assertNotIn(old, members)
        self.assertIn(new, members)
        self.assertEqual(self.pending_cookies('plain'), [])
        self.sent()

    # -- archives ----------------------------------------------------------

    def test_archives_rebuilt(self):
        self.upgrade()
        for listname in self.archived_lists():
            self.assert_ok(self.run_bin('arch', '--wipe', listname))
            for volume in self.volumes_now(listname):
                for page in ('date', 'thread'):
                    path = os.path.join(env.VAR, 'archives', 'private',
                                        listname, volume, page + '.html')
                    with open(path, 'rb') as f:
                        text = f.read().decode('latin-1')
                    m = re.search(r'charset=["\']?([-\w]+)', text)
                    if m:
                        with open(path, 'rb') as f:
                            text = f.read().decode(m.group(1))
                    text = ARCHIVED_ON.sub(r'\1<DATE>', text)
                    self.assertIn(u'<DATE></i>', text)
                    self.golden('archive_%s_%s_%s' % (listname, volume, page),
                                text, normalize=normalize_archive_html)
        # A new post is archived next to the old ones.
        self.drop_queued()
        old = self.archive_articles('rich')
        raw = self.raw(u'After the upgrade.\n', sender='alice@example.com',
                       to='rich@' + HOST, subject=u'Nach dem Update')
        self.flow('rich', raw)
        new = self.archive_articles('rich')
        self.assertEqual(sorted(set(new) - set(old)),
                         ['%06d.html' % len(old)])
        found = [v for a, v in new.items() if a == '%06d.html' % len(old)]
        self.assertEqual(len(found), 1)
        index = self.archive_page('rich', 'index.html')
        for volume in self.archive_volumes('rich') + found:
            self.assertIn(volume, index)
        self.assertIn(u'Nach dem Update',
                      self.archive_page('rich', found[0] + '/date.html'))

    def archive_articles(self, listname):
        """{article file: volume} of a list's archive."""
        base = os.path.join(env.VAR, 'archives', 'private', listname)
        found = {}
        for volume in os.listdir(base):
            if os.path.isdir(os.path.join(base, volume)) and \
                    volume not in ('database', 'attachments'):
                for name in os.listdir(os.path.join(base, volume)):
                    if re.match(r'\d{6}\.html$', name):
                        found[name] = volume
        return found

    def archive_page(self, listname, path):
        with open(os.path.join(env.VAR, 'archives', 'private', listname,
                               path), 'rb') as f:
            return f.read().decode('latin-1')

    def test_public_archive_links(self):
        # The snapshots do not hold the archives/public symlinks (they
        # pointed into the old prefix).  Right after bin/update, before
        # anything else loads the lists, archives/public has a link for
        # each list with a public archive (and the site list of the fresh
        # install), pointing at today's private directory.
        public = os.path.join(env.VAR, 'archives', 'public')
        self.assert_ok(self.run_update())
        if self.is_current():
            # bin/update has nothing to do: the links are those of the
            # fresh install until the lists are saved.
            self.assertEqual(sorted(os.listdir(public)), ['mailman'])
            self.after_update()
        links = {}
        for name in sorted(os.listdir(public)):
            links[name] = os.readlink(os.path.join(public, name))
        # The lists with public archives: those of the snapshot and the
        # site list of the fresh install, by their archive_private
        # (config_list loads, and so upgrades, a list; the links were
        # read before).
        public_lists = [
            l for l in sorted(os.listdir(os.path.join(env.VAR, 'lists')))
            if re.search(r'^archive_private = 0$', self.config_text(l),
                         re.M)]
        self.assertIn('russian', public_lists)
        self.assertNotIn('priv', public_lists)
        expected = dict(
            (l, os.path.join(env.VAR, 'archives', 'private', l))
            for l in public_lists)
        self.assertEqual(links, expected)
        if not self.is_current():
            self.after_update()
        # A post to a list with a public archive is visible through it.
        self.drop_queued()
        raw = self.raw(u'Public.\n', sender='ivanov@example.ru',
                       to='russian@' + HOST, subject=u'Public archive')
        self.flow('russian', raw)
        index = os.path.join(public, 'russian', 'index.html')
        with open(index, 'rb') as f:
            text = f.read().decode('latin-1')
        for volume in self.archive_volumes('russian'):
            self.assertIn(volume, text)
        found = []
        for volume in os.listdir(os.path.join(public, 'russian')):
            path = os.path.join(public, 'russian', volume, 'date.html')
            if os.path.exists(path):
                with io.open(path, 'rb') as f:
                    if b'Public archive' in f.read():
                        found.append(volume)
        self.assertEqual(len(found), 1, found)

    # -- queues and tools ----------------------------------------------------

    def test_unshunt(self):
        # The snapshot's shunted post is delivered by bin/unshunt.
        self.upgrade()
        self.drop_queued()
        res = self.run_bin('unshunt')
        self.assert_ok(res)
        self.check_unshunted()
        self.assertEqual(self.queue_all('shunt'), [])

    def check_unshunted(self):
        """The snapshot's shunted post is delivered by bin/unshunt."""
        msgs = self.sent()
        self.assertEqual(len(msgs), self.snapshot_shunted(),
                         [m.rcpttos for m in msgs])
        self.assertTrue(self.with_subject(msgs, u'Shunted post'))
        self.mail_golden('unshunted_delivered', msgs[0])

    def queue_listing(self):
        lines = []
        base = os.path.join(env.VAR, 'qfiles')
        for name in sorted(os.listdir(base)):
            for f in sorted(os.listdir(os.path.join(base, name))):
                lines.append(u'%s/%s' % (name, re.sub(QFILE[0], QFILE[1], f)))
        return u'\n'.join(lines)

    def test_tools_run_clean(self):
        self.upgrade()
        res = self.run_bin('check_db', '-a', '-v')
        self.assert_ok(res)
        self.assertEqual(res.err, u'')
        self.golden('check_db', sort_blocks(res.out, u'List: '))
        self.env['MMTEST_MTA'] = 'Manual'
        res = self.run_bin('genaliases')
        self.assert_ok(res)
        self.assertEqual(res.err, u'')
        self.golden('genaliases', sort_blocks(res.out, u'## '))

    # -- text in the old charset -------------------------------------------

    def test_russian_text_recoded(self):
        # The russian list's text, which the old release stored in its
        # charset for Russian (KOI8-R up to 2.1.18, which today's code
        # recodes to UTF-8 for data older than data_version 108), reads as
        # the scenario wrote it in config_list and in the rebuilt archive.
        charset = self.old_charset('ru')
        stored = self.snapshot_file('lists/russian/config.pck')
        self.assertIn(SC.RUSSIAN['description'].encode(charset), stored)
        if charset != 'utf-8':
            self.assertNotIn(SC.RUSSIAN['description'].encode('utf-8'),
                             stored)
        self.upgrade()
        config = self.list_config('russian')
        for key in RUSSIAN_SETTINGS:
            self.assertEqual(config[key], SC.RUSSIAN[key], key)
        self.assert_ok(self.run_bin('arch', '--wipe', 'russian'))
        pages = self.archive_texts('russian')
        for key in ('subject_hello', 'subject_question'):
            self.assertTrue([p for p in pages.values()
                             if u'[russian] ' + SC.RUSSIAN[key] in p], key)
        for key in ('body_hello', 'body_reply', 'body_question'):
            line = SC.RUSSIAN[key].split(u'\n')[0]
            self.assertTrue([p for p in pages.values() if line in p], key)
        names = dict((m[0].lower(), m[1]) for m in
                     SC.MEMBERS['russian'] + SC.CLI_MEMBERS['russian'])
        for addr in RUSSIAN_POSTERS:
            self.assertTrue([p for p in pages.values()
                             if names[addr] in p], addr)

    def archive_texts(self, listname):
        """{path: text} of the pages of a list's archive volumes as they
        are now (mailman2-python3 left some unbuilt), each decoded with
        the charset it declares."""
        base = os.path.join(env.VAR, 'archives', 'private', listname)
        found = {}
        for volume in self.volumes_now(listname):
            for name in os.listdir(os.path.join(base, volume)):
                if not name.endswith('.html'):
                    continue
                with open(os.path.join(base, volume, name), 'rb') as f:
                    data = f.read()
                m = re.search(br'charset=["\']?([-\w]+)', data)
                found[volume + '/' + name] = data.decode(
                    m.group(1).decode('ascii') if m else 'latin-1')
        return found

    def test_show_owners_is_the_site_default(self):
        # As every new option: the lists that are upgraded get what the
        # site has set (without that 0, as the config_* golden files show).
        self.env['MMTEST_SETTINGS'] = repr({'DEFAULT_SHOW_OWNERS': 2})
        self.upgrade()
        for listname in self.lists():
            self.assertEqual(
                self.list_config(listname)['show_owners'], 2, listname)

    # -- pages -------------------------------------------------------------

    def test_listinfo_pages(self):
        self.upgrade()
        page = self.request('listinfo', 'rich')
        self.assertEqual(page.status, 200)
        self.assertIn(SC.GERMAN['description'], page.text)
        self.page_golden('listinfo_rich', page)



class Koi8RussianTests(object):
    """For a snapshot whose release kept Russian in KOI8-R (up to 2.1.18):
    the list's own templates are recoded with its settings."""

    def test_russian_listinfo_template_is_recoded(self):
        self.assertEqual(self.old_charset('ru'), 'koi8-r')
        template = os.path.join(env.VAR, 'lists', 'russian', 'ru',
                                'listinfo.html')
        with open(template, 'rb') as f:
            self.assertRaises(UnicodeDecodeError, f.read().decode, 'utf-8')
        self.upgrade()
        with open(template, 'rb') as f:
            self.assertIn(SC.RUSSIAN['listinfo'], f.read().decode('utf-8'))
        page = self.request('listinfo', 'russian')
        self.assertEqual(page.status, 200)
        self.assertIn('charset=utf-8', page.header('Content-Type'))
        text = page.body.decode('utf-8')
        self.assertIn(SC.RUSSIAN['listinfo'], text)
        self.assertIn(SC.RUSSIAN['description'], text)



class Utf8RussianTests(object):
    """For a snapshot whose release kept Russian in UTF-8 (from 2.1.19)."""

    def test_russian_listinfo_template(self):
        # The list's own template and its settings are UTF-8 before and
        # after bin/update, so the page reads as Russian.
        self.assertEqual(self.old_charset('ru'), 'utf-8')
        self.upgrade()
        page = self.request('listinfo', 'russian')
        self.assertEqual(page.status, 200)
        self.assertIn('charset=utf-8', page.header('Content-Type'))
        text = page.body.decode('utf-8')
        self.assertIn(SC.RUSSIAN['listinfo'], text)
        self.assertIn(SC.RUSSIAN['description'], text)



class Mm2Py3CharsetTests(object):
    """For a snapshot of mailman2-python3, which sends every language in
    UTF-8: so does mm2 after bin/update, for the German
    list too, losing nothing ISO-8859-1 lacks; its own templates, which
    mailman2-python3 kept in UTF-8, read and save as UTF-8."""

    TEXT = u'<p>Willkommen, sch\xf6ne Gr\xfc\xdfe \u2013 \u20ac</p>'

    def test_german_template_edited_on_the_port(self):
        with io.open(os.path.join(env.PREFIX, 'templates', 'de',
                                  'listinfo.html'), 'rb') as f:
            distro = f.read().decode('iso-8859-1')
        langdir = os.path.join(env.VAR, 'lists', 'rich', 'de')
        if not os.path.isdir(langdir):
            os.mkdir(langdir)
        path = os.path.join(langdir, 'listinfo.html')
        with io.open(path, 'wb') as f:
            f.write(re.sub(r'(?i)</body>', self.TEXT + u'</body>', distro,
                           count=1).encode('utf-8'))
        self.upgrade()
        page = self.request('listinfo', 'rich')
        self.assertEqual(page.status, 200)
        self.assertIn('charset=utf-8', page.header('Content-Type'))
        self.assertIn(self.TEXT, page.body.decode('utf-8'))
        self.assertIn(SC.GERMAN['description'], page.text)
        # edithtml shows it so, and saves what the browser sends back.
        cookies = self.admin_cookies('rich')
        page = self.request('edithtml', 'rich/listinfo.html',
                            cookies=cookies)
        self.assertEqual(page.status, 200)
        self.assertIn('charset=utf-8', page.header('Content-Type'))
        form = page.forms()[-1]
        code = form['fields']['html_code']
        self.assertIn(self.TEXT, code)
        code = code.replace(u'Willkommen', u'Hallo \u0416')
        pairs = [(k, v.encode('utf-8'))
                 for k, v in edit(form['pairs'], {'html_code': code})]
        m = re.search(r'edithtml/([^?]*)$', form['action'])
        res = self.request('edithtml', m.group(1), method='POST',
                           params=pairs, cookies=cookies)
        self.assertIn(u'HTML erfolgreich aktualisiert', res.text)
        with io.open(path, 'rb') as f:
            saved = f.read().decode('utf-8')
        self.assertIn(self.TEXT.replace(u'Willkommen', u'Hallo \u0416'),
                      saved)

    def assert_utf8_text(self, data, *texts):
        """Every text part of the mail data is UTF-8 (or ASCII), and
        together they hold texts.  The messages a MIME digest holds keep
        their own charsets and are left out."""
        msg = email.message_from_bytes(data)
        found = []

        def walk(part):
            yield part
            if (part.is_multipart()
                    and part.get_content_type() != 'message/rfc822'):
                for sub in part.get_payload():
                    for p in walk(sub):
                        yield p

        for part in walk(msg):
            if part.get_content_maintype() != 'text':
                continue
            charset = part.get_content_charset() or 'us-ascii'
            self.assertIn(charset, ('utf-8', 'us-ascii'),
                          part.as_string()[:500])
            found.append(part.get_payload(decode=True).decode(charset))
        joined = u'\n'.join(found)
        for text in texts:
            self.assertIn(text, joined)
        return msg

    def test_post_digest_and_archive(self):
        self.upgrade()
        self.sent()
        subject = u'Gr\xfc\xdfe \u2013 \u20ac'
        body = u'Sch\xf6n: \u0416 \u20ac\n'
        raw = self.make_message('alice@example.com', 'rich@' + HOST,
                                subject, body, charset='utf-8')
        msgs = self.flow('rich', raw)
        self.assertEqual(self.log('error'), u'')
        # The footer (msg_footer, personalized) is the list's German text.
        mail = self.only(msgs, 'Bob.Upper@Example.COM')
        msg = self.assert_utf8_text(mail.data, body, u'Mailingliste',
                                    u'F\xfcr Bob Upper')
        self.assertIn(subject, decode_rfc2047(msg['Subject']))
        # The MIME digest of carol.
        self._withlist('send_digest_now', 'rich')
        digests = self.sent()
        digest = self.only(digests, 'carol@example.com')
        self.assert_utf8_text(digest.data, subject)
        # The archived article.
        base = os.path.join(env.VAR, 'archives', 'private', 'rich')
        pages = []
        for volume in self.volumes_now('rich'):
            for name in os.listdir(os.path.join(base, volume)):
                if re.match(r'\d+\.html$', name):
                    with open(os.path.join(base, volume, name), 'rb') as f:
                        data = f.read()
                    if body.strip().encode('utf-8') in data:
                        pages.append(data)
        self.assertEqual(len(pages), 1)
        self.assertIn(b'charset=utf-8', pages[0])
        self.assertIn(subject, pages[0].decode('utf-8'))



class QueueUpdateTests(object):
    """For a snapshot of a release from 2.1.5 on, older than the one under
    test: bin/update rewrites its .pck queue files, and the messages in
    them are still processed afterwards."""

    def test_queued_messages(self):
        # The message the snapshot left in qfiles/in is delivered after
        # bin/update; the snapshot's shunted message is delivered when it
        # is unshunted.
        self.upgrade()
        before = self.queue_listing()
        self.drain()
        after = self.queue_listing()
        queued = list(self.smtp.messages)
        self.smtp.clear()
        self.assertTrue(self.with_subject(queued,
                                          SC.RUSSIAN['subject_queued']))
        self.golden('queues', u'before:\n%s\nafter:\n%s' % (before, after))
        self.assertEqual(self.log('error'), u'')
        self.assertEqual(len(self.queue_all('shunt')),
                         self.snapshot_shunted())
        res = self.run_bin('unshunt')
        self.assert_ok(res)
        self.check_unshunted()
        self.assertEqual(self.queue_all('shunt'), [])

    def test_queued_message_is_delivered(self):
        self.check_shunt = False
        self.upgrade()
        msgs = self.sent()
        self.assertEqual(self.log('error'), u'')
        self.assertEqual(len(self.queue_all('shunt')),
                         self.snapshot_shunted())
        self.assertTrue(self.with_subject(msgs,
                                          SC.RUSSIAN['subject_queued']))



class CurrentDataTests(object):
    """For a snapshot that carries the version of the release under test:
    bin/update sees nothing to do, and each list is converted when it is
    first loaded."""

    def test_loads_without_update(self):
        lmv = os.path.join(env.VAR, 'data', 'last_mailman_version')
        with io.open(lmv) as f:
            self.assertEqual(f.read().strip(), self.current_hex())
        before = self.list_files_digest()
        res = self.run_update()
        self.assert_ok(res)
        self.assertEqual(res.err, u'')
        self.assertEqual(res.out, u'No updates are necessary.\n')
        self.assertEqual(self.list_files_digest(), before)
        with io.open(lmv) as f:
            self.assertEqual(f.read().strip(), self.current_hex())
        # The first tool that loads a list converts it, with its
        # pending and requests databases.
        for listname in self.lists():
            state = self.dump_state(listname)
            self.assertNotEqual(self.manifest()[0]['data_version'], '114')
            self.assertIn(u'data_version: 114\n', state)
            self.assertTrue(self.config_text(listname))
            res = self.run_bin('list_members', listname)
            self.assert_ok(res)
            self.assertTrue(res.out.strip(), listname)
            for name in ('config.pck', 'pending.pck', 'request.pck'):
                path = os.path.join(env.VAR, 'lists', listname, name)
                if name == 'pending.pck' and not os.path.exists(path):
                    continue
                with open(path, 'rb') as f:
                    self.assertEqual(f.read(2), b'\x80\x04',
                                     (listname, name))
        self.assertEqual(self.log('error'), u'')



class QueueDeliveredTests(object):
    """For a snapshot whose queued message survives bin/update: that of
    the release under test (bin/update has nothing to do) and that of
    2.1.3, whose .db/.msg queue entry bin/update's code for the old queue
    format parses into a Message before queueing it again."""

    def test_queued_message_is_delivered(self):
        self.upgrade()
        msgs = self.sent()
        self.assertEqual(self.log('error'), u'')
        self.assertEqual(len(self.queue_all('shunt')),
                         self.snapshot_shunted())
        queued = self.with_subject(msgs, SC.RUSSIAN['subject_queued'])
        self.assertTrue(queued)
        self.assertEqual(len(queued), len(msgs))
        self.mail_golden('queued_delivered', sorted(
            queued, key=lambda m: sorted(m.rcpttos))[0])



def stored_form(value):
    """A value read by _Unpickler in a form that compares the type of
    everything in it, an instance as its attributes."""
    if isinstance(value, _Stub):
        return ('instance', stored_form(value.__dict__))
    if isinstance(value, dict):
        return dict((stored_form(k), stored_form(v))
                    for k, v in value.items())
    if isinstance(value, (list, tuple)):
        return (type(value).__name__, tuple(stored_form(v) for v in value))
    return (type(value).__name__, value)



class Mm2Py3Tests(object):
    """For a snapshot of mailman2-python3, which stored every string as
    text: bin/update writes its files in today's format and decodes
    nothing in them."""

    def stored(self, data):
        return _Unpickler(io.BytesIO(data)).load()

    def test_values_are_those_of_mailman2_python3(self):
        versions = {'config.pck': ('data_version', 112, 114),
                    'pending.pck': ('version', 2, 3),
                    'request.pck': ('version', (0, 1), (0, 2))}
        theirs = dict(
            (name, self.stored(self.snapshot_file(name)))
            for name in self.manifest()[1]
            if name.startswith('lists/')
            and os.path.basename(name) in versions)
        self.assertEqual(
            sorted(set(os.path.basename(name) for name in theirs)),
            sorted(versions))
        self.assert_ok(self.run_update())
        for name, their in sorted(theirs.items()):
            key, old, new = versions[os.path.basename(name)]
            with open(os.path.join(env.VAR, name), 'rb') as f:
                data = f.read()
            self.assertEqual(data[:2], b'\x80\x04', name)
            mine = self.stored(data)
            self.assertEqual((their.pop(key), mine.pop(key)), (old, new),
                             name)
            if key == 'data_version':
                # What Mailman.versions adds to a list of 2.1.39 too.
                self.assertEqual(mine.pop('useropts_version'), 1)
                # New in mm2.
                self.assertEqual(mine.pop('show_owners'), 0)
            # The message of a bounce probe is stored as its bytes.
            for cookie, record in their.items():
                if isinstance(record, tuple) and record[:1] == ('P',):
                    self.assertIsInstance(mine[cookie][2], bytes, name)
                    their[cookie] = record[:2] + record[3:]
                    mine[cookie] = mine[cookie][:2] + mine[cookie][3:]
            self.assertEqual(stored_form(mine), stored_form(their), name)
        # The text is there, and is text: a Russian description and
        # member name, the name of a subscriber who waits for approval.
        russian = stored_form(theirs['lists/russian/config.pck'])
        self.assertEqual(russian[('str', 'description')],
                         ('str', SC.RUSSIAN['description']))
        for addr, name, flags, password in SC.CLI_MEMBERS['russian']:
            self.assertEqual(russian[('str', 'usernames')][('str', addr)],
                             ('str', name))
        self.assertEqual(self.log('error'), u'')



class SitePendingTests(object):
    """For a snapshot of a release before 2.1.5, which kept the pending
    confirmations of all lists in one data/pending.pck.  bin/update
    hands each entry to the lists it may belong to, as its comments say:
    a subscription to every list the address is not a member of, an
    unsubscription or change of address to every list it is a member of,
    a re-enable notice to the list it names, and a held message to the
    first list (in directory order) that holds a request with its id;
    a second entry with the same id is dropped with a warning.  The
    extra entries expire with the others.  Request ids are per list, so
    the cookie that survives may be the one mailed for another list's
    held post with the same id (see KNOWN-BUGS, Observations: "When
    bin/update splits the site-wide data/pending.pck")."""

    def held_ids(self, listname):
        return re.findall(r'^  <CONFIRM> H \((\d+)\)$',
                          self.dump_state(listname), re.M)

    def test_site_pending_split(self):
        self.assertTrue(self.site_pending())
        res = self.upgrade()
        self.assertIn(u'Updating Mailman 2.1.4 pending.pck database\n'
                      u'WARNING: Ignoring duplicate pending ID: 1.\n',
                      res.out)
        self.assertFalse(os.path.exists(
            os.path.join(env.VAR, 'data', 'pending.pck')))
        lists = sorted(os.listdir(os.path.join(env.VAR, 'lists')))
        types = dict((l, sorted(t for t, c in self.pending_cookies(l)))
                     for l in lists)
        # The subscription of victor, a member of none of the lists, is
        # pended to each of them; the unsubscription and the change of
        # address of plain's members to plain only.
        for listname in lists:
            self.assertIn('S', types[listname], listname)
        self.assertEqual(types['plain'], ['C', 'S', 'U'])
        # The re-enable notices name rich.
        self.assertEqual([l for l in lists if 'E' in types[l]], ['rich'])
        # Held messages: rich holds requests 1 and 2, russian request 1.
        # The snapshot pended three; two are left, request 2 on rich and
        # request 1 on one of the two lists.
        self.assertEqual(sorted(r for l in lists for r in
                                re.findall(r'^  (\d+) message ',
                                           self.dump_state(l), re.M)),
                         ['1', '1', '2'])
        held = dict((l, self.held_ids(l)) for l in ('rich', 'russian'))
        self.assertIn('2', held['rich'])
        self.assertEqual(sorted(held['rich'] + held['russian']),
                         ['1', '2'])
        self.assertEqual(sum(t.count('H') for t in types.values()), 2)


# One class per snapshot, with the tests that apply to its release.



class Upgrade213Test(UpgradeTests, Koi8RussianTests, QueueDeliveredTests,
                     SitePendingTests, UpgradeBase):
    SNAPSHOT = '2.1.3'



class Upgrade215Test(UpgradeTests, Koi8RussianTests, QueueUpdateTests,
                     UpgradeBase):
    SNAPSHOT = '2.1.5'



class Upgrade219Test(UpgradeTests, Koi8RussianTests, QueueUpdateTests,
                     UpgradeBase):
    SNAPSHOT = '2.1.9'



class Upgrade2114Test(UpgradeTests, Koi8RussianTests, QueueUpdateTests,
                      UpgradeBase):
    SNAPSHOT = '2.1.14'



class Upgrade2120Test(UpgradeTests, Utf8RussianTests, QueueUpdateTests,
                      UpgradeBase):
    SNAPSHOT = '2.1.20'



class Upgrade2129Test(UpgradeTests, Utf8RussianTests, QueueUpdateTests,
                      UpgradeBase):
    SNAPSHOT = '2.1.29'



class Upgrade2133Test(UpgradeTests, Utf8RussianTests, QueueUpdateTests,
                      UpgradeBase):
    SNAPSHOT = '2.1.33'



class Upgrade2139Test(UpgradeTests, Utf8RussianTests, QueueDeliveredTests,
                      CurrentDataTests, UpgradeBase):
    SNAPSHOT = '2.1.39'


# mailman2-python3, jaredmauch's and cPanel's: 2.1.39's data as Python 3
# pickles it, which bin/update takes for 2.1.39's.



class UpgradeJaredmauchTest(UpgradeTests, Utf8RussianTests,
                            Mm2Py3CharsetTests, QueueDeliveredTests,
                            Mm2Py3Tests, UpgradeBase):
    SNAPSHOT = 'jaredmauch'
    MM2PY3 = True



class UpgradeCpanelTest(UpgradeTests, Utf8RussianTests, Mm2Py3CharsetTests,
                        QueueDeliveredTests, Mm2Py3Tests, UpgradeBase):
    SNAPSHOT = 'cpanel'
    MM2PY3 = True
