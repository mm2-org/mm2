# -*- coding: utf-8 -*-
"""Membership storage of a list: Mailman.OldStyleMemberships (reached
through MailList), MailList.AddMember and friends.

Member addresses are keys of dictionaries in the list's config.pck, real
names are stored as given, text or bytes alike.  The tests add members
with real names of every kind, save the list, load it again and look at
what a caller gets back, with the types.
"""
from __future__ import print_function

import os
import pickle
import unittest

from mmtest.compat import text_type
from unit.base import UnitTestCase

JOERG_UTF8 = b'J\xc3\xb6rg'
JOERG_TEXT = u'J\xf6rg'



class MembershipTestCase(UnitTestCase):
    def setUp(self):
        UnitTestCase.setUp(self)
        from Mailman import Errors, MailList, MemberAdaptor, UserDesc, mm_cfg
        self.Errors = Errors
        self.MailList = MailList
        self.MemberAdaptor = MemberAdaptor
        self.UserDesc = UserDesc.UserDesc
        self.mm_cfg = mm_cfg
        self.mlist = self.make_list()

    def reload(self):
        """Save the list and return a freshly loaded instance."""
        self.mlist.Save()
        self.mlist.Unlock()
        self.mlist = self.MailList.MailList('u')
        self._lists.append(self.mlist)
        return self.mlist

    def userdesc(self, address, **kw):
        return self.UserDesc(address, **kw)

    def approved_add(self, address, **kw):
        self.mlist.ApprovedAddMember(self.UserDesc(address, **kw),
                                     ack=False, admin_notif=False)



class AddMemberTest(MembershipTestCase):
    def test_new_member_is_a_member_in_any_case(self):
        self.mlist.addNewMember('Mixed.Case@Example.COM')
        for addr in ('mixed.case@example.com', 'MIXED.CASE@EXAMPLE.COM',
                     'Mixed.Case@example.com'):
            self.assertTrue(self.mlist.isMember(addr), addr)
            self.assertEqual(self.mlist.getMemberKey(addr),
                             'mixed.case@example.com')
        self.assertFalse(self.mlist.isMember('other@example.com'))

    def test_case_preserved_address(self):
        self.mlist.addNewMember('Mixed.Case@Example.COM')
        self.mlist.addNewMember('lower@example.com')
        # The case of the whole address is kept when the local part has
        # capital letters, otherwise the stored value is 0.
        self.assertEqual(self.mlist.members['mixed.case@example.com'],
                         'Mixed.Case@Example.COM')
        self.assertEqual(self.mlist.members['lower@example.com'], 0)
        for addr in ('mixed.case@example.com', 'MIXED.CASE@EXAMPLE.COM'):
            self.assertEqual(self.mlist.getMemberCPAddress(addr),
                             'Mixed.Case@Example.COM')
        for addr in ('lower@example.com', 'LOWER@Example.com'):
            self.assertEqual(self.mlist.getMemberCPAddress(addr),
                             'lower@example.com')

    def test_capitals_in_the_domain_alone_are_not_preserved(self):
        self.mlist.addNewMember('lower@Example.COM')
        self.assertEqual(self.mlist.members['lower@example.com'], 0)

    def test_cp_addresses_of_several_members(self):
        self.mlist.addNewMember('Mixed@example.com')
        self.assertEqual(
            self.mlist.getMemberCPAddresses(['MIXED@example.com', 'x@y.z']),
            ['Mixed@example.com', None])

    def test_the_cp_address_survives_a_save_and_load(self):
        self.mlist.addNewMember('Mixed.Case@Example.COM')
        mlist = self.reload()
        self.assertEqual(mlist.getMemberCPAddress('mixed.case@example.com'),
                         'Mixed.Case@Example.COM')

    def test_unknown_member_has_no_cp_address(self):
        self.assertRaises(self.Errors.NotAMemberError,
                          self.mlist.getMemberCPAddress, 'no@example.com')
        self.assertRaises(self.Errors.NotAMemberError,
                          self.mlist.getMemberKey, 'no@example.com')

    def test_adding_a_member_twice_in_another_case_is_refused(self):
        self.mlist.addNewMember('a@example.com')
        self.assertRaises(self.Errors.MMAlreadyAMember,
                          self.mlist.addNewMember, 'A@EXAMPLE.COM')

    def test_unknown_keyword_is_refused(self):
        self.assertRaises(ValueError, self.mlist.addNewMember,
                          'a@example.com', bogus=1)
        self.assertFalse(self.mlist.isMember('a@example.com'))

    def test_defaults(self):
        self.mlist.addNewMember('a@example.com')
        self.assertEqual(self.mlist.getMemberLanguage('a@example.com'), 'en')
        self.assertFalse(
            self.mlist.getMemberOption('a@example.com', self.mm_cfg.Digests))
        self.assertIsNone(self.mlist.getMemberName('a@example.com'))
        password = self.mlist.getMemberPassword('a@example.com')
        self.assertEqual(len(password), self.mm_cfg.MEMBER_PASSWORD_LENGTH)
        self.assertIsInstance(password, str)

    def test_password_authentication(self):
        self.mlist.addNewMember('a@example.com', password='pw1')
        self.assertEqual(
            self.mlist.authenticateMember('A@example.com', 'pw1'), 'pw1')
        self.assertEqual(
            self.mlist.authenticateMember('a@example.com', 'bad'), 0)
        self.assertRaises(self.Errors.NotAMemberError,
                          self.mlist.authenticateMember, 'x@example.com', 'p')

    def test_a_blank_real_name_is_not_stored(self):
        self.mlist.addNewMember('a@example.com', realname='')
        self.assertNotIn('a@example.com', self.mlist.usernames)

    def test_language_is_kept_for_an_available_language(self):
        self.mlist.available_languages = ['en', 'de', 'ja']
        self.mlist.addNewMember('de@example.com', language='de')
        self.assertEqual(self.mlist.getMemberLanguage('de@example.com'), 'de')

    def test_language_that_is_not_available_falls_back(self):
        self.mlist.addNewMember('de@example.com', language='de')
        self.assertEqual(self.mlist.language['de@example.com'], 'de')
        self.assertEqual(self.mlist.getMemberLanguage('de@example.com'), 'en')



class RealNameTest(MembershipTestCase):
    """Real names are stored as passed in and come back the same."""

    def test_every_kind_of_name_round_trips_through_save_and_load(self):
        names = {'ascii@example.com': u'Joerg',
                 'latin1@example.com': JOERG_TEXT,
                 'cyrillic@example.com':
                     u'\u0421\u0435\u0440\u0433\u0435\u0439',
                 'cjk@example.com': u'\u5c71\u7530'}
        for addr in sorted(names):
            self.mlist.addNewMember(addr, realname=names[addr])
        mlist = self.reload()
        for addr, name in names.items():
            got = mlist.getMemberName(addr)
            self.assertEqual(got, name)
            self.assertIs(type(got), type(name))

    def test_name_lookup_ignores_the_case_of_the_address(self):
        self.mlist.addNewMember('A@example.com', realname=JOERG_TEXT)
        self.assertEqual(self.mlist.getMemberName('a@EXAMPLE.com'),
                         JOERG_TEXT)

    def test_set_member_name_replaces_the_name(self):
        self.mlist.addNewMember('a@example.com', realname=JOERG_TEXT)
        self.mlist.setMemberName('a@example.com', JOERG_UTF8)
        got = self.mlist.getMemberName('a@example.com')
        self.assertEqual(got, JOERG_UTF8)
        self.assertIsInstance(got, bytes)

    def test_text_and_bytes_names_are_different_values(self):
        # The stored value is not normalised: text stays text, so a
        # caller that expects bytes gets something else.
        self.mlist.addNewMember('a@example.com', realname=JOERG_TEXT)
        self.mlist.addNewMember('b@example.com', realname=JOERG_UTF8)
        self.assertIsInstance(self.mlist.getMemberName('a@example.com'),
                              text_type)
        self.assertIsInstance(self.mlist.getMemberName('b@example.com'),
                              bytes)

    def test_a_name_that_is_not_a_member_is_an_error(self):
        self.assertRaises(self.Errors.NotAMemberError,
                          self.mlist.getMemberName, 'no@example.com')
        self.assertRaises(self.Errors.NotAMemberError,
                          self.mlist.setMemberName, 'no@example.com', 'x')

    def test_change_member_name_for_this_list_only(self):
        self.mlist.addNewMember('a@example.com', realname='old')
        self.mlist.ChangeMemberName('a@example.com', JOERG_TEXT, False)
        self.assertEqual(self.mlist.getMemberName('a@example.com'),
                         JOERG_TEXT)

    def test_change_member_name_in_all_lists_of_the_host(self):
        # An instance made by Create() holds the site lock until it is
        # unlocked, so a second list can only be created after
        # reloading the first.
        self.mlist = self.reopen_list(self.mlist)
        other = self.MailList.MailList()
        other.Create('other', 'owner@example.com', 'pw')
        self._lists.append(other)
        other.addNewMember('a@example.com', realname='old')
        other.Save()
        other.Unlock()
        self.mlist.addNewMember('a@example.com', realname='old')
        self.mlist.ChangeMemberName('a@example.com', JOERG_TEXT, True)
        again = self.MailList.MailList('other')
        self._lists.append(again)
        self.assertEqual(again.getMemberName('a@example.com'), JOERG_TEXT)



class ApprovedAddMemberTest(MembershipTestCase):
    def test_adds_the_member_with_the_description(self):
        self.approved_add('Foo.Bar@Example.COM', fullname=JOERG_TEXT,
                          password='pw', digest=0, lang='de')
        # The domain is lowercased before the address is stored.
        self.assertEqual(self.mlist.getMemberCPAddress('foo.bar@example.com'),
                         'Foo.Bar@example.com')
        name = self.mlist.getMemberName('foo.bar@example.com')
        self.assertEqual(name, JOERG_TEXT)
        self.assertIsInstance(name, text_type)
        self.assertEqual(
            self.mlist.getMemberPassword('foo.bar@example.com'), 'pw')

    def test_default_options_of_a_new_member(self):
        self.approved_add('a@example.com')
        mm_cfg = self.mm_cfg
        self.assertEqual(
            self.mlist.getMemberOption('a@example.com', mm_cfg.DisableMime),
            not self.mlist.mime_is_default_digest)
        self.assertEqual(
            self.mlist.getMemberOption('a@example.com', mm_cfg.Moderate),
            bool(self.mlist.default_member_moderation))
        # The list's default options are applied as well.
        new = self.mlist.new_member_options
        self.assertEqual(self.mlist.user_options['a@example.com'] & new, new)

    def test_already_a_member(self):
        self.approved_add('foo@example.com')
        self.assertRaises(self.Errors.MMAlreadyAMember, self.approved_add,
                          'Foo@Example.com')

    def test_bad_address(self):
        self.assertRaises(self.Errors.MMBadEmailError, self.approved_add,
                          'bad')
        self.assertRaises(self.Errors.MMHostileAddress, self.approved_add,
                          u'j\xf6@example.com')

    def test_banned_address(self):
        self.mlist.ban_list = ['^banned@']
        try:
            self.approved_add('Banned@example.com')
        except self.Errors.MembershipIsBanned as e:
            self.assertEqual(e.args, ('^banned@',))
        else:
            self.fail('not refused')
        self.assertFalse(self.mlist.isMember('banned@example.com'))

    def test_digest_default_follows_the_list(self):
        self.approved_add('a@example.com')
        self.assertFalse(self.mlist.getMemberOption('a@example.com',
                                                    self.mm_cfg.Digests))
        self.mlist.nondigestable = 0
        self.approved_add('b@example.com')
        self.assertTrue(self.mlist.getMemberOption('b@example.com',
                                                   self.mm_cfg.Digests))



class AddMemberPolicyTest(MembershipTestCase):
    def setUp(self):
        MembershipTestCase.setUp(self)
        # Pending requests are looked up through the list name.
        self.mlist = self.reopen_list(self.mlist)
        self.mlist.subscribe_policy = 0
        self.mlist.send_welcome_msg = 0
        self.mlist.admin_notify_mchanges = 0

    def test_open_policy_subscribes_at_once(self):
        ud = self.userdesc('Abc@Example.com', fullname=JOERG_UTF8)
        self.mlist.AddMember(ud)
        self.assertEqual(self.mlist.getMemberCPAddress('abc@example.com'),
                         'Abc@example.com')
        self.assertEqual(self.mlist.getMemberName('abc@example.com'),
                         JOERG_UTF8)

    def test_description_is_completed_with_defaults(self):
        ud = self.userdesc('a@example.com')
        self.mlist.AddMember(ud)
        self.assertEqual(ud.fullname, '')
        self.assertEqual(ud.digest, 0)
        self.assertEqual(ud.language, 'en')
        self.assertEqual(len(ud.password),
                         self.mm_cfg.MEMBER_PASSWORD_LENGTH)

    def test_refusals(self):
        self.mlist.AddMember(self.userdesc('abc@example.com'))
        for addr, exc in (
                ('abc@example.com', self.Errors.MMAlreadyAMember),
                ('ABC@Example.COM', self.Errors.MMAlreadyAMember),
                ('nodomain', self.Errors.MMBadEmailError),
                (u'j\xf6@example.com', self.Errors.MMHostileAddress),
                (self.mlist.GetListEmail(), self.Errors.MMBadEmailError)):
            self.assertRaises(exc, self.mlist.AddMember,
                              self.userdesc(addr))

    def test_digest_and_regular_delivery_have_to_be_available(self):
        self.mlist.digestable = 0
        self.assertRaises(self.Errors.MMCantDigestError,
                          self.mlist.AddMember,
                          self.userdesc('d@example.com', digest=1))
        self.mlist.digestable = 1
        self.mlist.nondigestable = 0
        self.assertRaises(self.Errors.MMMustDigestError,
                          self.mlist.AddMember,
                          self.userdesc('r@example.com', digest=0))

    def test_confirmation_policy_pends_the_subscription(self):
        self.patch(self.mm_cfg, 'REFUSE_SECOND_PENDING', 1)
        self.mlist.subscribe_policy = 1
        ud = self.userdesc('Abc@Example.com', fullname=JOERG_TEXT)
        self.assertRaises(self.Errors.MMSubscribeNeedsConfirmation,
                          self.mlist.AddMember, ud)
        self.assertFalse(self.mlist.isMember('abc@example.com'))
        # A second request is refused while the first one is pending.
        self.assertRaises(self.Errors.MMAlreadyPending,
                          self.mlist.AddMember,
                          self.userdesc('ABC@example.com'))

    def test_approval_policy_holds_the_request(self):
        self.mlist.subscribe_policy = 2
        self.assertRaises(self.Errors.MMNeedApproval, self.mlist.AddMember,
                          self.userdesc('abc@example.com',
                                        fullname=JOERG_UTF8))
        self.assertFalse(self.mlist.isMember('abc@example.com'))
        self.assertEqual(len(self.mlist.GetSubscriptionIds()), 1)



class DeleteMemberTest(MembershipTestCase):
    def test_remove_member_forgets_every_attribute(self):
        mlist = self.mlist
        mlist.addNewMember('A@example.com', realname=JOERG_TEXT,
                           password='pw', language='de')
        mlist.setMemberOption('a@example.com', self.mm_cfg.Moderate, 1)
        mlist.setMemberTopics('a@example.com', ['t'])
        mlist.setBounceInfo('a@example.com', {'x': 1})
        mlist.setDeliveryStatus('a@example.com', self.MemberAdaptor.BYUSER)
        mlist.removeMember('a@EXAMPLE.com')
        self.assertFalse(mlist.isMember('a@example.com'))
        for attr in ('passwords', 'user_options', 'members', 'digest_members',
                     'language', 'topics_userinterest', 'usernames',
                     'bounce_info', 'delivery_status'):
            self.assertNotIn('a@example.com', getattr(mlist, attr), attr)
        self.assertRaises(self.Errors.NotAMemberError, mlist.removeMember,
                          'a@example.com')

    def test_approved_delete_accepts_an_address_with_a_non_ascii_name(self):
        self.mlist.addNewMember('abc@example.com')
        self.mlist.ApprovedDeleteMember(JOERG_UTF8 + b' <abc@example.com>',
                                        userack=False, admin_notif=False)
        self.assertFalse(self.mlist.isMember('abc@example.com'))

    def test_delete_member_needs_no_approval_by_default(self):
        self.mlist.addNewMember('abc@example.com')
        self.mlist.DeleteMember('abc@example.com', userack=False,
                                admin_notif=False)
        self.assertFalse(self.mlist.isMember('abc@example.com'))

    def test_delete_member_with_an_approval_policy_holds_the_request(self):
        self.mlist.addNewMember('abc@example.com')
        self.mlist.unsubscribe_policy = 1
        self.assertRaises(self.Errors.MMNeedApproval,
                          self.mlist.DeleteMember, 'abc@example.com')
        self.assertTrue(self.mlist.isMember('abc@example.com'))



class ChangeAddressTest(MembershipTestCase):
    def test_everything_moves_to_the_new_address(self):
        mlist = self.mlist
        mlist.addNewMember('Mixed.Case@Example.COM', realname=JOERG_TEXT,
                           password='pw', language='en')
        mlist.setMemberOption('mixed.case@example.com',
                              self.mm_cfg.Moderate, 1)
        mlist.setDeliveryStatus('mixed.case@example.com',
                                self.MemberAdaptor.BYADMIN)
        mlist.changeMemberAddress('Mixed.Case@Example.COM',
                                  'New.Case@Example.org')
        self.assertFalse(mlist.isMember('mixed.case@example.com'))
        self.assertEqual(mlist.getMemberCPAddress('new.case@example.org'),
                         'New.Case@Example.org')
        self.assertEqual(mlist.getMemberName('new.case@example.org'),
                         JOERG_TEXT)
        self.assertEqual(mlist.getMemberPassword('new.case@example.org'),
                         'pw')
        self.assertTrue(mlist.getMemberOption('new.case@example.org',
                                              self.mm_cfg.Moderate))
        self.assertEqual(mlist.getDeliveryStatus('new.case@example.org'),
                         self.MemberAdaptor.BYADMIN)

    def test_digest_membership_is_kept(self):
        self.mlist.addNewMember('a@example.com', digest=1)
        self.mlist.changeMemberAddress('a@example.com', 'b@example.com')
        self.assertTrue(self.mlist.getMemberOption('b@example.com',
                                                   self.mm_cfg.Digests))
        self.assertIn('b@example.com', self.mlist.digest_members)

    def test_bounce_disabled_delivery_is_not_carried_over(self):
        self.mlist.addNewMember('a@example.com')
        self.mlist.setDeliveryStatus('a@example.com',
                                     self.MemberAdaptor.BYBOUNCE)
        self.mlist.changeMemberAddress('a@example.com', 'b@example.com')
        self.assertEqual(self.mlist.getDeliveryStatus('b@example.com'),
                         self.MemberAdaptor.ENABLED)

    def test_nodelete_keeps_the_old_address(self):
        self.mlist.addNewMember('a@example.com', realname=JOERG_UTF8)
        self.mlist.changeMemberAddress('a@example.com', 'b@example.com',
                                       nodelete=1)
        self.assertTrue(self.mlist.isMember('a@example.com'))
        self.assertEqual(self.mlist.getMemberName('b@example.com'),
                         JOERG_UTF8)

    def test_refused_changes(self):
        self.mlist.addNewMember('a@example.com')
        self.mlist.addNewMember('b@example.com')
        self.assertRaises(self.Errors.MMAlreadyAMember,
                          self.mlist.changeMemberAddress, 'a@example.com',
                          'B@example.com')
        self.assertRaises(self.Errors.NotAMemberError,
                          self.mlist.changeMemberAddress, 'x@example.com',
                          'y@example.com')

    def test_change_member_address_pends_a_confirmation(self):
        # The pending database is looked up through the list name.
        self.mlist = self.reopen_list(self.mlist)
        self.mlist.addNewMember('a@example.com')
        self.mlist.ChangeMemberAddress('a@example.com', 'New@Example.COM',
                                       False)
        self.assertTrue(self.mlist.isMember('a@example.com'))
        self.assertFalse(self.mlist.isMember('new@example.com'))
        from Mailman import Pending
        path = os.path.join(self.mlist.fullpath(), 'pending.pck')
        with open(path, 'rb') as fp:
            db = pickle.load(fp)
        self.assertEqual(
            [v for v in db.values() if isinstance(v, tuple)],
            [(Pending.CHANGE_OF_ADDRESS, 'a@example.com', 'New@example.com',
              False)])

    def test_change_member_address_refuses_bad_new_addresses(self):
        self.mlist.addNewMember('a@example.com')
        self.mlist.addNewMember('b@example.com')
        for new, exc in (
                ('bad', self.Errors.MMBadEmailError),
                (u'j\xf6@example.com', self.Errors.MMHostileAddress),
                (self.mlist.GetListEmail(), self.Errors.MMBadEmailError),
                ('b@example.com', self.Errors.MMAlreadyAMember)):
            self.assertRaises(exc, self.mlist.ChangeMemberAddress,
                              'a@example.com', new, False)
        self.mlist.ban_list = ['^banned@']
        self.assertRaises(self.Errors.MembershipIsBanned,
                          self.mlist.ChangeMemberAddress, 'a@example.com',
                          'banned@example.com', False)



class DeliveryStatusTest(MembershipTestCase):
    def setUp(self):
        MembershipTestCase.setUp(self)
        self.mlist.addNewMember('a@example.com')
        self.ma = self.MemberAdaptor

    def test_enabled_by_default(self):
        self.assertEqual(self.mlist.getDeliveryStatus('a@example.com'),
                         self.ma.ENABLED)
        self.assertEqual(
            self.mlist.getDeliveryStatusChangeTime('a@example.com'), 0)

    def test_each_reason_is_stored_with_a_time(self):
        for reason in (self.ma.BYUSER, self.ma.BYADMIN, self.ma.BYBOUNCE,
                       self.ma.UNKNOWN):
            self.mlist.setDeliveryStatus('A@example.com', reason)
            self.assertEqual(self.mlist.getDeliveryStatus('a@example.com'),
                             reason)
            when = self.mlist.getDeliveryStatusChangeTime('a@example.com')
            self.assertIsInstance(when, float)
            self.assertTrue(when > 0)

    def test_reasons_survive_a_save_and_load(self):
        self.mlist.setDeliveryStatus('a@example.com', self.ma.BYADMIN)
        mlist = self.reload()
        self.assertEqual(mlist.getDeliveryStatus('a@example.com'),
                         self.ma.BYADMIN)

    def test_enabling_clears_the_bounce_information(self):
        self.mlist.setBounceInfo('a@example.com', {'count': 1})
        self.mlist.setDeliveryStatus('a@example.com', self.ma.BYBOUNCE)
        self.assertEqual(self.mlist.getBouncingMembers(), ['a@example.com'])
        self.mlist.setDeliveryStatus('a@example.com', self.ma.ENABLED)
        self.assertIsNone(self.mlist.getBounceInfo('a@example.com'))
        self.assertEqual(self.mlist.getBouncingMembers(), [])
        self.assertEqual(self.mlist.getDeliveryStatus('a@example.com'),
                         self.ma.ENABLED)

    def test_members_by_status(self):
        self.mlist.addNewMember('b@example.com')
        self.mlist.setDeliveryStatus('b@example.com', self.ma.BYUSER)
        self.assertEqual(self.mlist.getDeliveryStatusMembers(),
                         ['b@example.com'])
        self.assertEqual(
            self.mlist.getDeliveryStatusMembers((self.ma.BYADMIN,)), [])
        self.assertEqual(
            self.mlist.getDeliveryStatusMembers((self.ma.ENABLED,)),
            ['a@example.com'])

    def test_invalid_reason_is_refused(self):
        self.assertRaises(AssertionError, self.mlist.setDeliveryStatus,
                          'a@example.com', 9)

    def test_non_member(self):
        self.assertRaises(self.Errors.NotAMemberError,
                          self.mlist.getDeliveryStatus, 'x@example.com')
        self.assertRaises(self.Errors.NotAMemberError,
                          self.mlist.setDeliveryStatus, 'x@example.com',
                          self.ma.BYUSER)



class DigestAndOptionsTest(MembershipTestCase):
    def setUp(self):
        MembershipTestCase.setUp(self)
        self.digests = self.mm_cfg.Digests
        self.mlist.addNewMember('a@example.com')

    def test_members_are_split_into_regular_and_digest(self):
        self.mlist.addNewMember('d@example.com', digest=1)
        self.assertEqual(self.mlist.getRegularMemberKeys(), ['a@example.com'])
        self.assertEqual(self.mlist.getDigestMemberKeys(), ['d@example.com'])
        self.assertEqual(sorted(self.mlist.getMembers()),
                         ['a@example.com', 'd@example.com'])
        self.assertTrue(self.mlist.getMemberOption('d@example.com',
                                                   self.digests))

    def test_switching_to_digests_moves_the_member(self):
        self.mlist.addNewMember('Mixed@example.com', digest=0)
        self.mlist.setMemberOption('mixed@example.com', self.digests, 1)
        self.assertNotIn('mixed@example.com', self.mlist.members)
        # The case preserved address moves along.
        self.assertEqual(self.mlist.digest_members['mixed@example.com'],
                         'Mixed@example.com')
        self.assertEqual(self.mlist.getMemberCPAddress('mixed@example.com'),
                         'Mixed@example.com')

    def test_switching_back_asks_for_one_last_digest(self):
        self.mlist.setMemberOption('a@example.com', self.digests, 1)
        self.mlist.setMemberOption('a@example.com', self.digests, 0)
        self.assertEqual(self.mlist.one_last_digest, {'a@example.com': 0})
        self.assertIn('a@example.com', self.mlist.members)

    def test_switching_to_digests_again_cancels_the_last_digest(self):
        self.mlist.setMemberOption('a@example.com', self.digests, 1)
        self.mlist.setMemberOption('a@example.com', self.digests, 0)
        self.mlist.setMemberOption('a@example.com', self.digests, 1)
        self.assertEqual(self.mlist.one_last_digest, {})

    def test_repeating_the_current_mode_is_an_error(self):
        self.assertRaises(self.Errors.AlreadyReceivingRegularDeliveries,
                          self.mlist.setMemberOption, 'a@example.com',
                          self.digests, 0)
        self.mlist.setMemberOption('a@example.com', self.digests, 1)
        self.assertRaises(self.Errors.AlreadyReceivingDigests,
                          self.mlist.setMemberOption, 'a@example.com',
                          self.digests, 1)

    def test_the_list_must_offer_the_mode(self):
        self.mlist.digestable = 0
        self.assertRaises(self.Errors.CantDigestError,
                          self.mlist.setMemberOption, 'a@example.com',
                          self.digests, 1)
        self.mlist.digestable = 1
        self.mlist.setMemberOption('a@example.com', self.digests, 1)
        self.mlist.nondigestable = 0
        self.assertRaises(self.Errors.MustDigestError,
                          self.mlist.setMemberOption, 'a@example.com',
                          self.digests, 0)

    def test_flags_are_bits_of_one_integer(self):
        opt = self.mlist.setMemberOption
        opt('a@example.com', self.mm_cfg.Moderate, 1)
        opt('a@example.com', self.mm_cfg.DisableMime, 1)
        flags = self.mm_cfg.Moderate | self.mm_cfg.DisableMime
        self.assertEqual(self.mlist.user_options['a@example.com'] & flags,
                         flags)
        self.assertIs(
            self.mlist.getMemberOption('a@example.com',
                                       self.mm_cfg.Moderate), True)
        opt('a@example.com', self.mm_cfg.Moderate, 0)
        self.assertIs(
            self.mlist.getMemberOption('a@example.com',
                                       self.mm_cfg.Moderate), False)

    def test_an_empty_option_set_is_removed(self):
        self.mlist.new_member_options = 0
        self.mlist.addNewMember('z@example.com')
        self.assertNotIn('z@example.com', self.mlist.user_options)
        self.mlist.setMemberOption('z@example.com', self.mm_cfg.Moderate, 1)
        self.assertIn('z@example.com', self.mlist.user_options)
        self.mlist.setMemberOption('z@example.com', self.mm_cfg.Moderate, 0)
        self.assertNotIn('z@example.com', self.mlist.user_options)

    def test_options_of_a_non_member(self):
        self.assertRaises(self.Errors.NotAMemberError,
                          self.mlist.setMemberOption, 'x@example.com',
                          self.mm_cfg.Moderate, 1)
        self.assertRaises(self.Errors.NotAMemberError,
                          self.mlist.getMemberOption, 'x@example.com',
                          self.mm_cfg.Moderate)

    def test_topics(self):
        self.mlist.setMemberTopics('A@example.com', ['one', 'two'])
        self.assertEqual(self.mlist.getMemberTopics('a@example.com'),
                         ['one', 'two'])
        self.mlist.setMemberTopics('a@example.com', [])
        self.assertEqual(self.mlist.getMemberTopics('a@example.com'), [])
        self.assertNotIn('a@example.com', self.mlist.topics_userinterest)


if __name__ == '__main__':
    unittest.main()
