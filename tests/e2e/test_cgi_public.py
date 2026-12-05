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
import hashlib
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
        charsets = {'en': 'us-ascii', 'de': 'utf-8', 'ja': 'utf-8'}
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

    def test_english_list_shows_8bit_text_as_stored(self):
        # An English list stores the 8-bit text a browser posts from its
        # us-ascii pages as bytes, and 2.1.39 wrote them back into the
        # pages as they were, not as references.
        raw = b'Caf\xe9 \x97'
        self.create_list('test', description=u'Caf\xe9 \x97 d',
                         info=u'Caf\xe9 \x97 <b>i</b>')
        self.assertIn(b'<td>' + raw + b' d</td>',
                      self.request('listinfo').body)
        res = self.request('listinfo', 'test')
        self.assertIn(b'\t' + raw + b' d</FONT>', res.body)
        self.assertIn(b'<!---->' + raw + b' <b>i</b><!---->', res.body)
        # In another language's page (UTF-8) the description is text of
        # the list's charset, us-ascii, in which the bytes are not valid.
        res = self.request('listinfo', 'test', params=[('language', 'de')])
        self.assertIn(b'\tCaf\xef\xbf\xbd \xef\xbf\xbd d</FONT>', res.body)
        self.assertIn(b'<!---->' + raw + b' <b>i</b><!---->', res.body)

    def test_listinfo_language_parameter(self):
        self.create_list('test')
        res = self.request('listinfo', 'test', params=[('language', 'de')])
        self.assertEqual(res.status, 200)
        self.assertIn('utf-8', res.header('Content-Type').lower())
        self.assert_page_golden('public_listinfo_language_de', res)
        # An unknown language falls back to the list's own.
        res = self.request('listinfo', 'test', params=[('language', 'xx')])
        self.assertEqual(res.text, self.request('listinfo', 'test').text)

    def test_listinfo_mixed_case_list_name(self):
        self.create_list('test')
        res = self.request('listinfo', 'TeSt')
        self.assertEqual(res.status, 200)
        self.assertEqual(res.text, self.request('listinfo', 'test').text)



class ShowOwnersTest(CGIBase):
    """What follows "list run by" in the footer of the web pages
    (show_owners)."""

    def run_by(self, **attrs):
        """The owner text of the footer of the listinfo page, after
        setting ``attrs``.  The link is to the -owner alias always."""
        if attrs:
            self.configure('test', **attrs)
        text = self.request('listinfo', 'test').text
        line = re.search(r'<hr><address>(.*?)<br><a href="../admin/test">',
                         text, re.S).group(1)
        start = ('<a href="../listinfo/test">Test</a> list run by '
                 '<a href="mailto:test-owner@%s">' % HOST)
        self.assertEqual(line[:len(start)], start)
        self.assertEqual(line[-4:], '</a>')
        return line[len(start):-4]

    ALIAS = 'test-owner at ' + HOST

    def test_alias_by_default(self):
        self.create_list('test', owner='alice@example.org')
        self.assertEqual(self.list_config('test')['show_owners'], 0)
        self.assertEqual(self.run_by(), self.ALIAS)

    def test_local_parts(self):
        self.create_list('test', owner='alice@example.org')
        self.assertEqual(
            self.run_by(show_owners=1,
                        owner=['alice@example.org', 'bob@example.com']),
            'alice, bob')
        # Owners that share a local part are named once, in the order of
        # the owner option.
        self.assertEqual(
            self.run_by(owner=['bob@example.com', 'alice@example.org',
                               'bob@example.net']),
            'bob, alice')

    def test_addresses(self):
        self.create_list('test', owner='alice@example.org')
        self.assertEqual(
            self.run_by(show_owners=2,
                        owner=['alice@example.org', 'bob@example.com']),
            'alice at example.org, bob at example.com')

    def test_owner_text_is_escaped(self):
        self.create_list('test', owner='alice@example.org')
        self.assertEqual(
            self.run_by(show_owners=1, owner=['a&b@example.org']),
            'a&amp;b')
        self.assertEqual(self.run_by(show_owners=2),
                         'a&amp;b at example.org')

    def test_no_owners_shows_the_alias(self):
        self.create_list('test', owner='alice@example.org')
        self.assertEqual(self.run_by(show_owners=1, owner=[]),
                         self.ALIAS)
        self.assertEqual(self.run_by(show_owners=2), self.ALIAS)

    def test_new_list_gets_the_site_default(self):
        self.env['MMTEST_SETTINGS'] = repr({'DEFAULT_SHOW_OWNERS': 2})
        self.create_list('test', owner='alice@example.org')
        self.assertEqual(self.list_config('test')['show_owners'], 2)
        self.assertEqual(self.run_by(), 'alice at example.org')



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
            'utf-8'))
        self.assertIn('utf-8', res.header('Content-Type').lower())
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

    def submit_confirmation(self, cookie, **extra):
        _, params = self.confirm_form('test', cookie, **extra)
        return self.request('confirm', 'test', method='POST',
                            params=params + [('submit', 'Subscribe')])

    def test_confirm_with_invalid_digest_value(self):
        # A digests value that is not a number keeps what was asked for.
        self.create_list('test', digest_is_default=1)
        cookie = self.mail_subscribe('test', NEW)
        res = self.submit_confirmation(cookie, digests='x')
        self.assertIn('Subscription request confirmed', res.text)
        res = self.run_bin('list_members', '-d', 'test')
        self.assertEqual(res.out.split(), [NEW])

    def test_confirm_after_address_was_banned(self):
        self.create_list('test')
        cookie = self.mail_subscribe('test', NEW)
        self.configure('test', ban_list=[NEW])
        res = self.submit_confirmation(cookie)
        self.assertIn('You are currently banned from subscribing to this '
                      'list.', self.squashed(res))
        self.assert_page_golden('public_confirm_banned_later', res)
        self.assertEqual(self.members('test'), [])

    def test_confirm_after_address_was_subscribed(self):
        self.create_list('test')
        cookie = self.mail_subscribe('test', NEW)
        self.subscribe('test', NEW)
        self.smtp.clear()
        res = self.submit_confirmation(cookie)
        self.assertIn('You are already a member of this mailing list!',
                      res.text)
        self.assert_page_golden('public_confirm_already_member', res)
        self.assertEqual(self.members('test'), [NEW])

    def test_confirm_twice_with_the_same_form(self):
        # The second submission of the form finds no request.
        self.create_list('test')
        cookie = self.mail_subscribe('test', NEW)
        _, params = self.confirm_form('test', cookie)
        params += [('submit', 'Subscribe')]
        self.request('confirm', 'test', method='POST', params=params)
        self.smtp.clear()
        res = self.request('confirm', 'test', method='POST', params=params)
        self.assertIn('Invalid confirmation string', res.text)
        self.assertEqual(self.members('test'), [NEW])

    def language_not_offered(self):
        # The subscribe CGI takes any language of the site, while the list
        # offers English only.
        self.create_list('test', private_roster=0)
        res = self.request('subscribe', 'test', method='POST', params=[
            ('email', NEW), ('pw', NEW_PW), ('pw-conf', NEW_PW),
            ('language', 'de')])
        self.assertIn('utf-8', res.header('Content-Type').lower())
        return self.confirm_cookie(self.only(self.sent(), NEW))

    def test_confirm_prompt_in_a_language_the_list_does_not_offer(self):
        # Pinned: the prompt raises (see KNOWN-BUGS, entry 'Confirmation
        # prompt crashes for a language the list does not offer').
        cookie = self.language_not_offered()
        self.allow_errors = True
        res = self.request('confirm', 'test', params=[('cookie', cookie)])
        self.assertIn('hit a bug', res.text)
        self.assertIn('ValueError: substring not found', self.log('error'))
        # The request can still be confirmed by mail.
        raw = self.raw(u'', sender=NEW, subject=u'confirm ' + cookie,
                       to='test-request@' + HOST)
        self.flow('test', raw, script='request')
        self.assertEqual(self.members('test'), [NEW])

    @unittest.expectedFailure
    def test_confirm_prompt_for_a_language_the_list_does_not_offer(self):
        # See KNOWN-BUGS, entry 'Confirmation prompt crashes for a language
        # the list does not offer'.
        cookie = self.language_not_offered()
        self.allow_errors = True
        res = self.request('confirm', 'test', params=[('cookie', cookie)])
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

    def test_unsubscription_cancel(self):
        self.create_list('test')
        self.subscribe('test', MEMBER)
        raw = self.raw(u'unsubscribe', sender=MEMBER,
                       to='test-request@' + HOST, subject=u'')
        cookie = self.confirm_cookie(self.only(
            self.flow('test', raw, script='request'), MEMBER))
        self.smtp.clear()
        _, params = self.confirm_form('test', cookie)
        res = self.request('confirm', 'test', method='POST',
                           params=params + [('cancel', 'Cancel')])
        self.assertIn('You have canceled your unsubscription request.',
                      res.text)
        self.assert_page_golden('public_confirm_unsubscribe_cancelled', res)
        self.assertEqual(self.members('test'), [MEMBER])
        res = self.request('confirm', 'test', params=[('cookie', cookie)])
        self.assertIn('Invalid confirmation string', res.text)
        self.assertEqual(self.sent(), [])

    def test_held_message_prompt_after_moderator_handled_it(self):
        cookie = self.held_message()
        for held in self.held_files():
            self.assert_ok(self.run_bin('discard', '-q', held))
        res = self.request('confirm', 'test', params=[('cookie', cookie)])
        self.assertIn('The held message you were referred to has already '
                      'been handled by the list administrator.',
                      self.squashed(res))
        self.assert_page_golden('public_confirm_held_prompt_gone', res)

    def test_reenable_prompt_after_member_was_enabled(self):
        # Enabling the member drops the bounce information.  Pinned: the
        # prompt is then a page with a title and nothing else (see
        # KNOWN-BUGS, entry 'Re-enable prompt is blank once the bounce
        # information is gone').
        cookie = self.disabled_member()
        self.set_delivery_status('test', MEMBER, 'ENABLED')
        res = self.request('confirm', 'test', params=[('cookie', cookie)])
        self.assertIn('<TITLE>Re-enable mailing list membership</TITLE>',
                      res.text)
        self.assertEqual(res.forms(), [])
        self.assertNotIn('sorry', res.text)
        self.assert_page_golden('public_confirm_reenable_no_bounce_info',
                                res)
        self.assertIn(MEMBER, self.members('test'))

    @unittest.expectedFailure
    def test_reenable_prompt_without_bounce_info_says_why(self):
        # See KNOWN-BUGS, entry 'Re-enable prompt is blank once the bounce
        # information is gone'.
        cookie = self.disabled_member()
        self.set_delivery_status('test', MEMBER, 'ENABLED')
        res = self.request('confirm', 'test', params=[('cookie', cookie)])
        self.assertIn("We're sorry, but you have already been unsubscribed",
                      self.squashed(res))

    def test_reenable_prompt_shows_the_member_name(self):
        self.create_list('test')
        self.configure('test', bounce_score_threshold=1.0)
        self.subscribe('test', MEMBER, realnames={MEMBER: u'Some Member'})
        msgs = self.flow('test', rewrite(sample_bytes('postfix_01.txt'),
                                         BOUNCES, 'xxxxx@local.ie', MEMBER),
                         script='bounces')
        cookie = self.confirm_cookie(self.only(msgs, MEMBER))
        page, _ = self.confirm_form('test', cookie)
        self.assertIn('Some Member', page.text)
        self.assertNotIn('not available', page.text)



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

    def test_environment_bytes_come_back_unchanged(self):
        # Python 2 had the CGI environment as bytes and wrote them out
        # as they were, whatever the charset of the page.  Here the
        # request path holds UTF-8 bytes (c3 a9) and a Latin-1 byte (e9),
        # and the admin login page of a German list (UTF-8) puts the
        # path into its form action.  (Text with surrogate escapes is
        # what the environment of the driver gets as those bytes.)
        self.create_list('de', language='de')
        uri = u'/mailman/admin/de/caf\udcc3\udca9-\udce9'
        res = self.request('admin', 'de', extra_env={'REQUEST_URI': uri})
        self.assertIn('utf-8', res.header('Content-Type').lower())
        self.assertIn(b'ACTION="/mailman/admin/de/caf\xc3\xa9-\xe9"',
                      res.body)

    def test_driver_refuses_unknown_methods(self):
        res = self.request('listinfo', method='PUT')
        self.assertEqual(res.status, 405)
        self.assertEqual(res.header('Content-Type'), 'text/plain')
        self.assert_page_golden('public_driver_bad_method', res)
        # HEAD is allowed (positive control).
        self.assertEqual(self.request('listinfo', method='HEAD').status, 200)

    # STEALTH_MODE is set in scripts/driver itself (sites edit it there),
    # and a broken mm_cfg.py is a file of the install: the tests change
    # the installed files and put them back in a cleanup.

    def patch(self, path, old, new):
        with open(path, 'rb') as f:
            orig = f.read()
        self.addCleanup(self._put_back, path, orig)
        self.assertIn(old, orig)
        with open(path, 'wb') as f:
            f.write(orig.replace(old, new, 1))

    @staticmethod
    def _put_back(path, data):
        with open(path, 'wb') as f:
            f.write(data)

    def no_stealth(self):
        self.patch(env.script_path('driver'), b'\nSTEALTH_MODE = 1\n',
                   b'\nSTEALTH_MODE = 0\n')

    def break_mm_cfg(self):
        self.patch(os.path.join(env.PREFIX, 'Mailman', 'mm_cfg.py'),
                   b'from Defaults import *\n',
                   b'from Defaults import *\nunported = 1\nif:\n')

    def raw_request(self, script='listinfo'):
        """Run the driver as request() does; returns the Result (its
        stderr is what a web server would log)."""
        e = dict(self.env)
        e.update({'GATEWAY_INTERFACE': 'CGI/1.1', 'REQUEST_METHOD': 'GET',
                  'QUERY_STRING': '', 'PATH_INFO': '/test',
                  'SCRIPT_NAME': '/mailman/' + script,
                  'SERVER_NAME': 'localhost.localdomain',
                  'HTTP_HOST': 'localhost.localdomain',
                  'HTTP_X_PROBE': '<b>&probe</b>',
                  # bytes that are not UTF-8 (\xe9), as Python decodes them
                  'HTTP_X_BYTES': u'caf\udce9'})
        res = self.run_cmd([env.script_path('driver'), script], env=e)
        self.assertEqual(res.rc, 0, res.err)
        return res

    def assert_broken_mm_cfg_page(self, res):
        # Mailman cannot even be imported: the version is unknown, the
        # page says nothing more (whatever STEALTH_MODE says), and the
        # traceback and the environment go to stderr, as there is no
        # logger.
        self.assertTrue(res.out.startswith(
            u'Content-type: text/html\n\n<head><title>Bug in Mailman '
            u'version &lt;undetermined&gt;</title></head>'), res.out)
        self.assertIn(u'Printing of traceback and other system '
                      u'information has been\nexplicitly inhibited', res.out)
        self.assertNotIn(u'Traceback', res.out)
        self.assertIn(u'[----- Mailman Version: &lt;undetermined&gt; -----]',
                      res.err)
        self.assertIn(u'mm_cfg.py", line 4', res.err)
        self.assertIn(u'SyntaxError: invalid syntax', res.err)
        self.assertIn(u'[----- Environment Variables -----]', res.err)
        self.assertIn(u'\tHTTP_X_PROBE: <b>&probe</b>\n', res.err)
        self.assertEqual(self.log('error'), u'')

    def test_driver_with_broken_mm_cfg(self):
        self.create_list('test')
        self.break_mm_cfg()
        self.assert_broken_mm_cfg_page(self.raw_request())

    def test_driver_with_broken_mm_cfg_without_stealth(self):
        # Without STEALTH_MODE the driver imports Mailman.Utils for
        # websafe() first; when that fails, it falls back to stealth.
        self.create_list('test')
        self.no_stealth()
        self.break_mm_cfg()
        self.assert_broken_mm_cfg_page(self.raw_request())

    def test_driver_without_stealth(self):
        self.allow_errors = True
        self.no_stealth()
        res = self.raw_request('nonexistent_module')
        page = res.out
        self.assertIn(u"<h3>We're sorry, we hit a bug!</h3>", page)
        self.assertIn(u'<h4>Traceback:</h4><p><pre>\nTraceback (most '
                      u'recent call last):\n', page)
        # The traceback is escaped (double quotes, not single ones).
        self.assertIn(u'  File &quot;%s&quot;, line ' % env.script_path(
            'driver'), page)
        self.assertIn(u"AttributeError: module 'Mailman.Cgi' has no "
                      u"attribute 'nonexistent_module'\n", page)
        self.assertIn(u'<tr><td><tt>sys.executable</tt></td><td>', page)
        # The environment, escaped.
        self.assertIn(u'<tr><td><tt> HTTP_X_PROBE </tt></td><td> '
                      u'&lt;b&gt;&amp;probe&lt;/b&gt; </td></tr>', page)
        self.assertNotIn(u'<b>&probe', page)
        # Bytes that are not text are shown as escapes.
        self.assertIn(u'<tr><td><tt> HTTP_X_BYTES </tt></td><td> '
                      u'caf\\udce9 </td></tr>', page)
        # The sys.path row shows sys.exec_prefix (see KNOWN-BUGS).
        self.assertIn(u'<tr><td><tt>sys.path</tt></td><td> /', page)
        # The log has it all too, unescaped (each line labelled).
        log = self.log('error')
        self.assertIn(u'): [----- Python Information -----]', log)
        self.assertIn(u'): \tHTTP_X_PROBE: <b>&probe</b>', log)

    @unittest.expectedFailure
    def test_driver_without_stealth_shows_sys_path(self):
        # See KNOWN-BUGS: "The driver's error page shows sys.exec_prefix as
        # sys.path".
        self.allow_errors = True
        self.no_stealth()
        res = self.raw_request('nonexistent_module')
        self.assertIn(u"<tr><td><tt>sys.path</tt></td><td> ['", res.out)


# A POST whose body is not form data: cgi.FieldStorage then has no fields
# and getfirst() raises TypeError, which the CGIs answer with a 400 page.
NOT_FORM_DATA = {'CONTENT_TYPE': 'text/plain'}



class BadContentTypeTest(CGIBase):
    def test_post_that_is_not_form_data(self):
        self.create_list('test')
        cookie = self.mail_subscribe('test', NEW)
        for script, path in (('listinfo', 'test'), ('subscribe', 'test'),
                             ('confirm', 'test/' + cookie)):
            res = self.request(script, path, method='POST',
                               params=[('email', NEW)],
                               extra_env=NOT_FORM_DATA)
            self.assertEqual(res.status, 400, script)
            self.assertIn('Invalid options to CGI script.', res.text)
            self.assert_page_golden('public_bad_content_type_' + script,
                                    res)
        # Nothing happened to the pending subscription.
        self.assertEqual(self.members('test'), [])
        _, params = self.confirm_form('test', cookie)
        res = self.request('confirm', 'test', method='POST',
                           params=params + [('submit', 'Subscribe')])
        self.assertEqual(self.members('test'), [NEW])



class ListinfoMoreTest(CGIBase):
    def test_overview_without_advertised_lists(self):
        self.configure('mailman', advertised=0)
        self.create_list('hidden', advertised=0)
        res = self.request('listinfo')
        self.assertIn('There currently are no publicly-advertised',
                      self.squashed(res))
        self.assert_page_golden('public_listinfo_overview_none', res)

    def test_overview_skips_lists_of_other_virtual_hosts(self):
        # VIRTUAL_HOST_OVERVIEW is on by default: a list whose web pages
        # are on another host is not shown on this host's overview.
        self.create_list('here', description=u'Here')
        self.create_list('there', description=u'There',
                         web_page_url=u'http://lists.example.org/mailman/',
                         host_name=u'lists.example.org')
        res = self.request('listinfo')
        self.assertIn('listinfo/here', res.text)
        self.assertNotIn('listinfo/there', res.text)
        self.assertNotIn('lists.example.org', res.text)
        # The other host sees it, and not this host's lists.
        res = self.request('listinfo',
                           extra_env={'SERVER_NAME': 'lists.example.org',
                                      'HTTP_HOST': 'lists.example.org'})
        self.assertIn('lists.example.org Mailing Lists', res.text)
        self.assertIn('listinfo/there', res.text)
        self.assertNotIn('listinfo/here', res.text)

    def test_list_page_without_digest_choice(self):
        # A list that is only digested or only non-digested asks no digest
        # question: the template's question is commented out.
        for name, attrs in (('digestonly', dict(nondigestable=0)),
                            ('regularonly', dict(digestable=0))):
            self.create_list(name, **attrs)
            res = self.request('listinfo', name)
            subscribe = [f for f in res.forms()
                         if f['action'].endswith('/subscribe/' + name)][0]
            self.assertNotIn('digest', subscribe['fields'])
            self.assertIn('<!-- ', res.text)
        self.assert_page_golden('public_listinfo_no_digest_choice', res)


SECRET = 'not so secret'
CAPTCHAS = ("{'en': [('What is two times six?', '(12|twelve)')], "
            "'de': [('Was ist 3 mal 6?', '(18|achtzehn)')]}")



def form_token(listname, remote, then, captcha_idx=''):
    """The sub_form_token listinfo would make at time ``then`` for a
    client at ``remote``: the last part of the address is left out of the
    hash (LP: #1447445)."""
    if '.' in remote:
        remote = remote.rsplit('.', 1)[0]
    else:
        remote = remote.rsplit(':', 1)[0]
    then = str(int(then))
    digest = hashlib.sha1(':'.join(
        [SECRET, then, captcha_idx, listname, remote]).encode(
            'ascii')).hexdigest()
    return '%s:%s:%s' % (then, captcha_idx, digest)



class SubscribeFormTokenTest(CGIBase):
    """SUBSCRIBE_FORM_SECRET: listinfo puts a hidden token with the time
    and a hash in the form, and subscribe checks it."""

    # The time in the token (the normaliser masks its hash as <HEX40>).
    TOKEN_MASK = [(r'(?<=name="sub_form_token" value=")\d+(?=:)', '<TIME>')]

    def setUp(self):
        super(SubscribeFormTokenTest, self).setUp()
        self.env['MMTEST_SUBSCRIBE_FORM_SECRET'] = SECRET
        self.create_list('test', private_roster=0)

    def subscribe_form(self, listname='test', extra_env=None):
        res = self.request('listinfo', listname, extra_env=extra_env)
        forms = [f for f in res.forms()
                 if f['action'].endswith('/subscribe/' + listname)]
        self.assertEqual(len(forms), 1)
        return res, forms[0]['fields']

    def post(self, token=None, listname='test', extra_env=None, **extra):
        params = [('email', NEW), ('fullname', 'New Member'),
                  ('pw', NEW_PW), ('pw-conf', NEW_PW), ('digest', '0'),
                  ('email-button', 'Subscribe')]
        if token is not None:
            params.append(('sub_form_token', token))
        params += sorted(extra.items())
        return self.request('subscribe', listname, method='POST',
                            params=params, extra_env=extra_env)

    def accepted(self, res):
        return 'Confirmation from your email address is required' in \
            self.squashed(res)

    def test_token_in_form(self):
        page, fields = self.subscribe_form()
        then, idx, digest = fields['sub_form_token'].split(':')
        self.assertTrue(abs(int(then) - time.time()) < 60)
        self.assertEqual(idx, '')
        self.assertEqual(fields['sub_form_token'],
                         form_token('test', '127.0.0.1', then))
        self.assert_page_golden('public_listinfo_form_token', page,
                                mask=self.TOKEN_MASK)

    def test_form_submitted_too_soon(self):
        # SUBSCRIBE_FORM_MIN_TIME is five seconds by default.
        _, fields = self.subscribe_form()
        res = self.post(fields['sub_form_token'])
        self.assertIn('Please take a few seconds to fill out the form',
                      res.text)
        self.assert_page_golden('public_subscribe_token_too_soon', res)
        self.assertEqual(self.sent(), [])

    def test_good_token(self):
        self.env['MMTEST_SUBSCRIBE_FORM_MIN_TIME'] = '0'
        _, fields = self.subscribe_form()
        res = self.post(fields['sub_form_token'])
        self.assertTrue(self.accepted(res), res.text)
        self.assertEqual([m.rcpttos for m in self.sent()], [[NEW]])

    def test_token_errors(self):
        self.env['MMTEST_SUBSCRIBE_FORM_MIN_TIME'] = '0'
        now = time.time()
        cases = [
            ('missing', None,
             'There was no hidden token in your submission'),
            ('corrupt', 'garbage',
             'There was no hidden token in your submission'),
            ('bad_hash', form_token('test', '127.0.0.1', now)[:-1] + 'x',
             "The hidden token didn't match.  Did your IP change?"),
            ('other_list', form_token('other', '127.0.0.1', now),
             "The hidden token didn't match."),
            ('too_old', form_token('test', '127.0.0.1', now - 3601),
             'The form is too old.  Please GET it again.'),
        ]
        for scenario, token, text in cases:
            res = self.post(token)
            self.assertIn(text, res.text, scenario)
            self.assertFalse(self.accepted(res), scenario)
            self.assert_page_golden('public_subscribe_token_' + scenario,
                                    res)
        res = self.post(None)
        self.assertIn('You must GET the form before submitting it.',
                      res.text)
        self.assertEqual(self.sent(), [])

    def test_token_is_bound_to_the_network_of_the_client(self):
        self.env['MMTEST_SUBSCRIBE_FORM_MIN_TIME'] = '0'
        # IPv4: the last octet may change, the rest may not.
        _, fields = self.subscribe_form()
        token = fields['sub_form_token']
        self.assertTrue(self.accepted(self.post(
            token, extra_env={'REMOTE_ADDR': '127.0.0.200'})))
        res = self.post(token, extra_env={'REMOTE_ADDR': '127.0.1.1'})
        self.assertIn("The hidden token didn't match.", res.text)
        # IPv6: the last group may change.
        v6 = {'REMOTE_ADDR': '2001:db8::1'}
        _, fields = self.subscribe_form(extra_env=v6)
        token = fields['sub_form_token']
        self.assertEqual(token, form_token('test', '2001:db8::1',
                                           token.split(':')[0]))
        self.assertTrue(self.accepted(self.post(
            token, extra_env={'REMOTE_ADDR': '2001:db8::ffff'})))
        # The forwarded-for headers of a proxy count before REMOTE_ADDR.
        proxied = {'REMOTE_ADDR': '10.1.1.1',
                   'HTTP_X_FORWARDED_FOR': '192.0.2.10'}
        _, fields = self.subscribe_form(extra_env=proxied)
        self.assertEqual(fields['sub_form_token'],
                         form_token('test', '192.0.2.10',
                                    fields['sub_form_token'].split(':')[0]))
        res = self.post(fields['sub_form_token'],
                        extra_env={'REMOTE_ADDR': '10.1.1.1'})
        self.assertIn("The hidden token didn't match.", res.text)

    def test_captcha(self):
        self.env['MMTEST_SUBSCRIBE_FORM_MIN_TIME'] = '0'
        self.env['MMTEST_CAPTCHAS'] = CAPTCHAS
        page, fields = self.subscribe_form()
        self.assertIn('What is two times six?', page.text)
        self.assertIn('captcha_answer', fields)
        token = fields['sub_form_token']
        self.assertEqual(token.split(':')[1], 'en-0')
        self.assert_page_golden('public_listinfo_captcha', page,
                                mask=self.TOKEN_MASK)
        # The answer must match the whole regular expression.
        for wrong in ('', '13', 'twelve!', 'a12'):
            res = self.post(token, captcha_answer=wrong)
            self.assertIn('This was not the right answer to the CAPTCHA '
                          'question.', res.text, wrong)
        self.assert_page_golden('public_subscribe_captcha_wrong', res)
        # An index the configuration does not have is wrong whatever the
        # answer, even with a token that matches.
        for idx in ('en-1', 'xx-0', 'en'):
            res = self.post(form_token('test', '127.0.0.1', time.time(),
                                       idx), captcha_answer='12')
            self.assertIn('not the right answer', res.text, idx)
            self.assertNotIn("didn't match", res.text, idx)
        self.assertEqual(self.sent(), [])
        res = self.post(token, captcha_answer='twelve')
        self.assertTrue(self.accepted(res), res.text)

    def test_captcha_in_the_language_of_the_page(self):
        self.env['MMTEST_SUBSCRIBE_FORM_MIN_TIME'] = '0'
        self.env['MMTEST_CAPTCHAS'] = CAPTCHAS
        self.create_list('de', language='de', private_roster=0)
        self.create_list('fr', language='fr', private_roster=0)
        page, fields = self.subscribe_form('de')
        self.assertIn('Was ist 3 mal 6?', page.text)
        self.assertEqual(fields['sub_form_token'].split(':')[1], 'de-0')
        # A language without questions falls back to English.
        page, fields = self.subscribe_form('fr')
        self.assertIn('What is two times six?', page.text)
        self.assertEqual(fields['sub_form_token'].split(':')[1], 'en-0')
        res = self.post(fields['sub_form_token'], listname='fr',
                        captcha_answer='12')
        self.assertIn(NEW, res.text)
        self.assertEqual([m.rcpttos for m in self.sent()], [[NEW]])

    def test_captchas_without_secret_are_ignored(self):
        del self.env['MMTEST_SUBSCRIBE_FORM_SECRET']
        self.env['MMTEST_CAPTCHAS'] = CAPTCHAS
        page, fields = self.subscribe_form()
        self.assertNotIn('two times six', page.text)
        self.assertNotIn('sub_form_token', fields)
        self.assertTrue(self.accepted(self.post()))



class RecaptchaTest(CGIBase):
    """reCAPTCHA.  The verification request goes to www.recaptcha.net
    over HTTPS; the tests send it to a proxy on the discard port, where
    nothing listens, so that it fails at once without network."""

    def test_widget_on_listinfo_page(self):
        self.env['MMTEST_RECAPTCHA_SITE_KEY'] = 'site-key-123'
        self.create_list('test')
        res = self.request('listinfo', 'test')
        self.assertIn('data-sitekey="site-key-123"', res.text)
        self.assertIn('recaptcha/api.js?hl=en', res.text)
        self.assertIn('This form requires JavaScript.', res.text)
        self.assert_page_golden('public_listinfo_recaptcha', res)

    def test_verification_fails_without_server(self):
        self.env['MMTEST_RECAPTCHA_SECRET_KEY'] = 'secret-key-123'
        self.env['https_proxy'] = 'http://127.0.0.1:9'
        self.env['no_proxy'] = ''
        self.create_list('test', private_roster=0)
        res = self.request('subscribe', 'test', method='POST', params=[
            ('email', NEW), ('pw', NEW_PW), ('pw-conf', NEW_PW),
            ('g-recaptcha-response', 'abc')])
        self.assertIn('reCAPTCHA could not be validated:', res.text)
        self.assertIn('Connection refused', res.text)
        self.assert_page_golden('public_subscribe_recaptcha_unreachable',
                                res)
        self.assertEqual(self.sent(), [])
        self.assertEqual(self.members('test'), [])



class SubscribeMoreTest(CGIBase):
    def post(self, listname='test', email=NEW, **extra):
        params = [('email', email), ('fullname', 'New Member'),
                  ('pw', NEW_PW), ('pw-conf', NEW_PW)]
        for key in sorted(extra):
            params = [(k, v) for k, v in params if k != key]
            if extra[key] is not None:
                params.append((key, extra[key]))
        return self.request('subscribe', listname, method='POST',
                            params=params)

    def digest_members(self, listname):
        res = self.run_bin('list_members', '-d', listname)
        self.assert_ok(res)
        return res.out.split()

    def test_digest_choice(self):
        # subscribe_policy 0: the subscription takes effect at once.
        self.create_list('test', subscribe_policy=0, private_roster=0,
                         digest_is_default=1)
        cases = [('a@example.com', '1', True),
                 ('b@example.com', '0', False),
                 # not a number: regular delivery
                 ('c@example.com', 'x', False),
                 # not given: digest_is_default
                 ('d@example.com', None, True)]
        for email, digest, expect in cases:
            res = self.post(email=email, digest=digest)
            self.assertIn('successfully subscribed', res.text, email)
            self.assertEqual(email in self.digest_members('test'), expect,
                             email)

    def test_digest_choice_overridden_by_the_list(self):
        self.create_list('regular', subscribe_policy=0, private_roster=0,
                         digestable=0)
        self.create_list('digest', subscribe_policy=0, private_roster=0,
                         nondigestable=0)
        for listname in ('regular', 'digest'):
            for email, flag in (('a@example.com', '1'),
                                ('b@example.com', '0')):
                res = self.post(listname, email=email, digest=flag)
                self.assertIn('successfully subscribed', res.text)
        self.assertEqual(self.digest_members('regular'), [])
        self.assertEqual(sorted(self.digest_members('digest')),
                         ['a@example.com', 'b@example.com'])

    def test_generated_password(self):
        self.create_list('test', subscribe_policy=0, private_roster=0)
        res = self.post(pw='', **{'pw-conf': ''})
        self.assertIn('successfully subscribed', res.text)
        self.assertEqual(self.members('test'), [NEW])
        welcome = to_text(self.only(self.sent(), NEW).data, 'latin-1')
        mo = re.search(r'unsubscribe without confirmation\.\s+It is:\s+(\S+)',
                       welcome)
        self.assertTrue(mo, welcome)
        self.assertNotEqual(mo.group(1), NEW_PW)

    def test_second_request_while_pending(self):
        # By default a second request sends a second confirmation ...
        self.create_list('test', private_roster=0)
        self.post()
        self.post()
        self.assertEqual([m.rcpttos for m in self.sent()], [[NEW], [NEW]])

    def test_subscription_already_pending(self):
        # ... while REFUSE_SECOND_PENDING refuses it.
        self.env['MMTEST_REFUSE_SECOND_PENDING'] = '1'
        self.create_list('test', private_roster=0)
        self.post()
        res = self.post()
        self.assertIn('You already have a subscription pending '
                      'confirmation', res.text)
        self.assert_page_golden('public_subscribe_already_pending', res)
        # Only the first request was mailed.
        self.assertEqual([m.rcpttos for m in self.sent()], [[NEW]])

    def test_hostile_address(self):
        self.create_list('test', private_roster=0)
        res = self.post(email='bad|guy@example.com')
        self.assertIn('the email address you gave is insecure',
                      self.squashed(res))
        self.assert_page_golden('public_subscribe_hostile_address', res)
        self.assertEqual(self.sent(), [])

    def test_private_roster_hides_the_outcome(self):
        # With a private roster, an approval, an immediate subscription
        # and a confirmation request all give the same page.
        privacy = 'Your subscription request has been received'
        self.create_list('approve', private_roster=1, subscribe_policy=2)
        self.create_list('open', private_roster=1, subscribe_policy=0)
        approve = self.post('approve')
        self.assertIn(privacy, approve.text)
        self.assertEqual(self.members('approve'), [])
        opened = self.post('open')
        self.assertIn(privacy, opened.text)
        self.assertEqual(self.members('open'), [NEW])
        self.assert_page_golden('public_subscribe_private_open', opened)
