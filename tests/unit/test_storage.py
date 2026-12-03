# -*- coding: utf-8 -*-
"""Mailman.Storage, reading the pickle and marshal data of Python 2.

The reading tests load every pickle and marshal file of the fixtures:
the old formats under tests/fixtures/oldfmt and the files of the
installation snapshots tests/fixtures/upgrade/<release>.tar.gz, which
are read from the archives in memory.  The pickled HyperArch articles
inside the marshalled archive databases are loaded too.

The tests that run /usr/bin/python2 (skipped without it) let Python 2.7
pickle and marshal values of every type of the raw form, with stub
classic classes standing in for the classes of Mailman, and pickle
messages built by its email package; the readers must load them as the
values the raw form stands for.
"""

import copy
import io
import json
import marshal
import os
import pickle
import pickletools
import re
import shutil
import struct
import subprocess
import sys
import tarfile
import tempfile
import time
import unittest

from mmtest import env

OLDFMT = os.path.join(env.SRC, 'tests', 'fixtures', 'oldfmt')
UPGRADE = os.path.join(env.SRC, 'tests', 'fixtures', 'upgrade')
PYTHON2 = '/usr/bin/python2'

# Bound by StorageTestCase.setUpClass, once Mailman's paths are set up.
Storage = None



class StorageTestCase(unittest.TestCase):
    """Imports Mailman.Storage the way the installed scripts find it;
    nothing of the installation's state is used."""

    @classmethod
    def setUpClass(cls):
        global Storage
        bindir = env.bin_path('')
        if bindir not in sys.path:
            sys.path.insert(0, bindir)
        import paths                                   # noqa: F401
        from Mailman import Storage as module
        Storage = module

    def assertTypedEqual(self, first, second, msg=None):
        self.assertEqual(typed(first), typed(second), msg)



def typed(value):
    """value with the type of every element made explicit, so that
    1, 1.0 and True, or nan and nan, compare as Python 2 types would."""
    t = type(value)
    if t is float:
        return ('float', repr(value))
    if t in (list, tuple):
        return (t.__name__, [typed(x) for x in value])
    if t is dict:
        return ('dict', sorted(((typed(k), typed(v))
                                for k, v in value.items()), key=repr))
    if t.__name__ == 'Instance':
        return ('Instance', value.module, value.name, typed(value.state))
    return (t.__name__, value)


# Fixtures



def _kind(name):
    """'marshal', 'pickle' (one pickle or a stream of them) or None."""
    parts = name.split('/')
    if 'database' in parts or name.endswith('.db'):
        return 'marshal'
    if name.endswith(('.pck', '.pck.last', '.bak')):
        return 'pickle'
    return None


# Snapshots of mailman2-python3: Python 3's pickles, which the
# fixture-wide tests (what Python 2 wrote, and how many files of each
# kind) are not about.  Mm2Py3Test reads them.
MM2PY3_SNAPSHOTS = ('jaredmauch', 'cpanel')



class _Plain(object):
    pass



class _PlainUnpickler(pickle.Unpickler):
    def find_class(self, module, name):
        if module == 'Mailman.Message':
            import email.message
            return email.message.Message
        if module.partition('.')[0] == 'Mailman':
            return type(name, (_Plain,), {'__module__': module})
        return pickle.Unpickler.find_class(self, module, name)



def plain_loads(data):
    """What Python 3's own pickle gives for each pickle in data, written
    by mailman2-python3: its values as they are, its messages as
    messages of the email package and the instances of Mailman's other
    classes as objects with the same attributes.  (For the fixtures
    only: this unpickler imports what the data names.)"""
    fp = io.BytesIO(data)
    found = []
    while fp.tell() < len(data):
        found.append(_PlainUnpickler(fp).load())
    return found



def plain_load(data):
    [value] = plain_loads(data)
    return value



def plain_form(value):
    """value in a form that compares the type of everything in it: for
    what a loader of Storage returns and what plain_loads() gives."""
    import email.message
    if isinstance(value, email.message.Message):
        return ('message', value.as_bytes())
    if isinstance(value, dict):
        return {plain_form(k): plain_form(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return (type(value).__name__, tuple(plain_form(v) for v in value))
    if type(value).__module__.partition('.')[0] == 'Mailman':
        attrs = getattr(value, '__dict__', None)
        if attrs is None:
            attrs = {name: getattr(value, name)
                     for name in value.__slots__ if hasattr(value, name)}
        return (type(value).__name__, plain_form(attrs))
    return (type(value).__name__, value)



def python2_snapshots():
    """The releases of the snapshots that Python 2 wrote, sorted."""
    return [fn[:-len('.tar.gz')] for fn in sorted(os.listdir(UPGRADE))
            if fn.endswith('.tar.gz')
            and fn[:-len('.tar.gz')] not in MM2PY3_SNAPSHOTS]


_FIXTURES = None



def fixture_files():
    """[(label, kind, data)] for every pickle and marshal file of the
    fixtures, the corrupt config-corrupt.pck included."""
    global _FIXTURES
    if _FIXTURES is None:
        found = []
        for dirpath, dirnames, filenames in os.walk(OLDFMT):
            dirnames.sort()
            for fn in sorted(filenames):
                path = os.path.join(dirpath, fn)
                rel = os.path.relpath(path, OLDFMT)
                kind = _kind(rel)
                if kind:
                    with open(path, 'rb') as fp:
                        found.append(('oldfmt/' + rel, kind, fp.read()))
        for release in python2_snapshots():
            with tarfile.open(os.path.join(UPGRADE, release + '.tar.gz'),
                              'r:gz') as tar:
                for member in tar.getmembers():
                    kind = _kind(member.name)
                    if member.isfile() and kind:
                        data = tar.extractfile(member).read()
                        found.append((release + '/' + member.name, kind,
                                      data))
        _FIXTURES = found
    return _FIXTURES


CORRUPT = 'oldfmt/config-corrupt.pck'



def fixture(label):
    for name, kind, data in fixture_files():
        if name == label:
            return data
    raise KeyError(label)



def split_pickles(data):
    """The pickles of a stream, each as bytes (pickletools only)."""
    out = []
    fp = io.BytesIO(data)
    while fp.tell() < len(data):
        start = fp.tell()
        for op, arg, pos in pickletools.genops(fp):
            if op.name == 'STOP':
                break
        out.append(data[start:fp.tell()])
    return out



def globals_of(pk):
    """The (module, name) operands of GLOBAL and INST in pickle pk."""
    found = set()
    for op, arg, pos in pickletools.genops(io.BytesIO(pk)):
        if op.name in ('GLOBAL', 'INST'):
            found.add(tuple(arg.split(' ', 1)))
    return found



def fixture_pickles():
    """[(label, bytes)]: every pickle of the fixtures, one per element
    of a stream and one per pickled article of an archive database."""
    out = []
    for label, kind, data in fixture_files():
        if label == CORRUPT:
            continue
        if kind == 'pickle':
            for i, pk in enumerate(split_pickles(data)):
                out.append(('%s#%d' % (label, i), pk))
        elif label.endswith('-article'):
            articles = Storage.loads_marshal(data)
            for key in sorted(articles):
                out.append(('%s#%s' % (label, key.decode('ascii')),
                            articles[key]))
    return out



def instances_in(value, found=None):
    """The (module, name) of every Instance in a raw value."""
    if found is None:
        found = set()
    if isinstance(value, Storage.Instance):
        found.add((value.module, value.name))
        instances_in(value.state, found)
    elif isinstance(value, dict):
        for k, v in value.items():
            instances_in(k, found)
            instances_in(v, found)
    elif isinstance(value, (list, tuple)):
        for v in value:
            instances_in(v, found)
    return found



def nested_list(depth):
    value = []
    for _ in range(depth - 1):
        value = [value]
    return value



def list_depth(value):
    depth = 0
    while isinstance(value, list):
        depth += 1
        value = value[0] if value else None
    return depth



class ReadFixturesTest(StorageTestCase):
    """Every pickle and marshal file of the fixtures loads."""

    def test_every_pickle_file_loads(self):
        files = streams = 0
        for label, kind, data in fixture_files():
            if kind != 'pickle' or label == CORRUPT:
                continue
            with self.subTest(label):
                loaded = list(Storage.load_pickles(io.BytesIO(data)))
                self.assertEqual(len(loaded), len(split_pickles(data)))
                files += 1
                streams += len(loaded) > 1
        self.assertGreaterEqual(files, 177)
        self.assertGreaterEqual(streams, 15)

    def test_every_marshal_file_loads(self):
        files = articles = 0
        for label, kind, data in fixture_files():
            if kind != 'marshal':
                continue
            with self.subTest(label):
                value = Storage.loads_marshal(data)
                self.assertIs(type(value), dict)
                files += 1
                if label.endswith('-article'):
                    for key, pk in value.items():
                        self.assertIs(type(key), bytes)
                        article = Storage.loads_pickle(pk)
                        self.assertEqual(
                            (article.module, article.name),
                            ('Mailman.Archiver.HyperArch', 'Article'))
                        articles += 1
        self.assertGreaterEqual(files, 250)
        self.assertGreaterEqual(articles, 96)

    def test_load_pickle_reads_one_pickle_of_a_stream(self):
        # a queue entry: the message, then its metadata
        data = fixture('2.1.39/qfiles/shunt/1795539677.696217+'
                       '118875999bd8ab895c478462a0a3a5986acfa3f1.pck')
        first, second = split_pickles(data)
        fp = io.BytesIO(data)
        msg = Storage.load_pickle(fp)
        self.assertEqual(fp.tell(), len(first))
        meta = Storage.load_pickle(fp)
        self.assertEqual(fp.tell(), len(data))
        self.assertEqual((msg.module, msg.name),
                         ('Mailman.Message', 'Message'))
        self.assertIs(type(meta), dict)
        self.assertEqual(list(Storage.load_pickles(io.BytesIO(data))),
                         [msg, meta])

    def test_globals_are_whitelisted(self):
        found = set()
        for label, pk in fixture_pickles():
            found |= globals_of(pk)
        self.assertTrue(found <= Storage.WHITELIST,
                        found - Storage.WHITELIST)
        self.assertEqual(found, {
            ('Mailman.Bouncer', '_BounceInfo'),
            ('Mailman.Message', 'Message'),
            ('Mailman.Message', 'UserNotification'),
            ('Mailman.UserDesc', 'UserDesc'),
            ('Mailman.Archiver.HyperArch', 'Article'),
            ('email.Header', 'Header'),
            ('email.Charset', 'Charset'),
        })

    def test_loaded_instances_are_whitelisted(self):
        found = set()
        for label, pk in fixture_pickles():
            instances_in(Storage.loads_pickle(pk), found)
        self.assertTrue(found <= Storage.WHITELIST)
        self.assertEqual(len(found), 7)

    def test_oldfmt_config(self):
        self.assertTypedEqual(
            Storage.loads_pickle(fixture('oldfmt/config-good.pck.last')), {
                b'available_languages': [b'en'],
                b'bounce_info': {},
                b'data_version': 96,
                b'delivery_status': {},
                b'description': b'A list saved by Mailman 2.1.9',
                b'digest_members': {b'carol@example.com': 0},
                b'host_name': b'lists.example.com',
                b'info': b'',
                b'language': {b'alice@example.com': b'en',
                              b'bob.smith@example.com': b'en',
                              b'carol@example.com': b'en'},
                b'members': {b'alice@example.com': 0,
                             b'bob.smith@example.com':
                             b'Bob.Smith@example.com'},
                b'moderator': [],
                b'next_request_id': 1,
                b'owner': [b'owner@example.com'],
                b'password': b'49535b2c0be86253e5fc67aa0158ddd57e06b57c',
                b'passwords': {b'alice@example.com': b'alicepw',
                               b'bob.smith@example.com': b'bobpw',
                               b'carol@example.com': b'carolpw'},
                b'preferred_language': b'en',
                b'real_name': b'Rescued',
                b'subject_prefix': b'[Rescued] ',
                b'user_options': {b'carol@example.com': 8},
                b'usernames': {b'alice@example.com': b'Alice'},
                b'useropts_version': 1,
                b'web_page_url': b'http://lists.example.com/mailman/',
            })

    def test_config_of_2_1_39(self):
        # unicode next to 8-bit str, and _BounceInfo instances
        config = Storage.loads_pickle(fixture('2.1.39/lists/rich/config.pck'))
        self.assertTypedEqual(config[b'subject_prefix'], '[rich] ')
        self.assertTypedEqual(config[b'description'],
                              b'Reichhaltige Liste f\xfcr \xdcberg\xe4nge')
        bounce_info = Storage.Instance('Mailman.Bouncer', '_BounceInfo', {
            'member': b'grace@example.com',
            'score': 0,
            'date': (2026, 11, 24),
            'noticesleft': 2,
            'lastnotice': (2026, 11, 24),
            'cookie': b'3bb45210dd590417c13aa0e6c8710fff5a306e55',
        })
        self.assertTypedEqual(config[b'bounce_info'], {
            b'ivan@example.com': Storage.Instance(
                'Mailman.Bouncer', '_BounceInfo', {
                    'member': b'ivan@example.com',
                    'score': 1.0,
                    'date': (2026, 11, 24),
                    'noticesleft': 3,
                    'lastnotice': (1970, 1, 2),
                    'cookie': None,
                }),
            b'grace@example.com': bounce_info,
        })
        config = Storage.loads_pickle(
            fixture('2.1.39/lists/russian/config.pck'))
        self.assertTypedEqual(config[b'usernames'], {
            b'john@example.com': 'John Smith',
            b'smirnov@example.ru':
                '\u0421\u0435\u0440\u0433\u0435\u0439 '
                '\u0421\u043c\u0438\u0440\u043d\u043e\u0432'.encode(),
            b'kuznetsova@example.ru':
                '\u041e\u043b\u044c\u0433\u0430 '
                '\u041a\u0443\u0437\u043d\u0435\u0446\u043e\u0432\u0430'
                .encode(),
            b'petrov@example.ru': '\u041f\u0451\u0442\u0440 '
                                  '\u041f\u0435\u0442\u0440\u043e\u0432',
            b'sidorova@example.ru': '\u0410\u043d\u043d\u0430 '
                                    '\u0421\u0438\u0434\u043e\u0440\u043e'
                                    '\u0432\u0430',
            b'ivanov@example.ru': '\u0418\u0432\u0430\u043d '
                                  '\u0418\u0432\u0430\u043d\u043e\u0432',
        })

    def test_oldfmt_pending(self):
        def userdesc(address, fullname, password, digest):
            return Storage.Instance('Mailman.UserDesc', 'UserDesc', {
                'address': address, 'fullname': fullname,
                'password': password, 'digest': digest, 'language': b'en'})
        self.assertTypedEqual(
            Storage.loads_pickle(fixture('oldfmt/pending.pck')), {
                b'0034dd45cd730f78b7e7ee22ca9f9a64fbef6396': (),
                b'3a76c55af7849475d2eca44b2fd1dc005c966809': (b'H', 99),
                b'5184640bd984fcd3e29738e1ac309b4d8e4eaaff': (b'H', 1),
                b'63281777d895fb2afb06a66f789a8f64dee36786': (
                    b'S', userdesc(b'alice@example.com', b'Alice Old',
                                   b'alicepw', 1)),
                b'82b9419422d8dbe5081472c16d8c430a746a1f16': (
                    b'S', userdesc(b'victor@example.com', b'Victor Old',
                                   b'victorpw', 0)),
                b'8c58d03096d0169885dcb3da8b65d355c1882b88': (
                    b'E', b'oldlist', b'bob@example.com'),
                b'98a22a3238daf513b64b7a7738ffb17fbac3346c': (
                    b'C', b'alice@example.com', b'alice@example.net', 0),
                b'cb18d5daacd9e45617adbb144c729eb7b53daa6d': (b'H', 1),
                b'ed9ce4c74a8a1535aa37f1c76a1d6c61a8856eee': (
                    b'U', b'alice@example.com'),
                b'evictions': {
                    b'0034dd45cd730f78b7e7ee22ca9f9a64fbef6396': 1075259208.0,
                    b'3a76c55af7849475d2eca44b2fd1dc005c966809': 1075259207.0,
                    b'5184640bd984fcd3e29738e1ac309b4d8e4eaaff': 1075259206.0,
                    b'63281777d895fb2afb06a66f789a8f64dee36786': 1075259201.0,
                    b'82b9419422d8dbe5081472c16d8c430a746a1f16': 1075259200.0,
                    b'8c58d03096d0169885dcb3da8b65d355c1882b88': 1075259204.0,
                    b'98a22a3238daf513b64b7a7738ffb17fbac3346c': 1075259203.0,
                    b'cb18d5daacd9e45617adbb144c729eb7b53daa6d': 1075259205.0,
                    b'ed9ce4c74a8a1535aa37f1c76a1d6c61a8856eee': 1075259202.0,
                },
                b'version': 1,
            })

    def test_pending_of_2_1_39(self):
        pending = Storage.loads_pickle(
            fixture('2.1.39/lists/plain/pending.pck'))
        self.assertTypedEqual(
            pending[b'76d4f655e305014d373ca3694c2692a18e9e0365'],
            (b'S', Storage.Instance('Mailman.UserDesc', 'UserDesc', {
                'address': b'victor@example.com',
                'fullname': 'Victor Pending',
                'password': b'victor-pw',
                'digest': 0,
                'language': b'en'})))
        pending = Storage.loads_pickle(
            fixture('2.1.39/lists/rich/pending.pck'))
        op, member, msg = pending[b'bcc53f1a3cee200e7556baec6313add3b71de821']
        self.assertEqual((op, member), (b'P', b'grace@example.com'))
        self.assertEqual((msg.module, msg.name),
                         ('Mailman.Message', 'Message'))
        self.assertIn('_headers', msg.state)
        self.assertTrue(all(type(k) is str for k in msg.state))

    def test_oldfmt_request(self):
        self.assertTypedEqual(
            Storage.loads_pickle(fixture('oldfmt/request-new.pck')), {
                b'version': (0, 1),
                5: (2, (1012345680.75, b'frank@example.com', b'Frank Old',
                        b'frankpw', 0, b'fr')),
                7: (1, (1012345682.125, b'hank@example.com', b'Too big',
                        b"Message body is too big: 50000 bytes but there's"
                        b" a limit of 40 KB",
                        b'heldmsg-oldlist-7.txt',
                        {b'listname': b'oldlist', b'tolist': 1})),
                8: (3, b'ivan@example.com'),
            })

    def test_request_db_with_string_references(self):
        # Python 2.4 and later marshal interned strings as 't' and
        # repeat them as 'R' references: both are Python 2 str.
        data = fixture('2.1.3/lists/rich/request.db')
        self.assertIn(b'R\x00\x00\x00\x00', data)
        requests = Storage.load_marshal(io.BytesIO(data))
        self.assertEqual(sorted(requests, key=repr), [1, 2, b'version'])
        op, (when, sender, subject, reason, filename, msgdata) = requests[1]
        self.assertTypedEqual((op, when, sender, filename),
                              (1, 1795539661.57598, b'stranger@example.net',
                               b'heldmsg-rich-1.pck'))
        self.assertTypedEqual(msgdata[b'lang'], b'de')
        self.assertTypedEqual(msgdata[b'version'], 3)
        self.assertTypedEqual(msgdata[b'pipeline'][:3],
                              [b'Hold', b'MimeDel', b'Emergency'])
        self.assertTrue(all(type(k) is bytes for k in msgdata))



class CorruptDataTest(StorageTestCase):
    """What is not a complete pickle or marshal blob raises
    CorruptDataError, with the reason as __cause__ where there is one."""

    def assertCorrupt(self, func, *args):
        with self.assertRaises(Storage.CorruptDataError) as cm:
            func(*args)
        return cm.exception

    def test_truncated_config(self):
        e = self.assertCorrupt(Storage.loads_pickle, fixture(CORRUPT))
        self.assertIsNotNone(e.__cause__)
        self.assertCorrupt(Storage.load_pickle,
                           io.BytesIO(fixture(CORRUPT)))
        with self.assertRaises(Storage.CorruptDataError):
            list(Storage.load_pickles(io.BytesIO(fixture(CORRUPT))))

    def test_every_truncation_of_a_pickle(self):
        for name in ('oldfmt/config-good.pck.last', 'oldfmt/pending.pck'):
            data = fixture(name)
            for n in range(len(data)):
                with self.subTest(name, n=n):
                    self.assertCorrupt(Storage.loads_pickle, data[:n])

    def test_every_truncation_of_a_marshal_file(self):
        for name in ('oldfmt/config.db', '2.1.3/lists/rich/request.db'):
            data = fixture(name)
            for n in range(len(data)):
                with self.subTest(name, n=n):
                    self.assertCorrupt(Storage.loads_marshal, data[:n])

    def test_empty(self):
        self.assertCorrupt(Storage.loads_pickle, b'')
        self.assertCorrupt(Storage.load_pickle, io.BytesIO())
        self.assertCorrupt(Storage.loads_marshal, b'')
        self.assertCorrupt(Storage.load_marshal, io.BytesIO())
        # an empty stream holds no pickle: nothing to iterate over
        self.assertEqual(list(Storage.load_pickles(io.BytesIO())), [])

    def test_trailing_data(self):
        pk = fixture('oldfmt/request-new.pck')
        self.assertCorrupt(Storage.loads_pickle, pk + b'x')
        self.assertCorrupt(Storage.loads_marshal,
                           fixture('oldfmt/config.db') + b'N')
        records = Storage.load_pickles(io.BytesIO(pk + b'garbage'))
        self.assertEqual(next(records), Storage.loads_pickle(pk))
        self.assertRaises(Storage.CorruptDataError, next, records)

    def test_not_a_pickle(self):
        for data in (b'hello world', b'\x00' * 10, b'\xff\xfe\xfd',
                     b'(lp1\n', b'}q\x01(U\x01aq\x02', b'0.', b'a.',
                     b'S\'unterminated\n.', b'Ifoo\n.'):
            with self.subTest(data=data):
                self.assertCorrupt(Storage.loads_pickle, data)

    def test_not_marshal_data(self):
        for data in (b'hello', b'\x00', b'?', b'0', b'(\x01\x00\x00\x00',
                     b'{N', b'i\x01\x00'):
            with self.subTest(data=data):
                self.assertCorrupt(Storage.loads_marshal, data)



class HostilePickleTest(StorageTestCase):
    """A pickle may come from anyone who could write an old installation's
    files.  No global outside WHITELIST is resolved, nothing is imported
    and the stand-ins run no code of the pickle."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir)
        self.marker = os.path.join(self.dir, 'pwned')

    def assertRefused(self, data):
        with self.assertRaises(Storage.CorruptDataError) as cm:
            Storage.loads_pickle(data)
        self.assertFalse(os.path.exists(self.marker))
        return cm.exception

    def test_os_system(self):
        cmd = ('touch %s' % self.marker).encode()
        self.assertRefused(b"cos\nsystem\n(S'%s'\ntR." % cmd)
        self.assertRefused(b'cposix\nsystem\n(U%c%stR.' % (len(cmd), cmd))

    def test_eval(self):
        code = ("open(%r, 'w')" % self.marker).encode()
        for module in (b'__builtin__', b'builtins'):
            self.assertRefused(b"c%s\neval\n(S'%s'\ntR." % (module, code))

    def test_subprocess(self):
        self.assertRefused(b"csubprocess\nPopen\n((S'touch'\nS'%s'\nltR."
                           % self.marker.encode())

    def test_copy_reg_reconstructor_and_set(self):
        self.assertRefused(b'ccopy_reg\n_reconstructor\n(c__builtin__\n'
                           b'object\nNtR.')
        self.assertRefused(b'c__builtin__\nset\n((lI1\natR.')

    def test_nothing_is_imported(self):
        # The module exists and importing it would leave a marker.
        name = 'mailman_storage_test_never_imported'
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp)
        marker = os.path.join(tmp, 'imported')
        with open(os.path.join(tmp, name + '.py'), 'w') as fp:
            fp.write('open(%r, "w").close()\ndef f(): pass\n' % marker)
        sys.path.insert(0, tmp)
        self.addCleanup(sys.path.remove, tmp)
        self.addCleanup(sys.modules.pop, name, None)
        self.assertRefused(b'c%s\nf\n.' % name.encode())
        self.assertRefused(b'(i%s\nf\n.' % name.encode())
        self.assertNotIn(name, sys.modules)
        self.assertFalse(os.path.exists(marker))
        # Python's own unpickler does import it.
        pickle.loads(b'c%s\nf\n.' % name.encode())
        self.assertTrue(os.path.exists(marker))

    def test_whitelisted_class_called_with_arguments(self):
        # REDUCE, INST and OBJ with arguments would run the class's
        # __init__ in Python 2; no class of Mailman's data has
        # __getinitargs__, so arguments are refused.
        self.assertRefused(b"cMailman.UserDesc\nUserDesc\n(S'x'\ntR.")
        self.assertRefused(b"(S'x'\niMailman.UserDesc\nUserDesc\n.")
        self.assertRefused(b"(cMailman.UserDesc\nUserDesc\nS'x'\no.")

    def test_whitelisted_class_reduced_without_arguments(self):
        # indistinguishable from OBJ: a stand-in without state
        self.assertEqual(
            Storage.loads_pickle(b'cMailman.UserDesc\nUserDesc\n)R.'),
            Storage.Instance('Mailman.UserDesc', 'UserDesc', {}))

    def test_newobj_and_extensions(self):
        # NEWOBJ without arguments is how Python 3 writes an instance
        # from protocol 2 on.
        self.assertEqual(
            Storage.loads_pickle(b'\x80\x02cMailman.UserDesc\nUserDesc\n'
                                 b')\x81.'),
            Storage.Instance('Mailman.UserDesc', 'UserDesc', {}))
        self.assertRefused(b'\x80\x02cMailman.UserDesc\nUserDesc\n'
                           b'U\x01x\x85\x81.')
        self.assertRefused(b'\x80\x04cMailman.UserDesc\nUserDesc\n'
                           # NEWOBJ_EX
                           b')}U\x01aK\x01s\x92.')
        self.assertRefused(b'\x80\x02cos\nsystem\n)\x81.')
        self.assertRefused(b'\x80\x02\x82\x01.')
        self.assertRefused(b'Pfoo\n.')

    def test_class_object_as_a_value(self):
        self.assertRefused(b'cMailman.UserDesc\nUserDesc\n.')
        self.assertRefused(b'(lcMailman.UserDesc\nUserDesc\na.')

    def test_build_on_the_class(self):
        self.assertRefused(b"cMailman.UserDesc\nUserDesc\n(dS'x'\nI1\nsb.")
        self.assertRefused(b"cMailman.UserDesc\nUserDesc\n(N(dS'x'\nI1\n"
                           b"stb.")

    def test_build_cannot_reach_the_stand_in(self):
        # The state is stored as data, whatever its keys are named.
        inst = Storage.loads_pickle(
            b"(iMailman.UserDesc\nUserDesc\n(dS'__class__'\nS'x'\n"
            b"sS'__dict__'\n(dsS'__setstate__'\nNsS'module'\nS'os'\n"
            b"sS'state'\nI1\nsb.")
        self.assertIs(type(inst), Storage.Instance)
        self.assertEqual((inst.module, inst.name),
                         ('Mailman.UserDesc', 'UserDesc'))
        self.assertEqual(inst.state, {'__class__': b'x', '__dict__': {},
                                      '__setstate__': None,
                                      'module': b'os', 'state': 1})
        # a (state, slotstate) pair does not set attributes either
        inst = Storage.loads_pickle(
            b"(iMailman.UserDesc\nUserDesc\n(N(dS'module'\nS'os'\nstb.")
        self.assertEqual(inst.module, 'Mailman.UserDesc')
        self.assertEqual(inst.state, (None, {b'module': b'os'}))

    def test_attribute_names_must_be_ascii_str(self):
        self.assertRefused(b"(iMailman.UserDesc\nUserDesc\n(dS'\\xff'\n"
                           b"I1\nsb.")
        self.assertRefused(b"(iMailman.UserDesc\nUserDesc\n(dV\\u00e9\n"
                           b"I1\nsb.")
        # Python 3 writes the names as text.
        self.assertEqual(
            Storage.loads_pickle(b"(iMailman.UserDesc\nUserDesc\n(dVname\n"
                                 b"I1\nsb.").state, {'name': 1})
        self.assertRefused(b"(iMailman.UserDesc\nUserDesc\n(dI1\nI1\nsb.")

    def test_huge_lengths(self):
        self.assertRefused(b'T\xff\xff\xff\x7fabc.')
        self.assertRefused(b'X\xff\xff\xff\xffabc.')
        self.assertRefused(b'S' + b'a' * 100000)

    def test_cycles(self):
        # a list containing itself; a dict containing itself
        self.assertRefused(b']q\x01h\x01a.')
        self.assertRefused(b'}q\x01U\x01ah\x01s.')

    def test_deep_nesting(self):
        limit = Storage.MAX_DEPTH
        deep = b'(' * (limit - 1) + b']' + b'l' * (limit - 1) + b'.'
        self.assertEqual(list_depth(Storage.loads_pickle(deep)), limit)
        self.assertRefused(b'(' * limit + b']' + b'l' * limit + b'.')
        self.assertRefused(b'(' * 100000 + b']' + b'l' * 100000 + b'.')

    def test_python3_pickles(self):
        # Plain values of a Python 3 pickle read like Python 2's, and
        # so do its sets; the rest of what Python 2 could not have
        # written is refused.
        self.assertTypedEqual(
            Storage.loads_pickle(
                b'\x80\x03}q\x00(X\x01\x00\x00\x00aq\x01C\x01xq\x02u.'),
            {'a': b'x'})
        self.assertTypedEqual(
            Storage.loads_pickle(b'\x80\x04\x8f(K\x01K\x02\x90.'), {1, 2})
        self.assertTypedEqual(
            Storage.loads_pickle(b'\x80\x04(K\x01\x91.'), frozenset([1]))
        for data in (b'\x80\x05\x96\x01\x00\x00\x00\x00\x00\x00\x00x.',
                     # buffer
                     b'\x80\x05\x97.',
                     b'\x80\x04\x8c\x08builtins\x8c\x03len\x93.'):
            with self.subTest(data=data):
                self.assertRefused(data)

    def test_protocol_2(self):
        self.assertTypedEqual(
            Storage.loads_pickle(b'\x80\x02]q\x00(\x88\x89\x8a\x02\x00\x01'
                                 b'K\x01\x85K\x02K\x03\x86e.'),
            [True, False, 256, (1,), (2, 3)])

    def test_big_ints(self):
        limit = Storage.MAX_INT_BITS
        self.assertEqual(
            Storage.loads_pickle(b'L%dL\n.' % (2**limit - 1)), 2**limit - 1)
        self.assertRefused(b'L%dL\n.' % 2**limit)
        self.assertRefused(b'L' + b'9' * 5000 + b'L\n.')
        long4 = b'\x8b' + struct.pack('<i', 4000) + b'\x01' * 4000
        self.assertRefused(b'\x80\x02' + long4 + b'.')
        # the message names a key that repr() could not show
        e = self.assertRefused(b'\x80\x04}' + long4 + b'\x8fs.')
        self.assertIn('int of 31993 bits', str(e))

    def test_bytes_like_data_only(self):
        self.assertEqual(Storage.loads_pickle(bytearray(b'K\x01.')), 1)
        self.assertEqual(Storage.loads_pickle(memoryview(b'K\x01.')), 1)
        for data in (3, 'K\x01.', None):
            with self.subTest(data=data):
                self.assertRaises(TypeError, Storage.loads_pickle, data)
                self.assertRaises(TypeError, Storage.loads_marshal, data)



class Mm2Py3Test(StorageTestCase):
    """What mailman2-python3 (jaredmauch's and its cPanel fork) writes:
    Python 3's pickles of the same classes and Python 3's marshal.  The
    snapshots of tests/fixtures/upgrade hold its files; here are the
    shapes one by one, pickled by this Python."""

    def test_reconstructor(self):
        # Protocols 0 and 1: copy_reg._reconstructor and a BUILD.
        from Mailman.Bouncer import _BounceInfo
        info = _BounceInfo('a@example.com', 1.0, (2026, 11, 27), 3)
        for proto in (0, 1):
            for fix_imports in (True, False):
                raw = Storage.loads_pickle(pickle.dumps(
                    {'b': info}, proto, fix_imports=fix_imports))['b']
                self.assertEqual((raw.module, raw.name),
                                 ('Mailman.Bouncer', '_BounceInfo'))
                self.assertEqual(raw.state['member'], 'a@example.com')
                self.assertEqual(raw.state['score'], 1.0)
        # only for a whitelisted class, the base object and no state
        for data in (
                b'ccopy_reg\n_reconstructor\n(cMailman.UserDesc\nUserDesc\n'
                b'cMailman.UserDesc\nUserDesc\nNtR.',
                b'ccopy_reg\n_reconstructor\n(cMailman.UserDesc\nUserDesc\n'
                b'c__builtin__\nobject\nI1\ntR.',
                b'ccopy_reg\n_reconstructor\n(c__builtin__\nobject\n'
                b'c__builtin__\nobject\nNtR.',
                # object is nothing but the second argument
                b'c__builtin__\nobject\n.',
                b'c__builtin__\nobject\n(tR.',
                b'\x80\x02c__builtin__\nobject\n)\x81.',
                b'ccopy_reg\n_reconstructor\n.'):
            with self.assertRaises(Storage.CorruptDataError, msg=data):
                Storage.loads_pickle(data)

    def test_bytes(self):
        # Protocols 0 to 2 have no opcode for bytes: _codecs.encode() of
        # the Latin-1 text, bytes() for the empty one.
        value = {'k': [b'', b'caf\xc3\xa9 \xff\x00', 'text']}
        for proto in (0, 1, 2):
            for fix_imports in (True, False):
                self.assertEqual(Storage.loads_pickle(pickle.dumps(
                    value, proto, fix_imports=fix_imports)), value)
        for data in (
                # another codec
                b'c_codecs\nencode\n(Vx\nVutf-8\ntR.',
                b'c_codecs\nencode\n(V\\u0100\nVlatin1\ntR.',
                b'c_codecs\nencode\n(I1\nVlatin1\ntR.',
                b'c_codecs\nencode\n(VX\ntR.',
                b'c__builtin__\nbytes\n(I1000000000\ntR.',
                b'\x80\x02c__builtin__\nbytes\nJ\x00\x00\x00\x40\x85\x81.',
                b'c__builtin__\nbytes\n.',
                b'c_codecs\nencode\n.',
                b'c_codecs\ndecode\n(Vx\nVlatin1\ntR.'):
            with self.assertRaises(Storage.CorruptDataError, msg=data):
                Storage.loads_pickle(data)

    def test_newobj(self):
        from Mailman.UserDesc import UserDesc
        ud = UserDesc('a@example.com', 'Änne', 'pw', 0, 'de')
        for proto in range(2, pickle.HIGHEST_PROTOCOL + 1):
            raw = Storage.loads_pickle(pickle.dumps(ud, proto))
            self.assertEqual((raw.module, raw.name),
                             ('Mailman.UserDesc', 'UserDesc'))
            self.assertEqual(raw.state['fullname'], 'Änne')

    def test_message(self):
        import email
        from email.header import Header, decode_header, make_header
        from email.policy import compat32
        text = (b'From: a@example.com\nSubject: plain\nMIME-Version: 1.0\n'
                b'Content-Type: text/plain; charset=utf-8\n'
                b'Content-Transfer-Encoding: 8bit\n\nK\xc3\xa4se \xff\n')
        msg = email.message_from_bytes(text, policy=compat32)
        for proto in range(pickle.HIGHEST_PROTOCOL + 1):
            got = Storage.message_from_raw(
                Storage.loads_pickle(pickle.dumps(msg, proto)))
            # the undecodable byte comes back as it was
            self.assertEqual(got.as_bytes(), text)
        # Their Mailman.Message.Message notes the version of the email
        # package in each message; it is no attribute a handler added,
        # which would be logged as dropped.
        msg.__version__ = (2, 2, 0)
        from Mailman import StoredMessage
        logged = []
        saved = StoredMessage.syslog
        StoredMessage.syslog = lambda *args: logged.append(args)
        try:
            Storage.message_from_raw(
                Storage.loads_pickle(pickle.dumps(msg, 1)))
        finally:
            StoredMessage.syslog = saved
        self.assertEqual(logged, [])
        msg['X-Greeting'] = Header('Grüße', 'utf-8')
        for proto in (1, pickle.HIGHEST_PROTOCOL):
            got = Storage.message_from_raw(
                Storage.loads_pickle(pickle.dumps(msg, proto)))
            self.assertEqual(got['Subject'], 'plain')
            self.assertEqual(str(make_header(decode_header(
                str(got['X-Greeting'])))), 'Grüße')
            self.assertEqual(got.get_payload(decode=True),
                             b'K\xc3\xa4se \xff\n')
        # another policy than compat32 is not theirs
        msg.policy = email.policy.default
        with self.assertRaises(Storage.CorruptDataError):
            Storage.message_from_raw(
                Storage.loads_pickle(pickle.dumps(msg, 1)))

    def test_queue_entry_text(self):
        # Their switchboard stores str(msg) when the message cannot be
        # pickled: text, not ASCII bytes.
        data = (pickle.dumps('From: a@example.com\nSubject: x\n\nKäse\n', 0)
                + pickle.dumps({'listname': 'test', '_parsemsg': True}, 0))
        msg, msgdata = Storage.load_queue_entry(io.BytesIO(data))
        self.assertEqual(msg.get_payload(decode=True), b'K\xc3\xa4se\n')
        self.assertEqual(msgdata['listname'], 'test')

    def test_bounce_event(self):
        # BounceRunner's events: tuples at protocol 1, the message an
        # object.
        import email
        from email.policy import compat32
        text = b'From: a@example.com\nSubject: bounce\n\nK\xe4se\n'
        msg = email.message_from_bytes(text, policy=compat32)
        data = pickle.dumps(('test', 'a@example.com', (2026, 11, 27), msg),
                            1) * 2
        events = list(Storage.load_bounce_events(io.BytesIO(data)))
        self.assertEqual([e[:3] for e in events],
                         [('test', 'a@example.com', (2026, 11, 27))] * 2)
        self.assertEqual([e[3].as_bytes() for e in events], [text] * 2)

    def test_every_file_of_the_snapshots(self):
        # Each pickle file of the snapshots of mailman2-python3 reads
        # with the loader of its kind, as the values Python 3's own
        # pickle gives for it: every str as it stored it, nothing
        # decoded; the messages as the same bytes.
        for port in MM2PY3_SNAPSHOTS:
            with tarfile.open(os.path.join(UPGRADE, port + '.tar.gz'),
                              'r:gz') as tar:
                files = {m.name: tar.extractfile(m).read()
                         for m in tar.getmembers()
                         if m.isfile() and _kind(m.name)}
            kinds = set()
            for name, data in sorted(files.items()):
                base = os.path.basename(name)
                fp = io.BytesIO(data)
                theirs = plain_loads(data)
                config = files.get(os.path.dirname(name) + '/config.pck')
                if config:
                    config = Storage.load_config(io.BytesIO(config))
                    lang = config['preferred_language']
                    version = config['data_version']
                with self.subTest(port=port, name=name):
                    if base.startswith('config.pck'):
                        kinds.add('config')
                        escaped = []
                        mine = [Storage.load_config(fp, escaped=escaped)]
                        self.assertEqual(escaped, [])
                        self.assertEqual(mine[0]['data_version'], 112)
                    elif base == 'pending.pck':
                        kinds.add('pending')
                        mine = [Storage.load_pending(fp, lang, version)]
                    elif base == 'request.pck':
                        kinds.add('requests')
                        mine = [Storage.load_requests(
                            fp, lang, data_version=version)]
                    elif base.startswith('heldmsg-'):
                        kinds.add('held')
                        mine = [Storage.load_held_message(fp)]
                    elif name.startswith('qfiles/'):
                        kinds.add('queue')
                        mine = list(Storage.load_queue_entry(fp))
                        if isinstance(theirs[0], str):
                            # str(msg), queued for the parser
                            kinds.add('queued text')
                            self.assertTrue(theirs[1]['_parsemsg'])
                            self.assertEqual(
                                theirs[0].encode('utf-8', 'surrogateescape'),
                                mine[0].as_bytes())
                            del theirs[0], mine[0]
                    elif base == 'pipermail.pck':
                        kinds.add('archive state')
                        self.assertEqual(Storage.archive_version(fp), 0)
                        fp.seek(0)
                        mine = [Storage.load_pipermail_state(fp)]
                    else:
                        self.fail('a file of no known kind')
                    self.assertEqual(plain_form(mine), plain_form(theirs))
                    self.assertEqual(list(bytes_in(mine)), [])
            self.assertEqual(kinds, {'config', 'pending', 'requests', 'held',
                                     'queue', 'queued text',
                                     'archive state'}, port)

    def test_archive_databases(self):
        # Python 3's marshal holding Python 3's pickles of the articles.
        base = os.path.join(env.SRC, 'tests', 'fixtures', 'mailman2-python3')
        for port in MM2PY3_SNAPSHOTS:
            for index in Storage.ARCHIVE_INDEXES:
                path = os.path.join(base, '%s-2026-November-%s'
                                    % (port, index))
                with open(path, 'rb') as fp:
                    self.assertEqual(Storage.archive_version(fp), 0)
                    fp.seek(0)
                    db = Storage.load_archive_index(fp, 'utf-8', index)
                self.assertEqual(sorted(db.values()) if index != 'article'
                                 else sorted(db),
                                 ['a0@example.com', 'a1@example.com'])
                if index == 'author':
                    self.assertIn('Öster, Ann', [k[0] for k in db])
                if index == 'article':
                    articles = db
            subjects = []
            for article in articles.values():
                state = Storage.loads_article(article, 'utf-8')
                self.assertEqual(state['author'],
                                 'Ann =?utf-8?q?=C3=96ster?=')
                subjects.append(state['subject'])
                # what a plain load of their pickle gives, nothing
                # decoded
                theirs = plain_load(article).__dict__
                self.assertEqual(state, theirs)
                self.assertEqual({k: type(v) for k, v in state.items()},
                                 {k: type(v) for k, v in theirs.items()})
            self.assertEqual(sorted(subjects),
                             ['=?utf-8?q?Hall=C3=B6?=', 'plain'])

    def test_marshal(self):
        value = {('Öster, Ann', '01795773600', 'a0@example.com'):
                 'a0@example.com',
                 'k': [b'bytes', 1, 2.5, None, True, ('a', 'a'), 'ü' * 300,
                       sys.intern('ünterned'), sys.intern('interned'), '',
                       (), [], {}, 2 ** 70]}
        for version in range(3, marshal.version + 1):
            self.assertEqual(
                Storage.loads_marshal(marshal.dumps(value, version)), value)
        # a reference to nothing, or to a container not yet complete
        for data in (b'r\x00\x00\x00\x00', b'\xdb\x01\x00\x00\x00'
                     b'r\x00\x00\x00\x00', b'\xfbr\x00\x00\x00\x000',
                     b'\xfar\xff\xff\xff\xff'):
            with self.assertRaises(Storage.CorruptDataError, msg=data):
                Storage.loads_marshal(data)



class HostileMarshalTest(StorageTestCase):
    """The marshal reader is Mailman's own; on bad input it raises
    CorruptDataError and nothing else, and never builds a code object."""

    def assertRefused(self, data):
        with self.assertRaises(Storage.CorruptDataError) as cm:
            Storage.loads_marshal(data)
        return cm.exception

    def test_code_objects(self):
        self.assertRefused(marshal.dumps(compile('1', 'x', 'eval'), 2))
        self.assertRefused(b'c' + b'\x00' * 40)

    def test_unknown_and_unsupported_types(self):
        for code in b'?SxyAaZz<>r)\xe9\xf3\x80':
            with self.subTest(code=chr(code)):
                self.assertRefused(bytes([code]) + b'\x00' * 16)

    def test_lengths_beyond_the_data(self):
        for data in (b's\xff\xff\xff\x7fabc', b's\xff\xff\xff\xff',
                     b'u\x10\x00\x00\x00abc', b't\x05\x00\x00\x00ab',
                     b'(\xff\xff\xff\x7fN', b'[\xff\xff\xff\xffN',
                     b'l\xff\xff\xff\x7f\x01\x00', b'f\xffab',
                     b'f\x031.5x'):
            with self.subTest(data=data):
                self.assertRefused(data)

    def test_bad_values(self):
        for data in (
                # not UTF-8
                b'u\x02\x00\x00\x00\xff\xfe',
                # not a float
                b'f\x03abc',
                # bad digit
                b'l\x01\x00\x00\x00\x00\x80',
                # no string
                b'R\x00\x00\x00\x00',
                b'(\x02\x00\x00\x00t\x01\x00\x00\x00aR\x01\x00\x00\x00',
                b'R\xff\xff\xff\xff',
                # list as key
                b'{[\x00\x00\x00\x00N0',
                b'0'):
            with self.subTest(data=data):
                self.assertRefused(data)

    def test_deep_nesting(self):
        limit = Storage.MAX_DEPTH
        deep = b'[\x01\x00\x00\x00' * (limit - 1) + b'[\x00\x00\x00\x00'
        self.assertEqual(list_depth(Storage.loads_marshal(deep)), limit)
        self.assertRefused(b'[\x01\x00\x00\x00' * limit
                           + b'[\x00\x00\x00\x00')
        self.assertRefused(b'[\x01\x00\x00\x00' * 1000000)
        self.assertRefused(b'{' * 1000000)

    def test_big_longs(self):
        limit = Storage.MAX_INT_BITS
        self.assertEqual(
            Storage.loads_marshal(marshal.dumps(2**limit - 1, 2)),
            2**limit - 1)
        self.assertRefused(marshal.dumps(2**limit, 2))
        # 100000 digits: refused by their number, without decoding them
        self.assertRefused(b'l\xa0\x86\x01\x00' + b'\xff\x7f' * 100000)


# Run by MemoryBoundTest in a process whose address space is limited,
# so that a reader that trusted a corrupt length or memo index would
# fail with MemoryError there instead of taking the machine's memory.
SAFE_HELPER = r'''
import json, random, resource, sys
limit = int(sys.argv[3])
resource.setrlimit(resource.RLIMIT_AS, (limit, limit))
sys.path.insert(0, sys.argv[1])
from Mailman import Storage

def outcome(load, data):
    try:
        load(data)
        return 'ok'
    except Storage.CorruptDataError:
        return 'corrupt'
    except BaseException as e:
        return '%s: %s' % (e.__class__.__name__, str(e)[:200])

def mutate(rng, data):
    m = bytearray(data)
    how = rng.randrange(4)
    if how == 0:
        for _ in range(rng.randint(1, 4)):
            m[rng.randrange(len(m))] = rng.randrange(256)
    elif how == 1:
        pos = rng.randrange(len(m) + 1)
        m[pos:pos] = bytes(rng.randrange(256)
                           for _ in range(rng.randint(1, 8)))
    elif how == 2:
        pos = rng.randrange(len(m))
        del m[pos:pos + rng.randint(1, 16)]
    else:
        del m[rng.randrange(len(m)):]
    return bytes(m)

job = json.load(open(sys.argv[2]))
loaders = {'pickle': Storage.loads_pickle, 'marshal': Storage.loads_marshal}
result = {'cases': [], 'mutations': []}
for kind, data in job['cases']:
    result['cases'].append(outcome(loaders[kind], bytes.fromhex(data)))
rng = random.Random(job['seed'])
for kind, path in job['files']:
    data = open(path, 'rb').read()
    counts = {}
    for _ in range(job['mutations']):
        mutated = mutate(rng, data)
        got = outcome(loaders[kind], mutated)
        if got not in ('ok', 'corrupt'):
            got = '%s for %s' % (got, mutated.hex())
        counts[got] = counts.get(got, 0) + 1
    result['mutations'].append([path, counts])
json.dump(result, sys.stdout)
'''



class MemoryBoundTest(StorageTestCase):
    """Corrupt lengths and memo indices give CorruptDataError without
    allocating memory for them.  The inputs are read in a child process
    limited to 1 GB of address space, so that a failure of the readers
    cannot exhaust the machine's memory."""

    LIMIT = 1 << 30

    @classmethod
    def setUpClass(cls):
        StorageTestCase.setUpClass()
        cls.dir = tempfile.mkdtemp()

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.dir)

    def run_safely(self, cases, files=(), mutations=0):
        job = os.path.join(self.dir, 'job.json')
        with open(job, 'w') as fp:
            json.dump({'cases': [(k, d.hex()) for k, d in cases],
                       'files': files, 'mutations': mutations,
                       'seed': 20261126}, fp)
        helper = os.path.join(self.dir, 'helper.py')
        with open(helper, 'w') as fp:
            fp.write(SAFE_HELPER)
        mailman = os.path.dirname(os.path.dirname(Storage.__file__))
        proc = subprocess.run([sys.executable, '-I', helper, mailman, job,
                               str(self.LIMIT)], stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, timeout=600)
        if proc.returncode:
            self.fail('the reading process failed:\n%s'
                      % proc.stderr.decode())
        return json.loads(proc.stdout.decode())

    def test_corrupt_memo_indices_and_lengths(self):
        q = struct.Struct('<Q').pack
        cases = [
            # 4 GB memo
            ('pickle', b'K\x01p268435455\n.'),
            # 16 GB memo
            ('pickle', b'K\x01r\xff\xff\xff\x7f.'),
            ('pickle', b'K\x01p99999999999\n.'),
            # GET of no PUT
            ('pickle', b'K\x01q\x05h\x06.'),
            ('pickle', b'\x80\x04\x8e' + q(2**40) + b'abc.'),
            ('pickle', b'\x80\x04\x8e' + q(2**62) + b'abc.'),
            ('pickle', b'\x80\x04\x8d' + q(2**40) + b'abc.'),
            ('pickle', b'\x80\x05\x96' + q(2**40) + b'abc.'),
            # frame
            ('pickle', b'\x80\x04\x95' + q(2**40) + b'K\x01.'),
            # LONG4
            ('pickle', b'\x80\x02\x8b\xff\xff\xff\x7f\x01.'),
            ('pickle', b'T\xff\xff\xff\x7fabc.'),
            ('marshal', b'(\xff\xff\xff\x7f'),
            ('marshal', b'[\xff\xff\xff\x7f' + b'N' * 1000),
            ('marshal', b'{' + b'N' * 1000),
            ('marshal', b's\xff\xff\xff\x7f'),
            ('marshal', b'u\xff\xff\xff\x7f'),
            ('marshal', b'l\xff\xff\xff\x7f'),
            ('marshal', b'l\x01\x00\x00\x80'),
        ]
        result = self.run_safely(cases)
        self.assertEqual(result['cases'], ['corrupt'] * len(cases))

    def test_mutated_fixtures(self):
        files = []
        for label, kind in (
                ('oldfmt/config-good.pck.last', 'pickle'),
                ('oldfmt/pending.pck', 'pickle'),
                ('oldfmt/request-new.pck', 'pickle'),
                ('oldfmt/qfiles-2.1/out/1075000000.25+'
                 'd94c8027d9c2606f2383b6e15b5abf37aaca0b8d.pck', 'pickle'),
                ('2.1.39/lists/rich/config.pck', 'pickle'),
                ('2.1.39/data/heldmsg-rich-1.pck', 'pickle'),
                ('oldfmt/config.db', 'marshal'),
                ('2.1.3/lists/rich/request.db', 'marshal')):
            path = os.path.join(self.dir, str(len(files)))
            with open(path, 'wb') as fp:
                fp.write(fixture(label))
            files.append((kind, path))
        result = self.run_safely([], files, mutations=300)
        for path, counts in result['mutations']:
            with self.subTest(path):
                self.assertEqual(set(counts) - {'ok', 'corrupt'}, set())
                self.assertEqual(sum(counts.values()), 300)
                self.assertGreater(counts.get('corrupt', 0), 0)



# Values of every type of the raw form, by name.  Python2Test lets
# Python 2 write the Python 2 values they stand for (py2_source()).
def raw_cases():
    shared = [b'x']
    hdr = Storage.Instance('email.header', 'Header', {
        '_chunks': [(b'Gr\xc3\xbc\xc3\x9fe', Storage.Instance(
            'email.charset', 'Charset', {'input_charset': 'utf-8'}))],
        '_maxlinelen': 76,
    })
    return {
        'none_bool': [None, True, False],
        'ints': [0, 1, 255, 256, 65535, 65536, -1, -256, 2**31 - 1,
                 -2**31, 2**31, -2**31 - 1, 2**63 - 1, -2**63],
        'longs': [2**63, -2**63 - 1, 2**70, -2**70, 2**200],
        'floats': [0.0, -0.0, 1.5, -2.25, 0.1, 1e300, 1e-300, 5e-324,
                   1795539661.57598, float('inf'), float('-inf'),
                   float('nan')],
        'bytes': [b'', b'abc', b"it's", b'say "hi"', b'both \' and "',
                  b'back\\slash', b'\x00\xff\n\r\t', bytes(range(256)),
                  b'x' * 300],
        'text': ['', 'abc', 'caf\xe9', '\u20ac', '\U0001f600',
                 'back\\slash', 'line\nbreak', '\r\x00', '\\u0041',
                 ''.join(map(chr, range(256))), 'x' * 300],
        'containers': [(), (1,), (b'a', 'b'), ((),), [], [[]], {},
                       {b'a': 1}, {'b': 2},
                       {7: b'x', 2.5: b'y', None: b'z', (1, b'a'): 'w',
                        True: 0}],
        'shared': [shared, shared, (shared,)],
        'equal_strings': [b'joerg@example.de', 'joerg@example.de',
                          b'joerg@example.de', 'joerg@example.de',
                          (b'joerg@example.de', 'joerg@example.de'),
                          {b'joerg@example.de': 'joerg@example.de',
                           'joerg@example.de\xe9': b'joerg@example.de'},
                          1, 1.0, True, 0, 0.0, False],
        'interned': {b'lang': b'en', b'version': 3,
                     b'x': [b'lang', b'lang']},
        'big': {b'k%d' % i: [i] * (i % 3) for i in range(2500)},
        'nested': nested_list(50),
        'instances': [
            Storage.Instance('Mailman.UserDesc', 'UserDesc', {
                'address': b'joerg@example.de',
                'fullname': 'J\xf6rg Gro\xdf', 'password': b'pw',
                'digest': 0, 'language': b'de'}),
            Storage.Instance('Mailman.Bouncer', '_BounceInfo', {
                'member': b'a@example.com', 'score': 1.0,
                'date': (2026, 11, 24), 'noticesleft': 3,
                'lastnotice': (1970, 1, 2), 'cookie': None}),
            Storage.Instance('Mailman.UserDesc', 'UserDesc', {}),
            Storage.Instance('Mailman.Message', 'Message', {
                '_headers': [(b'Subject', hdr), (b'To', b'x@example.com')],
                '_payload': b'body\n', '_charset': None,
                'defects': [Storage.Instance(
                    'email.errors', 'StartBoundaryNotFoundDefect', {})],
                '__version__': (2, 4, 3)}),
        ],
    }



def has_instance(value):
    return bool(instances_in(value))



def py2_source(value):
    """Python 2 source of the value that raw value stands for: an int
    that fits in 64 bits is an int, other ints are longs."""
    t = type(value)
    if value is None or t is bool:
        return repr(value)
    if t is int:
        if -2**63 <= value < 2**63:
            return 'int(%d)' % value
        return '%dL' % value
    if t is float:
        return 'float(%r)' % repr(value)
    if t is bytes:
        return repr(value)
    if t is str:
        return 'u' + ascii(value)
    if t is tuple:
        return '(%s)' % ''.join(py2_source(x) + ', ' for x in value)
    if t is list:
        return '[%s]' % ', '.join(py2_source(x) for x in value)
    if t is dict:
        return '{%s}' % ', '.join('%s: %s' % (py2_source(k), py2_source(v))
                                  for k, v in value.items())
    if t is Storage.Instance:
        return 'inst(%r, %r, %s)' % (
            value.module, value.name,
            py2_source({k.encode(): v for k, v in value.state.items()}))
    raise TypeError(t)



# Picklable, but not Mailman's data.
class Other(object):
    pass



class Str(str):
    pass



class Bytes(bytes):
    pass



class Int(int):
    pass



class Tuple(tuple):
    pass



class List(list):
    pass



class Dict(dict):
    pass



class Set(set):
    pass



class DumpTest(StorageTestCase):
    """dump() and dumps() write Python 3's own pickles, which the readers
    load like any other."""

    def test_reads_what_dump_writes(self):
        value = {'a': ['x', b'\xff', 1, 2.5, None, True, ('t',)],
                 'ü': '\udcff'}
        self.assertTypedEqual(Storage.loads_pickle(Storage.dumps(value)),
                              value)
        fp = io.BytesIO()
        Storage.dump(value, fp)
        self.assertEqual(fp.getvalue(), Storage.dumps(value))

    def test_dump_is_protocol_4(self):
        self.assertEqual(Storage.PROTOCOL, 4)
        self.assertEqual(Storage.dumps({})[:2], b'\x80\x04')

    def test_reads_protocols_0_to_5(self):
        for proto in range(6):
            with self.subTest(protocol=proto):
                self.assertEqual(
                    Storage.loads_pickle(pickle.dumps(['a', 1], proto)),
                    ['a', 1])
                # Up to protocol 2 Python 3 spells bytes as a call of
                # _codecs.encode or __builtin__.bytes.
                for value in (b'', b'\xff'):
                    self.assertTypedEqual(
                        Storage.loads_pickle(pickle.dumps(value, proto)),
                        value)

    def test_reads_sets_of_protocol_4(self):
        value = {'s': {1, 'a', b'b', (2, frozenset([3]))},
                 frozenset(['k']): frozenset(), 'e': set()}
        for data in (Storage.dumps(value), pickle.dumps(value, 5)):
            read = Storage.loads_pickle(data)
            self.assertEqual(read, value)
            self.assertIs(type(read['s']), set)
            self.assertIs(type(read[frozenset(['k'])]), frozenset)
        # The elements are checked like any other value.
        for value in ({2 ** (Storage.MAX_INT_BITS + 1)},
                      frozenset([(1, 2 ** (Storage.MAX_INT_BITS + 1))])):
            self.assertRaises(Storage.CorruptDataError,
                              Storage.loads_pickle, pickle.dumps(value, 4))

    def test_dump_refuses_what_the_reader_refuses(self):
        from Mailman.UserDesc import UserDesc
        refused = [
            Storage.Instance('Mailman.UserDesc', 'UserDesc', {}),
            Other(), Str('s'), Bytes(b'b'), Int(1), Tuple(), List(), Dict(),
            Set(), bytearray(b'x'), 1j, Ellipsis, range(3),
            os.system, len, lambda: None, [].append, os, io.BytesIO(),
            Other, int, UserDesc, Storage.Instance,
        ]
        for value in refused:
            for value in (value, [value], {'k': (value,)}):
                with self.subTest(value=repr(value)):
                    self.assertRaises(TypeError, Storage.dumps, value)
                    fp = io.BytesIO()
                    self.assertRaises(TypeError, Storage.dump, value, fp)
                    self.assertEqual(fp.getvalue(), b'')
                    # ... and what Python's pickle makes of it, if
                    # anything, is refused by the reader.
                    try:
                        data = pickle.dumps(value, Storage.PROTOCOL)
                    except Exception:
                        continue
                    self.assertRaises(Storage.CorruptDataError,
                                      Storage.loads_pickle, data)
        with self.assertRaises(TypeError) as cm:
            Storage.dumps({'k': Other()})
        self.assertIn('unit.test_storage.Other', str(cm.exception))
        with self.assertRaises(TypeError) as cm:
            Storage.dumps(os.system)
        self.assertIn('system', str(cm.exception))

    def test_dump_writes_instances_of_whitelisted_classes(self):
        from Mailman.UserDesc import UserDesc
        users = [UserDesc(address='a@example.com'), UserDesc()]
        self.assertTypedEqual(
            Storage.loads_pickle(Storage.dumps(users)),
            [Storage.Instance('Mailman.UserDesc', 'UserDesc', vars(u))
             for u in users])

    def test_class_outside_whitelist_is_refused(self):
        with self.assertRaises(Storage.CorruptDataError):
            Storage.loads_pickle(pickle.dumps(os.system, 4))

    def test_instance_of_a_whitelisted_class(self):
        # as Python 3 pickles UserDesc(address='a@example.com') at
        # protocol 4: STACK_GLOBAL, NEWOBJ, text attribute names, a frame
        data = (b'\x80\x04\x95\x42\x00\x00\x00\x00\x00\x00\x00'
                b'\x8c\x10Mailman.UserDesc\x94\x8c\x08UserDesc\x94\x93'
                b'\x94)\x81\x94}\x94\x8c\x07address\x94'
                b'\x8c\x0da@example.com\x94sb.')
        self.assertTypedEqual(
            Storage.loads_pickle(data),
            Storage.Instance('Mailman.UserDesc', 'UserDesc',
                             {'address': 'a@example.com'}))



class InstanceTest(StorageTestCase):

    def test_value_semantics(self):
        a = Storage.Instance('Mailman.UserDesc', 'UserDesc', {'x': [1]})
        b = Storage.Instance('Mailman.UserDesc', 'UserDesc', {'x': [1]})
        self.assertEqual(a, b)
        self.assertNotEqual(a, Storage.Instance('Mailman.UserDesc',
                                                'UserDesc', {'x': [2]}))
        self.assertNotEqual(a, Storage.Instance('Mailman.Bouncer',
                                                'UserDesc', {'x': [1]}))
        self.assertNotEqual(a, {'x': [1]})
        self.assertRaises(TypeError, hash, a)
        self.assertEqual(
            repr(a), "Instance('Mailman.UserDesc', 'UserDesc', {'x': [1]})")

    def test_copy(self):
        a = Storage.Instance('Mailman.UserDesc', 'UserDesc', {'x': [1]})
        b = copy.deepcopy(a)
        self.assertEqual(a, b)
        self.assertIsNot(a.state['x'], b.state['x'])
        self.assertEqual(copy.copy(a), a)



# Runs under Python 2.7: pickles and marshals the cases with Python 2
# and pickles messages built by its email package.
PY2_HELPER = r'''
import cPickle, json, marshal, os, sys, types

def stub_classes(whitelist):
    for module, name in whitelist:
        parts = module.split('.')
        for i in range(1, len(parts) + 1):
            prefix = '.'.join(parts[:i])
            if not isinstance(sys.modules.get(prefix), StubModule):
                mod = StubModule(str(prefix))
                mod.__path__ = []
                sys.modules[prefix] = mod
                if i > 1:
                    setattr(sys.modules['.'.join(parts[:i - 1])],
                            parts[i - 1], mod)
        setattr(sys.modules[module], name,
                types.ClassType(str(name), (), {'__module__': str(module)}))

class StubModule(types.ModuleType):
    pass

def inst(module, name, state):
    return types.InstanceType(getattr(sys.modules[module], name), state)

def make(job, out):
    import email
    from email.charset import Charset
    from email.header import Header
    from email.mime.base import MIMEBase
    from email.mime.message import MIMEMessage
    from email.mime.multipart import MIMEMultipart
    from email.mime.text import MIMEText
    def save(name, *objects):
        fp = open(os.path.join(out, 'msg', name), 'wb')
        for obj in objects:
            cPickle.dump(obj, fp, 1)
        fp.close()
    text = MIMEText(u'Gr\xfc\xdfe aus K\xf6ln\n'.encode('utf-8'), 'plain',
                    'utf-8')
    subject = Header(u'Gr\xfc\xdfe', 'utf-8')
    subject.append(' and ', 'us-ascii')
    subject.append(u'\u041f\u0440\u0438\u0432\u0435\u0442', 'koi8-r')
    text['Subject'] = subject
    text['To'] = 'list@example.com'
    save('mimetext.pck', text, {'listname': 'rich', 'version': 3,
                                'stripped_subject': subject,
                                'recips': ['a@example.com']})
    inner = email.message_from_string(
        'From: a@example.com\nSubject: inner\n\nbody\n')
    outer = MIMEMultipart()
    outer.attach(MIMEText('notice\n'))
    outer.attach(MIMEMessage(inner))
    save('multipart.pck', outer)
    digest = MIMEBase('multipart', 'digest')
    digest.attach(MIMEMessage(inner))
    save('digest.pck', digest)
    broken = email.message_from_string(
        ' continued\nFrom: a@example.com\n'
        'Content-Type: multipart/mixed; boundary="XYZ"\n\n'
        'no boundary here\n')
    nobound = email.message_from_string(
        'Content-Type: multipart/mixed\n\nbody\n')
    save('defects.pck', broken, nobound)
    stub_classes([w for w in job['whitelist'] if w[0].startswith('Mailman')])
    for name, src in job['cases']:
        value = eval(src)
        for protocol in (0, 1, 2):
            path = os.path.join(out, 'py2', '%s.p%d' % (name, protocol))
            open(path, 'wb').write(cPickle.dumps(value, protocol))
        for version in (0, 1, 2):
            try:
                data = marshal.dumps(value, version)
            except ValueError:
                continue
            path = os.path.join(out, 'py2', '%s.m%d' % (name, version))
            open(path, 'wb').write(data)

make(json.load(open(sys.argv[1])), sys.argv[2])
'''



@unittest.skipUnless(os.path.exists(PYTHON2), 'no %s' % PYTHON2)
class Python2Test(StorageTestCase):
    """The readers load what Python 2.7 writes."""

    @classmethod
    def setUpClass(cls):
        StorageTestCase.setUpClass()
        cls.dir = tempfile.mkdtemp()
        try:
            cls.prepare()
        except BaseException:
            shutil.rmtree(cls.dir)
            raise

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.dir)

    @classmethod
    def prepare(cls):
        for sub in ('msg', 'py2'):
            os.mkdir(os.path.join(cls.dir, sub))
        helper = os.path.join(cls.dir, 'helper.py')
        with open(helper, 'w') as fp:
            fp.write(PY2_HELPER)
        cls.cases = raw_cases()
        cases = [(name, py2_source(value))
                 for name, value in sorted(cls.cases.items())]
        job = os.path.join(cls.dir, 'job.json')
        with open(job, 'w') as fp:
            json.dump({'whitelist': sorted(Storage.WHITELIST),
                       'cases': cases}, fp)
        environ = dict(os.environ)
        environ.pop('PYTHONPATH', None)
        proc = subprocess.run([PYTHON2, '-E', '-s', helper, job, cls.dir],
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              env=environ, cwd=cls.dir, timeout=600)
        if proc.returncode:
            raise AssertionError('python2 failed:\n%s' % proc.stderr.decode())
        cls.built = {}
        for fn in sorted(os.listdir(os.path.join(cls.dir, 'msg'))):
            with open(os.path.join(cls.dir, 'msg', fn), 'rb') as fp:
                cls.built[fn] = fp.read()

    def test_messages_built_by_python2(self):
        found = set()
        for name, data in sorted(self.built.items()):
            for pk in split_pickles(data):
                found |= globals_of(pk)
                instances_in(Storage.loads_pickle(pk), found)
        self.assertTrue(found <= Storage.WHITELIST,
                        found - Storage.WHITELIST)
        self.assertTrue({('email.mime.text', 'MIMEText'),
                         ('email.mime.multipart', 'MIMEMultipart'),
                         ('email.mime.message', 'MIMEMessage'),
                         ('email.mime.base', 'MIMEBase'),
                         ('email.message', 'Message'),
                         ('email.header', 'Header'),
                         ('email.charset', 'Charset'),
                         ('email.errors', 'StartBoundaryNotFoundDefect'),
                         ('email.errors', 'NoBoundaryInMultipartDefect'),
                         } <= found, found)

    def test_reading_what_python2_writes(self):
        py2dir = os.path.join(self.dir, 'py2')
        read = 0
        for name, value in sorted(self.cases.items()):
            for protocol in (0, 1, 2):
                with self.subTest(name, protocol=protocol):
                    with open(os.path.join(py2dir, '%s.p%d'
                                           % (name, protocol)), 'rb') as fp:
                        self.assertTypedEqual(Storage.load_pickle(fp), value)
                    read += 1
            for version in (0, 1, 2):
                path = os.path.join(py2dir, '%s.m%d' % (name, version))
                if has_instance(value):
                    self.assertFalse(os.path.exists(path))
                    continue
                with self.subTest(name, version=version):
                    with open(path, 'rb') as fp:
                        self.assertTypedEqual(Storage.load_marshal(fp),
                                              value)
                    read += 1
        self.assertGreater(read, 60)

    def test_python2_marshal_used_string_references(self):
        with open(os.path.join(self.dir, 'py2', 'interned.m2'), 'rb') as fp:
            data = fp.read()
        self.assertIn(b't\x04\x00\x00\x00lang', data)
        self.assertIn(b'R\x00\x00\x00\x00', data)


# Messages
#
# tests/fixtures/py2msg holds, for every message pickled in the fixtures
# and for messages built with 2.1.39's code that they lack, the text
# Python 2 wrote for it (see its MANIFEST.txt).

PY2MSG = os.path.join(env.SRC, 'tests', 'fixtures', 'py2msg')
# A boundary that Python 2 made up when it flattened the message.
RANDOM_BOUNDARY = re.compile(rb'={15}\d{19}==(?:\.\d+)?')



def py2msg_manifest():
    """[(name, [source...])] of py2msg/MANIFEST.txt."""
    entries = []
    with open(os.path.join(PY2MSG, 'MANIFEST.txt')) as fp:
        for line in fp:
            mo = re.match(r'(\S+)\.txt: (.*?) -- ', line)
            if mo and not mo.group(1).endswith('.reparsed'):
                entries.append((mo.group(1), mo.group(2).split()))
    return entries



def py2msg(name):
    with open(os.path.join(PY2MSG, name), 'rb') as fp:
        return fp.read()



def raw_message(source):
    """The raw form of the message a source of the manifest names."""
    if source.startswith('gen-'):
        return Storage.loads_pickle(py2msg(source))
    label, _, key = source.partition('#')
    raw = Storage.load_pickle(io.BytesIO(fixture(label)))
    if key:
        raw = raw[key.encode('ascii')][2]
    return raw



def fixture_messages():
    """The labels (pending records: label#key) of all messages pickled
    in the fixtures: queue entries, held messages, pending records."""
    found = set()
    for label, kind, data in fixture_files():
        parts = label.split('/')
        if kind != 'pickle':
            continue
        if 'qfiles' in label or parts[-1].startswith('heldmsg-'):
            found.add(label)
        elif parts[-1] == 'pending.pck':
            for key, rec in Storage.loads_pickle(data).items():
                if type(rec) is tuple and rec[:1] == (b'P',):
                    found.add('%s#%s' % (label, key.decode('ascii')))
    return found



def message_instance(**state):
    """A message Instance of email 4 with one header and a body."""
    base = {'_headers': [(b'Subject', b'test')], '_unixfrom': None,
            '_payload': b'body\n', '_charset': None,
            '_default_type': b'text/plain', 'preamble': None,
            'epilogue': None, 'defects': []}
    base.update(state)
    return Storage.Instance('email.message', 'Message', base)



def charset_instance(name=b'iso-8859-1', **state):
    base = {'input_charset': name, 'header_encoding': 1,
            'body_encoding': 1, 'output_charset': name,
            'input_codec': name, 'output_codec': name}
    base.update(state)
    return Storage.Instance('email.charset', 'Charset', base)



def header_instance(chunks, **state):
    base = {'_chunks': chunks, '_charset': charset_instance(),
            '_continuation_ws': b' ', '_firstlinelen': 67,
            '_maxlinelen': 75}
    base.update(state)
    return Storage.Instance('email.header', 'Header', base)



class MessageFromRawTest(StorageTestCase):
    """Pickled messages become the messages Python 2 wrote."""

    def converted(self, source):
        return Storage.message_from_raw(raw_message(source))

    def test_messages_are_the_text_python2_wrote(self):
        normalised = set()
        reparsed = set()
        sources = set()
        for name, srcs in py2msg_manifest():
            want = py2msg(name + '.txt')
            if name in ('gen-cooked-koi8', 'gen-header-lengths'):
                # Header objects with a line length or continuation of
                # their own: Python 2 folds the top headers of the
                # message it parses from that text again, at 78 columns
                # and continued with a space, as the parsed message
                # here does.
                want = py2msg(name + '.reparsed.txt')
                reparsed.add(name)
            for source in srcs:
                with self.subTest(source):
                    sources.add(source)
                    got = self.converted(source).as_stored_bytes()
                    if got != want:
                        self.assertEqual(RANDOM_BOUNDARY.sub(b'B', got),
                                         RANDOM_BOUNDARY.sub(b'B', want))
                        normalised.add(name)
                    sources.add(source)
        self.assertEqual(normalised, {'gen-digest', 'gen-hold-notice'})
        self.assertEqual(reparsed, {'gen-cooked-koi8', 'gen-header-lengths'})
        # Every pickled message of the fixtures, and those built here.
        self.assertTrue(fixture_messages() <= sources,
                        fixture_messages() - sources)
        self.assertGreaterEqual(len(fixture_messages()), 49)
        self.assertGreaterEqual(len(sources), 49 + 2 * 27)

    def test_text_rebuilt_as_python2_wrote_it(self):
        # The text that is parsed, before its top headers are folded
        # again (a private helper of the module).
        from Mailman import StoredMessage
        for name, srcs in py2msg_manifest():
            want = RANDOM_BOUNDARY.sub(b'B', py2msg(name + '.txt'))
            for source in srcs:
                raw = raw_message(source)
                if type(raw) is bytes:
                    continue
                with self.subTest(source):
                    text = StoredMessage._flatten(
                        StoredMessage._Py2Message(
                            raw, StoredMessage._MessageContext()))
                    self.assertEqual(RANDOM_BOUNDARY.sub(b'B', text), want)

    def test_long_headers_are_folded_once(self):
        # Python 2 folded a 7-bit string value each time it wrote the
        # message.  The value keeps its one line, so that it is folded
        # as Python 2 folded it and not once more from the folded text
        # (which gives other lines), also after other headers change.
        want = py2msg('gen-long-headers.txt')
        self.assertIn(b' word\nTo: "Member Number 0" <member0@lists.'
                      b'example.org>,\n "Member', want)
        for source in ('gen-long-headers.p0.pck', 'gen-long-headers.p1.pck'):
            msg = self.converted(source)
            self.assertEqual(msg.as_bytes(), want)
            self.assertEqual(msg.as_string(mangle_from_=False),
                             want.decode('ascii'))
            self.assertEqual(msg['subject'], 'word ' * 28 + 'word')
            self.assertNotIn('\n', msg['to'] + msg['reply-to']
                             + msg['references'])
            del msg['message-id']
            msg['Message-ID'] = '<long-1@example.org>'
            msg['X-BeenThere'] = 'rich@lists.example.org'
            head, body = want.split(b'\n\n', 1)
            lines = head.split(b'\n')
            self.assertEqual(lines.pop(1),
                             b'Message-ID: <long-1@example.org>')
            lines += [b'Message-ID: <long-1@example.org>',
                      b'X-BeenThere: rich@lists.example.org']
            self.assertEqual(msg.as_bytes(),
                             b'\n'.join(lines) + b'\n\n' + body)

    def test_headers_that_are_not_put_back(self):
        # Only where the generator writes for the stored value what
        # Python 2 wrote: not a value ending in a line break, whose
        # blank line Python 2 wrote into the message.
        raw = message_instance(_headers=[(b'Subject', b'test\n')])
        msg = Storage.message_from_raw(raw)
        self.assertEqual(msg['subject'], 'test')
        self.assertEqual(msg.as_bytes(), b'Subject: test\n\n\nbody\n')
        # A Header object folded itself, and its text is kept.
        long = b'word ' * 28 + b'word'
        subject = header_instance([(long, charset_instance(b'us-ascii'))],
                                  _continuation_ws=b'\t')
        raw = message_instance(_headers=[(b'Subject', subject),
                                         (b'X-Long', long)])
        msg = Storage.message_from_raw(raw)
        self.assertIn('\n\t', msg['subject'])
        self.assertEqual(msg['x-long'], long.decode('ascii'))

    def test_email_generations_covered(self):
        versions = set()
        classes = set()
        for name, srcs in py2msg_manifest():
            for source in srcs:
                raw = raw_message(source)
                if isinstance(raw, Storage.Instance):
                    versions.add(raw.state.get('__version__'))
                    instances_in(raw, classes)
        self.assertTrue({(2, 5, 4), (2, 5, 5), (2, 5, 8), (4, 0, 3)}
                        <= versions, versions)
        self.assertTrue({
            ('Mailman.Message', 'Message'),
            ('Mailman.Message', 'UserNotification'),
            ('Mailman.Message', 'OwnerNotification'),
            ('email.Header', 'Header'), ('email.Charset', 'Charset'),
            ('email.header', 'Header'), ('email.charset', 'Charset'),
            ('email.mime.text', 'MIMEText'),
            ('email.mime.message', 'MIMEMessage'),
            ('email.mime.base', 'MIMEBase'),
            ('email.errors', 'MisplacedEnvelopeHeaderDefect'),
            ('email.errors', 'StartBoundaryNotFoundDefect'),
        } <= classes, classes)

    def test_header_chunks_joined_as_python2_joined_them(self):
        # Python 3's Header would put two spaces after the prefix.
        msg = self.converted('oldfmt/qfiles-2.1/out/1075000000.25+'
                             'd94c8027d9c2606f2383b6e15b5abf37aaca0b8d.pck')
        self.assertEqual(msg['subject'],
                         '[Oldlist] Queued by Mailman 2.1.4')
        msg = self.converted('gen-multicharset.p1.pck')
        self.assertEqual(
            msg['subject'],
            '=?iso-8859-1?q?=5BRich=5D_?= =?iso-8859-1?q?Gr=FC=DFe?=  und \n'
            ' =?utf-8?b?0J/RgNC40LLQtdGC?=')
        # raw 8-bit bytes of a parsed header stay as they were
        self.assertEqual(msg['from'].encode('ascii', 'surrogateescape'),
                         b'J\xf6rg <j@example.org>')

    def test_values_written_as_python2_wrote_them(self):
        # lone surrogates: a unicode value, encoded in a utf-8 chunk
        msg = self.converted('gen-surrogates.p0.pck')
        self.assertEqual(msg['x-sur'], '=?utf-8?b?Ye2ygGI=?=')
        self.assertEqual(msg['x-chunk'], '=?utf-8?b?Ye2ygGIgw6Q=?=')
        # None, at the top and in a part; a chunk in the charset 8bit
        msg = self.converted('gen-odd-values.p1.pck')
        self.assertEqual(msg['x-none'], '')
        self.assertEqual(msg.get_payload(0)['x-none'], 'None')
        self.assertEqual(msg.get_payload(0)['x-int'], '5')
        self.assertEqual(msg['x-eightbit'].encode('ascii', 'surrogateescape'),
                         b'raw \xe4\xf6 bytes')
        self.assertFalse(hasattr(msg, 'x_site_handler'))

    def test_codec_names_of_old_packages(self):
        # JapaneseCodecs' names are Python 3's codecs: the subject is
        # converted to iso-2022-jp as the Mailman that pickled it did
        # (Python 2.7 left the euc-jp bytes alone, labelled iso-2022-jp).
        msg = self.converted('gen-ja-oldcodec.p1.pck')
        self.assertEqual(msg['subject'],
                         '=?iso-2022-jp?b?GyRCRnxLXDhsJE4kKkNOJGkkOxsoQg==?=')
        msg = self.converted('gen-ja-oldcodec-body-only.p0.pck')
        self.assertEqual(msg.get_payload(), '\x1b$BF|K\\8l\x1b(B\n')
        msg = self.converted('gen-ko-oldcodec.p0.pck')
        self.assertEqual(msg['subject'], '=?euc-kr?b?x9Gxub7uIMGmuPE=?=')

    def test_unknown_attributes_dropped_and_logged(self):
        from Mailman import StoredMessage
        logged = []
        saved = StoredMessage.syslog
        StoredMessage.syslog = lambda kind, fmt, *args: logged.append(
            (kind, fmt % args))
        try:
            msg = Storage.message_from_raw(message_instance(
                zz_handler=1, aa_note=b'x', _payload=b'body\n'))
            Storage.message_from_raw(message_instance())
        finally:
            StoredMessage.syslog = saved
        self.assertEqual(msg.as_stored_bytes(), b'Subject: test\n\nbody\n')
        self.assertFalse(hasattr(msg, 'zz_handler'))
        self.assertEqual(logged, [(
            'error', 'stored message (email.message.Message): attributes '
            'dropped: aa_note, zz_handler')])

    def test_envelope_kept_and_body_not_mangled(self):
        msg = self.converted('gen-unixfrom.p0.pck')
        self.assertEqual(msg.get_unixfrom(),
                         'From sender@example.org  Wed Nov 25 12:00:00 2026')
        self.assertEqual(msg.get_payload(),
                         'From the start\n>From quoted\nFrom again\n')
        self.assertIsNone(self.converted('gen-un-de.p0.pck').get_unixfrom())

    def test_notifications_keep_class_and_attributes(self):
        from Mailman import Message
        msg = self.converted('gen-un-ru.p1.pck')
        self.assertIs(type(msg), Message.UserNotification)
        self.assertEqual(msg.recips, ['a@example.com', 'b@example.com'])
        msg = self.converted('gen-owner-de.p0.pck')
        self.assertIs(type(msg), Message.OwnerNotification)
        self.assertEqual(msg.recips, ['owner@example.com',
                                      'mod@example.com'])
        self.assertEqual(msg._sender, 'mailman-bounces@example.com')
        msg = self.converted('oldfmt/qfiles-2.1/virgin/1075000100.25+'
                             '362865f04b8b6f833a3e0252d32548571a87bb25.pck')
        self.assertIs(type(msg), Message.UserNotification)
        self.assertEqual(msg.recips, ['bob@example.com'])
        msg = self.converted('gen-digest.p1.pck')
        self.assertIs(type(msg), Message.Message)
        self.assertFalse(hasattr(msg, 'postamble'))
        self.assertFalse(hasattr(msg, 'recips'))

    def test_defects_found_again_by_the_parser(self):
        raw = raw_message('gen-defect-nostart.p1.pck')
        self.assertEqual(len(raw.state['defects']), 3)
        msg = Storage.message_from_raw(raw)
        self.assertTrue(msg.defects)
        for defect in msg.defects:
            self.assertIsInstance(defect, Exception)

    def test_text_form(self):
        from Mailman import Message
        for text in (b'Subject: x\n\nFrom here\n',
                     b'From a@example.org  Wed Nov 25 12:00:00 2026\n'
                     b'Subject: x\n\nFrom here\n'):
            msg = Storage.message_from_raw(text)
            self.assertIsInstance(msg, Message.Message)
            self.assertEqual(msg.as_stored_bytes(), text)

    def test_text_form_of_rebuilt_messages_reads_back(self):
        for name, srcs in py2msg_manifest():
            msg = self.converted(srcs[0])
            data = msg.as_stored_bytes()
            again = Storage.message_from_raw(data)
            self.assertEqual(again.get_unixfrom(), msg.get_unixfrom())
            if name == 'gen-long-headers':
                # Folded from the folded text, as Python 2 folded it.
                data = py2msg(name + '.reparsed.txt')
            self.assertEqual(again.as_stored_bytes(), data)

    def test_hand_made_message(self):
        subject = header_instance([(b'Gr\xfc\xdfe', charset_instance())])
        raw = message_instance(_headers=[(b'Subject', subject),
                                         ('X-Uni', 'Gr\xfc\xdfe')],
                               _unixfrom=b'From a@example.org  Wed Nov 25'
                               b' 12:00:00 2026')
        self.assertEqual(Storage.message_from_raw(raw).as_stored_bytes(),
                         b'From a@example.org  Wed Nov 25 12:00:00 2026\n'
                         b'Subject: =?iso-8859-1?q?Gr=FC=DFe?=\n'
                         b'X-Uni: =?utf-8?b?R3LDvMOfZQ==?=\n\nbody\n')



class MessageFromRawCorruptTest(StorageTestCase):
    """What is not a message Python 2 could have stored and flattened
    raises CorruptDataError, and nothing else."""

    def assertCorrupt(self, raw):
        self.assertRaises(Storage.CorruptDataError,
                          Storage.message_from_raw, raw)

    def test_valid_base(self):
        Storage.message_from_raw(message_instance())

    def test_not_messages(self):
        Instance = Storage.Instance
        for raw in (None, 1, 'Subject: x\n\n', [], {}, b''.join,
                    Instance('Mailman.Bouncer', '_BounceInfo', {}),
                    Instance('Mailman.Archiver.HyperArch', 'Article', {}),
                    header_instance([]), charset_instance(),
                    Instance('email.errors', 'MessageDefect', {}),
                    Instance('email.message', 'NoSuchClass', {}),
                    Instance('email.message', 'Message', [1]),
                    Instance('email.message', 'Message', None)):
            with self.subTest(raw):
                self.assertCorrupt(raw)

    def test_bad_states(self):
        Instance = Storage.Instance
        bad = Instance('Mailman.Bouncer', '_BounceInfo', {})
        defect = Instance('email.errors', 'MessageDefect', {'line': None})
        cases = {
            'no headers': {'_headers': None},
            'headers not a list': {'_headers': ((b'Subject', b'x'),)},
            'header not a pair': {'_headers': [(b'Subject',)]},
            'header list': {'_headers': [[b'Subject', b'x']]},
            'header name': {'_headers': [(1, b'x')]},
            'header name unicode': {'_headers': [('Sübject', b'x')]},
            'header value int': {'_headers': [(b'X', 1)]},
            'header value charset': {'_headers': [(b'X',
                                                   charset_instance())]},
            'header value defect': {'_headers': [(b'X', defect)]},
            'header value instance': {'_headers': [(b'X', bad)]},
            'unixfrom': {'_unixfrom': 1},
            'payload int': {'_payload': 1},
            'payload dict': {'_payload': {}},
            'part bytes': {'_payload': [b'x']},
            'part other class': {'_payload': [bad]},
            'part defect': {'_payload': [defect]},
            'payload unicode': {'_payload': 'Gr\xfc\xdfe'},
            'default type': {'_default_type': None},
            'preamble': {'preamble': 1},
            'charset': {'_charset': b'iso-8859-1'},
            'defects': {'defects': None},
            'defect bytes': {'defects': [b'x']},
            'defect other class': {'defects': [bad]},
            'defect state': {'defects': [Instance(
                'email.errors', 'MessageDefect', {'x': 1})]},
            'recips': {'recips': b'a@example.com'},
            'recip': {'recips': [1]},
            'sender': {'_sender': None},
            'reserved attribute': {'policy': None},
            'special attribute': {'__dict__': {}},
            'embedded header': {'_headers': [(b'X', b'a\nBcc: b')]},
            'content type a header': {'_headers': [
                (b'Content-Type', header_instance([
                    (b'text/plain', charset_instance())]))]},
            'empty message/rfc822': {
                '_headers': [(b'Content-Type', b'message/rfc822')],
                '_payload': []},
            'message/rfc822 none': {
                '_headers': [(b'Content-Type', b'message/rfc822')],
                '_payload': None},
            'delivery-status': {
                '_headers': [(b'Content-Type', b'message/delivery-status')],
                '_payload': b'x'},
            'text list': {'_payload': [message_instance()]},
            'new boundary parameters': {
                '_headers': [(b'Content-Type', b"multipart/mixed; "
                              b"a*=utf-8''%FF")],
                '_payload': [message_instance()]},
        }
        for what, state in cases.items():
            with self.subTest(what):
                self.assertCorrupt(message_instance(**state))
        missing = message_instance()
        del missing.state['_payload']
        self.assertCorrupt(missing)

    def test_bad_headers(self):
        cs = charset_instance()
        cases = {
            'old charset string': [(b'x', b'iso-8859-1')],
            'unknown codec': [(b'x', charset_instance(b'x-no-such-codec'))],
            'not a text codec': [(b'x', charset_instance(b'base64'))],
            'header encoding': [(b'x', charset_instance(
                header_encoding=7))],
            'charset state': [(b'x', Storage.Instance(
                'email.charset', 'Charset', {}))],
            'charset name': [(b'x', charset_instance(b'\xff'))],
            'codec name': [(b'x', charset_instance(b'utf-\x008'))],
            'chunk int': [(1, cs)],
            'chunk not a pair': [(b'x',)],
            'chunk unicode not encodable': [('€', charset_instance(
                b'us-ascii', header_encoding=None, input_codec=None,
                output_codec=None))],
        }
        for what, chunks in cases.items():
            with self.subTest(what):
                self.assertCorrupt(message_instance(
                    _headers=[(b'Subject', header_instance(chunks))]))
        for what, state in {'maxlinelen': {'_maxlinelen': '75'},
                            'chunks': {'_chunks': None},
                            'cws': {'_continuation_ws': None},
                            'unknown': {'_header_name': b'Subject'},
                            'too short': {'_maxlinelen': 5,
                                          '_firstlinelen': 5}}.items():
            with self.subTest(what):
                header = header_instance([(b'x' * 100, cs)], **state)
                self.assertCorrupt(message_instance(
                    _headers=[(b'Subject', header)]))

    def test_header_chunk_lines(self):
        cs = charset_instance()
        ascii = charset_instance(b'us-ascii', header_encoding=None,
                                 output_charset=None, input_codec=None,
                                 output_codec=None)
        # More lines than Python 2 could recurse for, found before or
        # while splitting, quickly.
        for size in (19500, 200000):
            started = time.time()
            self.assertCorrupt(message_instance(_headers=[(
                b'Subject', header_instance([(b'\xe4' * size, cs)]))]))
            self.assertLess(time.time() - started, 10)
        # fewer lines are written
        Storage.message_from_raw(message_instance(_headers=[(
            b'Subject', header_instance([(b'\xe4' * 17000, cs)]))]))
        # an empty first chunk that splits into nothing (Python 2:
        # IndexError)
        self.assertCorrupt(message_instance(_headers=[(
            b'Subject', header_instance([(b'', ascii)], _firstlinelen=-5,
                                        _maxlinelen=-5))]))

    def test_header_value_types(self):
        # print wrote str() of a value in a part; Header() failed on an
        # int at the top
        multipart = [(b'Content-Type', b'multipart/mixed; boundary="b"')]
        for value, text in ((None, b'None'), (7, b'7'), (True, b'True')):
            part = message_instance(_headers=[(b'X', value)])
            msg = Storage.message_from_raw(message_instance(
                _headers=multipart, _payload=[part]))
            self.assertIn(b'\nX: %s\n' % text, msg.as_stored_bytes())
        self.assertCorrupt(message_instance(_headers=[(b'X', 7)]))
        self.assertCorrupt(message_instance(_headers=[(b'X', 1.5)]))

    def test_parts_shared_or_too_deep(self):
        part = message_instance()
        multipart = [(b'Content-Type', b'multipart/mixed; boundary="b"')]
        self.assertCorrupt(message_instance(_headers=multipart,
                                            _payload=[part, part]))
        parts = [message_instance()]
        self.assertCorrupt(message_instance(_headers=multipart, _payload=[
            message_instance(_headers=multipart, _payload=parts),
            message_instance(_headers=multipart, _payload=parts)]))
        raw = message_instance()
        for i in range(200):
            raw = message_instance(_headers=multipart, _payload=[raw])
        msg = Storage.message_from_raw(raw)
        self.assertEqual(msg.as_stored_bytes().count(b'\n--b--\n'), 200)
        self.assertCorrupt(message_instance(_headers=multipart,
                                            _payload=[raw]))

        # From a deep stack the message reads, or fails as corrupt.
        def deep(n):
            if n:
                return deep(n - 1)
            try:
                Storage.message_from_raw(raw)
                return 'read'
            except Storage.CorruptDataError:
                return 'corrupt'
        # (3.10 and 3.11 take about 4 frames a level of parts, 3.12 3.)
        self.assertEqual(deep(100), 'read')
        self.assertEqual(deep(sys.getrecursionlimit() - 100), 'corrupt')

    def test_only_corrupt_data_error(self):
        # Every value of a message state replaced by values of the wrong
        # kind: the message reads or raises CorruptDataError.
        Instance = Storage.Instance
        odd = [None, 0, -1, True, 2 ** 70, 1.5, b'', b'\xff\n:', '',
               '€', '\udc80', 'a\ud800b', b'\xed\xb2\x80',
               b'japanese.euc-jp', b'korean.euc-kr', b'8bit', b'\xff',
               [], {}, (), [None], (b'a',),
               Instance('email.header', 'Header', {}),
               Instance('email.charset', 'Charset', {}),
               Instance('email.message', 'Message', {}),
               Instance('email.errors', 'MessageDefect', {}),
               Instance('Mailman.UserDesc', 'UserDesc', {})]

        def paths(value, path=()):
            yield path
            if isinstance(value, Instance):
                value = value.state
            if isinstance(value, dict):
                for k in value:
                    yield from paths(value[k], path + (k,))
            elif isinstance(value, (list, tuple)):
                for i, v in enumerate(value):
                    yield from paths(v, path + (i,))

        def replaced(value, path, new):
            if not path:
                return new
            if isinstance(value, Instance):
                return Instance(value.module, value.name,
                                replaced(value.state, path, new))
            if isinstance(value, dict):
                value = dict(value)
            else:
                kind, value = type(value), list(value)
            value[path[0]] = replaced(value[path[0]], path[1:], new)
            return value if isinstance(value, dict) else kind(value)

        tried = 0
        for source in ('gen-multicharset.p1.pck', 'gen-hold-notice.p1.pck',
                       'gen-dsn.p1.pck'):
            raw = raw_message(source)
            for path in paths(raw):
                for new in odd:
                    try:
                        Storage.message_from_raw(replaced(raw, path, new))
                    except Storage.CorruptDataError:
                        pass
                    tried += 1
        self.assertGreater(tried, 3000)


# =====================================================================
# List configuration: load_config()

SURROGATES = os.path.join(env.SRC, 'tests', 'fixtures', 'py2',
                          'config-surrogates.pck')



def config_fixtures():
    """[(label, marshalled, data)] for every list configuration of the
    fixtures that can be read: config.pck, config.pck.last, config.db
    and config-good.pck.last."""
    out = []
    for label, kind, data in fixture_files():
        base = label.rsplit('/', 1)[-1]
        if label == CORRUPT:
            continue
        if base in ('config.pck', 'config.pck.last', 'config.db',
                    'config-good.pck.last'):
            out.append((label, kind == 'marshal', data))
    # Written by 2.1.39 with lone surrogates in unicode values
    # (tests/fixtures/py2/MANIFEST.txt).
    with open(SURROGATES, 'rb') as fp:
        out.append(('py2/config-surrogates.pck', False, fp.read()))
    return out



def load(label, **kws):
    for name, marshalled, data in config_fixtures():
        if name == label:
            return Storage.load_config(io.BytesIO(data), marshalled, **kws)
    raise KeyError(label)



def raw_config(**attrs):
    """A config.pck that holds attrs under byte string names, as Python 2
    stores them: protocol 3 writes bytes as they are, and the reader
    gives bytes for a Python 2 str."""
    return pickle.dumps(
        {name.encode('ascii'): value for name, value in attrs.items()}, 3)



def load_with(escaped=None, **attrs):
    return Storage.load_config(io.BytesIO(raw_config(**attrs)),
                               escaped=escaped)



def bytes_in(value, path='config'):
    """The paths of the bytes objects in a configuration value."""
    if type(value) is bytes:
        yield path
    elif type(value) is dict:
        for k, v in value.items():
            yield from bytes_in(k, path + '{key}')
            yield from bytes_in(v, '%s[%r]' % (path, k))
    elif type(value) in (list, tuple):
        for i, v in enumerate(value):
            yield from bytes_in(v, '%s[%d]' % (path, i))
    elif type(value).__name__ == '_BounceInfo':
        yield from bytes_in(vars(value), path)



def plain(value):
    """A configuration value with each _BounceInfo as its attributes
    (the class has no __eq__)."""
    if type(value).__name__ == '_BounceInfo':
        return ('_BounceInfo', plain(vars(value)))
    if type(value) in (list, tuple):
        return type(value)(plain(x) for x in value)
    if type(value) is dict:
        return {k: plain(v) for k, v in value.items()}
    return value


RU_DESCRIPTION = 'Русский список рассылки'
RU_SMIRNOV = 'Сергей Смирнов'



class ConfigTestCase(StorageTestCase):
    def assertNoBytesIn(self, config):
        # Nothing in a list's configuration is bytes by nature.
        self.assertEqual(list(bytes_in(config)), [])



class ConfigLoadTest(ConfigTestCase):
    """load_config() gives every attribute of the fixtures as native
    values."""

    def test_legacy_config_becomes_native(self):
        # iso-8859-1 list
        cfg = load('2.1.39/lists/rich/config.pck')
        self.assertEqual(cfg['description'],
                         'Reichhaltige Liste für Übergänge')
        self.assertIsInstance(next(iter(cfg['members'])), str)
        self.assertNoBytesIn(cfg)

    def test_every_fixture_configuration_loads_as_text(self):
        configs = config_fixtures()
        self.assertGreaterEqual(len(configs), 67)
        for label, marshalled, data in configs:
            with self.subTest(label):
                escaped = []
                config = Storage.load_config(io.BytesIO(data), marshalled,
                                             escaped)
                self.assertIs(type(config), dict)
                self.assertTrue(all(type(k) is str for k in config))
                self.assertNoBytesIn(config)
                if label == 'py2/config-surrogates.pck':
                    self.assertEqual(escaped, ['passwords'])
                else:
                    self.assertEqual(escaped, [])
                for info in config.get('bounce_info', {}).values():
                    if not label.endswith('config.db'):
                        self.assertEqual(type(info).__name__, '_BounceInfo')
                        self.assertEqual(type(info).__module__,
                                         'Mailman.Bouncer')

    def test_conversion_is_idempotent(self):
        for label, marshalled, data in config_fixtures():
            with self.subTest(label):
                once = Storage.load_config(io.BytesIO(data), marshalled)
                saved = Storage.dumps(once)
                twice = Storage.load_config(io.BytesIO(saved))
                self.assertEqual(plain(once), plain(twice))
                self.assertNoBytesIn(twice)
                self.assertEqual(Storage.dumps(twice), saved)

    def test_schema_names_attributes_of_2_1_39(self):
        # CONFIG_SCHEMA lists the attributes whose strings are not text
        # in the list's charset; the others need no entry.
        for name in ('plain', 'priv', 'rich', 'russian'):
            config = load('2.1.39/lists/%s/config.pck' % name)
            self.assertEqual(len(config), 145)
            self.assertEqual(set(Storage.CONFIG_SCHEMA) - set(config),
                             set())

    def test_german_list(self):
        config = load('2.1.39/lists/rich/config.pck')
        self.assertEqual(config['preferred_language'], 'de')
        self.assertEqual(config['subject_prefix'], '[rich] ')
        self.assertEqual(config['usernames']['carol@example.com'],
                         'Carol M\xfcller')
        self.assertEqual(config['usernames']['kenji@example.jp'],
                         '山田健二')
        self.assertEqual(config['members']['bob.upper@example.com'],
                         'Bob.Upper@example.com')
        self.assertEqual(config['digest_members']['dave@example.com'], 0)
        info = config['bounce_info']['ivan@example.com']
        self.assertEqual(info.member, 'ivan@example.com')
        self.assertIs(type(info.score), float)
        self.assertEqual(info.date, (2026, 11, 24))
        self.assertIsNone(info.cookie)
        info = config['bounce_info']['grace@example.com']
        self.assertIs(type(info.score), int)
        self.assertEqual(info.cookie,
                         '3bb45210dd590417c13aa0e6c8710fff5a306e55')
        self.assertEqual(config['topics'][0],
                         ('Announcements', 'announce|ankuendigung',
                          'Ank\xfcndigungen', False))

    def test_english_list(self):
        config = load('2.1.39/lists/plain/config.pck')
        self.assertEqual(config['subject_prefix'], '[Plain] ')
        self.assertEqual(config['real_name'], 'Plain')
        self.assertEqual(config['owner'], ['owner@example.com'])
        self.assertEqual(config['usernames']['paula@example.com'],
                         'Paula Plain')
        self.assertEqual(len(config['password']), 40)

    def test_russian_list_at_every_data_version(self):
        # KOI8-R up to 2.1.14 (data_version 98), UTF-8 from 2.1.20 (108)
        # on.
        for release, version in (('2.1.3', 88), ('2.1.5', 90),
                                 ('2.1.9', 96), ('2.1.14', 98),
                                 ('2.1.20', 108), ('2.1.29', 110),
                                 ('2.1.33', 112), ('2.1.39', 112)):
            with self.subTest(release):
                config = load('%s/lists/russian/config.pck' % release)
                self.assertEqual(config['data_version'], version)
                self.assertEqual(config['description'], RU_DESCRIPTION)
                self.assertEqual(config['usernames']['smirnov@example.ru'],
                                 RU_SMIRNOV)
                self.assertEqual(config['subject_prefix'], '[russian] ')
                self.assertEqual(config['usernames']['john@example.com'],
                                 'John Smith')

    def test_config_db_of_2_0(self):
        config = load('oldfmt/config.db')
        self.assertEqual(config['data_version'], 21)
        # An English list: ISO-8859-1 stands for US-ASCII.
        self.assertEqual(config['description'], 'Liste f\xfcr alte Daten')
        self.assertEqual(config['members']['bob.smith@example.com'],
                         'Bob.Smith@example.com')
        for value in config['bounce_info'].values():
            self.assertIs(type(value), list)

    def test_lone_surrogates_of_python_2_unicode_are_kept(self):
        # Utils.canonstr('&#55357;') of 2.1.39 stored such names.
        config = load('py2/config-surrogates.pck')
        self.assertEqual(config['usernames']['emoji@example.com'],
                         'Emoji \ud83d Fan')
        self.assertEqual(config['usernames']['cesu@example.com'],
                         'Bad \udce4 utf8')
        self.assertEqual(config['usernames']['bytes@example.com'], 'Ольга')
        self.assertEqual(config['subject_prefix'], '[x \ude00] ')
        again = Storage.load_config(io.BytesIO(Storage.dumps(config)))
        self.assertEqual(again, config)

    def test_list_charset_wins_over_utf8(self):
        # 'é' as UTF-8 bytes in an English (iso-8859-1) list
        cfg = load_with(description=b'caf\xc3\xa9', preferred_language=b'en')
        self.assertEqual(cfg['description'], 'caf\xc3\xa9')

    def test_undecodable_text_is_escaped_and_reported(self):
        escaped = []
        cfg = load_with(description=b'caf\xe9', preferred_language=b'ja',
                        info='日本'.encode('euc-jp'),
                        topics=[(b'n', b're', b'caf\xe9', False),
                                (b'm', b're', b'\xe9', False)],
                        escaped=escaped)
        self.assertEqual(cfg['description'], 'caf\udce9')
        self.assertEqual(cfg['info'], '日本')
        self.assertEqual(cfg['topics'][1][2], '\udce9')
        self.assertEqual(sorted(escaped), ['description', 'topics'])
        self.assertEqual(
            Storage.loads_pickle(Storage.dumps(cfg))['description'],
            'caf\udce9')
        # The same from a file already converted: nothing to report.
        escaped = []
        again = Storage.load_config(io.BytesIO(Storage.dumps(cfg)),
                                    escaped=escaped)
        self.assertEqual(again, cfg)
        self.assertEqual(escaped, [])

    def test_undecodable_bytes_in_a_shared_value_are_reported_for_each(self):
        shared = [b'caf\xe9']
        escaped = []
        cfg = load_with(preferred_language=b'ja', site_one=shared,
                        site_two=shared, escaped=escaped)
        self.assertEqual(cfg['site_two'], ['caf\udce9'])
        self.assertEqual(sorted(escaped), ['site_one', 'site_two'])

    def test_broken_multibyte_sequence(self):
        cfg = load_with(preferred_language=b'ja',
                        description='日本'.encode('euc-jp') + b'\xa4')
        self.assertEqual(cfg['description'], '日本\udca4')

    def test_language_without_a_charset_is_ascii(self):
        escaped = []
        cfg = load_with(preferred_language=b'xx', description=b'caf\xe9',
                        info=b'plain', escaped=escaped)
        self.assertEqual(cfg['description'], 'caf\udce9')
        self.assertEqual(cfg['info'], 'plain')
        self.assertEqual(escaped, ['description'])

    def test_password_is_never_replaced(self):
        escaped = []
        cfg = load_with(passwords={b'a@example.com': b'p\xffw'},
                        escaped=escaped)
        self.assertEqual(cfg['passwords'], {'a@example.com': 'p\udcffw'})
        self.assertEqual(escaped, ['passwords'])
        # Not text of the list's charset either.
        cfg = load_with(preferred_language=b'de', password=b'p\xe4ss',
                        owner=[b'j\xf6rg@example.com'])
        self.assertEqual(cfg['password'], 'p\udce4ss')
        self.assertEqual(cfg['owner'], ['j\udcf6rg@example.com'])

    def test_text_is_left_alone(self):
        # Python 2 unicode, and every string of the Python 3 forks.
        cfg = load_with(preferred_language='ja', description='caf\xe9',
                        password='p\xe4ss',
                        usernames={'a@example.com': 'J\xf6rg'})
        self.assertEqual(cfg['description'], 'caf\xe9')
        self.assertEqual(cfg['password'], 'p\xe4ss')
        self.assertEqual(cfg['usernames'], {'a@example.com': 'J\xf6rg'})
        fork = pickle.dumps({'preferred_language': 'de', 'info': 'Gr\xfc\xdfe',
                             'members': {'a@example.com': 0}}, 4)
        self.assertEqual(Storage.load_config(io.BytesIO(fork)),
                         {'preferred_language': 'de', 'info': 'Gr\xfc\xdfe',
                          'members': {'a@example.com': 0}})

    def test_attributes_not_in_the_schema_are_text(self):
        self.assertNotIn('site_extra', Storage.CONFIG_SCHEMA)
        cfg = load_with(preferred_language=b'de',
                        site_extra=[b'Gr\xfc\xdfe', 'unicode', 1,
                                    {b'k\xe9y': (b'v', None, 2.5)}])
        self.assertTypedEqual(cfg['site_extra'], [
            'Gr\xfc\xdfe', 'unicode', 1, {'k\xe9y': ('v', None, 2.5)}])

    def test_colliding_keys_keep_the_first(self):
        cfg = load_with(members={b'a@example.com': 0, 'a@example.com': 'A'},
                        site_extra=[{b'k': 1, 'k': 2}])
        self.assertEqual(cfg['members'], {'a@example.com': 0})
        self.assertEqual(cfg['site_extra'], [{'k': 1}])
        # An attribute stored under both kinds of name.
        data = pickle.dumps({b'info': b'first', 'info': 'second'}, 3)
        self.assertEqual(Storage.load_config(io.BytesIO(data)),
                         {'info': 'first'})

    def test_shared_string_is_converted_once(self):
        # A pickle writes a string once and refers to it again; reading
        # must take memory in proportion to the file.
        big = b'B' * 10000
        cfg = load_with(real_name=b'x', preferred_language=b'en',
                        accept_these_nonmembers=[big] * 100)
        values = cfg['accept_these_nonmembers']
        self.assertEqual(values[0], 'B' * 10000)
        self.assertTrue(all(v is values[0] for v in values),
                        'the string is copied')

    def test_shared_container_follows_each_rule(self):
        shared = [b'J\xf6rg']
        cfg = load_with(preferred_language=b'de', owner=shared,
                        site_names=shared)
        self.assertEqual(cfg['owner'], ['J\udcf6rg'])
        self.assertEqual(cfg['site_names'], ['J\xf6rg'])

    def test_corrupt_configurations(self):
        self.assertRaises(Storage.CorruptDataError, Storage.load_config,
                          io.BytesIO(fixture(CORRUPT)))
        self.assertRaises(Storage.CorruptDataError, Storage.load_config,
                          io.BytesIO(b''))
        with self.assertRaises(Storage.CorruptDataError) as cm:
            Storage.load_config(io.BytesIO(pickle.dumps([1, 2], 1)))
        self.assertEqual(str(cm.exception),
                         'Load() expected to return a dictionary')
        loop = []
        loop.append(loop)
        for bad in ({1: 2}, {b'\xe9': 1}, {'\xe9': 1},
                    {b'x': nested_list(200)}, {b'x': loop}):
            with self.subTest(bad):
                self.assertRaises(Storage.CorruptDataError,
                                  Storage.load_config,
                                  io.BytesIO(pickle.dumps(bad, 3)))
        self.assertRaises(Storage.CorruptDataError, Storage.load_config,
                          io.BytesIO(b'[i\x01\x00\x00\x000'), True)
        # Trailing data.
        self.assertRaises(Storage.CorruptDataError, Storage.load_config,
                          io.BytesIO(raw_config(info=b'x') + b'x'))

    def test_instance_of_another_class_is_refused(self):
        # It could not be written back: only _BounceInfo is stored in a
        # list's configuration.
        from Mailman.UserDesc import UserDesc
        data = pickle.dumps({b'bounce_info': {b'a@example.com': UserDesc()}},
                            3)
        self.assertRaises(Storage.CorruptDataError, Storage.load_config,
                          io.BytesIO(data))


    def test_bounce_info_with_a_special_attribute_is_refused(self):
        # setattr() of such a name raises or swaps the object's class.
        from Mailman.Bouncer import _BounceInfo
        for name, value in (('__class__', 1), ('__dict__', 1),
                            ('__class__', b'x'), ('__dict__', {})):
            info = _BounceInfo('a@example.com', 1.0, (2020, 1, 1), 3)
            vars(info)[name] = value
            data = pickle.dumps({b'bounce_info': {b'a@example.com': info}},
                                3)
            with self.subTest(name=name, value=value):
                self.assertRaises(Storage.CorruptDataError,
                                  Storage.load_config, io.BytesIO(data))


# The rules of CONFIG_SCHEMA, written out again: the keys of a
# top-level dict and everything else are ASCII (A) or text (T).
SCHEMA_RULES = {
    'AA': """accept_these_nonmembers acceptable_aliases available_languages
        ban_list discard_these_nonmembers dmarc_moderation_addresses
        equivalent_domains filter_filename_extensions filter_mime_types
        hold_and_cmd_autoresponses hold_these_nonmembers host_name
        language members moderator owner pass_filename_extensions
        pass_mime_types password passwords preferred_language real_name
        regular_exclude_lists regular_include_lists
        reject_these_nonmembers reply_to_address subscribe_auto_approval
        umbrella_member_suffix user_options web_page_url admin_responses
        postings_responses request_responses bounce_info delivery_status
        digest_members one_last_digest linked_newsgroup nntp_host
        mod_password post_password""".split(),
    'AT': ['usernames', 'topics_userinterest'],
    'TT': ['description', 'info', 'subject_prefix', 'topics',
           'a_site_attribute'],
}



class ConfigSchemaTest(ConfigTestCase):
    """Each attribute is decoded by its own rule."""

    def test_every_attribute_follows_its_rule(self):
        listed = [n for rule in ('AA', 'AT') for n in SCHEMA_RULES[rule]]
        self.assertEqual(sorted(listed), sorted(Storage.CONFIG_SCHEMA))
        # 8-bit bytes in a German list: text is ISO-8859-1, and what
        # should be ASCII is escaped and reported.
        decoded = {'A': 'x\udce9', 'T': 'x\xe9'}
        for rule, names in SCHEMA_RULES.items():
            keys, values = decoded[rule[0]], decoded[rule[1]]
            for name in names:
                if name == 'preferred_language':
                    continue
                for raw, value, rules in (
                        ({b'x\xe9': [b'x\xe9', (b'x\xe9',)]},
                         {keys: [values, (values,)]}, rule),
                        ({b'x\xe9': b'x\xe9'}, {keys: values}, rule),
                        ([b'x\xe9'], [values], rule[1]),
                        (b'x\xe9', values, rule[1])):
                    with self.subTest(name=name, raw=raw):
                        escaped = []
                        config = load_with(escaped, preferred_language=b'de',
                                           **{name: raw})
                        self.assertTypedEqual(config[name], value)
                        self.assertEqual(escaped,
                                         [name] if 'A' in rules else [])
        escaped = []
        config = load_with(escaped, preferred_language=b'x\xe9')
        self.assertEqual(config['preferred_language'], 'x\udce9')
        self.assertEqual(escaped, ['preferred_language'])

    def test_config_value_follows_the_rule_of_the_attribute(self):
        # One value outside a file, as bin/convert_py2_config_template
        # gets it from a file written for Mailman 2.1: bytes where
        # Python 2 had a str.
        value = Storage.config_value
        latin1 = 'iso-8859-1'
        self.assertTypedEqual(value('description', b'gr\xfc\xdf', latin1),
                              'gr\xfc\xdf')
        self.assertTypedEqual(
            value('description', b'\xa4\xa2\xff', 'euc-jp'),
            '\u3042\udcff')
        self.assertTypedEqual(value('owner', [b'b\xe4r@example.com'], latin1),
                              ['b\udce4r@example.com'])
        self.assertTypedEqual(
            value('usernames', {b'\xe9@example.com': b'\xe9'}, latin1),
            {'\udce9@example.com': '\xe9'})
        # Text is taken as it is.
        nested = {'k\xe9': ['\udce9', ('\u3042', 1, None, 1.5, True)]}
        self.assertTypedEqual(value('topics', nested, 'euc-jp'), nested)
        self.assertTypedEqual(value('no_such_attribute', (b'\xe9',), latin1),
                              ('\xe9',))



class ConfigRecodeTest(ConfigTestCase):
    """Romanian and Russian text stored before data_version 108 is read
    as versions.py of 2.1.39 recoded it."""

    def test_as_versions_py_recodes(self):
        from Mailman.Bouncer import _BounceInfo
        koi8 = RU_DESCRIPTION.encode('koi8-r')
        # valid UTF-8 (and KOI8-R)
        utf8 = 'Ж'.encode('utf-8')
        info = _BounceInfo(koi8, 1.0, (2026, 1, 1), 3)
        escaped = []
        config = load_with(
            preferred_language=b'ru', data_version=107, real_name=b'R',
            description=koi8, info=utf8, msg_footer='unicode stays',
            topics=[(b'name', b're', koi8, False)],
            usernames={b'a@example.com': koi8, b'b@example.com': 'Б'},
            passwords={b'a@example.com': koi8},
            # Dict keys and instances are not recoded.
            language={koi8: b'ru'},
            bounce_info={b'a@example.com': info}, escaped=escaped)
        self.assertNoBytesIn(config)
        self.assertEqual(config['description'], RU_DESCRIPTION)
        self.assertEqual(config['info'], 'Ж')
        self.assertEqual(config['msg_footer'], 'unicode stays')
        self.assertEqual(config['topics'],
                         [('name', 're', RU_DESCRIPTION, False)])
        self.assertEqual(config['usernames'], {
            'a@example.com': RU_DESCRIPTION, 'b@example.com': 'Б'})
        # The bytes a browser now sends for the same password.
        self.assertEqual(config['passwords']['a@example.com'],
                         RU_DESCRIPTION.encode().decode('ascii',
                                                        'surrogateescape'))
        self.assertEqual(list(config['language']),
                         [koi8.decode('ascii', 'surrogateescape')])
        self.assertEqual(config['bounce_info']['a@example.com'].member,
                         koi8.decode('ascii', 'surrogateescape'))
        self.assertEqual(sorted(escaped),
                         ['bounce_info', 'language', 'passwords'])
        # Romanian.
        ro = 'Listă de test'
        config = load_with(preferred_language=b'ro', data_version=90,
                           description=ro.encode('iso-8859-2'))
        self.assertEqual(config['description'], ro)

    def test_not_recoded(self):
        koi8 = RU_DESCRIPTION.encode('koi8-r')
        for lang, version, text in (
                (b'ru', 108, koi8.decode('utf-8', 'surrogateescape')),
                (b'en', 107, koi8.decode('iso-8859-1')),
                (b'de', 1, koi8.decode('iso-8859-1'))):
            with self.subTest(lang, version=version):
                config = load_with(preferred_language=lang,
                                   data_version=version, description=koi8)
                self.assertEqual(config['description'], text)


# =====================================================================
# Pending requests: load_pending()



def pending_fixtures():
    """[(label, data)] for every pending.pck of the fixtures: the old
    format and those of the snapshots (data/pending.pck of 2.1.3 is the
    site-wide database of releases before 2.1.5)."""
    return [(label, data) for label, kind, data in fixture_files()
            if label.rsplit('/', 1)[-1] == 'pending.pck']



def pending_plain(value):
    """A pending database or record with each UserDesc as its attributes
    and each message as its class and text (neither has an __eq__)."""
    t = type(value)
    if t.__name__ == 'UserDesc':
        return ('UserDesc', typed(vars(value)))
    if hasattr(value, 'as_stored_bytes'):
        return ('Message', t.__name__, value.as_stored_bytes())
    if t in (list, tuple):
        return (t.__name__, [pending_plain(x) for x in value])
    if t is dict:
        return ('dict', sorted(((pending_plain(k), pending_plain(v))
                                for k, v in value.items()), key=repr))
    return typed(value)



def stored(db):
    """db as Mailman.Pending writes it: the message of a probe as its
    text."""
    return {k: v[:2] + (v[2].as_stored_bytes(),)
            if type(v) is tuple and v[:1] == ('P',) else v
            for k, v in db.items()}



def userdesc(**attrs):
    """A UserDesc with exactly the attributes attrs."""
    from Mailman.UserDesc import UserDesc
    ud = UserDesc()
    vars(ud).update(attrs)
    return ud



def raw_userdesc(**state):
    return Storage.Instance('Mailman.UserDesc', 'UserDesc', state)


PROBE = (b'From: MAILER-DAEMON@example.com\n'
         b'To: rich-bounces@example.com\n'
         b'Subject: Undelivered Mail Returned to Sender\n\n'
         b'Gr\xc3\xbc\xc3\x9fe, the probe bounced.\n')
C1, C2, C3 = [c * 40 for c in '123']



class RawPickler(pickle.Pickler):
    """Pickles a raw value: an Instance as an instance of the class it
    stands for."""

    def reducer_override(self, obj):
        if type(obj) is not Storage.Instance:
            return NotImplemented
        module = __import__(obj.module, fromlist=[obj.name])
        return getattr(module, obj.name), (), obj.state



def dumps_raw(raw):
    """Protocol 3 writes bytes as they are, and the reader gives bytes
    for a Python 2 str."""
    fp = io.BytesIO()
    RawPickler(fp, 3).dump(raw)
    return fp.getvalue()



def raw_pending(records, version=2):
    """The pending.pck of Python 2 for records, {cookie: raw record}."""
    raw = {k.encode('ascii'): v for k, v in records.items()}
    raw[b'evictions'] = {c.encode('ascii'): 1795798875.5 + i
                         for i, c in enumerate(sorted(records))}
    raw[b'version'] = version
    return dumps_raw(raw)



def load_pending(data, language=None, **kws):
    return Storage.load_pending(io.BytesIO(data), language, **kws)



class PendingLoadTest(StorageTestCase):
    """load_pending() gives the records of every pending database of the
    fixtures as native values."""

    def test_every_fixture_loads(self):
        from Mailman.Message import Message
        from Mailman.UserDesc import UserDesc
        fixtures = pending_fixtures()
        # oldfmt, data/pending.pck of 2.1.3 and three lists of each of
        # the seven other releases.
        self.assertEqual(len(fixtures), 23)
        layouts = {
            'S': (str, UserDesc), 'U': (str, str), 'C': (str, str, str, int),
            'H': (str, int), 'E': (str, str, str), 'P': (str, str, Message),
        }
        kinds = set()
        for label, data in fixtures:
            with self.subTest(label):
                db = load_pending(data)
                self.assertIs(type(db['version']), int)
                for cookie, when in db['evictions'].items():
                    self.assertRegex(cookie, '^[0-9a-f]{40}$')
                    self.assertIs(type(when), float)
                for key, rec in db.items():
                    self.assertIs(type(key), str)
                    if key in ('evictions', 'version'):
                        continue
                    self.assertRegex(key, '^[0-9a-f]{40}$')
                    self.assertIs(type(rec), tuple)
                    kinds.add(rec[:1])
                    if not rec:
                        continue
                    self.assertEqual(len(rec), len(layouts[rec[0]]))
                    for value, cls in zip(rec, layouts[rec[0]]):
                        self.assertIsInstance(value, cls)
                    if rec[0] == 'S':
                        self.assertIs(type(rec[1]), UserDesc)
                        self.assertEqual(
                            {k: type(v) for k, v in vars(rec[1]).items()},
                            {'address': str, 'fullname': str,
                             'password': str, 'digest': int,
                             'language': str})
        self.assertEqual(kinds, {(), ('S',), ('U',), ('C',), ('H',),
                                 ('E',), ('P',)})

    def test_save_and_reload(self):
        # What Storage.dump() writes of a loaded database loads as the
        # same values, and a second save writes the same bytes.
        for label, data in pending_fixtures():
            with self.subTest(label):
                once = load_pending(data)
                saved = Storage.dumps(stored(once))
                self.assertEqual(saved[:2], b'\x80\x04')
                twice = load_pending(saved)
                self.assertEqual(pending_plain(twice), pending_plain(once))
                self.assertEqual(Storage.dumps(stored(twice)), saved)

    def test_old_format(self):
        db = load_pending(fixture('oldfmt/pending.pck'))
        self.assertEqual(db['version'], 1)
        self.assertEqual(db['0034dd45cd730f78b7e7ee22ca9f9a64fbef6396'], ())
        self.assertEqual(
            pending_plain(db['63281777d895fb2afb06a66f789a8f64dee36786']),
            pending_plain(('S', userdesc(
                address='alice@example.com', fullname='Alice Old',
                password='alicepw', digest=1, language='en'))))
        self.assertTypedEqual(
            db['98a22a3238daf513b64b7a7738ffb17fbac3346c'],
            ('C', 'alice@example.com', 'alice@example.net', 0))
        self.assertTypedEqual(
            db['8c58d03096d0169885dcb3da8b65d355c1882b88'],
            ('E', 'oldlist', 'bob@example.com'))
        self.assertTypedEqual(
            db['3a76c55af7849475d2eca44b2fd1dc005c966809'], ('H', 99))
        self.assertTypedEqual(
            db['evictions']['98a22a3238daf513b64b7a7738ffb17fbac3346c'],
            1075259203.0)

    def test_records_of_2139(self):
        db = load_pending(fixture('2.1.39/lists/plain/pending.pck'))
        self.assertEqual(db['version'], 2)
        self.assertEqual(
            pending_plain(db['76d4f655e305014d373ca3694c2692a18e9e0365']),
            pending_plain(('S', userdesc(
                address='victor@example.com', fullname='Victor Pending',
                password='victor-pw', digest=0, language='en'))))
        self.assertTypedEqual(db['0f037f50c28e3c3ff8b37c3a76ee77f2b719d31f'],
                              ('U', 'quentin@example.com'))
        self.assertTypedEqual(
            db['d14720fc27a8feafca8bd0e8e024b5599af45e74'],
            ('C', 'rachel@example.com', 'rachel@example.org', 0))
        db = load_pending(fixture('2.1.39/lists/rich/pending.pck'))
        op, member, msg = db['bcc53f1a3cee200e7556baec6313add3b71de821']
        self.assertEqual((op, member), ('P', 'grace@example.com'))
        self.assertEqual(type(msg).__name__, 'Message')
        self.assertEqual(msg.as_stored_bytes(),
                         py2msg('2.1.39-pending-rich.txt'))
        self.assertTypedEqual(db['3bb45210dd590417c13aa0e6c8710fff5a306e55'],
                              ('E', 'rich', 'grace@example.com'))
        self.assertTypedEqual(db['d41bcae8bae2282fcbbb2f7203f8f2f40cdd329f'],
                              ('H', 2))

    def test_site_wide_database_of_213(self):
        db = load_pending(fixture('2.1.3/data/pending.pck'))
        self.assertEqual(db['version'], 1)
        self.assertTypedEqual(db['e8420011c4dcc9e2a765ef68b40da40884d9ec00'],
                              ('E', 'rich', 'ivan@example.com'))

    def records(self):
        # A fullname is unicode from the web and a byte string from an
        # email command; the other strings are byte strings.
        return {
            C1: (b'S', raw_userdesc(address=b'j@example.com',
                                    fullname='J\xf6rg', password=b'p\xe4ss',
                                    digest=True, language=b'de')),
            C2: (b'S', raw_userdesc(address=b'k@ex\xe4mple.com',
                                    fullname=b'K\xe4the', digest=None,
                                    invitation=b'rich')),
            C3: (b'H', 1, 'text', None, 2.5),
        }

    def test_strings_of_both_python2_types(self):
        db = load_pending(raw_pending(self.records()), 'de')
        self.assertEqual(pending_plain(db[C1][1]), pending_plain(userdesc(
            address='j@example.com', fullname='J\xf6rg',
            password='p\udce4ss', digest=True, language='de')))
        # The name is text in the charset of the list; the rest is ASCII,
        # other bytes kept as surrogate escapes.
        self.assertEqual(pending_plain(db[C2][1]), pending_plain(userdesc(
            address='k@ex\udce4mple.com', fullname='K\xe4the', digest=None,
            invitation='rich')))
        self.assertTypedEqual(db[C3], ('H', 1, 'text', None, 2.5))
        self.assertEqual(set(db['evictions']), {C1, C2, C3})

    def test_fullname_in_the_charset_of_the_list(self):
        kaethe = 'K\xe4the'
        for language, raw, fullname in (
                ('de', kaethe.encode('iso-8859-1'), kaethe),
                ('ja', kaethe.encode('euc-jp'), kaethe),
                # does not decode in the charset of the list
                ('ja', b'K\xe4the', 'K\udce4the'),
                # the site-wide database of 2.1.4 belongs to no list
                (None, b'K\xe4the', 'K\udce4the'),
                (None, b'Kathe', 'Kathe')):
            with self.subTest(language=language, raw=raw):
                db = load_pending(raw_pending(
                    {C1: (b'S', raw_userdesc(fullname=raw))}), language)
                self.assertTypedEqual(db[C1][1].fullname, fullname)
                # Text is not decoded again.
                again = load_pending(Storage.dumps(db), language)
                self.assertTypedEqual(again[C1][1].fullname, fullname)

    def test_fullname_in_the_charset_as_of_the_data_version(self):
        # Russian text was KOI8-R before data_version 108: an update
        # step that knows the stored version of the list passes it.
        koi8 = RU_SMIRNOV.encode('koi8-r')
        data = raw_pending({C1: (b'S', raw_userdesc(fullname=koi8))})
        escaped = koi8.decode('utf-8', 'surrogateescape')
        for version, want in ((98, RU_SMIRNOV), (108, escaped),
                              (None, escaped)):
            with self.subTest(version=version):
                db = load_pending(data, 'ru', data_version=version)
                self.assertEqual(db[C1][1].fullname, want)
        self.assertEqual(load_pending(data, 'ru')[C1][1].fullname, escaped)
        self.assertEqual(
            load_pending(data, 'de', data_version=98)[C1][1].fullname,
            koi8.decode('iso-8859-1'))

    def test_userdesc_is_written_as_itself(self):
        db = {C1: ('S', userdesc(address='j@example.com', fullname='J\xf6rg',
                                 password='p\udce4ss', digest=1,
                                 language='de', invitation='rich')),
              'evictions': {C1: 1795798875.5}, 'version': 3}
        saved = Storage.dumps(db)
        self.assertEqual(pending_plain(load_pending(saved)),
                         pending_plain(db))
        self.assertTypedEqual(
            Storage.loads_pickle(saved)[C1][1],
            raw_userdesc(address='j@example.com', fullname='J\xf6rg',
                         password='p\udce4ss', digest=1, language='de',
                         invitation='rich'))

    def test_message_of_a_probe_read_from_either_form(self):
        for form in (PROBE, raw_message(
                '2.1.39/lists/rich/pending.pck'
                '#bcc53f1a3cee200e7556baec6313add3b71de821')):
            db = load_pending(raw_pending(
                {C1: (b'P', b'grace@example.com', form)}))
            self.assertEqual(db[C1][2].as_stored_bytes(),
                             Storage.message_from_raw(form).as_stored_bytes())

    def test_mailman_20_pending_subscriptions(self):
        with open(os.path.join(OLDFMT, 'pending_subscriptions.db'),
                  'rb') as fp:
            db = Storage.load_pending_subscriptions(fp)
        self.assertTypedEqual(db, {
            123456: ('victor@example.com', 'victorpw', 0, 1012345600),
            234567: ('alice@example.com', 'alicepw', 1, 1012345660),
            'lastculltime': 1012345000,
        })
        # ... which Pending._update() makes a pending database that can
        # be saved.
        from Mailman import Pending
        new = Pending._update(db)
        self.assertEqual(sorted(new), ['123456', '234567', 'evictions'])
        self.assertEqual(pending_plain(load_pending(Storage.dumps(new))),
                         pending_plain(new))



class PendingPython3MessageTest(StorageTestCase):
    def test_probe_message_pickled_as_an_object(self):
        from Mailman import Message
        msg = Message.message_from_bytes(PROBE)
        db = load_pending(Storage.dumps(
            {C1: ('P', 'grace@example.com', msg),
             'evictions': {C1: 1795798875.5}, 'version': 3}))
        op, member, loaded = db[C1]
        self.assertEqual((op, member), ('P', 'grace@example.com'))
        self.assertIs(type(loaded), Message.Message)
        self.assertEqual(loaded.as_bytes(), PROBE)
        self.assertEqual(loaded.as_stored_bytes(), msg.as_stored_bytes())



class PendingCorruptTest(StorageTestCase):
    """What Mailman never stores in a pending database raises
    CorruptDataError."""

    def assertCorrupt(self, raw):
        with self.assertRaises(Storage.CorruptDataError) as cm:
            load_pending(dumps_raw(raw))
        return str(cm.exception)

    def test_not_a_pickle(self):
        for data in (b'', b'garbage', fixture(CORRUPT)[:50]):
            with self.assertRaises(Storage.CorruptDataError):
                load_pending(data)

    def test_values_never_stored(self):
        ud = raw_userdesc(address=b'a@example.com')
        bounce = Storage.Instance('Mailman.Bouncer', '_BounceInfo', {})
        for raw in (
                [],
                {1: (b'H', 1)},
                {b'k': [b'H', 1]},
                {b'k': (b'H', bounce)},
                {b'k': (b'S', raw_userdesc(__class__=b'a'))},
                {b'k': (b'P', b'a@example.com', 5)},
                {b'k': (b'P', b'a@example.com', 'text')},
                {b'k': (b'P', b'a@example.com', ud)},
                {b'k': (b'H', 1), 'k': (b'H', 2)},
                {b'evictions': []},
                {b'evictions': {b'k': b'soon'}},
                {b'evictions': {7: 1.0}},
                {b'evictions': {b'k': 1.0, 'k': 2.0}},
                {b'version': b'2'}):
            with self.subTest(raw=raw):
                self.assertCorrupt(raw)

    def test_database_without_evictions(self):
        # Pending cannot save it: every record needs its time.
        for raw in ({}, {b'version': 2},
                    {b'c1': (b'U', b'a@example.com'), b'version': 2}):
            with self.subTest(raw=raw):
                self.assertIn('evictions', self.assertCorrupt(raw))

    def test_messages_do_not_name_the_cookie(self):
        # Cookies confirm requests: they must not reach the logs.
        c = C1.encode('ascii')
        for raw in ({c: [b'U', b'x']},
                    {c: (b'U', bounce_instance())},
                    {c: (b'S', raw_userdesc(__class__=1))},
                    {c: (b'P', b'a@example.com', 5)},
                    {c: (b'H', 1), b'evictions': {c: b'soon'}},
                    {c: (b'H', 1), C1: (b'H', 2)},
                    {b'evictions': {c: 1.0, C1: 2.0}}):
            with self.subTest(raw=raw):
                self.assertNotIn(C1, self.assertCorrupt(raw))

    def test_probe_without_a_message_or_with_a_broken_one(self):
        self.assertIn('without a message',
                      self.assertCorrupt({b'k': (b'P', b'a@example.com', 5)}))
        # A message that cannot be rebuilt is reported by its own error.
        error = self.assertCorrupt(
            {b'k': (b'P', b'a@example.com', message_instance(_headers=5))})
        self.assertNotIn('without a message', error)
        self.assertIn('message headers', error)

    def test_user_description_without_attributes(self):
        # ('S', UserDesc) whose state is the list [1]
        data = (b"(dp0\nS'k'\np1\n(S'S'\np2\n(iMailman.UserDesc\n"
                b"UserDesc\np3\n(lp4\nI1\nabtp5\ns.")
        self.assertIs(type(Storage.loads_pickle(data)[b'k'][1].state), list)
        with self.assertRaises(Storage.CorruptDataError):
            load_pending(data)

    def test_mailman_20_file_is_not_a_dict(self):
        with self.assertRaises(Storage.CorruptDataError):
            Storage.load_pending_subscriptions(io.BytesIO(b'[\0\0\0\0'))



def bounce_instance():
    return Storage.Instance('Mailman.Bouncer', '_BounceInfo', {})


# =====================================================================
# Messages pickled by Python 3

MULTIPART = (b'From probe@example.org  Wed Nov 25 12:00:00 2026\n'
             b'From: a@example.com\n'
             b'Subject: =?iso-8859-1?q?Gr=FC=DFe?=\n'
             b'X-Raw: caf\xe9\n'
             b'X-Long: ' + b'word ' * 30 + b'\n'
             b'MIME-Version: 1.0\n'
             b'Content-Type: multipart/mixed; boundary="B"\n\n'
             b'preamble\n--B\n'
             b'Content-Type: text/plain; charset=iso-8859-1\n\n'
             b'From the body\n8-bit \xe9\n--B\n'
             b'Content-Type: message/rfc822\n\n'
             b'Subject: inner\n\nbody\n--B--\nepilogue\n')

# Messages the parser finds defects in.
DEFECTIVE = (
    b'Content-Type: multipart/mixed; boundary="B"\n\n--B\n\nnever closed\n',
    b'Content-Type: multipart/mixed\n\n--B\n\nno boundary\n--B--\n',
    b'Subject: x\nFrom nobody Wed Nov 25 12:00:00 2026\nTo: a\n\nbody\n',
    b'Subject: x\n continued\nnot a header\nTo: a\n\nbody\n',
)



def flattened(msg):
    """msg, of any message class, as Mailman stores it."""
    from Mailman import Message
    fp = io.StringIO()
    g = Message.Generator(fp, mangle_from_=False)
    g.policy = Message.mailman_policy
    g.flatten(msg, unixfrom=msg.get_unixfrom() is not None)
    return fp.getvalue().encode('ascii', 'surrogateescape')



class Python3MessageTest(StorageTestCase):
    """A message pickled by dump() is read from its checked state and
    comes back as a message of the same class with the same bytes."""

    def setUp(self):
        from Mailman import Message
        self.Message = Message

    def restored(self, msg):
        raw = Storage.loads_pickle(Storage.dumps(msg))
        self.assertIsInstance(raw, Storage.Instance)
        return Storage.message_from_raw(raw)

    def assertRestored(self, msg):
        want = flattened(msg)
        got = self.restored(msg)
        self.assertEqual(got.as_stored_bytes(), want)
        self.assertEqual(got.as_bytes(), msg.as_bytes())
        return got

    def test_parsed_messages(self):
        for text in (MULTIPART, PROBE) + DEFECTIVE:
            with self.subTest(text=text):
                msg = self.Message.message_from_bytes(text)
                got = self.assertRestored(msg)
                self.assertIs(type(got), self.Message.Message)
                self.assertEqual(got.get_unixfrom(), msg.get_unixfrom())
        self.assertTrue(self.Message.message_from_bytes(DEFECTIVE[0]).defects)

    def test_header_objects(self):
        # As CookHeaders leaves a subject: chunks in two charsets,
        # continued with a tab.
        from email.header import Header
        for text in ('Gr\xfc\xdfe', 'Gr\xfc\xdfe ' * 12, 'x' * 100):
            with self.subTest(text=text):
                msg = self.Message.message_from_bytes(PROBE)
                del msg['subject']
                h = Header('[Rich] ', 'us-ascii', header_name='Subject',
                           continuation_ws='\t')
                h.append(text, 'iso-8859-1')
                msg['Subject'] = h
                msg['X-Utf8'] = Header('Привет',
                                       'utf-8')
                self.assertRestored(msg)

    def test_built_messages(self):
        from email.mime.message import MIMEMessage
        from email.mime.text import MIMEText
        msg = self.Message.Message()
        msg['Subject'] = 'Gr\xfc\xdfe'
        msg['Content-Type'] = 'multipart/mixed; boundary="BBB"'
        msg.attach(MIMEText('h\xe9llo\n', 'plain', 'utf-8'))
        msg.attach(MIMEText('plain\n'))
        msg.attach(MIMEMessage(self.Message.message_from_bytes(MULTIPART)))
        self.assertRestored(msg)

    def test_boundary_is_made_when_flattened(self):
        from email.mime.text import MIMEText
        msg = self.Message.Message()
        msg['Subject'] = 'no boundary yet'
        msg.set_type('multipart/mixed')
        msg.attach(MIMEText('one\n'))
        got = self.restored(msg)
        self.assertEqual(
            RANDOM_BOUNDARY.sub(b'B', got.as_bytes()),
            RANDOM_BOUNDARY.sub(b'B', msg.as_bytes()))
        self.assertIn(b'--B--', RANDOM_BOUNDARY.sub(b'B', got.as_bytes()))

    def test_notifications_keep_class_and_recipients(self):
        Message = self.Message
        msg = Message.UserNotification(
            ['a@example.com', 'b@example.com'], 'u-bounces@example.com',
            'Gr\xfc\xdfe', 'Text \xfc\n', 'de')
        got = self.assertRestored(msg)
        self.assertIs(type(got), Message.UserNotification)
        self.assertEqual(got.recips, ['a@example.com', 'b@example.com'])
        msg.__class__ = Message.OwnerNotification
        msg._sender = 'mailman-bounces@example.com'
        got = self.assertRestored(msg)
        self.assertIs(type(got), Message.OwnerNotification)
        self.assertEqual(got._sender, 'mailman-bounces@example.com')
        self.assertEqual(got.recips, msg.recips)

    def test_messages_of_the_email_package(self):
        # Site code and old tests queue them; they come back as
        # Mailman's messages.
        import email
        from email.mime.multipart import MIMEMultipart
        from email.mime.text import MIMEText
        outer = MIMEMultipart(boundary='BBB')
        outer['Subject'] = 'outer'
        outer.attach(MIMEText('h\xe9llo\n', 'plain', 'iso-8859-1'))
        for msg in (email.message_from_bytes(MULTIPART), outer):
            with self.subTest(type(msg).__name__):
                want = flattened(msg)
                got = self.restored(msg)
                self.assertIs(type(got), self.Message.Message)
                self.assertEqual(got.as_stored_bytes(), want)

    def test_python2_messages_stored_again(self):
        # What was read from a Python 2 pickle and is queued again
        # keeps its bytes.
        count = 0
        for name, srcs in py2msg_manifest():
            with self.subTest(name):
                msg = Storage.message_from_raw(raw_message(srcs[0]))
                want = msg.as_stored_bytes()
                got = self.restored(msg)
                self.assertEqual(got.as_stored_bytes(), want)
                self.assertIs(type(got), type(msg))
                count += 1
        self.assertGreater(count, 50)

    def test_other_policies_are_not_stored(self):
        import email
        import email.policy
        msg = email.message_from_bytes(PROBE, policy=email.policy.default)
        self.assertRaises(TypeError, Storage.dumps, msg)

    def raw(self, **state):
        raw = Storage.loads_pickle(Storage.dumps(
            self.Message.message_from_bytes(MULTIPART)))
        raw.state.update(state)
        return raw

    def test_unknown_attributes_are_dropped(self):
        msg = Storage.message_from_raw(self.raw(site_flag='x'))
        self.assertEqual(
            msg.as_stored_bytes(),
            self.Message.message_from_bytes(MULTIPART).as_stored_bytes())
        self.assertFalse(hasattr(msg, 'site_flag'))

    def test_what_is_not_a_message(self):
        header = Storage.loads_pickle(Storage.dumps(
            __import__('email.header').header.Header('x')))
        part = self.raw()
        for state in (
                {'policy': None},
                {'policy': header},
                {'_headers': None},
                {'_headers': [('Subject',)]},
                {'_headers': [('Subject', 5)]},
                {'_headers': [('Subject', self.raw())]},
                {'_headers': [(b'Subject', Storage.Instance(
                    'email.header', 'Header', {'_chunks': None}))]},
                {'_headers': [(b'Subject', Storage.Instance(
                    'email.header', 'Header', {'_chunks': [('x', None)]}))]},
                {'_headers': [(b'Subject', Storage.Instance(
                    'email.header', 'Header',
                    {'_chunks': [], '_maxlinelen': 'x'}))]},
                {'_payload': 5},
                {'_payload': [5]},
                {'_payload': [part, part]},
                {'_payload': header},
                {'_unixfrom': 5},
                {'_charset': header},
                # email.errors.CharsetError from the email package
                {'_charset': Storage.Instance(
                    'email.charset', 'Charset',
                    {'input_charset': 'caf\xe9'})},
                {'_headers': [('Subject', Storage.Instance(
                    'email.header', 'Header', {'_chunks': [
                        ('x', Storage.Instance(
                            'email.charset', 'Charset',
                            {'input_charset': 'caf\xe9'}))]}))]},
                {'recips': 'a@example.com'},
                {'_sender': 5}):
            with self.subTest(state=state):
                self.assertRaises(Storage.CorruptDataError,
                                  Storage.message_from_raw, self.raw(**state))
        raw = self.raw()
        del raw.state['_headers']
        self.assertRaises(Storage.CorruptDataError,
                          Storage.message_from_raw, raw)

    def test_parts_nested_too_deeply(self):
        raw = inner = self.raw(_payload='x')
        for i in range(250):
            inner.state['_payload'] = [self.raw(_payload='x')]
            inner = inner.state['_payload'][0]
        self.assertRaises(Storage.CorruptDataError,
                          Storage.message_from_raw, raw)


# =====================================================================
# Queue files: queue entries and bounce events

PY2 = os.path.join(env.SRC, 'tests', 'fixtures', 'py2')



def py2file(name):
    with open(os.path.join(PY2, name), 'rb') as fp:
        return fp.read()



def queue_fixtures():
    """[(label, data)] of every file in the queues of the fixtures, the
    text .msg files of 2.0 and 2.1.3 included."""
    out = []
    for dirpath, dirnames, filenames in os.walk(OLDFMT):
        dirnames.sort()
        for fn in sorted(filenames):
            path = os.path.join(dirpath, fn)
            rel = os.path.relpath(path, OLDFMT)
            if rel.startswith('qfiles-'):
                with open(path, 'rb') as fp:
                    out.append(('oldfmt/' + rel, fp.read()))
    for release in python2_snapshots():
        with tarfile.open(os.path.join(UPGRADE, release + '.tar.gz'),
                          'r:gz') as tar:
            for member in tar.getmembers():
                if member.isfile() and member.name.startswith('qfiles/'):
                    out.append((release + '/' + member.name,
                                tar.extractfile(member).read()))
    return out



def queue_fixture(label):
    for name, data in queue_fixtures():
        if name == label:
            return data
    raise KeyError(label)


# The metadata of every queue entry of the fixtures as 2.1.39 finds it
# under Python 2.7 (cPickle.load() of the second pickle of a .pck or
# .bak file, marshal.load() of a .db file), as text.
QUEUE_METADATA = {
    '2.1.14/qfiles/in/1795539662.92458+'
    'aea4df5a7164bec4715a91d489ec64b7bef027f8.pck':
        {'_parsemsg': True, 'listname': 'russian',
         'received_time': 1795539662.92458, 'tolist': 1, 'version': 3},
    '2.1.14/qfiles/shunt/1795539662.860945+'
    '2733da11839ab952c27889c76e5cd8d8e6945665.pck':
        {'_parsemsg': False, 'listname': 'plain',
         'received_time': 1795539662.860945, 'tolist': 1, 'version': 3,
         'whichq': '/usr/src/tmp/t3/w2.1.14/inst-2.1.14/qfiles/in'},
    '2.1.20/qfiles/in/1795539677.187267+'
    'b03027748e969c5f8907dd5f579c77baa42b74af.pck':
        {'_parsemsg': True, 'listname': 'russian',
         'received_time': 1795539677.187267, 'tolist': 1, 'version': 3},
    '2.1.20/qfiles/shunt/1795539677.107585+'
    'cf9162cdbc4edb7a2294c7ab943fa91454304060.pck':
        {'_parsemsg': False, 'listname': 'plain',
         'received_time': 1795539677.107585, 'tolist': 1, 'version': 3,
         'whichq': '/usr/src/tmp/t3/w2.1.20/inst-2.1.20/qfiles/in'},
    '2.1.29/qfiles/in/1795539677.752969+'
    'f14c50f3e9e1d9758aeaad4460a3433fc5294e3f.pck':
        {'_parsemsg': True, 'listname': 'russian',
         'received_time': 1795539677.752969, 'tolist': 1, 'version': 3},
    '2.1.29/qfiles/shunt/1795539677.668343+'
    '16c014cc03a6a5955ac34bbd0f14480f977acb2a.pck':
        {'_parsemsg': False, 'listname': 'plain',
         'received_time': 1795539677.668343, 'tolist': 1, 'version': 3,
         'whichq': '/usr/src/tmp/t3/w2.1.29/inst-2.1.29/qfiles/in'},
    # 2.1.3 kept the metadata in a marshalled .db file next to the
    # message, the received time as its repr().
    '2.1.3/qfiles/in/1795539663.073048+'
    '11d8a33d1c4074b74aa7e21c61f52edea7ecbabf.db':
        {'listname': 'russian', 'received_time': '1795539663.073048',
         'tolist': 1, 'version': 3},
    '2.1.3/qfiles/shunt/1795539663.024691+'
    'da74b9981e929eacc9fac1bc084a1adc71ea04e3.db':
        {'listname': 'plain', 'received_time': '1795539663.024691',
         'tolist': 1, 'version': 3,
         'whichq': '/usr/src/tmp/t3/w2.1.3/inst-2.1.3/qfiles/in'},
    '2.1.33/qfiles/in/1795539677.787861+'
    'eb7f03391307bd027df629c65111ba7e4ff59cb8.pck':
        {'_parsemsg': True, 'listname': 'russian',
         'received_time': 1795539677.787861, 'tolist': 1, 'version': 3},
    '2.1.33/qfiles/shunt/1795539677.7026+'
    'e4c69382c60fd65230f247b807c48160472c89f4.pck':
        {'_parsemsg': False, 'listname': 'plain',
         'received_time': 1795539677.7026, 'tolist': 1, 'version': 3,
         'whichq': '/usr/src/tmp/t3/w2.1.33/inst-2.1.33/qfiles/in'},
    '2.1.39/qfiles/in/1795539677.782488+'
    '5683d050dc9856d39a66019fa0dc167175eea5ac.pck':
        {'_parsemsg': True, 'listname': 'russian',
         'received_time': 1795539677.782488, 'tolist': 1, 'version': 3},
    '2.1.39/qfiles/shunt/1795539677.696217+'
    '118875999bd8ab895c478462a0a3a5986acfa3f1.pck':
        {'_parsemsg': False, 'listname': 'plain',
         'received_time': 1795539677.696217, 'tolist': 1, 'version': 3,
         'whichq': '/usr/src/tmp/t3/w2.1.39/inst-2.1.39/qfiles/in'},
    '2.1.5/qfiles/in/1795539663.572685+'
    'de7b6fa0d60be83822376c4d97b881980b9834b6.pck':
        {'_parsemsg': True, 'listname': 'russian',
         'received_time': 1795539663.572685, 'tolist': 1, 'version': 3},
    '2.1.5/qfiles/shunt/1795539663.523875+'
    '4e90bc82963c44678698653533224cad99ac3b4a.pck':
        {'_parsemsg': False, 'listname': 'plain',
         'received_time': 1795539663.523875, 'tolist': 1, 'version': 3,
         'whichq': '/usr/src/tmp/t3/w2.1.5/inst-2.1.5/qfiles/in'},
    '2.1.9/qfiles/in/1795539663.719502+'
    '14f3cab099974c3f60a36b2c64c78520d843f264.pck':
        {'_parsemsg': True, 'listname': 'russian',
         'received_time': 1795539663.719502, 'tolist': 1, 'version': 3},
    '2.1.9/qfiles/shunt/1795539663.661583+'
    '42aab055a310cb08cece51073c970ed050b810f1.pck':
        {'_parsemsg': False, 'listname': 'plain',
         'received_time': 1795539663.661583, 'tolist': 1, 'version': 3,
         'whichq': '/usr/src/tmp/t3/w2.1.9/inst-2.1.9/qfiles/in'},
    'oldfmt/qfiles-2.0/48150b250e678ea7fffb9a53287d8aed95541744.db':
        {'filebase': '48150b250e678ea7fffb9a53287d8aed95541744',
         'listname': 'oldlist', 'tolist': 1, 'version': 2},
    'oldfmt/qfiles-2.0/5b455ed1e5201291dd25d0ac92f5a6eeb040945e.db':
        {'approved': 1,
         'filebase': '5b455ed1e5201291dd25d0ac92f5a6eeb040945e',
         'listname': 'oldlist',
         'rejection-notice':
             'Non-members are not allowed to post messages to this list.',
         'tolist': 1, 'version': 2},
    'oldfmt/qfiles-2.0/7870203e400325db87a5d83f4c04f578d9e59351.db':
        {'deliver_until': 1012471200.0,
         'filebase': '7870203e400325db87a5d83f4c04f578d9e59351',
         'last_recip_count': 1, 'listname': 'oldlist',
         'original_sender': 'alice@example.com',
         'pipeline': ['SMTPDirect', 'AfterDelivery', 'Acknowledge'],
         'recips': ['bob@example.com'], 'tolist': 1, 'version': 2},
    'oldfmt/qfiles-2.1/out/1075000000.25+'
    'd94c8027d9c2606f2383b6e15b5abf37aaca0b8d.db':
        {'listname': 'oldlist', 'original_sender': 'alice@example.com',
         'origsubj': 'Queued by Mailman 2.1.4',
         'received_time': '1075000000.25',
         'recips': ['alice@example.com', 'bob@example.com'], 'tolist': 1,
         'version': 3},
    'oldfmt/qfiles-2.1/out/1170000000.5+'
    '079fa55b870cad637d01d1580d4837ffc29c9bab.bak':
        {'_parsemsg': True, 'listname': 'oldlist',
         'received_time': 1170000000.5, 'tolist': 1, 'version': 3},
    'oldfmt/qfiles-2.1/virgin/1075000100.25+'
    '362865f04b8b6f833a3e0252d32548571a87bb25.db':
        {'listname': 'oldlist', 'nodecorate': 1,
         'received_time': '1075000100.25', 'recips': ['bob@example.com'],
         'reduced_list_headers': 1, 'version': 3},
}



def queue_message_reference(label):
    """The text of the message of a queue entry of the fixtures as
    Python 2's Mailman writes it, from py2msg/MANIFEST.txt."""
    for name, srcs in py2msg_manifest():
        if label in srcs:
            return py2msg(name + '.txt')
    raise KeyError(label)



class QueueFixturesTest(StorageTestCase):
    """Every queue file of the fixtures reads as the message and the
    metadata that 2.1.39 finds in it."""

    def test_entries(self):
        entries = 0
        for label, data in queue_fixtures():
            if not label.endswith(('.pck', '.bak')):
                continue
            with self.subTest(label):
                fp = io.BytesIO(data)
                metalabel = label[:-4] + '.db'
                if metalabel in QUEUE_METADATA:
                    # Up to 2.1.4 the .pck file holds the message only:
                    # 2.1.39 fails on it, and bin/update converts it.
                    self.assertRaises(Storage.CorruptDataError,
                                      Storage.load_queue_entry, fp)
                    msg = Storage.message_from_raw(
                        Storage.load_pickle(io.BytesIO(data)))
                    meta = Storage.queue_metadata_from_raw(
                        Storage.load_marshal(io.BytesIO(
                            queue_fixture(metalabel))))
                    metadata = QUEUE_METADATA[metalabel]
                else:
                    msg, meta = Storage.load_queue_entry(fp)
                    metadata = QUEUE_METADATA[label]
                    entries += 1
                self.assertEqual(msg.as_stored_bytes(),
                                 queue_message_reference(label))
                self.assertTypedEqual(meta, metadata)
        self.assertEqual(entries, 15)

    def test_text_files(self):
        # The .msg files of 2.0 and 2.1.3 hold the text of the message,
        # which reads back as Python 2.7's Mailman writes it: as it is,
        # but for the continuation lines of the headers, which start
        # with a space.
        found = 0
        for label, data in queue_fixtures():
            if label.endswith('.msg'):
                with self.subTest(label):
                    from Mailman import Message
                    msg = Message.message_from_bytes(data)
                    headers, sep, body = data.partition(b'\n\n')
                    self.assertEqual(msg.as_stored_bytes(),
                                     headers.replace(b'\n\t', b'\n ') +
                                     sep + body)
                    meta = Storage.queue_metadata_from_raw(
                        Storage.loads_marshal(
                            queue_fixture(label[:-4] + '.db')))
                    self.assertTypedEqual(
                        meta, QUEUE_METADATA[label[:-4] + '.db'])
                    found += 1
        self.assertEqual(found, 4)

    def test_every_entry_has_its_metadata(self):
        labels = {label for label, data in queue_fixtures()
                  if label.endswith(('.pck', '.bak', '.db'))}
        self.assertEqual(labels - set(QUEUE_METADATA),
                         {label for label in labels
                          if label[:-4] + '.db' in QUEUE_METADATA
                          and label.endswith('.pck')})



class QueueMetadataTest(StorageTestCase):
    """Metadata are read as native values: the byte strings of Python 2
    as ASCII text with surrogate escapes, str as it is."""

    NATIVE = {
        'listname': 'u', 'received_time': 1234.5, 'version': 3,
        'tolist': 1, 'approved': True, 'isdigest': False,
        'deliver_until': None,
        'recips': ['a@example.com', 'b\udce9@example.com'],
        'undelivered': [['a@example.com'], ['b@example.com']],
        'add-dup-header': {'a@example.com': True},
        'rejection_notice': 'Gr\udcfc\udcdfe',
        'realname': 'Grüße',
        'pipeline': ('CookHeaders', 'ToOutgoing'),
        'big': 2 ** 70,
    }

    def test_python2_values_become_native(self):
        raw = {
            b'listname': b'u', b'received_time': 1234.5, b'version': 3,
            b'tolist': 1, b'approved': True, b'isdigest': False,
            b'deliver_until': None,
            b'recips': [b'a@example.com', b'b\xe9@example.com'],
            b'undelivered': [[b'a@example.com'], [b'b@example.com']],
            b'add-dup-header': {b'a@example.com': True},
            b'rejection_notice': b'Gr\xfc\xdfe',
            # A unicode of Python 2.
            b'realname': 'Grüße',
            b'pipeline': (b'CookHeaders', b'ToOutgoing'),
            b'big': 2 ** 70,
        }
        self.assertTypedEqual(Storage.queue_metadata_from_raw(raw),
                              self.NATIVE)

    def test_native_values_are_left_alone(self):
        raw = Storage.loads_pickle(Storage.dumps(self.NATIVE))
        data = Storage.queue_metadata_from_raw(raw)
        self.assertTypedEqual(data, self.NATIVE)
        # Converting again changes nothing.
        self.assertTypedEqual(Storage.queue_metadata_from_raw(data),
                              self.NATIVE)

    def test_python2_headers_are_read_as_their_text(self):
        # Python 2 pickled the Header objects CookHeaders put into the
        # metadata; they read as the text str() gave of them in Python
        # 2, which is what the readers of those keys got from 2.1.39
        # for an ASCII subject.
        chunks = [(b'[Rich] ', charset_instance(b'us-ascii',
                                                header_encoding=None,
                                                body_encoding=None)),
                  (b'Gr\xfc\xdfe', charset_instance())]
        raw = {b'origsubj': header_instance(chunks),
               b'add_header': {b'Cc': header_instance(
                   [(b'x@example.com', charset_instance(
                       b'us-ascii', header_encoding=None,
                       body_encoding=None))])},
               b'listname': 'u'}
        self.assertTypedEqual(Storage.queue_metadata_from_raw(raw), {
            'origsubj': '[Rich] =?iso-8859-1?q?Gr=FC=DFe?=',
            'add_header': {'Cc': 'x@example.com'},
            'listname': 'u'})

    def test_python3_headers_stay_headers(self):
        from email.header import Header
        subject = Header('[Rich] ', 'us-ascii', header_name='Subject',
                         continuation_ws='\t')
        subject.append('Gr\xfc\xdfe ' * 12, 'iso-8859-1')
        frm = Header('Ann via u', 'utf-8')
        data = {'origsubj': subject, 'stripped_subject': subject,
                'add_header': {'From': frm, 'Reply-To': 'u@example.com'}}
        back = Storage.queue_metadata_from_raw(
            Storage.loads_pickle(Storage.dumps(data)))
        for got, want in ((back['origsubj'], subject),
                          (back['add_header']['From'], frm)):
            self.assertIs(type(got), Header)
            self.assertEqual(got.encode(), want.encode())
            self.assertEqual(str(got), str(want))
            self.assertEqual(got, want)
        self.assertIs(back['origsubj'], back['stripped_subject'])
        self.assertEqual(back['add_header']['Reply-To'], 'u@example.com')

    def test_shared_values_stay_shared(self):
        shared = [b'a@example.com']
        back = Storage.queue_metadata_from_raw({b'k': [shared] * 3})
        self.assertIs(back['k'][0], back['k'][1])
        # Deeply shared data costs no more than its size.
        deep = []
        for i in range(60):
            deep = [deep, deep]
        back = Storage.queue_metadata_from_raw({b'k': deep})
        self.assertEqual(len(back['k']), 2)
        # A string a pickle refers to many times is converted once.
        big = b'B' * 10000
        data = Storage.queue_metadata_from_raw({b'x': [big] * 100, b'y': big})
        values = data['x'] + [data['y']]
        self.assertEqual(values[0], 'B' * 10000)
        self.assertTrue(all(v is values[0] for v in values),
                        'the string is copied')

    def test_what_is_not_metadata(self):
        for raw in ([], b'x', None,
                    {b'k': Storage.Instance('email.message', 'Message',
                                            {})},
                    {b'k': bounce_instance()},
                    {b'k': Storage.Instance('email.header', 'Header', {})},
                    {b'k': Storage.Instance('email.header', 'Header',
                                            {'_headerlen': 0})}):
            with self.subTest(raw=raw):
                self.assertRaises(Storage.CorruptDataError,
                                  Storage.queue_metadata_from_raw, raw)
        deep = []
        for i in range(500):
            deep = [deep]
        self.assertRaises(Storage.CorruptDataError,
                          Storage.queue_metadata_from_raw, {b'k': deep})



class QueueEntryTest(StorageTestCase):
    """A queue entry: the message, as its text or as an object, then the
    metadata."""

    TEXT = (b'From probe@example.org  Wed Nov 25 12:00:00 2026\n'
            b'From: a@example.com\nSubject: Gr\xfc\xdfe\n\n'
            b'From the body\n8-bit \xe9\n')
    DATA = {'listname': 'u', 'tolist': 1, 'version': 4,
            'recips': ['b\udce9@example.com'], 'realname': 'Grüße'}

    def message(self, text=TEXT):
        from Mailman import Message
        return Message.message_from_bytes(text)

    def test_python2_entry_keeps_the_message_bytes(self):
        # The message object and metadata that cPickle of Python 2.7
        # wrote at protocol 1, as 2.1.39 does.
        msg, data = Storage.load_queue_entry(
            io.BytesIO(py2file('qfile.pck')))
        self.assertEqual(msg.as_stored_bytes(), py2file('qfile.eml'))
        self.assertTypedEqual(data, {
            'listname': 'test', 'tolist': 1, 'version': 3,
            'received_time': 1764072000.5, '_parsemsg': False,
            'rejection_notice': 'Gr\udcfc\udcdfe', 'realname': 'Grüße'})
        self.assertNotIn(bytes, {type(k) for k in data})

    def test_entry_with_the_text(self):
        fp = io.BytesIO(Storage.dumps(self.TEXT) + Storage.dumps(self.DATA))
        msg, data = Storage.load_queue_entry(fp)
        self.assertEqual(msg.as_stored_bytes(), self.TEXT)
        self.assertTypedEqual(data, self.DATA)
        self.assertEqual(fp.tell(), len(fp.getvalue()))

    def test_entry_with_the_message_object(self):
        from Mailman import Message
        msg = self.message()
        msg.__class__ = Message.UserNotification
        msg.recips = ['a@example.com']
        fp = io.BytesIO(Storage.dumps(msg) + Storage.dumps(self.DATA))
        got, data = Storage.load_queue_entry(fp)
        self.assertIs(type(got), Message.UserNotification)
        self.assertEqual(got.recips, ['a@example.com'])
        self.assertEqual(got.as_stored_bytes(), self.TEXT)
        self.assertTypedEqual(data, self.DATA)

    def test_text_as_str(self):
        # pickle.dumps(str(msg)) of Python 3 stores text, in which the
        # bytes that are not UTF-8 are surrogate escapes.
        raw = b'Subject: caf\xc3\xa9 \xff\n\nGr\xc3\xbc\xc3\x9fe \xe9\n'
        for protocol in (0, 4):
            with self.subTest(protocol=protocol):
                fp = io.BytesIO(
                    pickle.dumps(raw.decode('utf-8', 'surrogateescape'),
                                 protocol) + Storage.dumps(self.DATA))
                msg, data = Storage.load_queue_entry(fp)
                self.assertEqual(msg.as_stored_bytes(), raw)

    def test_python2_entry_with_long_headers(self):
        # Headers that Python 2 folded whenever it wrote the message
        # are folded as it folded them, not again from the folded text.
        metadata = b"(dp0\nS'listname'\np1\nS'test'\np2\nsS'version'\nI3\ns."
        for source in ('gen-long-headers.p0.pck', 'gen-long-headers.p1.pck'):
            msg, data = Storage.load_queue_entry(
                io.BytesIO(py2msg(source) + metadata))
            self.assertTypedEqual(data, {'listname': 'test', 'version': 3})
            self.assertEqual(msg.as_bytes(), py2msg('gen-long-headers.txt'))

    def test_unreadable_entries(self):
        good = Storage.dumps(self.TEXT)
        meta = Storage.dumps(self.DATA)
        for data in (b'', good, good + b'garbage', b'garbage' + meta,
                     good + Storage.dumps([b'not a dict']),
                     Storage.dumps(5) + meta,
                     Storage.dumps('lone surrogate \ud800') + meta,
                     Storage.dumps(self.DATA) + meta,
                     good[:-5] + meta):
            with self.subTest(data=data):
                self.assertRaises(Storage.CorruptDataError,
                                  Storage.load_queue_entry, io.BytesIO(data))



class BounceEventTest(StorageTestCase):
    """The events of a bounce runner: a stream of pickled (listname,
    address, day, message)."""

    TEXT = b'From: a@example.com\nSubject: x\n\nbody \xe9\n'

    def message(self):
        from Mailman import Message
        return Message.message_from_bytes(self.TEXT)

    def test_python2_and_new_events_in_one_file(self):
        fp = io.BytesIO()
        fp.write(py2file('bounce-events.pck'))
        Storage.dump(('u', 'b\udce9@example.com', (2026, 11, 26),
                      self.message()), fp)
        fp.seek(0)
        events = list(Storage.load_bounce_events(fp))
        self.assertTypedEqual(
            [e[:3] for e in events],
            [('test', 'a@example.com', (2026, 11, 25)),
             ('u', 'b\udce9@example.com', (2026, 11, 26))])
        self.assertEqual(events[0][3].as_stored_bytes(),
                         py2file('qfile.eml'))
        self.assertEqual(events[1][3].as_stored_bytes(), self.TEXT)

    def test_python2_strings(self):
        raw = (b'u', b'b\xe9@example.com', (2026, 11, 25),
               message_instance())
        [(listname, addr, day, msg)] = Storage.load_bounce_events(
            io.BytesIO(dumps_raw(raw)))
        self.assertTypedEqual((listname, addr, day),
                              ('u', 'b\udce9@example.com', (2026, 11, 25)))
        self.assertEqual(msg['subject'], 'test')

    def test_events_before_an_unreadable_one_are_read(self):
        good = Storage.dumps(('u', 'a@example.com', (2026, 11, 25),
                              self.TEXT))
        events = Storage.load_bounce_events(
            io.BytesIO(good + b"S'broken\n" + good))
        self.assertEqual(next(events)[:2], ('u', 'a@example.com'))
        self.assertRaises(Storage.CorruptDataError, next, events)

    def test_what_is_not_an_event(self):
        msg = self.TEXT
        for raw in (None, ('u', 'a', (2026, 11, 25)),
                    ['u', 'a', (2026, 11, 25), msg],
                    ('u', 'a', (2026, 11), msg),
                    ('u', 'a', (2026, 11, '25'), msg),
                    ('u', 5, (2026, 11, 25), msg),
                    ('u', 'a', (2026, 11, 25), 5)):
            with self.subTest(raw=raw):
                events = Storage.load_bounce_events(
                    io.BytesIO(Storage.dumps(raw)))
                self.assertRaises(Storage.CorruptDataError, list, events)


# Runs under Python 2.7 with its email package: pickles queue entries
# with Header objects in the metadata, as 2.1.39 does, and says what
# str() gives of each Header.
PY2_HEADER_QUEUE_HELPER = r'''
import cPickle, json, os, sys
from email.header import Header

out = {}
cases = {
    'ascii': Header('[u] Hello', header_name='Subject'),
    'latin1': Header('[Rich] Gr\xfc\xdfe', 'iso-8859-1',
                     header_name='Subject'),
    'two': Header('[Rich] ', 'us-ascii', header_name='Subject'),
    'long': Header('\xe9' * 60 + ' ' + 'x' * 70, 'iso-8859-1',
                   header_name='Subject', continuation_ws='\t'),
}
cases['two'].append('Gr\xfc\xdfe', 'iso-8859-1')
for name, h in sorted(cases.items()):
    data = {'listname': 'u', 'origsubj': h, 'stripped_subject': h,
            'add_header': {'From': h}, '_parsemsg': True}
    for protocol in (0, 1):
        path = os.path.join(sys.argv[1], '%s-%d.pck' % (name, protocol))
        fp = open(path, 'wb')
        cPickle.dump('From: a@example.com\n\nbody\n', fp, protocol)
        cPickle.dump(data, fp, protocol)
        fp.close()
    out[name] = str(h).decode('latin-1')
json.dump(out, sys.stdout)
'''



@unittest.skipUnless(os.path.exists(PYTHON2), 'no %s' % PYTHON2)
class QueueHeaderPython2Test(StorageTestCase):
    """The Header objects that 2.1.39 pickles into the metadata read as
    the text str() gives of them in Python 2."""

    def test_headers_read_as_python2_text(self):
        tmp = tempfile.mkdtemp()
        try:
            helper = os.path.join(tmp, 'helper.py')
            with open(helper, 'w') as fp:
                fp.write(PY2_HEADER_QUEUE_HELPER)
            environ = dict(os.environ)
            environ.pop('PYTHONPATH', None)
            proc = subprocess.run([PYTHON2, '-E', '-s', helper, tmp],
                                  stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE, env=environ,
                                  cwd=tmp, timeout=600)
            self.assertEqual(proc.returncode, 0, proc.stderr.decode())
            expected = json.loads(proc.stdout.decode())
            self.assertEqual(len(expected), 4)
            for name, text in sorted(expected.items()):
                text = text.encode('latin-1').decode('ascii',
                                                     'surrogateescape')
                for protocol in (0, 1):
                    with self.subTest(name, protocol=protocol):
                        path = os.path.join(tmp, '%s-%d.pck'
                                            % (name, protocol))
                        with open(path, 'rb') as fp:
                            msg, data = Storage.load_queue_entry(fp)
                        self.assertEqual(data, {
                            'listname': 'u', 'origsubj': text,
                            'stripped_subject': text,
                            'add_header': {'From': text},
                            '_parsemsg': True})
        finally:
            shutil.rmtree(tmp)


# =====================================================================
# Administrative requests and held messages: load_requests() and
# load_held_message()



def request_fixtures():
    """[(label, marshalled, data)] for every requests database of the
    fixtures: request.pck, request.db (2.0 to 2.1.4) and the old formats
    of tests/fixtures/oldfmt."""
    out = []
    for label, kind, data in fixture_files():
        base = label.rsplit('/', 1)[-1]
        if base.startswith('request') and base.endswith(('.pck', '.db')):
            out.append((label, kind == 'marshal', data))
    return out



def load_requests(data, language='en', marshalled=False, **kws):
    return Storage.load_requests(io.BytesIO(data), language, marshalled,
                                 **kws)


REQ_PIPELINE = ['Hold', 'MimeDel', 'Scrubber', 'Emergency', 'Tagger',
                'CalcRecips', 'AvoidDuplicates', 'Cleanse', 'CleanseDKIM',
                'CookHeaders', 'ToDigest', 'ToArchive', 'ToUsenet',
                'AfterDelivery', 'Acknowledge', 'ToOutgoing']
OLD_SUB_4 = (2, (1012345678.25, 'dave@example.com', 'davepw', 0))
OLD_SUB_5 = (2, (1012345679.5, 'erin@example.com', 'erinpw', 1, 'de'))
REQ_SUB_6 = (2, (1012345680.75, 'frank@example.com', 'Frank Old',
                 'frankpw', 0, 'fr'))
OLD_HELD_5 = (1, (1012345681.0, 'gina@example.com', 'Old style hold',
                  'Post by non-member to a members-only list',
                  'heldmsg-oldlist-6.txt'))
REQ_HELD_6 = (1, (1012345682.125, 'hank@example.com', 'Too big',
                  "Message body is too big: 50000 bytes but there's a limit"
                  " of 40 KB", 'heldmsg-oldlist-7.txt',
                  {'listname': 'oldlist', 'tolist': 1}))
RU_REASON = 'Сообщение слишком велико'
RU_NOTICE = 'Сообщения от не-подписчиков не принимаются.'
NON_MEMBER_NOTICE = ('Non-members are not allowed to post messages to this '
                     'list.')



def snapshot_requests(label, db):
    """The values that the requests database of label (a list of an
    installation snapshot) holds, the times taken from db."""
    release, _, path = label.partition('/')
    listname = path.split('/')[1]
    version = tuple(map(int, release.split('.')))
    expected = {'version': (0, 1)}
    if listname == 'priv':
        expected[1] = (2, (db[1][1][0], 'uma@example.com', 'Uma Waiting',
                           'uma-pw', 0, 'en'))
        expected[2] = (3, 'tina@example.com')
        return expected
    pipeline = list(REQ_PIPELINE)
    if version < (2, 1, 9):
        pipeline.remove('Scrubber')
        pipeline.remove('CleanseDKIM')
    if version >= (2, 1, 20):
        pipeline.insert(pipeline.index('ToOutgoing'), 'WrapMessage')
    if listname == 'rich':
        held = [(1, 'stranger@example.net', 'Frage zur Liste'),
                (2, 'outsider@example.org', 'Datei anbei')]
    else:
        held = [(1, 'chuzhoi@example.net',
                 '=?koi8-r?b?7c/Wzs8g18/Q0s/TPw==?=')]
    for id, sender, subject in held:
        msgdata = {
            'lang': 'de' if listname == 'rich' else 'ru',
            'listname': listname,
            'pipeline': pipeline,
            'received_time': db[id][1][5]['received_time'],
            'rejection_notice': NON_MEMBER_NOTICE,
            'tolist': 1, 'version': 3}
        if version >= (2, 1, 5):
            msgdata['_parsemsg'] = True
        if version >= (2, 1, 20):
            msgdata['from_is_list'] = 0
        expected[id] = (1, (db[id][1][0], sender, subject,
                            'Post by non-member to a members-only list',
                            'heldmsg-%s-%d.pck' % (listname, id), msgdata))
    return expected



class RequestsLoadTest(StorageTestCase):
    """load_requests() gives native values for every requests database
    of the fixtures, and for what dump() wrote."""

    def load(self, label, language='en'):
        for name, marshalled, data in request_fixtures():
            if name == label:
                return load_requests(data, language, marshalled)
        raise KeyError(label)

    def test_every_fixture(self):
        fixtures = request_fixtures()
        # oldfmt: request.db, request-buggy.pck, request-new.pck; three
        # lists in each of eight snapshots.
        self.assertEqual(len(fixtures), 3 + 8 * 3)
        for label, marshalled, data in fixtures:
            with self.subTest(label):
                db = load_requests(data, 'en', marshalled)
                self.assertEqual(list(bytes_in(db)), [])
                if not label.startswith('oldfmt/'):
                    self.assertTypedEqual(db, snapshot_requests(label, db))
                # Written natively, it loads as the same values, whatever
                # the language.
                new = Storage.dumps(db)
                self.assertEqual(new[:2], b'\x80\x04')
                self.assertTypedEqual(load_requests(new, 'ja'), db)

    def test_new_format(self):
        self.assertTypedEqual(self.load('oldfmt/request-new.pck'), {
            5: REQ_SUB_6, 7: REQ_HELD_6, 8: (3, 'ivan@example.com'),
            'version': (0, 1)})

    def test_marshalled_layouts_of_mailman_2_0(self):
        # Subscriptions of 4, 5 and 6 items, held messages of 5 and 6,
        # no version entry: ListAdmin._UpdateRecords() converts them.
        db = self.load('oldfmt/request.db', 'en')
        self.assertTypedEqual(db, {3: OLD_SUB_4, 4: OLD_SUB_5, 5: REQ_SUB_6,
                                   6: OLD_HELD_5, 7: REQ_HELD_6})

    def test_buggy_bare_tuples_of_2_1_5_to_2_1_11(self):
        # Kept as they are, for ListAdmin._UpdateRecords().
        db = self.load('oldfmt/request-buggy.pck')
        self.assertTypedEqual(db, {
            3: (1012345678.25, 'dave@example.com', '', 'davepw', 0, 'en'),
            4: (1012345679.5, 'erin@example.com', '', 'erinpw', 1, 'de'),
            5: REQ_SUB_6,
            6: OLD_HELD_5[1] + ({},),
            7: REQ_HELD_6,
            'version': (0, 1)})

    def test_marshalled_unicode_fullname_of_2_1_3(self):
        db = self.load('2.1.3/lists/priv/request.db')
        self.assertTypedEqual(db[1][1][2], 'Uma Waiting')

    def test_charset_as_of_the_data_version(self):
        # Russian text was KOI8-R and Romanian text ISO-8859-2 before
        # data_version 108; the update of a list recodes its
        # configuration, not its requests.
        subject = 'Привет'
        for language, charset in (('ru', 'koi8-r'), ('ro', 'iso-8859-2')):
            text = RU_REASON if language == 'ru' else 'Aşteptare în ţară'
            old = text.encode(charset)
            raw = {1: (1, (1.5, b'a@example.ru', subject.encode('koi8-r'),
                           old, b'heldmsg-ru-1.txt',
                           {b'rejection_notice': old,
                            b'lang': language.encode('ascii')})),
                   2: (2, (2.5, b'b@example.ru', old, b'pw', 0, b'ru'))}
            data = dumps_raw(raw)
            escaped = old.decode('utf-8', 'surrogateescape')
            for version, want in ((98, text), (107, text), (108, escaped),
                                  (None, escaped), ('98', escaped)):
                with self.subTest(language=language, version=version):
                    db = load_requests(data, language, data_version=version)
                    held = db[1][1]
                    self.assertEqual(held[3], want)
                    self.assertEqual(held[5]['rejection_notice'], want)
                    self.assertEqual(db[2][1][2], want)
                    if language == 'ru':
                        self.assertEqual(
                            held[2], subject if want == text else
                            subject.encode('koi8-r').decode(
                                'utf-8', 'surrogateescape'))
                    # ASCII places stay ASCII, and what was written
                    # natively is not decoded again.
                    self.assertEqual(held[1], 'a@example.ru')
                    self.assertTypedEqual(
                        load_requests(Storage.dumps(db), language,
                                      data_version=98), db)
        # No other language had another charset.
        latin1 = 'K\xe4the'.encode('iso-8859-1')
        db = load_requests(dumps_raw({1: (2, (2.5, b'b@example.de', latin1,
                                              b'pw', 0, b'de'))}),
                           'de', data_version=98)
        self.assertEqual(db[1][1][2], 'K\xe4the')

    def test_strings_by_their_place(self):
        raw = {b'version': (0, 1),
               1: (1, (1.5, b'iv\xe1n@example.ru', b'\xf0\xd2\xc9 ?',
                       RU_REASON.encode('utf-8'), b'heldmsg-ru-1.txt',
                       {b'rejection_notice': RU_NOTICE.encode('utf-8'),
                        b'topichits': [RU_SMIRNOV.encode('utf-8')],
                        b'lang': b'ru', b'listname': b'ru',
                        b'original_sender': b'iv\xe1n@example.ru',
                        b'pipeline': [b'Hold'], b'note': 'unicod\xe9',
                        b'_parsemsg': True, b'received_time': 1.25,
                        b'tolist': 1})),
               2: (2, (2.5, b'a@example.ru', RU_SMIRNOV, b'p\xe4ss', 0,
                       b'ru')),
               3: (2, (3.5, b'b@example.ru', RU_SMIRNOV.encode('utf-8'),
                       b'pw', 1, b'ru')),
               4: (3, b'c\xff@example.ru'),
               # A bare tuple of 2.1.5 to 2.1.11: a held message.
               5: (4.5, b'd@example.ru', RU_SMIRNOV.encode('utf-8'),
                   RU_REASON.encode('utf-8'), b'heldmsg-ru-5.txt', {})}
        db = load_requests(dumps_raw(raw), 'ru')
        self.assertEqual(list(bytes_in(db)), [])
        held = db[1][1]
        # Addresses, file names, passwords, language codes and the
        # other metadata: ASCII, other bytes as surrogate escapes.
        self.assertEqual(held[1], 'iv\udce1n@example.ru')
        self.assertEqual(held[4], 'heldmsg-ru-1.txt')
        self.assertEqual(held[5]['original_sender'],
                         'iv\udce1n@example.ru')
        self.assertEqual(held[5]['pipeline'], ['Hold'])
        self.assertEqual(db[2][1][3], 'p\udce4ss')
        self.assertEqual(db[2][1][5], 'ru')
        self.assertEqual(db[4], (3, 'c\udcff@example.ru'))
        # The subject is text in the list's charset; raw header bytes
        # that do not decode in it (KOI8-R on a UTF-8 list) stay
        # surrogate escapes.
        self.assertEqual(held[2], '\udcf0\udcd2\udcc9 ?')
        self.assertEqual(db[5][2], RU_SMIRNOV)
        # The reason, the rejection notice and the topic names: text
        # in the list's charset.
        self.assertEqual(held[3], RU_REASON)
        self.assertEqual(db[5][3], RU_REASON)
        self.assertEqual(held[5]['rejection_notice'], RU_NOTICE)
        self.assertEqual(held[5]['topichits'], [RU_SMIRNOV])
        # unicode is the text it holds.
        self.assertEqual(held[5]['note'], 'unicod\xe9')
        # The full name: unicode, or before 2.1.3 a byte string in the
        # list's charset.
        self.assertEqual(db[2][1][2], RU_SMIRNOV)
        self.assertEqual(db[3][1][2], RU_SMIRNOV)
        # Numbers stay what they are.
        self.assertTypedEqual(held[0], 1.5)
        self.assertTypedEqual(db[3][1][4], 1)
        self.assertTypedEqual(held[5]['received_time'], 1.25)
        self.assertTypedEqual(held[5]['_parsemsg'], True)
        self.assertTypedEqual(db['version'], (0, 1))
        # ASCII also where the list's charset has the bytes.
        db = load_requests(dumps_raw(raw), 'de')
        self.assertEqual(db[1][1][1], 'iv\udce1n@example.ru')
        self.assertEqual(db[1][1][4], 'heldmsg-ru-1.txt')
        self.assertEqual(db[1][1][5]['original_sender'],
                         'iv\udce1n@example.ru')
        self.assertEqual(db[2][1][3], 'p\udce4ss')
        self.assertEqual(db[4], (3, 'c\udcff@example.ru'))

    def test_held_message_without_metadata(self):
        # The five items of Mailman 2.0.
        raw = {1: (1, (1.5, b'a@example.com', b'Gr\xfc\xdfe', b'Gr\xfc\xdfe',
                       b'heldmsg-de-1.txt'))}
        for language, subject in (('de', 'Gr\xfc\xdfe'),
                                  ('en', 'Gr\udcfc\udcdfe')):
            with self.subTest(language):
                db = load_requests(dumps_raw(raw), language)
                self.assertTypedEqual(db, {1: (1, (
                    1.5, 'a@example.com', subject, 'Gr\xfc\xdfe',
                    'heldmsg-de-1.txt'))})

    def test_reason_and_notice_in_the_language_of_the_sender(self):
        # 2.1.39 translated both into the language the runner had set
        # from the sender, which the metadata name; the topic names are
        # the list's.
        ja = '\u30e1\u30c3\u30bb\u30fc\u30b8'
        def held(reason, notice, lang):
            msgdata = {b'rejection_notice': notice,
                       b'topichits': [b'Gr\xfc\xdfe']}
            if lang is not None:
                msgdata[b'lang'] = lang
            return dumps_raw({1: (1, (1.5, b'a@example.com', b'S', reason,
                                      b'heldmsg-de-1.txt', msgdata))})
        def texts(data, language='de', **kws):
            info = load_requests(data, language, **kws)[1][1]
            return info[3], info[5]['rejection_notice'], info[5]['topichits']
        eucjp = ja.encode('euc-jp')
        as_latin1 = eucjp.decode('iso-8859-1')
        self.assertEqual(texts(held(eucjp, eucjp, b'ja')),
                         (ja, ja, ['Gr\xfc\xdfe']))
        self.assertEqual(texts(held(eucjp, eucjp, 'ja')),
                         (ja, ja, ['Gr\xfc\xdfe']))
        # Without a language that Mailman knows: the list's.
        for lang in (None, b'xx', 7, [b'ja']):
            with self.subTest(lang=lang):
                self.assertEqual(texts(held(eucjp, eucjp, lang)),
                                 (as_latin1, as_latin1, ['Gr\xfc\xdfe']))
        # What does not decode in the sender's charset is escaped.
        self.assertEqual(texts(held(b'Gr\xfc\xdfe', b'ok', b'ja'))[:2],
                         ('Gr\udcfc\udcdfe', 'ok'))
        # A Russian sender on a list older than data_version 108.
        koi8 = RU_REASON.encode('koi8-r')
        self.assertEqual(texts(held(koi8, koi8, b'ru'), data_version=98)[:2],
                         (RU_REASON, RU_REASON))
        self.assertEqual(texts(held(koi8, koi8, b'ru'))[:2],
                         (koi8.decode('utf-8', 'surrogateescape'),) * 2)
        # Native values are not decoded again.
        data = Storage.dumps(load_requests(held(eucjp, eucjp, b'ja'), 'de'))
        self.assertEqual(texts(data, 'ru'), (ja, ja, ['Gr\xfc\xdfe']))

    def test_text_is_never_tried_as_utf_8_first(self):
        # UTF-8 bytes in a list of another charset are text in that
        # charset, as 2.1.39 showed them.
        raw = {1: (1, (1.5, b'a@example.com', b'S',
                       'Gr\xfc\xdfe'.encode('utf-8'), b'heldmsg-de-1.txt',
                       {b'rejection_notice': 'Gr\xfc\xdfe'.encode('utf-8')})),
               2: (2, (2.5, b'a@example.com', 'J\xf6rg'.encode('utf-8'),
                       b'pw', 0, b'de'))}
        db = load_requests(dumps_raw(raw), 'de')
        self.assertEqual(db[1][1][3], 'Gr\xc3\xbc\xc3\x9fe')
        self.assertEqual(db[1][1][5]['rejection_notice'],
                         'Gr\xc3\xbc\xc3\x9fe')
        self.assertEqual(db[2][1][2], 'J\xc3\xb6rg')
        # What does not decode in the charset: surrogate escapes.
        raw = {1: (1, (1.5, b'a@example.com', b'S', b'Gr\xfc\xdfe',
                       b'heldmsg-ru-1.txt',
                       {b'rejection_notice': b'Gr\xfc\xdfe'})),
               2: (2, (2.5, b'a@example.com', b'J\xf6rg', b'pw', 0, b'ru'))}
        db = load_requests(dumps_raw(raw), 'ru')
        self.assertEqual(db[1][1][3], 'Gr\udcfc\udcdfe')
        self.assertEqual(db[1][1][5]['rejection_notice'], 'Gr\udcfc\udcdfe')
        self.assertEqual(db[2][1][2], 'J\udcf6rg')

    def test_text_of_an_english_list_in_latin_1(self):
        # As the list configuration: the browsers of English lists send
        # 8-bit text in ISO-8859-1.
        raw = {1: (1, (1.5, b'a@example.com', b'S', b'Gr\xfc\xdfe',
                       b'heldmsg-en-1.txt', {}))}
        db = load_requests(dumps_raw(raw), 'en')
        self.assertEqual(db[1][1][3], 'Gr\xfc\xdfe')

    def test_8bit_subject_held_by_python2(self):
        # tests/fixtures/py2/request-held.pck: the Subject as Python 2
        # took it from the message, raw ISO-8859-1 bytes.  They are text
        # where that is the charset of the language (US-ASCII, not
        # ISO-8859-1, for English) and surrogate escapes elsewhere,
        # which the pages write out as the bytes they stand for.
        escaped = 'Gr\udcfc\udcdfe an die Moderation'
        for language, subject in (('de', 'Gr\xfc\xdfe an die Moderation'),
                                  ('en', escaped), ('ru', escaped),
                                  ('ja', escaped)):
            with self.subTest(language):
                db = load_requests(py2file('request-held.pck'), language)
                self.assertEqual(list(bytes_in(db)), [])
                self.assertEqual(db['version'], (0, 1))
                held = db[1][1]
                self.assertTypedEqual(held[:5], (
                    1764072000.5, 'stranger@example.org', subject,
                    'Post by non-member to a members-only list',
                    'heldmsg-test-1.pck'))
                self.assertTypedEqual(held[5], {
                    'lang': 'en', 'listname': 'test', 'tolist': 1,
                    'version': 3, '_parsemsg': True, 'from_is_list': 0,
                    'received_time': 1764072000.25,
                    'pipeline': REQ_PIPELINE[:-1] + ['WrapMessage',
                                                     'ToOutgoing'],
                    'rejection_notice': NON_MEMBER_NOTICE})
                self.assertTypedEqual(
                    load_requests(Storage.dumps(db), language), db)

    def test_header_in_metadata(self):
        # A Header that a handler of Python 2 left in the metadata reads
        # as the text Python 2 writes for it in a header, as in a queue
        # entry.
        header = header_instance([(b'Gr\xfc\xdfe', charset_instance())])
        raw = {1: (1, (1.5, b'a@example.com', b'S', b'R',
                       b'heldmsg-en-1.txt',
                       {b'origsubj': header,
                        b'add_header': {b'X-Topic': header}}))}
        msgdata = load_requests(dumps_raw(raw), 'de')[1][1][5]
        self.assertEqual(msgdata['origsubj'], '=?iso-8859-1?q?Gr=FC=DFe?=')
        self.assertEqual(msgdata['add_header'],
                         {'X-Topic': '=?iso-8859-1?q?Gr=FC=DFe?='})

    def test_native_values_come_back_unchanged(self):
        # str is never decoded again, whatever it holds, and a Header
        # stays one.
        from email.header import Header
        header = Header('Привет', 'utf-8')
        db = {'version': (0, 2),
              1: (1, (1795539675.5, 'j\udcc3\udcb6rg@example.com',
                      '\udcf0\udcd2 Gr\xfc\xdfe', RU_REASON,
                      'heldmsg-ru-1.pck',
                      {'rejection_notice': RU_NOTICE, 'lang': 'ru',
                       'topichits': ['Gr\xfc\xdfe'], 'origsubj': header,
                       'pipeline': ['Hold', 'ToOutgoing'],
                       '_parsemsg': True, 'received_time': 1795539675.25,
                       'recips': ('a@example.com',), 'tolist': 1})),
              2: (2, (1795539676.5, 'a@example.ru', RU_SMIRNOV,
                      'p\udce4ss п', 0, 'ru')),
              3: (3, 'c@example.ru')}
        data = Storage.dumps(db)
        for language in ('en', 'de', 'ru', 'ja'):
            with self.subTest(language):
                loaded = load_requests(data, language)
                origsubj = loaded[1][1][5].pop('origsubj')
                self.assertIs(type(origsubj), Header)
                self.assertEqual(origsubj.encode(), header.encode())
                expected = dict(db)
                msgdata = dict(db[1][1][5])
                del msgdata['origsubj']
                expected[1] = (1, db[1][1][:5] + (msgdata,))
                self.assertTypedEqual(loaded, expected)

    def test_corrupt(self):
        data = fixture('oldfmt/request-new.pck')
        ud = raw_userdesc(address=b'a@example.com')
        for bad in (data[:len(data) // 2], b'', dumps_raw([]),
                    dumps_raw({1.5: (3, b'a@example.com')}),
                    dumps_raw({b'version': (0, 1), 'version': (0, 1)}),
                    dumps_raw({b'v\xe9rsion': (0, 1)}),
                    dumps_raw({1: (3, ud)}),
                    dumps_raw({1: (1, (1.5, b'a', b's', b'r', b'f',
                                       {b'k': 1, 'k': 2}))}),
                    dumps_raw({1: (1, (1.5, b'a', b's', b'r', b'f',
                                       {b'k': ud}))})):
            with self.subTest(bad=bad[:20]):
                with self.assertRaises(Storage.CorruptDataError):
                    load_requests(bad)
        with self.assertRaises(Storage.CorruptDataError):
            load_requests(b'garbage', marshalled=True)

    def test_shared_string_is_converted_once(self):
        # As in the configuration (see MemoryBoundTest).
        big = b'B' * 10000
        raw = {b'version': (0, 1),
               1: (1, (0.0, b'a', b's', b'r', b'f', {b'x': [big] * 100}))}
        db = load_requests(dumps_raw(raw))
        values = db[1][1][5]['x']
        self.assertEqual(values[0], 'B' * 10000)
        self.assertTrue(all(v is values[0] for v in values),
                        'the string is copied')



class HeldMessageTest(StorageTestCase):
    """load_held_message() reads a held message whoever pickled it."""

    def load(self, data):
        return Storage.load_held_message(io.BytesIO(data))

    def test_every_held_message_of_the_snapshots(self):
        held = [(label, data) for label, kind, data in fixture_files()
                if label.rsplit('/', 1)[-1].startswith('heldmsg-')]
        self.assertEqual(len(held), 8 * 3)
        for label, data in held:
            with self.subTest(label):
                name = label.replace('/data/', '-')[:-len('.pck')] + '.txt'
                self.assertEqual(self.load(data).as_stored_bytes(),
                                 py2msg(name))

    def test_message_of_python2_keeps_its_bytes(self):
        from Mailman import Message
        msg = self.load(py2file('heldmsg-test-1.pck'))
        self.assertIs(type(msg), Message.Message)
        self.assertEqual(msg.as_stored_bytes(),
                         py2file('heldmsg-test-1.eml'))

    def test_message_of_python2_with_long_headers(self):
        # Folded as Python 2 folded them, not again from the folded text.
        msg = self.load(py2msg('gen-long-headers.p1.pck'))
        self.assertEqual(msg.as_bytes(), py2msg('gen-long-headers.txt'))

    def test_message_written_with_dump(self):
        from Mailman import Message
        for text in (py2file('heldmsg-test-1.eml'), MULTIPART):
            with self.subTest(text=text[:40]):
                msg = Message.message_from_bytes(text)
                data = Storage.dumps(msg)
                self.assertEqual(data[:2], b'\x80\x04')
                loaded = self.load(data)
                self.assertIs(type(loaded), Message.Message)
                self.assertEqual(loaded.as_stored_bytes(),
                                 msg.as_stored_bytes())

    def test_text_instead_of_an_object(self):
        # A str of Python 2 (bytes here), and one of Python 3 with the
        # bytes that are not UTF-8 as surrogate escapes.
        text = py2file('heldmsg-test-1.eml')
        for stored in (text, text.decode('utf-8', 'surrogateescape')):
            with self.subTest(type(stored).__name__):
                self.assertEqual(
                    self.load(dumps_raw(stored)).as_stored_bytes(), text)

    def test_corrupt(self):
        data = py2file('heldmsg-test-1.pck')
        for bad in (b'', data[:len(data) // 2], dumps_raw({}), dumps_raw(5),
                    dumps_raw('\ud800'), dumps_raw(bounce_instance())):
            with self.subTest(bad=bad[:20]):
                self.assertRaises(Storage.CorruptDataError, self.load, bad)


# =====================================================================
# Any file: load_objects()



class ObjectsLoadTest(StorageTestCase):
    """load_objects() shows what a file holds, decoding nothing."""

    def load(self, data, marshalled=False):
        return list(Storage.load_objects(io.BytesIO(data), marshalled))

    def test_every_fixture(self):
        # Nothing raises, and no stand-in is left for the classes that
        # the files of Mailman hold.
        for label, kind, data in fixture_files():
            if label.startswith('oldfmt/config-corrupt'):
                continue
            with self.subTest(label):
                objects = self.load(data, kind == 'marshal')
                self.assertTrue(objects)
                self.assertEqual(
                    [(i.module, i.name) for i in instances_in(objects)], [])

    def test_strings_stay_as_they_are_stored(self):
        raw = {b'bytes': [b'caf\xe9', (b'a', 1.5, None, True)],
               'text': 'caf\xe9 \udce9', 3: {b'k': 'v'}}
        self.assertTypedEqual(self.load(dumps_raw(raw)), [raw])
        # What dump() wrote comes back as it was.
        db = {'version': (0, 2), 1: (3, 'a\udce9@example.com')}
        self.assertTypedEqual(self.load(Storage.dumps(db)), [db])

    def test_queue_entry_of_python2(self):
        from Mailman import Message
        msg, data = self.load(py2file('qfile.pck'))
        self.assertIs(type(msg), Message.Message)
        self.assertEqual(msg.as_stored_bytes(), py2file('qfile.eml'))
        self.assertEqual(data[b'listname'], b'test')
        self.assertEqual(list(bytes_in(data)) == [], False)

    def test_message_stored_as_text(self):
        text = py2file('heldmsg-test-1.eml')
        self.assertTypedEqual(self.load(dumps_raw(text) + dumps_raw({})),
                              [text, {}])

    def test_instances(self):
        from Mailman.Bouncer import _BounceInfo
        from Mailman.UserDesc import UserDesc
        ud, info, article = self.load(
            dumps_raw(raw_userdesc(address=b'a@example.com',
                                   fullname=b'Ren\xe9', language='de'))
            + dumps_raw([bounce_instance()])
            + dumps_raw(Storage.Instance('Mailman.Archiver.HyperArch',
                                         'Article', {'subject': b'S'})))
        self.assertIs(type(ud), UserDesc)
        self.assertTypedEqual(ud.__dict__, {
            'address': b'a@example.com', 'fullname': b'Ren\xe9',
            'language': 'de'})
        self.assertIs(type(info[0]), _BounceInfo)
        self.assertTypedEqual(article, Storage.Instance(
            'Mailman.Archiver.HyperArch', 'Article', {'subject': b'S'}))

    def test_marshalled(self):
        data = fixture('oldfmt/config.db')
        (config,) = self.load(data, marshalled=True)
        self.assertEqual(config[b'data_version'], 21)
        self.assertEqual(self.load(b'', marshalled=True), [])
        self.assertEqual(self.load(b''), [])

    def test_corrupt(self):
        # The objects before the one that cannot be read are given.
        objects = Storage.load_objects(
            io.BytesIO(dumps_raw([1]) + b'garbage\n'))
        self.assertEqual(next(objects), [1])
        self.assertRaises(Storage.CorruptDataError, next, objects)
        for data, marshalled in ((b'garbage\n', True),
                                 (b'cos\nsystem\n(S\'true\'\ntR.', False)):
            with self.subTest(data=data):
                self.assertRaises(Storage.CorruptDataError, self.load, data,
                                  marshalled)


# Archive databases: pipermail.pck, the indexes and the articles

# The charset of the language of each list of the snapshots that has one
# other than English (Russian was KOI8-R before 2.1.19: its bytes read
# as surrogate escapes then, which is just as lossless).
ARCHIVE_CHARSETS = {'rich': 'iso-8859-1', 'russian': 'utf-8'}



def archive_fixtures():
    """[(label, kind, charset, index, data)] for every pipermail.pck
    (kind 'state', index None) and archive index (kind 'index') of the
    snapshots."""
    out = []
    for label, kind, data in fixture_files():
        parts = label.split('/')
        if 'archives' not in parts:
            continue
        if parts[-1] == 'pipermail.pck':
            out.append((label, 'state', 'us-ascii', None, data))
        elif 'database' in parts:
            listname = parts[parts.index('database') - 1]
            out.append((label, 'index',
                        ARCHIVE_CHARSETS.get(listname, 'us-ascii'),
                        parts[-1].rsplit('-', 1)[1], data))
    return out



def archive_file(value, version=1):
    """An archive database file as the archiver writes it."""
    return Storage.dumps({'version': version, 'data': value})



def legacy_index(raw):
    """An index as Python 2 marshalled it: bytes for str."""
    return marshal.dumps(raw, 2)



def load_state(data):
    return Storage.load_pipermail_state(io.BytesIO(data))



def load_index(data, charset='us-ascii', index=None):
    return Storage.load_archive_index(io.BytesIO(data), charset, index)



def article_instance(**state):
    return Storage.Instance('Mailman.Archiver.HyperArch', 'Article', state)



def article_state(**changes):
    """The state of an article as HyperArch.Article.__getstate__() gives
    it, for a message of a German list."""
    state = {
        '__listname': 'u', '_lang': 'de', 'sequence': 0,
        'subject': 'Gr\xfc\xdfe', 'author': '=?utf-8?q?J=C3=B6rg?=',
        'email': 'j at example.com', 'msgid': '1@x',
        '_message_id': '<1@x>', '_in_reply_to': None, '_references': None,
        'in_reply_to': '', 'references': [], 'parentID': None,
        'threadKey': '01673776800.0-', 'date': '01673776800',
        'datestr': 'Sun, 15 Jan 2023 10:00:00 +0000',
        'fromdate': 'Sun Jan 15 10:00:00 2023', 'filename': '000000.html',
        '_last_article_time': 1673776800, 'headers': {}, 'body': [],
        'ctype': 'text/plain; charset=iso-8859-1', 'cenc': '8bit',
        'decoded': {'author': 'J\xf6rg', 'email': 'j at example.com',
                    'subject': 'Gr\xfc\xdfe', 'stripped': 'gr\xfc\xdfe'},
    }
    state.update(changes)
    return state


# What 2.1.39 stored for article_state(): the byte strings in ISO-8859-1.
ARTICLE_RAW = {
    '__listname': b'u', '_lang': b'de', 'sequence': 0,
    'subject': b'Gr\xfc\xdfe', 'author': b'=?utf-8?q?J=C3=B6rg?=',
    'email': b'j at example.com', 'msgid': b'1@x',
    '_message_id': b'<1@x>', '_in_reply_to': None, '_references': None,
    'in_reply_to': b'', 'references': [], 'parentID': None,
    'threadKey': b'01673776800.0-', 'date': b'01673776800',
    'datestr': b'Sun, 15 Jan 2023 10:00:00 +0000',
    'fromdate': b'Sun Jan 15 10:00:00 2023', 'filename': b'000000.html',
    '_last_article_time': 1673776800, 'headers': {}, 'body': [],
    'ctype': b'text/plain; charset=iso-8859-1', 'cenc': b'8bit',
    'decoded': {b'author': 'J\xf6rg', b'email': 'j at example.com',
                b'subject': 'Gr\xfc\xdfe', b'stripped': 'gr\xfc\xdfe'},
}



class ArchiveLoadTest(StorageTestCase):
    def test_every_fixture(self):
        # Three lists with two volumes each in eight snapshots; each
        # legacy file kind (pickled state, marshalled index, pickled
        # article) loads as native values, and what dump() writes of
        # them loads as the same values whatever the charset.
        counts = {'state': 0, 'index': 0, 'article': 0}
        for label, kind, charset, index, data in archive_fixtures():
            with self.subTest(label):
                counts[kind] += 1
                self.assertEqual(Storage.archive_version(io.BytesIO(data)),
                                 0)
                if kind == 'state':
                    state = load_state(data)
                    self.assertIsInstance(state['sequence'], int)
                    self.assertIsInstance(state['archives'], list)
                    self.assertEqual(list(bytes_in(state)), [])
                    new = archive_file(state)
                    self.assertTypedEqual(load_state(new), state)
                    continue
                db = load_index(data, charset, index)
                new = archive_file(db)
                self.assertEqual(new[:2], b'\x80\x04')
                self.assertEqual(Storage.archive_version(io.BytesIO(new)), 1)
                self.assertTypedEqual(load_index(new, 'euc-jp', index), db)
                if index != 'article':
                    self.assertEqual(list(bytes_in(db)), [])
                    for key, value in db.items():
                        self.assertEqual(key[-1], value)
                    continue
                for msgid, pickled in db.items():
                    counts['article'] += 1
                    self.assertIs(type(msgid), str)
                    state = Storage.loads_article(pickled, charset)
                    self.assertEqual(list(bytes_in(state)), [])
                    self.assertEqual(state['msgid'], msgid)
                    self.assertEqual(state['body'], [])
                    self.assertIs(type(state['author']), str)
                    self.assertIs(type(state['subject']), str)
        self.assertEqual(counts, {'state': 24, 'index': 240, 'article': 96})

    def test_authors_and_subjects_of_the_snapshots(self):
        # The keys of an author index and the decoded headers of its
        # articles, of the Latin-1 and the Russian list.
        for name, key, subject in (
                ('rich', 'Gro\xdf, J\xf6rg', 'Gr\xfc\xdfe aus K\xf6ln'),
                ('russian', 'Иванов, Иван', 'Привет всем')):
            base = '2.1.39/archives/private/%s/database/2004-March-' % name
            found = {label: load_index(data, charset, index)
                     for label, kind, charset, index, data
                     in archive_fixtures() if label.startswith(base)}
            authors = found[base + 'author']
            self.assertIn(key, [k[0] for k in authors])
            msgid = [v for k, v in authors.items() if k[0] == key][0]
            state = Storage.loads_article(found[base + 'article'][msgid],
                                          ARCHIVE_CHARSETS[name])
            self.assertIn(subject, state['decoded']['subject'])
            self.assertIs(type(state['author']), str)

    def test_byte_strings_are_text_in_the_list_charset(self):
        data = legacy_index({('gr\xfc\xdfe', b'01', b'm\xe9@x'): b'm\xe9@x'})
        self.assertEqual(
            load_index(data, 'iso-8859-1', 'subject'),
            {('gr\xfc\xdfe', '01', 'm\xe9@x'): 'm\xe9@x'})
        self.assertEqual(
            load_index(data, 'us-ascii', 'subject'),
            {('gr\xfc\xdfe', '01', 'm\udce9@x'): 'm\udce9@x'})
        # Never UTF-8 first.
        data = legacy_index({('a', b'01', b'm\xc3\xa9@x'): b'm\xc3\xa9@x'})
        self.assertEqual(
            load_index(data, 'iso-8859-1', 'subject'),
            {('a', '01', 'm\xc3\xa9@x'): 'm\xc3\xa9@x'})
        # A charset that Python does not know reads as US-ASCII.
        self.assertEqual(
            load_index(data, 'no-such', 'subject'),
            {('a', '01', 'm\udcc3\udca9@x'): 'm\udcc3\udca9@x'})
        pickled = dumps_raw(article_instance(**ARTICLE_RAW))
        self.assertTypedEqual(Storage.loads_article(pickled, 'iso-8859-1'),
                              article_state())
        # The pickled articles of the article index stay bytes.
        self.assertTypedEqual(
            load_index(legacy_index({b'1@x': pickled}), 'iso-8859-1',
                       'article'),
            {'1@x': pickled})

    def test_native_values_are_taken_as_they_are(self):
        db = {('gr\xfc\xdfe €', '01', 'm\udce9@x'): 'm\udce9@x'}
        self.assertTypedEqual(load_index(archive_file(db), 'us-ascii',
                                         'subject'), db)
        state = article_state(subject='€ \udcfc')
        pickled = dumps_raw(article_instance(**state))
        self.assertTypedEqual(Storage.loads_article(pickled, 'us-ascii'),
                              state)
        state = {'archives': ['2023-January'], 'version': '0.09',
                 'basedir': '/var/\udce9'}
        self.assertTypedEqual(load_state(archive_file(state)), state)

    def test_pipermail_state(self):
        raw = {b'archives': [b'2023-January'], b'sequence': 3,
               b'_volre': {b'month': b'^(?P<year>[0-9]{4,4})$'},
               b'version': b'0.09 (Mailman edition)',
               b'basedir': b'/var/\xe9'}
        data = dumps_raw(raw)
        self.assertEqual(Storage.archive_version(io.BytesIO(data)), 0)
        self.assertTypedEqual(load_state(data), {
            'archives': ['2023-January'], 'sequence': 3,
            '_volre': {'month': '^(?P<year>[0-9]{4,4})$'},
            'version': '0.09 (Mailman edition)',
            'basedir': '/var/\udce9'})

    def test_version(self):
        for data, version in ((archive_file({}), 1), (archive_file({}, 7), 7),
                              (legacy_index({}), 0), (b'', 0),
                              (dumps_raw({b'version': b'0.09'}), 0),
                              # A state of that shape without 'data'.
                              (Storage.dumps({'version': 1}), 0)):
            with self.subTest(data=data):
                self.assertEqual(Storage.archive_version(io.BytesIO(data)),
                                 version)

    def test_empty_file_is_empty(self):
        self.assertEqual(load_state(b''), {})
        self.assertEqual(load_index(b'', 'us-ascii', 'date'), {})

    def test_two_spellings_of_a_key_are_one_entry(self):
        data = legacy_index({('\xe9', b'1', b'a'): b'a',
                             (b'\xe9', b'1', b'a'): b'a'})
        self.assertEqual(load_index(data, 'iso-8859-1', 'author'),
                         {('\xe9', '1', 'a'): 'a'})



class SharedValuesTest(StorageTestCase):
    """A string or container that a file refers to many times (a pickle
    writes it once and refers to it again) is converted once and stays
    shared, so that reading the file takes memory in proportion to it.
    (A value 40 levels deep in pairs of itself would otherwise take 2**40
    times the memory; 16 levels keep a failure quick.)"""

    def dag(self, depth=16):
        x = (b'A' * 1000,)
        for i in range(depth):
            x = (x, x)
        return x

    def assertShared(self, value, depth=16):
        for i in range(depth):
            # (assertIs would print 2**16 copies)
            self.assertTrue(value[0] is value[1], 'not shared at level %d'
                            % i)
            value = value[0]
        self.assertEqual(value, ('A' * 1000,))

    def test_archive_state(self):
        data = dumps_raw({b'archives': self.dag()})
        state = load_state(data)
        self.assertShared(state['archives'])
        self.assertLess(len(archive_file(state)), 2 * len(data))

    def test_article(self):
        data = dumps_raw(article_instance(references=self.dag()))
        state = Storage.loads_article(data, 'us-ascii')
        self.assertShared(state['references'])

    def test_index(self):
        data = dumps_raw({b'a': self.dag()})
        self.assertShared(load_index(data)['a'])



class ArchiveCorruptTest(StorageTestCase):
    def assertCorrupt(self, load, *args):
        with self.assertRaises(Storage.CorruptDataError):
            load(*args)

    def test_indexes_mailman_never_stored(self):
        for index, raw in (
                ('date', [b'x']),
                ('date', {b'x': b'y'}),
                ('date', {(b'a', b'b', b'c'): b'c'}),
                ('author', {(b'a', 1, b'c'): b'c'}),
                ('thread', {(b'a', b'b'): 1}),
                ('article', {(b'a',): b'pickle'}),
                ('article', {b'a': 'pickle'}),
                (None, {b'a': [b'x', 1.5, {b'k': (None, True)}],
                        b'b': Storage.Instance('Mailman.UserDesc',
                                               'UserDesc', {})})):
            for dumps in (legacy_index, dumps_raw, archive_file):
                with self.subTest(index=index, raw=raw, dumps=dumps):
                    try:
                        data = dumps(raw)
                    except (TypeError, ValueError):
                        # marshal and dump() do not write instances.
                        continue
                    self.assertCorrupt(load_index, data, 'iso-8859-1', index)
        self.assertCorrupt(load_index, b'{', 'us-ascii')
        self.assertCorrupt(load_index, b'x', 'us-ascii')

    def test_articles_mailman_never_stored(self):
        for raw in ({b'msgid': b'x'},
                    Storage.Instance('Mailman.UserDesc', 'UserDesc', {}),
                    article_instance(msgid=Storage.Instance(
                        'Mailman.UserDesc', 'UserDesc', {}))):
            with self.subTest(raw=raw):
                self.assertCorrupt(Storage.loads_article, dumps_raw(raw),
                                   'us-ascii')
        # An article whose state is not a dict.
        self.assertCorrupt(Storage.loads_article,
                           b'(iMailman.Archiver.HyperArch\nArticle\np0\n'
                           b'(lp1\nI1\nab.', 'us-ascii')
        self.assertCorrupt(Storage.loads_article,
                           b'cMailman.MailList\nMailList\n.', 'us-ascii')
        self.assertCorrupt(Storage.loads_article, b'', 'us-ascii')

    def test_states_mailman_never_stored(self):
        for raw in ([b'x'], {1: b'x'}, {b'a': article_instance()}):
            with self.subTest(raw=raw):
                self.assertCorrupt(load_state, dumps_raw(raw))
        self.assertCorrupt(load_state, b'x')
