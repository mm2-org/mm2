#! /usr/bin/env python3
"""Generate a snapshot of the data of an older Mailman 2.1 release.

    python3 tests/tools/mkoldinst.py [--python PYTHON] [--repo DIR]
        [--work DIR] [--keep] REV NAME

builds the release at git revision REV (from this repository's history,
or from the git repository DIR) for Python 2.7 (--python, default
/usr/bin/python2), runs a scenario with its own commands and writes
tests/fixtures/upgrade/NAME.tar.gz (lists/, archives/, data/ and qfiles/
of its var directory) and NAME.MANIFEST.txt.

mailman2-python3, the Python 3 port of 2.1 (jaredmauch's and its cPanel
fork), is built the same way with a --python of Python 3, which must
have dnspython and, for the cPanel fork, the cgi module (Python 3.12 at
most).

Like tests/run.py, this tool needs Python 3.  Old releases need a few
mechanical patches to build and run under Python 2.7 (string exceptions,
the bundled email package, C code); apply_shims() makes them and the
manifest lists the ones applied.  See "Upgrade snapshots" in
tests/README.
"""
from __future__ import print_function

import argparse
import base64
import gzip
import io
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
FIXTURES = os.path.join(REPO, 'tests', 'fixtures', 'upgrade')

sys.dont_write_bytecode = True
sys.path.insert(0, HERE)
sys.path.insert(1, os.path.dirname(HERE))
import oldinst_scenario as sc                    # noqa: E402
from mmtest.smtpsink import SMTPSink             # noqa: E402

CC = ('gcc -std=gnu89 -Wno-error=implicit-int '
      '-Wno-error=implicit-function-declaration '
      '-Wno-error=incompatible-pointer-types -Wno-error=int-conversion')

DATA_DIRS = ['lists', 'archives', 'data', 'qfiles']

DEFAULT_PYTHON = '/usr/bin/python2'



class BuildError(Exception):
    pass



def _read(path):
    with io.open(path, encoding='latin-1', newline='') as f:
        return f.read()



def _write(path, text):
    with io.open(path, 'w', encoding='latin-1', newline='') as f:
        f.write(text)



def _sub_file(path, pattern, repl, flags=re.M):
    """Substitute in the file if it exists; say whether anything changed."""
    if not os.path.isfile(path):
        return False
    text = _read(path)
    new, n = re.subn(pattern, repl, text, flags=flags)
    if n:
        _write(path, new)
    return bool(n)



def apply_shims(srcdir, py3=False):
    """Patch an unpacked old release so that it runs under Python 2.7,
    or with py3 mailman2-python3 so that it runs at all.

    Only patterns that exist are touched.  Return the names of the shims
    applied."""
    applied = []
    j = lambda *p: os.path.join(srcdir, *p)
    if py3:
        # Python 2's implicit relative imports, left in the cPanel fork.
        done = [_sub_file(j('Mailman', f), r'^from (%s) import' % m,
                          r'from Mailman.\1 import')
                for f, m in (('mm_cfg.py.dist.in', 'Defaults'),
                             ('Defaults.py.in', 'Version'),
                             ('htmlformat.py', 'mm_cfg'))]
        if any(done):
            applied.append('imports')
        # The cPanel fork archives only messages with an envelope header
        # (fixed so in jaredmauch's).
        if _sub_file(j('Mailman', 'Archiver', 'Archiver.py'),
                     r'^( *)if not txt\.startswith\(unixfrom\):',
                     r'\1if unixfrom and not txt.startswith(unixfrom):'):
            applied.append('archive')
        # Python 3 has no sys.exitfunc: withlist -l left the list locked.
        if _sub_file(j('bin', 'withlist'), r'^sys\.exitfunc = atexit$',
                     'import atexit as _atexit\n_atexit.register(atexit)'):
            applied.append('withlist')
    if _sub_file(j('Mailman', 'Errors.py'),
                 r'^(MM\w+) *= *"\1"', r'class \1(Exception): pass'):
        applied.append('Errors')
    if _sub_file(j('Mailman', 'Utils.py'),
                 r"^( *)quickexit = 'quickexit'",
                 r'\1class quickexit(Exception): pass'):
        applied.append('quickexit')
    if _sub_file(j('Mailman', 'Handlers', 'Hold.py'),
                 r'type\(exc\) is ClassType',
                 'isinstance(exc, (ClassType, type))', flags=0):
        applied.append('hold')
    if add_email_shims(j('pythonlib', 'email')):
        applied.append('email')
    return applied



def add_email_shims(emaildir):
    """Python 2.7's mailbox and smtplib import email.message,
    email.generator, email.utils and email.base64mime, which the bundled
    email 2.5 spells with capitals: add lower-case aliases of its
    modules (not of MIME*, which nothing imports that way)."""
    if not os.path.isfile(os.path.join(emaildir, 'Message.py')):
        return False
    done = False
    for name in sorted(os.listdir(emaildir)):
        mod, ext = os.path.splitext(name)
        if (ext != '.py' or mod == mod.lower() or mod.startswith('MIME')
                or mod.startswith('_')):
            continue
        path = os.path.join(emaildir, mod.lower() + '.py')
        if not os.path.exists(path):
            _write(path, 'from email.%s import *\n' % mod)
            done = True
    return done



def data_charset(srcdir, lang):
    """The charset of the language, from the release's Defaults.py.in."""
    text = _read(os.path.join(srcdir, 'Mailman', 'Defaults.py.in'))
    m = re.search(r"^add_language\(\s*'%s'\s*,[^,]*\(.*?\)\s*,\s*'([^']+)'"
                  % re.escape(lang), text, re.M)
    if not m:
        raise BuildError('no add_language for %r in Defaults.py.in' % lang)
    return m.group(1)



def write_manifest(path, info, files):
    """Write the manifest: the info keys, a blank line, then one
    "name size" line per file, sorted."""
    lines = []
    for key in ('release', 'commit', 'data_version', 'shims', 'skipped'):
        v = info[key]
        if isinstance(v, (list, tuple)):
            v = ', '.join(sorted(v))
        lines.append(('%s: %s' % (key, v)).rstrip())
    lines.append('')
    lines.extend('%s %d' % (n, s) for n, s in sorted(files))
    with io.open(path, 'w', encoding='utf-8', newline='\n') as f:
        f.write('\n'.join(lines) + '\n')



def run(cmd, cwd, log, env=None, check=True, stdin=subprocess.DEVNULL):
    """Run cmd, appending its output to the log file object."""
    log.write('$ %s\n' % ' '.join(cmd))
    log.flush()
    rc = subprocess.call(cmd, cwd=cwd, env=env, stdout=log,
                         stderr=subprocess.STDOUT, stdin=stdin)
    if rc and check:
        raise BuildError(step_failure(cmd, rc, log))
    return rc



def step_failure(cmd, rc, log):
    log.flush()
    with io.open(log.name, encoding='utf-8', errors='replace') as f:
        tail = ''.join(f.readlines()[-20:])
    return '%s failed (%d); end of the log:\n%s' % (cmd[0], rc, tail)



def id_name(opt):
    return subprocess.check_output(['id', opt, '-n']).decode().strip()



def _stale(srcdir):
    configure = os.path.join(srcdir, 'configure')
    configure_in = os.path.join(srcdir, 'configure.in')
    if not os.path.exists(configure):
        return True
    return (os.path.exists(configure_in) and
            os.path.getmtime(configure) < os.path.getmtime(configure_in))


HTML2TEXT = '''# A stand-in for the html2text package (tests/tools/mkoldinst.py).
from html.parser import HTMLParser


def html2text(html):
    parts = []
    parser = HTMLParser()
    parser.handle_data = parts.append
    parser.feed(html)
    parser.close()
    return ''.join(parts)
'''



def is_py3(python):
    return subprocess.check_output(
        [python, '-c', 'import sys; print(sys.version_info[0])']) != b'2\n'



def build(srcdir, prefix, log, python=DEFAULT_PYTHON):
    """Build the release unpacked in srcdir into prefix for the Python 2.7
    (or, for mailman2-python3, Python 3) interpreter python.  Return the
    list of shims applied and of tolerated failures."""
    shims = apply_shims(srcdir, is_py3(python))
    skipped = []
    env = dict(os.environ)
    env['CC'] = CC
    tmp = os.path.join(os.path.dirname(srcdir), 'tmp-' +
                       os.path.basename(srcdir))
    os.makedirs(tmp, exist_ok=True)
    env['TMPDIR'] = tmp
    if _stale(srcdir):
        run(['autoreconf', '-fi'], srcdir, log, env)
    grp = id_name('-g')
    run(['./configure', '--prefix=' + prefix,
         '--with-python=' + python,
         '--with-username=' + id_name('-u'), '--with-groupname=' + grp,
         '--with-mail-gid=' + grp, '--with-cgi-gid=' + grp,
         '--with-mailhost=localhost.localdomain',
         '--with-urlhost=localhost.localdomain', '--without-permcheck'],
        srcdir, log, env)
    run(['make'], srcdir, log, env)
    # The final bin/update of "make install" can fail until the email
    # shims exist; "make update" below must succeed.
    if run(['make', 'install'], srcdir, log, env, check=False):
        skipped.append('make install')
    if add_email_shims(os.path.join(prefix, 'pythonlib', 'email')):
        shims.append('email')
    if is_py3(python) and subprocess.call(
            [python, '-c', 'import html2text'], stderr=subprocess.DEVNULL):
        # The MimeDel of mailman2-python3 imports the html2text package.
        _write(os.path.join(prefix, 'pythonlib', 'html2text.py'),
               HTML2TEXT)
        shims.append('html2text')
    run(['make', 'update'], srcdir, log, env)
    run([python, 'bin/check_perms', '-f'], prefix, log, env, check=False)
    return shims, skipped


# -- the scenario -------------------------------------------------------

MM_CFG = '''
# Added by tests/tools/mkoldinst.py
SMTPHOST = '127.0.0.1'
SMTPPORT = %(port)d
MTA = None
DEFAULT_EMAIL_HOST = '%(domain)s'
DEFAULT_URL_HOST = '%(domain)s'
OWNERS_CAN_ENABLE_PERSONALIZATION = Yes
# Keep the dates of the scenario's posts in the archives.
ARCHIVER_CLOBBER_DATE_POLICY = 0
# Probe a member whose bounce score reaches the threshold (2.1.5 always
# does; later releases only with this), so that the probe is pended.
VERP_PROBES = Yes
'''

QUEUES_DRAINED = ['in', 'out', 'virgin', 'archive', 'bounces', 'commands',
                  'news', 'retry']

_SKIP_RE = re.compile(r'^SKIP: (.*)$', re.M)
_CONFIG_RE = re.compile(r'^(?:attribute "(\w+)" ignored|'
                        r'Invalid value for property: (\w+)|'
                        r'Bad email address for option (\w+))', re.M)



def run_output(cmd, cwd, log, env):
    """Run cmd and return its output (also appended to the log)."""
    log.write('$ %s\n' % ' '.join(cmd))
    p = subprocess.run(cmd, cwd=cwd, env=env, stdout=subprocess.PIPE,
                       stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
    out = p.stdout.decode('utf-8', 'replace')
    log.write(out)
    log.flush()
    if p.returncode:
        raise BuildError(step_failure(cmd, p.returncode, log))
    return out



def pylit(v, charset):
    """A Python 2 literal for config_list -i, in ASCII: text becomes a
    byte string in charset, or with charset None (mailman2-python3) a
    text literal."""
    if isinstance(v, bool):
        return repr(v)
    if isinstance(v, int):
        return str(v)
    if isinstance(v, str) and charset is None:
        return ascii(v)
    if isinstance(v, str):
        return "'%s'" % ''.join(
            chr(c) if 32 <= c < 127 and c not in (39, 92) else '\\x%02x' % c
            for c in v.encode(charset))
    if isinstance(v, list):
        return '[%s]' % ', '.join(pylit(x, charset) for x in v)
    if isinstance(v, tuple):
        return '(%s,)' % ', '.join(pylit(x, charset) for x in v)
    raise TypeError(v)



def config_text(settings, charset):
    return ''.join('%s = %s\n' % (k, pylit(v, charset)) for k, v in settings)



def ew(text, charset):
    """An RFC 2047 encoded word, if text needs one."""
    from email.header import Header
    try:
        text.encode('ascii')
        return text
    except UnicodeError:
        return Header(text, charset).encode()



def addr(name, address, charset='iso-8859-1'):
    return '%s <%s>' % (ew(name, charset), address) if name else address



def message(sender, listname, subject, msgid, date, body,
            charset='us-ascii', extra=(), ctype=None):
    """A raw post: text (encoded in charset, 8bit) or, with ctype, a
    ready MIME body (bytes)."""
    hdrs = ['From: ' + sender,
            'To: %s@%s' % (listname, sc.DOMAIN),
            'Subject: ' + ew(subject, charset),
            'Date: ' + date,
            'Message-ID: <%s>' % msgid] + list(extra)
    hdrs.append('MIME-Version: 1.0')
    if ctype is None:
        hdrs.append('Content-Type: text/plain; charset=%s' % charset)
        hdrs.append('Content-Transfer-Encoding: %s' %
                    ('7bit' if charset == 'us-ascii' else '8bit'))
        body = body.encode(charset)
    else:
        hdrs.append('Content-Type: ' + ctype)
    return ('\n'.join(hdrs) + '\n\n').encode('ascii') + body



def reply_to(msgid):
    return ('In-Reply-To: <%s>' % msgid, 'References: <%s>' % msgid)


PDF = (b'%PDF-1.1\n1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n'
       b'2 0 obj << /Type /Pages /Kids [] /Count 0 >> endobj\n'
       b'trailer << /Root 1 0 R >>\n%%EOF\n')



def mixed(text, filename, data, charset='iso-8859-1'):
    b64 = base64.encodebytes(data)
    body = (b'This is a multi-part message in MIME format.\n\n'
            b'--BOUNDARY\n'
            b'Content-Type: text/plain; charset=' + charset.encode() + b'\n'
            b'Content-Transfer-Encoding: 8bit\n\n' + text.encode(charset) +
            b'\n--BOUNDARY\n'
            b'Content-Type: application/pdf; name="' + filename.encode() +
            b'"\nContent-Transfer-Encoding: base64\n'
            b'Content-Disposition: attachment; filename="' +
            filename.encode() + b'"\n\n' + b64 + b'\n--BOUNDARY--\n')
    return {'body': body, 'ctype': 'multipart/mixed; boundary="BOUNDARY"'}



def alternative(text, html):
    body = (b'--ALT\nContent-Type: text/plain; charset=us-ascii\n\n' +
            text.encode() + b'\n--ALT\n'
            b'Content-Type: text/html; charset=us-ascii\n\n' +
            html.encode() + b'\n--ALT--\n')
    return {'body': body, 'ctype': 'multipart/alternative; boundary="ALT"'}



def archive_posts():
    """(listname, raw message) for the posts that end in the archives:
    two months, a non-ASCII subject, an HTML part, an attachment and a
    reply thread on rich, priv and russian."""
    g, r = sc.GERMAN, sc.RUSSIAN
    joerg = addr(u'Jörg Groß', 'Joerg.Gross@Example.DE')
    posts = [
        ('rich', message('Alice Example <alice@example.com>', 'rich',
                         u'Willkommen auf der Liste', 'rich-1@example.com',
                         'Tue, 02 Mar 2004 10:00:00 +0100',
                         u'Hallo zusammen,\nwillkommen!\n')),
        ('rich', message('Bob Upper <Bob.Upper@Example.COM>', 'rich',
                         u'Re: Willkommen auf der Liste',
                         'rich-2@example.com',
                         'Wed, 03 Mar 2004 09:30:00 +0100',
                         u'Danke, Alice.\n', extra=reply_to(
                             'rich-1@example.com'))),
        ('rich', message(joerg, 'rich', g['subject_umlaut'],
                         'rich-3@example.com',
                         'Mon, 15 Mar 2004 18:45:00 +0100',
                         g['body_umlaut'], charset='iso-8859-1')),
        ('rich', message('Alice Example <alice@example.com>', 'rich',
                         u'HTML-Test', 'rich-4@example.com',
                         'Mon, 05 Apr 2004 12:00:00 +0200',
                         **alternative('Plain text part.\n',
                                      '<html><body><p>HTML <b>part</b>.'
                                      '</p></body></html>\n'))),
        ('rich', message(addr(u'Carol Müller', 'carol@example.com'),
                         'rich', u'Protokoll als Anhang',
                         'rich-5@example.com',
                         'Tue, 20 Apr 2004 08:15:00 +0200',
                         **mixed(u'Das Protokoll hängt an.\n',
                                'protokoll.pdf', PDF))),
        ('rich', message(joerg, 'rich', u'Re: Protokoll als Anhang',
                         'rich-6@example.com',
                         'Wed, 21 Apr 2004 11:00:00 +0200',
                         u'Danke für das Protokoll.\n',
                         charset='iso-8859-1',
                         extra=reply_to('rich-5@example.com'))),
        ('priv', message('Sam Private <sam@example.com>', 'priv',
                         u'Private hello', 'priv-1@example.com',
                         'Wed, 10 Mar 2004 10:00:00 +0000',
                         u'Only for members.\n')),
        ('priv', message('Tina Leaving <tina@example.com>', 'priv',
                         u'Re: Private hello', 'priv-2@example.com',
                         'Thu, 11 Mar 2004 10:00:00 +0000',
                         u'Indeed.\n', extra=reply_to('priv-1@example.com'))),
        ('priv', message('Sam Private <sam@example.com>', 'priv',
                         u'April meeting', 'priv-3@example.com',
                         'Mon, 12 Apr 2004 10:00:00 +0000',
                         u'See you in April.\n')),
        ('russian', message(addr(u'Иван Иванов', 'ivanov@example.ru',
                                 'koi8-r'), 'russian', r['subject_hello'],
                            'russian-1@example.ru',
                            'Fri, 05 Mar 2004 10:00:00 +0300',
                            r['body_hello'], charset='koi8-r')),
        ('russian', message(addr(u'Пётр Петров', 'Petrov@Example.RU',
                                 'koi8-r'), 'russian',
                            u'Re: ' + r['subject_hello'],
                            'russian-2@example.ru',
                            'Sat, 06 Mar 2004 11:00:00 +0300',
                            r['body_reply'], charset='koi8-r',
                            extra=reply_to('russian-1@example.ru'))),
        ('russian', message(addr(u'Сергей Смирнов', 'smirnov@example.ru',
                                 'koi8-r'), 'russian',
                            r['subject_question'], 'russian-3@example.ru',
                            'Wed, 14 Apr 2004 15:00:00 +0400',
                            r['body_question'], charset='koi8-r')),
    ]
    return posts



def held_posts():
    """Posts from non-members, which the lists hold."""
    r = sc.RUSSIAN
    return [
        ('rich', message('Stranger <stranger@example.net>', 'rich',
                         u'Frage zur Liste', 'held-1@example.net',
                         'Thu, 22 Apr 2004 10:00:00 +0200',
                         u'Darf ich hier fragen?\n')),
        ('rich', message('Outsider <outsider@example.org>', 'rich',
                         u'Datei anbei', 'held-2@example.org',
                         'Fri, 23 Apr 2004 10:00:00 +0200',
                         **mixed(u'Bitte die Datei ansehen.\n',
                                'datei.pdf', PDF))),
        ('russian', message(addr(u'Чужой', 'chuzhoi@example.net', 'koi8-r'),
                            'russian', r['subject_held'],
                            'held-3@example.net',
                            'Fri, 23 Apr 2004 12:00:00 +0400',
                            r['body_held'], charset='koi8-r')),
    ]



def queue_files(qfiles, name):
    d = os.path.join(qfiles, name)
    if not os.path.isdir(d):
        return []
    return sorted(os.listdir(d))



def run_scenario(prefix, charset_of, sink_port, log=None, env=None,
                 python=DEFAULT_PYTHON):
    """Play the scenario of tests/tools/oldinst_scenario.py in the old
    release installed in prefix, running its commands with python and
    delivering mail to the SMTP sink on sink_port.  charset_of(lang) is
    the release's charset of a language.  Return the steps the release
    could not do."""
    own_log = log is None
    if own_log:
        log = io.open(os.path.join(prefix, 'scenario.log'), 'w',
                      encoding='utf-8')
    try:
        return _scenario(prefix, charset_of, sink_port, log,
                         dict(env or os.environ), python)
    finally:
        if own_log:
            log.close()



def _scenario(prefix, charset_of, sink_port, log, env, python):
    skipped = []
    env['PYTHONDONTWRITEBYTECODE'] = '1'
    wl_env = dict(env)
    wl_env['PYTHONPATH'] = HERE
    work = os.path.join(prefix, 'scenario')
    os.makedirs(work, exist_ok=True)
    qfiles = os.path.join(prefix, 'qfiles')
    count = [0]
    py3 = is_py3(python)
    c_env = {k: v for k, v in env.items()
             if k != 'LANG' and not k.startswith('LC_')}
    c_env['LC_ALL'] = 'C'

    def bin_(name):
        return os.path.join(prefix, 'bin', name)

    def tool(name):
        return [python, bin_(name)]

    def withlist(func, listname, *args):
        out = run_output(tool('withlist') +
                         ['-l', '-r', 'oldinst_scenario.' + func, listname] +
                         list(args), prefix, log, wl_env)
        skipped.extend(_SKIP_RE.findall(out))

    def save(raw):
        count[0] += 1
        path = os.path.join(work, 'msg%02d.eml' % count[0])
        with open(path, 'wb') as f:
            f.write(raw)
        return path

    def inject(listname, raw):
        path = save(raw)
        if not py3:
            run(tool('inject') + ['-l', listname, path], prefix, log, env)
            return
        # mailman2-python3 reads the message as text, which works for
        # 8-bit mail only from stdin without a locale (surrogateescape),
        # as an MTA runs scripts/post.
        with open(path, 'rb') as f:
            run(tool('inject') + ['-l', listname], prefix, log, c_env,
                stdin=f)

    def drain():
        # Old runners handle one file per "qrunner -o" pass.
        last, still = None, 0
        while True:
            run(tool('qrunner') + ['-r', 'All', '-o'], prefix, log, env)
            if queue_files(qfiles, 'retry'):
                raise BuildError('mail delivery failed: qfiles/retry')
            left = [(q, queue_files(qfiles, q)) for q in QUEUES_DRAINED]
            if not any(f for q, f in left):
                return
            still = still + 1 if left == last else 0
            if still >= 3:
                raise BuildError('qrunner leaves files in qfiles: %s'
                                 % ', '.join(q for q, f in left if f))
            last = left

    with open(os.path.join(prefix, 'Mailman', 'mm_cfg.py'), 'a') as f:
        f.write(MM_CFG % {'port': sink_port, 'domain': sc.DOMAIN})

    newlist = _read(bin_('newlist'))
    for name in sc.LISTS:
        lang = sc.LIST_LANGUAGE[name]
        opts = ['-l', lang] if '--language' in newlist and lang != 'en' \
            else []
        run(tool('newlist') + ['-q'] + opts +
            [name, sc.OWNER, sc.LIST_PASSWORD], prefix, log, env)
        settings = sc.settings(name)
        if settings:
            path = os.path.join(work, name + '.cfg')
            _write(path, config_text(settings,
                                     None if py3 else charset_of(lang)))
            out = run_output(tool('config_list') + ['-i', path, name],
                             prefix, log, env)
            for m in _CONFIG_RE.finditer(out):
                skipped.append('%s/%s (not settable)' %
                               (name, ''.join(g or '' for g in m.groups())))

    # A template customised on the edithtml page.
    tmpl = os.path.join(prefix, 'templates', 'ru', 'listinfo.html')
    if not os.path.exists(tmpl):
        skipped.append('russian/listinfo-template (no ru/listinfo.html)')
    else:
        with open(tmpl, 'rb') as f:
            text = f.read()
        para = sc.RUSSIAN['listinfo'].encode(charset_of('ru'))
        text, n = re.subn(rb'(?i)(<body[^>]*>\r?\n)',
                          lambda m: m.group(1) + para + b'\n', text, count=1)
        if n:
            d = os.path.join(prefix, 'lists', 'russian', 'ru')
            os.makedirs(d, exist_ok=True)
            with open(os.path.join(d, 'listinfo.html'), 'wb') as f:
                f.write(text)
        else:
            skipped.append('russian/listinfo-template '
                           '(no <body> in ru/listinfo.html)')

    # Members.
    for name in sc.LISTS:
        withlist('add_members', name)
    for name, members in sorted(sc.CLI_MEMBERS.items()):
        cs = charset_of(sc.LIST_LANGUAGE[name])
        for kind in ('regular', 'digest'):
            lines = ['%s <%s>\n' % (n, a) for a, n, flags, pw in members
                     if ('digest' in flags) == (kind == 'digest')]
            path = os.path.join(work, '%s-%s.txt' % (name, kind))
            with open(path, 'wb') as f:
                f.write(''.join(lines).encode(cs))
            run(tool('add_members') + ['-' + kind[0], path, name],
                prefix, log, env)
        withlist('set_passwords', name)
    drain()

    # Archives and digests.
    for name, raw in archive_posts():
        inject(name, raw)
    drain()
    for name in ('rich', 'russian'):
        if not os.path.exists(os.path.join(prefix, 'lists', name,
                                           'digest.mbox')):
            skipped.append('%s/digest-in-progress (no digest.mbox)' % name)

    # Bounces, held and pending requests.
    withlist('bounces', 'rich')
    for name, raw in held_posts():
        inject(name, raw)
    withlist('held_requests', 'priv')
    withlist('pending', 'plain')
    drain()
    for name in ('rich', 'russian'):
        withlist('held_confirmation', name)

    # Nothing may have stopped a runner so far.
    if queue_files(qfiles, 'shunt'):
        raise BuildError('a runner shunted a message: qfiles/shunt')

    # A shunted message and one left in qfiles/in.
    withlist('shunt', 'plain', save(message(
        'Paula Plain <paula@example.com>', 'plain', u'Shunted post',
        'shunt-1@example.com', 'Mon, 26 Apr 2004 10:00:00 +0000',
        u'This message stopped a runner.\n')))
    r = sc.RUSSIAN
    inject('russian', message(
        addr(u'Иван Иванов', 'ivanov@example.ru', 'koi8-r'), 'russian',
        r['subject_queued'], 'queued-1@example.ru',
        'Tue, 27 Apr 2004 10:00:00 +0400', r['body_queued'],
        charset='koi8-r'))
    for q in ('in', 'shunt'):
        if not queue_files(qfiles, q):
            raise BuildError('no message in qfiles/' + q)
    return skipped



def export(rev, srcdir, repo=REPO):
    """Unpack rev of the git repository repo into srcdir; return its short
    id."""
    try:
        commit = subprocess.check_output(
            ['git', '-C', repo, 'rev-parse', '--short=8', rev + '^{commit}'],
            stderr=subprocess.DEVNULL).decode().strip()
    except subprocess.CalledProcessError:
        raise BuildError('unknown revision %s' % rev)
    git = subprocess.Popen(['git', '-C', repo, 'archive', commit],
                           stdout=subprocess.PIPE)
    tar = subprocess.call(['tar', 'x', '-C', srcdir], stdin=git.stdout)
    git.stdout.close()
    if git.wait() or tar:
        raise BuildError('git archive %s | tar x failed' % rev)
    return commit



def release_info(srcdir):
    text = _read(os.path.join(srcdir, 'Mailman', 'Version.py'))
    rel = re.search(r"^VERSION\s*=\s*['\"]([^'\"]+)['\"]", text, re.M)
    dv = re.search(r'^DATA_FILE_VERSION\s*=\s*(\d+)', text, re.M)
    return (rel.group(1) if rel else '?', int(dv.group(1)) if dv else 0)



def collect(varprefix):
    files = []
    for d in DATA_DIRS:
        for root, dirs, names in os.walk(os.path.join(varprefix, d)):
            for n in names:
                p = os.path.join(root, n)
                files.append((os.path.relpath(p, varprefix),
                              os.path.getsize(p)))
    return sorted(files)



def _anonymous(ti):
    ti.uid = ti.gid = 0
    ti.uname = ti.gname = ''
    return ti



def make_tarball(varprefix, out):
    """Write the data directories to out, the same bytes for the same
    files: sorted entries, no owner, no name or time in the gzip
    header."""
    with open(out, 'wb') as raw, \
            gzip.GzipFile(filename='', fileobj=raw, mode='wb',
                          mtime=0) as gz, \
            tarfile.open(fileobj=gz, mode='w') as tar:
        for d in sorted(DATA_DIRS):
            top = os.path.join(varprefix, d)
            if not os.path.isdir(top):
                continue
            for root, dirs, names in os.walk(top):
                dirs.sort()
                rel = os.path.relpath(root, varprefix)
                tar.add(root, arcname=rel, recursive=False,
                        filter=_anonymous)
                for n in sorted(names):
                    tar.add(os.path.join(root, n),
                            arcname=os.path.join(rel, n), filter=_anonymous)



def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    ap.add_argument('--python', default=DEFAULT_PYTHON,
                    help='the Python 2.7 (Python 3 for mailman2-python3) '
                    'that the release is built for and run with; default '
                    '%(default)s')
    ap.add_argument('--repo', default=REPO,
                    help='the git repository of REV; default this one')
    ap.add_argument('--work', default=os.path.join(
        os.environ.get('TMPDIR', tempfile.gettempdir()), 'mkoldinst'))
    ap.add_argument('--keep', action='store_true',
                    help='keep the work directory')
    ap.add_argument('rev')
    ap.add_argument('name')
    args = ap.parse_args(argv)

    work = os.path.abspath(args.work)
    srcdir = os.path.join(work, 'src-' + args.name)
    prefix = os.path.join(work, 'inst-' + args.name)
    for d in (srcdir, prefix):
        shutil.rmtree(d, ignore_errors=True)
    os.makedirs(srcdir)
    logpath = os.path.join(work, args.name + '.log')
    sink = SMTPSink()
    try:
        with io.open(logpath, 'w', encoding='utf-8') as log:
            commit = export(args.rev, srcdir, args.repo)
            release, dv = release_info(srcdir)
            shims, skipped = build(srcdir, prefix, log, args.python)
            env = dict(os.environ)
            env['TMPDIR'] = os.path.join(work,
                                         'tmp-' + os.path.basename(srcdir))
            sink.start()
            skipped += run_scenario(prefix, lambda lang: data_charset(
                srcdir, lang), sink.port, log, env, args.python)
            if not sink.messages:
                raise BuildError('no mail reached the SMTP sink')
            log.write('%d messages reached the SMTP sink\n'
                      % len(sink.messages))
            files = collect(prefix)
    except BuildError as e:
        print('mkoldinst: %s (log: %s)' % (e, logpath), file=sys.stderr)
        return 1
    finally:
        sink.stop()
    os.makedirs(FIXTURES, exist_ok=True)
    make_tarball(prefix, os.path.join(FIXTURES, args.name + '.tar.gz'))
    write_manifest(os.path.join(FIXTURES, args.name + '.MANIFEST.txt'),
                   {'release': release, 'commit': commit, 'data_version': dv,
                    'shims': shims, 'skipped': skipped}, files)
    if not args.keep:
        shutil.rmtree(srcdir, ignore_errors=True)
        shutil.rmtree(prefix, ignore_errors=True)
    return 0


if __name__ == '__main__':
    sys.exit(main())
