# -*- coding: utf-8 -*-
"""Mailman.MailList, Mailman.Deliverer and Mailman.ListAdmin in process:
the parts that the mail flow and the web pages do not reach, or reach
only with settings the e2e tests cannot change (mm_cfg values are patched
here).

Notices that Mailman sends are taken from the virgin queue, where
Message.send() puts them; the log files are read from var/logs."""
from __future__ import print_function

import email
import glob
import io
import marshal
import os
import pickle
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
        with open(self.path('config.pck'), 'rb') as fp:
            state = pickle.load(fp)
        os.remove(self.path('config.pck'))
        os.remove(self.path('config.pck.last'))
        with open(self.path('config.db.last'), 'wb') as fp:
            marshal.dump(state, fp)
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



class SaveTest(MailListTestCase):
    def test_failed_write_keeps_the_old_state(self):
        import cPickle

        class FailingPickle(object):
            PicklingError = cPickle.PicklingError
            UnpicklingError = cPickle.UnpicklingError
            load = staticmethod(cPickle.load)

            @staticmethod
            def dump(*args):
                raise IOError(28, 'No space left on device')

        self.mlist.Save()
        with open(os.path.join(self.mlist.fullpath(), 'config.pck'),
                  'rb') as fp:
            before = fp.read()
        self.patch(self.MailList, 'cPickle', FailingPickle)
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
                      u'"^(unclosed": unbalanced parenthesis', log)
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
                      u'unbalanced parenthesis', self.log('error'))
        # A plain address matches in any case; the address given is
        # returned, not the entry.
        self.assertEqual(self.mlist.GetBannedPattern('Banned@Example.com'),
                         'Banned@Example.com')
        # @list entries are not looked at for the ban list.
        self.mlist.ban_list = ['@u']
        self.assertEqual(self.mlist.GetBannedPattern('x@example.com'), None)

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
        self.assertEqual(text.get_payload(decode=True), '(no subject)')
        self.assertEqual(attached.get_payload(0)['subject'], 'orig')

    @unittest.expectedFailure
    def test_forward_message_without_subject_keeps_the_text(self):
        # See "Deliverer.ForwardMessage puts the default subject into the
        # text" in tests/KNOWN-BUGS.
        orig = self.message('From: a@example.com\nSubject: orig\n\nBody\n')
        self.mlist.ForwardMessage(orig, text='Why it was forwarded')
        (msg, data), = self.queued()
        self.assertEqual(msg.get_payload(0).get_payload(decode=True),
                         'Why it was forwarded')

    def test_forward_message_with_subject_and_without_text(self):
        orig = self.message('From: a@example.com\nSubject: orig\n\nBody\n')
        self.mlist.ForwardMessage(orig, subject='Forwarded')
        (msg, data), = self.queued()
        self.assertEqual(msg['subject'], 'Forwarded')
        self.assertEqual(msg.get_payload(0).get_payload(decode=True),
                         'No reason given')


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

    def test_held_as_text(self):
        self.patch(self.mm_cfg, 'HOLD_MESSAGES_AS_PICKLES', 0)
        id = self.mlist.HoldMessage(self.msg, 'reason')
        path = self.held_file(id, 'txt')
        with open(path) as fp:
            self.assertIn('Subject: held\n', fp.read())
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
