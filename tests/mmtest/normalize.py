"""Normalise volatile output so it can be compared with golden files.

normalize_text(s)     mask paths, dates, version, cookies, message ids
normalize_html(s)     normalize_text plus session tokens and blank runs
normalize_archive_html(s)  normalize_html plus pipermail's volatile values
normalize_message(b)  render a raw RFC 822 message as stable text

Substitutions in normalize_text are applied in this order (confirmation
cookies are handled before other 40-hex strings, which CONFIRM could
never match otherwise; only the remaining 40-hex strings become <HEX40>):

    MMTEST_PREFIX paths -> <PREFIX>      RFC 2822 dates       -> <DATE>
    asctime and ISO dates -> <DATE>      Mailman VERSION      -> <VERSION>
    cookies in confirm URLs/subjects/addresses -> <CONFIRM>
    other 40-hex strings -> <HEX40>      <local@host> message ids -> <MSGID>
    trailing whitespace stripped (not by normalize_message: see below),
    line endings are \\n

In text only Mailman's own <mailman.N.TS.RAND.list@host> Message-ID form
becomes <MSGID>, so real addresses such as <user100@example.com> survive.
In normalize_message, every <id> in in-reply-to and references is <MSGID>.  The
version is parsed (as text) from <PREFIX>/Mailman/Version.py; prefix and
version replacement are skipped when MMTEST_PREFIX is unset or the file is
missing.

normalize_message headers: names are lower-cased, values unfolded, white
space collapsed, RFC 2047 words decoded (own decoder: several words, mixed
text, unknown charsets fall back to 'replace').  The values of these
headers are replaced by <VOLATILE>:

    received date resent-date message-id x-message-id-hash
    x-mailman-version x-mailman-copy

A header whose value, as it was sent, holds RFC 2047 words or 8-bit bytes
is followed by the line "name (raw): value" with that value, unfolded and
with the boundary masked, so that a header sent unencoded or in another
charset is a difference; a byte outside ASCII there is written \\xNN.

The header lines are sorted by name; headers of the same name keep their
order.  Mailman adds several headers (the List-* ones, and From:,
Reply-To: and others when it rewrites them) by walking a dict, so on
Python 2 their order follows the string hashes and on Python 3 the
insertion order: neither is behaviour a golden should pin.  For the same
reason the topic names of X-Topics:, which Tagger joins from a dict with
newline-tab, are sorted.

MIME boundary values become <BOUNDARY>.  Every non-multipart part follows as
"--- part N type charset" and its decoded payload; a message/rfc822 part is
preceded by "--- embedded message" and the inner message's headers, rendered
the same way.  MIME preamble and epilogue text is not rendered.

A part whose main type is not text (and not multipart or message) is not
rendered with its payload: the part line is followed by the single line
"<binary N bytes sha1=HEX>", N being the length and HEX the SHA-1 of the
decoded payload, so a change is still detected (the 40-hex mask skips the
value after "sha1=").

normalize_archive_html (pipermail pages) additionally masks the value of
"<b>Archived on:</b> <i>...</i>" as <DATE> (it is the time the page was
written, in a format normalize_text does not know) and the size in the
index's download link, "[ Text 899 bytes ]" / "[ Text 1 KB ]" /
"[ Text 2 MB ]" -> "[ Text <SIZE> ]" (also "[ Gzip'd Text ... ]"; the mbox
text holds arrival times).

normalize_html sorts the attributes of every tag, after its masks, keeping
the white space between them where it was (sort_attributes(s) does only
that, for callers that apply masks of their own first): htmlformat.py
writes a tag's attributes from a dict, so their order is that of the dict
(see the header order above).
A tag whose attributes are not all of the forms name, name=value,
name="value" and name='value' is left alone.

normalize_message keeps trailing spaces and tabs, as \\x20 and \\x09
(git's whitespace check rejects them in a golden), so that a signature
separator "-- " that lost its space, or format=flowed text, is a
difference.

Every normalised text (normalize_text, hence also normalize_message) has C0
control characters other than newline and tab, and DEL, written as \\xNN
(lower-case hex), so a golden file never holds raw control bytes.  To keep
this injective, every backslash is first written as two backslashes: U+0001
gives the text ``\\x01``, a literal backslash followed by x01 gives
``\\\\x01`` and a backslash followed by U+0001 gives ``\\\\\\x01``.
"""
import base64
import binascii
import codecs
import email
import hashlib
import os
import re

from mmtest.compat import PY2, text_type

VOLATILE_HEADERS = frozenset([
    'received', 'date', 'resent-date', 'message-id', 'x-message-id-hash',
    'x-mailman-version', 'x-mailman-copy'])

_MON = r'(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)'
_DAY = r'(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun)'
_RFC2822 = re.compile(
    r'(?:' + _DAY + r', +)?\d{1,2} ' + _MON + r' \d{2,4} \d\d:\d\d'
    r'(?::\d\d)?(?: +[+-]\d{4})?(?: +\([A-Za-z]+\))?')
_ASCTIME = re.compile(
    _DAY + r' ' + _MON + r' [ \d]\d \d\d:\d\d:\d\d \d{4}')
_ISO = re.compile(
    r'\d{4}-\d\d-\d\d(?:[T ]\d\d:\d\d(?::\d\d(?:[.,]\d+)?)?'
    r'(?:Z|[+-]\d\d:?\d\d)?)?')
_CONFIRM = re.compile(
    r'(confirm\S{0,60}?[/+=]|confirm[ \t]+)[0-9a-fA-F]{40}(?![0-9a-fA-F])',
    re.I)
_HEX40 = re.compile(
    r'(?<!sha1=)(?<![0-9a-fA-F])[0-9a-fA-F]{40}(?![0-9a-fA-F])')
_MSGID = re.compile(r'<mailman\.\d+\.\d+\.[^<>\s@]*@[^<>\s]+>')
_ANY_ID = re.compile(r'<[^<>\s]+>')
_TRAILING = re.compile(r'[ \t\f\v]+$', re.M)
_CONTROL = re.compile(u'[\x00-\x08\x0b-\x1f\x7f]')
# A byte outside ASCII kept as a surrogate escape (raw header values).
_RAW_BYTE = re.compile(u'[\udc80-\udcff]')



def _text(s):
    if isinstance(s, text_type):
        return s
    return s.decode('utf-8', 'replace')



def _prefix():
    return os.environ.get('MMTEST_PREFIX', '').rstrip('/')



def _version(prefix):
    path = os.path.join(prefix, 'Mailman', 'Version.py')
    try:
        with open(path, 'rb') as fp:
            data = fp.read().decode('utf-8', 'replace')
    except (IOError, OSError):
        return None
    m = re.search(r'^VERSION\s*=\s*[\'"]([^\'"]+)[\'"]', data, re.M)
    return m and m.group(1)



def normalize_text(s, strip=True):
    s = _text(s).replace('\r\n', '\n').replace('\r', '\n')
    prefix = _prefix()
    if prefix:
        s = s.replace(prefix, '<PREFIX>')
    s = _RFC2822.sub('<DATE>', s)
    s = _ASCTIME.sub('<DATE>', s)
    s = _ISO.sub('<DATE>', s)
    if prefix:
        version = _version(prefix)
        if version:
            s = re.sub(r'(?<![\w.])' + re.escape(version) + r'(?![\w])',
                       '<VERSION>', s)
    s = _CONFIRM.sub(lambda m: m.group(1) + '<CONFIRM>', s)
    s = _HEX40.sub('<HEX40>', s)
    s = _MSGID.sub('<MSGID>', s)
    if strip:
        s = _TRAILING.sub('', s)
    s = s.replace(u'\\', u'\\\\')
    if not strip:
        s = _TRAILING.sub(lambda m: u''.join(
            u'\\x%02x' % ord(c) if c in u' \t' else c
            for c in m.group(0)), s)
    s = _RAW_BYTE.sub(lambda m: u'\\x%02x' % (ord(m.group(0)) - 0xdc00), s)
    return _CONTROL.sub(lambda m: u'\\x%02x' % ord(m.group(0)), s)


_TAG = re.compile(r'<([A-Za-z][\w:-]*)((?:\s+[^\s<>=/"\']+'
                  r'(?:\s*=\s*(?:"[^"]*"|\'[^\']*\'|[^\s"\'<>]+))?)+)'
                  r'(\s*/?)>')
_ATTR = re.compile(r'(\s+)([^\s<>=/"\']+(?:\s*=\s*(?:"[^"]*"|\'[^\']*\'|'
                   r'[^\s"\'<>]+))?)')



def _sort_attributes(m):
    attrs = m.group(2)
    pairs = _ATTR.findall(attrs)
    if len(pairs) < 2 or ''.join(a + b for a, b in pairs) != attrs:
        return m.group(0)
    names = sorted((b for a, b in pairs), key=lambda b: b.lower())
    return u'<%s%s%s>' % (m.group(1), u''.join(
        a + b for (a, _), b in zip(pairs, names)), m.group(3))



def sort_attributes(s):
    """The attributes of every tag in s sorted (see the module docstring).
    It comes after every mask, which may expect the order Mailman writes:
    normalize_html(s, sort=False) leaves it to the caller."""
    return _TAG.sub(_sort_attributes, s)



def normalize_html(s, sort=True):
    s = normalize_text(s)
    s = re.sub(r'(?i)(set-cookie:\s*[^=\s;]+=)[^;\s]*', r'\1<TOKEN>', s)
    s = re.sub(r'(?i)(csrf_token\W{1,6}(?:value\W{1,6})?)[^"\'\s<>&;]+',
               r'\1<TOKEN>', s)
    s = re.sub(r'\n{3,}', '\n\n', s)
    return sort_attributes(s) if sort else s


_ARCHIVED_ON = re.compile(r'(<b>Archived on:</b> <i>)[^<]*')
_TEXT_SIZE = re.compile(
    r"(\[ (?:Gzip'd )?Text )\d+ (?:bytes|KB|MB)( \])")



def normalize_archive_html(s):
    s = _ARCHIVED_ON.sub(r'\1<DATE>', _text(s))
    s = _TEXT_SIZE.sub(r'\1<SIZE>\2', s)
    return normalize_html(s)


_ECRE = re.compile(r'=\?([^?\s]+)\?([qQbB])\?([^?\s]*)\?=')


_NON_TEXT_CODECS = frozenset([
    'base64', 'bz2', 'hex', 'quopri', 'rot-13', 'rot13', 'string-escape',
    'uu', 'zlib'])



def _decode_bytes(data, charset):
    try:
        info = codecs.lookup(charset or 'utf-8')
        if (getattr(info, '_is_text_encoding', True) is False or
                info.name in _NON_TEXT_CODECS):
            raise LookupError(charset)
        result = data.decode(info.name, 'replace')
        if not isinstance(result, text_type):
            # e.g. py2 string-escape
            raise LookupError(charset)
        return result
    except Exception:
        return data.decode('utf-8', 'replace')



def _decode_word(charset, enc, payload):
    try:
        if enc.lower() == 'b':
            payload += '=' * (-len(payload) % 4)
            data = base64.b64decode(payload.encode('ascii'))
        else:
            payload = payload.replace('_', ' ')
            data = re.sub(
                r'=([0-9A-Fa-f]{2})',
                lambda m: binascii.unhexlify(m.group(1).encode('ascii'))
                .decode('latin-1'), payload).encode('latin-1')
    except (binascii.Error, TypeError, ValueError, UnicodeError):
        return None
    return _decode_bytes(data, charset)



def decode_rfc2047(value):
    """Decode RFC 2047 words in text; never raises."""
    out = []
    pieces = _ECRE.split(value)
    last_encoded = False
    for i in range(0, len(pieces), 4):
        plain = pieces[i]
        if not (last_encoded and not plain.strip()):
            out.append(plain)
        if i + 3 < len(pieces):
            word = _decode_word(*pieces[i + 1:i + 4])
            if word is None:
                word = '=?%s?%s?%s?=' % tuple(pieces[i + 1:i + 4])
            out.append(word)
            last_encoded = True
        else:
            last_encoded = False
    return ''.join(out)



def _header_text(value):
    if not isinstance(value, (bytes, text_type)):
        value = str(value)
    if isinstance(value, text_type):
        if PY2:
            value = value.encode('utf-8')
        else:
            value = value.encode('utf-8', 'surrogateescape')
    return value.decode('utf-8', 'replace')



def _part_text(part):
    data = part.get_payload(decode=True)
    if data is None:
        return u''
    if isinstance(data, text_type):
        return data
    return _decode_bytes(data, part.get_content_charset())



def _raw_header(value):
    # The value as the bytes it was sent as, those outside ASCII as
    # surrogate escapes (written \xNN by normalize_text).
    if not isinstance(value, (bytes, text_type)):
        value = str(value)
    if isinstance(value, text_type):
        value = value.encode('utf-8', 'surrogateescape')
    return value.decode('ascii', 'surrogateescape')



def _header_value(name, value, decode):
    value = value.replace('\r', '\n')
    value = re.sub(r'(?i)(boundary\s*=\s*)("[^"]*"|[^\s;]+)',
                   r'\1<BOUNDARY>', value)
    if name == 'x-topics':
        value = u'\n'.join(sorted(t.strip() for t in value.split('\n')))
    if decode:
        value = decode_rfc2047(value)
    value = ' '.join(value.split())
    if name in ('in-reply-to', 'references'):
        value = _ANY_ID.sub('<MSGID>', value)
    return value



def _header_lines(msg):
    lines = []
    # raw_items (py3) keeps 8-bit header bytes as surrogate escapes.
    for name, value in getattr(msg, 'raw_items', msg.items)():
        name = name.lower()
        if name in VOLATILE_HEADERS:
            lines.append((name, u'%s: <VOLATILE>' % name))
            continue
        lines.append((name, u'%s: %s' % (
            name, _header_value(name, _header_text(value), True))))
        if PY2:
            continue
        raw = _header_value(name, _raw_header(value), False)
        if _ECRE.search(raw) or _RAW_BYTE.search(raw):
            lines.append((name, u'%s (raw): %s' % (name, raw)))
    # sorted() is stable: headers of the same name keep their order.
    return [line for name, line in sorted(lines, key=lambda nl: nl[0])]



def normalize_message(raw):
    if PY2:
        msg = email.message_from_string(raw)
    else:
        msg = email.message_from_bytes(raw)
    lines = _header_lines(msg)
    n = 0
    for part in msg.walk():
        if part.get_content_type() == 'message/rfc822' and \
                part.is_multipart():
            lines.append(u'--- embedded message')
            lines.extend(_header_lines(part.get_payload(0)))
        if part.is_multipart():
            continue
        n += 1
        lines.append(u'--- part %d %s %s' % (
            n, part.get_content_type(), part.get_content_charset() or '-'))
        if part.get_content_maintype() in ('text', 'message'):
            lines.extend(
                _part_text(part).replace('\r\n', '\n').split('\n'))
        else:
            data = part.get_payload(decode=True) or b''
            lines.append(u'<binary %d bytes sha1=%s>' % (
                len(data), hashlib.sha1(data).hexdigest()))
    return normalize_text(u'\n'.join(lines), strip=False)
