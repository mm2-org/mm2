# -*- coding: utf-8 -*-
"""Helpers shared by the CGI test modules: ``CGIBase`` (a test case with the
CGI runner and the mail flow helpers), ``AdminBase`` (the admin interface
helpers: logging in, posting forms back, comparing configurations), ``edit``
(changing the pairs of a parsed form) and ADMIN_PW.
"""
from __future__ import print_function

import re

from mmtest.case import MailmanTestCase
from mmtest.cgirun import CGIMixin
from mmtest.mailflow import HOST, MailFlowMixin

NEW_PW = 'newpw'
ADMIN_PW = 'adminpw'

# What the error log lines start with: "Nov 24 12:00:00 2026 (123) ".
_LOG_PREFIX = re.compile(r'^\w{3} +\d+ \d\d:\d\d:\d\d \d{4} \(\d+\) ')



class CGIBase(CGIMixin, MailFlowMixin, MailmanTestCase):
    def error_lines(self):
        return [_LOG_PREFIX.sub('', l)
                for l in self.log('error').splitlines() if l.strip()]

    def squashed(self, res):
        """The page text with every run of white space made one space (the
        messages are wrapped in the templates)."""
        return u' '.join(res.text.split())

    def mail_subscribe(self, listname, address):
        """Start a subscription by mail (with a known password, so that the
        welcome mail is stable); returns the confirmation cookie.  This does
        not need the subscribe CGI."""
        raw = self.raw(u'subscribe ' + NEW_PW, sender=address,
                       to='%s-request@%s' % (listname, HOST), subject=u'')
        msgs = self.flow(listname, raw, script='request')
        cookie = self.confirm_cookie(self.only(msgs, address))
        self.smtp.clear()
        return cookie

    def confirm_form(self, listname, cookie, **extra):
        """GET the confirm page; returns (response, params of its form
        plus the extra ones)."""
        res = self.request('confirm', listname, params=[('cookie', cookie)])
        self.assertEqual(res.status, 200)
        forms = res.forms()
        self.assertEqual(len(forms), 1)
        fields = dict(forms[0]['fields'])
        fields.update(extra)
        return res, sorted(fields.items())



def edit(pairs, changes):
    """The form ``pairs`` with the fields named in ``changes`` replaced:
    a value is text, a list of texts (several fields of that name) or None
    (the field is left out, as an unchecked box is)."""
    out = [(k, v) for k, v in pairs if k not in changes]
    for name in sorted(changes):
        value = changes[name]
        if value is None:
            continue
        for v in value if isinstance(value, list) else [value]:
            out.append((name, v))
    return out



class AdminBase(CGIBase):
    def make_list(self, name='test', **attrs):
        """Create a list and log in as its administrator; returns the
        cookies."""
        self.create_list(name, password=ADMIN_PW, **attrs)
        return self.admin_login(name, ADMIN_PW)

    def get(self, path, cookies, listname='test', params=None):
        return self.request('admin', '%s/%s' % (listname, path),
                            params=params, cookies=cookies)

    def form(self, page):
        forms = page.forms()
        self.assertEqual(len(forms), 1)
        return forms[0]

    def target(self, form):
        """(PATH_INFO, query string) of the action of a form."""
        m = re.search(r'admin/([^?]*)(?:\?(.*))?$', form['action'])
        self.assertTrue(m, form['action'])
        return m.group(1), m.group(2) or ''

    def post_form(self, page, changes=None, cookies=None, extra=(),
                  charset=None):
        """Post the form of ``page``, edited by ``changes`` (see ``edit``)
        and with the ``extra`` pairs added, to its action."""
        form = self.form(page)
        path, query = self.target(form)
        pairs = edit(form['pairs'], changes or {}) + list(extra)
        if charset:
            pairs = [(k, v.encode(charset)) for k, v in pairs]
        return self.request('admin', path, method='POST', params=pairs,
                            cookies=cookies,
                            extra_env={'QUERY_STRING': query})

    def change(self, path, changes, cookies, extra=(), listname='test'):
        """GET the page, post its form with ``changes``; returns the
        response of the post."""
        page = self.get(path, cookies, listname)
        self.assertEqual(page.status, 200)
        return self.post_form(page, changes, cookies, extra)

    def config_changes(self, before, listname='test'):
        """{name: (old, new)} of the options that differ from ``before``
        (a list_config result)."""
        after = self.list_config(listname)
        out = {}
        for key in set(before) | set(after):
            if before.get(key) != after.get(key):
                out[key] = (before.get(key), after.get(key))
        return out

    def error_texts(self, res):
        """The messages (tags removed, white space squeezed) of the error
        and warning paragraphs of an admin page."""
        found = re.findall(r'<h3><strong><font[^>]*>[^<]*</font></strong>'
                           r'<em>(.*?)</em></h3>', res.text, re.S)
        return [u' '.join(re.sub(r'<[^>]+>', u'', t).split()) for t in found]

    def same_page(self, a, b):
        """True when two pages are the same apart from the depth of their
        relative links, the action of the form and the CSRF token."""
        def plain(res):
            text = re.sub(r'(?:\.\./)+', '../', res.text)
            text = re.sub(r'<FORM [^>]*>', '', text)
            return re.sub(r'<input type="hidden" name="csrf_token"[^>]*>',
                          '', text)
        return plain(a) == plain(b)
