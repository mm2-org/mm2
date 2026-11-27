# -*- coding: utf-8 -*-
"""Mailman.Cgi.Form in process: the form data of a CGI request, read as
bytes and decoded with the charset of the page that produced the form.

Browsers send a form in the charset of its page, and treat us-ascii and
iso-8859-1 pages as windows-1252: the bytes that the charset does not
decode must come back exactly (surrogate escapes), because typed passwords
are stored and compared as those bytes, as Python 2 had them.
"""
from __future__ import print_function

import io
import time
import unittest

from unit.base import UnitTestCase



def environ(method='POST', query=None, ctype=None, length=None):
    env = {'REQUEST_METHOD': method}
    if query is not None:
        env['QUERY_STRING'] = query
    if ctype is not None:
        env['CONTENT_TYPE'] = ctype
    if length is not None:
        env['CONTENT_LENGTH'] = str(length)
    def getenv(name):
        value = env.get(name)
        if value is not None:
            value = value.encode('latin-1')
        return value
    return getenv



class FormTestCase(UnitTestCase):
    def setUp(self):
        UnitTestCase.setUp(self)
        from Mailman.Cgi import Form
        from Mailman import Utils
        self.Form = Form
        self.Utils = Utils

    def post(self, body, ctype='application/x-www-form-urlencoded',
             query=None, **kws):
        return self.Form.FieldStorage(
            fp=io.BytesIO(body),
            getenv=environ('POST', query, ctype, len(body)), **kws)

    def get(self, query, **kws):
        return self.Form.FieldStorage(fp=io.BytesIO(b''),
                                      getenv=environ('GET', query), **kws)



class DecodingTest(FormTestCase):
    def test_charset_of_the_page(self):
        form = self.post(b'fullname=J%FCrgen&pw=caf%E9')
        # Until the script knows the language: ASCII, the other bytes as
        # surrogate escapes.
        self.assertEqual(form.getfirst('fullname'), 'J\udcfcrgen')
        form.set_charset('iso-8859-1')
        self.assertEqual(form.getfirst('fullname'), 'J\xfcrgen')
        form.set_charset('utf-8')
        self.assertEqual(form.getfirst('fullname'), 'J\udcfcrgen')

    def test_windows_1252_bytes_from_an_english_page(self):
        # The euro sign of windows-1252 (0x80) on a us-ascii page.
        form = self.post(b'pw=%80uro%E9')
        form.set_charset('us-ascii')
        pw = form.getfirst('pw')
        self.assertEqual(pw, '\udc80uro\udce9')
        self.assertEqual(form.bytes_of(pw), b'\x80uro\xe9')
        self.assertEqual(form.stored(pw), '\udc80uro\udce9')
        self.assertEqual(self.Utils.sha_new(form.stored(pw)).hexdigest(),
                         self.Utils.sha_new(b'\x80uro\xe9').hexdigest())

    def test_stored_form_from_a_latin_1_page(self):
        form = self.post(b'pw=caf%E9', charset='iso-8859-1')
        self.assertEqual(form.getfirst('pw'), 'caf\xe9')
        self.assertEqual(form.stored(form.getfirst('pw')), 'caf\udce9')

    def test_canonstr_decodes_the_bytes_as_python_2(self):
        # canonstr() of the bytes: ISO-8859-1 for an English list, where
        # the text would have a surrogate escape.
        form = self.post(b'name=Jos%E9+%26amp%3B', charset='us-ascii')
        self.assertEqual(form.canonstr(form.getfirst('name'), 'en'),
                         'Jos\xe9 &')
        form = self.post(b'name=%E3%81%93', charset='utf-8')
        self.assertEqual(form.canonstr(form.getfirst('name'), 'ja'),
                         'こ')

    def test_names_are_decoded_too(self):
        form = self.post(b'caf%E9_realname=x', charset='iso-8859-1')
        self.assertEqual(form.keys(), ['caf\xe9_realname'])
        self.assertIn('caf\xe9_realname', form)
        self.assertEqual(form.getfirst('caf\xe9_realname'), 'x')
        self.assertNotIn('caf€_realname', form)



class FieldsTest(FormTestCase):
    def test_get_and_head_read_the_query_string(self):
        for method in ('GET', 'HEAD'):
            form = self.Form.FieldStorage(
                fp=io.BytesIO(b'ignored=1'),
                getenv=environ(method, 'language=de&x=1&x=2'))
            self.assertEqual(form.keys(), ['language', 'x'])
            self.assertEqual(form.getvalue('x'), ['1', '2'])
            self.assertEqual(form.getfirst('x'), '1')
            self.assertEqual(form.getlist('language'), ['de'])
            self.assertEqual(form['language'].value, 'de')
            self.assertEqual([f.value for f in form['x']], ['1', '2'])

    def test_post_adds_the_query_string(self):
        form = self.post(b'a=1', query='VARHELP=general/x')
        self.assertEqual(form.keys(), ['a', 'VARHELP'])

    def test_blank_values(self):
        form = self.post(b'a=&b=1')
        self.assertEqual(form.keys(), ['b'])
        self.assertIsNone(form.getfirst('a'))
        form = self.post(b'a=&b=1', keep_blank_values=1)
        self.assertEqual(form.getfirst('a'), '')
        self.assertEqual(form.getfirst('nothere', 'default'), 'default')
        self.assertEqual(form.getlist('nothere'), [])
        self.assertRaises(KeyError, form.__getitem__, 'nothere')

    def test_other_content_types_have_no_fields(self):
        form = self.post(b'a=1', ctype='text/plain')
        for call in (form.keys, lambda: 'a' in form,
                     lambda: form.getfirst('a')):
            self.assertRaises(TypeError, call)

    def test_multipart(self):
        body = (b'--XyZ\r\n'
                b'Content-Disposition: form-data; name="subscribees"\r\n'
                b'\r\n'
                b'J\xfcrgen <j@example.com>\r\n'
                b'--XyZ\r\n'
                b'Content-Disposition: form-data; name="subscribees_upload";'
                b' filename="list.txt"\r\n'
                b'Content-Type: text/plain\r\n'
                b'\r\n'
                b'a@example.com\r\nb@example.com\r\n\r\n'
                b'--XyZ\r\n'
                b'Content-Disposition: form-data; name="empty"\r\n'
                b'\r\n'
                b'\r\n'
                b'--XyZ--\r\n')
        form = self.post(body, ctype='multipart/form-data; boundary=XyZ',
                         query='letter=a', charset='iso-8859-1')
        self.assertEqual(form.keys(), ['letter', 'subscribees',
                                       'subscribees_upload', 'empty'])
        self.assertEqual(form.getfirst('subscribees'),
                         'J\xfcrgen <j@example.com>')
        upload = form['subscribees_upload']
        self.assertEqual(upload.filename, 'list.txt')
        self.assertEqual(upload.value,
                         'a@example.com\r\nb@example.com\r\n')
        # Blank parts are kept, as cgi.FieldStorage kept them.
        self.assertEqual(form.getfirst('empty'), '')
        self.assertIsNone(form['subscribees'].filename)



class PythonTwoSplittingTest(FormTestCase):
    """What Python 2's urlparse.parse_qsl() and cgi.FieldStorage gave,
    checked without the running Python's parse_qsl()."""

    def test_query_string(self):
        parse = self.Form._parse_qs
        qs = b'a=1;b=2&c&d=&=e&f=g=h&a+b=%41+%zz&x=%&r=caf\xe9&&'
        self.assertEqual(parse(qs, True), [
            (b'a', b'1;b=2', None), (b'c', b'', None), (b'd', b'', None),
            (b'', b'e', None), (b'f', b'g=h', None),
            (b'a b', b'A %zz', None), (b'x', b'%', None),
            (b'r', b'caf\xe9', None)])
        self.assertEqual(parse(qs, False), [
            (b'a', b'1;b=2', None), (b'', b'e', None),
            (b'f', b'g=h', None), (b'a b', b'A %zz', None),
            (b'x', b'%', None), (b'r', b'caf\xe9', None)])

    def test_raw_8bit_query_string(self):
        form = self.get('name=J\xfcrgen', charset='iso-8859-1')
        self.assertEqual(form.getfirst('name'), 'J\xfcrgen')

    def multipart(self, *parts, **kws):
        body = b''.join(b'--B\r\n' + p + b'\r\n' for p in parts)
        return self.post(body + b'--B--\r\n',
                         ctype='multipart/form-data; boundary=B', **kws)

    def test_raw_non_ascii_file_name(self):
        # Browsers send the file name in the charset of the page, raw.
        name = u'\u0443\u0447\u0430\u0441\u0442\u043d\u0438\u043a\u0438'
        name += u'.txt'
        form = self.multipart(
            b'Content-Disposition: form-data; name="subscribees_upload"; '
            b'filename="' + name.encode('utf-8') + b'"\r\n'
            b'Content-Type: text/plain\r\n\r\na@example.com',
            charset='utf-8')
        field = form['subscribees_upload']
        self.assertEqual(field.filename, name)
        self.assertEqual(field.value, 'a@example.com')

    def test_raw_8bit_field_name_and_rfc2231_parameter(self):
        form = self.multipart(
            b'Content-Disposition: form-data; name="caf\xe9_realname"\r\n'
            b'\r\nx',
            b'Content-Disposition: form-data; name*=utf-8\'\'%C3%A9; '
            b'name="plain"\r\n\r\ny',
            b'Content-Disposition: form-data; name="q\\"uote"\r\n\r\nz',
            charset='iso-8859-1')
        self.assertEqual(form.keys(), ['caf\xe9_realname', 'plain',
                                       'q"uote'])
        self.assertEqual(form.getfirst('caf\xe9_realname'), 'x')

    def test_part_bodies_are_raw(self):
        # Content-Transfer-Encoding and nested types are not interpreted.
        nested = (b'Content-Type: text/plain\r\n\r\nhello\r\n')
        form = self.multipart(
            b'Content-Disposition: form-data; name="b64"\r\n'
            b'Content-Transfer-Encoding: base64\r\n\r\naGVsbG8=',
            b'Content-Disposition: form-data; name="msg"\r\n'
            b'Content-Type: message/rfc822\r\n\r\n' + nested,
            b'Content-Disposition: form-data; name="mixed"\r\n'
            b'Content-Type: multipart/mixed; boundary=C\r\n\r\n'
            b'--C\r\n\r\none\r\n--C--',
            b'Content-Type: text/plain\r\n\r\nno name')
        self.assertEqual(form.keys(), ['b64', 'msg', 'mixed'])
        self.assertEqual(form.getfirst('b64'), 'aGVsbG8=')
        self.assertEqual(form.getfirst('msg'), nested.decode('ascii'))
        self.assertEqual(form.getfirst('mixed'), '--C\r\n\r\none\r\n--C--')

    def test_invalid_boundary(self):
        self.assertRaises(ValueError, self.post, b'x',
                          ctype='multipart/form-data; boundary=" "')

    def test_many_fields(self):
        # keys() runs before the authentication: it must not be quadratic.
        n = 200000
        body = b'&'.join(b'f%d=%d' % (i, i) for i in range(n))
        start = time.time()
        form = self.post(body)
        keys = form.keys()
        self.assertIn('f199999', form)
        self.assertEqual(form.getfirst('f123456'), '123456')
        self.assertEqual(len(keys), n)
        self.assertLess(time.time() - start, 10)


if __name__ == '__main__':
    unittest.main()
