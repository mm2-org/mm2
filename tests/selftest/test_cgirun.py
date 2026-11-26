# -*- coding: utf-8 -*-
"""Tests of mmtest.cgirun's parsing of CGI output (no Mailman needed)."""
from __future__ import print_function

import unittest

from mmtest.cgirun import Response

PAGE = u'''<HTML><BODY>
<FORM Method=POST ACTION="../subscribe/x">
<INPUT type="Text" name="email" size="30" value="">
<INPUT type="Text" name="fullname" value="J\xfcrgen &amp; Co">
<INPUT type="Password" name="pw">
<input type=radio name="digest" value="0" CHECKED>No
<input type=radio name="digest" value="1">Yes
<input type=checkbox name="a" checked><input type=checkbox name="b" value="v">
<INPUT name="csrf_token" type="HIDDEN" value="abc123" >
<Select name="language"><option value="de"> Deutsch </option>
<option value="en" Selected> English </option></Select>
<select name="first"><option>One<option>Two</select>
<textarea name="t">line 1
line 2</textarea>
<INPUT type="Submit" name="go" value="Go">
</FORM>
<form><input name="other" value="1"></form>
</BODY></HTML>
'''



def response(body, headers=u'Content-type: text/html; charset=iso-8859-1',
             encoding='iso-8859-1'):
    return Response(headers.encode('ascii') + b'\n\n' + body.encode(encoding))



class ResponseTest(unittest.TestCase):
    def test_status_headers_and_cookies(self):
        r = Response(b'Status: 404 Not Found\nContent-type: text/plain\n'
                     b'Set-Cookie: l+admin=abc; Path=/m/; Version=1\n'
                     b'Set-Cookie: other=1\n\nbody\n')
        self.assertEqual(r.status, 404)
        self.assertEqual(r.header('content-TYPE'), 'text/plain')
        self.assertIsNone(r.header('x-none'))
        self.assertEqual(r.cookies, {'l+admin': 'abc', 'other': '1'})
        self.assertEqual(r.body, b'body\n')
        self.assertEqual(Response(b'Content-type: text/html\n\nx').status, 200)

    def test_crlf_headers(self):
        r = Response(b'Content-type: text/plain\r\nStatus: 401\r\n\r\nx')
        self.assertEqual((r.status, r.body), (401, b'x'))

    def test_text_uses_the_charset_of_the_header(self):
        self.assertEqual(response(u'J\xfcrgen').text, u'J\xfcrgen')
        r = response(u'日本', u'Content-type: text/html; '
                     u'charset=euc-jp', 'euc-jp')
        self.assertEqual(r.text, u'日本')
        # No charset: latin-1; unknown charset: latin-1.
        self.assertEqual(response(u'\xe9', u'Content-type: text/html').text,
                         u'\xe9')
        self.assertEqual(response(u'\xe9', u'Content-type: text/html; '
                                  u'charset=nonsense').text, u'\xe9')

    def test_forms(self):
        forms = response(PAGE).forms()
        self.assertEqual(len(forms), 2)
        self.assertEqual(forms[0]['action'], '../subscribe/x')
        self.assertEqual(forms[0]['method'], 'post')
        self.assertEqual(forms[0]['fields'], {
            'email': u'', 'fullname': u'J\xfcrgen & Co', 'pw': u'',
            'digest': u'0', 'a': u'on', 'csrf_token': u'abc123',
            'language': u'en', 'first': u'One', 't': u'line 1\nline 2'})
        self.assertEqual(forms[1]['method'], 'get')
        self.assertEqual(forms[1]['fields'], {'other': u'1'})

    def test_entities_in_textarea_and_valueless_option(self):
        page = (u'<form><textarea name="t">a &lt; b &amp; c &#233; &#xe9; '
                u'&bogus; &quot;</textarea>'
                u'<select name="s"><option>x &amp; y &eacute;</select></form>')
        fields = response(page).forms()[0]['fields']
        self.assertEqual(fields['t'], u'a < b & c \xe9 \xe9 &bogus; "')
        self.assertEqual(fields['s'], u'x & y \xe9')

    def test_textarea_drops_one_leading_newline(self):
        for page, expect in ((u'<form><textarea name="t">\nx\n</textarea>',
                              u'x\n'),
                             (u'<form><textarea name="t">\r\n\nx</textarea>',
                              u'\nx'),
                             (u'<form><textarea name="t">x</textarea>',
                              u'x')):
            self.assertEqual(response(page).forms()[0]['fields']['t'], expect)

    def test_pairs(self):
        page = (u'<form><input name="h" type=hidden value="1">'
                u'<input type=checkbox name="c" value="a" checked>'
                u'<input type=checkbox name="c" value="b">'
                u'<input type=checkbox name="c" value="d" checked>'
                u'<input type=radio name="r" value="x"><input type=radio '
                u'name="r" value="y" checked>'
                u'<input value="unnamed"><input type=submit name="go">'
                u'<select name="m" multiple><option>1<option selected>2'
                u'<option value="3" selected>z</select>'
                u'<select name="one"><option>p<option selected>q'
                u'<option selected>r</select>'
                u'<textarea name="t">\nhello</textarea></form>')
        form = response(page).forms()[0]
        self.assertEqual(form['pairs'], [
            ('h', '1'), ('c', 'a'), ('c', 'd'), ('r', 'y'), ('m', '2'),
            ('m', '3'), ('one', 'q'), ('t', 'hello')])
        self.assertEqual(form['fields']['c'], 'd')
        self.assertEqual(form['fields']['m'], '2')

    def test_csrf_token(self):
        self.assertEqual(response(PAGE).csrf_token(), 'abc123')
        self.assertIsNone(response(u'<form><input name="x"></form>')
                          .csrf_token())

    def test_golden_text_masks_cookies_and_prefixes_status(self):
        r = Response(b'Set-Cookie: l+admin=0123abcd; Path=/m/\n'
                     b'Content-type: text/plain\n\nhi\n')
        self.assertEqual(
            r.golden_text(),
            u'Status: 200\nSet-Cookie: l+admin=<TOKEN>; Path=/m/\n'
            u'Content-Type: text/plain\n\nhi\n'.replace(
                u'Content-Type', u'Content-type'))


if __name__ == '__main__':
    unittest.main()
