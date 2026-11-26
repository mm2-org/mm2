# -*- coding: utf-8 -*-
"""Public CGI pages: listinfo, subscribe, confirm, roster and the driver.

Pages come from scripts/driver through mmtest.cgirun and are compared with
golden files tests/golden/cgi/public_<scenario>[_<n>].txt; the mail the
actions send is compared with tests/golden/mail/cgi_<scenario>[_<n>].txt.

Order.  Mailman sorts the overview of lists (by list name) and the roster
(by address), so those pages are recorded as they are.

Unknown lists make the CGIs write a line to var/logs/error; the tests that
ask for one set ``allow_errors`` and assert the logged text.
"""
from __future__ import print_function

import glob
import os
import re
import time
import unittest

from mmtest import env
from mmtest.admin import CGIBase, NEW_PW
from mmtest.bounces import BOUNCES, rewrite, sample_bytes
from mmtest.compat import to_text
from mmtest.mailflow import HOST

NEW = 'new@example.com'
MEMBER = 'member@example.com'
MEMBER_PW = 'memberpw'
ZEROS = '0' * 40



class ListinfoTest(CGIBase):
    def test_listinfo_overview(self):
        self.create_list('alpha', description=u'The alpha list')
        self.create_list('hidden', description=u'Not advertised',
                         advertised=0)
        res = self.request('listinfo')
        self.assertEqual(res.status, 200)
        self.assertIn('text/html', res.header('Content-Type'))
        self.assertIn('href="../listinfo/alpha"', res.text)
        self.assertIn('The alpha list', res.text)
        self.assertNotIn('Not advertised', res.text)
        self.assertNotIn('listinfo/hidden', res.text)
        self.assert_page_golden('public_listinfo_overview', res)
        # Positive control: the unadvertised list exists and has its page.
        res = self.request('listinfo', 'hidden')
        self.assertEqual(res.status, 200)
        self.assertIn('hidden', res.text)

    def test_listinfo_overview_sorted_with_non_ascii_description(self):
        self.create_list('zulu', description=u'Z list')
        self.create_list('beta', language='de',
                         description=u'Gr\xfc\xdfe aus M\xfcnchen')
        res = self.request('listinfo')
        self.assertTrue(res.text.index('listinfo/beta') <
                        res.text.index('listinfo/mailman') <
                        res.text.index('listinfo/zulu'))
        # Descriptions are written as HTML entities.
        self.assertIn(u'Gr&#252;&#223;e aus M&#252;nchen', res.text)
        self.assert_page_golden('public_listinfo_overview_sorted', res)

    def test_listinfo_list_page(self):
        self.create_list('en', description=u'English list')
        self.create_list('de', language='de',
                         description=u'Gr\xfc\xdfe aus M\xfcnchen')
        self.create_list(
            'ja', language='ja',
            description=u'\u65e5\u672c\u8a9e\u306e\u30ea\u30b9\u30c8')
        charsets = {'en': 'us-ascii', 'de': 'iso-8859-1', 'ja': 'euc-jp'}
        for name in ('en', 'de', 'ja'):
            res = self.request('listinfo', name)
            self.assertEqual(res.status, 200)
            self.assertIn('charset=' + charsets[name],
                          res.header('Content-Type').lower())
            forms = res.forms()
            subscribe = [f for f in forms
                         if f['action'].endswith('/subscribe/' + name)]
            self.assertEqual(len(subscribe), 1)
            self.assertEqual(subscribe[0]['method'], 'post')
            self.assertTrue(set(['digest', 'email', 'fullname', 'pw',
                                 'pw-conf'])
                            <= set(subscribe[0]['fields']))
            self.assert_page_golden('public_listinfo_%s' % name, res)
        de = self.request('listinfo', 'de').text
        self.assertIn(u'Gr\xfc\xdfe aus M\xfcnchen', de)
        ja = self.request('listinfo', 'ja').text
        self.assertIn(u'\u65e5\u672c\u8a9e\u306e\u30ea\u30b9\u30c8', ja)

    def test_listinfo_language_parameter(self):
        self.create_list('test')
        res = self.request('listinfo', 'test', params=[('language', 'de')])
        self.assertEqual(res.status, 200)
        self.assertIn('iso-8859-1', res.header('Content-Type').lower())
        self.assert_page_golden('public_listinfo_language_de', res)
        # An unknown language falls back to the list's own.
        res = self.request('listinfo', 'test', params=[('language', 'xx')])
        self.assertEqual(res.text, self.request('listinfo', 'test').text)

    def test_listinfo_mixed_case_list_name(self):
        self.create_list('test')
        res = self.request('listinfo', 'TeSt')
        self.assertEqual(res.status, 200)
        self.assertEqual(res.text, self.request('listinfo', 'test').text)



class SubscribeTest(CGIBase):
    def post_subscribe(self, listname='test', email=NEW, fullname='New Member',
                       pw=NEW_PW, pw_conf=None, **extra):
        params = [('email', email), ('fullname', fullname), ('pw', pw),
                  ('pw-conf', pw if pw_conf is None else pw_conf),
                  ('digest', '0'), ('email-button', 'Subscribe')]
        params += sorted(extra.items())
        return self.request('subscribe', listname, method='POST',
                            params=params)

    def test_subscribe_form_post(self):
        self.create_list('test', private_roster=0)
        res = self.post_subscribe()
        self.assertEqual(res.status, 200)
        self.assertIn(NEW, res.text)
        self.assertIn('Confirmation from your email address is required',
                      res.text)
        self.assert_page_golden('public_subscribe_form_post', res)
        # Nobody is subscribed before the confirmation.
        self.assertEqual(self.members('test'), [])
        msgs = self.sent()
        self.assertEqual([m.rcpttos for m in msgs], [[NEW]])
        cookie = self.confirm_cookie(msgs[0])
        self.assert_each_delivered_golden('cgi_subscribe_confirm', msgs)

        page, params = self.confirm_form('test', cookie)
        self.assertEqual(page.forms()[0]['fields']['cookie'], cookie)
        self.assertEqual(page.forms()[0]['fields']['realname'], 'New Member')
        self.assert_page_golden('public_subscribe_confirm_prompt', page)

        res = self.request('confirm', 'test', method='POST',
                           params=params + [('submit', 'Subscribe')])
        self.assertEqual(res.status, 200)
        self.assertIn('Subscription request confirmed', res.text)
        self.assert_page_golden('public_subscribe_confirmed', res)
        self.assertEqual(self.members('test'), [NEW])
        self.assert_each_delivered_golden('cgi_subscribe_welcome',
                                          self.sent())

    def test_subscribe_with_private_roster_says_nothing_about_the_address(self):
        self.create_list('test', private_roster=1)
        self.subscribe('test', MEMBER)
        self.set_member_password('test', MEMBER, MEMBER_PW)
        new = self.post_subscribe()
        self.assertIn('Your subscription request has been received',
                      new.text)
        self.assertEqual([m.rcpttos for m in self.sent()], [[NEW]])
        self.assert_page_golden('public_subscribe_private_new', new)
        # An existing member gets the very same page ...
        known = self.post_subscribe(email=MEMBER)
        self.assertEqual(known.text.replace(MEMBER, NEW),
                         new.text.replace(MEMBER, NEW))
        self.assert_page_golden('public_subscribe_private_member', known)
        # ... and a warning by mail (WARN_MEMBER_OF_SUBSCRIBE), where the
        # new address got a confirmation request instead.
        msgs = self.sent()
        self.assertEqual([m.rcpttos for m in msgs], [[MEMBER]])
        self.assertIn(b'Mailman privacy alert', msgs[0].data)
        self.assert_each_delivered_golden('cgi_subscribe_privacy_alert',
                                          msgs, 1)

    def test_subscribe_already_member_public_roster(self):
        self.create_list('test', private_roster=0)
        self.subscribe('test', MEMBER)
        res = self.post_subscribe(email=MEMBER)
        self.assertIn('You are already subscribed.', res.text)
        self.assert_page_golden('public_subscribe_already_member', res)
        # No privacy alert: the roster is public anyway.
        self.assertEqual(self.sent(), [])

    def test_subscribe_errors(self):
        self.create_list('test', private_roster=0,
                         ban_list=[u'banned@example.com',
                                   u'^spam.*@evil\\.org'])
        cases = [
            ('bad_address', dict(email='not-an-address'),
             'The email address you supplied is not valid'),
            ('banned', dict(email='banned@example.com'),
             'banned from this'),
            ('banned_pattern', dict(email='spam99@evil.org'),
             'banned from this'),
            ('no_address', dict(email=''),
             'You must supply a valid email address.'),
            ('password_mismatch', dict(pw='one', pw_conf='two'),
             'Your passwords did not match.'),
            ('password_unconfirmed', dict(pw='one', pw_conf=''),
             'If you supply a password, you must confirm it.'),
            ('self_subscribe',
             dict(email='test@' + HOST),
             'You may not subscribe a list to itself!'),
        ]
        for scenario, kw, text in cases:
            res = self.post_subscribe(**kw)
            self.assertEqual(res.status, 200, scenario)
            self.assertIn(text, res.text, scenario)
            self.assert_page_golden('public_subscribe_error_' + scenario,
                                    res)
        self.assertEqual(self.members('test'), [])
        # Positive control: a good request in the same list is accepted
        # (and mailed) ...
        res = self.post_subscribe()
        self.assertIn('Instructions are being sent to you', res.text)
        self.assertEqual([m.rcpttos for m in self.sent()], [[NEW]])
        # ... while none of the failed ones sent anything: checked above by
        # the single message here.

    def test_subscribe_open_policy_and_approval(self):
        self.create_list('open', subscribe_policy=0, private_roster=0)
        res = self.post_subscribe('open')
        self.assertIn('You have been successfully subscribed', res.text)
        self.assert_page_golden('public_subscribe_open', res)
        self.assertEqual(self.members('open'), [NEW])
        self.assert_each_delivered_golden('cgi_subscribe_open', self.sent())

        # Policy 2: the moderator approves, no confirmation by the user.
        self.create_list('moderated', subscribe_policy=2, private_roster=0)
        res = self.post_subscribe('moderated')
        self.assertIn('Your subscription request was deferred', res.text)
        self.assert_page_golden('public_subscribe_approval_only', res)
        self.assertEqual(self.members('moderated'), [])
        msgs = self.sent()
        self.assertEqual([m.rcpttos for m in msgs],
                         [['moderated-owner@' + HOST]])
        self.assert_each_delivered_golden('cgi_subscribe_approval_only',
                                          msgs, 1)

        # Policy 3: the user confirms first, then the moderator approves.
        self.create_list('both', subscribe_policy=3, private_roster=0)
        res = self.post_subscribe('both')
        self.assertIn('Instructions are being sent to you', res.text)
        cookie = self.confirm_cookie(self.only(self.sent(), NEW))
        _, params = self.confirm_form('both', cookie)
        res = self.request('confirm', 'both', method='POST',
                           params=params + [('submit', 'Subscribe')])
        self.assertIn('Awaiting moderator approval', res.text)
        self.assert_page_golden('public_subscribe_approval', res)
        self.assertEqual(self.members('both'), [])
        msgs = self.sent()
        self.assertEqual([m.rcpttos for m in msgs],
                         [['both-owner@' + HOST]])
        self.assert_each_delivered_golden('cgi_subscribe_approval', msgs, 1)

    def test_subscribe_non_ascii_name(self):
        self.create_list('de', language='de', private_roster=0)
        # A browser sends the form in the charset of the page.
        res = self.post_subscribe('de', fullname=u'J\xfcrgen'.encode(
            'iso-8859-1'))
        self.assertIn('iso-8859-1', res.header('Content-Type').lower())
        self.assert_page_golden('public_subscribe_non_ascii', res)
        msgs = self.sent()
        cookie = self.confirm_cookie(self.only(msgs, NEW))
        self.assert_each_delivered_golden('cgi_subscribe_non_ascii', msgs, 1)
        page, params = self.confirm_form('de', cookie)
        self.assertEqual(page.forms()[0]['fields']['realname'],
                         u'J\xfcrgen')
        self.assert_page_golden('public_subscribe_non_ascii_confirm', page)

    def test_subscribe_without_list_and_unknown_list(self):
        self.allow_errors = True
        res = self.request('subscribe', '', method='POST')
        self.assertEqual(res.status, 200)
        self.assertIn('Invalid options to CGI script', res.text)
        self.assert_page_golden('public_subscribe_no_list', res)
        res = self.request('subscribe', 'nosuch', method='POST',
                           params=[('email', NEW)])
        self.assertEqual(res.status, 404)
        self.assert_page_golden('public_subscribe_unknown_list', res)
        self.assertEqual(len(self.error_lines()), 1)
        self.assertIn('subscribe: No such list "nosuch"',
                      self.error_lines()[0])



class ConfirmTest(CGIBase):
    def test_confirm_prompt_and_subscribe(self):
        self.create_list('test', private_roster=0)
        cookie = self.mail_subscribe('test', NEW)
        page, params = self.confirm_form('test', cookie)
        self.assertEqual(page.forms()[0]['fields']['cookie'], cookie)
        self.assertIn('Confirm subscription request', page.text)
        self.assert_page_golden('public_confirm_prompt', page)
        # The confirmation changes nothing until it is submitted.
        self.assertEqual(self.members('test'), [])

        res = self.request('confirm', 'test', method='POST',
                           params=params + [('submit', 'Subscribe')])
        self.assertEqual(res.status, 200)
        self.assertIn('Subscription request confirmed', res.text)
        self.assert_page_golden('public_confirm_subscribed', res)
        self.assertEqual(self.members('test'), [NEW])
        self.assert_each_delivered_golden('cgi_confirm_welcome',
                                          self.sent())

        # The cookie is used up.
        res = self.request('confirm', 'test', params=[('cookie', cookie)])
        self.assertIn('Invalid confirmation string', res.text)
        self.assert_page_golden('public_confirm_reused', res)

    def test_confirm_cookie_in_path(self):
        self.create_list('test')
        cookie = self.mail_subscribe('test', NEW)
        res = self.request('confirm', 'test/' + cookie)
        self.assertIn('Confirm subscription request', res.text)
        self.assertEqual(res.forms()[0]['fields']['cookie'], cookie)

    def test_confirm_cancel(self):
        self.create_list('test')
        cookie = self.mail_subscribe('test', NEW)
        _, params = self.confirm_form('test', cookie)
        res = self.request('confirm', 'test', method='POST',
                           params=params + [('cancel', 'Cancel')])
        self.assertIn('You have canceled your subscription request',
                      res.text)
        self.assert_page_golden('public_confirm_cancelled', res)
        self.assertEqual(self.members('test'), [])
        self.assertEqual(self.sent(), [])
        res = self.request('confirm', 'test', params=[('cookie', cookie)])
        self.assertIn('Invalid confirmation string', res.text)

    def test_confirm_changes_name_and_language(self):
        self.create_list('test', private_roster=0)
        cookie = self.mail_subscribe('test', NEW)
        _, params = self.confirm_form('test', cookie, realname='Other Name',
                                      digests='1')
        res = self.request('confirm', 'test', method='POST',
                           params=params + [('submit', 'Subscribe')])
        self.assertIn('Subscription request confirmed', res.text)
        self.assertEqual(self.members('test', 'digest'), [NEW])
        res = self.run_bin('list_members', '-f', 'test')
        self.assertEqual(res.out.strip(), 'Other Name <%s>' % NEW)
        self.sent()

    def test_confirm_bad_and_expired_cookie(self):
        self.create_list('test')
        res = self.request('confirm', 'test', params=[('cookie', ZEROS)])
        self.assertEqual(res.status, 200)
        self.assertIn('Invalid confirmation string', res.text)
        self.assertIn('approximately\n    3 days', res.text)
        self.assert_page_golden('public_confirm_bad_cookie', res)
        # The cookie is echoed escaped.
        res = self.request('confirm', 'test',
                           params=[('cookie', '<script>x</script>')])
        self.assertIn('&lt;script&gt;x&lt;/script&gt;', res.text)
        self.assertNotIn('<script>', res.text)
        self.assert_page_golden('public_confirm_bad_cookie_escaped', res)
        # Empty and missing cookies ask for one.
        res = self.request('confirm', 'test', params=[('cookie', '')])
        self.assertIn('Confirmation string was empty.', res.text)
        self.assert_page_golden('public_confirm_empty_cookie', res)
        res = self.request('confirm', 'test')
        self.assertIn('Enter confirmation cookie', res.text)
        self.assertEqual(res.forms()[0]['fields'], {'cookie': ''})
        self.assert_page_golden('public_confirm_ask_cookie', res)
        # Too many path parts, and no list at all.
        res = self.request('confirm', 'test/a/b')
        self.assertIn('Bad confirmation string', res.text)
        self.assert_page_golden('public_confirm_extra_path', res)
        res = self.request('confirm', '')
        self.assertIn('Bad confirmation string', res.text)
        self.assert_page_golden('public_confirm_no_list', res)

    def test_confirm_expired_and_purged_cookie(self):
        self.create_list('test')
        # Pending requests are only purged when pending.pck is written, so
        # let the first one expire, then create another (see KNOWN-BUGS,
        # entry 'Pending accepts an expired cookie').
        self.env['MMTEST_PENDING_REQUEST_LIFE'] = '1'
        old = self.mail_subscribe('test', 'old@example.com')
        time.sleep(2.2)
        new = self.mail_subscribe('test', NEW)
        del self.env['MMTEST_PENDING_REQUEST_LIFE']
        res = self.request('confirm', 'test', params=[('cookie', old)])
        self.assertIn('Invalid confirmation string', res.text)
        self.assert_page_golden('public_confirm_expired', res)
        # Positive control: the newer one is still good.
        res = self.request('confirm', 'test', params=[('cookie', new)])
        self.assertIn('Confirm subscription request', res.text)



class ConfirmOtherRequestsTest(CGIBase):
    """Confirmation pages for held messages, re-enabling a member disabled
    by bounces, and requests whose member is gone."""

    STRANGER = 'stranger@example.org'

    def held_message(self):
        """A non-member's message is held; returns the cookie from the
        notice the sender got."""
        self.create_list('test')
        self.subscribe('test', MEMBER)
        raw = self.make_message(sender=self.STRANGER, subject='Let me in')
        msgs = self.flow('test', raw)
        notice = self.only(msgs, self.STRANGER)
        found = re.findall(r'/confirm/test/([0-9a-f]{40})',
                           to_text(notice.data, 'latin-1'))
        self.assertEqual(len(found), 1)
        self.smtp.clear()
        return found[0]

    def held_files(self):
        return glob.glob(os.path.join(env.VAR, 'data', 'heldmsg-test-*.pck'))

    def test_held_message_prompt_and_cancel(self):
        cookie = self.held_message()
        page, params = self.confirm_form('test', cookie)
        self.assertIn('Cancel held message posting', page.text)
        self.assertIn('Let me in', page.text)
        self.assert_page_golden('public_confirm_held_prompt', page)
        res = self.request('confirm', 'test', method='POST',
                           params=params + [('cancel', 'Cancel')])
        self.assertIn('the list moderator will still have the', res.text)
        self.assert_page_golden('public_confirm_held_kept', res)
        # The moderator can still decide: the message is held ...
        self.assertEqual(len(self.held_files()), 1)
        # ... and the cookie is used up.
        res = self.request('confirm', 'test', params=[('cookie', cookie)])
        self.assertIn('Invalid confirmation string', res.text)

    def test_held_message_discarded_by_sender(self):
        cookie = self.held_message()
        _, params = self.confirm_form('test', cookie)
        res = self.request('confirm', 'test', method='POST',
                           params=params + [('submit', 'Cancel posting')])
        self.assertIn('Posted message canceled', res.text)
        self.assertIn('Let me in', res.text)
        self.assert_page_golden('public_confirm_held_discarded', res)
        self.assertEqual(self.held_files(), [])
        self.assertIn('Sender discarded message via web',
                      self.log('vette'))
        self.assertEqual(self.sent(), [])
        res = self.request('confirm', 'test', params=[('cookie', cookie)])
        self.assertIn('Invalid confirmation string', res.text)

    def test_held_message_already_handled_by_moderator(self):
        cookie = self.held_message()
        _, params = self.confirm_form('test', cookie)
        held = self.held_files()
        self.assertEqual(len(held), 1)
        self.assert_ok(self.run_bin('discard', '-q', held[0]))
        self.assertEqual(self.held_files(), [])
        res = self.request('confirm', 'test', method='POST',
                           params=params + [('submit', 'Cancel posting')])
        self.assertIn('could not be found', res.text)
        self.assert_page_golden('public_confirm_held_gone', res)

    def disabled_member(self):
        """MEMBER is disabled by a bounce; returns the re-enable cookie."""
        self.create_list('test')
        self.configure('test', bounce_score_threshold=1.0)
        self.subscribe('test', MEMBER, 'other@example.com')
        self.set_member_password('test', MEMBER, MEMBER_PW)
        msgs = self.flow('test', rewrite(sample_bytes('postfix_01.txt'),
                                         BOUNCES, 'xxxxx@local.ie', MEMBER),
                         script='bounces')
        cookie = self.confirm_cookie(self.only(msgs, MEMBER))
        self.smtp.clear()
        return cookie

    def disabled(self):
        res = self.run_bin('list_members', '-n', 'test')
        self.assert_ok(res)
        return res.out.split()

    # The date of the last bounce, "Tuesday, November 24, 2026".
    DATE_MASK = [(r'\b[A-Z][a-z]+day, [A-Z][a-z]+ \d\d, \d{4}\b', '<DATE>')]

    def test_reenable_prompt_cancel_and_confirm(self):
        cookie = self.disabled_member()
        self.assertEqual(self.disabled(), [MEMBER])
        page, params = self.confirm_form('test', cookie)
        self.assertIn('Re-enable mailing list membership', page.text)
        self.assertIn(MEMBER, page.text)
        self.assert_page_golden('public_confirm_reenable_prompt', page,
                                mask=self.DATE_MASK)
        res = self.request('confirm', 'test', method='POST',
                           params=params + [('cancel', 'Cancel')])
        self.assertIn('You have canceled the re-enabling', res.text)
        self.assert_page_golden('public_confirm_reenable_cancelled', res)
        # Canceling changes nothing and keeps the cookie valid.
        self.assertEqual(self.disabled(), [MEMBER])
        res = self.request('confirm', 'test', method='POST',
                           params=params + [('submit', 'Re-enable')])
        self.assertIn('Membership re-enabled.', res.text)
        self.assert_page_golden('public_confirm_reenable_done', res)
        self.assertEqual(self.disabled(), [])
        self.assertEqual(sorted(self.members('test')),
                         ['member@example.com', 'other@example.com'])
        self.assertEqual(self.sent(), [])
        res = self.request('confirm', 'test', params=[('cookie', cookie)])
        self.assertIn('Invalid confirmation string', res.text)

    def removed_member_cookie(self):
        cookie = self.disabled_member()
        _, params = self.confirm_form('test', cookie)
        self.assert_ok(self.run_bin('remove_members', 'test', MEMBER))
        self.assertEqual(self.members('test'), ['other@example.com'])
        return cookie, params

    def test_reenable_confirm_after_member_was_removed(self):
        cookie, params = self.removed_member_cookie()
        res = self.request('confirm', 'test', method='POST',
                           params=params + [('submit', 'Re-enable')])
        self.assertIn('Invalid confirmation string', res.text)
        self.assertIn('already been unsubscribed', res.text)
        self.assert_page_golden('public_confirm_reenable_gone', res)
        self.assertEqual(self.members('test'), ['other@example.com'])

    def test_reenable_prompt_after_member_was_removed(self):
        # Pinned: the prompt for a member who is gone raises (see
        # KNOWN-BUGS, entry 'Re-enable prompt crashes for a removed
        # member').
        self.allow_errors = True
        cookie, _ = self.removed_member_cookie()
        res = self.request('confirm', 'test', params=[('cookie', cookie)])
        self.assertIn('hit a bug', res.text)
        self.assertIn('NotAMemberError: ' + MEMBER, self.log('error'))

    @unittest.expectedFailure
    def test_reenable_prompt_after_member_was_removed_says_so(self):
        # See KNOWN-BUGS, entry 'Re-enable prompt crashes for a removed
        # member'.
        self.allow_errors = True
        cookie, _ = self.removed_member_cookie()
        res = self.request('confirm', 'test', params=[('cookie', cookie)])
        self.assertIn('already been unsubscribed', res.text)

    def test_unsubscription_after_member_was_removed(self):
        self.create_list('test')
        self.subscribe('test', MEMBER, 'other@example.com')
        raw = self.raw(u'unsubscribe', sender=MEMBER,
                       to='test-request@' + HOST, subject=u'')
        msgs = self.flow('test', raw, script='request')
        cookie = self.confirm_cookie(self.only(msgs, MEMBER))
        self.smtp.clear()
        page, params = self.confirm_form('test', cookie)
        self.assertIn(MEMBER, page.text)
        self.assert_ok(self.run_bin('remove_members', 'test', MEMBER))
        # The prompt and the confirmation both report that the member is
        # gone, and the request is dropped.
        res = self.request('confirm', 'test', params=[('cookie', cookie)])
        self.assertIn('is not', res.text)
        self.assertIn('a member of the mailing list', res.text)
        self.assert_page_golden('public_confirm_unsubscribe_gone', res)
        res = self.request('confirm', 'test', params=[('cookie', cookie)])
        self.assertIn('Invalid confirmation string', res.text)
        self.assertEqual(self.members('test'), ['other@example.com'])



class RosterTest(CGIBase):
    """Members: a (regular, known password), b (digest), c (regular,
    conceals its subscription), d (regular, delivery disabled by the
    user, shown in parentheses)."""

    A, B, C, D = ['%s@example.com' % x for x in 'abcd']

    def setup_roster(self, private_roster):
        self.create_list('test', private_roster=private_roster)
        self.subscribe('test', self.A, self.C, self.D)
        self.subscribe('test', self.B, digest=True)
        self.set_member_password('test', self.A, MEMBER_PW)
        self.set_member_option('test', self.C, 'ConcealSubscription')
        self.set_delivery_status('test', self.D, 'BYUSER')

    # The roster obscures addresses ("a at example.com").
    def assertListed(self, address, res):
        self.assertIn('>%s<' % address.replace('@', ' at '), res.text)

    def assertNotListed(self, address, res):
        self.assertNotIn(address.replace('@', ' at '), res.text)

    def roster(self, params=None, cookies=None):
        return self.request('roster', 'test', method='POST',
                            params=params, cookies=cookies)

    def test_public_roster(self):
        self.setup_roster(0)
        res = self.roster()
        self.assertEqual(res.status, 200)
        for shown in (self.A, self.B, self.D):
            self.assertIn(shown.replace('@', ' at '), res.text)
        self.assertNotIn('c at example.com', res.text)
        self.assertIn('1 private member not shown', res.text)
        self.assertFalse(res.cookies)
        self.assert_page_golden('public_roster_public', res)
        # The list admin sees the concealed member too, and gets a cookie.
        res = self.roster([('roster-pw', 'adminpw')])
        self.assertListed(self.C, res)
        self.assertNotIn('private member not shown', res.text)
        self.assertEqual(len(res.cookies), 1)
        self.assert_page_golden('public_roster_public_admin', res)

    def test_members_only_roster(self):
        self.setup_roster(1)
        res = self.request('roster', 'test')
        self.assertEqual(res.status, 401)
        self.assertNotListed(self.A, res)
        self.assert_page_golden('public_roster_members_anonymous', res)
        res = self.roster([('roster-email', self.A), ('roster-pw', 'wrong')])
        self.assertEqual(res.status, 401)
        self.assert_page_golden('public_roster_members_wrong_password', res)
        # Positive controls: the member, and the admin, get in.
        res = self.roster([('roster-email', self.A),
                           ('roster-pw', MEMBER_PW)])
        self.assertEqual(res.status, 200)
        self.assertListed(self.B, res)
        self.assertNotListed(self.C, res)
        self.assert_page_golden('public_roster_members_ok', res)
        res = self.roster([('roster-pw', 'adminpw')])
        self.assertEqual(res.status, 200)
        self.assertListed(self.C, res)
        # With the cookie of the options page no password is needed.
        cookies = self.user_login('test', self.A, MEMBER_PW)
        res = self.roster(cookies=cookies)
        self.assertEqual(res.status, 200)
        self.assertListed(self.B, res)
        self.assertNotListed(self.C, res)
        # The cookie belongs to member a: it does not open the roster for
        # the address of another member.
        res = self.roster([('roster-email', self.B)], cookies=cookies)
        self.assertEqual(res.status, 401)
        self.assert_page_golden('public_roster_members_other_cookie', res)

    def test_admin_only_roster(self):
        self.setup_roster(2)
        res = self.roster([('roster-email', self.A),
                           ('roster-pw', MEMBER_PW)])
        self.assertEqual(res.status, 401)
        self.assertNotListed(self.B, res)
        self.assert_page_golden('public_roster_admin_member_denied', res)
        cookies = self.user_login('test', self.A, MEMBER_PW)
        self.assertEqual(self.roster(cookies=cookies).status, 401)
        res = self.roster([('roster-pw', 'adminpw')])
        self.assertEqual(res.status, 200)
        self.assertListed(self.C, res)
        self.assert_page_golden('public_roster_admin_ok', res)
        res = self.roster(cookies=self.admin_login('test'))
        self.assertEqual(res.status, 200)
        self.assertListed(self.C, res)

    def test_roster_without_list(self):
        res = self.request('roster', '')
        self.assertIn('Invalid options to CGI script', res.text)
        self.assert_page_golden('public_roster_no_list', res)



class UnknownListTest(CGIBase):
    def test_unknown_list_page(self):
        self.allow_errors = True
        self.create_list('test')
        for script in ('listinfo', 'roster', 'confirm', 'options', 'admin'):
            res = self.request(script, 'nosuch')
            self.assertEqual(res.status, 404, script)
            self.assertIn('No such list', res.text, script)
            self.assert_page_golden('public_unknown_list_' + script, res)
        # The name is escaped.
        res = self.request('listinfo', '<i>x')
        self.assertIn('&lt;i&gt;x', res.text)
        self.assertNotIn('<em><i>', res.text)
        # Positive control: the same request for a real list works.
        self.assertEqual(self.request('listinfo', 'test').status, 200)
        self.assertEqual(
            [re.sub(r':.*', '', l.split(' No such list')[0])
             for l in self.error_lines()],
            ['listinfo', 'roster', 'confirm', 'options', 'admin',
             'listinfo'])



class DriverTest(CGIBase):
    def test_driver_error_page(self):
        self.allow_errors = True
        res = self.request('nonexistent_module')
        self.assertEqual(res.status, 200)
        self.assertIn('We\'re sorry, we hit a bug!', res.text)
        # Stealth mode: no traceback on the page ...
        self.assertNotIn('Traceback', res.text)
        self.assert_page_golden('public_driver_error', res)
        # ... but in the error log.
        log = self.log('error')
        self.assertIn('[----- Traceback ------]', log)
        self.assertIn('AttributeError', log)
        self.assertIn('nonexistent_module', log)

    def test_driver_refuses_unknown_methods(self):
        res = self.request('listinfo', method='PUT')
        self.assertEqual(res.status, 405)
        self.assertEqual(res.header('Content-Type'), 'text/plain')
        self.assert_page_golden('public_driver_bad_method', res)
        # HEAD is allowed (positive control).
        self.assertEqual(self.request('listinfo', method='HEAD').status, 200)
