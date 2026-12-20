# -*- coding: utf-8 -*-
"""bin/msgfmt.py, the compiler of the message catalogs.

The .mo files are not in the repository: every build compiles the 39
catalogs with build/bin/msgfmt.py (messages/Makefile.in), and the rule
starts with "-", so a compiler that fails, or writes a wrong catalog,
does not stop the build.  Mailman then silently speaks English in every
language whose texts no golden shows.

The catalogs are compared with an independent reader of .po files
(read_po below), written to GNU gettext's rules, and with the catalogs
GNU msgfmt makes of the same files when it is installed.  read_mo reads
the .mo files without the gettext module, and gettext.GNUTranslations
must load them too, with the charset of the header.  The small
hand-made catalogs pin msgfmt.py's own behaviour: its options, its error
paths and the byte layout of its output."""
from __future__ import print_function

import codecs
import gettext
import io
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest

from mmtest import env
from mmtest.case import MailmanTestCase
from mmtest.compat import to_text



def languages():
    """LANGUAGES of messages/Makefile.in, which make compiles."""
    with io.open(os.path.join(env.SRC, 'messages', 'Makefile.in'),
                 encoding='ascii') as f:
        text = f.read()
    mo = re.search(r'^LANGUAGES=\s*((?:.*\\\n)*.*)$', text, re.M)
    return mo.group(1).replace('\\\n', ' ').split()



def which(name):
    for d in os.environ.get('PATH', '').split(os.pathsep):
        path = os.path.join(d, name)
        if os.path.isfile(path) and os.access(path, os.X_OK):
            return path
    return None



def installed(lang, name):
    return os.path.join(env.PREFIX, 'messages', lang, 'LC_MESSAGES', name)


# -- an independent reader of .po files --------------------------------

_ESCAPES = {b'n': b'\n', b't': b'\t', b'r': b'\r', b'a': b'\a',
            b'b': b'\b', b'f': b'\f', b'v': b'\v', b'\\': b'\\',
            b'"': b'"', b"'": b"'", b'?': b'?'}



def c_unescape(s):
    """The bytes of the C string literal s (without its quotes)."""
    out = []
    i = 0
    while i < len(s):
        c = s[i:i + 1]
        if c != b'\\':
            out.append(c)
            i += 1
            continue
        n = s[i + 1:i + 2]
        if n in _ESCAPES:
            out.append(_ESCAPES[n])
            i += 2
        elif n == b'x':
            mo = re.match(br'[0-9A-Fa-f]+', s[i + 2:])
            out.append(struct.pack('B', int(mo.group(0), 16) & 0xff))
            i += 2 + len(mo.group(0))
        elif n.isdigit():
            mo = re.match(br'[0-7]{1,3}', s[i + 1:])
            out.append(struct.pack('B', int(mo.group(0), 8) & 0xff))
            i += 1 + len(mo.group(0))
        else:
            raise ValueError('bad escape %r' % s[i:i + 2])
    return b''.join(out)


_KEYWORD = re.compile(br'^(msgctxt|msgid_plural|msgid|msgstr(?:\[\d+\])?)'
                      br'\s*((?:"(?:[^"\\]|\\.)*"\s*)+)$')
_STRING = re.compile(br'^((?:"(?:[^"\\]|\\.)*"\s*)+)$')
_TOKEN = re.compile(br'"((?:[^"\\]|\\.)*)"')



def strings(s):
    """The bytes of the adjacent C string literals in s, joined."""
    return b''.join(c_unescape(t) for t in _TOKEN.findall(s))



def read_po(data):
    """{msgid: msgstr} of the entries GNU msgfmt compiles, as bytes: no
    fuzzy entry, no untranslated one, obsolete (#~) ones left out;
    contexts and plural forms joined the way they are stored in a .mo
    file."""
    catalog = {}
    entry = {}
    flags = set()
    field = [None]

    def finish():
        if 'msgstr' in entry or 'msgstr[0]' in entry:
            if 'fuzzy' not in flags:
                key = entry.get('msgid', b'')
                if 'msgid_plural' in entry:
                    key += b'\0' + entry['msgid_plural']
                    forms = sorted((int(k[7:-1]), v) for k, v in
                                   entry.items() if k.startswith('msgstr['))
                    value = b'\0'.join(v for n, v in forms)
                else:
                    value = entry['msgstr']
                if 'msgctxt' in entry:
                    key = entry['msgctxt'] + b'\x04' + key
                if value.strip(b'\0'):
                    catalog[key] = value
            entry.clear()
            flags.clear()

    for line in data.splitlines():
        if line.startswith(b'#'):
            if 'msgstr' in entry or 'msgstr[0]' in entry:
                finish()
            if line.startswith(b'#,'):
                flags.update(to_text(f.strip(), 'ascii')
                             for f in line[2:].split(b','))
            field[0] = None
            continue
        if not line.strip():
            continue
        mo = _KEYWORD.match(line)
        if mo:
            name = to_text(mo.group(1), 'ascii')
            if name in ('msgctxt', 'msgid') and (
                    'msgstr' in entry or 'msgstr[0]' in entry):
                finish()
            entry[name] = strings(mo.group(2))
            field[0] = name
            continue
        mo = _STRING.match(line)
        if mo and field[0]:
            entry[field[0]] += strings(mo.group(1))
            continue
        raise ValueError('cannot read line %r' % line)
    finish()
    return catalog



def read_mo(data):
    """{msgid: msgstr} of a .mo file, read by hand, in either byte
    order."""
    magic = data[:4]
    if magic == b'\xde\x12\x04\x95':
        order = '<'
    elif magic == b'\x95\x04\x12\xde':
        order = '>'
    else:
        raise ValueError('not a .mo file: %r' % magic)
    _, n, keys, values = struct.unpack(order + '4I', data[4:20])
    catalog = {}
    for i in range(n):
        kl, ko = struct.unpack(order + '2I', data[keys + 8 * i:
                                                   keys + 8 * i + 8])
        vl, vo = struct.unpack(order + '2I', data[values + 8 * i:
                                                   values + 8 * i + 8])
        catalog[data[ko:ko + kl]] = data[vo:vo + vl]
    return catalog



def header_charset(catalog):
    mo = re.search(br'charset=([^\s;]+)', catalog.get(b'', b''))
    return to_text(mo.group(1), 'ascii') if mo else None



def decoded(catalog):
    """The catalog without its header, as text in the header's
    charset."""
    cs = header_charset(catalog)
    return dict((k.decode(cs), v.decode(cs))
                for k, v in catalog.items() if k)



def read(path):
    with open(path, 'rb') as f:
        return f.read()



class MsgfmtBase(MailmanTestCase):
    def setUp(self):
        super(MsgfmtBase, self).setUp()
        self.tmp = tempfile.mkdtemp(prefix='msgfmt-')
        self.addCleanup(shutil.rmtree, self.tmp)

    def msgfmt(self, *args, **kw):
        return self.run_bin('msgfmt.py', *args, **kw)



class CatalogsTest(MsgfmtBase):
    """The catalogs make built and installed, and msgfmt.py run again
    on every one of them."""

    def test_every_language_is_a_catalog(self):
        # A catalog left out of LANGUAGES is never compiled.
        have = sorted(
            d for d in os.listdir(os.path.join(env.SRC, 'messages'))
            if os.path.exists(os.path.join(env.SRC, 'messages', d,
                                           'LC_MESSAGES', 'mailman.po')))
        self.assertEqual(sorted(languages()), have)
        self.assertEqual(len(have), 39)

    def test_installed_catalogs(self):
        for lang in languages():
            mo = read(installed(lang, 'mailman.mo'))
            po = read(installed(lang, 'mailman.po'))
            expected = read_po(po)
            # Every catalog has its header and hundreds of texts.
            self.assertTrue(len(expected) > 400, lang)
            self.assertEqual(read_mo(mo), expected, lang)
            # Python reads it, in the charset the header names.
            with open(installed(lang, 'mailman.mo'), 'rb') as f:
                try:
                    t = gettext.GNUTranslations(f)
                except UnicodeDecodeError:
                    # Python 3's reader takes the header to be UTF-8, which
                    # some of ours are not (Mailman.i18n reads them in their
                    # own charset): the charset must be one Python knows.
                    if sys.version_info[0] == 2:
                        raise
                    codecs.lookup(header_charset(expected))
                    continue
            self.assertEqual(t.charset(), header_charset(expected), lang)

    def test_msgfmt_compiles_every_catalog(self):
        for lang in languages():
            po = installed(lang, 'mailman.po')
            out = os.path.join(self.tmp, lang + '.mo')
            res = self.msgfmt('-o', out, po)
            self.assert_ok(res)
            self.assertEqual((res.out, res.err), (u'', u''), lang)
            # Byte for byte what make installed, and what the .po says.
            self.assertEqual(read(out), read(installed(lang, 'mailman.mo')),
                             lang)
            self.assertEqual(read_mo(read(out)), read_po(read(po)), lang)

    @unittest.skipUnless(which('msgfmt'), 'GNU msgfmt is not installed')
    def test_same_texts_as_gnu_msgfmt(self):
        # GNU msgfmt may recode the catalog and rewrites the header; the
        # texts, decoded in each catalog's charset, must be the same.
        for lang in languages():
            po = installed(lang, 'mailman.po')
            gnu = os.path.join(self.tmp, lang + '.gnu.mo')
            # Its exit status says what it thinks of some translations;
            # it writes the catalog all the same.
            with open(os.devnull, 'wb') as null:
                subprocess.call(['msgfmt', '-o', gnu, po], stdout=null,
                                stderr=null)
            self.assertTrue(os.path.exists(gnu), lang)
            ours = read_mo(read(installed(lang, 'mailman.mo')))
            self.assertEqual(decoded(ours), decoded(read_mo(read(gnu))),
                             lang)


# A catalog with a header and two entries, out of order.
TINY = b'''\
msgid ""
msgstr "Content-Type: text/plain; charset=UTF-8\\n"

#: x
msgid "b"
msgstr "B"

#: y
msgid "a"
msgstr "A"
'''

HEADER = b'Content-Type: text/plain; charset=UTF-8\n'



class MsgfmtTest(MsgfmtBase):
    def write(self, name, data):
        path = os.path.join(self.tmp, name)
        with open(path, 'wb') as f:
            f.write(data)
        return path

    def compile(self, data, name='x.po'):
        """Compile data; return the catalog msgfmt.py wrote."""
        po = self.write(name, data)
        out = os.path.join(self.tmp, 'out.mo')
        res = self.msgfmt('-o', out, po)
        self.assert_ok(res)
        self.assertEqual(res.err, u'')
        return read_mo(read(out))

    @unittest.skipUnless(sys.byteorder == 'little',
                         'msgfmt.py writes in the native byte order')
    def test_layout(self):
        # Seven 32-bit words of header (magic, revision 0, 3 entries, the
        # offsets of the key and value tables, no hash table), the tables
        # of (length, offset) pairs, then the NUL-terminated keys and
        # values, sorted by key.
        po = self.write('tiny.po', TINY)
        self.assert_ok(self.msgfmt(po))
        expected = (
            struct.pack('<7I', 0x950412de, 0, 3, 28, 52, 0, 0) +
            struct.pack('<6I', 0, 76, 1, 77, 1, 79) +
            struct.pack('<6I', 40, 81, 1, 122, 1, 124) +
            b'\0a\0b\0' + HEADER + b'\0A\0B\0')
        self.assertEqual(read(os.path.join(self.tmp, 'tiny.mo')), expected)

    def test_strings(self):
        po = (b'msgid ""\n'
              b'msgstr ""\n'
              b'"Content-Type: text/plain; charset=ISO-8859-1\\n"\n'
              b'\n'
              b'#: multi-line, escapes, raw ISO-8859-1 bytes\n'
              b'msgid ""\n'
              b'"line one\\n"\n'
              b'"tab\\tquote\\"backslash\\\\"\n'
              b'msgstr "\xe9t\xe9\\n" "\\101\\x42"\n'
              b'\n'
              b'#: untranslated\n'
              b'msgid "untranslated"\n'
              b'msgstr ""\n'
              b'\n'
              b'#~ msgid "obsolete"\n'
              b'#~ msgstr "gone"\n'
              b'\n'
              b'#: no space after the keyword, a comment after the string\n'
              b'msgid"tight"\n'
              b'msgstr "ok" # comment\n')
        cat = self.compile(po)
        self.assertEqual(cat, {
            b'': b'Content-Type: text/plain; charset=ISO-8859-1\n',
            b'line one\ntab\tquote"backslash\\': b'\xe9t\xe9\nAB',
            b'tight': b'ok',
        })
        # The reader of these tests agrees, except for the comment after
        # the string, which GNU's syntax does not allow.
        self.assertEqual(read_po(po.replace(b' # comment', b'')), cat)

    def test_latin1_catalog_read_back_by_gettext(self):
        # The charset of the .po file is not interpreted: keys and
        # values go to the .mo file as the bytes they are, and the
        # gettext module reads them back in the charset of the header.
        po = (b'msgid ""\n'
              b'msgstr ""\n'
              b'"Content-Type: text/plain; charset=iso-8859-1\\n"\n'
              b'\n'
              b'msgid "cafe"\n'
              b'msgstr "caf\xe9"\n'
              b'\n'
              b'msgid ""\n'
              b'"first\\n"\n'
              b'"second"\n'
              b'msgstr ""\n'
              b'"erste\\n"\n'
              b'"zweite \xfc"\n'
              b'\n'
              b'#, fuzzy\n'
              b'msgid "doubtful"\n'
              b'msgstr "zweifelhaft"\n')
        out = os.path.join(self.tmp, 'latin1.mo')
        self.assert_ok(self.msgfmt('-o', out, self.write('latin1.po', po)))
        self.assertEqual(read_mo(read(out)).get(b'cafe'), b'caf\xe9')
        with open(out, 'rb') as f:
            t = gettext.GNUTranslations(f)
        self.assertEqual(t.charset(), 'iso-8859-1')
        self.assertEqual(t.gettext('cafe'), u'caf\xe9')
        self.assertEqual(t.gettext('first\nsecond'), u'erste\nzweite \xfc')
        self.assertEqual(t.gettext('doubtful'), u'doubtful')

    def test_fuzzy_entry_left_out(self):
        po = (b'#: a\n#, fuzzy\nmsgid "a"\nmsgstr "A"\n\n'
              b'#: b\nmsgid "b"\nmsgstr "B"\n')
        self.assertEqual(self.compile(po), {b'b': b'B'})
        self.assertEqual(read_po(po), {b'b': b'B'})

    def test_duplicate_msgid_last_wins(self):
        # GNU msgfmt refuses the file.
        po = b'msgid "a"\nmsgstr "1"\n\nmsgid "a"\nmsgstr "2"\n'
        self.assertEqual(self.compile(po), {b'a': b'2'})

    FLAGGED = (b'#, python-format\nmsgid "a %(x)s"\nmsgstr "A %(x)s"\n\n'
               b'#: b\nmsgid "b"\nmsgstr "B"\n')

    def test_any_flag_marks_the_entry_fuzzy(self):
        # See KNOWN-BUGS: "msgfmt.py takes every flag for fuzzy and
        # carries the mark over".  l.find('fuzzy') is -1, a true value,
        # on a "#," line without "fuzzy".
        self.assertEqual(self.compile(self.FLAGGED), {b'b': b'B'})

    @unittest.expectedFailure
    def test_flagged_entry_compiled(self):
        self.assertEqual(self.compile(self.FLAGGED), read_po(self.FLAGGED))

    CARRIED = (b'#, fuzzy\nmsgid "a"\nmsgstr "A"\n\n'
               b'msgid "b"\nmsgstr "B"\n')

    def test_fuzzy_mark_carried_to_the_next_entry(self):
        # See KNOWN-BUGS: "msgfmt.py takes every flag for fuzzy and
        # carries the mark over".  The mark is only cleared by a comment
        # line after a msgstr, and "b" has none.
        self.assertEqual(self.compile(self.CARRIED), {})

    @unittest.expectedFailure
    def test_entry_after_a_fuzzy_one_compiled(self):
        self.assertEqual(self.compile(self.CARRIED), {b'b': b'B'})

    def test_output_options(self):
        po = self.write('tiny.po', TINY)
        expected = read_po(TINY)
        # -o and --output-file=
        a = os.path.join(self.tmp, 'a.mo')
        self.assert_ok(self.msgfmt('-o', a, po))
        self.assertEqual(read_mo(read(a)), expected)
        b = os.path.join(self.tmp, 'b.mo')
        self.assert_ok(self.msgfmt('--output-file=' + b, po))
        self.assertEqual(read(b), read(a))
        # Without them, next to the .po file; the .po suffix may be left
        # out of the argument.
        os.remove(po)
        po = self.write('other.po', TINY)
        self.assert_ok(self.msgfmt(po[:-3]))
        self.assertEqual(read(os.path.join(self.tmp, 'other.mo')), read(a))

    def test_several_files_share_one_catalog(self):
        # The messages of every file go into one dictionary: the catalog
        # of the second file has the texts of the first too.
        one = self.write('one.po', b'msgid "a"\nmsgstr "A"\n')
        two = self.write('two.po', b'msgid "b"\nmsgstr "B"\n')
        self.assert_ok(self.msgfmt(one, two))
        self.assertEqual(read_mo(read(os.path.join(self.tmp, 'one.mo'))),
                         {b'a': b'A'})
        self.assertEqual(read_mo(read(os.path.join(self.tmp, 'two.mo'))),
                         {b'a': b'A', b'b': b'B'})

    def test_help_and_version(self):
        for opt in ('-h', '--help'):
            res = self.msgfmt(opt)
            self.assertEqual(res.rc, 0)
            self.assertEqual(res.out, u'')
            self.assertIn(u'Usage: msgfmt.py [OPTIONS] filename.po', res.err)
        for opt in ('-V', '--version'):
            res = self.msgfmt(opt)
            self.assertEqual((res.rc, res.out, res.err),
                             (0, u'', u'msgfmt.py 1.1\n'))

    def test_usage_errors(self):
        res = self.msgfmt('--bogus')
        self.assertEqual(res.rc, 1)
        self.assertIn(u'Usage: msgfmt.py', res.err)
        self.assertTrue(res.err.endswith(u'option --bogus not recognized\n'))
        # No file: a message, and success.
        res = self.msgfmt()
        self.assertEqual((res.rc, res.out), (0, u''))
        self.assertEqual(res.err, u"No input file given\n"
                         u"Try `msgfmt --help' for more information.\n")

    def test_missing_file(self):
        res = self.msgfmt(os.path.join(self.tmp, 'missing.po'))
        self.assertEqual(res.rc, 1)
        self.assertEqual(res.err, u"[Errno 2] No such file or directory: "
                         u"'%s'\n" % os.path.join(self.tmp, 'missing.po'))

    def test_syntax_error(self):
        # A string continues the msgstr before it, even after an empty
        # line; one before any keyword is an error.
        self.assertEqual(
            self.compile(b'msgid "a"\nmsgstr "A"\n\n"stray"\n'
                         b'msgid "b"\nmsgstr "B"\n'),
            {b'a': b'Astray', b'b': b'B'})
        po = self.write('bad.po', b'# c\n"stray"\nmsgid "b"\nmsgstr "B"\n')
        res = self.msgfmt(po)
        self.assertEqual(res.rc, 1)
        self.assertEqual(res.err, u'Syntax error on %s:2 before:\nstray\n'
                         % po)
        self.assertFalse(os.path.exists(po[:-3] + '.mo'))

    def test_plural_and_context_not_supported(self):
        # msgfmt.py has no msgid_plural and no msgctxt: it hands the rest
        # of the line to eval() and dies with a traceback.
        for name, data in (
                ('plural.po', b'msgid "a"\nmsgid_plural "as"\n'
                              b'msgstr[0] "x"\nmsgstr[1] "y"\n'),
                ('context.po', b'msgctxt "c"\nmsgid "a"\nmsgstr "x"\n')):
            po = self.write(name, data)
            res = self.msgfmt(po)
            self.assertEqual(res.rc, 1, name)
            self.assertIn(u'SyntaxError', res.err)
            self.assertFalse(os.path.exists(po[:-3] + '.mo'))

    UNWRITABLE = os.path.join(os.sep, 'nonexistent', 'dir', 'x.mo')

    def test_unwritable_output(self):
        # See KNOWN-BUGS: "msgfmt.py exits 0 when it cannot write the
        # catalog".
        po = self.write('tiny.po', TINY)
        res = self.msgfmt('-o', self.UNWRITABLE, po)
        self.assertEqual(res.rc, 0)
        self.assertEqual(res.err, u"[Errno 2] No such file or directory: "
                         u"'%s'\n" % self.UNWRITABLE)

    @unittest.expectedFailure
    def test_unwritable_output_fails(self):
        po = self.write('tiny.po', TINY)
        self.assertNotEqual(self.msgfmt('-o', self.UNWRITABLE, po).rc, 0)
