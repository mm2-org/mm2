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

"""Read and write Mailman's data files.

Mailman works with native values: every string is a str.  load_config(),
load_pending(), load_queue_entry() and load_bounce_events() read a file
through the raw readers and convert it: bytes are decoded by the rule of
their place, str is left alone, so converting what was already converted
changes nothing and one path reads the files of Python 2 and those
written by dump().

The raw readers, dump() and dumps() are those of Mailman.SafePickle;
message_from_raw() is that of Mailman.StoredMessage.
"""

from __future__ import annotations

import codecs
import importlib
from collections.abc import Callable, Iterable, Iterator, Sequence
from typing import IO, TYPE_CHECKING, Any

from Mailman import mm_cfg
from Mailman.Logging.Syslog import syslog
from Mailman.SafePickle import (
    MAX_DEPTH, MAX_INT_BITS, PROTOCOL, WHITELIST, CorruptDataError, Instance,
    _short, dump, dumps, load_marshal, load_pickle, load_pickles,
    loads_marshal, loads_pickle)
from Mailman.StoredMessage import (
    _HEADER_CLASSES, _Py2Header, _is_message, _py3_header, _text,
    message_from_raw)

if TYPE_CHECKING:
    from typing_extensions import Buffer

    from Mailman.Message import Message

__all__ = [
    'CorruptDataError', 'Instance', 'MAX_DEPTH', 'MAX_INT_BITS',
    'CONFIG_SCHEMA', 'PROTOCOL', 'WHITELIST', 'config_charset',
    'config_value', 'dump',
    'dumps', 'load_bounce_events', 'load_config', 'load_marshal',
    'load_pending', 'load_pending_subscriptions', 'load_pickle',
    'load_pickles', 'load_queue_entry', 'loads_marshal', 'loads_pickle',
    'message_from_raw', 'queue_metadata_from_raw',
]


# =====================================================================
# List configuration: config.pck and config.db
#
# A list is the dict of its public attributes.  Python 2 stored most
# strings as byte strings: text in the charset of the list's language,
# and addresses, passwords and the like, which are ASCII.

# 2.1.39 nests no deeper than 4; keeps the recursive conversion far from
# the recursion limit.
_CONFIG_DEPTH = 100

# Romanian and Russian text is UTF-8 from this data_version (2.1.19) on.
_RECODED_BEFORE = 108
_OLD_CHARSETS = {'ro': 'iso-8859-2', 'ru': 'koi8-r'}



def _old_charset(language: str, data_version: int | None) -> str | None:
    # The charset of the text that a Romanian or Russian list stored
    # before it was recoded to UTF-8, when data_version (of the list
    # that wrote the file) is that old; else None.  2.1.39's update
    # recodes the configuration of a list, not its other files.
    if (type(data_version) is int and data_version < _RECODED_BEFORE
            and language in _OLD_CHARSETS):
        if _language_charset(language) == 'utf-8':
            return _OLD_CHARSETS[language]
    return None



def py2_charset(language: str, data_version: int | None) -> str | None:
    """Return the charset in which Mailman 2.1 of data_version kept the
    text of language, and the templates its site and lists edited in
    it; None for an unknown language or codec."""
    return _old_charset(language, data_version) or _language_charset(language)



def config_charset(language: str) -> str:
    """Return the charset in which Mailman 2.1 stored a list's text, for
    its preferred language.

    ISO-8859-1 stands for US-ASCII, as in Utils.canonstr() (browsers of
    English lists send 8-bit text in it); an unknown language or codec
    gives US-ASCII.
    """
    charset = _language_charset(language)
    if charset == 'us-ascii':
        return 'iso-8859-1'
    return charset or 'us-ascii'



def _language_charset(language: str) -> str | None:
    # The charset in which Mailman 2.1 kept language; None for an
    # unknown language or codec.
    try:
        charset = (mm_cfg.MAILMAN21_CHARSETS.get(language)
                   or mm_cfg.LC_DESCRIPTIONS[language][1])
        codecs.lookup(charset)
    except (KeyError, IndexError, TypeError, LookupError):
        return None
    return charset


# How the byte strings of a place are decoded: as text in the list's
# charset, or as ASCII.  Bytes that do not decode become surrogate
# escapes under both, never replacement characters: a password with
# 8-bit bytes must keep matching.
_TEXT = False
_ASCII = True

# The rules of an attribute: (keys of a top-level dict, everything else).
TEXT = (_TEXT, _TEXT)
ASCII = (_ASCII, _ASCII)
BY_ADDRESS = ASCII
BY_ADDRESS_TEXT = (_ASCII, _TEXT)

# The attributes of 2.1.39 whose strings are not all text.  Any other
# attribute, such as a site's extend.py adds, follows TEXT.
CONFIG_SCHEMA = {
    # MailList.InitVars()
    'accept_these_nonmembers': ASCII,       # addresses, ^regexps, @lists
    'acceptable_aliases': ASCII,            # addresses and regexps, lines
    'available_languages': ASCII,           # language codes
    'ban_list': ASCII,                      # addresses, ^regexps
    'discard_these_nonmembers': ASCII,
    'dmarc_moderation_addresses': ASCII,
    'equivalent_domains': ASCII,            # domains, lines and commas
    'filter_filename_extensions': ASCII,
    'filter_mime_types': ASCII,
    'hold_and_cmd_autoresponses': BY_ADDRESS,   # {addr: ((y, m, d), n)}
    'hold_these_nonmembers': ASCII,
    'host_name': ASCII,
    'language': BY_ADDRESS,                 # {addr: language code}
    'members': BY_ADDRESS,                  # {addr: 0 or case-kept addr}
    'moderator': ASCII,
    'owner': ASCII,
    'pass_filename_extensions': ASCII,
    'pass_mime_types': ASCII,
    'password': ASCII,                      # SHA-1 hex digest (or crypt)
    'passwords': BY_ADDRESS,                # {addr: password as typed}
    'preferred_language': ASCII,
    'real_name': ASCII,                     # the list name, case changed
    'regular_exclude_lists': ASCII,
    'regular_include_lists': ASCII,
    'reject_these_nonmembers': ASCII,
    'reply_to_address': ASCII,
    'subscribe_auto_approval': ASCII,
    'umbrella_member_suffix': ASCII,
    'user_options': BY_ADDRESS,             # {addr: int}
    'usernames': BY_ADDRESS_TEXT,           # {addr: name}
    'web_page_url': ASCII,
    # Autoresponder.InitVars()
    'admin_responses': BY_ADDRESS,          # {addr: (date, count)}
    'postings_responses': BY_ADDRESS,
    'request_responses': BY_ADDRESS,
    # Bouncer.InitVars()
    'bounce_info': BY_ADDRESS,              # {addr: _BounceInfo}
    'delivery_status': BY_ADDRESS,          # {addr: (status, time)}
    # Digester.InitVars()
    'digest_members': BY_ADDRESS,           # as members
    'one_last_digest': BY_ADDRESS,          # as members
    # GatewayManager.InitVars()
    'linked_newsgroup': ASCII,
    'nntp_host': ASCII,
    # SecurityManager.InitVars()
    'mod_password': ASCII,                  # hex digest or None
    'post_password': ASCII,                 # hex digest or None
    # TopicMgr.InitVars()
    'topics_userinterest': BY_ADDRESS_TEXT,     # {addr: [topic name]}
}

_BOUNCE_INFO = ('Mailman.Bouncer', '_BounceInfo')
_USERDESC = ('Mailman.UserDesc', 'UserDesc')

# The attributes of an instance that do not follow the rule of its place.
_ATTRIBUTE_RULES = {
    _BOUNCE_INFO: {},
    # the rest is ASCII
    _USERDESC: {'fullname': _TEXT},
}



class _Decoder:
    """Converts raw values to native ones for one file, whose instances
    are of the given classes."""

    def __init__(self, charset: str | None,
                 classes: Sequence[tuple[str, str]] = (_BOUNCE_INFO,)
                 ) -> None:
        self.charset = charset
        self.classes = classes
        # The place being converted, for the error log.
        self.where: str | None = None
        # Set when a string needed surrogate escapes.
        self.escaped = False
        # (id, rule) -> (value, escaped).  A pickle shares strings and
        # containers by reference; converting each reference separately
        # would let a small hostile file take gigabytes.  The raw value
        # stays alive meanwhile, so the ids are not reused.
        self.memo: dict[tuple[int, bool], tuple[Any, bool]] = {}

    def decode(self, raw: Any, ascii: bool, depth: int = 0) -> Any:
        t = type(raw)
        if t not in (bytes, list, tuple, dict, Instance):
            return raw
        key = (id(raw), ascii)
        if key in self.memo:
            value, escaped = self.memo[key]
            self.escaped = self.escaped or escaped
            return value
        if t is bytes:
            charset = 'ascii' if ascii else self.charset
            try:
                value, bad = raw.decode(charset), False
            except UnicodeDecodeError:
                value, bad = raw.decode(charset, 'surrogateescape'), True
            self.escaped = self.escaped or bad
            self.memo[key] = value, bad
            return value
        if depth >= _CONFIG_DEPTH:
            raise CorruptDataError('%s is nested deeper than %d levels'
                                   % (self.where, _CONFIG_DEPTH))
        outer, self.escaped = self.escaped, False
        depth += 1
        if t is list:
            value = [self.decode(x, ascii, depth) for x in raw]
        elif t is tuple:
            value = tuple([self.decode(x, ascii, depth) for x in raw])
        elif t is dict:
            value = self.items(raw, ascii, ascii, depth)
        elif ((raw.module, raw.name) in self.classes
                and type(raw.state) is dict):
            cls = getattr(importlib.import_module(raw.module), raw.name)
            rules = _ATTRIBUTE_RULES[raw.module, raw.name]
            value = cls.__new__(cls)
            for k, v in raw.state.items():
                if k.startswith('__'):
                    # setattr() would raise or change the class.
                    raise CorruptDataError('%s attribute %s in %s'
                                           % (raw.name, k, self.where))
                setattr(value, k, self.decode(v, rules.get(k, ascii), depth))
        else:
            # dump() refuses an Instance.
            raise CorruptDataError('unexpected %s.%s instance in %s'
                                   % (raw.module, raw.name, self.where))
        self.memo[key] = value, self.escaped
        self.escaped = outer or self.escaped
        return value

    def items(self, raw: dict[Any, Any], keys: bool, values: bool,
              depth: int) -> dict[Any, Any]:
        value: dict[Any, Any] = {}
        for k, v in raw.items():
            key = self.decode(k, keys, depth)
            if key in value:
                # Python 2 kept 'a' and u'a' apart only when one of them
                # was not ASCII, but files have been edited by hand; the
                # list must load.
                syslog('error', '%s: two keys read as %s, the first is kept',
                       self.where, _short(key))
                continue
            value[key] = self.decode(v, values, depth)
        return value



def _py2_recode(v: Any, f: str, t: str, seen: dict[int, Any]) -> Any:
    # 2.1.39 versions.py's recode() on a raw value: the new value, or
    # None if nothing changed.
    if type(v) is bytes:
        try:
            u = v.decode(f)
        except UnicodeDecodeError:
            return None
        try:
            v.decode(t)
        except UnicodeDecodeError:
            return u.encode(t, 'replace')
        return None
    if type(v) not in (list, tuple, dict):
        return None
    if id(v) in seen:
        return seen[id(v)]
    changed = False
    if type(v) is list:
        for i in range(len(v)):
            nv = _py2_recode(v[i], f, t, seen)
            if nv:
                changed = True
                v[i] = nv
        result: Any = changed and v or None
    elif type(v) is tuple:
        items = []
        for x in v:
            nv = _py2_recode(x, f, t, seen)
            if nv:
                changed = True
                items.append(nv)
            else:
                items.append(x)
        result = changed and tuple(items) or None
    else:
        for k, ov in list(v.items()):
            nv = _py2_recode(ov, f, t, seen)
            if nv:
                changed = True
                v[k] = nv
        result = changed and v or None
    seen[id(v)] = result
    return result



def _ascii_name(raw: Any) -> str | None:
    if type(raw) is bytes:
        return raw.decode('ascii', 'surrogateescape')
    if type(raw) is str:
        return raw
    return None



def load_config(fp: IO[bytes], marshalled: bool = False,
                escaped: list[str] | None = None,
                py2: list[Any] | None = None) -> dict[str, Any]:
    """Read a list's config.pck (or, with marshalled true, its config.db)
    from the binary file fp and return its attributes as a dict of
    native values.

    Byte strings are decoded by the rule of their attribute in
    CONFIG_SCHEMA: text in config_charset() of the list's preferred
    language, the rest as ASCII; str is taken as it is, so a file
    written by dump() comes back unchanged.  Bytes that do not decode
    become surrogate escapes, and the name of their attribute is
    appended to the list escaped, if given.  _BounceInfo instances become
    Mailman.Bouncer._BounceInfo objects.  Russian and Romanian lists
    older than data_version 108 are first recoded to UTF-8 exactly as
    2.1.39's versions.py does (2.1.39 never recoded Chinese and Catalan,
    so neither does this).  When Python 2 wrote the file (its attribute
    names are byte strings), its data_version is appended to the list
    py2, if given: the list's own templates are in py2_charset() then
    (see versions.RecodeTemplates()).  Raises CorruptDataError.
    """
    data = fp.read()
    raw = loads_marshal(data) if marshalled else loads_pickle(data)
    if type(raw) is not dict:
        # The words that MailList.Load() has always logged for this.
        raise CorruptDataError('Load() expected to return a dictionary')
    names: dict[str, list[Any]] = {}
    for name in raw:
        text = _ascii_name(name)
        if text is None or not text.isascii():
            raise CorruptDataError('attribute name %s is not an ASCII '
                                   'string' % _short(name))
        names.setdefault(text, []).append(name)
    language = None
    if 'preferred_language' in names:
        language = _ascii_name(raw[names['preferred_language'][0]])
    if language is None:
        language = mm_cfg.DEFAULT_SERVER_LANGUAGE
    version = None
    if 'data_version' in names:
        version = raw[names['data_version'][0]]
    if (type(version) is int and version < _RECODED_BEFORE
            and language in _OLD_CHARSETS):
        if _language_charset(language) == 'utf-8':
            seen: dict[int, Any] = {}
            for name in raw:
                nv = _py2_recode(raw[name], _OLD_CHARSETS[language],
                                 'utf-8', seen)
                if nv:
                    raw[name] = nv
    if py2 is not None and all(type(name) is bytes for name in raw):
        py2.append(version)
    decoder = _Decoder(config_charset(language))
    config: dict[str, Any] = {}
    for text, stored in names.items():
        decoder.where = 'list attribute %s' % text
        if len(stored) > 1:
            syslog('error', '%s is stored twice, the first is kept',
                   decoder.where)
        value = raw[stored[0]]
        keys, values = CONFIG_SCHEMA.get(text, TEXT)
        decoder.escaped = False
        if type(value) is dict:
            config[text] = decoder.items(value, keys, values, 1)
        else:
            config[text] = decoder.decode(value, values)
        if decoder.escaped and escaped is not None:
            escaped.append(text)
    return config



def config_value(name: str, raw: Any, charset: str) -> Any:
    """Return the native value of the list attribute name for raw, which
    has byte strings where Python 2 had str: decoded as load_config()
    decodes that attribute of a list whose text is in charset (see
    config_charset()).  Raises CorruptDataError.
    """
    decoder = _Decoder(charset)
    decoder.where = 'list attribute %s' % name
    keys, values = CONFIG_SCHEMA.get(name, TEXT)
    if type(raw) is dict:
        return decoder.items(raw, keys, values, 1)
    return decoder.decode(raw, values)


# =====================================================================
# Pending requests: pending.pck and pending_subscriptions.db
#
# A dict of cookie to record, plus 'evictions' (cookie to expiry time)
# and 'version'.  A record is a tuple whose first item names its kind:
#
#     ('S', UserDesc)               subscription
#     ('U', address)                unsubscription
#     ('C', old, new, globally)     change of address
#     ('H', id)                     held message
#     ('E', listname, address)      re-enabling a member disabled by bounces
#     ('P', member, message)        bounce probe
#
# and old databases hold empty records ().  The message of a probe is
# stored as its text; Python 2 pickled the message object.

_PENDING_KINDS = frozenset('SUCHEP')



def _pending_record(decoder: _Decoder, raw: Any) -> tuple[Any, ...]:
    # Errors never show a cookie or a value: the one confirms the
    # request, the other may be a password.
    if type(raw) is not tuple:
        raise CorruptDataError('a pending record is a %s, not a tuple'
                               % type(raw).__name__)
    kind = _ascii_name(raw[0]) if raw else None
    decoder.where = 'a pending record'
    if kind in _PENDING_KINDS:
        decoder.where = 'pending record %s' % kind
    record = []
    for i, x in enumerate(raw):
        if i == 2 and kind == 'P':
            if type(x) is not bytes and not (isinstance(x, Instance)
                                             and _is_message(x)):
                raise CorruptDataError('%s without a message'
                                       % decoder.where)
            record.append(message_from_raw(x))
        else:
            record.append(decoder.decode(x, _ASCII, 1))
    return tuple(record)



def load_pending(fp: IO[bytes], language: str | None = None,
                 data_version: int | None = None) -> dict[str, Any]:
    """Read a pending database (pending.pck) from the binary file fp and
    return it with native values.

    Byte strings are decoded as ASCII, other bytes becoming surrogate
    escapes, except the fullname of a UserDesc: that is text in
    config_charset(language), the list's preferred language (ASCII
    without one, as for the site-wide database of 2.1.4); or, given a
    data_version below 108 of the list that wrote the file, in the
    charset that Romanian and Russian lists had then.  str is taken
    as it is, so a file written by dump() comes back unchanged.  UserDesc
    instances become Mailman.UserDesc.UserDesc objects and the message
    of a probe, stored as an object or as its text, a
    Mailman.Message.Message.  Raises CorruptDataError, also for a
    database without its evictions.
    """
    raw = load_pickle(fp)
    if type(raw) is not dict:
        raise CorruptDataError('pending database is a %s, not a dict'
                               % type(raw).__name__)
    charset = 'ascii' if language is None else (
        _old_charset(language, data_version) or config_charset(language))
    decoder = _Decoder(charset, (_USERDESC,))
    db: dict[str, Any] = {}
    for key, value in raw.items():
        cookie = _ascii_name(key)
        if cookie is None:
            raise CorruptDataError('pending database with a key of type %s'
                                   % type(key).__name__)
        if cookie in db:
            raise CorruptDataError('pending database with keys that read '
                                   'as the same text')
        if cookie == 'evictions':
            if type(value) is not dict:
                raise CorruptDataError('evictions are a %s, not a dict'
                                       % type(value).__name__)
            evictions = db[cookie] = {}
            for k, when in value.items():
                k = _ascii_name(k)
                if k is None or k in evictions or type(when) not in (int,
                                                                     float):
                    raise CorruptDataError('evictions with a bad or '
                                           'repeated key, or a bad time')
                evictions[k] = when
        elif cookie == 'version':
            if type(value) is not int:
                raise CorruptDataError('pending database version %s'
                                       % _short(value))
            db[cookie] = value
        else:
            db[cookie] = _pending_record(decoder, value)
    if 'evictions' not in db:
        # Pending could neither confirm nor save a record of it.
        raise CorruptDataError('pending database without evictions')
    return db



def load_pending_subscriptions(fp: IO[bytes]) -> dict[int | str, Any]:
    """Read Mailman 2.0's pending_subscriptions.db from the binary file
    fp: a dict of int cookie to (address, password, digest, time) and
    'lastculltime' to an int, strings as str.
    """
    raw = load_marshal(fp)
    if type(raw) is not dict:
        raise CorruptDataError('pending subscriptions are a %s, not a dict'
                               % type(raw).__name__)
    decoder = _Decoder('ascii', ())
    decoder.where = 'pending_subscriptions.db'
    return decoder.items(raw, _ASCII, _ASCII, 1)


# =====================================================================
# Queue files: queue entries and bounce events
#
# A queue entry holds two pickles: the message, as its text or as the
# message object, then a dict of metadata.  The metadata of Python 2
# hold byte strings, and no list is at hand whose charset could say
# what they mean: they are ASCII, other bytes becoming surrogate
# escapes.
#
# Bounce events are a stream of pickled (listname, address, (year,
# month, day), message) tuples.



class _QueueDecoder(_Decoder):
    # CookHeaders puts Header objects into the metadata (origsubj,
    # stripped_subject, add_header).  One pickled by Python 3 is
    # rebuilt; one pickled by Python 2 becomes the text str() gave of
    # it there, which the readers of those keys take as well and which
    # Python 3's Header would fold otherwise.

    def decode(self, raw: Any, ascii: bool, depth: int = 0) -> Any:
        if type(raw) is not Instance or (
                (raw.module, raw.name) not in _HEADER_CLASSES):
            return super().decode(raw, ascii, depth)
        key = (id(raw), ascii)
        value: Any
        if key not in self.memo:
            if type(raw.state) is dict and '_headerlen' in raw.state:
                value = _py3_header(raw)
            else:
                value = _Py2Header.from_state(raw).encode().decode(
                    'ascii', 'surrogateescape')
            self.memo[key] = value, False
        return self.memo[key][0]



def queue_metadata_from_raw(raw: Any) -> dict[str, Any]:
    """Return the metadata dict of a queue entry for its raw form (the
    second pickle of the entry, or a pre-2.1.5 .db file) as native
    values: byte strings as ASCII text with surrogate escapes, str as it
    is.  Raises CorruptDataError.
    """
    if type(raw) is not dict:
        raise CorruptDataError('queue metadata %s is not a dict'
                               % _short(raw))
    decoder = _QueueDecoder('ascii', ())
    decoder.where = 'queue metadata'
    return decoder.items(raw, _ASCII, _ASCII, 1)



def load_queue_entry(fp: IO[bytes]) -> tuple[Message, dict[str, Any]]:
    """Read a queue entry from the binary file fp: return (msg, data),
    a Mailman.Message.Message and the metadata as native values.

    Entries written by Python 2 are read as well as those written with
    dump().  fp is left after the second pickle.  Raises
    CorruptDataError, also for an entry without metadata (pre-2.1.5 .pck
    files).
    """
    rawmsg = load_pickle(fp)
    data = queue_metadata_from_raw(load_pickle(fp))
    return _stored_message(rawmsg), data



def _stored_message(raw: Any) -> Message:
    if type(raw) is str:
        # Python 3's pickle of str(msg), as mailman2-python3 queues
        # text: the bytes that were not UTF-8 are surrogate escapes.
        try:
            raw = raw.encode('utf-8', 'surrogateescape')
        except UnicodeEncodeError as e:
            raise CorruptDataError('message text: %s' % e) from e
    return message_from_raw(raw)



def load_bounce_events(fp: IO[bytes]
                       ) -> Iterator[tuple[str, str, tuple[int, int, int],
                                           Message]]:
    """Read the rest of the binary file fp now and return an iterator
    over the bounce events in it, each (listname, address, (year, month,
    day), msg), written by Python 2 or with dump().

    The iterator raises CorruptDataError at an event that cannot be
    read; the events after it cannot be found.
    """
    return map(_bounce_event, load_pickles(fp))



def _bounce_event(raw: Any
                  ) -> tuple[str, str, tuple[int, int, int], Message]:
    if type(raw) is not tuple or len(raw) != 4:
        raise CorruptDataError('bounce event %s' % _short(raw))
    listname, addr, day, msg = raw
    if (type(day) is not tuple or len(day) != 3
            or [type(x) for x in day] != [int] * 3):
        raise CorruptDataError('bounce event day %s' % _short(day))
    return _text(listname), _text(addr), day, message_from_raw(msg)


# =====================================================================
# Administrative requests and held messages: request.pck, request.db
# and heldmsg-<list>-<id>.pck
#
# ListAdmin keeps the requests that wait for a moderator in a dict,
# {id: (op, info), 'version': (0, n)}, pickled (request.pck) or, before
# 2.1.5, marshalled (request.db).  op is 1 for a held message, 2 for a
# subscription and 3 for an unsubscription:
#
#   1  (time, sender, subject, reason, filename, msgdata)
#   2  (time, address, fullname, password, digest, language)
#   3  address
#
# The older layouts (held messages without msgdata, subscriptions of 4
# and 5 items, the bare info tuples of 2.1.5 to 2.1.11) are converted
# in the shape they have, for ListAdmin._UpdateRecords().
#
# Python 2 stored byte strings (the full name as unicode since 2.1.3).
# The full name and the metadata's topic names are text in the list's
# charset.  So are the reason and the metadata's rejection notice,
# unless the metadata name the language the runner had set from the
# sender ('lang'): 2.1.39 translated both into that one.  The rest is
# ASCII, the metadata as in a queue entry.  The subject is what the message's
# header held, often raw 8-bit bytes: it is text in the charset of the
# list's language itself, US-ASCII for English, so that such bytes
# become surrogate escapes, as in the subject of a message held now,
# and the pages write them out as they came.

_HELDMSG = 1
_SUBSCRIPTION = 2

# The metadata keys whose strings are text in the list's charset.
_MSGDATA_TEXT = frozenset(['rejection_notice', 'topichits'])



def _request(decoder: _Decoder, subjects: _Decoder,
             notices: Callable[[Any], _Decoder], entry: Any) -> Any:
    # Tells the layouts apart as ListAdmin._UpdateRecords() does.
    if type(entry) is not tuple:
        return decoder.decode(entry, _ASCII, 1)
    if len(entry) == 2 and type(entry[0]) is int:
        return entry[0], _request_info(decoder, subjects, notices, *entry)
    if len(entry) == 6:
        # A bare info of 2.1.5 to 2.1.11; a digest flag makes it a
        # subscription.
        op = _SUBSCRIPTION if entry[4] in (0, 1) else _HELDMSG
        return _request_info(decoder, subjects, notices, op, entry)
    return decoder.decode(entry, _ASCII, 1)



def _request_info(decoder: _Decoder, subjects: _Decoder,
                  notices: Callable[[Any], _Decoder], op: int, info: Any
                  ) -> Any:
    # notices(msgdata) gives the decoder of the reason and the rejection
    # notice.
    notice = decoder
    if type(info) is tuple and op == _HELDMSG and len(info) in (5, 6):
        rules = [_ASCII, _ASCII, _TEXT, _TEXT, _ASCII]
    elif type(info) is tuple and op == _SUBSCRIPTION and len(info) == 6:
        rules = [_ASCII, _ASCII, _TEXT, _ASCII, _ASCII, _ASCII]
    else:
        return decoder.decode(info, _ASCII, 2)
    if op == _HELDMSG and len(info) == 6:
        notice = notices(info[5])
    out = []
    for i, (x, rule) in enumerate(zip(info, rules)):
        by = decoder
        if op == _HELDMSG and i in (2, 3):
            by = subjects if i == 2 else notice
        out.append(by.decode(x, rule, 3))
    if op == _HELDMSG and len(info) == 6:
        out.append(_request_msgdata(decoder, notice, info[5]))
    return tuple(out)



def _request_msgdata(decoder: _Decoder, notice: _Decoder, raw: Any) -> Any:
    if type(raw) is not dict:
        return decoder.decode(raw, _ASCII, 3)
    msgdata = {}
    for k, v in raw.items():
        key = decoder.decode(k, _ASCII, 4)
        if key in msgdata:
            raise CorruptDataError('%s: metadata keys that read as the '
                                   'same text' % decoder.where)
        rule = _TEXT if key in _MSGDATA_TEXT else _ASCII
        by = notice if key == 'rejection_notice' else decoder
        msgdata[key] = by.decode(v, rule, 4)
    return msgdata



def load_requests(fp: IO[bytes], language: str, marshalled: bool = False,
                  data_version: int | None = None
                  ) -> dict[int | str, Any]:
    """Read a list's request.pck (or, with marshalled true, its
    request.db) from the binary file fp and return its requests as a
    dict of native values.

    Byte strings are decoded by their place in the entry: as ASCII, or
    as text in config_charset(language), the list's preferred language
    (the subject of a held message in the charset of the language
    itself, its reason and rejection notice in that of the language its
    metadata name as 'lang', if Mailman knows it); or, given a
    data_version below 108 of the list that wrote the file, in the
    charset that Romanian and Russian text had then.
    Bytes that do not decode become surrogate escapes.  str is
    taken as it is, so a file written by dump() comes back unchanged.  A
    Header in the metadata is read as in a queue entry.  Raises
    CorruptDataError.
    """
    raw = load_marshal(fp) if marshalled else load_pickle(fp)
    if type(raw) is not dict:
        raise CorruptDataError('requests database is a %s, not a dict'
                               % type(raw).__name__)
    old = _old_charset(language, data_version)
    decoder = _QueueDecoder(old or config_charset(language), ())
    subjects = _QueueDecoder(
        old or _language_charset(language) or 'us-ascii', ())
    by_charset = {decoder.charset: decoder}

    def notices(msgdata: Any) -> _Decoder:
        lang = None
        if type(msgdata) is dict:
            lang = _ascii_name(msgdata.get(b'lang', msgdata.get('lang')))
        if lang is None or _language_charset(lang) is None:
            return decoder
        charset = _old_charset(lang, data_version) or config_charset(lang)
        if charset not in by_charset:
            by_charset[charset] = _QueueDecoder(charset, ())
        by_charset[charset].where = decoder.where
        return by_charset[charset]

    db: dict[int | str, Any] = {}
    for key, entry in raw.items():
        if type(key) is not int:
            key = _ascii_name(key)
            if key is None or not key.isascii() or key in db:
                raise CorruptDataError('requests database with a bad or '
                                       'repeated key')
        decoder.where = subjects.where = 'request %s' % key
        db[key] = _request(decoder, subjects, notices, entry)
    return db



def load_held_message(fp: IO[bytes]) -> Message:
    """Read a pickled held message (heldmsg-<list>-<id>.pck) from the
    binary file fp and return it as a Mailman.Message.Message: the
    message object that Python 2 pickled, flattened to the bytes Python
    2 would have written, the one written with dump(), or the text of
    the message.  Raises CorruptDataError.
    """
    return _stored_message(load_pickle(fp))


# =====================================================================
# Any file, for bin/dumpdb



class _ObjectDecoder(_QueueDecoder):
    # Decodes nothing: no rule says what the byte strings of an unknown
    # file are.  Instances become the objects they stand for where one
    # of the readers above makes them, and stay Instances otherwise.

    def decode(self, raw: Any, ascii: bool, depth: int = 0) -> Any:
        if type(raw) is bytes:
            return raw
        if (type(raw) is Instance
                and (raw.module, raw.name) not in _HEADER_CLASSES):
            if _is_message(raw):
                return message_from_raw(raw)
            if ((raw.module, raw.name) not in self.classes
                    or type(raw.state) is not dict):
                return raw
        return super().decode(raw, ascii, depth)



def load_objects(fp: IO[bytes], marshalled: bool = False) -> Iterator[Any]:
    """Read the binary file fp, a sequence of pickles or, with
    marshalled true, one value marshalled by Python 2, and yield each
    object as it is stored: text as str and a byte string of Python 2 as
    bytes.  A pickled message comes as a Mailman.Message.Message, a
    _BounceInfo or UserDesc as such an object, an instance of any other
    class as an Instance.  Nothing the file names is imported.  Raises
    CorruptDataError at an object that cannot be read.
    """
    raws: Iterable[Any]
    if marshalled:
        data = fp.read()
        # As marshal.load() at the end of a file: nothing more.
        raws = [loads_marshal(data)] if data else []
    else:
        raws = load_pickles(fp)
    for raw in raws:
        decoder = _ObjectDecoder(None, (_BOUNCE_INFO, _USERDESC))
        decoder.where = 'an object'
        yield decoder.decode(raw, _ASCII)


# =====================================================================
# Archive databases: pipermail.pck, the indexes and the articles
#
# pipermail.pck is the state of an archive, HyperArchive.getstate(): a
# dict of attributes.  Each volume has five indexes, the dicts of
# database/<volume>-<index>:
#
#     article   msgid -> the pickled article
#     date      (date, msgid) -> msgid
#     author    (author, date, msgid) -> msgid
#     subject   (subject, date, msgid) -> msgid
#     thread    (thread key, msgid) -> msgid
#
# Every file written is the pickle of {'version': n, 'data': the dict},
# n being Version.ARCHIVE_DB_SCHEMA_VERSION.  The version is not a key
# of the dict itself because there it could be taken for an attribute of
# the archive (pipermail has one of that name) or for a message id.
#
# Python 2 pickled the state at protocol 0, marshalled the indexes and
# pickled each article, a classic HyperArch.Article, at protocol 0.  Its
# strings are byte strings, except the author and subject of a key and
# the decoded headers of an article (unicode since 2.1.9).  The byte
# strings of the state are ASCII; those of the indexes and articles are
# text in the charset of the list's language, in which the archiver
# wrote them to its pages.

__all__ += ['ARCHIVE_INDEXES', 'archive_version', 'load_archive_index',
            'load_pipermail_state', 'loads_article']

ARCHIVE_INDEXES = ('date', 'author', 'subject', 'article', 'thread')
_ARTICLE = ('Mailman.Archiver.HyperArch', 'Article')
# The article index has plain string keys.
_KEY_LENGTHS: dict[str | None, int] = {
    'date': 2, 'author': 3, 'subject': 3, 'thread': 2}



def _archive_file(data: bytes) -> tuple[int, Any]:
    # (version, raw value) of an archive database file; version 0 is
    # what Python 2 and mailman2-python3 wrote.  An empty file is an
    # empty dict, as the archiver has always taken it.  No pickle starts
    # as a marshalled dict does, with or without Python 3's FLAG_REF.
    if not data:
        return 0, {}
    if data[:1] in (b'{', b'\xfb'):
        return 0, loads_marshal(data)
    raw = loads_pickle(data)
    if (type(raw) is dict and type(raw.get('version')) is int
            and 'data' in raw):
        return raw['version'], raw['data']
    return 0, raw



def _archive_decoder(charset: str, where: str) -> _Decoder:
    try:
        codecs.lookup(charset)
    except (LookupError, TypeError):
        charset = 'us-ascii'
    decoder = _Decoder(charset, ())
    decoder.where = where
    return decoder



def archive_version(fp: IO[bytes]) -> int:
    """Return the version that the archive database file fp (binary)
    says it has: 0 for a file of Python 2, which has none.  Raises
    CorruptDataError.
    """
    return _archive_file(fp.read())[0]



def load_pipermail_state(fp: IO[bytes]) -> dict[str, Any]:
    """Read the state of an archive (pipermail.pck) from the binary
    file fp and return it as a dict of native values, byte strings as
    ASCII with surrogate escapes.  An empty file gives an empty dict.
    Raises CorruptDataError.
    """
    raw = _archive_file(fp.read())[1]
    if type(raw) is not dict:
        raise CorruptDataError('archive state %s is not a dict' % _short(raw))
    state = _archive_decoder('ascii', 'archive state').items(
        raw, _ASCII, _ASCII, 1)
    for name in state:
        if type(name) is not str:
            raise CorruptDataError('archive state with the name %s'
                                   % _short(name))
    return state



def loads_article(data: Buffer, charset: str) -> dict[str, Any]:
    """Return the state of the article pickled in data (a value of an
    article index) for HyperArch.Article.__setstate__(), byte strings as
    text in charset with surrogate escapes.  Raises CorruptDataError.
    """
    raw = loads_pickle(data)
    if (not isinstance(raw, Instance) or (raw.module, raw.name) != _ARTICLE
            or type(raw.state) is not dict):
        raise CorruptDataError('not a pickled article: %s' % _short(raw))
    return _archive_decoder(charset, 'archived article').items(
        raw.state, _TEXT, _TEXT, 1)



def _index_fault(key: Any, value: Any, index: str | None) -> bool:
    # The indexes are sorted by their keys, which must compare.
    if index == 'article':
        return type(key) is not str or type(value) is not bytes
    length = _KEY_LENGTHS.get(index)
    if length is None:
        return False
    return (type(key) is not tuple or len(key) != length
            or any(type(x) is not str for x in key) or type(value) is not str)



def load_archive_index(fp: IO[bytes], charset: str,
                       index: str | None = None) -> dict[Any, Any]:
    """Read the archive index database/<volume>-<index> from the binary
    file fp and return its dict.

    index is one of ARCHIVE_INDEXES, or None for any dict.  Byte strings
    become text in charset with surrogate escapes, except the pickled
    articles of the article index (see loads_article()); str is taken as
    it is, so a file written by dump() comes back unchanged.  An empty
    file gives an empty dict.  Raises CorruptDataError.
    """
    raw = _archive_file(fp.read())[1]
    if type(raw) is not dict:
        raise CorruptDataError('archive index %s is not a dict' % _short(raw))
    where = 'archive index %s' % (index or '')
    decoder = _archive_decoder(charset, where)
    out: dict[Any, Any] = {}
    for k, v in raw.items():
        key = decoder.decode(k, _TEXT, 1)
        value = v if index == 'article' else decoder.decode(v, _TEXT, 1)
        if _index_fault(key, value, index):
            raise CorruptDataError('%s with the entry %s: %s'
                                   % (where, _short(k), _short(v)))
        # Two spellings of a key, as bytes and as unicode, have the same
        # message id: one entry.
        out.setdefault(key, value)
    return out
