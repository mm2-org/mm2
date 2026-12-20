# -*- coding: utf-8 -*-
"""Mailman.MailList, Mailman.Deliverer and Mailman.ListAdmin in process:
the parts that the mail flow and the web pages do not reach, or reach
only with settings the e2e tests cannot change (mm_cfg values are patched
here).

Notices that Mailman sends are taken from the virgin queue, where
Message.send() puts them; the log files are read from var/logs."""
from __future__ import print_function

import email
import errno
import glob
import io
import marshal
import os
import pickle
import shutil
import socket
import tarfile
import unittest

from mmtest import env
from mmtest.compat import text_type
from unit.base import UnitTestCase

JOERG_TEXT = u'J\xf6rg'
HOST = 'localhost.localdomain'



class MailListTestCase(UnitTestCase):
    def setUp(self):
        UnitTestCase.setUp(self)
        from Mailman import (Errors, MailList, Message, Pending, Utils,
                             mm_cfg)
        from Mailman.Logging.Syslog import syslog
        from Mailman.UserDesc import UserDesc
        self.Errors = Errors
        self.MailList = MailList
        self.Message = Message
        self.Pending = Pending
        self.Utils = Utils
        self.mm_cfg = mm_cfg
        self.UserDesc = UserDesc
        # Log files left open by an earlier test point into the var/
        # that setUp replaced.
        syslog.close()
        self.addCleanup(syslog.close)
        self.mlist = self.reopen_list(self.make_list('u'))

    def other_list(self, name, *members, **attrs):
        """Make another list with members and attributes; it is saved and
        left unlocked."""
        mlist = self.make_list(name)
        for addr in members:
            mlist.addNewMember(addr, password='pw')
        for key, value in attrs.items():
            setattr(mlist, key, value)
        mlist.Save()
        mlist.Unlock()
        return mlist

    def log(self, name):
        from Mailman.Logging.Syslog import syslog
        syslog.close()
        path = os.path.join(env.VAR, 'logs', name)
        if not os.path.exists(path):
            return u''
        with io.open(path, encoding='utf-8', errors='replace') as fp:
            return fp.read()

    def queued(self, queue='VIRGINQUEUE_DIR'):
        """Take the messages out of a queue: [(msg, msgdata)]."""
        from Mailman.Queue.sbcache import get_switchboard
        sw = get_switchboard(getattr(self.mm_cfg, queue))
        res = []
        for filebase in sorted(sw.files()):
            msg, data = sw.dequeue(filebase)
            sw.finish(filebase)
            res.append((msg, data))
        return res

    def message(self, text):
        return email.message_from_string(text, self.Message.Message)

    def body(self, msg):
        """The text of every text part of msg, joined."""
        return u''.join(
            p.get_payload(decode=True).decode('utf-8', 'replace')
            for p in msg.walk()
            if not p.is_multipart() and p.get_content_maintype() == 'text')


# -- MailList: loading, saving and the list object --------------------------



class ExtendTest(MailListTestCase):
    """lists/<name>/extend.py may define extend(mlist), which is called
    on every list object."""

    def write_extend(self, text):
        path = os.path.join(self.mlist.fullpath(), 'extend.py')
        with open(path, 'w') as fp:
            fp.write(text)

    def test_extend_function_is_called(self):
        self.write_extend('def extend(mlist):\n    mlist.extended = 42\n')
        self.mlist.Unlock()
        self.assertEqual(self.MailList.MailList('u', lock=0).extended, 42)

    def test_extend_file_without_function(self):
        self.write_extend('x = 1\n')
        self.mlist.Unlock()
        mlist = self.MailList.MailList('u', lock=0)
        self.assertFalse(hasattr(mlist, 'x'))

    def test_unreadable_extend_file_is_logged(self):
        os.mkdir(os.path.join(self.mlist.fullpath(), 'extend.py'))
        self.mlist.Unlock()
        self.MailList.MailList('u', lock=0)
        self.assertIn(u'IOError reading list extension: [Errno 21] Is a '
                      u'directory', self.log('error'))



class ReprTest(MailListTestCase):
    def test_repr_shows_the_lock(self):
        self.assertTrue(repr(self.mlist).startswith(
            '<mailing list "u" (locked) at '))
        self.mlist.Unlock()
        self.assertTrue(repr(self.mlist).startswith(
            '<mailing list "u" (unlocked) at '))



class CreateTest(MailListTestCase):
    def test_existing_list(self):
        mlist = self.MailList.MailList()
        self.assertRaises(self.Errors.MMListAlreadyExistsError,
                          mlist.Create, 'u', 'owner@example.com', 'pw')

    def test_non_ascii_language_encodes_ascii_prefixes_as_needed(self):
        self.assertEqual(self.mlist.encode_ascii_prefixes, 0)
        self.patch(self.mm_cfg, 'DEFAULT_SERVER_LANGUAGE', 'ja')
        mlist = self.make_list('j')
        self.assertEqual(mlist.preferred_language, 'ja')
        self.assertEqual(mlist.encode_ascii_prefixes, 2)

    def test_config_categories_in_order(self):
        cats = self.mlist.GetConfigCategories()
        self.assertEqual(cats.keys(),
                         list(self.mm_cfg.ADMIN_CATEGORIES))
        self.assertEqual(cats.values(),
                         [cats[k] for k in self.mm_cfg.ADMIN_CATEGORIES])
        self.assertEqual([k for k, v in cats.items()],
                         list(self.mm_cfg.ADMIN_CATEGORIES))



class LoadTest(MailListTestCase):
    def setUp(self):
        MailListTestCase.setUp(self)
        self.mlist.addNewMember('a@example.com', password='pw')
        # Two saves: the second keeps the first as config.pck.last.
        self.mlist.Save()
        self.mlist.Save()
        self.mlist.Unlock()
        self.dir = self.mlist.fullpath()

    def path(self, name):
        return os.path.join(self.dir, name)

    def test_config_pck_without_a_dictionary(self):
        with open(self.path('config.pck'), 'wb') as fp:
            pickle.dump([1, 2], fp, 1)
        mlist = self.MailList.MailList('u', lock=0)
        self.assertTrue(mlist.isMember('a@example.com'))
        log = self.log('error')
        self.assertIn(u"couldn't load config file %s\nLoad() expected to "
                      u"return a dictionary" % self.path('config.pck'), log)
        self.assertIn(u'fixing corrupt config file, using: %s' %
                      self.path('config.pck.last'), log)
        # The bad file is moved aside, the backup copied in its place and
        # to a safety copy.
        for name in ('config.pck.corrupt', 'config.pck.safety'):
            self.assertTrue(os.path.exists(self.path(name)), name)
        with open(self.path('config.pck'), 'rb') as fp:
            self.assertIsInstance(pickle.load(fp), dict)

    def test_old_config_db_last_is_used_and_copied(self):
        # A list of before 2.1a3 kept a marshal in config.db; with only
        # config.db.last readable, that is loaded and copied to config.db.
        from Mailman import Storage
        with open(self.path('config.pck'), 'rb') as fp:
            state = Storage.load_config(fp)
        os.remove(self.path('config.pck'))
        os.remove(self.path('config.pck.last'))
        with open(self.path('config.db.last'), 'wb') as fp:
            # Version 2 is the newest format that Python 2 reads too.
            marshal.dump(state, fp, 2)
        # Opened locked: the lock is already held when the copy is made.
        mlist = self.MailList.MailList('u')
        self._lists.append(mlist)
        self.assertTrue(mlist.Locked())
        self.assertTrue(mlist.isMember('a@example.com'))
        self.assertIn(u'fixing corrupt config file, using: %s' %
                      self.path('config.db.last'), self.log('error'))
        for name in ('config.db', 'config.db.safety'):
            self.assertTrue(os.path.exists(self.path(name)), name)
        self.assertFalse(os.path.exists(self.path('config.db.corrupt')))

    def test_all_fallbacks_corrupt(self):
        for name in ('config.pck', 'config.pck.last'):
            with open(self.path(name), 'wb') as fp:
                fp.write(b'garbage')
        self.assertRaises(self.Errors.MMCorruptListDatabaseError,
                          self.MailList.MailList, 'u', lock=0)
        self.assertIn(u'All u fallbacks were corrupt, giving up',
                      self.log('error'))



def public(mlist):
    """The attributes of a list that Save() stores, each _BounceInfo as
    its attributes (the class has no __eq__)."""
    def plain(value):
        if type(value).__name__ == '_BounceInfo':
            return ('_BounceInfo', plain(vars(value)))
        if type(value) in (list, tuple):
            return type(value)(plain(x) for x in value)
        if type(value) is dict:
            return {k: plain(v) for k, v in value.items()}
        return value
    return {k: plain(v) for k, v in vars(mlist).items()
            if not k.startswith('_') and not callable(v)}



class LegacyListTest(MailListTestCase):
    """A list that Mailman 2.1.39 saved under Python 2: a Russian list
    with 8-bit bytes in a password and lone surrogates in names
    (config-surrogates.pck, tests/fixtures/py2/MANIFEST.txt)."""

    def setUp(self):
        MailListTestCase.setUp(self)
        from Mailman import Storage
        self.Storage = Storage
        self.install(os.path.join(env.SRC, 'tests', 'fixtures', 'py2',
                                  'config-surrogates.pck'))

    def install(self, source=None, data=None, name='surr'):
        listdir = os.path.join(self.mm_cfg.LIST_DATA_DIR, name)
        os.mkdir(listdir)
        self.config = os.path.join(listdir, 'config.pck')
        if source:
            shutil.copy(source, self.config)
        else:
            with open(self.config, 'wb') as fp:
                fp.write(data)
        # Not written this very second: MailList compares the time of the
        # file with that of its last load, in whole seconds.
        os.utime(self.config, (1700000000, 1700000000))
        with open(self.config, 'rb') as fp:
            self.legacy = fp.read()

    def read(self, name='config.pck'):
        with open(os.path.join(os.path.dirname(self.config), name),
                  'rb') as fp:
            return fp.read()

    def load_unlocked(self):
        # As Load() reads the file, without the upgrade of CheckVersion().
        mlist = self.MailList.MailList()
        mlist.InitTempVars('surr')
        mlist.Load(check_version=False)
        return mlist

    def test_loading_converts_in_memory_and_writes_nothing(self):
        first = self.load_unlocked()
        second = self.load_unlocked()
        self.assertEqual(public(first), public(second))
        self.assertEqual(first.data_version, 112)
        self.assertEqual(first.usernames['bytes@example.com'],
                         u'\u041e\u043b\u044c\u0433\u0430')
        self.assertEqual(first.passwords['bytes@example.com'],
                         u'p\udce4sswort')
        self.assertEqual(self.read(), self.legacy)
        self.assertEqual(os.listdir(os.path.dirname(self.config)),
                         ['config.pck'])

    def check_upgraded(self):
        self.assertEqual(self.read()[:2], b'\x80\x04')
        with open(self.config, 'rb') as fp:
            stored = self.Storage.load_pickle(fp)
        self.assertEqual(stored['data_version'], 113)
        self.assertEqual(stored['passwords']['bytes@example.com'],
                         u'p\udce4sswort')
        self.assertEqual(self.read('config.pck.last'), self.legacy)

    def test_opening_locked_saves_the_new_format(self):
        mlist = self.MailList.MailList('surr')
        self._lists.append(mlist)
        self.assertEqual(mlist.data_version, 113)
        self.check_upgraded()

    def test_opening_unlocked_upgrades_under_the_lock(self):
        # CheckVersion() takes the lock for the upgrade, as for every
        # change of data_version.
        mlist = self.MailList.MailList('surr', lock=0)
        self.assertFalse(mlist.Locked())
        self.assertEqual(mlist.data_version, 113)
        self.check_upgraded()

    def test_load_change_save_keeps_the_values(self):
        mlist = self.MailList.MailList('surr')
        self._lists.append(mlist)
        before = public(mlist)
        self.assertEqual(mlist.getMemberName('emoji@example.com'),
                         u'Emoji \ud83d Fan')
        self.assertEqual(mlist.getMemberName('cesu@example.com'),
                         u'Bad \udce4 utf8')
        self.assertEqual(mlist.subject_prefix, u'[x \ude00] ')
        mlist.description = u'Changed'
        mlist.Save()
        mlist.Unlock()
        again = self.MailList.MailList('surr', lock=0)
        before['description'] = u'Changed'
        self.assertEqual(public(again), before)

    def test_an_8bit_password_is_compared_as_its_bytes(self):
        mlist = self.MailList.MailList('surr', lock=0)
        stored = b'p\xe4sswort'.decode('ascii', 'surrogateescape')
        self.assertEqual(mlist.getMemberPassword('bytes@example.com'), stored)
        self.assertEqual(
            mlist.authenticateMember('bytes@example.com', stored), stored)
        self.assertEqual(
            mlist.authenticateMember('bytes@example.com', u'p\xe4sswort'), 0)

    def variant(self, name, **attrs):
        """Install the list of self.mlist as Python 2 would have stored
        it with attrs (pickle protocol 3 writes bytes as the reader gives
        a Python 2 str)."""
        with open(os.path.join(self.mlist.fullpath(), 'config.pck'),
                  'rb') as fp:
            state = self.Storage.load_config(fp)
        state['data_version'] = 112
        state.update(attrs)
        self.install(data=pickle.dumps(state, 3), name=name)

    def test_text_that_is_not_in_the_charset_of_the_list(self):
        # ISO-8859-1 bytes in a Japanese (EUC-JP) list.
        self.variant('ja', preferred_language=b'ja', description=b'caf\xe9')
        mlist = self.MailList.MailList('ja')
        self._lists.append(mlist)
        self.assertEqual(mlist.description, u'caf\udce9')
        before = public(mlist)
        mlist.Save()
        mlist.Unlock()
        again = self.MailList.MailList('ja', lock=0)
        self.assertEqual(public(again), before)

    def test_keys_that_read_as_the_same_text(self):
        self.variant('twice', members={b'a@example.com': 0,
                                       u'a@example.com': u'A@example.com'})
        mlist = self.MailList.MailList('twice', lock=0)
        self.assertEqual(mlist.members, {'a@example.com': 0})
        self.assertIn(u"list attribute members: two keys read as "
                      u"'a@example.com', the first is kept",
                      self.log('error'))



class SiteThing(object):
    """What the code of a site might keep in a list attribute."""



class SaveTest(MailListTestCase):
    def test_failed_write_keeps_the_old_state(self):
        from Mailman import Storage

        def failing_dump(*args):
            raise IOError(28, 'No space left on device')

        self.mlist.Save()
        with open(os.path.join(self.mlist.fullpath(), 'config.pck'),
                  'rb') as fp:
            before = fp.read()
        self.patch(Storage, 'dump', failing_dump)
        self.mlist.addNewMember('a@example.com', password='pw')
        self.assertRaises(IOError, self.mlist.Save)
        self.assertIn(u'Failed config.pck write, retaining old state.\n'
                      u'[Errno 28] No space left on device',
                      self.log('error'))
        # The temporary file is removed and config.pck is untouched.
        self.assertEqual(glob.glob(os.path.join(self.mlist.fullpath(),
                                                'config.pck.tmp*')), [])
        with open(os.path.join(self.mlist.fullpath(), 'config.pck'),
                  'rb') as fp:
            self.assertEqual(fp.read(), before)

    def test_full_disk_leaves_no_temporary_file(self):
        # The write fails when the buffer is flushed, and again when
        # the file is closed.
        path = os.path.join(self.mlist.fullpath(), 'config.pck')
        self.mlist.Save()
        with open(path, 'rb') as fp:
            before = fp.read()
        os.symlink('/dev/full', '%s.tmp.%s.%d' % (path, socket.gethostname(),
                                                  os.getpid()))
        self.mlist.addNewMember('a@example.com', password='pw')
        with self.assertRaises(IOError) as cm:
            self.mlist.Save()
        self.assertEqual(cm.exception.errno, errno.ENOSPC)
        self.assertIn(u'Failed config.pck write, retaining old state.\n'
                      u'[Errno 28] No space left on device',
                      self.log('error'))
        self.assertEqual(glob.glob(path + '.tmp*'), [])
        with open(path, 'rb') as fp:
            self.assertEqual(fp.read(), before)

    def test_value_that_cannot_be_pickled_leaves_no_temporary_file(self):
        self.mlist.Save()
        self.mlist.site_hook = lambda: None
        self.assertRaises(TypeError, self.mlist.Save)
        self.assertEqual(glob.glob(os.path.join(self.mlist.fullpath(),
                                                'config.pck.tmp*')), [])
        del self.mlist.site_hook
        self.mlist.Save()

    def test_value_the_reader_refuses_is_not_written(self):
        # What Storage could not load again must never replace config.pck.
        path = os.path.join(self.mlist.fullpath(), 'config.pck')
        self.mlist.Save()
        with open(path, 'rb') as fp:
            before = fp.read()
        for value in (SiteThing(), [bytearray(b'x')], {'k': SiteThing}):
            self.mlist.site_value = value
            self.assertRaises(TypeError, self.mlist.Save)
            self.assertEqual(glob.glob(path + '.tmp*'), [])
            with open(path, 'rb') as fp:
                self.assertEqual(fp.read(), before)
        self.assertEqual(self.MailList.MailList('u', lock=0).real_name,
                         self.mlist.real_name)
        # A set is written and read back.
        self.mlist.site_value = {'a', 'b'}
        self.mlist.Save()
        self.assertEqual(self.MailList.MailList('u', lock=0).site_value,
                         {'a', 'b'})

    def test_sync_after_write(self):
        self.patch(self.mm_cfg, 'SYNC_AFTER_WRITE', True)
        self.mlist.addNewMember('a@example.com', password='pw')
        self.mlist.Save()
        self.mlist.Unlock()
        self.assertTrue(self.MailList.MailList('u', lock=0).isMember(
            'a@example.com'))



class CheckValuesTest(MailListTestCase):
    def test_web_page_url_without_scheme_gets_the_default(self):
        self.mlist.web_page_url = 'www.example.com/mailman/'
        self.mlist.CheckValues()
        self.assertEqual(
            self.mlist.web_page_url,
            self.mm_cfg.DEFAULT_URL or
            self.mm_cfg.DEFAULT_URL_PATTERN % self.mm_cfg.DEFAULT_URL_HOST)

    def test_web_page_url_gets_a_trailing_slash(self):
        self.mlist.web_page_url = 'http://www.example.com/mailman'
        self.mlist.CheckValues()
        self.assertEqual(self.mlist.web_page_url,
                         'http://www.example.com/mailman/')

    def test_bad_reply_to_address_is_cleared(self):
        self.mlist.reply_to_address = 'not an address'
        self.mlist.reply_goes_to_list = 2
        self.mlist.CheckValues()
        self.assertEqual(self.mlist.reply_to_address, '')
        self.assertEqual(self.mlist.reply_goes_to_list, 0)
        self.assertIn(u'Bad reply_to_address "not an address" cleared for '
                      u'list: u', self.log('error'))

    def test_bad_reply_to_address_is_kept_when_not_used(self):
        self.mlist.reply_to_address = 'not an address'
        self.mlist.reply_goes_to_list = 0
        self.mlist.CheckValues()
        self.assertEqual(self.mlist.reply_to_address, 'not an address')

    def test_bad_topics_are_dropped(self):
        good = ('good', 'bug\ndefect', 'Bugs', False)
        self.mlist.topics = [good, ('short', 'x'),
                             ('badre', 'ok\n(unclosed', 'Bad', False)]
        self.mlist.CheckValues()
        self.assertEqual(self.mlist.topics, [good])
        log = self.log('error')
        self.assertIn(u"Bad topic \"('short', 'x')\" for list: u", log)
        self.assertIn(u'Bad topic pattern "ok|(unclosed" for list: u', log)


# -- MailList: addresses of the list ----------------------------------------



class VerpConfirmationsTest(MailListTestCase):
    """With VERP_CONFIRMATIONS, a confirmation is answered by replying to
    <list>-confirm+<cookie>, and the subject is a sentence instead of
    "confirm <cookie>"."""

    COOKIE = 'c' * 40

    def test_without_verp_confirmations(self):
        self.assertEqual(self.mlist.GetRequestEmail(self.COOKIE),
                         'u-request@' + HOST)
        self.assertEqual(self.mlist.GetConfirmJoinSubject('u', self.COOKIE),
                         'confirm ' + self.COOKIE)
        self.assertEqual(self.mlist.GetConfirmLeaveSubject('u', self.COOKIE),
                         'confirm ' + self.COOKIE)

    def test_addresses_and_subjects(self):
        self.patch(self.mm_cfg, 'VERP_CONFIRMATIONS', 1)
        self.assertEqual(self.mlist.GetRequestEmail(self.COOKIE),
                         'u-confirm+%s@%s' % (self.COOKIE, HOST))
        self.assertEqual(self.mlist.GetRequestEmail(), 'u-request@' + HOST)
        self.assertEqual(self.mlist.GetConfirmEmail(self.COOKIE),
                         'u-confirm+%s@%s' % (self.COOKIE, HOST))
        subj = self.mlist.GetConfirmJoinSubject('U', self.COOKIE)
        self.assertEqual(str(subj), 'Your confirmation is required to join '
                         'the U mailing list')
        subj = self.mlist.GetConfirmLeaveSubject('U', self.COOKIE)
        self.assertEqual(str(subj), 'Your confirmation is required to leave '
                         'the U mailing list')
        # Without a cookie, the old form.
        self.assertEqual(self.mlist.GetConfirmJoinSubject('U', ''),
                         'confirm ')

    def test_subscription_confirmation(self):
        self.patch(self.mm_cfg, 'VERP_CONFIRMATIONS', 1)
        self.mlist.subscribe_policy = 1
        self.assertRaises(self.Errors.MMSubscribeNeedsConfirmation,
                          self.mlist.AddMember,
                          self.UserDesc('new@example.com', '', 'pw', 0))
        (msg, data), = self.queued()
        self.assertEqual(msg['subject'], 'Your confirmation is required to '
                         'join the U mailing list')
        self.assertTrue(msg['reply-to'].startswith('u-confirm+'))
        self.assertTrue(msg['from'].startswith('u-confirm+'))
        self.assertEqual(data['recips'], ['new@example.com'])

    def test_unsubscription_confirmation(self):
        self.patch(self.mm_cfg, 'VERP_CONFIRMATIONS', 1)
        self.mlist.addNewMember('a@example.com', password='pw')
        self.mlist.ConfirmUnsubscription('a@example.com')
        (msg, data), = self.queued()
        self.assertEqual(msg['subject'], 'Your confirmation is required to '
                         'leave the U mailing list')
        self.assertTrue(msg['reply-to'].startswith('u-confirm+'))


# -- MailList: subscriptions -------------------------------------------------



class AddMemberTest(MailListTestCase):
    def setUp(self):
        MailListTestCase.setUp(self)
        self.mlist.send_welcome_msg = 0
        self.mlist.admin_notify_mchanges = 0
        # Open subscriptions (the default asks for a confirmation).
        self.mlist.subscribe_policy = 0

    def add(self, addr, remote=None, **kw):
        self.mlist.AddMember(self.UserDesc(addr, **kw), remote=remote)

    def test_digest_by_default_when_regular_delivery_is_off(self):
        self.mlist.nondigestable = 0
        self.mlist.digestable = 1
        self.add('d@example.com', password='pw')
        self.assertEqual(self.mlist.getDigestMemberKeys(), ['d@example.com'])

    def test_banned_from_a_remote_host(self):
        self.mlist.ban_list = ['^.*@bad\\.example$']
        self.assertRaises(self.Errors.MembershipIsBanned, self.add,
                          'x@bad.example', remote='192.0.2.1')
        self.assertIn(u'U banned subscription: x@bad.example from 192.0.2.1 '
                      u'(matched: ^.*@bad\\.example$)', self.log('vette'))
        self.assertRaises(self.Errors.MembershipIsBanned, self.add,
                          'y@bad.example')
        self.assertIn(u'U banned subscription: y@bad.example (matched: '
                      u'^.*@bad\\.example$)', self.log('vette'))

    def test_spamhaus_listed_ip(self):
        self.patch(self.mm_cfg, 'BLOCK_SPAMHAUS_LISTED_IP_SUBSCRIBE', 1)
        self.patch(self.Utils, 'banned_ip', lambda ip: ip == '127.0.0.2')
        try:
            self.add('x@example.com', remote='127.0.0.2')
        except self.Errors.MembershipIsBanned as e:
            self.assertEqual(e.args, ('Spamhaus IP',))
        else:
            self.fail('not banned')
        self.assertIn(u'U banned subscription: x@example.com from 127.0.0.2 '
                      u'(Spamhaus IP)', self.log('vette'))
        # Another address, or no remote host at all (a subscription by
        # mail or by the administrator), is not looked up.
        self.add('y@example.com', remote='192.0.2.1', password='pw')
        self.add('z@example.com', password='pw')
        self.assertEqual(sorted(self.mlist.getMembers()),
                         ['y@example.com', 'z@example.com'])

    def test_spamhaus_listed_domain(self):
        self.patch(self.mm_cfg, 'BLOCK_SPAMHAUS_LISTED_DBL_SUBSCRIBE', 1)
        self.patch(self.Utils, 'banned_domain',
                   lambda addr: addr.endswith('@spam.example'))
        try:
            self.add('x@spam.example')
        except self.Errors.MembershipIsBanned as e:
            self.assertEqual(e.args, ('Spamhaus DBL',))
        else:
            self.fail('not banned')
        self.assertIn(u'U banned subscription: x@spam.example (Spamhaus DBL)',
                      self.log('vette'))
        self.add('y@example.com', password='pw')
        self.assertEqual(self.mlist.getMembers(), ['y@example.com'])

    def test_auto_approved_under_the_approval_policy(self):
        self.mlist.subscribe_policy = 2
        self.mlist.subscribe_auto_approval = ['^.*@good\\.example$']
        self.add('x@good.example', password='pw')
        self.assertEqual(self.mlist.getMembers(), ['x@good.example'])
        self.assertIn(u'u: auto approved subscribe from x@good.example',
                      self.log('vette'))
        # Anybody else is held.
        self.assertRaises(self.Errors.MMNeedApproval, self.add,
                          'y@example.com', password='pw')

    def test_auto_approval_by_membership_of_another_list(self):
        self.other_list('friends', 'x@example.com')
        self.mlist.subscribe_policy = 2
        self.mlist.subscribe_auto_approval = ['@friends']
        self.add('x@example.com', password='pw')
        self.assertEqual(self.mlist.getMembers(), ['x@example.com'])
        self.assertRaises(self.Errors.MMNeedApproval, self.add,
                          'y@example.com', password='pw')

    def test_bad_auto_approval_entries_are_logged(self):
        self.mlist.subscribe_auto_approval = ['^(unclosed', '@u', '@nosuch',
                                              'plain@example.com']
        self.assertFalse(self.mlist.HasAutoApprovedSender('x@example.com'))
        log = self.log('error')
        self.assertIn(u'subscribe_auto_approval in u has bad regexp '
                      u'"^(unclosed": missing ), unterminated subpattern',
                      log)
        self.assertIn(u'subscribe_auto_approval in u references own list',
                      log)
        self.assertIn(u'subscribe_auto_approval in u references non-existent '
                      u'list nosuch', log)
        # Plain addresses are matched first, without regard to case.
        self.assertTrue(self.mlist.HasAutoApprovedSender('Plain@Example.COM'))

    def test_bad_ban_pattern_is_logged(self):
        self.mlist.ban_list = ['^(unclosed', 'banned@example.com']
        self.assertEqual(self.mlist.GetBannedPattern('x@example.com'), None)
        self.assertIn(u'ban_list in u has bad regexp "^(unclosed": '
                      u'missing ), unterminated subpattern',
                      self.log('error'))
        # A plain address matches in any case; the address given is
        # returned, not the entry.
        self.assertEqual(self.mlist.GetBannedPattern('Banned@Example.com'),
                         'Banned@Example.com')
        # @list entries are not looked at for the ban list.
        self.mlist.ban_list = ['@u']
        self.assertEqual(self.mlist.GetBannedPattern('x@example.com'), None)

    def test_plain_ban_entries_fold_only_ascii_case(self):
        # As Python 2 lowercased the bytes of the address: the Kelvin sign
        # is not a k.
        self.mlist.ban_list = ['k@example.com']
        self.assertEqual(self.mlist.GetBannedPattern('K@example.com'),
                         'K@example.com')
        self.assertIsNone(self.mlist.GetBannedPattern(u'\u212a@example.com'))

    def test_global_ban_list(self):
        self.patch(self.mm_cfg, 'GLOBAL_BAN_LIST', ['^.*@evil\\.example$'])
        self.assertEqual(self.mlist.GetBannedPattern('x@evil.example'),
                         '^.*@evil\\.example$')

    def test_banned_invitation(self):
        self.mlist.ban_list = ['x@example.com']
        self.assertRaises(self.Errors.MembershipIsBanned,
                          self.mlist.InviteNewMember,
                          self.UserDesc('x@example.com'))
        self.assertIn(u'U banned invitation: x@example.com (matched: '
                      u'x@example.com)', self.log('vette'))
        self.assertEqual(self.queued(), [])

    def test_second_unsubscription_is_pended_again_by_default(self):
        self.mlist.addNewMember('a@example.com', password='pw')
        self.mlist.ConfirmUnsubscription('a@example.com')
        self.mlist.ConfirmUnsubscription('a@example.com')
        self.assertEqual(len(self.queued()), 2)
        self.assertFalse(self.mlist.CheckPending('a@example.com',
                                                 unsub=True))

    def test_unsubscription_already_pending(self):
        self.patch(self.mm_cfg, 'REFUSE_SECOND_PENDING', 1)
        self.mlist.addNewMember('a@example.com', password='pw')
        self.assertFalse(self.mlist.CheckPending('a@example.com',
                                                 unsub=True))
        self.mlist.ConfirmUnsubscription('a@example.com')
        self.assertTrue(self.mlist.CheckPending('A@example.com', unsub=True))
        # A pending unsubscription is not a pending subscription.
        self.assertFalse(self.mlist.CheckPending('a@example.com'))
        try:
            self.mlist.ConfirmUnsubscription('a@example.com')
        except self.Errors.MMAlreadyPending as e:
            # The argument of the exception is the email package, not the
            # address (MailList.py passes the module name `email' where it
            # means the address).  Its callers do not look at it.
            self.assertIs(e.args[0], email)
        else:
            self.fail('no MMAlreadyPending')
        self.assertEqual(len(self.queued()), 1)


# -- MailList: address changes -----------------------------------------------



class ChangeAddressTest(MailListTestCase):
    OLD = 'old@example.com'
    NEW = 'new@example.com'

    def setUp(self):
        MailListTestCase.setUp(self)
        self.mlist.admin_notify_mchanges = 0

    def test_new_address_already_a_member(self):
        self.mlist.addNewMember(self.OLD, password='pw')
        self.mlist.addNewMember(self.NEW, password='pw')
        self.mlist.ApprovedChangeMemberAddress(self.OLD, self.NEW, False)
        self.assertEqual(self.mlist.getMembers(), [self.NEW])
        # No change is logged: the old address was only removed.
        self.assertEqual(self.log('subscribe'), u'')

    def test_case_change_of_the_new_address_member_keeps_it(self):
        # Old and new are the same member in another case: nothing is done.
        self.mlist.addNewMember(self.NEW, password='pw')
        self.mlist.ApprovedChangeMemberAddress('NEW@example.com', self.NEW,
                                               False)
        self.assertEqual(self.mlist.getMembers(), [self.NEW])

    def test_owner_notice(self):
        self.mlist.admin_notify_mchanges = 1
        self.mlist.addNewMember(self.OLD, password='pw',
                                realname=JOERG_TEXT)
        self.mlist.ApprovedChangeMemberAddress(self.OLD, self.NEW, False)
        self.assertEqual(self.mlist.getMembers(), [self.NEW])
        self.assertIn(u'u: changed member address from %s to %s' %
                      (self.OLD, self.NEW), self.log('subscribe'))
        (msg, data), = self.queued()
        self.assertEqual(msg['subject'], 'U address change notification')
        self.assertEqual(data['recips'], ['owner@example.com'])
        text = self.body(msg)
        self.assertIn(self.OLD, text)
        self.assertIn(self.NEW, text)
        # The member's name, stored as text, is in the notice as bytes in
        # the list's charset; it is us-ascii, so it is replaced.
        self.assertIn(u'J?rg', text)

    def test_global_change(self):
        self.mlist.addNewMember(self.OLD, password='pw')
        self.mlist.Save()
        v = self.other_list('v', self.OLD, admin_notify_mchanges=1)
        self.other_list('far', self.OLD, host_name='far.example')
        self.other_list('banning', self.OLD, ban_list=[self.NEW])
        self.other_list('both', self.OLD, self.NEW)
        self.other_list('without', 'x@example.com')
        self.mlist.ApprovedChangeMemberAddress(self.OLD, self.NEW, True)
        self.assertEqual(self.mlist.getMembers(), [self.NEW])

        def members(name):
            return sorted(self.MailList.MailList(name, lock=0).getMembers())
        self.assertEqual(members('v'), [self.NEW])
        # Another domain and a list that bans the new address are left
        # alone.
        self.assertEqual(members('far'), [self.OLD])
        self.assertEqual(members('banning'), [self.OLD])
        # Where the new address is a member already, the old one goes.
        self.assertEqual(members('both'), [self.NEW])
        self.assertEqual(members('without'), ['x@example.com'])
        # v wants to know, u does not.
        (msg, data), = self.queued()
        self.assertEqual(msg['subject'], 'V address change notification')
        log = self.log('subscribe')
        self.assertIn(u'u: changed member address', log)
        self.assertIn(u'v: changed member address', log)
        self.assertNotIn(u'far: changed', log)


# -- MailList: confirmations -------------------------------------------------



class ProcessConfirmationTest(MailListTestCase):
    def test_unknown_cookie(self):
        self.assertRaises(self.Errors.MMBadConfirmation,
                          self.mlist.ProcessConfirmation, 'x' * 40)

    def invitation(self, invited_to):
        userdesc = self.UserDesc('x@example.com', '', 'pw', 0, 'en')
        userdesc.invitation = invited_to
        return self.mlist.pend_new(self.Pending.SUBSCRIPTION, userdesc)

    def test_invitation_to_another_list_is_hostile(self):
        self.other_list('v')
        cookie = self.invitation('v')
        self.assertRaises(self.Errors.HostileSubscriptionError,
                          self.mlist.ProcessConfirmation, cookie)
        self.assertFalse(self.mlist.isMember('x@example.com'))
        self.assertIn(u'x@example.com was invited to v but confirmed to u',
                      self.log('mischief'))
        # Both lists' owners are told.
        notices = self.queued()
        self.assertEqual(
            sorted((d['listname'], m['subject']) for m, d in notices),
            [('u', 'Hostile subscription attempt detected'),
             ('v', 'Hostile subscription attempt detected')])
        texts = dict((d['listname'], self.body(m)) for m, d in notices)
        self.assertIn(u'was invited to a different mailing', texts['u'])
        self.assertIn(u'You invited x@example.com to your list', texts['v'])

    def test_invitation_to_a_list_that_is_gone(self):
        cookie = self.invitation('gone')
        self.assertRaises(self.Errors.HostileSubscriptionError,
                          self.mlist.ProcessConfirmation, cookie)
        (msg, data), = self.queued()
        self.assertEqual(data['listname'], 'u')

    def test_invitation_to_this_list(self):
        cookie = self.invitation('u')
        self.mlist.send_welcome_msg = 0
        self.mlist.admin_notify_mchanges = 0
        self.mlist.subscribe_policy = 2
        # Accepted even under the approval policy.
        self.mlist.ProcessConfirmation(cookie)
        self.assertTrue(self.mlist.isMember('x@example.com'))

    def test_auto_approved_confirmation_under_approval_policy(self):
        self.mlist.send_welcome_msg = 0
        self.mlist.admin_notify_mchanges = 0
        self.mlist.subscribe_policy = 3
        self.mlist.subscribe_auto_approval = ['x@example.com']
        cookie = self.mlist.pend_new(
            self.Pending.SUBSCRIPTION,
            self.UserDesc('x@example.com', '', 'pw', 0, 'en'))
        self.mlist.ProcessConfirmation(cookie)
        self.assertTrue(self.mlist.isMember('x@example.com'))

    def hold(self):
        msg = self.message('From: s@example.org\nTo: u@%s\nSubject: held\n'
                           'Message-ID: <held@example.org>\n\nBody\n' % HOST)
        self.mlist.password = self.Utils.sha_new('pw').hexdigest()
        id = self.mlist.HoldMessage(msg, 'Post by non-member')
        return id, self.mlist.pend_new(self.Pending.HELD_MESSAGE, id)

    def test_held_message_already_handled(self):
        id, cookie = self.hold()
        self.mlist.HandleRequest(id, self.mm_cfg.DISCARD)
        self.assertEqual(
            self.mlist.ProcessConfirmation(cookie, self.message('\n')),
            (self.Pending.HELD_MESSAGE, self.mm_cfg.DISCARD))
        self.assertIn(u'Could not process HELD_MESSAGE: %d' % id,
                      self.log('error'))

    def test_held_message_confirmed_without_a_message(self):
        # From the web (no message), it is a discard.
        id, cookie = self.hold()
        self.assertEqual(self.mlist.ProcessConfirmation(cookie),
                         (self.Pending.HELD_MESSAGE, self.mm_cfg.DISCARD))
        self.assertEqual(self.mlist.GetHeldMessageIds(), [])

    def test_held_message_approved_with_a_multipart_reply(self):
        id, cookie = self.hold()
        reply = self.message(
            'Content-Type: multipart/mixed; boundary="B"\n\n--B\n'
            'Content-Type: text/html\n\n<p>x</p>\n--B\n'
            'Content-Type: text/plain\n\n  \nApprove: pw\n--B--\n')
        self.assertEqual(self.mlist.ProcessConfirmation(cookie, reply),
                         (self.Pending.HELD_MESSAGE, self.mm_cfg.APPROVE))
        (msg, data), = self.queued('INQUEUE_DIR')
        self.assertEqual(msg['message-id'], '<held@example.org>')

    def test_held_message_approved_with_a_non_ascii_password(self):
        # The password on the first line of the body is compared as its
        # bytes, as Python 2 compared them.
        id, cookie = self.hold()
        self.mlist.password = self.Utils.sha_new(b'caf\xe9').hexdigest()
        reply = self.message(
            'Content-Type: text/plain; charset=iso-8859-1\n'
            'Content-Transfer-Encoding: quoted-printable\n\n'
            'Approved: caf=E9\n')
        self.assertEqual(self.mlist.ProcessConfirmation(cookie, reply),
                         (self.Pending.HELD_MESSAGE, self.mm_cfg.APPROVE))
        self.assertEqual(self.mlist.GetHeldMessageIds(), [])

    def test_held_message_reply_without_a_text_part(self):
        id, cookie = self.hold()
        reply = self.message(
            'Content-Type: text/html\n\n<p>Approved: pw</p>\n')
        self.assertEqual(self.mlist.ProcessConfirmation(cookie, reply),
                         (self.Pending.HELD_MESSAGE, self.mm_cfg.DISCARD))

    def test_site_password_does_not_approve(self):
        self.Utils.set_global_password('sitepw')
        id, cookie = self.hold()
        reply = self.message('Approved: sitepw\n\n')
        self.assertRaises(self.Errors.MMBadPasswordError,
                          self.mlist.ProcessConfirmation, cookie, reply)
        self.assertEqual(self.mlist.GetHeldMessageIds(), [id])


# -- MailList: autoresponses and explicit destinations ----------------------



class AutorespondTest(MailListTestCase):
    SENDER = 's@example.org'

    def test_no_limit(self):
        self.patch(self.mm_cfg, 'MAX_AUTORESPONSES_PER_DAY', 0)
        for i in range(5):
            self.assertEqual(self.mlist.autorespondToSender(self.SENDER), 1)
        self.assertEqual(self.mlist.hold_and_cmd_autoresponses, {})

    def test_limit_per_day(self):
        self.patch(self.mm_cfg, 'MAX_AUTORESPONSES_PER_DAY', 2)
        results = [self.mlist.autorespondToSender(self.SENDER)
                   for i in range(4)]
        self.assertEqual(results, [1, 1, 0, 0])
        # The third answer is a last notice instead of the response.
        (msg, data), = self.queued()
        self.assertEqual(msg['subject'],
                         'Last autoresponse notification for today')
        self.assertEqual(data['recips'], [self.SENDER])
        self.assertIn(u'2', self.body(msg))
        log = self.log('vette')
        self.assertIn(u'-request/hold autoresponse limit hit for: %s' %
                      self.SENDER, log)
        self.assertIn(u'-request/hold autoresponse discarded for: %s' %
                      self.SENDER, log)
        self.assertEqual(self.mlist.hold_and_cmd_autoresponses[self.SENDER][1],
                         -1)

    def test_a_new_day_starts_again(self):
        self.patch(self.mm_cfg, 'MAX_AUTORESPONSES_PER_DAY', 1)
        self.mlist.hold_and_cmd_autoresponses[self.SENDER] = ((2000, 1, 1),
                                                              -1)
        self.assertEqual(self.mlist.autorespondToSender(self.SENDER), 1)



class ExplicitDestTest(MailListTestCase):
    def dest(self, to, aliases=''):
        self.mlist.acceptable_aliases = aliases
        return self.mlist.HasExplicitDest(self.message(
            'From: a@example.com\nTo: %s\n\nx\n' % to))

    def test_list_address(self):
        self.assertTrue(self.dest('u@' + HOST))
        # Any address with the list's name as local part (deprecated).
        self.assertTrue(self.dest('u@elsewhere.example'))
        self.assertFalse(self.dest('x@example.com'))

    def test_addresses_are_parsed_as_python_2_did(self):
        # A comment with a comma, for which strict parsing gives no
        # address at all.
        self.assertTrue(self.dest('u@%s (Doe, John)' % HOST))

    def test_alias_without_at_matches_the_local_part(self):
        self.assertTrue(self.dest('alias@elsewhere.example', 'alias'))
        self.assertTrue(self.dest('ALIAS@elsewhere.example', 'alias'))
        # A regular expression, anchored at the start.
        self.assertTrue(self.dest('alias-2@example.com', 'alias-\\d'))
        self.assertFalse(self.dest('my-alias@example.com', 'alias'))

    def test_alias_with_at_matches_the_whole_address(self):
        self.assertTrue(self.dest('x@lists.example',
                                  '\n  \n.*@lists\\.example'))
        self.assertFalse(self.dest('x@other.example', '.*@lists\\.example'))

    def test_malformed_alias_matches_literally(self):
        self.assertTrue(self.dest('*star@example.com', '*star'))
        self.assertFalse(self.dest('xstar@example.com', '*star'))



class MatchingHeaderTest(MailListTestCase):
    def test_8bit_pattern_stored_by_python_2_matches_the_raw_header(self):
        # Python 2 matched bounce_matching_headers as the bytes it was
        # stored as (here Latin-1, for a German list) against the raw
        # bytes of the header.
        from Mailman import Message, Storage
        self.mlist.Save()
        self.mlist.Unlock()
        path = os.path.join(self.mlist.fullpath(), 'config.pck')
        with open(path, 'rb') as fp:
            state = Storage.load_pickle(fp)
        state['preferred_language'] = 'de'
        state['bounce_matching_headers'] = b'Subject: K\xe4se\n'
        # The data_version of 2.1.39: a file of this release is not
        # converted when loaded.
        state['data_version'] = 112
        with open(path, 'wb') as fp:
            # Protocol 3 keeps bytes as bytes, the raw form of Python
            # 2's str.
            pickle.dump(state, fp, 3)
        mlist = self.MailList.MailList('u', lock=0)
        match = lambda raw: mlist.hasMatchingHeader(
            Message.message_from_bytes(raw + b'\n\nbody\n'))
        self.assertEqual(u'Subject: K\xe4se',
                         match(b'Subject: Ich mag K\xe4se'))
        self.assertEqual(0, match(b'Subject: Ich mag K\xc3\xa4se'))
        self.assertEqual(0, match(b'Subject: Ich mag Kuchen'))


# -- Deliverer ---------------------------------------------------------------



class DelivererTest(MailListTestCase):
    def test_welcome_message_for_an_umbrella_list(self):
        self.mlist.welcome_msg = 'Hello and welcome.'
        self.mlist.umbrella_list = 1
        self.mlist.umbrella_member_suffix = '-owner'
        self.mlist.addNewMember('a@example.com', password='pw', digest=1)
        self.mlist.SendSubscribeAck('a@example.com', 'pw', 1)
        (msg, data), = self.queued()
        self.assertEqual(msg['subject'],
                         'Welcome to the "U" mailing list (Digest mode)')
        # Administrative mail of an umbrella list goes to <member>-owner.
        self.assertEqual(data['recips'], ['a-owner@example.com'])
        text = self.body(msg)
        self.assertIn(u'mailing list! Hello and\nwelcome.\n', text)
        self.assertIn(u'Since this is a list of mailing lists', text)
        self.assertIn(u'administrative address, a-owner@example.com.', text)

    def check_new_password(self, mlist):
        password = mlist.getMemberPassword('a@example.com')
        self.assertTrue(password)
        self.assertIn(u'User a@example.com had a false password for list u',
                      self.log('error'))
        (msg, data), = self.queued()
        self.assertEqual(str(msg['subject']),
                         'U@%s mailing list reminder' % HOST)
        self.assertIn(password, self.body(msg))

    def test_reminder_with_an_empty_password_on_a_locked_list(self):
        self.mlist.addNewMember('a@example.com', password='')
        self.mlist.MailUserPassword('a@example.com')
        self.check_new_password(self.mlist)

    def test_reminder_with_an_empty_password_on_an_unlocked_list(self):
        self.mlist.addNewMember('a@example.com', password='')
        self.mlist.Save()
        self.mlist.Unlock()
        mlist = self.MailList.MailList('u', lock=0)
        mlist.MailUserPassword('a@example.com')
        self.assertFalse(mlist.Locked())
        # The new password was saved.
        self.check_new_password(self.MailList.MailList('u', lock=0))

    def test_forward_message_without_text_and_subject(self):
        # See "Deliverer.ForwardMessage puts the default subject into the
        # text" in tests/KNOWN-BUGS.  No caller in Mailman leaves out the
        # subject.
        orig = self.message('From: a@example.com\nSubject: orig\n\nBody\n')
        self.mlist.ForwardMessage(orig)
        (msg, data), = self.queued()
        # The notice gets the default subject, and the text, which should
        # say "No reason given", says "(no subject)".
        self.assertEqual(str(msg['subject']), '(no subject)')
        text, attached = msg.get_payload()
        self.assertEqual(text.get_payload(decode=True), b'(no subject)')
        self.assertEqual(attached.get_payload(0)['subject'], 'orig')

    @unittest.expectedFailure
    def test_forward_message_without_subject_keeps_the_text(self):
        # See "Deliverer.ForwardMessage puts the default subject into the
        # text" in tests/KNOWN-BUGS.
        orig = self.message('From: a@example.com\nSubject: orig\n\nBody\n')
        self.mlist.ForwardMessage(orig, text='Why it was forwarded')
        (msg, data), = self.queued()
        self.assertEqual(msg.get_payload(0).get_payload(decode=True),
                         b'Why it was forwarded')

    def test_forward_message_with_subject_and_without_text(self):
        orig = self.message('From: a@example.com\nSubject: orig\n\nBody\n')
        self.mlist.ForwardMessage(orig, subject='Forwarded')
        (msg, data), = self.queued()
        self.assertEqual(msg['subject'], 'Forwarded')
        self.assertEqual(msg.get_payload(0).get_payload(decode=True),
                         b'No reason given')


# -- Bouncer -----------------------------------------------------------------



class BouncerTest(MailListTestCase):
    def test_bounce_message_with_raw_bytes_in_the_notice(self):
        # A notice taken from the configuration holds the bytes Python 2
        # stored, as surrogate escapes: they go out as they were.  What the
        # charset cannot hold becomes '?'.
        orig = self.message('From: a@example.com\nSubject: orig\n\nBody\n')
        e = self.Errors.RejectMessage('Gr\udcfc\udcdfe \u20ac')
        self.mlist.BounceMessage(orig, {}, e)
        (msg, data), = self.queued()
        self.assertEqual(data['recips'], ['a@example.com'])
        text, attached = msg.get_payload()
        self.assertEqual(text.get_content_charset(), 'us-ascii')
        self.assertEqual(text.get_payload(decode=True), b'Gr\xfc\xdfe ?\n\n')
        self.assertEqual(attached.get_payload(0)['subject'], 'orig')

    def test_owner_notice_for_a_sweep_without_message(self):
        # cron/disabled passes a translated text instead of the bouncing
        # message: Python 2 attached the catalog's bytes, as us-ascii.
        from Mailman import i18n
        from Mailman.Bouncer import _BounceInfo
        self.addCleanup(i18n.set_translation, i18n.get_translation())
        i18n.set_language('de')
        self.mlist.addNewMember('a@example.com', password='pw')
        info = _BounceInfo('a@example.com', 1.0, (2026, 1, 1), 3)
        self.mlist.disableBouncingMember('a@example.com', info,
                                         u'[Gr\xfc\xdfe]')
        owner = self.mlist.GetOwnerEmail()
        notices = [m for m, d in self.queued() if d['recips'] == [owner]]
        self.assertEqual(len(notices), 1)
        text, attached = notices[0].get_payload()
        self.assertEqual(attached.get_content_type(), 'text/plain')
        self.assertEqual(attached.get_content_charset(), 'us-ascii')
        self.assertEqual(attached.get_payload(decode=True),
                         b'[Gr\xfc\xdfe]')


# -- ListAdmin ---------------------------------------------------------------



class ListAdminTest(MailListTestCase):
    def setUp(self):
        MailListTestCase.setUp(self)
        from Mailman import ListAdmin
        self.ListAdmin = ListAdmin
        self.msg = self.message(
            'From: s@example.org\nTo: u@%s\nSubject: held\n'
            'Message-ID: <held@example.org>\n\nBody\n' % HOST)

    def held_file(self, id, ext='pck'):
        return os.path.join(self.mm_cfg.DATA_DIR,
                            'heldmsg-u-%d.%s' % (id, ext))

    def fixture(self, *names):
        with open(os.path.join(env.SRC, 'tests', 'fixtures', *names),
                  'rb') as fp:
            return fp.read()

    def snapshot_file(self, name, release='2.1.39'):
        path = os.path.join(env.SRC, 'tests', 'fixtures', 'upgrade',
                            release + '.tar.gz')
        with tarfile.open(path, 'r:gz') as tar:
            return tar.extractfile(name).read()

    def install_requests(self, requests, held):
        """Give the list u the requests database requests and put the
        held messages {file name: data} where it looks for them."""
        self.mlist.Save()
        with open(self.requests_file(), 'wb') as fp:
            fp.write(requests)
        for name, data in held.items():
            with open(os.path.join(self.mm_cfg.DATA_DIR, name), 'wb') as fp:
                fp.write(data)
        self.mlist = self.reopen_list(self.mlist)

    def install_rich_requests(self, corrupt=False):
        """The requests of the list rich of the 2.1.39 snapshot, two
        held messages pickled by Python 2."""
        held = {}
        for id in (1, 2):
            name = 'heldmsg-rich-%d.pck' % id
            held[name] = self.snapshot_file('data/' + name)
        if corrupt:
            data = held['heldmsg-rich-1.pck']
            held['heldmsg-rich-1.pck'] = data[:len(data) // 2]
        self.install_requests(self.snapshot_file('lists/rich/request.pck'),
                              held)

    def install_python2_requests(self):
        """tests/fixtures/py2: a post held by Mailman 2.1.39 under
        Python 2, with raw 8-bit bytes in its subject and body."""
        self.install_requests(
            self.fixture('py2', 'request-held.pck'),
            {'heldmsg-test-1.pck': self.fixture('py2', 'heldmsg-test-1.pck')})

    def requests_file(self):
        return os.path.join(self.mlist.fullpath(), 'request.pck')

    def stored_requests(self):
        with open(self.requests_file(), 'rb') as fp:
            data = fp.read()
        self.assertEqual(data[:2], b'\x80\x04')
        return pickle.loads(data)

    def test_held_as_a_pickle_by_default(self):
        from Mailman import Storage
        self.assertTrue(self.mm_cfg.HOLD_MESSAGES_AS_PICKLES)
        msg = self.Message.message_from_bytes(
            b'From s@example.org  Wed Nov 25 12:00:00 2026\n'
            b'From: s@example.org\nSubject: Gr\xfc\xdfe\n'
            b'Message-ID: <held@example.org>\n\nFrom the body\n\xe9\n')
        id = self.mlist.HoldMessage(msg, 'reason')
        self.assertEqual(self.mlist.GetRecord(id)[4], 'heldmsg-u-%d.pck' % id)
        self.assertFalse(os.path.exists(self.held_file(id, 'txt')))
        # Python 3's pickle of the message object.
        with open(self.held_file(id), 'rb') as fp:
            self.assertEqual(fp.read(2), b'\x80\x04')
        with open(self.held_file(id), 'rb') as fp:
            raw = Storage.load_pickle(fp)
        self.assertEqual((raw.module, raw.name),
                         ('Mailman.Message', 'Message'))
        read = self.ListAdmin.readMessage(self.held_file(id))
        self.assertIs(type(read), self.Message.Message)
        self.assertEqual(read.as_stored_bytes(), msg.as_stored_bytes())
        self.mlist.HandleRequest(id, self.mm_cfg.APPROVE)
        (queued, data), = self.queued('INQUEUE_DIR')
        del queued['X-Mailman-Approved-At']
        self.assertEqual(queued.as_stored_bytes(), msg.as_stored_bytes())
        self.assertFalse(os.path.exists(self.held_file(id)))

    def test_requests_saved_and_loaded(self):
        msg = self.Message.message_from_bytes(
            b'From: Ivan <Ivan@Example.RU>\nSubject: \xf0\xd2\xc9\n\nBody\n')
        self.mlist.preferred_language = 'ru'
        self.mlist.admin_immed_notify = 0
        hid = self.mlist.HoldMessage(msg, u'Причина',
                                     {'rejection_notice': u'Текст',
                                      'tolist': 1})
        self.mlist.HoldSubscription('a@example.com', u'Сергей', 'pw', 1,
                                    'ru')
        self.mlist.HoldUnsubscription('b@example.com')
        sid, = self.mlist.GetSubscriptionIds()
        uid, = self.mlist.GetUnsubscriptionIds()
        records = [(self.mlist.GetRecordType(i), self.mlist.GetRecord(i))
                   for i in (hid, sid, uid)]
        self.mlist.Save()
        # Written as they are, by Python 3's pickle, with the version.
        stored = self.stored_requests()
        self.assertEqual(self.mm_cfg.REQUESTS_FILE_SCHEMA_VERSION, 2)
        self.assertEqual(stored.pop('version'), (self.ListAdmin.IGN, 2))
        self.assertEqual(stored, dict(zip((hid, sid, uid), records)))
        self.mlist = self.reopen_list(self.mlist)
        self.assertEqual([(self.mlist.GetRecordType(i),
                           self.mlist.GetRecord(i)) for i in (hid, sid, uid)],
                         records)
        held = records[0][1]
        self.assertEqual(held[1:5], ('ivan@example.ru', u'\udcf0\udcd2\udcc9',
                                     u'Причина', 'heldmsg-u-%d.pck' % hid))
        self.assertEqual(held[5], {'rejection_notice': u'Текст',
                                   'tolist': 1})
        self.assertEqual(records[1][1][1:],
                         ('a@example.com', u'Сергей', 'pw', 1, 'ru'))
        self.assertEqual(records[2][1], 'b@example.com')
        self.assertEqual(self.mlist.NumRequestsPending(), 3)

    def test_what_cannot_be_stored_is_not_held(self):
        # Refused before anything is written: the requests database
        # could not be saved with it.
        self.assertRaises(TypeError, self.mlist.HoldMessage, self.msg,
                          'reason', {'thing': object()})
        self.assertEqual(self.mlist.GetHeldMessageIds(), [])
        self.assertEqual([n for n in os.listdir(self.mm_cfg.DATA_DIR)
                          if n.startswith('heldmsg-')], [])
        self.assertRaises(TypeError, self.mlist.HoldMessage, self.msg,
                          object())
        self.assertEqual(self.mlist.GetHeldMessageIds(), [])
        self.assertEqual([n for n in os.listdir(self.mm_cfg.DATA_DIR)
                          if n.startswith('heldmsg-')], [])
        id = self.mlist.HoldMessage(self.msg, 'reason')
        self.mlist.Save()
        self.assertEqual(sorted(self.stored_requests(), key=str),
                         [id, 'version'])

    def test_requests_that_cannot_be_stored_are_not_saved(self):
        # Refused by Storage before the file is touched.
        id = self.mlist.HoldMessage(self.msg, 'reason')
        self.mlist.Save()
        with open(self.requests_file(), 'rb') as fp:
            before = fp.read()
        self.mlist.admin_immed_notify = 0
        self.mlist.HoldSubscription('a@example.com', object(), 'pw', 0, 'en')
        self.assertRaises(TypeError, self.mlist.SaveRequestsDb)
        with open(self.requests_file(), 'rb') as fp:
            self.assertEqual(fp.read(), before)
        self.assertEqual(os.listdir(self.mlist.fullpath()).count(
            'request.pck.tmp'), 0)

    def test_python2_requests_in_the_charset_of_the_list(self):
        # A full name and a reason as Python 2 stored them on a Russian
        # list.
        self.mlist.preferred_language = 'ru'
        self.install_requests(pickle.dumps({
            1: (2, (1.5, b'a@example.com',
                    u'Сергей'.encode('utf-8'), b'pw', 0, b'ru')),
            2: (1, (2.5, b's@example.org', b'S',
                    u'Причина'.encode('utf-8'), b'heldmsg-u-2.pck', {})),
            b'version': (0, 1)}, 3), {})
        self.assertEqual(self.mlist.preferred_language, 'ru')
        self.assertEqual(self.mlist.GetRecord(1)[2], u'Сергей')
        self.assertEqual(self.mlist.GetRecord(2)[3], u'Причина')

    def test_held_message_of_python2_approved_with_its_bytes(self):
        self.install_python2_requests()
        eml = self.fixture('py2', 'heldmsg-test-1.eml')
        self.assertEqual(self.mlist.GetHeldMessageIds(), [1])
        record = self.mlist.GetRecord(1)
        # The subject as the pages write it out: the bytes of the header.
        self.assertEqual(record[1:5], (
            'stranger@example.org', u'Gr\udcfc\udcdfe an die Moderation',
            'Post by non-member to a members-only list',
            'heldmsg-test-1.pck'))
        path = os.path.join(self.mm_cfg.DATA_DIR, 'heldmsg-test-1.pck')
        msg = self.ListAdmin.readMessage(path)
        self.assertIs(type(msg), self.Message.Message)
        self.assertEqual(msg.as_stored_bytes(), eml)
        # Approved and forwarded: both get the message Python 2 held.
        self.mlist.HandleRequest(1, self.mm_cfg.APPROVE, forward=1,
                                 addr='f@example.com')
        self.assertFalse(os.path.exists(path))
        (msg, data), = self.queued('INQUEUE_DIR')
        self.assertTrue(msg['X-Mailman-Approved-At'])
        del msg['X-Mailman-Approved-At']
        self.assertEqual(msg.as_stored_bytes(), eml)
        self.assertEqual(data['listname'], 'test')
        self.assertEqual(data['approved'], 1)
        self.assertEqual(data['adminapproved'], 1)
        self.assertEqual(data['pipeline'][0], 'Hold')
        self.assertEqual(data['rejection_notice'],
                         'Non-members are not allowed to post messages to '
                         'this list.')
        self.assertEqual({type(k) for k in data}, {str})
        (fmsg, fdata), = self.queued()
        self.assertEqual(fmsg.get_payload(0).as_stored_bytes(), eml)
        # The database is written in the new format by the next save.
        self.mlist.Save()
        self.assertEqual(self.stored_requests(), {'version': (0, 2)})

    def test_requests_of_python2_are_converted_by_a_save(self):
        self.install_python2_requests()
        record = self.mlist.GetRecord(1)
        # Reading does not rewrite the file.
        with open(self.requests_file(), 'rb') as fp:
            self.assertEqual(fp.read(), self.fixture('py2',
                                                     'request-held.pck'))
        self.mlist.Save()
        self.assertEqual(self.stored_requests(),
                         {1: (1, record), 'version': (0, 2)})
        self.mlist = self.reopen_list(self.mlist)
        self.assertEqual(self.mlist.GetRecord(1), record)

    def test_held_pickles_of_python2(self):
        self.install_rich_requests()
        self.assertEqual(self.mlist.GetHeldMessageIds(), [1, 2])
        record = self.mlist.GetRecord(1)
        self.assertEqual(record[1:5], ('stranger@example.net',
                                       'Frage zur Liste',
                                       'Post by non-member to a '
                                       'members-only list',
                                       'heldmsg-rich-1.pck'))
        path = os.path.join(self.mm_cfg.DATA_DIR, 'heldmsg-rich-1.pck')
        msg = self.ListAdmin.readMessage(path)
        self.assertEqual(msg['subject'], 'Frage zur Liste')
        # Preserved as text, as Python 2 did.
        self.mlist.HandleRequest(1, self.mm_cfg.DISCARD, preserve=1)
        with open(os.path.join(self.mm_cfg.SPAM_DIR, 'spam-rich-1.msg'),
                  'rb') as fp:
            text = fp.read()
        self.assertEqual(text, msg.as_bytes(unixfrom=True, mangle_from_=True))
        self.assertTrue(text.startswith(b'From '))
        self.assertIn(b'\nSubject: Frage zur Liste\n', text)
        self.assertFalse(os.path.exists(path))
        self.assertEqual(self.mlist.GetHeldMessageIds(), [2])
        self.mlist.Save()
        self.mlist = self.reopen_list(self.mlist)
        self.assertEqual(self.mlist.GetHeldMessageIds(), [2])

    def test_unreadable_held_message_is_kept(self):
        from Mailman import Storage
        self.install_rich_requests(corrupt=True)
        path = os.path.join(self.mm_cfg.DATA_DIR, 'heldmsg-rich-1.pck')
        self.assertRaises(Storage.CorruptDataError,
                          self.ListAdmin.readMessage, path)
        for kw in ({'value': self.mm_cfg.APPROVE},
                   {'value': self.mm_cfg.DISCARD, 'preserve': 1},
                   {'value': self.mm_cfg.DISCARD, 'forward': 1,
                    'addr': 'f@example.com'}):
            with self.subTest(**kw):
                self.assertRaises(Storage.CorruptDataError,
                                  self.mlist.HandleRequest, 1, **kw)
                self.assertEqual(self.mlist.GetHeldMessageIds(), [1, 2])
                self.assertTrue(os.path.exists(path))
        self.assertIn('heldmsg-rich-1.pck', self.log('error'))
        self.assertEqual(self.queued('INQUEUE_DIR'), [])
        self.assertFalse(os.path.isdir(self.mm_cfg.SPAM_DIR)
                         and os.listdir(self.mm_cfg.SPAM_DIR))
        # It can still be discarded without reading it.
        self.mlist.HandleRequest(1, self.mm_cfg.DISCARD)
        self.assertEqual(self.mlist.GetHeldMessageIds(), [2])
        self.assertFalse(os.path.exists(path))

    def test_corrupt_requests_database(self):
        from Mailman import Storage
        self.mlist.Save()
        data = self.snapshot_file('lists/rich/request.pck')
        with open(self.requests_file(), 'wb') as fp:
            fp.write(data[:len(data) // 2])
        self.mlist = self.reopen_list(self.mlist)
        self.assertRaises(Storage.CorruptDataError,
                          self.mlist.NumRequestsPending)
        self.assertRaises(Storage.CorruptDataError,
                          self.mlist.HoldMessage, self.msg, 'reason')
        self.mlist.Save()
        with open(self.requests_file(), 'rb') as fp:
            self.assertEqual(fp.read(), data[:len(data) // 2])

    def test_held_as_text(self):
        self.patch(self.mm_cfg, 'HOLD_MESSAGES_AS_PICKLES', 0)
        id = self.mlist.HoldMessage(self.msg, 'reason')
        self.assertEqual(self.mlist.GetRecord(id)[4], 'heldmsg-u-%d.txt' % id)
        self.assertFalse(os.path.exists(self.held_file(id)))
        path = self.held_file(id, 'txt')
        with open(path) as fp:
            self.assertIn('Subject: held\n', fp.read())
        msg = self.ListAdmin.readMessage(path)
        self.assertEqual(msg['message-id'], '<held@example.org>')

    def test_held_as_text_with_an_envelope_line(self):
        # As Generator(fp).flatten(msg, 1) of Python 2 wrote it.
        self.patch(self.mm_cfg, 'HOLD_MESSAGES_AS_PICKLES', 0)
        text = (b'From s@example.org  Wed Nov 25 12:00:00 2026\n'
                b'From: s@example.org\nSubject: Gr\xfc\xdfe\n'
                b'Message-ID: <held@example.org>\n\n'
                b'From the body\n\xe9\n')
        id = self.mlist.HoldMessage(
            self.Message.message_from_bytes(text), 'reason')
        path = self.held_file(id, 'txt')
        with open(path, 'rb') as fp:
            self.assertEqual(fp.read(), text.replace(b'\nFrom the',
                                                     b'\n>From the'))
        msg = self.ListAdmin.readMessage(path)
        self.assertEqual(msg['message-id'], '<held@example.org>')
        self.mlist.HandleRequest(id, self.mm_cfg.APPROVE)
        (msg, data), = self.queued('INQUEUE_DIR')
        self.assertEqual(msg['message-id'], '<held@example.org>')
        self.assertTrue(data['approved'])
        self.assertFalse(os.path.exists(path))

    def test_preserved_text_message(self):
        self.patch(self.mm_cfg, 'HOLD_MESSAGES_AS_PICKLES', 0)
        id = self.mlist.HoldMessage(self.msg, 'reason')
        self.mlist.HandleRequest(id, self.mm_cfg.DISCARD, preserve=1)
        spam = os.path.join(self.mm_cfg.SPAM_DIR, 'spam-u-%d.msg' % id)
        with open(spam) as fp:
            self.assertIn('Subject: held\n', fp.read())
        self.assertIn(u'Discarded posting', self.log('vette'))

    def test_lost_held_message_on_approval(self):
        id = self.mlist.HoldMessage(self.msg, 'reason')
        os.remove(self.held_file(id))
        self.mlist.HandleRequest(id, self.mm_cfg.APPROVE)
        # The request is forgotten, nothing is sent.
        self.assertEqual(self.mlist.GetHeldMessageIds(), [])
        self.assertEqual(self.queued('INQUEUE_DIR'), [])

    def test_lost_held_message_on_preserve(self):
        id = self.mlist.HoldMessage(self.msg, 'reason')
        os.remove(self.held_file(id))
        self.mlist.HandleRequest(id, self.mm_cfg.APPROVE, preserve=1)
        self.assertEqual(self.mlist.GetHeldMessageIds(), [])
        self.assertEqual(os.listdir(self.mm_cfg.SPAM_DIR)
                         if os.path.isdir(self.mm_cfg.SPAM_DIR) else [], [])
        self.assertEqual(self.queued('INQUEUE_DIR'), [])

    def test_lost_held_message_on_forward(self):
        id = self.mlist.HoldMessage(self.msg, 'reason')
        os.remove(self.held_file(id))
        self.assertRaises(self.Errors.LostHeldMessage,
                          self.mlist.HandleRequest, id, self.mm_cfg.DISCARD,
                          forward=1, addr='f@example.com')
        # The request stays.
        self.assertEqual(self.mlist.GetHeldMessageIds(), [id])

    def test_forward_to_several_addresses(self):
        self.mlist.addNewMember('f@example.com', password='pw',
                                language='de')
        id = self.mlist.HoldMessage(self.msg, 'reason')
        self.mlist.HandleRequest(id, self.mm_cfg.DISCARD, forward=1,
                                 addr='F <f@example.com>, g@example.com')
        (msg, data), = self.queued()
        self.assertEqual(data['recips'], ['f@example.com', 'g@example.com'])
        # In the list's language, not the member's.
        self.assertEqual(msg['subject'], 'Forward of moderated message')
        self.assertEqual(msg.get_content_type(), 'message/rfc822')
        self.assertEqual(msg.get_payload(0)['message-id'],
                         '<held@example.org>')

    def test_forward_to_one_member_in_their_language(self):
        self.mlist.available_languages = ['en', 'de']
        self.mlist.addNewMember('f@example.com', password='pw',
                                language='de')
        id = self.mlist.HoldMessage(self.msg, 'reason')
        self.mlist.HandleRequest(id, self.mm_cfg.DISCARD, forward=1,
                                 addr='F <f@example.com>')
        (msg, data), = self.queued()
        self.assertEqual(data['recips'], ['f@example.com'])
        self.assertNotEqual(msg['subject'], 'Forward of moderated message')

    def test_deferred_and_obsolete_unsubscription(self):
        self.mlist.addNewMember('a@example.com', password='pw')
        self.mlist.HoldUnsubscription('a@example.com')
        id, = self.mlist.GetUnsubscriptionIds()
        self.mlist.HandleRequest(id, self.mm_cfg.DEFER)
        self.assertEqual(self.mlist.GetUnsubscriptionIds(), [id])
        # Unsubscribed in the meantime: the approval does nothing more.
        self.mlist.ApprovedDeleteMember('a@example.com', admin_notif=0,
                                        userack=0)
        self.mlist.HandleRequest(id, self.mm_cfg.UNSUBSCRIBE)
        self.assertEqual(self.mlist.GetUnsubscriptionIds(), [])
        self.assertEqual(self.mlist.getMembers(), [])
