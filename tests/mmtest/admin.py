# -*- coding: utf-8 -*-
"""Helpers shared by the CGI test modules: ``CGIBase`` (a test case with the
CGI runner and the mail flow helpers), ``edit`` (changing the pairs of a
parsed form) and NEW_PW.
"""
from __future__ import print_function

import re

from mmtest.case import MailmanTestCase
from mmtest.cgirun import CGIMixin
from mmtest.mailflow import HOST, MailFlowMixin

NEW_PW = 'newpw'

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
