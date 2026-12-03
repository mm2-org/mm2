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

"""Rebuild the messages stored in pickles."""

from __future__ import annotations

import binascii
import codecs
import email.charset
import email.errors
import email.header
import email.message
import random
import re
from collections.abc import Callable, Sequence
from email.utils import unquote
from typing import TYPE_CHECKING, Any

from Mailman.Logging.Syslog import syslog
from Mailman.SafePickle import (
    _POLICY_CLASSES, WHITELIST, CorruptDataError, Instance, _short)

if TYPE_CHECKING:
    from Mailman.Message import Message

__all__ = ['message_from_raw']

# Messages
#
# Message objects pickled by Python 2 (queue entries, held messages,
# bounce probes) hold the internals of its email package (2.5, 3.0 or
# 4), which Python 3's cannot rebuild faithfully (its Header folds
# differently).  So the state is flattened to the text Python 2.7's
# generator, as Mailman used it, would have written, and that text is
# parsed.  Those pickled by Python 3 hold what Python 3's email package
# works with, so they are rebuilt from their state, once it is checked.



def message_from_raw(obj: Any) -> Message:
    """Return the Mailman.Message.Message for a stored message in the raw
    form: its text (bytes) or an Instance of a message class, pickled
    by Python 2 or by Python 3.

    The notification class and its recips and _sender are kept.
    Unknown attributes (a site's handler may have added some) are
    dropped and logged, as Python 2 wrote the text without them.
    Raises CorruptDataError for anything that could not have been
    stored or cannot be flattened.
    """
    if type(obj) is not bytes and not (isinstance(obj, Instance)
                                       and _is_message(obj)):
        raise CorruptDataError('not a stored message: %s' % _short(obj))
    try:
        if type(obj) is bytes:
            return _parse(obj)
        assert isinstance(obj, Instance)
        top: _Py2Message | _Py3Message
        if type(obj.state) is dict and 'policy' in obj.state:
            top = py3 = _Py3Message(obj, _MessageContext())
            msg = py3.msg
        else:
            top = py2 = _Py2Message(obj, _MessageContext())
            msg = _parse(_flatten(py2))
            _unfold(msg, py2)
    except RecursionError as e:
        raise CorruptDataError('message parts nested too deeply for the '
                               'stack') from e
    if (obj.module == 'Mailman.Message'
            and obj.name in ('UserNotification', 'OwnerNotification')):
        from Mailman import Message
        msg.__class__ = getattr(Message, obj.name)
    msg.__dict__.update(top.extra)
    if top.context.dropped:
        syslog('error', 'stored message (%s.%s): attributes dropped: %s',
               obj.module, obj.name,
               ', '.join(sorted(set(top.context.dropped))))
    return msg



def _unfold(msg: Message, top: _Py2Message) -> None:
    """Give the top headers of the parsed msg their stored values back.

    Python 2 folded a 7-bit string every time it wrote the message, and
    so does Mailman.Message.Generator; but the folded value that was
    parsed is not always folded to itself again.  A value is put back
    where the generator writes for it what Python 2 wrote; the headers
    of parts are never folded.
    """
    from Mailman.Message import _fold_ascii
    headers = msg._headers
    if len(headers) != len(top.headers):
        return
    for i, (name, stored) in enumerate(top.headers):
        if type(stored) not in (bytes, str) or not stored.isascii():
            continue
        stored = _text(stored)
        parsed_name, parsed = headers[i]
        if (stored != parsed and parsed_name == _text(name)
                and _fold_ascii(parsed_name, stored, 78, '\n') == parsed):
            headers[i] = (parsed_name, stored)



def _parse(text: bytes) -> Message:
    # The parser raises on some undecodable parameters (e.g. an RFC 2231
    # boundary in a non-ASCII charset name).
    from Mailman import Message
    try:
        return Message.message_from_bytes(text)
    except RecursionError:
        raise
    except (ValueError, LookupError) as e:
        raise CorruptDataError('cannot parse the message: %s: %s'
                               % (e.__class__.__name__, e)) from e


_MESSAGE_MODULES = frozenset(['Mailman.Message', 'email.Message',
                              'email.message'])
_HEADER_CLASSES = frozenset([('email.Header', 'Header'),
                             ('email.header', 'Header')])
_CHARSET_CLASSES = frozenset([('email.Charset', 'Charset'),
                              ('email.charset', 'Charset')])



def _is_message(inst: Instance) -> bool:
    return ((inst.module, inst.name) in WHITELIST
            and (inst.module in _MESSAGE_MODULES
                 or inst.module.startswith(('email.MIME', 'email.mime.'))))



def _is_defect(inst: Any) -> bool:
    return (isinstance(inst, Instance)
            and (inst.module, inst.name) in WHITELIST
            and inst.module in ('email.Errors', 'email.errors'))



def _state(inst: Instance, required: Sequence[str],
           optional: Sequence[str]) -> dict[str, Any]:
    state = inst.state
    what = '%s.%s' % (inst.module, inst.name)
    if type(state) is not dict:
        raise CorruptDataError('%s with the state %s' % (what, _short(state)))
    missing = [k for k in required if k not in state]
    if missing:
        raise CorruptDataError('%s without %s' % (what, ', '.join(missing)))
    unknown = sorted(set(state) - set(required) - set(optional), key=repr)
    if unknown:
        raise CorruptDataError('%s with the unknown attributes %s'
                               % (what, ', '.join(map(_short, unknown))))
    return state



def _py2_str(value: Any) -> bytes:
    # As Python 2 wrote it: unicode only if ASCII (implicit encoding).
    if type(value) is bytes:
        return value
    if type(value) is str:
        if value.isascii():
            return value.encode('ascii')
        raise CorruptDataError('non-ASCII unicode %s that Python 2 could not '
                               'write' % _short(value))
    raise CorruptDataError('%s where Python 2 wrote a string'
                           % _short(value))



def _text(value: Any) -> str:
    if type(value) is bytes:
        return value.decode('ascii', 'surrogateescape')
    if type(value) is str:
        return value
    raise CorruptDataError('%s where a string was expected' % _short(value))


# Python 2.7 could not pickle messages nested deeper than about 197 levels.
_MAX_PARTS_DEPTH = 200

_MESSAGE_ATTRIBUTES = ('_headers', '_unixfrom', '_payload', 'preamble',
                       'epilogue')
# Of these, only _default_type (absent before email 2.2) affects the
# text; recips and _sender are carried over.
_MESSAGE_OPTIONAL = ('__version__', '_charset', '_default_type', 'defects',
                     'postamble', 'recips', '_sender')
# Refused rather than dropped: no Python 2 message had them.
_MESSAGE_RESERVED = frozenset(['policy'])



class _MessageContext:
    def __init__(self) -> None:
        self.seen: set[int] = set()
        self.dropped: list[str] = []



class _Py2Message:
    """A checked message of Python 2's email package."""

    def __init__(self, inst: Instance, context: _MessageContext,
                 depth: int = 0) -> None:
        if depth > _MAX_PARTS_DEPTH:
            raise CorruptDataError('message parts nested deeper than %d '
                                   'levels' % _MAX_PARTS_DEPTH)
        self.context = context
        seen = context.seen
        # Shared parts could make the text grow exponentially with depth.
        if id(inst) in seen:
            raise CorruptDataError('a message part occurs twice')
        seen.add(id(inst))
        state = inst.state
        if type(state) is dict:
            known = set(_MESSAGE_ATTRIBUTES) | set(_MESSAGE_OPTIONAL)
            unknown = [k for k in state if k not in known]
            for name in sorted(unknown, key=repr):
                if name in _MESSAGE_RESERVED or (
                        name.startswith('__') and name.endswith('__')):
                    raise CorruptDataError('%s.%s with the attribute %s'
                                           % (inst.module, inst.name,
                                              _short(name)))
            if unknown:
                context.dropped.extend(unknown)
                state = {k: v for k, v in state.items() if k in known}
                inst = Instance(inst.module, inst.name, state)
        state = _state(inst, _MESSAGE_ATTRIBUTES, _MESSAGE_OPTIONAL)
        headers = state['_headers']
        if type(headers) is not list:
            raise CorruptDataError('message headers %s' % _short(headers))
        self.headers: list[tuple[Any, Any]] = []
        for item in headers:
            if type(item) is not tuple or len(item) != 2:
                raise CorruptDataError('message header %s' % _short(item))
            name, value = item
            _py2_str(name)
            if isinstance(value, Instance):
                if (value.module, value.name) not in _HEADER_CLASSES:
                    raise CorruptDataError('header value %s.%s'
                                           % (value.module, value.name))
                value = _Py2Header.from_state(value)
            elif value is not None and type(value) not in (bytes, str, int,
                                                           bool):
                raise CorruptDataError('header value %s' % _short(value))
            self.headers.append((name, value))
        self.unixfrom = state['_unixfrom']
        if self.unixfrom is not None:
            _py2_str(self.unixfrom)
        payload = state['_payload']
        if isinstance(payload, Instance):
            payload = self.part(payload, context, depth)
        elif type(payload) is list:
            if id(payload) in seen:
                raise CorruptDataError('a list of message parts occurs '
                                       'twice')
            seen.add(id(payload))
            payload = [self.part(p, context, depth) for p in payload]
        elif payload is not None and type(payload) not in (bytes, str):
            raise CorruptDataError('message payload %s' % _short(payload))
        self.payload = payload
        self.default_type = state.get('_default_type', b'text/plain')
        _py2_str(self.default_type)
        self.preamble = state['preamble']
        self.epilogue = state['epilogue']
        for value in (self.preamble, self.epilogue,
                      state.get('postamble')):
            if value is not None:
                _text(value)
        # Only the type is checked: the codecs it names are not used.
        charset = state.get('_charset')
        if charset is not None and not (
                isinstance(charset, Instance)
                and (charset.module, charset.name) in _CHARSET_CLASSES):
            raise CorruptDataError('message charset %s' % _short(charset))
        defects = state.get('defects', [])
        if type(defects) is not list:
            raise CorruptDataError('message defects %s' % _short(defects))
        for defect in defects:
            if not _is_defect(defect):
                raise CorruptDataError('message defect %s' % _short(defect))
            _state(defect, (), ('line',))
        self.extra = _carried(state)

    @staticmethod
    def part(inst: Any, context: _MessageContext, depth: int
             ) -> _Py2Message:
        if not isinstance(inst, Instance) or not _is_message(inst):
            raise CorruptDataError('message part %s' % _short(inst))
        return _Py2Message(inst, context, depth + 1)

    def handler(self) -> bytes:
        # As Python 2.7's Generator._dispatch().
        main, sub = self.content_type().split(b'/')
        specific = (main + b'_' + sub).replace(b'-', b'_')
        if specific in (b'multipart_signed', b'message_delivery_status'):
            return specific
        return main.replace(b'-', b'_')

    def flattened_parts(self) -> list[_Py2Message]:
        handler = self.handler()
        payload = self.payload
        if handler in (b'multipart', b'multipart_signed'):
            if isinstance(payload, _Py2Message):
                return [payload]
            return payload if type(payload) is list else []
        if handler == b'message_delivery_status':
            return payload if type(payload) is list else []
        if handler == b'message':
            return payload[:1] if type(payload) is list else []
        return []

    def get(self, name: bytes, failobj: Any = None) -> Any:
        name = name.lower()
        for h, v in self.headers:
            if _py2_str(h).lower() == name:
                return v
        return failobj

    def content_type(self) -> bytes:
        # Python 2.7's get_content_type(), which failed on a non-string.
        missing = object()
        value = self.get(b'content-type', missing)
        if value is missing:
            value = self.default_type
        elif type(value) not in (bytes, str):
            raise CorruptDataError('a Content-Type header %s'
                                   % _short(value))
        value = value.partition(b';' if type(value) is bytes else ';')[0]
        ctype = _py2_str(value.strip().lower())
        if ctype.count(b'/') != 1:
            return b'text/plain'
        return ctype

    def boundary(self) -> bytes | None:
        # Python 2.7's get_boundary() with collapse_rfc2231_value(), as
        # bytes.
        missing = object()
        value = self._with_ctype(
            lambda helper: helper.get_param('boundary', missing))
        if value is missing:
            return None
        if type(value) is tuple:
            charset, language, text = value
            raw = _param_bytes(unquote(text))
            try:
                boundary = raw.decode(charset or 'us-ascii', 'replace')
            except (LookupError, ValueError, TypeError):
                boundary = raw.decode('us-ascii', 'replace')
            return _py2_str(boundary.rstrip())
        if type(self.get(b'content-type')) is bytes:
            return _param_bytes(unquote(value)).rstrip()
        return _py2_str(unquote(value).rstrip())

    def set_boundary(self, boundary: bytes) -> None:
        # Like Message.set_boundary(), every Content-Type header gets
        # the first one's parameters with the new boundary.
        def set_boundary(helper: email.message.Message) -> Any:
            helper.set_boundary(boundary.decode('ascii'))
            return helper.get('content-type')
        value = self._with_ctype(set_boundary)
        if type(self.get(b'content-type')) is bytes:
            value = self._encode(value)
        self.headers = [(h, value if _py2_str(h).lower() == b'content-type'
                         else v) for h, v in self.headers]

    def _with_ctype(self, function: Callable[[email.message.Message], Any]
                    ) -> Any:
        # Python 3's parameter parsing is the same as Python 2's.
        from Mailman.Message import mailman_policy
        helper = email.message.Message(policy=mailman_policy)
        helper.set_raw('Content-Type', _text(self.get(b'content-type')))
        try:
            return function(helper)
        except (ValueError, LookupError, email.errors.MessageError) as e:
            raise CorruptDataError('cannot read the parameters of %s: %s'
                                   % (_short(self.get(b'content-type')), e)
                                   ) from e

    @staticmethod
    def _encode(value: str) -> bytes:
        try:
            return value.encode('ascii', 'surrogateescape')
        except UnicodeEncodeError:
            raise CorruptDataError('Content-Type parameter %s that is not '
                                   'text of bytes' % _short(value)) from None



def _carried(state: dict[str, Any]) -> dict[str, Any]:
    # The attributes of a notification that are kept: recips, _sender.
    extra: dict[str, Any] = {}
    if 'recips' in state:
        recips = state['recips']
        if type(recips) not in (list, tuple):
            raise CorruptDataError('recips %s' % _short(recips))
        extra['recips'] = [_text(r) for r in recips]
    if '_sender' in state:
        extra['_sender'] = _text(state['_sender'])
    return extra


_PY3_MESSAGE_ATTRIBUTES = ('_headers', '_payload', 'policy')
_PY3_MESSAGE_OPTIONAL = ('_unixfrom', 'preamble', 'epilogue', 'defects',
                         '_default_type', '_charset', 'postamble',
                         '__version__', 'recips', '_sender')



class _Py3Message:
    """A checked message of Python 3's email package, rebuilt as msg.

    Every part becomes a Mailman.Message.Message, as when a message is
    parsed, with the headers and payload it was stored with, so that it
    is flattened to the same bytes.  Defects are left out.
    """

    def __init__(self, inst: Instance, context: _MessageContext) -> None:
        self.context = context
        self.msg = self.build(inst, 0)
        self.extra = _carried(inst.state)

    def build(self, inst: Any, depth: int) -> Message:
        from Mailman import Message
        if not isinstance(inst, Instance) or not _is_message(inst):
            raise CorruptDataError('message part %s' % _short(inst))
        if depth > _MAX_PARTS_DEPTH:
            raise CorruptDataError('message parts nested deeper than %d '
                                   'levels' % _MAX_PARTS_DEPTH)
        # A part shared by two messages would be changed through both.
        if id(inst) in self.context.seen:
            raise CorruptDataError('a message part occurs twice')
        self.context.seen.add(id(inst))
        state = inst.state
        known = set(_PY3_MESSAGE_ATTRIBUTES) | set(_PY3_MESSAGE_OPTIONAL)
        if type(state) is dict:
            self.context.dropped.extend(k for k in state if k not in known)
            state = {k: v for k, v in state.items() if k in known}
        state = _state(Instance(inst.module, inst.name, state),
                       _PY3_MESSAGE_ATTRIBUTES, _PY3_MESSAGE_OPTIONAL)
        # Mailman flattens messages of both policies alike; one of
        # another policy would hold other header objects.
        policy = state['policy']
        if not (isinstance(policy, Instance)
                and (policy.module, policy.name) in _POLICY_CLASSES):
            raise CorruptDataError('message policy %s' % _short(policy))
        msg = Message.Message()
        headers = state['_headers']
        if type(headers) is not list:
            raise CorruptDataError('message headers %s' % _short(headers))
        for item in headers:
            if type(item) is not tuple or len(item) != 2:
                raise CorruptDataError('message header %s' % _short(item))
            name, value = item
            if isinstance(value, Instance):
                value = _py3_header(value)
            else:
                value = _text(value)
            msg._headers.append((_text(name), value))
        payload = state['_payload']
        if type(payload) is list:
            if id(payload) in self.context.seen:
                raise CorruptDataError('a list of message parts occurs '
                                       'twice')
            self.context.seen.add(id(payload))
            payload = [self.build(p, depth + 1) for p in payload]
        elif isinstance(payload, Instance):
            payload = self.build(payload, depth + 1)
        elif payload is not None:
            payload = _text(payload)
        msg._payload = payload
        for attr in ('_unixfrom', 'preamble', 'epilogue'):
            value = state.get(attr)
            setattr(msg, attr, None if value is None else _text(value))
        if '_default_type' in state:
            msg._default_type = _text(state['_default_type'])
        if state.get('_charset') is not None:
            msg._charset = _py3_charset(state['_charset'])
        return msg



def _py3_charset(inst: Any) -> email.charset.Charset:
    if not (isinstance(inst, Instance)
            and (inst.module, inst.name) in _CHARSET_CLASSES):
        raise CorruptDataError('charset %s' % _short(inst))
    state = _state(inst, ('input_charset',),
                   ('header_encoding', 'body_encoding', 'output_charset',
                    'input_codec', 'output_codec'))
    # The other attributes all follow from the name.
    try:
        return email.charset.Charset(_text(state['input_charset']))
    except (UnicodeError, LookupError, email.errors.MessageError) as e:
        raise CorruptDataError('charset %s: %s'
                               % (_short(state['input_charset']), e)) from e



def _py3_header(inst: Instance) -> email.header.Header:
    # The Header of Python 3's email package for its raw form.
    if (inst.module, inst.name) not in _HEADER_CLASSES:
        raise CorruptDataError('header value %s.%s'
                               % (inst.module, inst.name))
    state = _state(inst, ('_chunks',), ('_charset', '_continuation_ws',
                                        '_maxlinelen', '_headerlen'))
    h = email.header.Header()
    chunks = state['_chunks']
    if type(chunks) is not list:
        raise CorruptDataError('header chunks %s' % _short(chunks))
    for chunk in chunks:
        if type(chunk) is not tuple or len(chunk) != 2:
            raise CorruptDataError('header chunk %s' % _short(chunk))
        h._chunks.append(  # type: ignore[attr-defined]
            (_text(chunk[0]), _py3_charset(chunk[1])))
    if state.get('_charset') is not None:
        h._charset = _py3_charset(  # type: ignore[attr-defined]
            state['_charset'])
    if '_continuation_ws' in state:
        h._continuation_ws = _text(  # type: ignore[attr-defined]
            state['_continuation_ws'])
    for attr in ('_maxlinelen', '_headerlen'):
        if attr in state:
            value = state[attr]
            if type(value) is not int or value < 0:
                raise CorruptDataError('header %s %s' % (attr, _short(value)))
            setattr(h, attr, value)
    return h



def _param_bytes(text: str) -> bytes:
    # Python 3 gives %-escaped RFC 2231 bytes as Latin-1 characters.
    try:
        return text.encode('latin-1', 'surrogateescape')
    except UnicodeEncodeError:
        raise CorruptDataError('Content-Type parameter %s that is not text '
                               'of bytes' % _short(text)) from None


# Python 2.7's email.charset, quoprimime and base64mime, as far as
# Header.encode() uses them.
_QP, _BASE64, _SHORTEST = 1, 2, 3
_MISC_LEN = 7
_HEADER_QP_SAFE = frozenset(b'-abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRS'
                            b'TUVWXYZ0123456789!*+/ ')
_EMBEDDED_HEADER = re.compile(rb'\n[^ \t]+:')



def _fix_eols(s: bytes) -> bytes:
    s = re.sub(rb'(?<!\r)\n', b'\r\n', s)
    return re.sub(rb'\r(?!\n)', b'\r\n', s)



def _base64_len(s: bytes) -> int:
    groups, leftover = divmod(len(s), 3)
    return groups * 4 + (4 if leftover else 0)



def _header_quopri_len(s: bytes) -> int:
    return sum([1 if c in _HEADER_QP_SAFE else 3 for c in s])



def _max_append(lines: list[bytes], s: bytes, maxlen: int,
                extra: bytes = b'') -> None:
    if not lines:
        lines.append(s.lstrip())
    elif len(lines[-1]) + len(s) <= maxlen:
        lines[-1] += extra + s
    else:
        lines.append(s.lstrip())



def _qp_header_encode(header: bytes, charset: bytes) -> bytes:
    if not header:
        return header
    quoted: list[bytes] = []
    for c in _fix_eols(header):
        if c == 32:
            piece = b'_'
        elif c in _HEADER_QP_SAFE:
            piece = bytes([c])
        else:
            piece = b'=%02X' % c
        _max_append(quoted, piece, 100000)
    return b'\n '.join([b'=?%s?q?%s?=' % (charset, line) for line in quoted])



def _base64_header_encode(header: bytes, charset: bytes) -> bytes:
    if not header:
        return header
    header = _fix_eols(header)
    size = (76 - len(charset) - _MISC_LEN) * 3 // 4
    if not size:
        raise CorruptDataError('charset name %s too long to encode a header'
                               % _short(charset))
    lines = []
    for i in range(0, len(header), size):
        encoded = binascii.b2a_base64(header[i:i + size], newline=False)
        lines.append(b'=?%s?b?%s?=' % (charset, encoded))
    return b'\n '.join(lines)


# email's pseudo charset 8bit: Python 2 left such strings alone.
_NO_CODEC: Any = object()
# Codecs of the JapaneseCodecs and KoreanCodecs packages that early 2.1
# releases installed, mapped to Python 3's codecs of the same names.
_PACKAGE_CODECS = ('japanese.', 'korean.')



def _codec(value: Any) -> str | None:
    if value is None:
        return None
    name = _ascii_charset_name(value)
    if name.lower() == '8bit':
        return _NO_CODEC
    if name.lower().startswith(_PACKAGE_CODECS):
        name = name.split('.', 1)[1]
    try:
        codecs.lookup(name)
    except (LookupError, ValueError):
        raise CorruptDataError('unknown charset %s' % _short(name)) from None
    return name



def _py2_utf8_errors(exc: UnicodeError) -> tuple[str | bytes, int]:
    # Python 2's UTF-8 codec took encoded surrogates for characters and
    # wrote lone surrogates; anything else that does not decode becomes
    # U+FFFD, as with 'replace'.
    if isinstance(exc, UnicodeDecodeError):
        data = exc.object[exc.start:exc.start + 3]
        try:
            char = data.decode('utf-8', 'surrogatepass')
        except UnicodeDecodeError:
            return '\ufffd', exc.end
        if len(char) == 1 and '\ud800' <= char <= '\udfff':
            return char, exc.start + 3
        return '\ufffd', exc.end
    if isinstance(exc, UnicodeEncodeError):
        return (exc.object[exc.start:exc.end].encode('utf-8',
                                                     'surrogatepass'),
                exc.end)
    raise exc


codecs.register_error('mailman.storage.py2utf8', _py2_utf8_errors)



def _ascii_charset_name(value: Any) -> str:
    try:
        return _py2_str(value).decode('ascii')
    except UnicodeDecodeError:
        raise CorruptDataError('charset name %s' % _short(value)) from None



class _Py2Charset:
    """A Charset of Python 2's email package."""

    def __init__(self, inst: Instance) -> None:
        state = _state(inst, ('input_charset', 'header_encoding',
                              'body_encoding', 'output_charset',
                              'input_codec', 'output_codec'), ())
        self.input_charset = _ascii_charset_name(state['input_charset'])
        self.header_encoding = state['header_encoding']
        if self.header_encoding not in (None, _QP, _BASE64, _SHORTEST) \
                or type(self.header_encoding) is bool:
            raise CorruptDataError('header encoding %s'
                                   % _short(self.header_encoding))
        output_charset = state['output_charset']
        self.output_charset = (None if output_charset is None
                               else _ascii_charset_name(output_charset))
        self.input_codec = _codec(state['input_codec'])
        self.output_codec = _codec(state['output_codec'])

    def __eq__(self, other: object) -> bool:
        return self.input_charset.lower() == other

    def get_output_charset(self) -> bytes:
        return (self.output_charset or self.input_charset).encode('ascii')

    def to_splittable(self, s: Any) -> bytes | str:
        codec = self.input_codec
        if type(s) is str or codec is None or codec is _NO_CODEC:
            return s
        return self._recode(s.decode, codec)

    def from_splittable(self, ustr: bytes | str, to_output: bool = True
                        ) -> bytes | str:
        codec = self.output_codec if to_output else self.input_codec
        if type(ustr) is not str or codec is None or codec is _NO_CODEC:
            return ustr
        return self._recode(ustr.encode, codec)

    @staticmethod
    def _recode(method: Callable[[str, str], bytes | str], codec: str
                ) -> bytes | str:
        errors = 'replace'
        if codecs.lookup(codec).name == 'utf-8':
            errors = 'mailman.storage.py2utf8'
        try:
            return method(codec, errors)
        except (LookupError, UnicodeError) as e:
            raise CorruptDataError('cannot recode a header in %s: %s'
                                   % (codec, e)) from e

    def encoded_header_len(self, s: bytes | str) -> int:
        s = _py2_str(s)
        cset = self.get_output_charset()
        if self.header_encoding == _BASE64:
            return _base64_len(s) + len(cset) + _MISC_LEN
        elif self.header_encoding == _QP:
            return _header_quopri_len(s) + len(cset) + _MISC_LEN
        elif self.header_encoding == _SHORTEST:
            return (min(_base64_len(s), _header_quopri_len(s)) + len(cset)
                    + _MISC_LEN)
        return len(s)

    def header_encode(self, s: bytes | str) -> bytes:
        s = _py2_str(s)
        cset = self.get_output_charset()
        if self.header_encoding == _BASE64:
            return _base64_header_encode(s, cset)
        elif self.header_encoding == _QP:
            return _qp_header_encode(s, cset)
        elif self.header_encoding == _SHORTEST:
            if _base64_len(s) < _header_quopri_len(s):
                return _base64_header_encode(s, cset)
            return _qp_header_encode(s, cset)
        return s


_USASCII = {'input_charset': b'us-ascii', 'header_encoding': None,
            'body_encoding': None, 'output_charset': None,
            'input_codec': None, 'output_codec': None}
_UTF8 = {'input_charset': b'utf-8', 'header_encoding': _SHORTEST,
         'body_encoding': _BASE64, 'output_charset': b'utf-8',
         'input_codec': b'utf-8', 'output_codec': b'utf-8'}


# Python 2 recursed once for every line of a Header chunk it split.
_MAX_HEADER_LINES = 1000



def _split_ascii(s: bytes, firstlen: int, restlen: int, cws: bytes,
                 splitchars: str) -> list[bytes]:
    # Mailman.Message._split_ascii() on bytes, minus the empty last line
    # it gives where Python 2's str.splitlines() gives none.
    from Mailman.Message import _split_ascii as split_text
    if not s:
        return []
    lines = split_text(s.decode('ascii', 'surrogateescape'), firstlen,
                       restlen, cws.decode('ascii', 'replace'), splitchars)
    if s.endswith((b'\n', b'\r')) and lines and lines[-1] == '':
        del lines[-1]
    return [line.encode('ascii', 'surrogateescape') for line in lines]



class _Py2Header:
    """A Header of Python 2's email package, with Python 2.7's encode()
    (Python 3's Header joins and folds the chunks differently).
    """

    def __init__(self, chunks: list[tuple[bytes | str, _Py2Charset]],
                 firstlinelen: int, maxlinelen: int, cws: bytes) -> None:
        self.chunks = chunks
        self.firstlinelen = firstlinelen
        self.maxlinelen = maxlinelen
        self.cws = cws

    @classmethod
    def from_state(cls, inst: Instance) -> _Py2Header:
        state = _state(inst, ('_chunks', '_continuation_ws',
                              '_firstlinelen', '_maxlinelen'), ('_charset',))
        default = state.get('_charset')
        if default is not None and not (
                isinstance(default, Instance)
                and (default.module, default.name) in _CHARSET_CLASSES):
            # The charset of later append() calls, for nothing else.
            raise CorruptDataError('Header charset %s' % _short(default))
        chunks = state['_chunks']
        if type(chunks) is not list:
            raise CorruptDataError('Header chunks %s' % _short(chunks))
        checked = []
        for chunk in chunks:
            if type(chunk) is not tuple or len(chunk) != 2:
                raise CorruptDataError('Header chunk %s' % _short(chunk))
            s, charset = chunk
            if type(s) is str and s.isascii():
                s = s.encode('ascii')
            elif type(s) not in (bytes, str):
                raise CorruptDataError('Header chunk %s' % _short(s))
            if not (isinstance(charset, Instance)
                    and (charset.module, charset.name) in _CHARSET_CLASSES):
                raise CorruptDataError('unknown charset %s of a Header chunk'
                                       % _short(charset))
            checked.append((s, _Py2Charset(charset)))
        for name in ('_firstlinelen', '_maxlinelen'):
            if type(state[name]) is not int:
                raise CorruptDataError('Header %s %s'
                                       % (name, _short(state[name])))
        cws = _py2_str(state['_continuation_ws'])
        return cls(checked, state['_firstlinelen'], state['_maxlinelen'],
                   cws)

    @classmethod
    def from_value(cls, value: Any, name: bytes, maxlinelen: int
                   ) -> _Py2Header:
        # Header(value, maxlinelen=maxlinelen, header_name=name).
        if type(value) is bytes:
            chunk: tuple[bytes, dict[str, Any]] = (value, _USASCII)
        elif value.isascii():
            chunk = (value.encode('ascii'), _USASCII)
        else:
            chunk = (value.encode('utf-8', 'surrogatepass'), _UTF8)
        charset = _Py2Charset(Instance('email.charset', 'Charset', chunk[1]))
        return cls([(chunk[0], charset)], maxlinelen - len(name) - 2,
                   maxlinelen - 1, b' ')

    def _split(self, s: bytes | str, charset: _Py2Charset, maxlinelen: int,
               splitchars: str) -> list[tuple[bytes | str, _Py2Charset]]:
        # Header._split() as a loop; Python 2 recursed once per line and
        # failed beyond about a thousand lines, so this fails there too.
        out = []
        while True:
            splittable = charset.to_splittable(s)
            encoded = charset.from_splittable(splittable, True)
            elen = charset.encoded_header_len(encoded)
            if elen <= maxlinelen:
                out.append((encoded, charset))
                return out
            if charset == '8bit':
                out.append((s, charset))
                return out
            elif charset == 'us-ascii':
                lines = _split_ascii(_py2_str(s), maxlinelen, self.maxlinelen,
                                     self.cws, splitchars)
                out.extend([(line, charset) for line in lines])
                return out
            linelen = max(maxlinelen, self.maxlinelen)
            if (len(out) >= _MAX_HEADER_LINES
                    or 0 < linelen and _MAX_HEADER_LINES * linelen < elen):
                raise CorruptDataError('Header chunk of more than %d lines'
                                       % _MAX_HEADER_LINES)
            if elen == len(s):
                first = charset.from_splittable(splittable[:maxlinelen],
                                                False)
                last = charset.from_splittable(splittable[maxlinelen:],
                                               False)
            else:
                first, last = self._binsplit(splittable, charset, maxlinelen)
            if not first and maxlinelen == self.maxlinelen:
                # Python 2 recursed until it hit its recursion limit.
                raise CorruptDataError('Header line length %d too short'
                                       % maxlinelen)
            fencoded = charset.from_splittable(charset.to_splittable(first),
                                               True)
            out.append((fencoded, charset))
            s = last
            maxlinelen = self.maxlinelen

    @staticmethod
    def _binsplit(splittable: bytes | str, charset: _Py2Charset,
                  maxlinelen: int) -> tuple[bytes | str, bytes | str]:
        # No prefix longer than maxlinelen can fit, so start the search
        # there; same result as Python 2's.
        i = 0
        j = max(0, min(len(splittable), maxlinelen + 1))
        while i < j:
            m = (i + j + 1) >> 1
            chunk = charset.from_splittable(splittable[:m], True)
            if charset.encoded_header_len(chunk) <= maxlinelen:
                i = m
            else:
                j = m - 1
        return (charset.from_splittable(splittable[:i], False),
                charset.from_splittable(splittable[i:], False))

    def encode(self, splitchars: str = ';, ') -> bytes:
        newchunks: list[tuple[bytes | str, _Py2Charset]] = []
        maxlinelen = self.firstlinelen
        lastlen = 0
        for s, charset in self.chunks:
            targetlen = maxlinelen - lastlen - 1
            if targetlen < charset.encoded_header_len(b''):
                targetlen = maxlinelen
            newchunks += self._split(s, charset, targetlen, splitchars)
            if not newchunks:
                raise CorruptDataError('Header chunk %s splits into nothing'
                                       % _short(s))
            lastchunk, lastcharset = newchunks[-1]
            lastlen = lastcharset.encoded_header_len(lastchunk)
        # Header._encode_chunks()
        chunks: list[bytes] = []
        for header, charset in newchunks:
            if not header:
                continue
            if charset.header_encoding is None:
                s = _py2_str(header)
            else:
                s = charset.header_encode(header)
            if chunks and chunks[-1].endswith(b' '):
                extra = b''
            else:
                extra = b' '
            _max_append(chunks, s, maxlinelen, extra)
        value = (b'\n' + self.cws).join(chunks)
        if _EMBEDDED_HEADER.search(value):
            raise CorruptDataError('header value with an embedded header: %s'
                                   % _short(value))
        return value



def _flatten(top: _Py2Message) -> bytes:
    # Deepest parts first, without recursion.
    texts: dict[int, bytes] = {}
    stack = [(top, False)]
    while stack:
        msg, ready = stack.pop()
        if ready:
            texts[id(msg)] = _Py2Generator(msg is top, texts).flatten(msg)
            continue
        stack.append((msg, True))
        for part in reversed(msg.flattened_parts()):
            stack.append((part, False))
    return texts[id(top)]



class _Py2Generator:
    """Python 2.7's Generator as Mailman's subclass used it: top headers
    folded at 78 columns, part headers not at all, nothing mangled.
    texts holds the already flattened parts, by id."""

    def __init__(self, top: bool, texts: dict[int, bytes]) -> None:
        self.top = top
        self.texts = texts

    def flatten(self, msg: _Py2Message) -> bytes:
        # An empty envelope header (Python 2 made one up) is left out.
        out: list[bytes] = []
        if self.top and msg.unixfrom:
            out.append(_py2_str(msg.unixfrom) + b'\n')
        self.write(msg, out)
        return b''.join(out)

    def write(self, msg: _Py2Message, out: list[bytes]) -> None:
        # The body first: a new boundary goes into the headers.
        body: list[bytes] = []
        self.dispatch(msg, body)
        for name, value in msg.headers:
            name = _py2_str(name)
            if isinstance(value, _Py2Header):
                value = value.encode()
            elif value is None:
                # print wrote str(None); Header(None) is empty
                value = b'' if self.top else b'None'
            elif type(value) in (int, bool):
                # print wrote str() of it; Header() failed on it
                if self.top:
                    raise CorruptDataError('header value %s' % _short(value))
                value = str(value).encode('ascii')
            elif not self.top:
                value = _py2_str(value)
            elif type(value) is bytes and not value.isascii():
                pass
            else:
                value = _Py2Header.from_value(value, name, 78).encode()
            out.append(b'%s: %s\n' % (name, value))
        out.append(b'\n')
        out.extend(body)

    def dispatch(self, msg: _Py2Message, out: list[bytes]) -> None:
        handler = msg.handler()
        if handler in (b'multipart', b'multipart_signed'):
            self.multipart(msg, out)
        elif handler == b'message_delivery_status':
            self.delivery_status(msg, out)
        elif handler == b'message':
            self.message(msg, out)
        else:
            self.text(msg, out)

    def text(self, msg: _Py2Message, out: list[bytes]) -> None:
        if msg.payload is None:
            return
        if type(msg.payload) not in (bytes, str):
            raise CorruptDataError('a payload that is not a string where '
                                   'Python 2 wanted one')
        out.append(_py2_str(msg.payload))

    def child(self, msg: _Py2Message) -> bytes:
        return self.texts[id(msg)]

    def multipart(self, msg: _Py2Message, out: list[bytes]) -> None:
        subparts = msg.payload
        if subparts is None:
            subparts = []
        elif type(subparts) in (bytes, str):
            out.append(_py2_str(subparts))
            return
        elif type(subparts) is not list:
            subparts = [subparts]
        texts = [self.child(part) for part in subparts]
        boundary = msg.boundary()
        if not boundary:
            boundary = _make_boundary(b'\n'.join(texts))
            msg.set_boundary(boundary)
        if msg.preamble is not None:
            out.append(_py2_str(msg.preamble) + b'\n')
        out.append(b'--' + boundary + b'\n')
        if texts:
            out.append(texts.pop(0))
        for text in texts:
            out.append(b'\n--' + boundary + b'\n')
            out.append(text)
        out.append(b'\n--' + boundary + b'--\n')
        if msg.epilogue is not None:
            out.append(_py2_str(msg.epilogue))

    def delivery_status(self, msg: _Py2Message, out: list[bytes]) -> None:
        if type(msg.payload) is not list:
            raise CorruptDataError('a message/delivery-status payload that '
                                   'is not a list of parts')
        blocks = []
        for part in msg.payload:
            text = self.child(part)
            lines = text.split(b'\n')
            if lines and lines[-1] == b'':
                blocks.append(b'\n'.join(lines[:-1]))
            else:
                blocks.append(text)
        out.append(b'\n'.join(blocks))

    def message(self, msg: _Py2Message, out: list[bytes]) -> None:
        payload = msg.payload
        if type(payload) is list:
            if not payload:
                raise CorruptDataError('a message/* payload that is an '
                                       'empty list')
            out.append(self.child(payload[0]))
        elif type(payload) in (bytes, str):
            out.append(_py2_str(payload))
        else:
            raise CorruptDataError('a message/* payload %s'
                                   % _short(payload))



def _make_boundary(text: bytes) -> bytes:
    # As Python 2.7's email.generator._make_boundary().
    token = random.randrange(2 ** 63 - 1)
    boundary = b'=' * 15 + b'%019d' % token + b'=='
    b = boundary
    counter = 0
    while re.search(b'^--' + re.escape(b) + b'(--)?$', text, re.MULTILINE):
        b = boundary + b'.' + str(counter).encode('ascii')
        counter += 1
    return b
