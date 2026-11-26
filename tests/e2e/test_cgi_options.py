# -*- coding: utf-8 -*-
"""The member options CGI (Mailman/Cgi/options.py), with the CSRF check
(Mailman/CSRFcheck.py) and the web authentication of SecurityManager.

Pages come from scripts/driver through mmtest.cgirun and are compared with
tests/golden/cgi/options_<scenario>.txt; mail the actions send is compared
with tests/golden/mail/cgi_options_<scenario>[_<n>].txt.

Forms are posted back the way a browser does it: the options page is
parsed with ``Response.forms()`` and its ``pairs`` (the hidden csrf_token
included) are edited and sent with the name of the pressed button.  What
the list stores afterwards is read with ``member_info`` (bin/withlist),
``members`` (bin/list_members) and ``list_config``.

Chained requests.  An options page offers the values that are stored, so
each test posts the form of the page its previous request returned.  The
form of an older page would reset what was changed since.

Passwords are always set explicitly (MEMBER_PW); the CSRF token and the
cookie values are masked by the normaliser.

Private rosters.  The tests of the membership leak fixes (LP #1961762,
#1968443, #2015416, #2017813) compare the observable answer (status, the
headers, the page text with the address replaced, and the mail sent) for a
member who does not authenticate, a non-member who is a member of another
list, and an address nobody knows; they must be equal.  The public roster
control shows what the answer looks like when nothing is hidden.
"""
from __future__ import print_function

import binascii
import time
import unittest

from mmtest.mailflow import HOST

from mmtest.admin import CGIBase, edit

MEMBER = 'member@example.com'
MEMBER_PW = 'memberpw'
OTHER = 'other@example.com'
OTHER_PW = 'otherpw'
STRANGER = 'stranger@example.com'
NEW_ADDR = 'new@example.com'



def flags(info):
    return set(f for f in info['options'].split(',') if f)



class OptionsBase(CGIBase):
    def make_list(self, name='test', private_roster=0, **attrs):
        self.create_list(name, private_roster=private_roster, **attrs)
        self.subscribe(name, MEMBER)
        self.set_member_password(name, MEMBER, MEMBER_PW)
        return name

    def path(self, address=MEMBER, listname='test'):
        return '%s/%s' % (listname, address)

    def login(self, address=MEMBER, password=MEMBER_PW, listname='test'):
        """Log in; returns (cookies, the options page)."""
        res = self.request('options', self.path(address, listname),
                           method='POST', params=[('password', password)])
        self.assertEqual(res.status, 200)
        self.main_form(res)
        self.assertTrue(res.cookies)
        return res.cookies, res

    def main_form(self, page):
        forms = [f for f in page.forms() if 'newpw' in f['fields']]
        self.assertEqual(len(forms), 1)
        return forms[0]

    def submit(self, page, button, changes=None, cookies=None,
               address=MEMBER, listname='test', encoding=None):
        """Post the form of ``page`` (edited by ``changes``) with
        ``button``; returns the response."""
        pairs = edit(self.main_form(page)['pairs'], changes or {})
        if encoding:
            pairs = [(k, v.encode(encoding)) for k, v in pairs]
        return self.request('options', self.path(address, listname),
                            method='POST', params=pairs + [(button, 'x')],
                            cookies=cookies)

    def info(self, address=MEMBER, listname='test'):
        return self.member_info(listname, address)

    def cleaned(self, res, *addresses):
        """What a visitor sees of a response, with the addresses replaced:
        (status, headers, text)."""
        def clean(text):
            for a in addresses:
                for variant in (a, a.replace('@', ' at '),
                                a.replace('@', '--at--')):
                    text = text.replace(variant, 'ADDRESS')
            return text
        return (res.status,
                [(n, clean(v)) for n, v in res.headers
                 if n.lower() != 'content-length'],
                clean(res.text))



class LoginTest(OptionsBase):
    def test_login_page(self):
        self.make_list()
        res = self.request('options', self.path())
        self.assertEqual(res.status, 200)
        self.assertIn('member options for user member@example.com', res.text)
        self.assertFalse(res.cookies)
        form = [f for f in res.forms() if 'password' in f['fields']][0]
        self.assertEqual(form['fields']['email'], MEMBER)
        self.assert_page_golden('options_login_page', res)
        # No address in the path: the page asks for it.
        res = self.request('options', 'test')
        self.assertIn('member options login page', res.text)
        form = [f for f in res.forms() if 'password' in f['fields']][0]
        self.assertEqual(form['fields']['email'], '')
        self.assert_page_golden('options_login_page_blank', res)
        # An address given as a form field gets the member's own page.
        res = self.request('options', 'test', method='POST',
                           params=[('email', MEMBER), ('login', 'Log in')])
        self.assertIn('member options for user member@example.com', res.text)
        self.assertNotIn('No address given', res.text)

    def test_login_without_address_and_illegal_address(self):
        self.make_list()
        res = self.request('options', 'test', method='POST',
                           params=[('email', ''), ('login', 'Log in')])
        self.assertEqual(res.status, 200)
        self.assertIn('No address given', res.text)
        self.assert_page_golden('options_login_no_address', res)
        # Without a button pressed, an empty address is not an error.
        res = self.request('options', 'test', method='POST',
                           params=[('email', '')])
        self.assertNotIn('No address given', res.text)
        # Display name forms and garbage are not addresses.
        for bad in ('Member <member@example.com>', 'not an address'):
            res = self.request('options', 'test', method='POST',
                               params=[('email', bad), ('login', 'Log in')])
            self.assertIn('Illegal Email Address', res.text, bad)
            self.assertNotIn('Submit My Changes', res.text)
        self.assert_page_golden('options_login_illegal_address', res)

    def test_login_wrong_password(self):
        self.make_list(private_roster=0)
        res = self.request('options', self.path(), method='POST',
                           params=[('password', 'wrong')])
        self.assertEqual(res.status, 401)
        self.assertIn('Authentication failed.', res.text)
        self.assertFalse(res.cookies)
        self.assertNotIn('Submit My Changes', res.text)
        self.assert_page_golden('options_login_wrong_password', res)
        security = self.log('security')
        self.assertIn('Authorization failed (options): user=%s: list=test: '
                      'remote=127.0.0.1' % MEMBER, security)
        # An empty password fails the same way.
        res = self.request('options', self.path(), method='POST',
                           params=[('password', '')])
        self.assertEqual(res.status, 401)
        self.assertNotIn('Submit My Changes', res.text)
        # Positive control: the right password logs in.
        cookies, page = self.login()
        self.assertEqual(len(cookies), 1)
        self.assertEqual(list(cookies)[0], 'test+user+member--at--example.com')

    def test_login_and_options_page(self):
        self.make_list()
        cookies, page = self.login()
        self.assertEqual(page.header('Content-Type'),
                         'text/html; charset=us-ascii')
        self.assertTrue(page.csrf_token())
        self.assertEqual(self.main_form(page)['action'],
                         '../../options/test/member@example.com')
        fields = self.main_form(page)['fields']
        self.assertEqual(
            dict((k, fields[k]) for k in fields if k != 'csrf_token'),
            {'new-address': '', 'confirm-address': '', 'fullname': '',
             'newpw': '', 'confpw': '', 'disablemail': '0', 'digest': '0',
             'mime': '1', 'dontreceive': '0', 'ackposts': '0', 'remind': '0',
             'conceal': '0', 'rcvtopic': '0', 'nodupes': '1'})
        self.assert_page_golden('options_page', page)
        # The cookie replaces the password afterwards.
        again = self.request('options', self.path(), cookies=cookies)
        self.assertEqual(again.status, 200)
        self.assertIn('Submit My Changes', again.text)
        # Positive control for the cookie: another user's cookie name does
        # not log in (the login page comes back).
        wrong = self.request('options', self.path(OTHER),
                             cookies=cookies)
        self.assertNotIn('Submit My Changes', wrong.text)

    def test_list_admin_password_opens_the_page(self):
        self.make_list(private_roster=0)
        res = self.request('options', self.path(), method='POST',
                           params=[('password', 'adminpw')])
        self.assertEqual(res.status, 200)
        self.assertIn('Submit My Changes', res.text)
        # ... but the administrator may not change the member's password.
        page = res
        res = self.submit(page, 'changepw', {'newpw': 'x', 'confpw': 'x'},
                          cookies=res.cookies)
        self.assertIn('The list administrator may not change the', res.text)
        self.assertNotIn('Password successfully changed', res.text)
        cookies, _ = self.login()
        self.assertTrue(cookies)

    def test_logout(self):
        self.make_list()
        cookies, page = self.login()
        res = self.submit(page, 'logout', cookies=cookies)
        self.assertEqual(res.status, 200)
        self.assertIn('member options for user member@example.com', res.text)
        self.assertNotIn('Submit My Changes', res.text)
        # The cookie is expired (Set-Cookie with an old date or Max-Age 0).
        self.assertIn('test+user+member--at--example.com=',
                      res.header('Set-Cookie'))

    def test_wrong_list_and_no_list(self):
        self.allow_errors = True
        res = self.request('options', 'nosuch/%s' % MEMBER)
        self.assertEqual(res.status, 404)
        self.assertIn('No such list', res.text)
        self.assertIn('options: No such list "nosuch"',
                      self.error_lines()[0])
        res = self.request('options', '')
        self.assertIn('Invalid options to CGI script', res.text)



class ChangeOptionsTest(OptionsBase):
    def test_change_each_option(self):
        self.make_list()
        cookies, page = self.login()
        base = self.info()
        self.assertEqual(flags(base),
                         set(['DontReceiveDuplicates', 'DisableMime']))
        self.assertEqual((base['delivery'], base['language'],
                          base['topics']), ('ENABLED', 'en', ''))
        # field, new value, flags added, flags removed, delivery after
        cases = [
            ('dontreceive', '1', ['DontReceiveOwnPosts'], [], 'ENABLED'),
            ('ackposts', '1', ['AcknowledgePosts'], [], 'ENABLED'),
            ('conceal', '1', ['ConcealSubscription'], [], 'ENABLED'),
            ('remind', '1', ['SuppressPasswordReminder'], [], 'ENABLED'),
            ('nodupes', '0', [], ['DontReceiveDuplicates'], 'ENABLED'),
            ('mime', '0', [], ['DisableMime'], 'ENABLED'),
            ('rcvtopic', '1', ['ReceiveNonmatchingTopics'], [], 'ENABLED'),
            ('disablemail', '1', [], [], 'BYUSER'),
        ]
        state = flags(base)
        first = True
        for field, value, added, removed, delivery in cases:
            res = self.submit(page, 'options-submit', {field: value},
                              cookies=cookies)
            self.assertEqual(res.status, 200, field)
            self.assertIn('You have successfully set your options.',
                          res.text, field)
            if first:
                self.assert_page_golden('options_changed', res)
                first = False
            state = (state | set(added)) - set(removed)
            info = self.info()
            self.assertEqual(flags(info), state, field)
            self.assertEqual(info['delivery'], delivery, field)
            # The page that comes back offers the new value.
            self.assertEqual(self.main_form(res)['fields'][field], value)
            page = res
        # Delivery on again, and the member is still a member.
        res = self.submit(page, 'options-submit', {'disablemail': '0'},
                          cookies=cookies)
        self.assertEqual(self.info()['delivery'], 'ENABLED')
        self.assertEqual(self.members('test'), [MEMBER])

    def test_change_digest(self):
        self.make_list()
        cookies, page = self.login()
        res = self.submit(page, 'options-submit', {'digest': '1'},
                          cookies=cookies)
        self.assertIn('You have successfully set your options.', res.text)
        self.assertNotIn('You may get one last digest.', res.text)
        self.assertEqual(self.members('test', 'digest'), [MEMBER])
        self.assertEqual(self.members('test', 'regular'), [])
        self.assertIn('Digests', self.info()['options'])
        # Back to regular delivery warns about one more digest.
        res = self.submit(res, 'options-submit', {'digest': '0'},
                          cookies=cookies)
        self.assertIn('You may get one last digest.', res.text)
        self.assert_page_golden('options_changed_digest_off', res)
        self.assertEqual(self.members('test', 'regular'), [MEMBER])
        self.assertEqual(self.members('test', 'digest'), [])

    def test_digest_not_allowed_or_forced(self):
        self.make_list(digestable=0)
        cookies, page = self.login()
        # The digest section is not on the page when digests are off.
        self.assertNotIn('Set Digest Mode', page.text)
        self.assertNotIn('digest', self.main_form(page)['fields'])
        res = self.submit(page, 'options-submit',
                          {'digest': '1', 'ackposts': '1'}, cookies=cookies)
        self.assertIn('The list administrator has disabled digest delivery',
                      self.squashed(res))
        self.assert_page_golden('options_digest_disabled', res)
        info = self.info()
        self.assertNotIn('Digests', info['options'])
        # The other options were set.
        self.assertIn('AcknowledgePosts', info['options'])
        # And the reverse: digests only.
        self.create_list('digests', nondigestable=0, private_roster=0)
        self.subscribe('digests', MEMBER, digest=True)
        self.set_member_password('digests', MEMBER, MEMBER_PW)
        cookies, page = self.login(listname='digests')
        res = self.submit(page, 'options-submit',
                          {'digest': '0', 'ackposts': '1'},
                          cookies=cookies, listname='digests')
        self.assertIn('The list administrator has disabled non-digest '
                      'delivery', self.squashed(res))
        self.assert_page_golden('options_digest_forced', res)
        self.assertIn('Digests', self.info(listname='digests')['options'])
        self.assertIn('AcknowledgePosts',
                      self.info(listname='digests')['options'])

    @unittest.expectedFailure
    def test_forced_digest_refusal_does_not_promise_a_last_digest(self):
        # See KNOWN-BUGS, entry 'Refused digest change promises one more
        # digest'.
        self.create_list('digests', nondigestable=0, private_roster=0)
        self.subscribe('digests', MEMBER, digest=True)
        self.set_member_password('digests', MEMBER, MEMBER_PW)
        cookies, page = self.login(listname='digests')
        res = self.submit(page, 'options-submit', {'digest': '0'},
                          cookies=cookies, listname='digests')
        self.assertIn('has disabled non-digest delivery', self.squashed(res))
        self.assertNotIn('You may get one last digest.', res.text)

    def test_change_language(self):
        self.make_list(available_languages=['en', 'de'])
        cookies, page = self.login()
        form = self.main_form(page)
        self.assertEqual(form['fields']['language'], 'en')
        res = self.submit(page, 'options-submit', {'language': 'de'},
                          cookies=cookies)
        self.assertEqual(res.status, 200)
        self.assertIn('iso-8859-1', res.header('Content-Type').lower())
        self.assertEqual(self.info()['language'], 'de')
        self.assertEqual(self.main_form(res)['fields']['language'], 'de')
        self.assert_page_golden('options_changed_language_de', res)
        # The member's stored language is used for later requests ...
        later = self.request('options', self.path(), cookies=cookies)
        self.assertIn('iso-8859-1', later.header('Content-Type').lower())
        # ... unless the request names another one.
        res = self.request('options', self.path(), cookies=cookies,
                           params=[('language', 'en')])
        self.assertIn('us-ascii', res.header('Content-Type').lower())
        self.assertEqual(self.info()['language'], 'de')

    def test_change_topics(self):
        # Plain strings, as the admin pages store them (text objects in a
        # topic make the table cells print as Python reprs).
        topics = [('Cars', '^subject:.*car', 'About cars', 0),
                  ('Bikes & more', '^subject:.*bike\n^subject:.*cycle',
                   'About <bikes>', 0)]
        self.make_list(topics_enabled=1, topics=topics)
        cookies, page = self.login()
        form = self.main_form(page)
        self.assertEqual(
            [v for k, v in form['pairs'] if k == 'usertopic'], [])
        self.assert_page_golden('options_topics', page)
        # Choose both; the names come back quoted.
        res = self.submit(page, 'options-submit',
                          {'usertopic': ['Cars', 'Bikes+%26+more']},
                          cookies=cookies)
        self.assertEqual(self.info()['topics'], 'Cars,Bikes & more')
        self.assertEqual(
            [v for k, v in self.main_form(res)['pairs']
             if k == 'usertopic'], ['Cars', 'Bikes+%26+more'])
        # One only.
        res = self.submit(res, 'options-submit', {'usertopic': 'Cars'},
                          cookies=cookies)
        self.assertEqual(self.info()['topics'], 'Cars')
        # None again.
        res = self.submit(res, 'options-submit', {'usertopic': None},
                          cookies=cookies)
        self.assertEqual(self.info()['topics'], '')
        # The details page of a topic escapes what the admin wrote.
        res = self.request('options', self.path(), cookies=cookies,
                           params=[('VARHELP', 'Bikes+%26+more')])
        self.assertEqual(res.status, 200)
        self.assertIn('About &lt;bikes&gt;', res.text)
        self.assertIn('^subject:.*bike|^subject:.*cycle', res.text)
        self.assertNotIn('About <bikes>', res.text)
        self.assert_page_golden('options_topic_details', res)
        res = self.request('options', self.path(), cookies=cookies,
                           params=[('VARHELP', 'Nothing')])
        self.assertIn('Requested topic is not valid: Nothing', res.text)

    def test_change_options_globally(self):
        self.make_list()
        self.make_list('second')
        self.create_list('third', private_roster=0)
        self.subscribe('third', STRANGER)
        cookies, page = self.login()
        res = self.submit(page, 'options-submit',
                          {'disablemail': '1', 'deliver-globally': '1',
                           'remind': '1', 'remind-globally': '1',
                           'nodupes': '0', 'nodupes-globally': '1',
                           'mime': '0', 'mime-globally': '1',
                           'ackposts': '1'},
                          cookies=cookies)
        self.assertIn('You have successfully set your options.', res.text)
        for name in ('test', 'second'):
            info = self.info(listname=name)
            self.assertEqual(info['delivery'], 'BYUSER', name)
            self.assertEqual(
                flags(info),
                set(['SuppressPasswordReminder']) |
                (set(['AcknowledgePosts']) if name == 'test' else set()),
                name)
        # Not the other members of the other lists.
        self.assertEqual(self.info(STRANGER, 'third')['delivery'], 'ENABLED')
        # The list admin may not change them globally; the one list changes.
        admin = self.request('options', self.path(), method='POST',
                             params=[('password', 'adminpw')])
        res = self.submit(admin, 'options-submit',
                          {'disablemail': '0', 'deliver-globally': '1'},
                          cookies=admin.cookies)
        self.assertIn('The list administrator may not change the', res.text)
        self.assertIn('options for this mailing list subscription has been',
                      res.text)
        self.assertEqual(self.info(listname='test')['delivery'], 'ENABLED')
        self.assertEqual(self.info(listname='second')['delivery'], 'BYUSER')

    def test_other_subscriptions(self):
        self.make_list()
        self.make_list('alpha')
        self.create_list('beta', private_roster=0)
        self.subscribe('beta', MEMBER, digest=True)
        self.set_member_password('beta', MEMBER, MEMBER_PW)
        self.set_delivery_status('beta', MEMBER, 'BYUSER')
        self.create_list('gamma')
        cookies, page = self.login()
        res = self.submit(page, 'othersubs', cookies=cookies)
        self.assertEqual(res.status, 200)
        self.assertIn('List subscriptions for member@example.com', res.text)
        # Listed by name; the lists the member is not on are missing.
        self.assertLess(res.text.index('>Alpha<'), res.text.index('>Beta<'))
        self.assertLess(res.text.index('>Beta<'), res.text.index('>Test<'))
        self.assertIn(', nomail, digest', res.text)
        self.assertNotIn('Gamma', res.text)
        self.assert_page_golden('options_other_subscriptions', res)
        # The list administrator may not see them.
        admin = self.request('options', self.path(), method='POST',
                             params=[('password', 'adminpw')])
        res = self.submit(admin, 'othersubs', cookies=admin.cookies)
        self.assertIn('may not view the other', res.text)
        self.assertNotIn('>Beta<', res.text)



class CSRFTest(OptionsBase):
    def test_csrf_missing_or_wrong_token_rejected(self):
        self.make_list()
        cookies, page = self.login()
        token = page.csrf_token()
        refused = 'The form lifetime has expired. (request forgery check)'

        def attempt(change, **kw):
            return self.submit(page, 'options-submit', change,
                               cookies=cookies, **kw)

        # Without the token, with an empty one and with garbage.
        for bad in (None, 'zz', 'abcd', '00' * 40):
            res = attempt({'ackposts': '1', 'csrf_token': bad})
            self.assertEqual(res.status, 200, bad)
            self.assertIn(refused, res.text, bad)
            self.assertNotIn('You have successfully set your options.',
                             res.text)
            self.assertNotIn('AcknowledgePosts', self.info()['options'], bad)
        self.assert_page_golden('options_csrf_refused', res)
        # A token with a damaged checksum.
        damaged = token[:-1] + ('0' if token[-1] != '0' else '1')
        res = attempt({'ackposts': '1', 'csrf_token': damaged})
        self.assertIn(refused, res.text)
        self.assertNotIn('AcknowledgePosts', self.info()['options'])
        # A token issued to another member of the list.
        self.subscribe('test', OTHER)
        self.set_member_password('test', OTHER, OTHER_PW)
        _, other_page = self.login(OTHER, OTHER_PW)
        res = attempt({'ackposts': '1',
                       'csrf_token': other_page.csrf_token()})
        self.assertIn(refused, res.text)
        self.assertNotIn('AcknowledgePosts', self.info()['options'])
        self.assertIn('Form for user member@example.com submitted with CSRF '
                      'token issued for other@example.com',
                      self.log('mischief'))
        # A token of the same user from another list.
        self.make_list('second')
        _, second_page = self.login(listname='second')
        res = attempt({'ackposts': '1',
                       'csrf_token': second_page.csrf_token()})
        self.assertIn(refused, res.text)
        self.assertNotIn('AcknowledgePosts', self.info()['options'])
        # Positive control: the right token is accepted.
        res = attempt({'ackposts': '1'})
        self.assertIn('You have successfully set your options.', res.text)
        self.assertIn('AcknowledgePosts', self.info()['options'])

    def test_csrf_token_checked_for_every_form(self):
        self.make_list()
        self.subscribe('test', OTHER)
        cookies, page = self.login()
        refused = 'The form lifetime has expired'
        # Every action that changes something is refused without a token
        # (the cookie alone is not enough).
        forms = [
            ('changepw', {'newpw': 'x', 'confpw': 'x'}),
            ('change-of-address', {'fullname': 'Someone'}),
            ('unsub', {'unsubconfirm': '1'}),
            ('emailpw', {}),
            ('othersubs', {}),
            ('logout', {}),
        ]
        for button, change in forms:
            change = dict(change, csrf_token=None)
            res = self.submit(page, button, change, cookies=cookies)
            self.assertIn(refused, res.text, button)
        self.assertEqual(self.members('test'), [MEMBER, OTHER])
        self.assertEqual(self.sent(), [])
        # Positive control: the same requests with the token work.
        res = self.submit(page, 'emailpw', cookies=cookies)
        self.assertIn('A reminder of your password has been emailed to you.',
                      res.text)
        self.assertEqual([m.rcpttos for m in self.sent()], [[MEMBER]])
        # The password in the request makes the check unnecessary: the
        # login page has no token to post back.
        res = self.request('options', self.path(), method='POST',
                           params=[('password', MEMBER_PW),
                                   ('ackposts', '1'),
                                   ('options-submit', 'x')])
        self.assertIn('You have successfully set your options.', res.text)

    def test_csrf_token_expired(self):
        self.make_list()
        self.env['MMTEST_FORM_LIFETIME'] = '5'
        cookies, page = self.login()
        time.sleep(6.2)
        res = self.submit(page, 'options-submit', {'ackposts': '1'},
                          cookies=cookies)
        self.assertIn('The form lifetime has expired', res.text)
        self.assertNotIn('AcknowledgePosts', self.info()['options'])
        # Positive control: a fresh page and token within the lifetime.
        res = self.request('options', self.path(), cookies=cookies)
        res = self.submit(res, 'options-submit', {'ackposts': '1'},
                          cookies=cookies)
        self.assertIn('You have successfully set your options.', res.text)
        self.assertIn('AcknowledgePosts', self.info()['options'])

    def test_csrf_token_user_match_ignores_case(self):
        # LP #1954694: the user the token was issued for is compared
        # without regard to case.  The cookie of the session is named after
        # the address as it was spelled (so a browser sends it only for that
        # spelling); the test renames it to get the other spelling past the
        # authentication and reach the CSRF check.
        self.create_list('test', private_roster=0)
        self.subscribe('test', MEMBER)
        self.set_member_password('test', MEMBER, MEMBER_PW)
        upper = 'MEMBER@example.com'
        cookies, page = self.login(upper)
        self.assertEqual(list(cookies), ['test+user+MEMBER--at--example.com'])
        value = list(cookies.values())[0]
        params = edit(self.main_form(page)['pairs'], {'ackposts': '1'}) + \
            [('options-submit', 'x')]
        # Under its own name the cookie is no good for the other spelling.
        res = self.request('options', self.path(MEMBER), method='POST',
                           params=params, cookies=cookies)
        self.assertNotIn('You have successfully set your options.', res.text)
        self.assertNotIn('AcknowledgePosts', self.info()['options'])
        renamed = {'test+user+member--at--example.com': value}
        res = self.request('options', self.path(MEMBER), method='POST',
                           params=params, cookies=renamed)
        self.assertIn('You have successfully set your options.', res.text)
        self.assertIn('AcknowledgePosts', self.info()['options'])
        # Positive control that the check is really made for this request:
        # the same without the token is refused.
        res = self.request('options', self.path(MEMBER), method='POST',
                           params=edit(params, {'csrf_token': None,
                                                'ackposts': '0'}),
                           cookies=renamed)
        self.assertIn('The form lifetime has expired', res.text)
        self.assertIn('AcknowledgePosts', self.info()['options'])

    def test_csrf_empty_token_crashes_the_script(self):
        # An empty token is not refused: marshal.loads('') raises an
        # EOFError that csrf_check does not catch (see KNOWN-BUGS, entry
        # 'Empty CSRF token crashes the options CGI').
        self.make_list()
        self.allow_errors = True
        cookies, page = self.login()
        res = self.submit(page, 'options-submit',
                          {'ackposts': '1', 'csrf_token': ''},
                          cookies=cookies)
        self.assertIn('Bug in Mailman version', res.text)
        self.assertIn('EOFError: EOF read where object expected',
                      self.log('error'))
        self.assertNotIn('AcknowledgePosts', self.info()['options'])

    @unittest.expectedFailure
    def test_csrf_empty_token_is_refused(self):
        # See KNOWN-BUGS, entry 'Empty CSRF token crashes the options
        # CGI'.
        self.make_list()
        self.allow_errors = True
        cookies, page = self.login()
        res = self.submit(page, 'options-submit',
                          {'ackposts': '1', 'csrf_token': ''},
                          cookies=cookies)
        self.assertIn('The form lifetime has expired', res.text)



class AddressChangeTest(OptionsBase):
    def confirm(self, listname, cookie, button='submit'):
        _, params = self.confirm_form(listname, cookie)
        return self.request('confirm', listname, method='POST',
                            params=params + [(button, 'x')])

    def test_change_address_and_global_change(self):
        self.make_list()
        self.make_list('second')
        self.create_list('third', private_roster=0)
        self.subscribe('third', STRANGER)
        cookies, page = self.login()
        res = self.submit(page, 'change-of-address',
                          {'new-address': NEW_ADDR,
                           'confirm-address': NEW_ADDR,
                           'changeaddr-globally': '1'}, cookies=cookies)
        self.assertEqual(res.status, 200)
        self.assertIn('A confirmation message has been sent to %s.' %
                      NEW_ADDR, res.text)
        self.assert_page_golden('options_change_address_sent', res)
        # Nothing changes before the confirmation.
        self.assertEqual(self.members('test'), [MEMBER])
        msgs = self.sent()
        self.assertEqual([m.rcpttos for m in msgs], [[NEW_ADDR]])
        cookie = self.confirm_cookie(msgs[0])
        self.assert_each_delivered_golden('cgi_options_change_address_global',
                                          msgs, 1)
        # The confirmation page names both addresses and the global change.
        page_, _ = self.confirm_form('test', cookie)
        self.assertIn(MEMBER, page_.text)
        self.assertIn(NEW_ADDR, page_.text)
        self.assert_page_golden('options_change_address_confirm_prompt',
                                page_)
        res = self.confirm('test', cookie)
        self.assertIn('Change of address request confirmed', res.text)
        self.assert_page_golden('options_change_address_confirmed', res)
        # Changed in both lists the member is on, and only there.
        self.assertEqual(self.members('test'), [NEW_ADDR])
        self.assertEqual(self.members('second'), [NEW_ADDR])
        self.assertEqual(self.members('third'), [STRANGER])
        # The password and options moved with the address.
        self.assertTrue(self.login(NEW_ADDR)[0])
        # The old address is no member now.
        res = self.request('options', self.path(MEMBER))
        self.assertIn('No such member: member@example.com.', res.text)
        # Used up.
        res = self.request('confirm', 'test', params=[('cookie', cookie)])
        self.assertIn('Invalid confirmation string', res.text)
        self.assertEqual(self.sent(), [])

    def test_change_address_this_list_only(self):
        self.make_list()
        self.make_list('second')
        cookies, page = self.login()
        res = self.submit(page, 'change-of-address',
                          {'new-address': NEW_ADDR,
                           'confirm-address': NEW_ADDR}, cookies=cookies)
        self.assertIn('A confirmation message has been sent', res.text)
        msgs = self.sent()
        cookie = self.confirm_cookie(self.only(msgs, NEW_ADDR))
        self.assert_each_delivered_golden('cgi_options_change_address', msgs,
                                          1)
        res = self.confirm('test', cookie)
        self.assertIn('Change of address request confirmed', res.text)
        self.assertEqual(self.members('test'), [NEW_ADDR])
        self.assertEqual(self.members('second'), [MEMBER])

    def test_change_address_cancel_and_email_confirmation(self):
        self.make_list()
        cookies, page = self.login()
        change = {'new-address': NEW_ADDR, 'confirm-address': NEW_ADDR}
        self.submit(page, 'change-of-address', change, cookies=cookies)
        cookie = self.confirm_cookie(self.only(self.sent(), NEW_ADDR))
        res = self.confirm('test', cookie, 'cancel')
        self.assertIn('canceled', res.text)
        self.assertEqual(self.members('test'), [MEMBER])
        # The same by mail: reply to the confirmation.
        self.submit(page, 'change-of-address', change, cookies=cookies)
        cookie = self.confirm_cookie(self.only(self.sent(), NEW_ADDR))
        raw = self.raw(u'', sender=NEW_ADDR, subject=u'confirm ' + cookie,
                       to='test-request@' + HOST)
        msgs = self.flow('test', raw, script='request')
        self.assertEqual(self.members('test'), [NEW_ADDR])
        self.assertEqual([m.rcpttos for m in msgs], [[NEW_ADDR]])
        self.assertIn(b'Confirmation succeeded', msgs[0].data)
        self.smtp.clear()

    def test_change_address_errors(self):
        self.make_list()
        self.subscribe('test', OTHER)
        cookies, page = self.login()

        def attempt(**change):
            res = self.submit(page, 'change-of-address',
                              dict((k.replace('_', '-'), v)
                                   for k, v in change.items()),
                              cookies=cookies)
            self.assertEqual(res.status, 200)
            self.assertEqual(self.members('test'), [MEMBER, OTHER])
            return res

        res = attempt(new_address=NEW_ADDR, confirm_address='x@example.com')
        self.assertIn('Addresses did not match!', res.text)
        # The member's own address: refused only when it is written exactly
        # as it was subscribed, which is not the case for an all lower case
        # one (the comparison is with the case preserved address, which is
        # then None); the "already a member" refusal comes first there.
        res = attempt(new_address=MEMBER, confirm_address=MEMBER)
        self.assertIn('The new address is already a member: ' + MEMBER,
                      res.text)
        res = attempt(new_address=OTHER, confirm_address=OTHER)
        self.assertIn('The new address is already a member: ' + OTHER,
                      res.text)
        res = attempt(new_address=NEW_ADDR, confirm_address='')
        self.assertIn('Addresses may not be blank', res.text)
        self.assert_page_golden('options_change_address_blank', res)
        res = attempt(new_address='no good', confirm_address='no good')
        self.assertIn('Bad email address provided', res.text)
        self.assertEqual(self.sent(), [])
        # A banned address.
        self.configure('test', ban_list=[u'banned@example.com'])
        res = attempt(new_address='banned@example.com',
                      confirm_address='banned@example.com')
        self.assertIn('banned@example.com is banned from this list.',
                      res.text)
        self.assertEqual(self.sent(), [])
        # Positive control: a good address is accepted.
        res = self.submit(page, 'change-of-address',
                          {'new-address': NEW_ADDR,
                           'confirm-address': NEW_ADDR}, cookies=cookies)
        self.assertIn('A confirmation message has been sent', res.text)
        self.assertEqual([m.rcpttos for m in self.sent()], [[NEW_ADDR]])

    def test_change_address_to_the_current_mixed_case_address(self):
        mixed = 'Member@example.com'
        self.create_list('test', private_roster=0)
        self.subscribe('test', mixed)
        self.set_member_password('test', mixed, MEMBER_PW)
        cookies, page = self.login(MEMBER)
        self.assertIn('<em>Member at example.com</em>', page.text)
        res = self.submit(page, 'change-of-address',
                          {'new-address': mixed, 'confirm-address': mixed},
                          cookies=cookies)
        self.assertIn('You are already using that email address', res.text)
        self.assertEqual(self.sent(), [])

    def test_change_name(self):
        self.make_list()
        cookies, page = self.login()
        res = self.submit(page, 'change-of-address',
                          {'fullname': 'Some Member'}, cookies=cookies)
        self.assertIn('Member name successfully changed.', res.text)
        self.assertEqual(self.main_form(res)['fields']['fullname'],
                         'Some Member')
        self.assertIn('member at example.com, Some Member', res.text)
        self.assert_page_golden('options_changed_name', res)
        listing = self.run_bin('list_members', '-f', 'test')
        self.assertEqual(listing.out.strip(),
                         'Some Member <member@example.com>')
        # An unchanged name changes nothing; clearing removes it.
        res = self.submit(res, 'change-of-address', cookies=cookies)
        self.assertNotIn('Member name successfully changed.', res.text)
        res = self.submit(res, 'change-of-address', {'fullname': ''},
                          cookies=cookies)
        self.assertIn('Member name successfully changed.', res.text)
        listing = self.run_bin('list_members', '-f', 'test')
        self.assertEqual(listing.out.strip(), 'member@example.com')
        self.assertEqual(self.sent(), [])



class PasswordTest(OptionsBase):
    def test_change_password(self):
        self.make_list()
        self.make_list('second')
        cookies, page = self.login()
        # Blank and different passwords are refused.
        res = self.submit(page, 'changepw', {'newpw': '', 'confpw': ''},
                          cookies=cookies)
        self.assertIn('Passwords may not be blank', res.text)
        res = self.submit(page, 'changepw', {'newpw': 'one', 'confpw': 'two'},
                          cookies=cookies)
        self.assertIn('Passwords did not match!', res.text)
        self.assertTrue(self.login(password=MEMBER_PW)[0])
        # This list only.
        res = self.submit(page, 'changepw',
                          {'newpw': 'brandnew', 'confpw': 'brandnew'},
                          cookies=cookies)
        self.assertEqual(res.status, 200)
        self.assertIn('Password successfully changed.', res.text)
        self.assert_page_golden('options_password_changed', res)
        # The answer carries a new cookie, so no new login is needed.
        self.assertEqual(list(res.cookies),
                         ['test+user+member--at--example.com'])
        self.assertTrue(self.login(password='brandnew')[0])
        refused = self.request('options', self.path(), method='POST',
                               params=[('password', MEMBER_PW)])
        self.assertNotIn('Submit My Changes', refused.text)
        # The other list kept its password.
        self.assertTrue(self.login(password=MEMBER_PW, listname='second')[0])
        # Globally.
        cookies, page = self.login(password='brandnew')
        res = self.submit(page, 'changepw',
                          {'newpw': 'everywhere', 'confpw': 'everywhere',
                           'pw-globally': '1'}, cookies=cookies)
        self.assertIn('Password successfully changed.', res.text)
        self.assertTrue(self.login(password='everywhere',
                                   listname='second')[0])
        self.assertEqual(self.sent(), [])



class ReminderTest(OptionsBase):
    def test_password_reminder_email(self):
        self.make_list(private_roster=0)
        # The Remind button of the login page.
        res = self.request('options', self.path(), method='POST',
                           params=[('login-remind', 'Remind')])
        self.assertEqual(res.status, 200)
        self.assertIn('your password has been emailed to you.', res.text)
        self.assert_page_golden('options_reminder_login', res)
        msgs = self.sent()
        self.assertEqual([m.rcpttos for m in msgs], [[MEMBER]])
        self.assertIn(MEMBER_PW.encode('ascii'), msgs[0].data)
        self.assert_each_delivered_golden('cgi_options_reminder_login',
                                          msgs, 1)
        # The button of the options page.
        cookies, page = self.login()
        res = self.submit(page, 'emailpw', cookies=cookies)
        self.assertIn('A reminder of your password has been emailed to you.',
                      res.text)
        self.assert_page_golden('options_reminder_button', res)
        msgs = self.sent()
        self.assertEqual([m.rcpttos for m in msgs], [[MEMBER]])
        self.assert_each_delivered_golden('cgi_options_reminder_button',
                                          msgs, 1)
        # On a public roster a stranger is told so, and nothing is mailed.
        res = self.request('options', self.path(STRANGER), method='POST',
                           params=[('login-remind', 'Remind')])
        self.assertIn('No such member: stranger@example.com.', res.text)
        self.assertEqual(self.sent(), [])



class UnsubscribeTest(OptionsBase):
    def test_unsubscribe_with_confirmation(self):
        self.make_list()
        self.subscribe('test', OTHER)
        # The Unsubscribe button of the login page mails a confirmation.
        res = self.request('options', self.path(), method='POST',
                           params=[('login-unsub', 'Unsubscribe')])
        self.assertEqual(res.status, 200)
        self.assertIn('If you are a list member, a confirmation email has '
                      'been sent.', res.text)
        self.assert_page_golden('options_unsubscribe_login', res)
        self.assertEqual(self.members('test'), [MEMBER, OTHER])
        msgs = self.sent()
        self.assertEqual([m.rcpttos for m in msgs], [[MEMBER]])
        cookie = self.confirm_cookie(msgs[0])
        self.assert_each_delivered_golden('cgi_options_unsubscribe_confirm',
                                          msgs, 1)
        # Asking again while the first request is pending is not refused
        # ("You already have a subscription pending confirmation" is never
        # shown here): the same answer comes back, and a second request
        # with a new cookie is mailed.
        res = self.request('options', self.path(), method='POST',
                           params=[('login-unsub', 'Unsubscribe')])
        self.assertIn('If you are a list member, a confirmation email has '
                      'been sent.', res.text)
        self.assertNotIn('already have a subscription pending', res.text)
        msgs = self.sent()
        self.assertEqual([m.rcpttos for m in msgs], [[MEMBER]])
        second = self.confirm_cookie(msgs[0])
        self.assertNotEqual(second, cookie)
        # The confirmation page, then the confirmation.
        page, params = self.confirm_form('test', cookie)
        self.assertIn('Confirm unsubscription request', page.text)
        self.assert_page_golden('options_unsubscribe_confirm_prompt', page)
        res = self.request('confirm', 'test', method='POST',
                           params=params + [('submit', 'Unsubscribe')])
        self.assertIn('Unsubscription request confirmed', res.text)
        self.assert_page_golden('options_unsubscribe_confirmed', res)
        self.assertEqual(self.members('test'), [OTHER])
        self.assert_each_delivered_golden(
            'cgi_options_unsubscribe_goodbye', self.sent(), 1)

    def test_unsubscribe_needs_approval(self):
        self.make_list(unsubscribe_policy=1)
        res = self.request('options', self.path(), method='POST',
                           params=[('login-unsub', 'Unsubscribe')])
        self.assertIn('your unsubscription request has been forwarded to the '
                      'list administrator for approval.',
                      self.squashed(res))
        self.assert_page_golden('options_unsubscribe_approval', res)
        self.assertEqual(self.members('test'), [MEMBER])
        msgs = self.sent()
        self.assertEqual([m.rcpttos for m in msgs], [['test-owner@' + HOST]])
        self.assert_each_delivered_golden('cgi_options_unsubscribe_approval',
                                          msgs, 1)

    def test_unsubscribe_from_the_options_page(self):
        self.make_list()
        cookies, page = self.login()
        # The check box must be on.
        res = self.submit(page, 'unsub', cookies=cookies)
        self.assertIn('You must confirm your unsubscription request',
                      res.text)
        self.assertEqual(self.members('test'), [MEMBER])
        res = self.submit(page, 'unsub', {'unsubconfirm': '1'},
                          cookies=cookies)
        self.assertEqual(res.status, 200)
        self.assertIn('You have been successfully unsubscribed from the '
                      'mailing list test@%s.' % HOST, self.squashed(res))
        self.assert_page_golden('options_unsubscribed', res)
        self.assertEqual(self.members('test'), [])
        self.assert_each_delivered_golden('cgi_options_unsubscribed',
                                          self.sent(), 1)
        # Positive control for the cookie: it is useless now.
        res = self.request('options', self.path(), cookies=cookies)
        self.assertNotIn('Submit My Changes', res.text)

    def test_unsubscribe_from_the_options_page_needs_approval(self):
        self.make_list(unsubscribe_policy=1)
        cookies, page = self.login()
        res = self.submit(page, 'unsub', {'unsubconfirm': '1'},
                          cookies=cookies)
        self.assertIn('Your unsubscription request has been received and',
                      res.text)
        self.assert_page_golden('options_unsubscribe_held', res)
        self.assertEqual(self.members('test'), [MEMBER])
        self.assertEqual([m.rcpttos for m in self.sent()],
                         [['test-owner@' + HOST]])



class MembershipLeakTest(OptionsBase):
    """Private roster: nothing in the answers tells a member from somebody
    else.  M is a member (no valid password or cookie in the requests), N
    a non-member who is on another list, U an address nobody knows."""

    def setUp(self):
        super(MembershipLeakTest, self).setUp()
        self.make_list(private_roster=1)
        self.make_list('other', private_roster=1)
        self.subscribe('other', OTHER)
        self.set_member_password('other', OTHER, OTHER_PW)
        self.subscribe('test', 'second@example.com')

    def ask(self, address, params=None, via_path=True, cookies=None,
            method='POST'):
        """The answer for ``address`` with the address blanked out, and
        the mail sent."""
        params = list(params or [])
        if via_path:
            res = self.request('options', self.path(address), method=method,
                               params=params, cookies=cookies)
        else:
            res = self.request('options', 'test', method=method,
                               params=params + [('email', address)],
                               cookies=cookies)
        return res, self.cleaned(res, address), self.sent()

    def answers(self, params=None, **kw):
        """The answers for M, N and U to the same request: (res, m, n, u,
        mail of M).  N and U never cause any mail."""
        _, m, m_mail = self.ask(MEMBER, params, **kw)
        res, n, n_mail = self.ask(OTHER, params, **kw)
        _, u, u_mail = self.ask(STRANGER, params, **kw)
        self.assertEqual(n_mail, [])
        self.assertEqual(u_mail, [])
        self.assertEqual(n, u)
        return res, m, n, u, m_mail

    def same(self, params=None, **kw):
        """M, N and U get the same answer and no mail."""
        res, m, n, u, m_mail = self.answers(params, **kw)
        self.assertEqual(m, n)
        self.assertEqual(m_mail, [])
        return res

    def same_page(self, params=None, **kw):
        """M, N and U get the same answer (the page, not the mail: the
        member's request may cause one); returns the mail of M."""
        res, m, n, u, m_mail = self.answers(params, **kw)
        self.assertEqual(m, n)
        return m_mail

    def test_get_and_login_do_not_tell(self):
        res = self.same(method='GET')
        self.assertEqual(res.status, 200)
        self.assert_page_golden('options_leak_get', res)
        self.same(method='GET', via_path=False)
        # A wrong password: no 401, no "Authentication failed" (LP #2015416)
        res = self.same([('password', 'wrong'), ('login', 'Log in')])
        self.assertEqual(res.status, 200)
        self.assertNotIn('Authentication failed', res.text)
        self.assertFalse(res.cookies)
        self.assert_page_golden('options_leak_wrong_password', res)
        self.same([('password', 'wrong'), ('login', 'Log in')],
                  via_path=False)
        # The password of the other list does not help on this one.
        self.same([('password', OTHER_PW)])
        # The member's failures are logged (the others are no members, so
        # they never get as far).
        log = self.log('mischief')
        self.assertIn('Login failure with private rosters: %s from '
                      '127.0.0.1' % MEMBER, log)
        self.assertNotIn(STRANGER, log)
        # Positive control: with the right password the member is in.
        cookies, page = self.login()
        self.assertIn('Submit My Changes', page.text)
        # and a public roster shows the difference.
        self.create_list('public', private_roster=0)
        self.subscribe('public', MEMBER)
        self.set_member_password('public', MEMBER, MEMBER_PW)
        res = self.request('options', self.path(STRANGER, 'public'))
        self.assertIn('No such member: stranger@example.com.', res.text)
        res = self.request('options', self.path(MEMBER, 'public'),
                           method='POST', params=[('password', 'wrong')])
        self.assertEqual(res.status, 401)
        self.assertIn('Authentication failed.', res.text)

    def check_login_page_tells(self, params, message, **kw):
        """Today: the answer names the same message for M, N and U, but
        the page of a non-member is the blank login page (title without
        the address, an empty address box) and the member's the one for
        the address.  N and U agree with each other.  Returns the member's
        mail."""
        res, m, n, u, m_mail = self.answers(params, **kw)
        self.assertIn(message, self.squashed(res))
        self.assertIn(message, u' '.join(m[2].split()))
        self.assertIn('member options login page', n[2])
        self.assertNotIn('member options for user', n[2])
        self.assertIn('member options for user ADDRESS', m[2])
        self.assertNotEqual(m, n)
        return res, m, n, m_mail

    def test_password_reminder_message_does_not_tell(self):
        message = ('If you are a list member, your password has been '
                   'emailed to you.')
        res, m, n, mail = self.check_login_page_tells(
            [('login-remind', 'Remind')], message)
        self.assertEqual(len(mail), 1)
        self.assertEqual(mail[0].rcpttos, [MEMBER])
        self.assertIn(MEMBER_PW.encode('ascii'), mail[0].data)
        self.assert_page_golden('options_leak_reminder', res)
        res, m, n, mail = self.check_login_page_tells(
            [('login-remind', 'Remind')], message, via_path=False)
        self.assertEqual(len(mail), 1)
        log = self.log('mischief')
        self.assertIn('Reminder attempt of non-member w/ private rosters: '
                      'stranger@example.com', log)
        self.assertIn('Reminder attempt of non-member w/ private rosters: '
                      'other@example.com', log)

    @unittest.expectedFailure
    def test_password_reminder_page_is_the_same_for_members(self):
        # See KNOWN-BUGS, entry 'Private roster: Remind and Unsubscribe
        # pages tell members from non-members'.
        mail = self.same_page([('login-remind', 'Remind')])
        self.assertEqual([m.rcpttos for m in mail], [[MEMBER]])

    def test_unsubscribe_message_does_not_tell(self):
        message = ('If you are a list member, a confirmation email has '
                   'been sent.')
        res, m, n, mail = self.check_login_page_tells(
            [('login-unsub', 'Unsubscribe')], message)
        self.assertEqual(len(mail), 1)
        self.assertEqual(mail[0].rcpttos, [MEMBER])
        self.assertIn(b'confirm ', mail[0].data)
        self.assert_page_golden('options_leak_unsubscribe', res)
        # Where the unsubscriptions are held for approval, the answer says
        # so for everybody.
        self.configure('test', unsubscribe_policy=1)
        self.sent()
        message = ('If you are a list member, your unsubscription request '
                   'has been forwarded to the list administrator for '
                   'approval.')
        res, m, n, mail = self.check_login_page_tells(
            [('login-unsub', 'Unsubscribe')], message)
        self.assertEqual(len(mail), 1)
        self.assertEqual(mail[0].rcpttos, ['test-owner@' + HOST])
        self.assert_page_golden('options_leak_unsubscribe_approval', res)
        self.assertEqual(self.members('test'),
                         [MEMBER, 'second@example.com'])
        log = self.log('mischief')
        self.assertIn('Unsub attempt of non-member w/ private rosters: '
                      'stranger@example.com', log)

    @unittest.expectedFailure
    def test_unsubscribe_page_is_the_same_for_members(self):
        # See KNOWN-BUGS, entry 'Private roster: Remind and Unsubscribe
        # pages tell members from non-members'.
        mail = self.same_page([('login-unsub', 'Unsubscribe')])
        self.assertEqual([m.rcpttos for m in mail], [[MEMBER]])

    def german_member(self):
        """M prefers German on this English list (set through the options
        form); returns nothing."""
        self.configure('test', available_languages=['en', 'de'])
        cookies, page = self.login()
        self.submit(page, 'options-submit', {'language': 'de'},
                    cookies=cookies)
        self.assertEqual(self.info()['language'], 'de')
        self.sent()

    def test_member_language_shows_on_pages_before_login(self):
        # options.py switches to the member's stored language before the
        # authentication, so the login page that answers a wrong password,
        # Remind or Unsubscribe is German for a member and English for a
        # non-member (KNOWN-BUGS, entry 'Private roster: the member's
        # language shows before login').
        self.german_member()
        for params in ([('password', 'wrong'), ('login', 'Log in')],
                       [('login-remind', 'Remind')],
                       [('login-unsub', 'Unsubscribe')]):
            res, m, n, u, m_mail = self.answers(params)
            self.assertEqual(n, u)
            self.assertIn('Password:', n[2])
            self.assertNotIn('Passwort:', n[2])
            self.assertIn('Passwort:', m[2], params)
            self.assertNotEqual(m, n)

    @unittest.expectedFailure
    def test_member_language_does_not_show_before_login(self):
        # See KNOWN-BUGS, entry 'Private roster: the member's language
        # shows before login'.
        self.german_member()
        self.same_page([('password', 'wrong'), ('login', 'Log in')])

    def test_csrf_check_before_login_tells_members_apart(self):
        # csrf_check runs before the authentication, so an empty token
        # crashes the script for a member but not for a non-member (bugs
        # file, entry 'Empty CSRF token crashes the options CGI').
        self.allow_errors = True
        params = [('csrf_token', ''), ('options-submit', 'x')]
        res = self.request('options', self.path(MEMBER), method='POST',
                           params=params)
        self.assertIn('Bug in Mailman version', res.text)
        for other in (OTHER, STRANGER):
            res = self.request('options', self.path(other), method='POST',
                               params=params)
            self.assertNotIn('Bug in Mailman', res.text)
            self.assertIn('member options for user', res.text)
        self.assertEqual(len([l for l in self.error_lines()
                              if 'EOFError' in l]), 1)

    @unittest.expectedFailure
    def test_csrf_empty_token_does_not_tell_members_apart(self):
        # See KNOWN-BUGS, entry 'Empty CSRF token crashes the options
        # CGI'.
        self.allow_errors = True
        params = [('csrf_token', ''), ('options-submit', 'x')]
        self.same(params)

    def test_change_requests_do_not_tell(self):
        """Forms that change something (address, options, password, name,
        unsubscribe) get the login page for a non-member, whatever token
        or cookie comes with them; the member without a valid login gets
        the very same page."""
        forms = {
            'change-of-address': [('new-address', NEW_ADDR),
                                  ('confirm-address', NEW_ADDR),
                                  ('changeaddr-globally', '1'),
                                  ('change-of-address', 'x')],
            'options-submit': [('ackposts', '1'), ('options-submit', 'x')],
            'changepw': [('newpw', 'a'), ('confpw', 'a'), ('changepw', 'x')],
            'unsub': [('unsubconfirm', '1'), ('unsub', 'x')],
            'emailpw': [('emailpw', 'x')],
            'othersubs': [('othersubs', 'x')],
            'with_bad_token': [('csrf_token', '00'), ('ackposts', '1'),
                               ('options-submit', 'x')],
        }
        for name in sorted(forms):
            res = self.same(forms[name])
            self.assertEqual(res.status, 200, name)
            self.assertNotIn('Submit My Changes', res.text, name)
            self.assertNotIn('forgery', res.text, name)
            if name == 'change-of-address':
                self.assert_page_golden('options_leak_change_address', res)
        # Neither the cookie of another member helps.
        self.set_member_password('test', 'second@example.com', 'secondpw')
        cookies, _ = self.login('second@example.com', 'secondpw')
        self.same([('ackposts', '1'), ('options-submit', 'x')],
                  cookies=cookies)
        # Nothing was changed, nobody was mailed (checked in same()).
        self.assertEqual(self.members('test'),
                         [MEMBER, 'second@example.com'])
        self.assertEqual(flags(self.info()),
                         set(['DontReceiveDuplicates', 'DisableMime']))

    def test_options_page_of_non_member_does_not_crash(self):
        # LP #1961762: a 500 for the options page of a non-member.
        res = self.request('options', self.path(STRANGER))
        self.assertEqual(res.status, 200)
        self.assertIn('member options for user stranger@example.com',
                      res.text)
        self.assertNotIn('Traceback', res.text)
        self.assertNotIn('Bug in Mailman', res.text)
        self.assertNotIn('No such member', res.text)
        # Likewise with a password, and with the address in a form field.
        res = self.request('options', self.path(STRANGER), method='POST',
                           params=[('password', 'x')])
        self.assertEqual(res.status, 200)
        self.assertNotIn('Bug in Mailman', res.text)
        res = self.request('options', 'test', method='POST',
                           params=[('email', STRANGER),
                                   ('options-submit', 'x')])
        self.assertEqual(res.status, 200)
        self.assertNotIn('Bug in Mailman', res.text)
        self.assertEqual(self.log('error'), '')



class AddressFormTest(OptionsBase):
    def test_address_case_insensitive(self):
        self.create_list('test', private_roster=0)
        self.subscribe('test', 'Member@Example.COM')
        self.set_member_password('test', 'Member@Example.COM', MEMBER_PW)
        for variant in ('member@example.com', 'MEMBER@EXAMPLE.COM',
                        'Member@Example.COM', 'MeMbEr@example.com'):
            cookies, page = self.login(variant)
            self.assertIn('Submit My Changes', page.text, variant)
            # The page says which address the member subscribed with.
            self.assertIn('You are subscribed to this list with the '
                          'case-preserved address', page.text, variant)
            self.assertIn('<em>Member at example.com</em>', page.text,
                          variant)
        self.assert_page_golden('options_case_preserved', page)
        # A mixed case domain is lowered, and the path form of an address
        # matches as well.
        res = self.request('options', 'test/member--at--example.com')
        self.assertIn('member options for user member@example.com',
                      res.text)
        # One member, whatever the case: options changed through one
        # spelling of the address are seen through the others.
        res = self.submit(page, 'options-submit', {'ackposts': '1'},
                          cookies=cookies, address='MeMbEr@example.com')
        self.assertIn('You have successfully set your options.', res.text)
        self.assertIn('AcknowledgePosts',
                      self.info('member@example.com')['options'])
        other, page = self.login('MEMBER@EXAMPLE.COM')
        self.assertEqual(self.main_form(page)['fields']['ackposts'], '1')
        self.assertEqual(self.members('test'), ['member@example.com'])
        # An unknown user in any case is still unknown.
        res = self.request('options', 'test/NOBODY@Example.COM')
        self.assertIn('No such member: NOBODY@example.com.', res.text)

    def test_plus_address(self):
        plus = 'a+tag@example.com'
        self.create_list('test', private_roster=0)
        self.subscribe('test', plus)
        self.set_member_password('test', plus, MEMBER_PW)
        cookies, page = self.login(plus)
        self.assertIn('Submit My Changes', page.text)
        self.assertIn('a+tag@example.com', page.text)
        res = self.submit(page, 'options-submit', {'conceal': '1'},
                          cookies=cookies, address=plus)
        self.assertIn('You have successfully set your options.', res.text)
        self.assertIn('ConcealSubscription', self.info(plus)['options'])
        # An address in a form field, not in the path.
        res = self.request('options', 'test', method='POST',
                           params=[('email', plus), ('password', MEMBER_PW)])
        self.assertIn('Submit My Changes', res.text)

    def test_nonascii_realname(self):
        # The name the member is subscribed with is shown in the charset of
        # the list.  Submitting a non-ASCII name makes options.py compare
        # text with the stored bytes, which Python 2 warns about on stderr
        # (the error log) and treats as "different": the name is stored
        # again, as text instead of bytes (KNOWN-BUGS, entry 'Non-ASCII
        # member name is always "changed" by the options form'); the
        # warnings are counted below.
        self.allow_errors = True
        for lang, charset, name, changed in (
                ('de', 'iso-8859-1', u'J\xfcrgen M\xfcller',
                 u'Mitgliedsname erfolgreich ge\xe4ndert.'),
                ('ja', 'euc-jp', u'\u5c71\u7530 \u592a\u90ce',
                 u'\u4f1a\u54e1\u540d\u3092\u5909\u66f4\u3057\u307e'
                 u'\u3057\u305f\u3002')):
            listname = 'list' + lang
            self.create_list(listname, language=lang, private_roster=0)
            self.subscribe(listname, MEMBER, realnames={MEMBER: name},
                           charset=charset)
            self.set_member_password(listname, MEMBER, MEMBER_PW)
            cookies, page = self.login(listname=listname)
            self.assertIn(charset, page.header('Content-Type').lower())
            self.assertEqual(self.main_form(page)['fields']['fullname'],
                             name)
            self.assertIn(u'member at example.com, ' + name, page.text)
            self.assert_page_golden('options_non_ascii_' + lang, page)
            self.assert_name(listname, name, charset)
            # The unchanged form: still reported as a change.
            res = self.submit(page, 'change-of-address', cookies=cookies,
                              listname=listname, encoding=charset)
            self.assertIn(changed, res.text)
            self.assert_name(listname, name, charset, as_text=True)
            # Change it, the form sent in the charset of the page.
            new = name + u'-' + name[:1]
            res = self.submit(res, 'change-of-address', {'fullname': new},
                              cookies=cookies, listname=listname,
                              encoding=charset)
            self.assertEqual(res.status, 200)
            self.assertEqual(self.main_form(res)['fields']['fullname'], new)
            self.assert_name(listname, new, charset, as_text=True)
        self.assert_page_golden('options_changed_name_ja', res)
        warnings = [l for l in self.error_lines() if 'UnicodeWarning' in l]
        # One per list, from the first submission: once the name is stored
        # as text it compares equal.
        self.assertEqual(len(warnings), 2)
        self.assertEqual(len(self.error_lines()), 4)

    def assert_name(self, listname, name, charset, as_text=False):
        """The stored name: bytes in the list's charset as add_members
        wrote it, or text (hex shows its UTF-8) once the options form has
        stored it."""
        info = self.info(listname=listname)
        encoding = 'utf-8' if as_text else charset
        self.assertEqual(info['name_type'], 'unicode' if as_text else 'str')
        self.assertEqual(info['name_hex'],
                         binascii.hexlify(name.encode(encoding)).decode(
                             'ascii'))

    @unittest.expectedFailure
    def test_nonascii_realname_unchanged_form_changes_nothing(self):
        # See KNOWN-BUGS, entry 'Non-ASCII member name is always
        # "changed" by the options form'.
        self.allow_errors = True
        name = u'J\xfcrgen M\xfcller'
        self.create_list('listde', language='de', private_roster=0)
        self.subscribe('listde', MEMBER, realnames={MEMBER: name},
                       charset='iso-8859-1')
        self.set_member_password('listde', MEMBER, MEMBER_PW)
        cookies, page = self.login(listname='listde')
        res = self.submit(page, 'change-of-address', cookies=cookies,
                          listname='listde', encoding='iso-8859-1')
        self.assertNotIn(u'Mitgliedsname erfolgreich ge\xe4ndert.', res.text)
        self.assertEqual(self.info(listname='listde')['name_type'], 'str')
        self.assertEqual(self.error_lines(), [])



class RequestCheckTest(OptionsBase):
    def test_head_request_refused(self):
        # scripts/driver lets HEAD through; the options CGI only takes GET
        # and POST.
        self.make_list()
        res = self.request('options', self.path(), method='HEAD')
        self.assertEqual(res.status, 405)
        self.assertIn('Invalid request method: HEAD', res.text)
        self.assert_page_golden('options_head_request', res)

    def test_post_that_is_not_form_data(self):
        self.make_list()
        res = self.request('options', self.path(), method='POST',
                           params=[('password', MEMBER_PW)],
                           extra_env={'CONTENT_TYPE': 'text/plain'})
        self.assertEqual(res.status, 400)
        self.assertIn('Invalid options to CGI script.', res.text)
        self.assertEqual(res.cookies, {})



class AdminOnOptionsPageTest(OptionsBase):
    """The list administrator's password opens a member's options page, but
    changes made with it stay on this list."""

    def admin_page(self):
        res = self.request('options', self.path(), method='POST',
                           params=[('password', 'adminpw')])
        self.assertIn('Submit My Changes', res.text)
        return res.cookies, res

    def names(self, listname):
        res = self.run_bin('list_members', '-f', listname)
        self.assert_ok(res)
        return res.out.strip()

    def test_global_name_change_refused(self):
        self.make_list()
        self.make_list('second')
        cookies, page = self.admin_page()
        res = self.submit(page, 'change-of-address',
                          {'fullname': 'Some Member',
                           'changeaddr-globally': '1'}, cookies=cookies)
        self.assertIn('The list administrator may not change the names or '
                      "addresses for this user's other subscriptions.",
                      self.squashed(res))
        self.assertIn('Member name successfully changed.', res.text)
        self.assert_page_golden('options_admin_global_change_refused', res)
        self.assertEqual(self.names('test'),
                         'Some Member <member@example.com>')
        self.assertEqual(self.names('second'), MEMBER)
        # The member may (positive control).
        cookies, page = self.login()
        res = self.submit(page, 'change-of-address',
                          {'fullname': 'Their Name',
                           'changeaddr-globally': '1'}, cookies=cookies)
        self.assertNotIn('may not change', res.text)
        self.assertEqual(self.names('second'),
                         'Their Name <member@example.com>')



class AddressChangeMoreTest(OptionsBase):
    def request_change(self, new=NEW_ADDR, globally=False, listname='test'):
        cookies, page = self.login(listname=listname)
        change = {'new-address': new, 'confirm-address': new}
        if globally:
            change['changeaddr-globally'] = '1'
        res = self.submit(page, 'change-of-address', change, cookies=cookies,
                          listname=listname)
        return res

    def cookie(self, to=NEW_ADDR):
        return self.confirm_cookie(self.only(self.sent(), to))

    def confirm(self, cookie, listname='test'):
        _, params = self.confirm_form(listname, cookie)
        return self.request('confirm', listname, method='POST',
                            params=params + [('submit', 'x')])

    def test_illegal_new_address(self):
        self.make_list()
        res = self.request_change('bad|guy@example.com')
        self.assertIn('Illegal email address provided', res.text)
        self.assertEqual(self.sent(), [])

    def test_new_address_is_a_member_with_global_change(self):
        # Refused for this list alone (test_change_address_errors); with a
        # global change Mailman warns and asks for the confirmation, which
        # then removes the old address from this list and changes it on
        # the others.
        self.make_list()
        self.make_list('second')
        self.subscribe('test', OTHER)
        res = self.request_change(OTHER, globally=True)
        self.assertIn('The new address you requested %s is already a member '
                      'of the Test mailing list, however you have also '
                      'requested a global change of address.' % OTHER,
                      self.squashed(res))
        self.assertIn('A confirmation message has been sent to %s.' % OTHER,
                      res.text)
        self.assert_page_golden('options_change_address_global_member', res)
        res = self.confirm(self.cookie(OTHER))
        self.assertIn('Change of address request confirmed', res.text)
        self.assertEqual(self.members('test'), [OTHER])
        self.assertEqual(self.members('second'), [OTHER])

    def test_member_left_before_the_prompt(self):
        self.make_list()
        self.subscribe('test', OTHER)
        self.request_change()
        cookie = self.cookie()
        self.assert_ok(self.run_bin('remove_members', 'test', MEMBER))
        res = self.request('confirm', 'test', params=[('cookie', cookie)])
        self.assertIn('The address requesting to be changed has been '
                      'subsequently unsubscribed.', self.squashed(res))
        self.assert_page_golden('options_change_address_member_gone', res)
        # The request is dropped.
        res = self.request('confirm', 'test', params=[('cookie', cookie)])
        self.assertIn('Invalid confirmation string', res.text)
        self.assertEqual(self.members('test'), [OTHER])

    def test_new_address_banned_before_the_confirmation(self):
        self.make_list()
        self.request_change()
        cookie = self.cookie()
        self.configure('test', ban_list=[NEW_ADDR])
        res = self.confirm(cookie)
        self.assertIn('%s is banned from subscribing to the' % NEW_ADDR,
                      self.squashed(res))
        self.assert_page_golden('options_change_address_banned_later', res)
        self.assertEqual(self.members('test'), [MEMBER])

    def test_new_address_subscribed_before_the_confirmation(self):
        # Subscribed as written in the request: the confirmation only
        # removes the old address.
        self.make_list()
        self.request_change()
        cookie = self.cookie()
        self.subscribe('test', NEW_ADDR)
        res = self.confirm(cookie)
        self.assertIn('Change of address request confirmed', res.text)
        self.assertEqual(self.members('test'), [NEW_ADDR])

    def case_variant_subscribed_before_confirmation(self):
        self.make_list()
        self.request_change()
        cookie = self.cookie()
        self.subscribe('test', 'New@example.com')
        return self.confirm(cookie)

    def test_new_address_subscribed_in_other_case_before_confirmation(self):
        # Subscribed with another case: the change is refused, but the old
        # address is gone all the same (see KNOWN-BUGS, entry 'A refused
        # address change removes the old address').
        res = self.case_variant_subscribed_before_confirmation()
        self.assertIn('%s is already a member of the Test list.' % NEW_ADDR,
                      self.squashed(res))
        self.assert_page_golden('options_change_address_member_later', res)
        self.assertEqual(self.members('test'), [NEW_ADDR])

    @unittest.expectedFailure
    def test_refused_address_change_keeps_the_old_address(self):
        # See KNOWN-BUGS, entry 'A refused address change removes the old
        # address'.
        self.case_variant_subscribed_before_confirmation()
        self.assertEqual(self.members('test'), [MEMBER, NEW_ADDR])



class UnsubscribeMoreTest(OptionsBase):
    def unsub(self):
        return self.request('options', self.path(), method='POST',
                            params=[('login-unsub', 'Unsubscribe')])

    def test_second_unsubscription_with_refuse_second_pending(self):
        # With REFUSE_SECOND_PENDING the second request is refused, with
        # the message about a pending *subscription*.  (MailList raises
        # MMAlreadyPending with ``email``, which there is the email
        # package, as the argument; nothing shows it.)
        self.env['MMTEST_REFUSE_SECOND_PENDING'] = '1'
        self.make_list()
        res = self.unsub()
        self.assertIn('a confirmation email has been sent', res.text)
        self.assertEqual([m.rcpttos for m in self.sent()], [[MEMBER]])
        res = self.unsub()
        self.assertIn('You already have a subscription pending '
                      'confirmation', res.text)
        self.assert_page_golden('options_unsubscribe_already_pending', res)
        self.assertEqual(self.sent(), [])
        self.assertEqual(self.members('test'), [MEMBER])



class OptionsPageNoticesTest(OptionsBase):
    def test_disabled_notices(self):
        self.make_list()
        cases = [('BYADMIN', 'it was disabled by the list administrator'),
                 ('UNKNOWN', 'it was disabled for unknown reasons')]
        for status, reason in cases:
            self.set_delivery_status('test', MEMBER, status)
            _, page = self.login()
            self.assertIn('Note: your list delivery is currently disabled; '
                          + reason, self.squashed(page))
        self.assert_page_golden('options_disabled_unknown', page)

    def test_bounce_score_notice(self):
        from mmtest.bounces import BOUNCES, rewrite, sample_bytes
        self.make_list(bounce_score_threshold=3.0)
        self.flow('test', rewrite(sample_bytes('postfix_01.txt'), BOUNCES,
                                  'xxxxx@local.ie', MEMBER),
                  script='bounces')
        self.smtp.clear()
        _, page = self.login()
        self.assertIn('Your current <em>bounce score</em> is 1.0 out of a '
                      'maximum of 3.0.', self.squashed(page))
        self.assertNotIn('currently disabled', page.text)

    def test_language_the_list_does_not_offer(self):
        # A site language that the list does not offer is not stored.
        self.make_list()
        cookies, page = self.login()
        res = self.submit(page, 'options-submit', {'language': 'de'},
                          cookies=cookies)
        self.assertEqual(res.status, 200)
        self.assertEqual(self.info()['language'], 'en')
