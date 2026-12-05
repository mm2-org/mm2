# -*- coding: utf-8 -*-
"""The list administration CGI (Mailman/Cgi/admin.py) with the GUI
categories of Mailman/Gui, the CSRF check (Mailman/CSRFcheck.py) and the
web authentication.

Pages come from scripts/driver through mmtest.cgirun and are compared with
tests/golden/cgi/admin_<scenario>.txt; mail the actions send is compared
with tests/golden/mail/cgi_admin_<scenario>[_<n>].txt.

Forms are posted back the way a browser does it: the page is parsed with
``Response.forms()`` and its ``pairs`` (the hidden csrf_token included) are
edited with ``edit`` and sent to the action of the form.  What the list
stores afterwards is read with ``list_config`` (bin/config_list),
``member_info`` (bin/withlist) and ``members`` (bin/list_members).  Every
change is checked by comparing the whole configuration before and after, so
a side effect shows up as an unexpected difference.

Order.  admin.py sorts the members it shows (case-insensitively), and the
lists of mass (un)subscription results follow the order of the input, so
those pages are recorded as they are.  The "successfully removed" list of
the sync page follows the dictionary order of the members, so a sync
removes at most one member.

Passwords are always explicit (ADMIN_PW and the ones the tests set); the
CSRF token and the cookie values are masked by the normaliser.
"""
from __future__ import print_function

import binascii
import email
import email.header
import hashlib
import io
import os
import re
import shutil
import time
import unittest

from mmtest import env
from mmtest.admin import ADMIN_PW, AdminBase
from mmtest.compat import PY2, to_bytes, to_text
from mmtest.mailflow import HOST

if PY2:
    from urllib import unquote as urllib_unquote
else:
    from urllib.parse import unquote as urllib_unquote

MEMBER = 'member@example.com'
OTHER = 'other@example.com'
THIRD = 'third@example.com'
NEW = 'new@example.com'

GUI_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))), 'Mailman', 'Gui')

# Every page the admin interface has: (category, subcategory or None).
PAGES = [
    ('general', None), ('passwords', None), ('language', None),
    ('members', 'list'), ('members', 'add'), ('members', 'remove'),
    ('members', 'change'), ('members', 'sync'),
    ('nondigest', None), ('digest', None),
    ('privacy', 'subscribing'), ('privacy', 'sender'),
    ('privacy', 'recipient'), ('privacy', 'spam'),
    ('bounce', None), ('archive', None), ('gateway', None),
    ('autoreply', None), ('contentfilter', None), ('topics', None),
]

# Left out of the round trip: the pages that are not made of GUI items.
ITEM_PAGES = [p for p in PAGES if p[0] not in ('passwords', 'members')]



def page_path(category, subcat):
    return category + ('/' + subcat if subcat else '')



def page_name(category, subcat):
    return category + ('_' + subcat if subcat else '')



def quoted(address):
    """The form of an address in the names of the member fields."""
    assert re.match(r'^[-\w.]+@[-\w.]+$', address), address
    return address.replace('@', '%40')



def gui_pages_from_source():
    """(categories, {category: [subcategories]}) as the modules of
    Mailman/Gui define them, read from their text."""
    categories = set()
    subcats = {}
    for name in sorted(os.listdir(GUI_DIR)):
        if not name.endswith('.py'):
            continue
        with io.open(os.path.join(GUI_DIR, name), encoding='utf-8') as f:
            text = f.read()
        m = re.search(r"def GetConfigCategory\(self\)[^\n]*:"
                      r"\s+return '(\w+)'", text)
        if m:
            categories.add(m.group(1))
        m = re.search(r'def GetConfigSubCategories'
                      r'\(self, category[^)]*\)[^\n]*:'
                      r'\s+if category == \'(\w+)\':(.*?)\n    def ',
                      text + '\n    def ', re.S)
        if m:
            subcats[m.group(1)] = re.findall(r"\('(\w+)',", m.group(2))
    return categories, subcats



class LoginTest(AdminBase):
    def test_admin_overview(self):
        self.create_list('alpha', description=u'The alpha list')
        self.create_list('hidden', description=u'Not advertised',
                         advertised=0)
        res = self.request('admin')
        self.assertEqual(res.status, 200)
        self.assertIn('href="../admin/alpha"', res.text)
        self.assertIn('The alpha list', res.text)
        self.assertNotIn('Not advertised', res.text)
        self.assertNotIn('admin/hidden', res.text)
        self.assert_page_golden('admin_overview', res)
        # Positive control: the unadvertised list has its admin page.
        res = self.request('admin', 'hidden')
        self.assertEqual(res.status, 200)
        self.assertIn('adminpw', res.forms()[0]['fields'])

    def test_admin_login_and_wrong_password(self):
        self.create_list('test', password=ADMIN_PW)
        self.create_list('second', password='otherpw')
        res = self.request('admin', 'test')
        self.assertEqual(res.status, 200)
        self.assertFalse(res.cookies)
        form = self.form(res)
        self.assertEqual(form['method'], 'post')
        self.assertIn('adminpw', form['fields'])
        self.assertNotIn('Authorization failed', res.text)
        self.assert_page_golden('admin_login_page', res)

        wrong = ['wrong', 'ADMINPW', ' ' + ADMIN_PW, 'otherpw']
        for password in wrong:
            res = self.request('admin', 'test', method='POST',
                               params=[('adminpw', password)])
            self.assertEqual(res.status, 401, password)
            self.assertIn('Authorization failed.', self.squashed(res),
                          password)
            self.assertFalse(res.cookies, password)
            self.assertNotIn('Configuration Categories', res.text)
        self.assert_page_golden('admin_login_wrong_password', res)
        self.assertEqual(self.log('security').count(
            'Authorization failed (admin): list=test: remote=127.0.0.1'),
            len(wrong))
        # An empty password is not an attempt ... and not a login either.
        res = self.request('admin', 'test', method='POST',
                           params=[('adminpw', '')])
        self.assertFalse(res.cookies)
        self.assertEqual(res.status, 401)
        self.assertIn('Authorization failed.', self.squashed(res))

        # Positive control: the right password logs in; the list name in
        # the path is case-insensitive.
        res = self.request('admin', 'TeSt', method='POST',
                           params=[('adminpw', ADMIN_PW)])
        self.assertEqual(res.status, 200)
        self.assertEqual(list(res.cookies), ['test+admin'])
        self.assertIn('Configuration Categories', res.text)
        self.assertIn('General Options', res.text)
        self.assert_page_golden('admin_login_ok', res)
        # The cookie is the login: no password needed afterwards.
        again = self.request('admin', 'test', cookies=res.cookies)
        self.assertIn('Configuration Categories', again.text)
        # It is for this list only.
        other = self.request('admin', 'second', cookies=res.cookies)
        self.assertNotIn('Configuration Categories', other.text)
        self.assertEqual(self.list_config('test')['description'], u'')

    def test_password_in_request_replaces_the_cookie(self):
        cookies = self.make_list()
        res = self.request('admin', 'test', method='POST',
                           params=[('adminpw', 'wrong')], cookies=cookies)
        # A wrong password in the request wins over the valid cookie: the
        # cookie is ignored when a password comes along.
        self.assertEqual(res.status, 401)
        self.assertIn('Authorization failed.', self.squashed(res))
        self.assertFalse(res.cookies)
        res = self.request('admin', 'test', cookies=cookies)
        self.assertEqual(res.status, 200)
        self.assertIn('Configuration Categories', res.text)
        # Every request authenticated by the cookie refreshes it.
        self.assertEqual(list(res.cookies), ['test+admin'])

    def test_unknown_category_shows_general(self):
        cookies = self.make_list()
        general = self.get('general', cookies)
        for path in ('nosuch', 'nosuch/sub', ''):
            res = self.request('admin', 'test/' + path if path else 'test',
                               cookies=cookies)
            self.assertEqual(res.status, 200, path)
            self.assertTrue(self.same_page(res, general), path)
        # The subcategory of the path is kept in the action of the form
        # even where the category fell back to general.
        res = self.get('nosuch/sub', cookies)
        self.assertEqual(self.target(self.form(res)), ('test/general/sub', ''))
        # An unknown subcategory shows the first one.
        res = self.get('privacy/nosuch', cookies)
        self.assertTrue(self.same_page(
            res, self.get('privacy/subscribing', cookies)))
        res = self.get('members/nosuch', cookies)
        self.assertTrue(self.same_page(res, self.get('members/list', cookies)))

    def test_logout(self):
        cookies = self.make_list()
        res = self.get('logout', cookies)
        self.assertEqual(res.status, 200)
        self.assertIn('adminpw', self.form(res)['fields'])
        self.assertNotIn('Configuration Categories', res.text)
        # The cookie is zapped: the browser is told to drop it.  The
        # authentication by the cookie refreshed it first, so the zap is
        # the second of two Set-Cookie headers (the last one wins).
        cookies_set = [v for n, v in res.headers if n.lower() == 'set-cookie']
        self.assertEqual(len(cookies_set), 2)
        self.assertTrue(cookies_set[0].startswith('test+admin=2802'),
                        cookies_set)
        self.assertTrue(cookies_set[1].startswith('test+admin=;'),
                        cookies_set)
        self.assertIn('Max-Age=0', cookies_set[1])
        self.assert_page_golden('admin_logout', res)
        # Logging out does not invalidate the cookie: it is a signed
        # value, so a copy of it keeps working until the password changes.
        self.assertIn('Configuration Categories',
                      self.get('general', cookies).text)
        # Without a login there is no logout page, but the login page.
        res = self.request('admin', 'test/logout')
        self.assertIn('adminpw', self.form(res)['fields'])
        self.assertFalse([v for n, v in res.headers
                          if n.lower() == 'set-cookie'])



class PagesTest(AdminBase):
    def discover(self, cookies):
        """Walk the links the way a user does: the categories from the
        general page, the subcategories from each category page.  Returns
        the set of (category, subcategory)."""
        found = set()
        general = self.get('general', cookies)
        paths = re.findall(r'href="\.\./\.\./admin/test/([^"?]*)"',
                           general.text)
        categories = set(p.split('/')[0] for p in paths) - set(['logout'])
        for category in sorted(categories):
            page = self.get(category, cookies)
            self.assertEqual(page.status, 200, category)
            subs = set(re.findall(
                r'href="\.\./\.\./admin/test/%s/(\w+)"' % category,
                page.text))
            if subs:
                found.update((category, s) for s in subs)
            else:
                found.add((category, None))
        return found

    def test_pages_are_what_gui_defines(self):
        cookies = self.make_list()
        found = self.discover(cookies)
        categories, subcats = gui_pages_from_source()
        expected = set()
        for category in categories:
            for sub in subcats.get(category) or [None]:
                expected.add((category, sub))
        self.assertEqual(sorted(found, key=str), sorted(expected, key=str))
        self.assertEqual(sorted(found, key=str), sorted(PAGES, key=str))
        # Seen in the source: the two categories with subcategories.
        self.assertEqual(sorted(subcats), ['members', 'privacy'])

    def test_each_category_page(self):
        cookies = self.make_list()
        self.subscribe('test', MEMBER)
        for category, subcat in PAGES:
            name = page_name(category, subcat)
            res = self.get(page_path(category, subcat), cookies)
            self.assertEqual(res.status, 200, name)
            self.assertIn('text/html', res.header('Content-Type'), name)
            self.assertNotIn('Traceback', res.text, name)
            self.assertNotIn('Bug in Mailman', res.text, name)
            form = self.form(res)
            self.assertEqual(form['method'], 'post', name)
            self.assertTrue(form['fields']['csrf_token'], name)
            self.assertIn('mailing list administration', res.text, name)
            self.assert_page_golden('admin_page_' + name, res)
        # Without a subcategory the first one is shown.
        self.assertTrue(self.same_page(
            self.get('privacy', cookies),
            self.get('privacy/subscribing', cookies)))
        self.assertTrue(self.same_page(self.get('members', cookies),
                                       self.get('members/list', cookies)))

    def test_other_links_and_emergency_banner(self):
        cookies = self.make_list(emergency=1)
        res = self.get('general', cookies)
        self.assertIn('Emergency moderation of all list traffic is enabled',
                      res.text)
        self.assertIn('?VARHELP=general/emergency', res.text)
        self.assertIn('admindb/test', res.text)
        self.assertIn('edithtml/test', res.text)
        self.assertIn('listinfo/test', res.text)
        self.assertIn('admin/test/logout', res.text)
        self.assert_page_golden('admin_general_emergency', res)

    def test_option_help(self):
        cookies = self.make_list()
        res = self.get('', cookies, params=[('VARHELP',
                                             'general/description')])
        self.assertEqual(res.status, 200)
        self.assertIn('Configuration Help', res.text)
        self.assertIn('description', res.text)
        self.assertEqual(self.form(res)['fields']['description'], u'')
        self.assert_page_golden('admin_help_description', res)
        # In a subcategory the help page names it.
        res = self.get('', cookies,
                       params=[('VARHELP',
                                'privacy/sender/member_moderation_action')])
        self.assertIn('member_moderation_action', res.text)
        self.assertIn('admin/test/privacy/sender', res.text)
        self.assert_page_golden('admin_help_privacy_sender', res)
        # Unknown names, and names of other categories, are refused.
        for varhelp in ('general/nosuch', 'nosuch/description',
                        'description', 'privacy/nosuch/x'):
            res = self.get('', cookies, params=[('VARHELP', varhelp)])
            self.assertIn('No valid variable name found.', res.text,
                          varhelp)
        self.assert_page_golden('admin_help_unknown', res)
        # The help page is a form of its own: a change posted from it
        # is applied.
        res = self.get('', cookies, params=[('VARHELP',
                                             'general/description')])
        res = self.post_form(res, {'description': u'From help'}, cookies)
        self.assertEqual(res.status, 200)
        self.assertEqual(self.list_config('test')['description'],
                         u'From help')


TOPICS_INCOMPLETE = ('Topic specifications require both a name and a '
                     'pattern. Incomplete topics will be ignored.')

# One representative field per page: (category, subcategory, changes posted,
# {option: new value} expected in the configuration, and nothing else).
CHANGES = [
    ('general', None, {'description': u'A new description'},
     {'description': u'A new description'}),
    ('language', None, {'encode_ascii_prefixes': '1'},
     {'encode_ascii_prefixes': 1}),
    ('nondigest', None, {'msg_footer': u'A new footer'},
     {'msg_footer': u'A new footer'}),
    ('digest', None, {'digest_size_threshhold': '50'},
     {'digest_size_threshhold': 50}),
    ('privacy', 'subscribing', {'subscribe_policy': '1'},
     {'subscribe_policy': 2}),
    ('privacy', 'sender', {'generic_nonmember_action': '3'},
     {'generic_nonmember_action': 3}),
    ('privacy', 'recipient', {'max_num_recipients': '33'},
     {'max_num_recipients': 33}),
    ('privacy', 'spam', {'bounce_matching_headers': u'X-Spam: yes'},
     {'bounce_matching_headers': u'X-Spam: yes'}),
    ('bounce', None, {'bounce_score_threshold': '7'},
     {'bounce_score_threshold': 7.0}),
    ('archive', None, {'archive_private': '1'}, {'archive_private': 1}),
    ('gateway', None, {'nntp_host': u'news.example.com'},
     {'nntp_host': u'news.example.com'}),
    ('autoreply', None, {'autoresponse_graceperiod': '5'},
     {'autoresponse_graceperiod': 5}),
    ('contentfilter', None, {'filter_mime_types': u'image/jpeg'},
     {'filter_mime_types': u'image/jpeg'}),
    ('topics', None, {'topic_box_01': u'Cheese',
                      'topic_rebox_01': u'^Subject:.*cheese',
                      'topic_desc_01': u'About cheese'},
     {'topics': [(u'Cheese', u'^Subject:.*cheese', u'About cheese', False)]}),
]



class ChangeSettingsTest(AdminBase):
    def test_change_one_setting_per_category(self):
        cookies = self.make_list()
        seen = set()
        for category, subcat, changes, expected in CHANGES:
            name = page_name(category, subcat)
            before = self.list_config('test')
            res = self.change(page_path(category, subcat), changes, cookies)
            self.assertEqual(res.status, 200, name)
            self.assertNotIn('Traceback', res.text, name)
            self.assertEqual(self.error_texts(res), [], name)
            diff = self.config_changes(before)
            self.assertEqual(sorted(diff), sorted(expected), name)
            for key, value in expected.items():
                self.assertEqual(diff[key][1], value, name + ' ' + key)
                self.assertNotEqual(diff[key][0], value, name + ' ' + key)
            seen.add((category, subcat))
            # The page that comes back shows what was stored.
            again = self.get(page_path(category, subcat), cookies)
            for key, value in changes.items():
                shown = self.form(again)['fields'][key]
                if key == 'bounce_score_threshold':
                    # the page says 7.0
                    shown = float(shown)
                    value = float(value)
                self.assertEqual(shown, value, name + ' ' + key)
            if category == 'general':
                self.assert_page_golden('admin_changed_general', res)
        # Every page of the interface has its change, apart from the two
        # that are not made of settings (see the members and passwords
        # tests).
        self.assertEqual(sorted(seen, key=str),
                         sorted(ITEM_PAGES, key=str))

    def test_unchanged_form_changes_nothing(self):
        # Positive control for the tests above: the form of every page,
        # posted back untouched, leaves the whole configuration as it is,
        # so the differences found there come from the posted field only.
        cookies = self.make_list()
        for category, subcat in ITEM_PAGES:
            name = page_name(category, subcat)
            before = self.list_config('test')
            page = self.get(page_path(category, subcat), cookies)
            res = self.post_form(page, None, cookies)
            self.assertEqual(res.status, 200, name)
            errors = self.error_texts(res)
            if category == 'topics':
                # The blank topic of the page is posted as a new, incomplete
                # one (see KNOWN-BUGS, entry 'Saving the untouched
                # Topics page reports an error').
                self.assertEqual(errors, [TOPICS_INCOMPLETE], name)
            else:
                self.assertEqual(errors, [], name)
            diff = self.config_changes(before)
            if (category, subcat) == ('privacy', 'spam'):
                # The default of bounce_matching_headers starts with a
                # newline, which the textarea of the page does not show
                # (as in a browser: the first newline after <textarea> is
                # dropped), so the first post of the untouched form stores
                # the text without it.
                self.assertEqual(sorted(diff), ['bounce_matching_headers'])
                old, new = diff['bounce_matching_headers']
                self.assertTrue(old.startswith('\n#'))
                self.assertEqual(new, old[1:])
            else:
                self.assertEqual(diff, {}, name)

    def test_unchanged_form_changes_nothing_with_values_set(self):
        # The same with values that are not the defaults, so that every
        # kind of widget carries something to lose.
        cookies = self.make_list(
            description=u'Described', info=u'Some info',
            subject_prefix=u'[Test] ', reply_goes_to_list=2,
            reply_to_address=u'replies@example.com',
            accept_these_nonmembers=[u'a@example.com', u'^b.*@example\\.com'],
            ban_list=[u'banned@example.com'],
            filter_mime_types=u'image/gif\napplication/x-foo',
            pass_mime_types=u'text/plain',
            msg_header=u'Header %(real_name)s\n', archive_private=1,
            digest_header=u'Digest header\n', nntp_host=u'news.example.com',
            topics=[(u'Cheese', u'^Subject:.*cheese', u'About cheese', False)],
            topics_enabled=1, bounce_score_threshold=3.0,
            header_filter_rules=[(u'^X-Spam: yes', 7, False)],
            bounce_matching_headers=u'to: friend@example.com\nfrom: x@y.org',
            autoresponse_postings_text=u'Thanks for %(listname)s\n')
        for category, subcat in ITEM_PAGES:
            name = page_name(category, subcat)
            before = self.list_config('test')
            page = self.get(page_path(category, subcat), cookies)
            res = self.post_form(page, None, cookies)
            self.assertEqual(res.status, 200, name)
            self.assertEqual(self.error_texts(res), [], name)
            self.assertEqual(self.config_changes(before), {}, name)
        # Positive control: the values are there to be lost.
        config = self.list_config('test')
        self.assertEqual(config['filter_mime_types'],
                         u'image/gif\napplication/x-foo')
        self.assertEqual(config['header_filter_rules'],
                         [(u'^X-Spam: yes', 7, False)])
        self.assertEqual(config['reply_to_address'], u'replies@example.com')

    def test_checkbox_and_multiselect_round_trip(self):
        # Several fields of one name (the checkboxes of new_member_options,
        # with the hidden "ignore" that keeps the field in the request when
        # all are off, and of available_languages) keep their values through
        # a post, and each of them can be switched off.
        cookies = self.make_list()
        page = self.get('general', cookies)
        opts = [v for k, v in self.form(page)['pairs']
                if k == 'new_member_options']
        self.assertEqual(opts, ['ignore', 'nodupes'])
        before = self.list_config('test')
        self.assertEqual(before['new_member_options'], 256)
        res = self.post_form(page, {'new_member_options': ['ignore']},
                             cookies)
        self.assertEqual(self.error_texts(res), [])
        diff = self.config_changes(before)
        self.assertEqual(diff, {'new_member_options': (256, 0)})
        # All four on: DontReceiveOwnPosts 2, AcknowledgePosts 4,
        # ConcealSubscription 16, DontReceiveDuplicates 256.
        self.change('general', {'new_member_options': [
            'ignore', 'hide', 'ack', 'notmetoo', 'nodupes']}, cookies)
        self.assertEqual(self.list_config('test')['new_member_options'],
                         2 + 4 + 16 + 256)
        # And one of them off again.
        self.change('general', {'new_member_options': [
            'ignore', 'hide', 'nodupes']}, cookies)
        self.assertEqual(self.list_config('test')['new_member_options'],
                         16 + 256)
        # Languages: available_languages is a checkbox array.
        page = self.get('language', cookies)
        langs = [v for k, v in self.form(page)['pairs']
                 if k == 'available_languages']
        self.assertIn('en', langs)
        res = self.post_form(page, {'available_languages': ['en', 'de']},
                             cookies)
        self.assertEqual(self.error_texts(res), [])
        self.assertEqual(sorted(
            self.list_config('test')['available_languages']), ['de', 'en'])



class InvalidValuesTest(AdminBase):
    def test_invalid_values_rejected(self):
        cookies = self.make_list(description=u'Before')
        before = self.list_config('test')
        cases = [
            # (page, field, value, error message of the page)
            ('general', 'owner', u'not an address',
             'Bad email address for option owner: not an address'),
            ('general', 'reply_to_address', u'bad@@example',
             'Bad email address for option reply_to_address: bad@@example'),
            ('privacy/sender', 'accept_these_nonmembers', u'^[unclosed',
             'Bad email address for option accept_these_nonmembers: '
             '^[unclosed'),
            ('privacy/subscribing', 'ban_list', u'plain-text',
             'Bad email address for option ban_list: plain-text'),
            ('general', 'max_message_size', u'many',
             'Invalid value for variable: max_message_size'),
            ('privacy/recipient', 'max_num_recipients', u'1e',
             'Invalid value for variable: max_num_recipients'),
            ('general', 'admin_member_chunksize', u'0',
             'admin_member_chunksize attribute not changed! It must be an '
             'integer > 0.'),
            ('general', 'host_name', u'not a host!',
             'host_name attribute not changed! It must be a valid domain '
             'name.'),
            ('general', 'real_name', u'Other',
             'real_name attribute not changed! It must differ from the '
             "list's name by case only."),
            ('general', 'info', u'<script>alert(1)</script>',
             'The info attribute you saved contains suspicious HTML that '
             'could potentially expose your users to cross-site scripting '
             'attacks. This change has therefore been rejected. If you '
             'still want to make these changes, you must have shell access '
             'to your Mailman server. This change can be made with '
             'bin/withlist or with bin/config_list by setting mlist.info.'),
            ('privacy/subscribing', 'subscribe_policy', u'x',
             'Invalid value for variable: subscribe_policy'),
            ('bounce', 'bounce_score_threshold', u'high',
             'Invalid value for variable: bounce_score_threshold'),
            ('nondigest', 'regular_exclude_lists', u'test@' + HOST,
             'Bad email address for option regular_exclude_lists: '
             'test@' + HOST),
        ]
        for path, field, value, message in cases:
            res = self.change(path, {field: value}, cookies)
            self.assertEqual(res.status, 200, field)
            self.assertNotIn('Traceback', res.text, field)
            self.assertEqual(self.error_texts(res), [message], field)
            self.assertEqual(self.config_changes(before), {}, field)
        self.assert_page_golden('admin_invalid_owner',
                                self.change('general',
                                            {'owner': u'not an address'},
                                            cookies))

    def test_show_owners_saved(self):
        cookies = self.make_list()
        before = self.list_config('test')
        res = self.change('general', {'show_owners': u'2'}, cookies)
        self.assertEqual(self.error_texts(res), [])
        self.assertEqual(self.config_changes(before),
                         {'show_owners': (0, 2)})
        self.assertIn('>owner at example.com</a><br>', res.text)

    def test_invalid_value_does_not_stop_the_others(self):
        # Each field of the form is handled on its own: the valid ones of
        # the same post are applied, the invalid one is reported.
        cookies = self.make_list()
        before = self.list_config('test')
        res = self.change('general', {'owner': u'broken',
                                      'description': u'Good',
                                      'max_message_size': u'-5'}, cookies)
        self.assertIn('Bad email address for option owner: broken',
                      res.text)
        diff = self.config_changes(before)
        self.assertEqual(sorted(diff), ['description'])
        self.assertEqual(diff['description'][1], u'Good')

    def test_numbers(self):
        cookies = self.make_list()
        before = self.list_config('test')
        # A negative number keeps the old value, without a word.
        res = self.change('general', {'max_message_size': u'-5'}, cookies)
        self.assertEqual(self.error_texts(res), [])
        self.assertEqual(self.config_changes(before), {})
        # A float is accepted where an integer is expected.
        res = self.change('general', {'max_message_size': u'12.5'}, cookies)
        self.assertEqual(self.error_texts(res), [])
        self.assertEqual(self.list_config('test')['max_message_size'], 12.5)
        # So is a larger one.
        self.change('general', {'max_message_size': u'100000'}, cookies)
        self.assertEqual(self.list_config('test')['max_message_size'],
                         100000)

    def test_reply_to_explicit_address_needs_an_address(self):
        cookies = self.make_list()
        res = self.change('general', {'reply_goes_to_list': '2'}, cookies)
        self.assertEqual(self.error_texts(res), [
            'You cannot add a Reply-To: to an explicit address if that '
            'address is blank. Resetting these values.'])
        config = self.list_config('test')
        self.assertEqual(config['reply_goes_to_list'], 0)
        self.assertEqual(config['reply_to_address'], u'')
        # Positive control: with an address it is accepted.
        res = self.change('general', {'reply_goes_to_list': '2',
                                      'reply_to_address': u'r@example.com'},
                          cookies)
        self.assertEqual(self.error_texts(res), [])
        config = self.list_config('test')
        self.assertEqual(config['reply_goes_to_list'], 2)
        self.assertEqual(config['reply_to_address'], u'r@example.com')

    def test_address_lists_and_regexps_accepted(self):
        cookies = self.make_list()
        res = self.change('privacy/sender', {
            'accept_these_nonmembers': u'a@example.com\r\n^.*@example\\.org'
                                       u'\r\n\r\n@other\r\n'}, cookies)
        self.assertEqual(self.error_texts(res), [])
        self.assertEqual(self.list_config('test')['accept_these_nonmembers'],
                         [u'a@example.com', u'^.*@example\\.org', u'@other'])
        # A list may not refer to itself.
        res = self.change('privacy/sender', {
            'accept_these_nonmembers': u'@test'}, cookies)
        self.assertIn('Bad email address for option accept_these_nonmembers',
                      res.text)
        self.assertEqual(self.list_config('test')['accept_these_nonmembers'],
                         [u'a@example.com', u'^.*@example\\.org', u'@other'])

    def test_substitution_variables_checked(self):
        cookies = self.make_list()
        res = self.change('nondigest', {
            'msg_footer': u'Bad %(nosuchvariable)s here'}, cookies)
        self.assertIn('The following illegal substitution variables were',
                      self.squashed(res))
        self.assertIn('nosuchvariable', res.text)
        # Warned about, but stored.
        self.assertEqual(self.list_config('test')['msg_footer'],
                         u'Bad %(nosuchvariable)s here')
        # A missing "s" after the closing parenthesis is corrected.
        res = self.change('nondigest', {'msg_footer': u'Footer %(real_name)'},
                          cookies)
        self.assertIn('appeared to', self.squashed(res))
        self.assertEqual(self.list_config('test')['msg_footer'],
                         u'Footer %(real_name)s')

    def test_gatewaying_needs_server_and_group(self):
        cookies = self.make_list()
        res = self.change('gateway', {'gateway_to_news': '1'}, cookies)
        self.assertIn('You cannot enable gatewaying unless both',
                      self.squashed(res))
        config = self.list_config('test')
        self.assertEqual(config['gateway_to_news'], 0)
        # Positive control.
        res = self.change('gateway', {'gateway_to_news': '1',
                                      'nntp_host': u'news.example.com',
                                      'linked_newsgroup': u'local.test'},
                          cookies)
        self.assertEqual(self.error_texts(res), [])
        self.assertEqual(self.list_config('test')['gateway_to_news'], 1)

    def test_content_filter_types_validated(self):
        cookies = self.make_list()
        res = self.change('contentfilter', {
            'filter_mime_types': u'image/jpeg\r\nbad\r\na/b/c\r\n/x\r\n'
                                 u'Text/HTML'}, cookies)
        # A type without a slash is let through (it matches nothing);
        # more than one slash or an empty part is refused.
        self.assertEqual(self.error_texts(res), [
            'Bad MIME type ignored: a/b/c', 'Bad MIME type ignored: /x'])
        self.assertEqual(self.list_config('test')['filter_mime_types'],
                         u'image/jpeg\nbad\ntext/html')

    def test_dmarc_action_not_below_the_site_default(self):
        cookies = self.make_list()
        before = self.list_config('test')
        self.assertEqual(before['dmarc_moderation_action'], 0)
        res = self.change('privacy/sender',
                          {'dmarc_moderation_action': '1'}, cookies)
        self.assertEqual(self.error_texts(res), [])
        self.assertEqual(self.list_config('test')['dmarc_moderation_action'],
                         1)



class SpecialWidgetsTest(AdminBase):
    def test_header_filter_rules(self):
        cookies = self.make_list()
        # Add one rule, held.
        res = self.change('privacy/spam', {
            'hdrfilter_rebox_01': u'^X-Spam: yes', 'hdrfilter_action_01': '7',
            }, cookies, extra=[('hdrfilter_add_01', 'x'),
                               ('hdrfilter_where_01', 'after')])
        self.assertEqual(self.error_texts(res), [])
        rules = lambda: self.list_config('test')['header_filter_rules']
        # ... followed by a blank rule for the next one.
        self.assertEqual(rules(), [(u'^X-Spam: yes', 7, False),
                                   (u'', 0, True)])
        # The page offers it, with its buttons and a blank rule after it.
        page = self.get('privacy/spam', cookies)
        fields = self.form(page)['fields']
        self.assertEqual(fields['hdrfilter_rebox_01'], u'^X-Spam: yes')
        self.assertEqual(fields['hdrfilter_action_01'], '7')
        self.assertEqual(fields['hdrfilter_rebox_02'], u'')
        self.assert_page_golden('admin_header_filter_rule', page)
        # Fill the blank rule: two rules; then move the first one down.
        res = self.post_form(page, {'hdrfilter_rebox_02': u'^Subject: win',
                                    'hdrfilter_action_02': '3'}, cookies)
        self.assertEqual(rules(), [(u'^X-Spam: yes', 7, False),
                                   (u'^Subject: win', 3, False)])
        page = self.get('privacy/spam', cookies)
        self.post_form(page, None, cookies,
                       extra=[('hdrfilter_down_01', 'x')])
        self.assertEqual(rules(), [(u'^Subject: win', 3, False),
                                   (u'^X-Spam: yes', 7, False)])
        # Move the second up again.
        page = self.get('privacy/spam', cookies)
        self.post_form(page, None, cookies,
                       extra=[('hdrfilter_up_02', 'x')])
        self.assertEqual(rules(), [(u'^X-Spam: yes', 7, False),
                                   (u'^Subject: win', 3, False)])
        # An illegal expression is dropped with a message.
        page = self.get('privacy/spam', cookies)
        res = self.post_form(page, {'hdrfilter_rebox_02': u'^(unclosed'},
                             cookies)
        self.assertIn("The header filter rule pattern '^(unclosed' is not a "
                      "legal regular expression. This rule will be ignored.",
                      self.squashed(res))
        self.assertEqual(rules(), [(u'^X-Spam: yes', 7, False)])
        # Delete the remaining rule.
        page = self.get('privacy/spam', cookies)
        self.post_form(page, None, cookies,
                       extra=[('hdrfilter_delete_01', 'x')])
        self.assertEqual(rules(), [])

    def test_topics(self):
        cookies = self.make_list()
        topics = lambda: self.list_config('test')['topics']
        res = self.change('topics', {
            'topic_box_01': u'Cheese', 'topic_rebox_01': u'^Subject:.*cheese',
            'topic_desc_01': u'About cheese'}, cookies,
            extra=[('topic_add_01', 'x'), ('topic_where_01', 'after')])
        self.assertEqual(self.error_texts(res), [])
        # An empty one follows.
        self.assertEqual(topics()[0],
                         (u'Cheese', u'^Subject:.*cheese', u'About cheese',
                          False))
        self.assertEqual(topics()[1][3], True)
        page = self.get('topics', cookies)
        self.assert_page_golden('admin_topics_with_topic', page)
        fields = self.form(page)['fields']
        self.assertEqual(fields['topic_box_01'], u'Cheese')
        self.assertEqual(fields['topic_box_02'], u'')
        # Fill the empty one and switch topics on.
        res = self.post_form(page, {'topic_box_02': u'Wine',
                                    'topic_rebox_02': u'^Subject:.*wine\r\n'
                                                      u'^Keywords:.*wine',
                                    'topics_enabled': '1'}, cookies)
        self.assertEqual(self.error_texts(res), [])
        self.assertEqual([t[0] for t in topics()], [u'Cheese', u'Wine'])
        self.assertEqual(self.list_config('test')['topics_enabled'], 1)
        # A bad expression and an incomplete new topic are refused.
        page = self.get('topics', cookies)
        res = self.post_form(page, {'topic_rebox_01': u'^(bad'}, cookies)
        self.assertIn("The topic pattern '^(bad' is not a legal regular "
                      "expression. It will be discarded.",
                      self.squashed(res))
        self.assertEqual([t[0] for t in topics()], [u'Wine'])
        # Delete the last one.
        page = self.get('topics', cookies)
        self.post_form(page, None, cookies,
                       extra=[('topic_delete_01', 'x')])
        self.assertEqual(topics(), [])

    @unittest.expectedFailure
    def test_topics_untouched_page_gives_no_error(self):
        # See KNOWN-BUGS, entry 'Saving the untouched Topics page
        # reports an error'.
        cookies = self.make_list()
        res = self.post_form(self.get('topics', cookies), None, cookies)
        self.assertEqual(self.error_texts(res), [])

    def test_immediate_action_toggles(self):
        cookies = self.make_list()
        # Digest volume: _new_volume acts at once and stores nothing.
        before = self.list_config('test')
        volume, number = self.list_state('test', 'volume',
                                         'next_digest_number')
        res = self.change('digest', {'_new_volume': '1'}, cookies)
        self.assertIn('The next digest will be sent as volume %d, number 1'
                      % (volume + 1), self.squashed(res))
        self.assertEqual(self.list_state('test', 'volume',
                                         'next_digest_number'),
                         (volume + 1, 1))
        self.assertEqual(self.config_changes(before), {})
        # With no digest to send there is nothing to send.
        res = self.change('digest', {'_send_digest_now': '1'}, cookies)
        self.assertIn('There was no digest to send.', self.squashed(res))
        # Mass catchup of the news gateway.
        res = self.change('gateway', {'_mass_catchup': '1'}, cookies)
        self.assertIn('Mass catchup completed', res.text)


REFUSED = 'The form lifetime has expired. (request forgery check)'



class CSRFTest(AdminBase):
    def attempt(self, page, cookies, token, **changes):
        """Post the form of ``page`` with a description change and the
        given token (None leaves it out)."""
        changes['csrf_token'] = token
        changes.setdefault('description', u'Forged')
        return self.post_form(page, changes, cookies)

    def test_csrf_missing_or_wrong_token_rejected(self):
        cookies = self.make_list()
        page = self.get('general', cookies)
        token = page.csrf_token()
        before = self.list_config('test')
        for bad in (None, 'zz', 'abcd', '00' * 40):
            res = self.attempt(page, cookies, bad)
            self.assertEqual(res.status, 200, bad)
            self.assertEqual(self.error_texts(res), [REFUSED], bad)
            self.assertEqual(self.config_changes(before), {}, bad)
        self.assert_page_golden('admin_csrf_refused', res)
        # A token with a damaged checksum.
        damaged = token[:-1] + ('0' if token[-1] != '0' else '1')
        res = self.attempt(page, cookies, damaged)
        self.assertEqual(self.error_texts(res), [REFUSED])
        self.assertEqual(self.config_changes(before), {})
        # A token issued for another list.
        other = self.make_list('second')
        other_token = self.get('general', other, 'second').csrf_token()
        res = self.attempt(page, cookies, other_token)
        self.assertEqual(self.error_texts(res), [REFUSED])
        self.assertEqual(self.config_changes(before), {})
        # Positive control: the right token is accepted.
        res = self.attempt(page, cookies, token)
        self.assertEqual(self.error_texts(res), [])
        self.assertEqual(self.list_config('test')['description'], u'Forged')

    def test_csrf_token_of_a_lower_privilege_is_refused(self):
        cookies = self.make_list(subscribe_policy=2)
        self.subscribe('test', MEMBER)
        self.set_member_password('test', MEMBER, 'memberpw')
        page = self.get('general', cookies)
        # A pending subscription gives the admindb page a form (and so a
        # token).
        raw = self.raw(u'subscribe', sender=NEW,
                       to='test-request@' + HOST, subject=u'')
        self.flow('test', raw, script='request')
        self.smtp.clear()
        # A member's token (from the options page) ...
        res = self.request('options', 'test/' + MEMBER, method='POST',
                           params=[('password', 'memberpw')])
        user_token = res.csrf_token()
        self.assertTrue(user_token)
        before = self.list_config('test')
        res = self.attempt(page, cookies, user_token)
        self.assertEqual(self.error_texts(res), [REFUSED])
        self.assertIn('admin form submitted with CSRF token issued for user',
                      self.log('mischief'))
        # ... and a moderator's (from the admindb page).
        self.change('passwords', {'newmodpw': 'modpw',
                                  'confirmmodpw': 'modpw'}, cookies)
        res = self.request('admindb', 'test', method='POST',
                           params=[('adminpw', 'modpw')])
        mod_token = res.csrf_token()
        self.assertTrue(mod_token)
        res = self.attempt(page, cookies, mod_token)
        self.assertEqual(self.error_texts(res), [REFUSED])
        self.assertIn('admin form submitted with CSRF token issued for '
                      'moderator', self.log('mischief'))
        self.assertEqual(self.config_changes(before)
                         .get('description'), None)
        # Positive control: the administrator's own token.
        res = self.attempt(page, cookies, page.csrf_token())
        self.assertEqual(self.error_texts(res), [])

    def test_csrf_token_expired(self):
        cookies = self.make_list()
        self.env['MMTEST_FORM_LIFETIME'] = '5'
        page = self.get('general', cookies)
        time.sleep(6.2)
        before = self.list_config('test')
        res = self.post_form(page, {'description': u'Late'}, cookies)
        self.assertEqual(self.error_texts(res), [REFUSED])
        self.assertEqual(self.config_changes(before), {})
        # Positive control: a fresh page within the lifetime.
        page = self.get('general', cookies)
        res = self.post_form(page, {'description': u'In time'}, cookies)
        self.assertEqual(self.error_texts(res), [])
        self.assertEqual(self.list_config('test')['description'],
                         u'In time')

    def test_cookie_alone_is_not_enough_to_change_anything(self):
        # Every kind of change is refused without a token: settings, the
        # members pages and the passwords.
        cookies = self.make_list()
        self.subscribe('test', MEMBER)
        before = self.list_config('test')
        refused = [
            ('general', {'description': u'x'}),
            ('passwords', {'newpw': 'x', 'confirmpw': 'x'}),
            ('members/add', {'subscribees': u'new@example.com'}),
            ('members/remove', {'unsubscribees': MEMBER}),
            ('members/change', {'change_from': MEMBER,
                                'change_to': NEW}),
            ('members/sync', {'memberlist': NEW}),
            ('members/list', {'allmodbit_btn': 'Set',
                              'allmodbit_val': '1'}),
        ]
        for path, changes in refused:
            changes['csrf_token'] = None
            res = self.change(path, changes, cookies)
            self.assertEqual(self.error_texts(res), [REFUSED], path)
        self.assertEqual(self.config_changes(before), {})
        self.assertEqual(self.members('test'), [MEMBER])
        self.assertEqual(self.sent(), [])
        # The administrator password is unchanged.
        self.admin_login('test', ADMIN_PW)
        # Positive control: the same with the token.
        res = self.change('members/add', {'subscribees': NEW}, cookies)
        self.assertEqual(self.members('test'), [MEMBER, NEW])

    def test_safe_parameters_need_no_token(self):
        cookies = self.make_list()
        self.subscribe('test', MEMBER)
        res = self.request('admin', 'test/members/list', method='POST',
                           params=[('findmember', 'memb'), ('letter', 'm'),
                                   ('chunk', '0'), ('legend', 'yes')],
                           cookies=cookies)
        self.assertEqual(self.error_texts(res), [])
        self.assertIn(MEMBER, res.text)
        # A GET with these is the same.
        res = self.get('members/list', cookies, params=[('findmember', 'x')])
        self.assertEqual(self.error_texts(res), [])

    def test_password_in_the_request_makes_the_token_unnecessary(self):
        # With "adminpw" in the request the page is the login: the
        # token check is skipped and the changes of the request apply.
        self.create_list('test', password=ADMIN_PW)
        res = self.request('admin', 'test/general', method='POST',
                           params=[('adminpw', ADMIN_PW),
                                   ('description', u'No token')])
        self.assertEqual(res.status, 200)
        self.assertEqual(self.error_texts(res), [])
        self.assertEqual(self.list_config('test')['description'],
                         u'No token')
        # With a wrong password nothing is changed, whatever the token.
        res = self.request('admin', 'test/general', method='POST',
                           params=[('adminpw', 'wrong'),
                                   ('description', u'Nope')])
        self.assertEqual(res.status, 401)
        self.assertEqual(self.list_config('test')['description'],
                         u'No token')

    def test_no_login_no_change(self):
        # Without a cookie a change with a valid token still gets only the
        # login page.
        cookies = self.make_list()
        page = self.get('general', cookies)
        res = self.post_form(page, {'description': u'Anonymous'}, None)
        self.assertIn('adminpw', self.form(res)['fields'])
        self.assertEqual(self.list_config('test')['description'], u'')

    def test_bad_content_type_is_refused(self):
        self.create_list('test')
        res = self.request('admin', 'test', method='POST',
                           params=[('adminpw', ADMIN_PW)],
                           extra_env={'CONTENT_TYPE': 'text/plain'})
        self.assertEqual(res.status, 400)
        self.assertIn('Invalid options to CGI script.', res.text)
        self.assert_page_golden('admin_bad_content_type', res)

    def test_csrf_empty_token_is_refused(self):
        # Python 2's csrf_check() did not catch the EOFError of
        # marshal.loads('') and the script crashed, also without a login
        # (admin.py checks the token before the authentication); an empty
        # token is refused like any bad one.
        cookies = self.make_list()
        page = self.get('general', cookies)
        res = self.attempt(page, cookies, '')
        self.assertEqual(self.error_texts(res), [REFUSED])
        self.assertEqual(self.list_config('test')['description'], u'')
        self.assertNotIn('Bug in Mailman version',
                         self.post_form(page, {'csrf_token': ''}, None).text)



class PasswordsTest(AdminBase):
    def stored(self, name):
        """The stored value of a password attribute of the list, from
        bin/dumpdb."""
        path = os.path.join(env.VAR, 'lists', 'test', 'config.pck')
        res = self.run_bin('dumpdb', path)
        self.assert_ok(res)
        found = re.findall(r"^\s*'%s': (?:'([^']*)'|(None)),?$" % name,
                           res.out, re.M)
        self.assertEqual(len(found), 1, name)
        return found[0][0] or None

    def sha(self, text):
        return hashlib.sha1(to_bytes(text)).hexdigest()

    def test_passwords_page_changes_the_admin_password(self):
        cookies = self.make_list()
        res = self.change('passwords', {'newpw': u'newadminpw',
                                        'confirmpw': u'newadminpw'}, cookies)
        self.assertEqual(res.status, 200)
        self.assertEqual(self.error_texts(res), [])
        # The page comes with a cookie for the new password ...
        self.assertEqual(list(res.cookies), ['test+admin'])
        self.assertNotEqual(res.cookies['test+admin'],
                            cookies['test+admin'])
        self.assertEqual(self.stored('password'), self.sha('newadminpw'))
        res2 = self.request('admin', 'test/general', cookies=res.cookies)
        self.assertIn('Configuration Categories', res2.text)
        # ... and the old cookie and the old password are of no use.
        res = self.request('admin', 'test/general', cookies=cookies)
        self.assertNotIn('Configuration Categories', res.text)
        self.assertIn('adminpw', self.form(res)['fields'])
        res = self.request('admin', 'test', method='POST',
                           params=[('adminpw', ADMIN_PW)])
        self.assertEqual(res.status, 401)
        self.assertFalse(res.cookies)
        # The new password logs in.
        self.admin_login('test', 'newadminpw')

    def test_passwords_must_match(self):
        cookies = self.make_list()
        before = self.stored('password')
        cases = [
            ({'newpw': u'one', 'confirmpw': u'two'},
             'Administrator passwords did not match'),
            ({'newpw': u'one', 'confirmpw': u''},
             'Administrator passwords did not match'),
            ({'newpw': u'', 'confirmpw': u'two'},
             'Administrator passwords did not match'),
            ({'newmodpw': u'one', 'confirmmodpw': u'two'},
             'Moderator passwords did not match'),
            ({'newpostpw': u'one', 'confirmpostpw': u'two'},
             'Poster passwords did not match'),
        ]
        for changes, message in cases:
            res = self.change('passwords', changes, cookies)
            self.assertEqual(self.error_texts(res), [message], changes)
        self.assertEqual(self.stored('password'), before)
        self.assertIsNone(self.stored('mod_password'))
        self.assertIsNone(self.stored('post_password'))
        self.assert_page_golden('admin_passwords_mismatch', res)
        # Positive control: the old password still works.
        self.admin_login('test', ADMIN_PW)

    def test_moderator_and_poster_passwords(self):
        cookies = self.make_list()
        self.assertIsNone(self.stored('mod_password'))
        self.assertIsNone(self.stored('post_password'))
        res = self.change('passwords', {
            'newmodpw': u'modpw', 'confirmmodpw': u'modpw',
            'newpostpw': u'postpw', 'confirmpostpw': u'postpw'}, cookies)
        self.assertEqual(self.error_texts(res), [])
        self.assertEqual(self.stored('mod_password'), self.sha('modpw'))
        self.assertEqual(self.stored('post_password'), self.sha('postpw'))
        # The administrator password and cookie did not change.
        self.assertEqual(self.stored('password'), self.sha(ADMIN_PW))
        self.assertIn('Configuration Categories',
                      self.request('admin', 'test/general',
                                   cookies=cookies).text)
        # The moderator password opens the pending requests page.
        res = self.request('admindb', 'test', method='POST',
                           params=[('adminpw', 'modpw')])
        self.assertEqual(res.status, 200)
        self.assertIn('Administrative Database', self.squashed(res))
        # Positive and negative: it does not open the admin pages.
        res = self.request('admin', 'test', method='POST',
                           params=[('adminpw', 'modpw')])
        self.assertEqual(res.status, 401)
        res = self.request('admin', 'test', method='POST',
                           params=[('adminpw', 'postpw')])
        self.assertEqual(res.status, 401)
        # Whitespace around a new password is dropped.
        self.change('passwords', {'newmodpw': u'  spaced  ',
                                  'confirmmodpw': u'spaced'}, cookies)
        self.assertEqual(self.stored('mod_password'), self.sha('spaced'))

    def test_moderator_password_limits(self):
        cookies = self.make_list()
        self.change('passwords', {'newmodpw': u'modpw',
                                  'confirmmodpw': u'modpw'}, cookies)
        # The moderator logs in to the admindb page ...
        res = self.request('admindb', 'test', method='POST',
                           params=[('adminpw', 'modpw')])
        self.assertEqual(res.status, 200)
        mod_cookies = res.cookies
        self.assertEqual(list(mod_cookies), ['test+moderator'])
        self.assertIn('Administrative Database', self.squashed(res))
        again = self.request('admindb', 'test', cookies=mod_cookies)
        self.assertIn('Administrative Database', self.squashed(again))
        # ... but neither the password nor that cookie opens the admin
        # pages, in any category.
        for path in ('test', 'test/general', 'test/passwords',
                     'test/members/add'):
            res = self.request('admin', path, cookies=mod_cookies)
            self.assertEqual(res.status, 200, path)
            self.assertNotIn('Configuration Categories', res.text, path)
            self.assertIn('adminpw', self.form(res)['fields'], path)
            res = self.request('admin', path, method='POST',
                               params=[('adminpw', 'modpw')],
                               cookies=mod_cookies)
            self.assertEqual(res.status, 401, path)
            self.assertIn('Authorization failed.', self.squashed(res), path)
        # A change posted with the moderator's cookie changes nothing.
        page = self.get('general', cookies)
        res = self.post_form(page, {'description': u'By moderator'},
                             mod_cookies)
        self.assertNotIn('Configuration Categories', res.text)
        self.assertEqual(self.list_config('test')['description'], u'')
        # Positive control: the administrator is accepted by admindb too.
        res = self.request('admindb', 'test', method='POST',
                           params=[('adminpw', ADMIN_PW)])
        self.assertEqual(res.status, 200)
        self.assertIn('Administrative Database', self.squashed(res))



def hexed(data):
    return binascii.hexlify(data).decode('ascii')


OWNER = 'owner@example.com'

# Mass subscription gives each new member a random password and the welcome
# message tells it ("It is:" and the password on its own line).  Only that
# word is masked.
PASSWORD_MASK = [(r'(It is:\n\n  )[a-z]+\n', r'\1<PASSWORD>\n')]



def mail_names(msgs):
    return sorted(m.rcpttos[0] for m in msgs)



class MembersTest(AdminBase):
    # What add_members gives a new member: plain text delivery (the
    # list's default for MIME) and the list's default new_member_options.
    BASE = set(['DisableMime', 'DontReceiveDuplicates'])

    def members_page(self, cookies, path='members/list', **kw):
        return self.get(path, cookies, **kw)

    def snapshot(self, address):
        """What the members page can change of a member, without the real
        name (an untouched save stores an empty name where there was none:
        name_type None becomes an empty unicode)."""
        info = self.member_info('test', address)
        return (set(f for f in info['options'].split(',') if f),
                info['delivery'], info['language'], info['topics'])

    def options(self, address):
        return self.snapshot(address)[0]

    def listed(self, res):
        """The addresses of the member rows of the page, in page order."""
        return [urllib_unquote(u) for u in
                re.findall(r'<INPUT name="([^"]*)_realname"', res.text)]

    def test_members_list_sorted_with_names(self):
        cookies = self.make_list()
        self.subscribe('test', 'Zed@example.com', 'bob@example.com',
                       'Alice@example.com',
                       realnames={'bob@example.com': u'Bob Builder',
                                  'Alice@example.com': u'Alice A'})
        res = self.members_page(cookies)
        self.assertIn('3 members total', res.text)
        # Sorted without regard to case.
        self.assertEqual(self.listed(res),
                         ['alice@example.com', 'bob@example.com',
                          'zed@example.com'])
        self.assertEqual(
            self.form(res)['fields']['bob%40example.com_realname'],
            u'Bob Builder')
        self.assert_page_golden('admin_members_list', res)
        # The legend of the table is shown on request.
        legend = self.get('members/list', cookies, params=[('legend', 'yes')])
        self.assertIn('Click here to hide the legend', legend.text)
        self.assertNotIn('Click here to hide the legend', res.text)
        # Without members there is just the count.
        self.create_list('empty')
        c2 = self.admin_login('empty', ADMIN_PW)
        res = self.request('admin', 'empty/members/list', cookies=c2)
        self.assertIn('0 members total', res.text)
        self.assertEqual(self.listed(res), [])

    def test_find_member(self):
        cookies = self.make_list()
        self.subscribe('test', 'alice@example.com', 'bob@example.org',
                       'carol@example.com',
                       realnames={'bob@example.org': u'Alice Cooper'})
        # By a regular expression, matched case-insensitively against the
        # address and the name.
        for query, expected in [
                ('alice', ['alice@example.com', 'bob@example.org']),
                ('ALICE', ['alice@example.com', 'bob@example.org']),
                ('example\\.org$', ['bob@example.org']),
                ('^c', ['carol@example.com']),
                ('nobody', []),
                ('', ['alice@example.com', 'bob@example.org',
                      'carol@example.com'])]:
            for method in ('GET', 'POST'):
                res = self.request('admin', 'test/members/list',
                                   method=method,
                                   params=[('findmember', query)],
                                   cookies=cookies)
                self.assertEqual(res.status, 200, query)
                self.assertEqual(self.listed(res), expected,
                                 '%s %s' % (method, query))
                self.assertEqual(self.form(res)['fields']['findmember'],
                                 query)
        res = self.request('admin', 'test/members/list',
                           params=[('findmember', 'alice')], cookies=cookies)
        self.assert_page_golden('admin_members_find', res)
        # A bad expression is reported and everybody is shown.
        res = self.request('admin', 'test/members/list',
                           params=[('findmember', '(')], cookies=cookies)
        # The message shows the repr of a unicode string (see the bugs
        # file, entry 'Bad regular expression message shows a Python
        # repr').
        self.assertEqual(self.error_texts(res),
                         ["u'Bad regular expression: ('"])
        self.assertEqual(len(self.listed(res)), 3)
        self.assert_page_golden('admin_members_find_bad_regexp', res)

    @unittest.expectedFailure
    def test_find_member_bad_regexp_message_is_plain(self):
        # See KNOWN-BUGS, entry 'Bad regular expression message shows a
        # Python repr'.
        cookies = self.make_list()
        self.subscribe('test', MEMBER)
        res = self.request('admin', 'test/members/list',
                           params=[('findmember', '(')], cookies=cookies)
        self.assertEqual(self.error_texts(res),
                         ['Bad regular expression: ('])

    def test_find_member_bad_regexp_is_escaped(self):
        # The expression comes from the request (a GET needs no CSRF
        # token): 2.1.39 wrote it into the page unescaped.
        cookies = self.make_list()
        self.subscribe('test', MEMBER)
        res = self.request('admin', 'test/members/list',
                           params=[('findmember', '(<b>x')], cookies=cookies)
        self.assertNotIn('<b>x', res.text)
        self.assertEqual(self.error_texts(res),
                         ["u'Bad regular expression: (&lt;b&gt;x'"])

    def test_find_member_non_ascii_on_an_english_list(self):
        # A browser sends 'caf\xe9' from the English (us-ascii) page as
        # windows-1252; Python 2 kept the undecodable expression as bytes,
        # which matched a name stored as unicode as if they were Latin-1.
        cookies = self.make_list()
        self.subscribe('test', MEMBER)
        self.change('members/sync', {
            'memberlist': u'%s\r\nCaf&#233; Owner <cafe@example.com>'
                          % MEMBER}, cookies)
        res = self.request('admin', 'test/members/list',
                           params=[('findmember', b'caf\xe9')],
                           cookies=cookies)
        self.assertEqual(self.listed(res), ['cafe@example.com'])

    def test_members_in_chunks(self):
        cookies = self.make_list(admin_member_chunksize=2)
        names = ['a1', 'a2', 'a3', 'B1', 'c1']
        self.subscribe('test', *[n + '@example.com' for n in names])
        # More members than a chunk: shown by first letter, and by chunk
        # within a letter.
        res = self.get('members/list', cookies)
        self.assertEqual(self.listed(res),
                         ['a1@example.com', 'a2@example.com'])
        self.assertIn('5 members total, 2 shown', res.text)
        self.assertIn('letter=b', res.text)
        self.assertIn('from a3@example.com to a3@example.com', res.text)
        self.assert_page_golden('admin_members_chunk_first', res)
        self.assertEqual(self.target(self.form(res)),
                         ('test/members', 'letter=a&chunk=0'))
        res = self.get('members/list', cookies,
                       params=[('letter', 'a'), ('chunk', '1')])
        self.assertEqual(self.listed(res), ['a3@example.com'])
        self.assertEqual(self.target(self.form(res)),
                         ('test/members', 'letter=a&chunk=1'))
        res = self.get('members/list', cookies, params=[('letter', 'B')])
        self.assertEqual(self.listed(res), ['b1@example.com'])
        self.assertEqual(self.target(self.form(res)),
                         ('test/members', 'letter=b'))
        self.assert_page_golden('admin_members_chunk_letter_b', res)
        # An unknown letter and a bad chunk fall back to the first.
        res = self.get('members/list', cookies, params=[('letter', 'q')])
        self.assertEqual(self.listed(res),
                         ['a1@example.com', 'a2@example.com'])
        res = self.get('members/list', cookies,
                       params=[('letter', 'a'), ('chunk', 'x')])
        self.assertEqual(self.listed(res),
                         ['a1@example.com', 'a2@example.com'])
        res = self.get('members/list', cookies,
                       params=[('letter', 'a'), ('chunk', '-1')])
        self.assertEqual(self.listed(res),
                         ['a1@example.com', 'a2@example.com'])
        # A change posted from a chunk (to the action with the letter and
        # the chunk in its query string) is applied to the member shown.
        page = self.get('members/list', cookies,
                        params=[('letter', 'a'), ('chunk', '1')])
        res = self.post_form(page, {'a3%40example.com_mod': 'on'}, cookies,
                             extra=[('setmemberopts_btn', 'x')])
        self.assertEqual(self.listed(res), ['a3@example.com'])
        self.assertIn('Moderate', self.options('a3@example.com'))
        self.assertNotIn('Moderate', self.options('a1@example.com'))

    def test_one_chunk_past_the_end(self):
        cookies = self.make_list(admin_member_chunksize=2)
        self.subscribe('test', 'a1@example.com', 'a2@example.com',
                       'a3@example.com')
        # chunk=2 is one past the last of two chunks (0 and 1) but is not
        # refused: an empty page, with the links to all the chunks (see the
        # KNOWN-BUGS, entry 'Admin members page accepts a chunk one past the
        # end').
        res = self.get('members/list', cookies,
                       params=[('letter', 'a'), ('chunk', '2')])
        self.assertEqual(self.listed(res), [])
        self.assertIn('from a1@example.com to a2@example.com', res.text)
        self.assertIn('from a3@example.com to a3@example.com', res.text)

    @unittest.expectedFailure
    def test_chunk_past_the_end_shows_the_first_chunk(self):
        # See KNOWN-BUGS, entry 'Admin members page accepts a chunk one
        # past the end'.
        cookies = self.make_list(admin_member_chunksize=2)
        self.subscribe('test', 'a1@example.com', 'a2@example.com',
                       'a3@example.com')
        res = self.get('members/list', cookies,
                       params=[('letter', 'a'), ('chunk', '2')])
        self.assertEqual(self.listed(res),
                         ['a1@example.com', 'a2@example.com'])

    def test_member_option_changes(self):
        cookies = self.make_list(available_languages=[u'en', u'de'])
        self.subscribe('test', MEMBER, OTHER, THIRD)
        base = self.BASE
        before = dict((a, self.snapshot(a)) for a in (MEMBER, OTHER, THIRD))
        self.assertEqual(before[MEMBER][0], base)
        config = self.list_config('test')
        # Positive control: the untouched form changes nothing.
        page = self.members_page(cookies)
        res = self.post_form(page, None, cookies,
                             extra=[('setmemberopts_btn', 'x')])
        self.assertEqual(self.error_texts(res), [])
        for a in before:
            self.assertEqual(self.snapshot(a), before[a], a)
        self.assertEqual(self.config_changes(config), {})
        self.assertEqual(self.members('test'), [MEMBER, OTHER, THIRD])

        # Moderate and nomail for one member.
        res = self.post_form(self.members_page(cookies), {
            'member%40example.com_mod': 'on',
            'member%40example.com_nomail': 'on'}, cookies,
            extra=[('setmemberopts_btn', 'x')])
        self.assertEqual(self.error_texts(res), [])
        got = self.snapshot(MEMBER)
        self.assertEqual(got[0], base | set(['Moderate']))
        self.assertEqual(got[1], 'BYADMIN')
        for a in (OTHER, THIRD):
            self.assertEqual(self.snapshot(a), before[a], a)
        page = self.members_page(cookies)
        self.assertIn('[A]', page.text)
        self.assert_page_golden('admin_members_list_moderated_nomail', page)
        # The checkboxes of the page show it, and posting them back keeps
        # it (a disabled member stays disabled BYADMIN).
        fields = self.form(page)['fields']
        self.assertIn('member%40example.com_mod', fields)
        self.assertIn('member%40example.com_nomail', fields)
        self.post_form(page, None, cookies,
                       extra=[('setmemberopts_btn', 'x')])
        self.assertEqual(self.snapshot(MEMBER), got)

        # Every other option of a member at once: acknowledge, hide, not
        # metoo, plain text off (it is on) and no duplicates off (it is on),
        # digest, a name and a language.
        res = self.post_form(self.members_page(cookies), {
            'other%40example.com_ack': 'on',
            'other%40example.com_hide': 'on',
            'other%40example.com_notmetoo': 'on',
            'other%40example.com_nodupes': None,
            'other%40example.com_plain': None,
            'other%40example.com_digest': 'on',
            'other%40example.com_realname': u'Other Person',
            'other%40example.com_language': 'de'}, cookies,
            extra=[('setmemberopts_btn', 'x')])
        self.assertEqual(self.error_texts(res), [])
        got = self.snapshot(OTHER)
        self.assertEqual(got[0], set([
            'AcknowledgePosts', 'ConcealSubscription', 'DontReceiveOwnPosts',
            'Digests']))
        self.assertEqual(got[2], 'de')
        self.assertEqual(got[1], 'ENABLED')
        self.assertEqual(self.members('test', 'digest'), [OTHER])
        self.assertEqual(self.members('test', 'regular'), [MEMBER, THIRD])
        self.assertEqual(self.snapshot(MEMBER)[0], base | set(['Moderate']))
        self.assertEqual(self.snapshot(THIRD), before[THIRD])
        page = self.members_page(cookies)
        self.assertEqual(
            self.form(page)['fields']['other%40example.com_realname'],
            u'Other Person')
        self.assert_page_golden('admin_members_list_options', page)
        # ... and back: each of them off (on) again.
        res = self.post_form(self.members_page(cookies), {
            'other%40example.com_ack': None,
            'other%40example.com_hide': None,
            'other%40example.com_notmetoo': None,
            'other%40example.com_nodupes': 'on',
            'other%40example.com_plain': 'on',
            'other%40example.com_digest': None,
            'member%40example.com_mod': None,
            'member%40example.com_nomail': None}, cookies,
            extra=[('setmemberopts_btn', 'x')])
        self.assertEqual(self.options(OTHER), base)
        self.assertEqual(self.options(MEMBER), base)
        self.assertEqual(self.snapshot(MEMBER)[1], 'ENABLED')
        self.assertEqual(self.members('test', 'digest'), [])

    def test_nomail_of_a_member_who_disabled_it_himself_is_kept(self):
        # "Set the nomail flag, but only if the user isn't already disabled
        # (otherwise we might change BYUSER into BYADMIN)".
        cookies = self.make_list()
        self.subscribe('test', MEMBER, OTHER)
        self.set_delivery_status('test', MEMBER, 'BYUSER')
        self.set_delivery_status('test', OTHER, 'BYBOUNCE')
        page = self.members_page(cookies)
        self.assertIn('[U]', page.text)
        self.assertIn('[B]', page.text)
        self.assert_page_golden('admin_members_list_nomail_reasons', page)
        self.post_form(page, None, cookies,
                       extra=[('setmemberopts_btn', 'x')])
        self.assertEqual(self.snapshot(MEMBER)[1], 'BYUSER')
        self.assertEqual(self.snapshot(OTHER)[1], 'BYBOUNCE')
        # Unchecking nomail enables delivery again.
        self.post_form(self.members_page(cookies), {
            'member%40example.com_nomail': None,
            'other%40example.com_nomail': None}, cookies,
            extra=[('setmemberopts_btn', 'x')])
        self.assertEqual(self.snapshot(MEMBER)[1], 'ENABLED')
        self.assertEqual(self.snapshot(OTHER)[1], 'ENABLED')

    def test_unsubscribe_from_the_members_page(self):
        cookies = self.make_list()
        self.subscribe('test', MEMBER, OTHER, THIRD)
        page = self.members_page(cookies)
        res = self.post_form(page, {'member%40example.com_unsub': 'on'},
                             cookies, extra=[('setmemberopts_btn', 'x')])
        self.assertEqual(self.error_texts(res), [])
        self.assertIn('Successfully Removed:', res.text)
        self.assertEqual(self.members('test'), [OTHER, THIRD])
        self.assertEqual(self.listed(res), ['other@example.com',
                                            'third@example.com'])
        self.assert_page_golden('admin_members_removed', res)
        # The member is told (the list's send_goodbye_msg), the owner is not
        # (the page has no notification flag: admin_notif is unset).
        msgs = self.sent()
        self.assertEqual([m.rcpttos for m in msgs], [[MEMBER]])
        self.assert_each_delivered_golden('cgi_admin_members_unsub', msgs, 1)

    def test_changes_to_a_member_removed_meanwhile_are_ignored(self):
        cookies = self.make_list()
        self.subscribe('test', MEMBER, OTHER)
        page = self.members_page(cookies)
        self.assert_ok(self.run_bin('remove_members', '-n', '-N', 'test',
                                    OTHER))
        res = self.post_form(page, {'other%40example.com_mod': 'on',
                                    'member%40example.com_ack': 'on'},
                             cookies, extra=[('setmemberopts_btn', 'x')])
        self.assertEqual(self.error_texts(res),
                         ['Ignoring changes to deleted member: '
                          'other@example.com'])
        self.assertEqual(self.members('test'), [MEMBER])
        self.assertEqual(self.options(MEMBER),
                         self.BASE | set(['AcknowledgePosts']))
        # A member removed after the page was made is also reported when
        # the change is the removal itself.
        self.subscribe('test', OTHER)
        page = self.members_page(cookies)
        self.assert_ok(self.run_bin('remove_members', '-n', '-N', 'test',
                                    OTHER))
        res = self.post_form(page, {'other%40example.com_unsub': 'on'},
                             cookies, extra=[('setmemberopts_btn', 'x')])
        self.assertIn('Error Unsubscribing:', res.text)
        self.assertIn('other@example.com -- Not subscribed', res.text)

    def test_set_everyones_moderation_bit(self):
        cookies = self.make_list()
        self.subscribe('test', MEMBER, OTHER)
        page = self.members_page(cookies)
        fields = self.form(page)['fields']
        self.assertEqual(fields['allmodbit_val'], '0')
        res = self.post_form(page, {'allmodbit_val': '1'}, cookies,
                             extra=[('allmodbit_btn', 'Set')])
        self.assertEqual(self.error_texts(res), [])
        for a in (MEMBER, OTHER):
            self.assertEqual(self.options(a), self.BASE | set(['Moderate']))
        # And off again.
        self.post_form(self.members_page(cookies), {'allmodbit_val': '0'},
                       cookies, extra=[('allmodbit_btn', 'Set')])
        for a in (MEMBER, OTHER):
            self.assertEqual(self.options(a), self.BASE)
        # A bad value is reported.
        res = self.post_form(self.members_page(cookies),
                             {'allmodbit_val': '7'}, cookies,
                             extra=[('allmodbit_btn', 'Set')])
        self.assertEqual(self.error_texts(res), ['Bad moderation flag value'])
        for a in (MEMBER, OTHER):
            self.assertEqual(self.options(a), self.BASE)



class MassMembershipTest(AdminBase):
    def add(self, cookies, entries, welcome='0', notify='0', invite='0',
            invitation=u'', listname='test'):
        return self.change('members/add', {
            'subscribees': u'\r\n'.join(entries),
            'send_welcome_msg_to_this_batch': welcome,
            'send_notifications_to_list_owner': notify,
            'subscribe_or_invite': invite,
            'invitation': invitation}, cookies, listname=listname)

    def remove(self, cookies, entries, ack='0', notify='0'):
        return self.change('members/remove', {
            'unsubscribees': u'\r\n'.join(entries),
            'send_unsub_ack_to_this_batch': ack,
            'send_unsub_notifications_to_list_owner': notify}, cookies)

    def test_mass_subscribe_with_welcome_and_notification(self):
        cookies = self.make_list(
            ban_list=[u'banned@example.com'], send_welcome_msg=0,
            admin_notify_mchanges=0, welcome_msg=u'')
        self.subscribe('test', MEMBER)
        res = self.add(cookies, [
            u'New One <new1@example.com>', u'new2@example.com',
            MEMBER, u'not-an-address', u'banned@example.com',
            u'a|b@example.com', u'', u'  new3@example.com  '],
            welcome='1', notify='1')
        self.assertEqual(res.status, 200)
        text = self.squashed(res)
        self.assertIn('Successfully subscribed:', text)
        self.assertIn('Error subscribing:', text)
        self.assertEqual(self.members('test'),
                         [MEMBER, 'new1@example.com', 'new2@example.com',
                          'new3@example.com'])
        self.assertIn('not-an-address -- Bad/Invalid email address', text)
        self.assertIn('banned@example.com -- Banned address (matched '
                      'banned@example.com)', text)
        self.assertIn('member@example.com -- Already a member', text)
        # The blank line is not an entry.
        self.assertNotIn('&lt;blank line&gt;', text)
        self.assertIn('a|b@example.com -- Hostile address (illegal '
                      'characters)', text)
        self.assert_page_golden('admin_mass_subscribe', res)
        self.assertEqual(self.member_info('test', 'new1@example.com')
                         ['name_hex'], hexed(b'New One'))
        # A welcome message for each new member and one notice to the
        # owner for each of them.
        msgs = self.sent()
        self.assertEqual(
            sorted(m.rcpttos[0] for m in msgs),
            ['new1@example.com', 'new2@example.com', 'new3@example.com',
             OWNER, OWNER, OWNER])
        self.assert_each_delivered_golden('cgi_admin_mass_subscribe', msgs,
                                          6, mask=PASSWORD_MASK)
        # (The welcome messages carry the random password the page gave
        # the member, so the masked golden is not all there is: each one
        # has a password of 8 lower case letters.)
        welcomes = [m for m in msgs if m.rcpttos[0] != OWNER]
        for m in welcomes:
            self.assertTrue(re.search(br'It is:\n\n  [a-z]{8}\n', m.data))

    def test_mass_subscribe_silently(self):
        cookies = self.make_list()
        res = self.add(cookies, [u'new1@example.com', u'new2@example.com'])
        self.assertEqual(self.members('test'),
                         ['new1@example.com', 'new2@example.com'])
        self.assertIn('Successfully subscribed:', res.text)
        # Neither welcome nor notice: nothing is sent (the control is the
        # test above, where the same request with the flags sends mail).
        self.assertEqual(self.sent(), [])
        # The page of the form offers the list's own defaults.
        page = self.get('members/add', cookies)
        fields = self.form(page)['fields']
        self.assertEqual(fields['send_welcome_msg_to_this_batch'], '1')
        self.assertEqual(fields['send_notifications_to_list_owner'], '0')
        self.assertEqual(fields['subscribe_or_invite'], '0')

    def test_mass_subscribe_digest_default(self):
        # New members get digest delivery when the list's default is
        # digests; and only digests when non-digest delivery is off.
        cookies = self.make_list(digest_is_default=1)
        self.add(cookies, [u'new1@example.com'])
        self.assertEqual(self.members('test', 'digest'),
                         ['new1@example.com'])
        self.change('nondigest', {'nondigestable': '0'}, cookies)
        self.change('general', {'description': u'x'}, cookies)
        self.assertEqual(self.members('test', 'regular'), [])
        self.change('digest', {'digest_is_default': '0'}, cookies)
        res = self.add(cookies, [u'new2@example.com'])
        self.assertEqual(self.members('test', 'digest'),
                         ['new1@example.com', 'new2@example.com'])

    def test_invite_instead_of_subscribing(self):
        cookies = self.make_list()
        self.subscribe('test', MEMBER)
        res = self.add(cookies, [u'New One <new1@example.com>', MEMBER,
                                 u'not-an-address'], invite='1',
                       invitation=u'Please join us.\r\n\r\n')
        text = self.squashed(res)
        self.assertIn('Successfully invited:', text)
        self.assertIn('Error inviting:', text)
        self.assertIn('member@example.com -- Already a member', text)
        self.assert_page_golden('admin_mass_invite', res)
        # Nobody is subscribed; the invitation asks for a confirmation.
        self.assertEqual(self.members('test'), [MEMBER])
        msgs = self.sent()
        self.assertEqual([m.rcpttos for m in msgs], [['new1@example.com']])
        cookie = self.confirm_cookie(msgs[0])
        self.assertIn(b'Please join us.', msgs[0].data)
        self.assert_each_delivered_golden('cgi_admin_invite', msgs, 1)
        # The invited person confirms and is subscribed.
        page = self.request('confirm', 'test', params=[('cookie', cookie)])
        self.assertEqual(page.status, 200)
        form = page.forms()[0]
        res = self.request('confirm', 'test', method='POST',
                           params=sorted(form['fields'].items()) +
                           [('submit', 'Subscribe')])
        self.assertEqual(res.status, 200)
        self.assertEqual(self.members('test'), [MEMBER, 'new1@example.com'])

    def test_mass_subscribe_upload_field(self):
        cookies = self.make_list()
        res = self.change('members/add', {
            'subscribees_upload': u'up1@example.com\nup2@example.com\n',
            'send_welcome_msg_to_this_batch': '0',
            'send_notifications_to_list_owner': '0'}, cookies)
        self.assertEqual(self.members('test'),
                         ['up1@example.com', 'up2@example.com'])

    def test_mass_subscribe_non_ascii_name(self):
        cookies = self.make_list('test', preferred_language=u'de')
        res = self.change('members/add', {
            'subscribees': u'J\xfcrgen M\xfcller <juergen@example.com>'},
            cookies)
        # The browser sends the page's charset: posted as UTF-8 here, so
        # the page only has to keep going.
        self.assertEqual(res.status, 200)
        self.assertEqual(self.members('test'), ['juergen@example.com'])

    def test_mass_remove(self):
        cookies = self.make_list()
        self.subscribe('test', MEMBER, OTHER, THIRD)
        res = self.remove(cookies, [MEMBER, u'nobody@example.com',
                                    u'  Third@Example.COM '],
                          ack='1', notify='1')
        self.assertEqual(res.status, 200)
        text = self.squashed(res)
        self.assertIn('Successfully Unsubscribed:', text)
        self.assertIn('Cannot unsubscribe non-members:', text)
        self.assertIn('nobody@example.com', text)
        self.assertEqual(self.members('test'), [OTHER])
        self.assert_page_golden('admin_mass_remove', res)
        # The members get an acknowledgement (to the address as it was
        # typed) and the owner a notice for each of them.
        msgs = self.sent()
        self.assertEqual(
            sorted(m.rcpttos[0] for m in msgs),
            ['Third@Example.COM', MEMBER, OWNER, OWNER])
        self.assert_each_delivered_golden('cgi_admin_mass_remove', msgs, 4)

    def test_mass_remove_silently(self):
        cookies = self.make_list(admin_notify_mchanges=0, send_goodbye_msg=1)
        self.subscribe('test', MEMBER, OTHER)
        res = self.remove(cookies, [MEMBER, OTHER])
        self.assertEqual(self.members('test'), [])
        self.assertEqual(self.sent(), [])
        # The form's default (no acknowledgement) is what was posted; the
        # control is the test above.
        page = self.get('members/remove', cookies)
        self.assertEqual(self.form(page)['fields']
                         ['send_unsub_ack_to_this_batch'], '0')

    def test_mass_remove_of_nobody(self):
        cookies = self.make_list()
        res = self.remove(cookies, [u'nobody@example.com'])
        self.assertIn('Cannot unsubscribe non-members:', res.text)
        self.assertNotIn('Successfully Unsubscribed:', res.text)



class AddressChangeAndSyncTest(AdminBase):
    def change_address(self, cookies, old, new, **flags):
        changes = {'change_from': old, 'change_to': new}
        changes.update(flags)
        return self.change('members/change', changes, cookies)

    def test_address_change(self):
        cookies = self.make_list()
        self.subscribe('test', MEMBER, OTHER,
                       realnames={MEMBER: u'Mem Ber'})
        self.set_member_option('test', MEMBER, 'Moderate')
        res = self.change_address(cookies, MEMBER, NEW)
        self.assertEqual(res.status, 200)
        self.assertIn('Address member@example.com changed to new@example.com',
                      self.squashed(res))
        self.assertEqual(self.members('test'), [NEW, OTHER])
        # The settings go with the member.
        self.assertIn('Moderate', self.options_of(NEW))
        self.assertNotIn('Notification sent', res.text)
        self.assertEqual(self.sent(), [])
        self.assert_page_golden('admin_address_change', res)

    def options_of(self, address):
        return self.member_info('test', address)['options']

    def test_address_change_with_notices(self):
        cookies = self.make_list()
        self.subscribe('test', MEMBER)
        res = self.change_address(cookies, MEMBER, NEW, notice_old='yes',
                                  notice_new='yes')
        text = self.squashed(res)
        self.assertIn('Notification sent to member@example.com.', text)
        self.assertIn('Notification sent to new@example.com.', text)
        self.assert_page_golden('admin_address_change_notices', res)
        msgs = self.sent()
        self.assertEqual(mail_names(msgs), [MEMBER, NEW])
        self.assert_each_delivered_golden('cgi_admin_address_change', msgs, 2)
        # One notice only.
        res = self.change_address(cookies, NEW, MEMBER, notice_new='yes')
        self.assertIn('Notification sent to member@example.com.',
                      self.squashed(res))
        self.assertNotIn('Notification sent to new@example.com.',
                         self.squashed(res))
        self.assertEqual(mail_names(self.sent()), [MEMBER])

    def test_address_change_refused(self):
        cookies = self.make_list()
        self.subscribe('test', MEMBER, OTHER)
        cases = [
            (u'', NEW, 'You must provide both current and new addresses.'),
            (MEMBER, u'', 'You must provide both current and new addresses.'),
            (MEMBER, MEMBER, 'Current and new addresses must be different.'),
            (MEMBER, OTHER, 'other@example.com is already a list member.'),
            (MEMBER, u'not an address',
             'not an address is not a valid email address.'),
            (u'nobody@example.com', NEW, 'nobody@example.com is not a '
                                         'member'),
        ]
        for old, new, message in cases:
            res = self.change_address(cookies, old, new, notice_old='yes',
                                      notice_new='yes')
            self.assertIn(message, self.squashed(res), (old, new))
            self.assertNotIn('Notification sent', res.text)
        self.assertEqual(self.members('test'), [MEMBER, OTHER])
        self.assertEqual(self.sent(), [])
        self.assert_page_golden('admin_address_change_refused', res)

    def test_address_change_to_a_banned_address(self):
        cookies = self.make_list(ban_list=[u'^new@.*'])
        self.subscribe('test', MEMBER)
        res = self.change_address(cookies, MEMBER, NEW)
        self.assertIn('new@example.com matches banned pattern ^new@.*',
                      self.squashed(res))
        self.assertEqual(self.members('test'), [MEMBER])

    def test_sync_membership(self):
        cookies = self.make_list()
        self.subscribe('test', MEMBER, OTHER)
        res = self.change('members/sync', {
            'memberlist': u'%s\r\nNew Person <%s>\r\nnot-an-address\r\n'
                          % (MEMBER, NEW)}, cookies)
        text = self.squashed(res)
        self.assertIn('Successfully subscribed:', text)
        self.assertIn('Error subscribing:', text)
        self.assertIn('Successfully Unsubscribed:', text)
        self.assertEqual(self.members('test'), [MEMBER, NEW])
        self.assert_page_golden('admin_sync', res)
        # The sync adds silently, but the member it removes gets the
        # goodbye message of the list (see KNOWN-BUGS, entry 'Admin
        # sync of members sends goodbye messages').
        msgs = self.sent()
        self.assertEqual(mail_names(msgs), [OTHER])
        self.assert_each_delivered_golden('cgi_admin_sync_goodbye', msgs, 1)
        # The named member keeps what was stored, the new one has a name.
        self.assertEqual(self.member_info('test', NEW)['name_hex'],
                         hexed(b'New Person'))

    @unittest.expectedFailure
    def test_sync_removal_is_silent(self):
        # See KNOWN-BUGS, entry 'Admin sync of members sends goodbye
        # messages': the call passes 0, 0 to say "no acknowledgement, no
        # notice", but they land in whence and admin_notif.
        cookies = self.make_list()
        self.subscribe('test', MEMBER, OTHER)
        self.change('members/sync', {'memberlist': MEMBER}, cookies)
        self.assertEqual(self.members('test'), [MEMBER])
        self.assertEqual(self.sent(), [])

    def test_sync_with_the_same_list_changes_nothing(self):
        cookies = self.make_list()
        self.subscribe('test', MEMBER, OTHER)
        res = self.change('members/sync', {
            'memberlist': u'%s\r\n%s\r\n' % (OTHER.upper(), MEMBER)},
            cookies)
        self.assertEqual(self.members('test'), [MEMBER, OTHER])
        self.assertNotIn('Successfully', res.text)


JA_DESCRIPTION = u'日本語のリスト'
DE_DESCRIPTION = u'Gr\xfc\xdfe aus M\xfcnchen'


# A language that the site adds (LanguageTest).
XX_TEMPLATE = (u'<p>\u041f\u0440\u0438\u0432\u0435\u0442 \u0438\u0437 '
               u'\u0448\u0430\u0431\u043b\u043e\u043d\u0430</p>')
XX_CATALOG = {
    u'Unsubscribe or edit options':
        u'\u0418\u0437\u043c\u0435\u043d\u0438\u0442\u044c '
        u'\u043f\u043e\u0434\u043f\u0438\u0441\u043a\u0443',
    u'Subscribed: %(member)s':
        u'\u041f\u043e\u0434\u043f\u0438\u0441\u0430\u043d: %(member)s',
    u'Welcome to the "%(realname)s" mailing list%(digmode)s':
        u'\u0414\u043e\u0431\u0440\u043e '
        u'\u043f\u043e\u0436\u0430\u043b\u043e\u0432\u0430\u0442\u044c '
        u'\u0432 %(realname)s%(digmode)s',
}



class LanguageTest(AdminBase):
    def make_lang_list(self, language):
        description = {'de': DE_DESCRIPTION, 'ja': JA_DESCRIPTION}[language]
        return self.make_list(language, language=language,
                              description=description)

    def add_site_language(self):
        """Add the language xx, Xish, as a site of Mailman 2.1 did: an
        add_language() line in mm_cfg.py with the charset it had there
        (KOI8-R), a catalog in that charset, and templates, which have
        to be UTF-8 now."""
        cfg = os.path.join(env.PREFIX, 'Mailman', 'mm_cfg.py')
        with open(cfg, 'rb') as f:
            saved = f.read()

        def restore():
            with open(cfg, 'wb') as f:
                f.write(saved)
        self.addCleanup(restore)
        with open(cfg, 'ab') as f:
            f.write(b"\nadd_language('xx', 'Xish', 'koi8-r')\n")
        templates = os.path.join(env.PREFIX, 'templates', 'xx')
        self.addCleanup(shutil.rmtree, templates, True)
        shutil.copytree(os.path.join(env.PREFIX, 'templates', 'en'),
                        templates)
        with io.open(os.path.join(templates, 'listinfo.html'), 'a',
                     encoding='utf-8') as f:
            f.write(XX_TEMPLATE + u'\n')
        messages = os.path.join(env.PREFIX, 'messages', 'xx')
        self.addCleanup(shutil.rmtree, messages, True)
        os.makedirs(os.path.join(messages, 'LC_MESSAGES'))
        po = os.path.join(messages, 'LC_MESSAGES', 'mailman.po')
        with io.open(po, 'w', encoding='koi8-r') as f:
            f.write(u'msgid ""\nmsgstr ""\n'
                    u'"Content-Type: text/plain; charset=koi8-r\\n"\n')
            for msgid, msgstr in sorted(XX_CATALOG.items()):
                f.write(u'\nmsgid "%s"\nmsgstr "%s"\n' % (
                    msgid.replace(u'"', u'\\"'),
                    msgstr.replace(u'"', u'\\"')))
        self.assert_ok(self.run_bin('msgfmt.py', '-o', po[:-2] + 'mo', po))

    def test_language_that_a_site_adds(self):
        # Its pages and mail are UTF-8 like those of every language; the
        # texts of its catalog, the templates and a member's name come
        # out whole, whatever charset the catalog is in.
        self.add_site_language()
        cookies = self.make_list('xx', language='xx')
        page = self.request('listinfo', 'xx')
        self.assertIn('charset=utf-8', page.header('Content-Type').lower())
        self.assertIn(XX_TEMPLATE, page.text)
        self.assertIn(XX_CATALOG[u'Unsubscribe or edit options'], page.text)
        page = self.get('general', cookies, 'xx')
        self.assertIn('charset=utf-8', page.header('Content-Type').lower())
        # A name with a letter that KOI8-R lacks.
        name = u'J\xfcrgen \u0418\u0432\u0430\u043d'
        res = self.run_bin('add_members', '-r', '-', '-w', 'y', '-a', 'n',
                           'xx', stdin=(u'%s <%s>\n' % (name, MEMBER))
                           .encode('utf-8'))
        self.assert_ok(res)
        self.assertEqual(res.err, u'')
        with self.subTest('what add_members prints'):
            self.assertEqual(
                res.out, XX_CATALOG[u'Subscribed: %(member)s'] % {
                    'member': u'%s <%s>' % (name, MEMBER)} + u'\n')
        with self.subTest('the welcome message'):
            welcome = self.only(self.sent(), MEMBER)
            msg = email.message_from_bytes(welcome.data)
            self.assertEqual(
                str(email.header.make_header(email.header.decode_header(
                    msg['Subject']))),
                XX_CATALOG[u'Welcome to the "%(realname)s" mailing list'
                           u'%(digmode)s'] % {'realname': u'Xx',
                                              'digmode': u''})
            self.assertEqual(msg.get_content_charset(), 'utf-8')
        with self.subTest('the members page'):
            page = self.get('members/list', cookies, 'xx')
            self.assertIn(name, page.text)

    def test_admin_pages_language_de_ja(self):
        names = {'de': u'J\xfcrgen M\xfcller',
                 'ja': u'山田太郎'}
        for language in ('de', 'ja'):
            cookies = self.make_lang_list(language)
            self.subscribe(language, MEMBER,
                           realnames={MEMBER: names[language]})
            # The login page, the category pages and the members page are
            # in the language and charset of the list.
            res = self.request('admin', language)
            self.assertIn('charset=utf-8',
                          res.header('Content-Type').lower())
            self.assert_page_golden('admin_login_page_' + language, res)
            for path in ('general', 'members/list', 'privacy/sender',
                         'passwords'):
                res = self.get(path, cookies, language)
                self.assertEqual(res.status, 200, path)
                self.assertIn('charset=utf-8',
                              res.header('Content-Type').lower(), path)
                self.assertNotIn(u'Configuration Categories', res.text, path)
                self.assertNotIn('Traceback', res.text)
                self.assertIn(language, self.form(res)['action'])
                if path in ('general', 'members/list'):
                    self.assert_page_golden('admin_page_%s_%s' % (
                        language, path.replace('/', '_')), res)
            # The description of the list is in the general page as
            # text of the page's charset, not as an entity.
            res = self.get('general', cookies, language)
            self.assertEqual(self.form(res)['fields']['description'],
                             {'de': DE_DESCRIPTION,
                              'ja': JA_DESCRIPTION}[language])
            description = {'de': DE_DESCRIPTION,
                           'ja': JA_DESCRIPTION}[language].encode('utf-8')
            self.assertIn(description, res.body)
            # So is the name of the member on the members page.
            res = self.get('members/list', cookies, language)
            self.assertEqual(
                self.form(res)['fields']['member%40example.com_realname'],
                names[language])
            self.assertIn(names[language].encode('utf-8'), res.body)
            # The raw bytes are all valid in that charset.
            res.body.decode('utf-8')

    def test_headings_are_translated(self):
        de = self.make_lang_list('de')
        res = self.get('general', de, 'de')
        self.assertIn(u'Allgemeine Optionen', res.text)
        self.assertIn(u'Mitglieder-Verwaltung', res.text)
        ja = self.make_lang_list('ja')
        res = self.get('general', ja, 'ja')
        self.assertIn(u'全体的オプション', res.text)
        # The overview of the site stays in the language of the server.
        res = self.request('admin')
        self.assertIn('us-ascii', res.header('Content-Type').lower())
        self.assertIn('Admin Links', res.text)

    def test_change_non_ascii_settings(self):
        for language, charset, text in [
                ('de', 'iso-8859-1', u'\xc4nderung f\xfcr M\xfcnchen'),
                ('ja', 'euc-jp', u'変更テスト')]:
            # No description at creation: one that config_list stored as
            # text would not compare with the bytes a browser posts.
            cookies = self.make_list(language, language=language)
            # A browser sends the form in the charset of the page.
            page = self.get('general', cookies, language)
            res = self.post_form(page, {'description': text,
                                        'subject_prefix': text + u' '},
                                 cookies, charset='utf-8')
            self.assertEqual(res.status, 200, language)
            self.assertEqual(self.error_texts(res), [], language)
            self.assertNotIn('Traceback', res.text)
            config = self.list_config(language)
            # config_list writes the text of the list in the charset of
            # its language.
            self.assertEqual(to_text(config['description'], charset), text)
            self.assertEqual(to_text(config['subject_prefix'], charset),
                             text + u' ')
            # The page shows it back.
            page = self.get('general', cookies, language)
            fields = self.form(page)['fields']
            self.assertEqual(fields['description'], text)
            self.assertEqual(fields['subject_prefix'], text + u' ')
            self.assertIn(text.encode('utf-8'), page.body)

    def test_address_pattern_is_stored_as_the_bytes_posted(self):
        # An option of addresses holds no text: what is not ASCII in it is
        # stored as the bytes the browser sent, as surrogate escapes.
        cookies = self.make_list('de', language='de')
        page = self.get('privacy/subscribing', cookies, 'de')
        res = self.post_form(page, {'ban_list': u'^b\xf6se@x'}, cookies,
                             charset='iso-8859-1')
        self.assertEqual(self.error_texts(res), [])
        self.assertEqual(self.list_config('de')['ban_list'],
                         [u'^b\udcf6se@x'])

    def test_subject_prefix_is_canonicalized_from_the_bytes_posted(self):
        # Utils.canonstr() decodes the bytes of the prefix as 2.1.39 did:
        # a cut UTF-8 sequence is one replacement character, not one for
        # each of its bytes.
        cookies = self.make_list('ru', language='ru')
        res = self.change('general', {'subject_prefix': b'[\xe0\xa0] '},
                          cookies, listname='ru')
        self.assertEqual(self.error_texts(res), [])
        self.assertEqual(self.list_config('ru')['subject_prefix'],
                         u'[\ufffd] ')

    def test_english_list_shows_subject_prefix_with_references(self):
        # 2.1.39 held the prefix as Unicode and wrote what is not ASCII
        # in it into the us-ascii page as character references.
        cookies = self.make_list(subject_prefix=u'[Caf\xe9] ')
        page = self.get('general', cookies)
        self.assertIn(b'name="subject_prefix" type="TEXT" '
                      b'value="[Caf&#233;] "', page.body)

    def test_english_list_shows_8bit_text_as_it_was_posted(self):
        # A browser posts 8-bit text from the English (us-ascii) pages in
        # its own charset; the list stores the bytes, and 2.1.39 wrote
        # them back into every page as they were, not as references.
        raw = b'Caf\xe9 \x97'
        cookies = self.make_list()
        res = self.change('general', {'description': raw + b' d',
                                      'info': raw + b' <b>i</b>'}, cookies)
        self.assertEqual(self.error_texts(res), [])
        page = self.get('general', cookies)
        self.assertIn(b'name="description" type="TEXT" value="' + raw +
                      b' d"', page.body)
        self.assertIn(b'WRAP=soft>' + raw + b' &lt;b&gt;i&lt;/b&gt;</TEXT',
                      page.body)
        self.assertIn(b'<td>' + raw + b' d</td>',
                      self.request('admin').body)
        # In the list it is the text those bytes are in ISO-8859-1, as
        # the text of a list of 2.1.39 is; topics likewise.
        self.assertEqual(self.list_config('test')['description'],
                         u'Caf\xe9 \x97 d')
        self.change('topics', {'topic_box_01': raw, 'topic_rebox_01': raw,
                               'topic_desc_01': raw}, cookies)
        self.assertEqual(self.list_config('test')['topics'],
                         [(u'Caf\xe9 \x97', u'Caf\xe9 \x97',
                           u'Caf\xe9 \x97', False)])
        self.assertIn(b'<INPUT name="topic_box_01" type="TEXT" value="' +
                      raw + b'"', self.get('topics', cookies).body)

    def test_change_member_name_non_ascii(self):
        for language, charset, name in [
                ('de', 'utf-8', u'Jos\xe9 M\xfcller'),
                ('ja', 'utf-8', u'鈴木一郎')]:
            cookies = self.make_list(language, language=language)
            self.subscribe(language, MEMBER, charset=charset)
            page = self.get('members/list', cookies, language)
            res = self.post_form(page, {
                'member%40example.com_realname': name}, cookies,
                extra=[('setmemberopts_btn', 'x')], charset=charset)
            self.assertEqual(res.status, 200, language)
            self.assertEqual(self.error_texts(res), [], language)
            page = self.get('members/list', cookies, language)
            self.assertEqual(
                self.form(page)['fields']['member%40example.com_realname'],
                name)
            self.assertIn(name.encode(charset), page.body)
            # Posting the page back does not change the name.
            before = self.member_info(language, MEMBER)
            self.post_form(page, None, cookies,
                           extra=[('setmemberopts_btn', 'x')],
                           charset=charset)
            self.assertEqual(self.member_info(language, MEMBER), before)
            self.assert_page_golden('admin_members_name_' + language, page)

    def test_change_preferred_language(self):
        # The page that answers the change is already in the new language.
        cookies = self.make_list(available_languages=[u'en', u'de'])
        page = self.get('language', cookies)
        self.assertIn('en', [v for k, v in self.form(page)['pairs']
                             if k == 'preferred_language'])
        res = self.post_form(page, {'preferred_language': 'de'}, cookies)
        self.assertEqual(self.list_config('test')['preferred_language'], 'de')
        self.assertIn('utf-8', res.header('Content-Type').lower())
        self.assertIn(u'Sprach-Optionen', res.text)
        self.assert_page_golden('admin_changed_language_de', res)
        # The next pages are in German too, and back.
        res = self.get('language', cookies)
        self.assertIn('utf-8', res.header('Content-Type').lower())
        res = self.post_form(res, {'preferred_language': 'en'}, cookies)
        self.assertEqual(self.list_config('test')['preferred_language'], 'en')
        self.assertIn('us-ascii', self.get('general', cookies)
                      .header('Content-Type').lower())

    def test_login_failure_page_is_in_the_list_language(self):
        self.make_lang_list('de')
        res = self.request('admin', 'de', method='POST',
                           params=[('adminpw', 'wrong')])
        self.assertEqual(res.status, 401)
        self.assertIn('utf-8', res.header('Content-Type').lower())
        self.assert_page_golden('admin_login_wrong_password_de', res)

    def test_config_list_of_a_japanese_list_is_utf8(self):
        # The whole file is in the charset it declares, whatever the
        # charset of the list's language.
        self.make_list('ja', language='ja')
        res = self.run_bin('config_list', '-o', '-', 'ja')
        self.assert_ok(res)
        lines = res.out_bytes.decode('utf-8').splitlines()
        self.assertEqual(lines[1], u'# -*- coding: utf-8 -*-')
        self.assertEqual(lines[2],
                         u'## "ja" \u30e1\u30fc\u30ea\u30f3\u30b0\u30ea'
                         u'\u30b9\u30c8\u8a2d\u5b9a')
        self.assertEqual(self.list_config('ja')['preferred_language'], 'ja')



class OverviewTest(AdminBase):
    def test_overview_without_advertised_lists(self):
        self.configure('mailman', advertised=0)
        self.create_list('hidden', advertised=0)
        res = self.request('admin')
        self.assertIn('There currently are no publicly-advertised',
                      self.squashed(res))
        self.assert_page_golden('admin_overview_none', res)

    def test_overview_skips_lists_of_other_virtual_hosts(self):
        self.create_list('here', description=u'Here')
        self.create_list('there', description=u'There',
                         web_page_url=u'http://lists.example.org/mailman/',
                         host_name=u'lists.example.org')
        res = self.request('admin')
        self.assertIn('admin/here', res.text)
        self.assertNotIn('admin/there', res.text)
        res = self.request('admin',
                           extra_env={'SERVER_NAME': 'lists.example.org',
                                      'HTTP_HOST': 'lists.example.org'})
        self.assertIn('admin/there', res.text)
        self.assertNotIn('admin/here', res.text)



class DigestWarningsTest(AdminBase):
    """After every change the admin page warns about members who cannot
    get mail the way they asked for."""

    def warnings(self, res):
        return [t for t in self.error_texts(res)]

    def test_digest_members_without_digests(self):
        cookies = self.make_list()
        self.subscribe('test', MEMBER)
        self.subscribe('test', OTHER, digest=True)
        res = self.change('digest', {'digestable': '0'}, cookies)
        self.assertIn("You have digest members, but digests are turned "
                      "off. Those people will not receive mail. Affected "
                      "member(s) ['other@example.com'].",
                      self.warnings(res))
        self.assert_page_golden('admin_warning_digest_members', res)

    def test_regular_members_without_regular_delivery(self):
        cookies = self.make_list()
        self.subscribe('test', MEMBER)
        res = self.change('nondigest', {'nondigestable': '0'}, cookies)
        self.assertIn("You have regular list members but non-digestified "
                      "mail is turned off. They will receive "
                      "non-digestified mail until you fix this problem. "
                      "Affected member(s) ['member@example.com'].",
                      self.warnings(res))

    def test_no_delivery_at_all(self):
        cookies = self.make_list(nondigestable=0)
        res = self.change('digest', {'digestable': '0'}, cookies)
        self.assertIn('You have turned off delivery of both digest and '
                      'non-digest messages. This is an incompatible state '
                      'of affairs. You must turn on either digest delivery '
                      'or non-digest delivery or your mailing list will '
                      'basically be unusable.', self.warnings(res))



class MassMembershipMoreTest(AdminBase):
    def test_mass_subscribe_blank_address_and_forced_regular_delivery(self):
        cookies = self.make_list(digestable=0, digest_is_default=1)
        res = self.change('members/add', {
            'subscribees': u'No Address <>\r\nnew@example.com',
            'send_welcome_msg_to_this_batch': '0',
            'send_notifications_to_list_owner': '0'}, cookies)
        self.assertIn('&lt;blank line&gt; -- Bad/Invalid email address',
                      res.text)
        self.assertEqual(self.members('test'), [NEW])
        self.assertEqual(self.members('test', 'digest'), [])

    def sync(self, cookies, lines):
        return self.change('members/sync',
                           {'memberlist': u'\r\n'.join(lines)}, cookies)

    def test_results_show_names_as_typed(self):
        # The page lists the names it subscribed as Python 2 formatted
        # them (no RFC 2047 words), the bytes a browser sent from the
        # English page (windows-1252) read as Latin-1, as references.
        cookies = self.make_list()
        res = self.change('members/sync', {
            'memberlist': b'Caf\xe9 \x80 <a1@example.com>'}, cookies)
        self.assertIn(u'Caf&#233; &#128; &lt;a1@example.com&gt;', res.text)
        res = self.change('members/add', {
            'subscribees': b'Caf\xe9 \x80 <a2@example.com>',
            'send_welcome_msg_to_this_batch': '0',
            'send_notifications_to_list_owner': '0'}, cookies)
        self.assertIn(u'Caf&#233; &#128; &lt;a2@example.com&gt;', res.text)

    def test_sync_errors(self):
        cookies = self.make_list(ban_list=[u'^banned@'])
        self.subscribe('test', MEMBER)
        res = self.sync(cookies, [MEMBER, u'bad|guy@example.com',
                                  u'banned@example.com', u'No Address <>'])
        text = self.squashed(res)
        self.assertIn('bad|guy@example.com -- Hostile address (illegal '
                      'characters)', text)
        self.assertIn('banned@example.com -- Banned address (matched '
                      '^banned@)', text)
        self.assertIn('&lt;blank line&gt; -- Bad/Invalid email address',
                      text)
        self.assert_page_golden('admin_sync_errors', res)
        self.assertEqual(self.members('test'), [MEMBER])

    def test_sync_decodes_numeric_character_references(self):
        # A browser sends characters the page's charset lacks as &#NNN;.
        cookies = self.make_list()
        self.sync(cookies, [u'J&#252;rgen &#8364; <new@example.com>'])
        self.assertEqual(self.members('test'), [NEW])
        info = self.member_info('test', NEW)
        self.assertEqual(
            binascii.unhexlify(info['name_hex']).decode('utf-8'),
            u'J\xfcrgen €')

    def test_sync_removes_an_invalid_address_kept_from_old_data(self):
        # An address that the normal removal cannot find (old databases
        # could hold such) is removed at a lower level.
        cookies = self.make_list()
        self.subscribe('test', MEMBER)
        self.add_raw_member('test', 'not an address')
        self.assertEqual(self.members('test'), [MEMBER, 'not an address'])
        res = self.sync(cookies, [MEMBER])
        self.assertEqual(self.members('test'), [MEMBER])
        self.assertNotIn('not an address', res.text)
        self.assertEqual(self.sent(), [])



class FindMemberChunksTest(AdminBase):
    def test_letter_links_keep_the_search(self):
        cookies = self.make_list(admin_member_chunksize=1)
        self.subscribe('test', 'a1@example.com', 'b1@example.com',
                       'c1@example.com')
        res = self.get('members/list', cookies,
                       params=[('findmember', '1@')])
        self.assertIn('/members?letter=b&findmember=1%40', res.text)
        self.assertIn('/members?letter=c&findmember=1%40', res.text)

    def test_varhelp_in_the_query_string_of_a_post(self):
        # A POST's query string is not in the form data; admin reads
        # VARHELP from it all the same.
        cookies = self.make_list()
        res = self.request('admin', 'test/general', method='POST',
                           params=[], cookies=cookies,
                           extra_env={'QUERY_STRING':
                                      'VARHELP=general/description'})
        self.assertIn('Configuration Help', res.text)
        self.assertIn('description', res.text)



class SiteAdminCookieTest(AdminBase):
    """With ALLOW_SITE_ADMIN_COOKIES, logging in with the site password
    gives a cookie named "site" that works on every list's admin pages;
    logging out zaps it together with the list's cookie."""

    def setUp(self):
        super(SiteAdminCookieTest, self).setUp()
        self.assert_ok(self.run_bin('mmsitepass', 'sitepw'))
        self.create_list('test', password=ADMIN_PW)
        self.create_list('other', password=ADMIN_PW)

    def site_login(self):
        res = self.request('admin', 'test', method='POST',
                           params=[('adminpw', 'sitepw')])
        self.assertEqual(res.status, 200)
        self.assertIn('Configuration Categories', res.text)
        return res.cookies

    def test_site_cookie(self):
        self.env['MMTEST_SETTINGS'] = repr({'ALLOW_SITE_ADMIN_COOKIES': 1})
        cookies = self.site_login()
        self.assertEqual(sorted(cookies), ['site'])
        # the one cookie opens every list
        self.assertIn('Configuration Categories',
                      self.get('general', cookies, listname='other').text)
        res = self.get('logout', cookies)
        zapped = [v for n, v in res.headers if n.lower() == 'set-cookie'
                  and 'Max-Age=0' in v]
        self.assertEqual(sorted(v.split('=')[0] for v in zapped),
                         ['site', 'test+admin'])
        self.assertIn('adminpw', self.form(res)['fields'])

    def test_without_the_setting_the_site_password_gives_a_list_cookie(self):
        cookies = self.site_login()
        self.assertEqual(sorted(cookies), ['test+admin'])
        # which is the list's: it does not open the other list
        self.assertNotIn('Configuration Categories',
                         self.get('general', cookies, listname='other').text)
