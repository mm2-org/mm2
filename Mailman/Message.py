# Copyright (C) 1998-2018 by the Free Software Foundation, Inc.
# Copyright (C) 2026 The mm2 developers.
#
# This program is free software; you can redistribute it and/or
# modify it under the terms of the GNU General Public License
# as published by the Free Software Foundation; either version 2
# of the License, or (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program; if not, write to the Free Software
# Foundation, Inc., 51 Franklin Street, Fifth Floor, Boston, MA 02110-1301,
# USA.

"""Standard Mailman message object.

This is a subclass of email.message.Message but provides a slightly extended
interface which is more convenient for use inside Mailman.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from io import StringIO
from typing import IO, TYPE_CHECKING, Any, TypeVar, overload

import email
import email.errors
import email.generator
import email.message
import email.policy
import email.utils
from email.charset import Charset
from email.header import Header
from email.mime.nonmultipart import MIMENonMultipart


from Mailman import mm_cfg
from Mailman import Utils
from Mailman.SafePickle import Instance, _short
from Mailman.StoredMessage import _Py2Charset, _Py2Header
from Mailman.Logging.Syslog import syslog

if TYPE_CHECKING:
    from _typeshed import SupportsWrite
    from typing_extensions import Self
    from Mailman.MailList import MailList

_T = TypeVar('_T')

COMMASPACE = ', '

# Raw 8-bit bytes in text, as the surrogateescape error handler gives them.
_rawbytes_re = re.compile('([\udc80-\udcff]+)')
# From_ lines in a body, which mangling turns into >From_.
_fromline_re = re.compile('^From ', re.MULTILINE)
# A line break in a header value that does not start a continuation line,
# also at the end of the value, where it would end the headers.
_badnewline_re = re.compile('\r\n(?![ \t])|\r(?![ \n\t])|\n(?![ \t])')
# What Python 2 took for whitespace and line breaks in a byte string.
_WHITESPACE = ' \t\n\r\x0b\x0c'
_linebreak_re = re.compile('\r\n|\r|\n')
_fieldname_re = re.compile('[\041-\176]+:$')



def _surrogates_to_latin1(text: str) -> str:
    # The email package gives the value of an RFC 2231 parameter as text
    # in which a byte is the Latin-1 character of the same number; raw
    # 8-bit bytes in the header come as surrogate escapes instead.
    return _rawbytes_re.sub(
        lambda mo: ''.join([chr(ord(c) - 0xdc00) for c in mo.group()]),
        text)



def _collapse_rfc2231_value(
        value: str | tuple[str | None, str | None, str]) -> str:
    # Python 2.7's email.utils.collapse_rfc2231_value() for a value from
    # Message.get_param(): an RFC 2231 value in a charset that cannot be
    # used (one unknown to Python, or whose name has raw 8-bit bytes) is
    # decoded as ASCII with replacement characters.  The email package's
    # function returns it undecoded, or raises for such a name.
    if not (isinstance(value, tuple) and len(value) == 3):
        return email.utils.unquote(value)
    charset, language, text = value
    # get_param() gives the bytes as the Latin-1 characters of the same
    # numbers
    raw = email.utils.unquote(text).encode('raw-unicode-escape')
    try:
        return str(raw, charset or 'us-ascii', 'replace')
    except (LookupError, UnicodeError):
        return str(raw, 'us-ascii', 'replace')



# value is what get_param() returned: a parameter value or the failobj.
def _rfc2231_latin1(value: Any) -> Any:
    if isinstance(value, tuple) and len(value) == 3:
        charset, language, text = value
        return (charset, language, _surrogates_to_latin1(text))
    return value



class MailmanPolicy(email.policy.Compat32):
    """The compat32 policy, but header values are taken as Python 2 did.

    A value with raw 8-bit bytes stays text with surrogate escapes, not a
    Header in unknown-8bit; and only the whitespace of its first line is
    stripped when parsed.
    """

    def header_source_parse(self, sourcelines: list[str]) -> tuple[str, str]:
        """Return (name, value) of a header as it stands in the source."""
        name, value = sourcelines[0].split(':', 1)
        value = value.lstrip(_WHITESPACE) + ''.join(sourcelines[1:])
        return (name, value.rstrip('\r\n'))

    def header_fetch_parse(self, name: str, value: str) -> str:
        """Return the stored value of a header unchanged."""
        return value

mailman_policy = MailmanPolicy()



def _split_ascii(s: str, firstlen: int, restlen: int, continuation_ws: str,
                 splitchars: str) -> list[str]:
    # Python 2's email.header._split_ascii(), which split long ASCII header
    # values on ';', ',' or whitespace.  Mailman.StoredMessage uses it to write
    # Header objects pickled by Python 2 as Python 2.7 wrote them: check
    # that against tests/unit/test_storage.py when this changes.
    lines = []
    maxlen = firstlen
    for line in _linebreak_re.split(s):
        line = line.lstrip(_WHITESPACE)
        if len(line) < maxlen:
            lines.append(line)
            maxlen = restlen
            continue
        for ch in splitchars:
            if ch in line:
                break
        else:
            lines.append(line)
            maxlen = restlen
            continue
        cre = re.compile(r'%s\s*' % ch, re.ASCII)
        if ch in ';,':
            eol = ch
        else:
            eol = ''
        joiner = eol + ' '
        joinlen = len(joiner)
        wslen = len(continuation_ws.replace('\t', ' ' * 8))
        this: list[str] = []
        linelen = 0
        for part in cre.split(line):
            curlen = linelen + max(0, len(this)-1) * joinlen
            partlen = len(part)
            onfirstline = not lines
            if ch == ' ' and onfirstline and \
                   len(this) == 1 and _fieldname_re.match(this[0]):
                this.append(part)
                linelen += partlen
            elif curlen + partlen > maxlen:
                if this:
                    lines.append(joiner.join(this) + eol)
                if partlen > maxlen and ch != ' ':
                    subl = _split_ascii(part, maxlen, restlen,
                                        continuation_ws, ' ')
                    lines.extend(subl[:-1])
                    this = [subl[-1]]
                else:
                    this = [part]
                linelen = wslen + len(this[-1])
                maxlen = restlen
            else:
                this.append(part)
                linelen += partlen
        if this:
            lines.append(joiner.join(this))
    return lines



def _fold_ascii(name: str, value: str, maxlinelen: int, linesep: str) -> str:
    # What Python 2's Header(value, maxlinelen=maxlinelen,
    # header_name=name).encode() gave for an ASCII value: the value as it
    # is when it fits, else split on ';', ',' or whitespace and joined
    # again as far as the first line's length allows.
    firstlen = maxlinelen - len(name) - 2
    restlen = maxlinelen - 1
    if len(value) <= firstlen - 1:
        lines = [value]
    else:
        lines = _split_ascii(value, firstlen - 1, restlen, ' ', ';, ')
    chunks: list[str] = []
    for line in lines:
        if not line:
            continue
        if not chunks:
            chunks.append(line.lstrip(_WHITESPACE))
        elif len(chunks[-1]) + len(line) <= firstlen:
            if chunks[-1].endswith(' '):
                chunks[-1] += line
            else:
                chunks[-1] += ' ' + line
        else:
            chunks.append(line.lstrip(_WHITESPACE))
    return (linesep + ' ').join(chunks)



# Python 2's email.header.Header folded at 76 columns, Python 3's folds
# at 78.
_PY2_MAXLINELEN = 76
_CHARSET_STATE = ('input_charset', 'header_encoding', 'body_encoding',
                  'output_charset', 'input_codec', 'output_codec')
_HEADER_ATTRIBUTES = ('_chunks', '_maxlinelen', '_headerlen',
                      '_continuation_ws')
# Whether Python 3's Header has the attributes py2_header_text() reads:
# None until it is first used.
_header_attributes_ok: bool | None = None



def py2_header_text(h: Header) -> str:
    """Return the text that str() gave in Python 2 of a Header built as h.

    Python 3's Header joins and folds the chunks otherwise, so they are
    encoded with Python 2.7's algorithm (Mailman.StoredMessage._Py2Header), in
    their input codec.  An explicit maxlinelen of 78 cannot be told from
    Python 3's default and is folded at Python 2's 76 too.  This reads
    private attributes of Header; where that fails, Python 3's encode()
    is used and logged.
    """
    global _header_attributes_ok
    if _header_attributes_ok is None:
        _header_attributes_ok = all(hasattr(h, name)
                                    for name in _HEADER_ATTRIBUTES)
        if not _header_attributes_ok:
            syslog('error', 'email.header.Header has not got the attributes '
                   '%s: Header values are written as Python 3 encodes '
                   'them', ', '.join(_HEADER_ATTRIBUTES))
    if not _header_attributes_ok:
        return h.encode()
    if any(str(charset) == 'unknown-8bit' for text, charset in h._chunks):  # type: ignore[attr-defined]
        return h.encode()
    try:
        chunks = []
        for text, charset in h._chunks:  # type: ignore[attr-defined]
            state = {}
            for name in _CHARSET_STATE:
                v = getattr(charset, name)
                state[name] = v.encode('ascii') if type(v) is str else v
            codec = charset.input_codec or 'us-ascii'
            if type(text) is str:
                text = text.encode(codec, 'surrogateescape')
            chunks.append((text, _Py2Charset(
                Instance('email.charset', 'Charset', state))))
        maxlinelen = h._maxlinelen  # type: ignore[attr-defined]
        if maxlinelen == email.header.MAXLINELEN:  # type: ignore[attr-defined]
            maxlinelen = _PY2_MAXLINELEN
        cws = h._continuation_ws  # type: ignore[attr-defined]
        text = _Py2Header(chunks, maxlinelen - h._headerlen,  # type: ignore[attr-defined]
                          maxlinelen - len(cws.replace('\t', ' ' * 8)),
                          cws.encode('ascii')).encode()
        return text.decode('ascii', 'surrogateescape')
    except Exception as e:
        syslog('error', 'Header %s written as Python 3 encodes it: %s: %s',
               _short(h.encode()), e.__class__.__name__, e)
        return h.encode()



class Generator(email.generator.Generator):
    """Generates output from a Message object tree, keeping signatures.

       Headers will by default _not_ be folded in attachments.

       Headers and bodies are written as Python 2's email package wrote
       them: only a long ASCII header value is folded, and bodies keep
       their line ends and raw 8-bit bytes (as surrogate escapes).
    """
    # Attributes of the base class that its stub does not declare.
    _NL: str
    _mangle_from_: bool

    def __init__(self, outfp: SupportsWrite[str], mangle_from_: bool = True,
                 maxheaderlen: int = 78, children_maxheaderlen: int = 0
                 ) -> None:
        email.generator.Generator.__init__(self, outfp,
                mangle_from_=mangle_from_, maxheaderlen=maxheaderlen)
        self.__children_maxheaderlen = children_maxheaderlen

    def clone(self, fp: SupportsWrite[str]) -> Self:
        """Clone this generator with maxheaderlen set for children"""
        return self.__class__(fp, self._mangle_from_,
                self.__children_maxheaderlen, self.__children_maxheaderlen)

    def _write_headers(self, msg: email.message.Message) -> None:
        maxlinelen = self.policy.max_line_length  # type: ignore[union-attr]
        for h, v in msg.raw_items():
            if not isinstance(v, str):
                # A Header object folds itself, to its own line length, as
                # Python 2's Header did: Python 3's joins and folds the
                # chunks otherwise.
                text = py2_header_text(v).replace('\n', self._NL)
            elif not maxlinelen or _rawbytes_re.search(v):
                text = v
            elif v.isascii():
                text = _fold_ascii(h, v, maxlinelen, self._NL)
            else:
                # Text that is not ASCII is encoded, as Python 2 encoded
                # a unicode value: in UTF-8.
                text = Utils.make_header_text(v, 'utf-8', h).encode(
                    linesep=self._NL, maxlinelen=maxlinelen)
            # The check of the email package against values that would
            # start another header, on by default.
            if (getattr(self.policy, 'verify_generated_headers', True)
                    and _badnewline_re.search(text)):
                raise email.errors.HeaderParseError(
                    'header value contains a line break that does not '
                    'start a continuation line: %r' % text)
            self.write('%s: %s%s' % (h, text, self._NL))
        # A blank line always separates headers from body
        self.write(self._NL)

    def _handle_text(self, msg: email.message.Message) -> None:
        # The base class would recode a body with raw 8-bit bytes into the
        # transfer encoding of its charset.
        payload = msg._payload  # type: ignore[attr-defined]
        if payload is None:
            return
        if not isinstance(payload, str):
            raise TypeError('string payload expected: %s' % type(payload))
        if self._mangle_from_:
            payload = _fromline_re.sub('>From ', payload)
        self._write_lines(payload)

    _writeBody = _handle_text

    def _write_lines(self, lines: str) -> None:
        # The base class would turn every line end into its own.
        self.write(lines)



if TYPE_CHECKING:
    _MessageBase = email.message.Message[str, str | Header]
else:
    _MessageBase = email.message.Message


class Message(_MessageBase):
    """A message, flattened as Python 2's Mailman wrote it.

    as_string() mangles From_ lines, as_bytes() does not (as in the email
    package); str(msg) and bytes(msg) add the envelope header and mangle.
    Where Python 2 wrote str(msg) out, write bytes(msg); where it wrote
    msg.as_string(), write msg.as_bytes(mangle_from_=True).  Parse with
    this module's message_from_*() functions, which use Mailman's policy.

    Header values read back are typed str: a parsed message has only text
    values, though a Header that was set is returned as it is.
    """

    # Attributes of the base class that its stub does not declare.
    _headers: list[tuple[str, str | Header]]
    _payload: Any
    _charset: Charset | None
    _default_type: str

    def __init__(self) -> None:
        email.message.Message.__init__(self, policy=mailman_policy)

    # BAW: For debugging w/ bin/dumpdb.  Apparently pprint uses repr.
    def __repr__(self) -> str:
        return self.__str__()

    def __str__(self) -> str:
        # Like as_string(), with the envelope header.
        return self.as_string(unixfrom=True)

    def __bytes__(self) -> bytes:
        # The email package's bytes(msg) has no envelope header.
        return self.__str__().encode('ascii', 'surrogateescape')

    def __setstate__(self, d: dict[str, Any]) -> None:
        # The base class attributes have changed over time.  Which could
        # affect Mailman if messages are sitting in the queue at the time of
        # upgrading the email package.  We shouldn't burden email with this,
        # so we handle schema updates here.
        self.__dict__ = d
        # Messages grew a _charset attribute between email version 0.97 and 1.1
        if '_charset' not in d:
            self._charset = None
        # Messages grew a _default_type attribute between v2.1 and v2.2
        if '_default_type' not in d:
            # We really have no idea whether this message object is contained
            # inside a multipart/digest or not, so I think this is the best we
            # can do.
            self._default_type = 'text/plain'
        # Header instances used to allow both strings and Charsets in their
        # _chunks, but by email 2.4.3 now it's just Charsets.
        headers = []
        hchanged = 0
        for k, v in self._headers:
            if isinstance(v, Header):
                chunks = []
                cchanged = 0
                for s, charset in v._chunks:  # type: ignore[attr-defined]
                    if isinstance(charset, str):
                        charset = Charset(charset)
                        cchanged = 1
                    chunks.append((s, charset))
                if cchanged:
                    v._chunks = chunks  # type: ignore[attr-defined]
                    hchanged = 1
            headers.append((k, v))
        if hchanged:
            self._headers = headers

    # I think this method ought to eventually be deprecated
    def get_sender(self, use_envelope: int | None = None,
                   preserve_case: int = 0) -> str:
        """Return the address considered to be the author of the email.

        This can return either the From: header, the Sender: header or the
        envelope header (a.k.a. the unixfrom header).  The first non-empty
        header value found is returned.  However the search order is
        determined by the following:

        - If mm_cfg.USE_ENVELOPE_SENDER is true, then the search order is
          Sender:, From:, unixfrom

        - Otherwise, the search order is From:, Sender:, unixfrom

        The optional argument use_envelope, if given overrides the
        mm_cfg.USE_ENVELOPE_SENDER setting.  It should be set to either 0 or 1
        (don't use None since that indicates no-override).

        unixfrom should never be empty.  The return address is always
        lowercased, unless preserve_case is true.

        This method differs from get_senders() in that it returns one and only
        one address, and uses a different search order.
        """
        senderfirst: int = mm_cfg.USE_ENVELOPE_SENDER
        if use_envelope is not None:
            senderfirst = use_envelope
        if senderfirst:
            headers = ('sender', 'from')
        else:
            headers = ('from', 'sender')
        for h in headers:
            # Use only the first occurrance of Sender: or From:, although it's
            # not likely there will be more than one.
            fieldval = self[h]
            if not fieldval:
                continue
            # Work around bug in email 2.5.8 (and ?) involving getaddresses()
            # from multi-line header values.
            # Don't use Utils.oneline() here because the header must not be
            # decoded before parsing since the decoded header may contain
            # an unquoted comma or other delimiter in a real name.
            fieldval = ''.join(fieldval.splitlines())
            addrs = Utils.getaddresses([fieldval])
            try:
                realname, address = addrs[0]
            except IndexError:
                continue
            if address:
                break
        else:
            # We didn't find a non-empty header, so let's fall back to the
            # unixfrom address.  This should never be empty, but if it ever
            # is, it's probably a Really Bad Thing.  Further, we just assume
            # that if the unixfrom exists, the second field is the address.
            unixfrom = self.get_unixfrom()
            if unixfrom:
                address = unixfrom.split()[1]
            else:
                # TBD: now what?!
                address = ''
        if not preserve_case:
            return Utils.lower_ascii(address)
        return address

    def get_senders(self, preserve_case: int = 0,
                    headers: Sequence[str | None] | None = None
                    ) -> list[str]:
        """Return a list of addresses representing the author of the email.

        The list will contain the following addresses (in order)
        depending on availability:

        1. From:
        2. unixfrom
        3. Reply-To:
        4. Sender:

        The return addresses are always lower cased, unless `preserve_case' is
        true.  Optional `headers' gives an alternative search order, with None
        meaning, search the unixfrom header.  Items in `headers' are field
        names without the trailing colon.
        """
        if headers is None:
            headers = mm_cfg.SENDER_HEADERS
        pairs = []
        for h in headers:
            if h is None:
                # get_unixfrom() returns None if there's no envelope
                fieldval = self.get_unixfrom() or ''
                try:
                    pairs.append(('', fieldval.split()[1]))
                except IndexError:
                    # Ignore badly formatted unixfroms
                    pass
            else:
                fieldvals = self.get_all(h)
                if fieldvals:
                    # See comment above in get_sender() regarding
                    # getaddresses() and multi-line headers
                    fieldvals = [''.join(fv.splitlines())
                                 for fv in fieldvals]
                    pairs.extend(Utils.getaddresses(fieldvals))
        authors = []
        for pair in pairs:
            address = pair[1]
            if address is not None and not preserve_case:
                address = Utils.lower_ascii(address)
            authors.append(address)
        return authors

    @overload
    def get_filename(self, failobj: None = None) -> str | None: ...
    @overload
    def get_filename(self, failobj: _T) -> str | _T: ...
    def get_filename(self, failobj: Any = None) -> Any:
        """Some MUA have bugs in RFC2231 filename encoding and cause
        Mailman to stop delivery in Scrubber.py (called from ToDigest.py).
        """
        missing: Any = object()
        try:
            filename = self.get_param('filename', missing,
                                      'content-disposition')
            if filename is missing:
                filename = self.get_param('name', missing, 'content-type')
            if filename is missing:
                return failobj
            return _collapse_rfc2231_value(filename).strip()
        except (UnicodeError, LookupError, ValueError):
            return failobj


    @overload
    def get_param(self, param: str, failobj: None = None,
                  header: str = 'content-type', unquote: bool = True
                  ) -> str | tuple[str | None, str | None, str] | None: ...
    @overload
    def get_param(self, param: str, failobj: _T,
                  header: str = 'content-type', unquote: bool = True
                  ) -> str | tuple[str | None, str | None, str] | _T: ...
    def get_param(self, param: str, failobj: Any = None,
                  header: str = 'content-type', unquote: bool = True) -> Any:
        """Like email.message.Message.get_param().

        But raw 8-bit bytes in an RFC 2231 value are given as the Latin-1
        characters the email package uses there for bytes, so that
        email.utils.collapse_rfc2231_value() decodes them.
        """
        return _rfc2231_latin1(email.message.Message.get_param(
            self, param, failobj, header, unquote))

    @overload
    def get_params(self, failobj: None = None, header: str = 'content-type',
                   unquote: bool = True) -> list[tuple[str, str]] | None: ...
    @overload
    def get_params(self, failobj: _T, header: str = 'content-type',
                   unquote: bool = True) -> list[tuple[str, str]] | _T: ...
    def get_params(self, failobj: Any = None, header: str = 'content-type',
                   unquote: bool = True) -> Any:
        """Like email.message.Message.get_params(), see get_param()."""
        params = email.message.Message.get_params(self, failobj, header,
                                                  unquote)
        if params is failobj:
            return params
        return [(k, _rfc2231_latin1(v)) for k, v in params]

    @overload
    def get_boundary(self, failobj: None = None) -> str | None: ...
    @overload
    def get_boundary(self, failobj: _T) -> str | _T: ...
    def get_boundary(self, failobj: Any = None) -> Any:
        """Like email.message.Message.get_boundary().

        But an RFC 2231 value is collapsed as Python 2 did it (see
        _collapse_rfc2231_value()); the email package raises an exception
        for a charset name with raw 8-bit bytes, also when it parses or
        flattens the message.
        """
        missing: Any = object()
        boundary = self.get_param('boundary', missing)
        if boundary is missing:
            return failobj
        return _collapse_rfc2231_value(boundary).rstrip()

    # The payload's type depends on the message: a list of parts, text, or
    # with decode true bytes.
    def get_payload(self, i: int | None = None,
                    decode: bool = False) -> Any:
        """Like email.message.Message.get_payload().

        But a body with raw 8-bit bytes is returned as it is, with the
        bytes kept as surrogate escapes, where the email package would
        decode it in its charset with replacement characters.
        """
        if i is None and not decode and isinstance(self._payload, str):
            return self._payload
        return email.message.Message.get_payload(self, i, decode)  # type: ignore[call-overload]

    def as_string(self, unixfrom: bool = False,  # type: ignore[override]
                  mangle_from_: bool = True) -> str:
        """Return entire formatted message as a string using
        Mailman.Message.Generator.

        Operates like email.Message.Message.as_string, only
        using Mailman's Message.Generator class. Only the top headers will
        get folded.  Raw 8-bit bytes of the original message are kept as
        surrogate escapes.
        """
        fp = StringIO()
        g = Generator(fp, mangle_from_=mangle_from_)
        g.flatten(self, unixfrom=unixfrom)
        return fp.getvalue()

    def as_bytes(self, unixfrom: bool = False,  # type: ignore[override]
                 mangle_from_: bool = False) -> bytes:
        """Return the bytes of as_string(), not mangled by default."""
        return self.as_string(unixfrom, mangle_from_).encode(
            'ascii', 'surrogateescape')

    def as_stored_bytes(self) -> bytes:
        """Return the message as bytes to be stored and parsed back.

        From_ lines in the body are not mangled, and the envelope header
        is written when the message has one, so that message_from_bytes()
        gives back a message with the same envelope header, headers and
        payload.
        """
        return self.as_bytes(unixfrom=self.get_unixfrom() is not None,
                             mangle_from_=False)



def message_from_bytes(data: bytes) -> Message:
    """Parse bytes into a Mailman.Message.Message with Mailman's policy."""
    return email.message_from_bytes(data, Message, policy=mailman_policy)  # type: ignore[return-value]



def message_from_binary_file(fp: IO[bytes]) -> Message:
    """Parse the rest of a binary file, keeping its line ends (the email
    package's function reads it with universal newlines).
    """
    return message_from_bytes(fp.read())



def text_part(text: str, charset: str) -> MIMENonMultipart:
    """MIMEText(text, _charset=charset) as on Python 2, but characters
    charset cannot hold become '?' instead of an error.
    """
    cset = Charset(charset)
    # Labelled with the input charset first, as MIMEText does: for euc-jp
    # setting the payload relabels it iso-2022-jp, which moves the
    # Content-Type header after MIME-Version.
    part = MIMENonMultipart('text', 'plain', policy=mailman_policy,
                            charset=str(cset))
    Utils.set_text_payload(part, text, cset)
    return part



def message_from_string(text: str) -> Message:
    """Parse text, with raw 8-bit bytes as surrogate escapes."""
    return email.message_from_string(text, Message, policy=mailman_policy)  # type: ignore[return-value]




class UserNotification(Message):
    """Class for internally crafted messages."""

    def __init__(self, recip: str | list[str], sender: str,
                 subject: str | None = None, text: str | None = None,
                 lang: str | None = None) -> None:
        Message.__init__(self)
        charset = None
        if lang is not None:
            charset = Charset(Utils.GetCharSet(lang))
        if text is not None:
            if charset is None:
                self.set_payload(text)
            else:
                Utils.set_text_payload(self, text, charset)
        if subject is None:
            subject = '(no subject)'
        self['Subject'] = Utils.make_header_text(
            subject, charset or 'us-ascii', header_name='Subject')
        self['From'] = sender
        if isinstance(recip, list):
            self['To'] = COMMASPACE.join(recip)
            self.recips = recip
        else:
            self['To'] = recip
            self.recips = [recip]

    def send(self, mlist: MailList, noprecedence: int = False,
             **_kws: Any) -> None:
        """Sends the message by enqueuing it to the `virgin' queue.

        This is used for all internally crafted messages.
        """
        # Since we're crafting the message from whole cloth, let's make sure
        # this message has a Message-ID.  Yes, the MTA would give us one, but
        # this is useful for logging to logs/smtp.
        if 'message-id' not in self:
            self['Message-ID'] = Utils.unique_message_id(mlist)
        # Ditto for Date: which is required by RFC 2822
        if 'date' not in self:
            self['Date'] = email.utils.formatdate(localtime=1)  # type: ignore[arg-type]
        # UserNotifications are typically for admin messages, and for messages
        # other than list explosions.  Send these out as Precedence: bulk, but
        # don't override an existing Precedence: header.
        # Also, if the message is To: the list-owner address, set Precedence:
        # list.  See note below in OwnerNotification.
        if not ('precedence' in self or noprecedence):
            if self.get('to') == mlist.GetOwnerEmail():
                self['Precedence'] = 'list'
            else:
                self['Precedence'] = 'bulk'
        self._enqueue(mlist, **_kws)

    def _enqueue(self, mlist: MailList, **_kws: Any) -> None:
        # Not imported at module scope to avoid import loop
        from Mailman.Queue.sbcache import get_switchboard
        virginq = get_switchboard(mm_cfg.VIRGINQUEUE_DIR)
        # The message metadata better have a `recip' attribute
        virginq.enqueue(self,
                        listname = mlist.internal_name(),
                        recips = self.recips,
                        nodecorate = 1,
                        reduced_list_headers = 1,
                        **_kws)



class OwnerNotification(UserNotification):
    """Like user notifications, but this message goes to the list owners."""

    def __init__(self, mlist: MailList, subject: str | None = None,
                 text: str | None = None, tomoderators: int = 1) -> None:
        recips = mlist.owner[:]
        if tomoderators:
            recips.extend(mlist.moderator)
        # We have to set the owner to the site's -bounces address, otherwise
        # we'll get a mail loop if an owner's address bounces.
        sender = Utils.get_site_email(mlist.host_name, 'bounces')
        lang = mlist.preferred_language
        UserNotification.__init__(self, recips, sender, subject, text, lang)
        # Hack the To header to look like it's going to the -owner address
        del self['to']
        self['To'] = mlist.GetOwnerEmail()
        self._sender = sender
        # User notifications are normally sent with Precedence: bulk.  This
        # is appropriate as they can be backscatter of rejected spam.
        # Owner notifications are not backscatter and are perhaps more
        # important than 'bulk' so give them Precedence: list by default.
        # (LP: #1313146)
        self['Precedence'] = 'list'

    def _enqueue(self, mlist: MailList, **_kws: Any) -> None:
        # Not imported at module scope to avoid import loop
        from Mailman.Queue.sbcache import get_switchboard
        virginq = get_switchboard(mm_cfg.VIRGINQUEUE_DIR)
        # The message metadata better have a `recip' attribute
        virginq.enqueue(self,
                        listname = mlist.internal_name(),
                        recips = self.recips,
                        nodecorate = 1,
                        reduced_list_headers = 1,
                        envsender = self._sender,
                        **_kws)
