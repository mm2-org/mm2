"""CGIMixin: run Mailman's CGI scripts through scripts/driver, as a web
server would, and look at the answer.

Use together with MailmanTestCase (it needs ``self.env`` and ``run_cmd``).
Mailman is only run in subprocesses; nothing here imports it.

``request`` builds a CGI/1.1 environment, runs ``scripts/driver <script>``
and parses the output into a ``Response``.  GET parameters go in
QUERY_STRING; POST parameters are an application/x-www-form-urlencoded body
on stdin.  ``params`` is a list of (name, value) pairs (text or bytes;
text is sent as UTF-8), ``cookies`` a dict sent as HTTP_COOKIE.

``Response.forms()`` parses the page with the standard library HTML parser
and returns, for every <form>, ``{'action', 'method', 'fields'}`` where
``fields`` maps each field name to the value a browser would submit if the
user changed nothing: text-like inputs their value, checkboxes and radio
buttons the value of a checked one (a missing "value" is "on"), selects the
selected option (the first one when none is marked; the first selected one
of a multiple select), textareas their text.  Submit/reset/button/image
inputs and fields without a name are not included.  When several fields
share a name, the last one wins (a multiple select keeps its first
selected option); each form also has ``pairs``, the ordered (name, value)
list a browser would submit for the untouched form (all checked boxes, all
selected options of a multiple select; submit buttons excluded), which
``request(params=...)`` accepts as it is.  A leading newline right after
<textarea> is dropped, as browsers do, and entities are decoded.

``assert_page_golden(name, response)`` compares a page with
tests/golden/cgi/<name>.txt: the status line, the headers (Set-Cookie
tokens masked by normalize_html), a blank line and the normalised body.
``mask=`` is a list of (regex, replacement) applied, in order, to that final
text for values the normaliser does not mask; keep them narrow and say in
the test what they hide.
"""
from __future__ import print_function

import re

from mmtest import env
from mmtest.compat import PY2, to_bytes, to_text
from mmtest.golden import assert_golden
from mmtest.normalize import normalize_html, sort_attributes

if PY2:
    from HTMLParser import HTMLParser
    from urllib import urlencode
    from htmlentitydefs import name2codepoint
    _chr = unichr  # noqa: F821
else:
    from html.parser import HTMLParser
    from urllib.parse import urlencode
    from html.entities import name2codepoint
    _chr = chr

SERVER_NAME = 'localhost.localdomain'



class _FormParser(HTMLParser):
    """Collects forms.  Python 2's HTMLParser reports character and entity
    references separately (handle_charref/handle_entityref); Python 3 with
    convert_charrefs (the default) puts them into handle_data already
    decoded.  Both end up as the same text here."""
    _NO_VALUE = ('submit', 'reset', 'button', 'image')

    def __init__(self):
        HTMLParser.__init__(self)
        self.forms = []
        self._form = None
        # [name, multiple, [(value, selected)]]
        self._select = None
        # [value, selected, text]
        self._option = None
        # [name, [text]]
        self._textarea = None

    def _add(self, name, value):
        self._form['fields'][name] = value
        self._form['pairs'].append((name, value))

    def handle_starttag(self, tag, attrs):
        a = dict((k, v if v is not None else u'') for k, v in attrs)
        if tag == 'form':
            self._form = {'action': a.get('action'),
                          'method': (a.get('method') or 'get').lower(),
                          'fields': {}, 'pairs': []}
            self.forms.append(self._form)
        elif self._form is None:
            return
        elif tag == 'input' and a.get('name'):
            kind = (a.get('type') or 'text').lower()
            if kind in self._NO_VALUE:
                return
            if kind in ('checkbox', 'radio'):
                if 'checked' in a:
                    self._add(a['name'], a.get('value', u'on'))
            else:
                self._add(a['name'], a.get('value', u''))
        elif tag == 'select' and a.get('name'):
            self._select = [a['name'], 'multiple' in a, []]
        elif tag == 'option' and self._select is not None:
            self._end_option()
            self._option = [a.get('value'), 'selected' in a, []]
        elif tag == 'textarea' and a.get('name'):
            self._textarea = [a['name'], []]

    def handle_data(self, data):
        if self._option is not None:
            self._option[2].append(data)
        elif self._textarea is not None:
            self._textarea[1].append(data)

    def handle_charref(self, name):
        try:
            if name[:1] in ('x', 'X'):
                text = _chr(int(name[1:], 16))
            else:
                text = _chr(int(name))
        except (ValueError, OverflowError):
            text = u'&#%s;' % name
        self.handle_data(text)

    def handle_entityref(self, name):
        if name in name2codepoint:
            self.handle_data(_chr(name2codepoint[name]))
        else:
            self.handle_data(u'&%s;' % name)

    def handle_endtag(self, tag):
        if tag == 'option':
            self._end_option()
        elif tag == 'select' and self._select is not None:
            self._end_option()
            name, multiple, options = self._select
            self._select = None
            chosen = [v for v, sel in options if sel]
            if not chosen and options and not multiple:
                chosen = [options[0][0]]
            if not multiple:
                chosen = chosen[:1]
            for value in chosen:
                self._add(name, value)
            if chosen:
                self._form['fields'][name] = chosen[0]
        elif tag == 'textarea' and self._textarea is not None:
            name, parts = self._textarea
            self._textarea = None
            text = u''.join(parts)
            # A browser drops one newline right after <textarea>.
            if text.startswith(u'\r\n'):
                text = text[2:]
            elif text.startswith(u'\n'):
                text = text[1:]
            self._add(name, text)
        elif tag == 'form':
            self._form = None

    def _end_option(self):
        if self._option is not None:
            value, selected, text = self._option
            if value is None:
                value = u' '.join(u''.join(text).split())
            self._select[2].append((value, selected))
            self._option = None



class Response(object):
    def __init__(self, out_bytes):
        head, sep, body = self._split(out_bytes)
        self.body = body
        self.headers = []
        for line in head.splitlines():
            line = to_text(line, 'latin-1')
            if ':' in line:
                name, value = line.split(':', 1)
                self.headers.append((name.strip(), value.strip()))
        self.status = 200
        status = self.header('Status')
        if status:
            self.status = int(status.split()[0])
        self.cookies = {}
        for name, value in self.headers:
            if name.lower() == 'set-cookie':
                pair = value.split(';', 1)[0]
                if '=' in pair:
                    k, v = pair.split('=', 1)
                    self.cookies[k.strip()] = v.strip()

    @staticmethod
    def _split(data):
        m = re.search(b'\r?\n\r?\n', data)
        if not m:
            return data, b'', b''
        return data[:m.start()], data[m.start():m.end()], data[m.end():]

    def header(self, name):
        """Value of the first header called ``name`` (any case), or None."""
        for key, value in self.headers:
            if key.lower() == name.lower():
                return value
        return None

    @property
    def text(self):
        charset = 'latin-1'
        m = re.search(r'charset=["\']?([^\s;"\']+)',
                      self.header('Content-Type') or '', re.I)
        if m:
            charset = m.group(1)
        try:
            return self.body.decode(charset)
        except (LookupError, UnicodeDecodeError):
            return self.body.decode('latin-1')

    def forms(self):
        parser = _FormParser()
        parser.feed(self.text)
        parser.close()
        return parser.forms

    def csrf_token(self):
        """Value of the first csrf_token field of the page, or None."""
        for form in self.forms():
            if 'csrf_token' in form['fields']:
                return form['fields']['csrf_token']
        return None

    def golden_text(self, sort=True):
        """The response as the goldens hold it; with sort false the
        attributes of the tags are left in Mailman's order, for masks that
        expect it (then mmtest.normalize.sort_attributes() follows)."""
        head = u''.join(u'%s: %s\n' % h for h in self.headers)
        return (u'Status: %d\n' % self.status + normalize_html(head, sort) +
                u'\n' + normalize_html(self.text, sort))



class CGIMixin(object):
    def request(self, script, path='', method='GET', params=None,
                cookies=None, extra_env=None):
        """Run the CGI ``script`` (a module of Mailman.Cgi, e.g. 'listinfo')
        for PATH_INFO ``/<path>``; returns a Response."""
        encoded = urlencode([(to_bytes(k), to_bytes(v))
                             for k, v in params or ()])
        e = dict(self.env)
        for key in ('QUERY_STRING', 'CONTENT_LENGTH', 'CONTENT_TYPE',
                    'HTTP_COOKIE'):
            e.pop(key, None)
        e.update({
            'GATEWAY_INTERFACE': 'CGI/1.1',
            'SERVER_NAME': SERVER_NAME,
            'SERVER_PORT': '80',
            'SCRIPT_NAME': '/mailman/' + script,
            'PATH_INFO': '/' + path,
            'REQUEST_METHOD': method,
            'REMOTE_ADDR': '127.0.0.1',
            'HTTP_HOST': SERVER_NAME,
            'QUERY_STRING': '',
        })
        stdin = None
        if method == 'POST':
            stdin = to_bytes(encoded)
            e['CONTENT_LENGTH'] = str(len(stdin))
            e['CONTENT_TYPE'] = 'application/x-www-form-urlencoded'
        else:
            e['QUERY_STRING'] = encoded
        if cookies:
            e['HTTP_COOKIE'] = '; '.join(
                '%s=%s' % kv for kv in sorted(cookies.items()))
        e.update(extra_env or {})
        res = self.run_cmd([env.script_path('driver'), script], stdin=stdin,
                           env=e)
        self.assertEqual(res.rc, 0, 'driver failed:\n%s' % res.err)
        return Response(res.out_bytes)

    def assert_page_golden(self, name, response, mask=None):
        text = response.golden_text(sort=False)
        for regex, replacement in mask or ():
            text = re.sub(regex, replacement, text)
        assert_golden(self, 'cgi/' + name, sort_attributes(text))

    def admin_login(self, listname, password='adminpw'):
        """Log in to the admin page of the list; returns the cookies."""
        res = self.request('admin', listname, method='POST',
                           params=[('adminpw', password)])
        self.assertEqual(res.status, 200)
        self.assertTrue(res.cookies, 'no cookie after admin login')
        return res.cookies

    def user_login(self, listname, address, password):
        """Log in to the options page of a member; returns the cookies."""
        res = self.request('options', '%s/%s' % (listname, address),
                           method='POST', params=[('password', password)])
        self.assertEqual(res.status, 200)
        self.assertTrue(res.cookies, 'no cookie after user login')
        return res.cookies
