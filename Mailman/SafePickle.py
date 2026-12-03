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

"""Read the pickle and marshal data of Python 2; write pickles.

Mailman 2.1 kept its state in files written by Python 2's cPickle and
marshal, and an installation still holds them.  Python 3's own modules
cannot read them safely or exactly: the unpickler imports whatever
class a file names, and it merges Python 2's str and unicode (or, with
encoding='bytes', makes attribute names bytes); marshal cannot read
Python 2's interned string references ('R').

The readers return a "raw" form in which the Python 2 types stay apart:

    Python 2                Python 3 raw form
    str                     bytes
    unicode                 str
    int, long               int (at most MAX_INT_BITS bits)
    bool, float, None       bool, float, None
    tuple, list, dict       tuple, list, dict
    instance                Instance(module, name, state)

The pickles of Python 2 are those of protocols 0 to 2.  Pickles of
Python 3 are read the same way in every protocol, their str as str and
their bytes as bytes; set and frozenset, which stay what they are, are
read from protocol 4 on.  So the same readers read what dump() writes
and what mailman2-python3, the Python 3 port of Mailman 2.1 that came
before this one, wrote: the files of 2.1 with Python 3's pickle, mostly
at protocol 1, and with Python 3's marshal, all strings str.  Only the
classes in WHITELIST are accepted and none is ever imported, so a pickle
cannot run code.  Before unpickling, the opcodes are prescanned so that
corrupt memo indices or frame lengths cannot make Python 3's unpickler
allocate huge amounts of memory.  Whatever cannot be read raises
CorruptDataError.

dump() and dumps() write with Python 3's pickle, protocol PROTOCOL, and
raise TypeError for a value of a type the readers refuse.
"""

from __future__ import annotations

import codecs
import email.errors
import inspect
import io
import pickle
import pickletools
import reprlib
import struct
from collections.abc import Iterator, Sequence
from typing import IO, TYPE_CHECKING, Any, NoReturn

if TYPE_CHECKING:
    from typing_extensions import Buffer

__all__ = [
    'CorruptDataError', 'Instance', 'MAX_DEPTH', 'MAX_INT_BITS',
    'PROTOCOL', 'WHITELIST', 'dump', 'dumps', 'load_marshal',
    'load_pickle', 'load_pickles', 'loads_marshal', 'loads_pickle',
]

# The pickle protocol of every file written: the same bytes on all
# supported Python 3 versions, and Python 2 refuses it outright instead
# of misreading the file.
PROTOCOL = 4

# Deepest container nesting read; Python 2 itself could not write much
# deeper (recursion limit).
MAX_DEPTH = 1000

# Largest int read, in bits: keeps the decimal form protocols 0 and 1
# use far below Python 3's int/str conversion limit.
MAX_INT_BITS = 1024



def _email_classes() -> list[tuple[str, str]]:
    # Classes of pickled messages: email 2.5/3.0 use capitalised modules
    # (email.Message, email.Errors), email 4 lower-case ones; pickles name
    # the defining module, so email 4's capitalised aliases never occur.
    names = [
        ('email.Message', 'Message'),
        ('email.Header', 'Header'),
        ('email.Charset', 'Charset'),
        ('email.message', 'Message'),
        ('email.header', 'Header'),
        ('email.charset', 'Charset'),
    ]
    for cls in ('Base', 'NonMultipart', 'Multipart', 'Text', 'Message',
                'Image', 'Audio'):
        names.append(('email.MIME' + cls, 'MIME' + cls))
        names.append(('email.mime.' + cls.lower(), 'MIME' + cls))
    names.append(('email.mime.application', 'MIMEApplication'))
    for defect in ('MessageDefect', 'NoBoundaryInMultipartDefect',
                   'StartBoundaryNotFoundDefect',
                   'FirstHeaderLineIsContinuationDefect',
                   'MisplacedEnvelopeHeaderDefect', 'MalformedHeaderDefect',
                   'MultipartInvariantViolationDefect'):
        names.append(('email.Errors', defect))
        names.append(('email.errors', defect))
    return names + sorted(_DEFECT_CLASSES)


# The defects Python 3's parser notes in a message.  They are
# exceptions, which pickle writes as the class called with its
# arguments.
_DEFECT_CLASSES = frozenset(
    ('email.errors', n) for n, c in vars(email.errors).items()
    if isinstance(c, type) and issubclass(c, email.errors.MessageDefect))

# The policies of the messages that are read: Mailman's own and that of
# the email package's parser.
_POLICY_CLASSES = frozenset([('Mailman.Message', 'MailmanPolicy'),
                             ('email._policybase', 'Compat32')])

# The (module, name) of every class whose instances may be read: in
# Python 2 all classic classes without __getinitargs__, pickled as the
# class plus a state dict.  Message and Article have a __setstate__ that
# callers converting the raw form must emulate.
WHITELIST = frozenset([
    # config.pck
    ('Mailman.Bouncer', '_BounceInfo'),
    # pending.pck
    ('Mailman.UserDesc', 'UserDesc'),
    # messages
    ('Mailman.Message', 'Message'),
    ('Mailman.Message', 'UserNotification'),
    ('Mailman.Message', 'OwnerNotification'),
    # archive databases
    ('Mailman.Archiver.HyperArch', 'Article'),
] + _email_classes()) | _POLICY_CLASSES



class CorruptDataError(Exception):
    """The data is not a pickle or marshal blob that can be read."""



class Instance:
    """Stands in for an instance of a whitelisted class in the raw form.

    state is normally a dict of attributes (names as str), but as read
    from a pickle it may be anything: callers must check it.  Do not
    compare untrusted values structurally: shared subvalues can make
    __eq__ exponential in depth.
    """

    __slots__ = ('module', 'name', 'state')

    def __init__(self, module: str, name: str, state: Any) -> None:
        self.module = module
        self.name = name
        self.state = state

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Instance):
            return NotImplemented
        return ((self.module, self.name, self.state)
                == (other.module, other.name, other.state))

    __hash__ = None  # type: ignore[assignment]

    def __repr__(self) -> str:
        return 'Instance(%r, %r, %r)' % (self.module, self.name, self.state)

    def __reduce__(self) -> tuple[type[Instance], tuple[str, str, Any]]:
        # Keep copy/deepcopy away from __setstate__, which is for BUILD.
        return (Instance, (self.module, self.name, self.state))

    def __setstate__(self, state: Any) -> None:
        # BUILD: merge a dict into the attributes as Python 2 does for a
        # classic instance; keep anything else as the state.  Python 2
        # writes the attribute names as str, Python 3 as text.
        if type(state) is not dict:
            self.state = state
            return
        names: dict[str, Any] = {}
        for key, value in state.items():
            if type(key) is bytes:
                key = key.decode('latin-1')
            elif type(key) is not str:
                raise pickle.UnpicklingError(
                    'attribute name %s of %s.%s is not a str'
                    % (_short(key), self.module, self.name))
            if not key.isascii():
                raise pickle.UnpicklingError(
                    'attribute name %s of %s.%s is not ASCII'
                    % (_short(key), self.module, self.name))
            names[key] = value
        if type(self.state) is dict:
            self.state.update(names)
        else:
            self.state = names



class _Global(type):
    # find_class's stand-in for a whitelisted class.  INST, OBJ, REDUCE
    # and _reconstructor() call it; NEWOBJ, which Python 3 writes from
    # protocol 2 on, wants a type and calls its __new__.  Either way an
    # Instance comes out, and no class of Mailman's data takes arguments
    # but the defects of a message, which are dropped with them.

    _module: str
    _name: str

    def __call__(cls, *args: Any) -> Instance:
        if args and (cls._module, cls._name) not in _DEFECT_CLASSES:
            raise pickle.UnpicklingError(
                '%s.%s called with arguments' % (cls._module, cls._name))
        return Instance(cls._module, cls._name, {})

    def __setstate__(cls, state: Any) -> NoReturn:
        raise pickle.UnpicklingError(
            'BUILD on the class %s.%s' % (cls._module, cls._name))



def _global_new(cls: _Global, *args: Any) -> Instance:
    return cls(*args)


# Python 3 has no opcodes for an instance or for bytes in protocols 0
# and 1 (bytes: nor in 2), in which mailman2-python3 writes most of its
# files.  It writes calls of these functions instead, under their
# Python 2 names unless fix_imports is off.  Each name gets a stand-in
# that takes just what the pickler writes: the real bytes and object
# would be callable with anything.

_OBJECT = object()



def _reconstructor(cls: Any, base: Any, state: Any) -> Instance:
    # copyreg._reconstructor(cls, object, None); the attributes follow
    # in a BUILD.
    if type(cls) is not _Global or base is not _OBJECT or state is not None:
        raise pickle.UnpicklingError(
            'copyreg._reconstructor%s' % _short((cls, base, state)))
    instance: Instance = cls()
    return instance



def _encode(*args: Any) -> bytes:
    # _codecs.encode(text, 'latin1'): bytes that are not empty.
    if (len(args) != 2 or type(args[0]) is not str
            or args[1] not in ('latin1', b'latin1')):
        raise pickle.UnpicklingError('_codecs.encode%s' % _short(args))
    text: str = args[0]
    return text.encode('latin-1')



def _bytes(*args: Any) -> bytes:
    if args:
        raise pickle.UnpicklingError('bytes%s' % _short(args))
    return b''


_FUNCTIONS = {
    ('copy_reg', '_reconstructor'): _reconstructor,
    ('copyreg', '_reconstructor'): _reconstructor,
    ('__builtin__', 'object'): _OBJECT,
    ('builtins', 'object'): _OBJECT,
    ('_codecs', 'encode'): _encode,
    ('__builtin__', 'bytes'): _bytes,
    ('builtins', 'bytes'): _bytes,
}



class _Unpickler(pickle.Unpickler):
    def __init__(self, fp: IO[bytes]) -> None:
        super().__init__(fp, fix_imports=False, encoding='bytes')

    def find_class(self, module: str, name: str) -> Any:
        if (module, name) in WHITELIST:
            return _Global(name, (), {'__slots__': (), '__new__': _global_new,
                                      '_module': module, '_name': name})
        if (module, name) in _FUNCTIONS:
            return _FUNCTIONS[module, name]
        raise pickle.UnpicklingError(
            'global %s.%s is not allowed' % (module, name))


_repr = reprlib.Repr()
_repr.maxstring = _repr.maxother = 40



def _short(value: Any) -> str:
    # For error messages; repr() of a huge int would raise.
    if type(value) is int and value.bit_length() > 64:
        return '<int of %d bits>' % value.bit_length()
    try:
        return _repr.repr(value)
    except Exception:
        return '<%s>' % type(value).__name__



def _as_bytes(data: Buffer) -> bytes:
    if type(data) is bytes:
        return data
    return memoryview(data).tobytes()


_SCALARS = frozenset([type(None), bool, int, float, bytes, str])



class _Frame:
    # children of a dict are key, value, key, value, ...; height is that
    # of the tallest child container done so far.
    __slots__ = ('obj', 'kind', 'children', 'i', 'n', 'height')

    def __init__(self, obj: Any, kind: type, children: Sequence[Any]
                 ) -> None:
        self.obj = obj
        self.kind = kind
        self.children = children
        self.i = 0
        self.n = len(children)
        self.height = 0



class _Walker:
    """Checks that a value just unpickled is of the raw form, without
    recursion, visiting each container once.

    Shared containers count towards MAX_DEPTH wherever they occur.
    """

    frames: list[_Frame]
    active: set[int]
    heights: dict[int, int]

    def fail(self, message: str) -> NoReturn:
        raise CorruptDataError('%s at %s' % (message, self.where()))

    def where(self) -> str:
        steps = ['value']
        for f in self.frames:
            c = f.i - 1
            if f.kind is dict:
                key = _short(f.children[c - c % 2])
                steps.append(('[%s]' if c % 2 else '<key %s>') % key)
            elif f.kind is Instance:
                steps.append('.state')
            else:
                steps.append('[%d]' % c)
        return ''.join(steps)

    def walk(self, value: Any) -> None:
        frames: list[_Frame] = []
        self.frames = frames
        # ids of the containers being walked
        self.active = set()
        # id -> height of a container done
        self.heights = {}
        self.enter(value)
        while frames:
            f = frames[-1]
            if f.i < f.n:
                f.i += 1
                self.enter(f.children[f.i - 1])
                continue
            frames.pop()
            oid = id(f.obj)
            self.active.discard(oid)
            height = self.heights[oid] = f.height + 1
            if frames and frames[-1].height < height:
                frames[-1].height = height

    def enter(self, value: Any) -> None:
        t = type(value)
        if t in _SCALARS:
            if t is int and value.bit_length() > MAX_INT_BITS:
                self.fail('int of %d bits (more than %d)'
                          % (value.bit_length(), MAX_INT_BITS))
            return
        oid = id(value)
        frames = self.frames
        if oid in self.active:
            self.fail('value that contains itself')
        height = self.heights.get(oid)
        if height is not None:
            if len(frames) + height > MAX_DEPTH:
                self.fail('nested deeper than %d levels' % MAX_DEPTH)
            if frames and frames[-1].height < height:
                frames[-1].height = height
            return
        if len(frames) >= MAX_DEPTH:
            self.fail('nested deeper than %d levels' % MAX_DEPTH)
        if t is list or t is tuple:
            f = _Frame(value, t, value)
        elif t is dict:
            f = _Frame(value, dict, [x for kv in value.items() for x in kv])
        elif t is set or t is frozenset:
            f = _Frame(value, t, list(value))
        elif t is Instance:
            f = _Frame(value, Instance, [value.state])
        else:
            what = 'a class object' if t is _Global else 'a %s' % t.__name__
            self.fail('%s, which Mailman does not store,' % what)
        frames.append(f)
        self.active.add(oid)


# Reading pickles

# Before 3.12 pickletools decodes the argument of STRING as ASCII and
# refuses the non-ASCII str of a Python 2 pickle; 3.12 decodes it as
# latin-1, as the unpickler does.  This tests for the argument that came
# with that change, not for a version.
if 'encoding' not in inspect.signature(pickletools.read_stringnl).parameters:
    def _read_stringnl(f: IO[bytes]) -> str:
        data = pickletools.read_stringnl(f, decode=False)
        return codecs.escape_decode(data)[0].decode('latin-1')
    pickletools.stringnl.reader = _read_stringnl

_PUTS = frozenset(['PUT', 'BINPUT', 'LONG_BINPUT'])
_GETS = frozenset(['GET', 'BINGET', 'LONG_BINGET'])



def _prescan(data: bytes, start: int) -> int:
    """Return the end of the pickle in data that begins at start.

    Python 3's unpickler grows its memo to the largest PUT index and
    trusts frame lengths, so a few corrupt bytes could make it allocate
    gigabytes; refuse PUT indices beyond the opcode count, GETs of unset
    indices and frames longer than the data.
    """
    fp = io.BytesIO(data)
    fp.seek(start)
    memo: set[int] = set()
    count = 0
    # an int for the opcodes looked at
    arg: Any
    pos: Any
    try:
        for op, arg, pos in pickletools.genops(fp):
            count += 1
            name = op.name
            if name in _PUTS:
                if not 0 <= arg <= count:
                    raise CorruptDataError('memo index %d at %d' % (arg, pos))
                memo.add(arg)
            elif name == 'MEMOIZE':
                memo.add(len(memo))
            elif name in _GETS:
                if arg not in memo:
                    raise CorruptDataError('memo index %d not set at %d'
                                           % (arg, pos))
            elif name == 'FRAME':
                if arg > len(data) - fp.tell():
                    raise CorruptDataError('frame of %d bytes at %d'
                                           % (arg, pos))
    except CorruptDataError:
        raise
    except Exception as e:
        raise CorruptDataError('cannot read the pickle: %s: %s'
                               % (e.__class__.__name__, e)) from e
    return fp.tell()



def _load(data: bytes, start: int) -> tuple[Any, int]:
    end = _prescan(data, start)
    fp = io.BytesIO(data)
    fp.seek(start)
    try:
        value = _Unpickler(fp).load()
        if fp.tell() != end:
            raise CorruptDataError('the pickle ends at %d, not at %d'
                                   % (fp.tell(), end))
        _Walker().walk(value)
    except (CorruptDataError, MemoryError):
        raise
    except Exception as e:
        raise CorruptDataError('cannot read the pickle: %s: %s'
                               % (e.__class__.__name__, e)) from e
    return value, end



def loads_pickle(data: Buffer) -> Any:
    """Return the value of the one pickle in data (bytes-like), in the
    raw form.

    Protocols 0 to 5 are read as far as the values fit the raw form.  Raises
    CorruptDataError for anything that cannot be read, including
    trailing data; a MemoryError is raised as it is.
    """
    data = _as_bytes(data)
    value, end = _load(data, 0)
    if end != len(data):
        raise CorruptDataError('%d bytes after the pickle'
                               % (len(data) - end))
    return value



def load_pickle(fp: IO[bytes]) -> Any:
    """Read one pickle from the seekable binary file fp, as loads_pickle(),
    leaving fp at the end of the pickle (queue entries hold two).

    Each call reads the whole rest of the file: use load_pickles() for a
    stream of many pickles.
    """
    start = fp.tell()
    data = _as_bytes(fp.read())
    value, end = _load(data, 0)
    fp.seek(start + end)
    return value



def load_pickles(fp: IO[bytes]) -> Iterator[Any]:
    """Read the rest of the binary file fp now and return an iterator over
    the raw values of the pickles in it (bounce events are such a stream).
    """
    return _iter_pickles(_as_bytes(fp.read()))



def _iter_pickles(data: bytes) -> Iterator[Any]:
    start = 0
    while start < len(data):
        value, start = _load(data, start)
        yield value


# Marshal

# The most 15-bit digits a long of MAX_INT_BITS bits has.
_MAX_LONG_DIGITS = -(-MAX_INT_BITS // 15)



class _MarshalReader:
    """Python 2's marshal format, versions 0 to 2, for the types Mailman
    stores; code objects and the rest are refused.  Nothing is
    allocated from a length before the data for it has been seen.

    Also Python 3's versions 3 to 5, which mailman2-python3 wrote: their
    str come out as str, their bytes as bytes.  The type code 't' is an
    interned byte string in Python 2 and an interned str in Python 3; a
    type code with FLAG_REF, which only Python 3 writes and writes for
    the dict it is given, tells the two apart.
    """

    def __init__(self, data: bytes) -> None:
        self.data = data
        self.pos = 0
        self.interned: list[bytes] = []
        self.py3 = False
        self.refs: list[Any] = []

    def read(self, n: int) -> bytes:
        if n < 0 or self.pos + n > len(self.data):
            raise CorruptDataError('marshal data truncated at %d'
                                   % self.pos)
        data = self.data[self.pos:self.pos + n]
        self.pos += n
        return data

    def int32(self) -> int:
        return struct.unpack('<i', self.read(4))[0]

    def count(self) -> int:
        n = self.int32()
        if n < 0:
            raise CorruptDataError('negative length at %d' % (self.pos - 4))
        return n

    def scalar(self, code: bytes) -> Any:
        if code == b'N':
            return None
        if code == b'T':
            return True
        if code == b'F':
            return False
        if code == b'i':
            return self.int32()
        if code == b'I':
            return struct.unpack('<q', self.read(8))[0]
        if code == b'l':
            n = self.int32()
            if abs(n) > _MAX_LONG_DIGITS:
                raise CorruptDataError('long of %d digits (more than %d '
                                       'bits)' % (abs(n), MAX_INT_BITS))
            digits = self.read(2 * abs(n))
            value: Any = 0
            for i in range(abs(n) - 1, -1, -1):
                digit = digits[2 * i] | digits[2 * i + 1] << 8
                if digit >= 1 << 15:
                    raise CorruptDataError('bad digit in long')
                value = value << 15 | digit
            if value.bit_length() > MAX_INT_BITS:
                raise CorruptDataError('long of more than %d bits'
                                       % MAX_INT_BITS)
            return -value if n < 0 else value
        if code == b'f':
            text = self.read(self.read(1)[0])
            try:
                return float(text.decode('ascii'))
            except ValueError:
                raise CorruptDataError('bad float %r' % text) from None
        if code == b'g':
            return struct.unpack('<d', self.read(8))[0]
        if code == b's':
            return self.read(self.count())
        if code == b't' and not self.py3:
            value = self.read(self.count())
            self.interned.append(value)
            return value
        if code in b'zZ':
            return self.ascii(self.read(1)[0])
        if code in b'aA':
            return self.ascii(self.count())
        if code == b'r':
            index = self.int32()
            if not 0 <= index < len(self.refs) or self.refs[index] is _NO_KEY:
                raise CorruptDataError('bad reference %d' % index)
            return self.refs[index]
        if code == b'R':
            index = self.int32()
            if not 0 <= index < len(self.interned):
                raise CorruptDataError('bad string reference %d' % index)
            return self.interned[index]
        if code == b'u' or code == b't':
            try:
                return self.read(self.count()).decode('utf-8',
                                                      'surrogatepass')
            except UnicodeDecodeError as e:
                raise CorruptDataError('bad unicode: %s' % e) from e
        if code == b'c':
            raise CorruptDataError('code objects are not read')
        raise CorruptDataError('unknown or unsupported marshal type %r at %d'
                               % (code, self.pos - 1))

    def ascii(self, n: int) -> str:
        try:
            return self.read(n).decode('ascii')
        except UnicodeDecodeError as e:
            raise CorruptDataError('bad ASCII string: %s' % e) from e

    def ref(self, flagged: bool) -> int | None:
        # Python 3 numbers the objects with FLAG_REF in the order they
        # begin; a container's own number is filled in when it ends.
        if not flagged:
            return None
        self.refs.append(_NO_KEY)
        return len(self.refs) - 1

    def done(self, ref: int | None, value: Any) -> Any:
        if ref is not None:
            self.refs[ref] = value
        return value

    def load(self) -> Any:
        # Frames: (kind, items, count, ref) or (dict, dict, [pending key],
        # ref).
        stack: list[Any] = []
        while True:
            code = self.read(1)
            flagged = code[0] & 0x80 != 0
            if flagged:
                self.py3 = True
                code = bytes([code[0] & 0x7f])
            if code in b'([{)':
                if len(stack) >= MAX_DEPTH:
                    raise CorruptDataError('nested deeper than %d levels'
                                           % MAX_DEPTH)
                ref = self.ref(flagged)
                if code == b'{':
                    stack.append((dict, {}, [_NO_KEY], ref))
                    continue
                n = self.read(1)[0] if code == b')' else self.count()
                kind = list if code == b'[' else tuple
                if n:
                    stack.append((kind, [], n, ref))
                    continue
                value: Any = self.done(ref, kind())
            elif code == b'0':
                if not stack or stack[-1][0] is not dict \
                        or stack[-1][2][0] is not _NO_KEY:
                    raise CorruptDataError('unexpected NULL at %d'
                                           % (self.pos - 1))
                _, value, _, ref = stack.pop()
                self.done(ref, value)
            else:
                ref = self.ref(flagged)
                value = self.done(ref, self.scalar(code))
            while stack:
                kind, items, extra, ref = stack[-1]
                if kind is dict:
                    if extra[0] is _NO_KEY:
                        try:
                            hash(value)
                        except TypeError:
                            raise CorruptDataError(
                                'unhashable dict key') from None
                        extra[0] = value
                    else:
                        items[extra[0]] = value
                        extra[0] = _NO_KEY
                    break
                items.append(value)
                if len(items) < extra:
                    break
                stack.pop()
                value = self.done(ref, kind(items))
            else:
                return value


_NO_KEY = object()



def loads_marshal(data: Buffer) -> Any:
    """Return the raw value of the marshal blob data (bytes-like) of
    Python 2 (version 0 to 2) or Python 3 (version 3 to 5).  Raises
    CorruptDataError if it cannot be read.
    """
    reader = _MarshalReader(_as_bytes(data))
    value = reader.load()
    if reader.pos != len(reader.data):
        raise CorruptDataError('%d bytes after the marshal data'
                               % (len(reader.data) - reader.pos))
    return value



def load_marshal(fp: IO[bytes]) -> Any:
    """As loads_marshal(), for the rest of the binary file fp."""
    return loads_marshal(fp.read())


# Writing



class _Pickler(pickle.Pickler):
    # Refuses the types the readers refuse, so that no file is written
    # that cannot be read.  The hook is not called for the built-in
    # scalars and containers nor for an object pickled before.  So the
    # check is by type only: an int beyond MAX_INT_BITS, a container
    # that contains itself, nesting beyond MAX_DEPTH and a whitelisted
    # class stored after one of its instances are written all the same.
    _class: type | None = None

    def reducer_override(self, obj: Any) -> Any:
        expected, self._class = self._class, None
        if obj is expected:
            return NotImplemented
        t = type(obj)
        if (t.__module__, t.__qualname__) in WHITELIST:
            # Its class, unless pickled before, comes next.
            self._class = t
            return NotImplemented
        raise TypeError('%s is a %s.%s, which Mailman does not store'
                        % (_short(obj), t.__module__, t.__qualname__))



def dumps(value: Any) -> bytes:
    """Return value pickled with Python 3's pickle at protocol PROTOCOL.

    Raises TypeError for a value of a type the readers refuse.
    """
    fp = io.BytesIO()
    dump(value, fp)
    return fp.getvalue()



def dump(value: Any, fp: IO[bytes]) -> None:
    """As dumps(), written to the binary file fp."""
    _Pickler(fp, PROTOCOL).dump(value)
