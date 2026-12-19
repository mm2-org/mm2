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

Mailman works with native values: every string is a str.  load_config()
reads a file through the raw readers and converts it: bytes are decoded
by the rule of their place, str is left alone, so converting what was
already converted changes nothing and one path reads the files of
Python 2 and those written by dump().

The raw readers, dump() and dumps() are those of Mailman.SafePickle;
message_from_raw() is that of Mailman.StoredMessage.
"""

import codecs
import io
import pickle

from Mailman import mm_cfg
from Mailman.Logging.Syslog import syslog
from Mailman.SafePickle import (
    MAX_DEPTH, MAX_INT_BITS, PROTOCOL, WHITELIST, CorruptDataError, Instance,
    _short, dump, dumps, load_marshal, load_pickle, load_pickles,
    loads_marshal, loads_pickle)
from Mailman.StoredMessage import message_from_raw

__all__ = [
    'CorruptDataError', 'Instance', 'MAX_DEPTH', 'MAX_INT_BITS',
    'CONFIG_SCHEMA', 'PROTOCOL', 'WHITELIST', 'config_charset', 'dump',
    'dumps', 'load_config', 'load_marshal', 'load_pickle', 'load_pickles',
    'loads_marshal', 'loads_pickle', 'message_from_raw',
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



def config_charset(language):
    """Return the charset of a list's text for its preferred language.

    ISO-8859-1 stands for US-ASCII, as in Utils.canonstr() (browsers of
    English lists send 8-bit text in it); an unknown language or codec
    gives US-ASCII.
    """
    try:
        charset = mm_cfg.LC_DESCRIPTIONS[language][1]
        codecs.lookup(charset)
    except (KeyError, IndexError, TypeError, LookupError):
        return 'us-ascii'
    if charset == 'us-ascii':
        return 'iso-8859-1'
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



class _Decoder:
    """Converts raw values to native ones for one file."""

    def __init__(self, charset):
        self.charset = charset
        # The place being converted, for the error log.
        self.where = None
        # Set when a string needed surrogate escapes.
        self.escaped = False
        # (id, rule) -> (value, escaped).  A pickle shares strings and
        # containers by reference; converting each reference separately
        # would let a small hostile file take gigabytes.  The raw value
        # stays alive meanwhile, so the ids are not reused.
        self.memo = {}

    def decode(self, raw, ascii, depth=0):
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
        elif ((raw.module, raw.name) == _BOUNCE_INFO
                and type(raw.state) is dict):
            from Mailman.Bouncer import _BounceInfo
            value = _BounceInfo.__new__(_BounceInfo)
            for k, v in raw.state.items():
                if k.startswith('__'):
                    # setattr() would raise or change the class.
                    raise CorruptDataError('_BounceInfo attribute %s in %s'
                                           % (k, self.where))
                setattr(value, k, self.decode(v, ascii, depth))
        else:
            # dump() refuses an Instance.
            raise CorruptDataError('unexpected %s.%s instance in %s'
                                   % (raw.module, raw.name, self.where))
        self.memo[key] = value, self.escaped
        self.escaped = outer or self.escaped
        return value

    def items(self, raw, keys, values, depth):
        value = {}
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



def _py2_recode(v, f, t, seen):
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
        result = changed and v or None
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



def _ascii_name(raw):
    if type(raw) is bytes:
        return raw.decode('ascii', 'surrogateescape')
    if type(raw) is str:
        return raw
    return None



# The data_version of the lists this release saves.  2.1.39 and
# mailman2-python3 wrote 112.
_SAVED_SINCE = 113


def _saved_config(data):
    """The configuration in data, a config.pck, if this release saved it,
    else None.

    Such a file holds nothing to convert: Python 3's pickle reads it as
    it is, at the cost of a plain load, without the checks of
    loads_pickle().  A list's own files are trusted, as they always
    were.  Anything else, a file of Python 2 or of mailman2-python3 or
    one that cannot be read, is left to load_config()'s conversion.
    """
    fp = io.BytesIO(data)
    try:
        config = pickle.Unpickler(fp).load()
    except Exception:
        return None
    if (fp.tell() == len(data) and type(config) is dict
            and all(type(k) is str for k in config)
            and type(config.get('data_version')) is int
            and config['data_version'] >= _SAVED_SINCE):
        return config
    return None



def load_config(fp, marshalled=False, escaped=None):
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
    so neither does this).  Raises CorruptDataError.
    """
    data = fp.read()
    if not marshalled:
        # A config.pck that this release saved is read as it is.
        saved = _saved_config(data)
        if saved is not None:
            return saved
    raw = loads_marshal(data) if marshalled else loads_pickle(data)
    if type(raw) is not dict:
        # The words that MailList.Load() has always logged for this.
        raise CorruptDataError('Load() expected to return a dictionary')
    names = {}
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
        from Mailman import Utils
        if Utils.GetCharSet(language) == 'utf-8':
            seen = {}
            for name in raw:
                nv = _py2_recode(raw[name], _OLD_CHARSETS[language],
                                 'utf-8', seen)
                if nv:
                    raw[name] = nv
    decoder = _Decoder(config_charset(language))
    config = {}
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
