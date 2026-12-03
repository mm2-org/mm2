# -*- coding: utf-8 -*-
"""UpgradeBase: the base class of the tests that upgrade the data an
older Mailman 2.1 release wrote (tests/fixtures/upgrade/<release>.tar.gz,
made by tests/tools/mkoldinst.py from the scenario in
tests/tools/oldinst_scenario.py).

A subclass names its snapshot in ``SNAPSHOT``.  ``setUp`` unpacks the
snapshot over a fresh var/ (data/last_mailman_version included, so that
bin/update knows where it starts from).  Nothing is upgraded yet: a test
runs ``run_update()`` to look at bin/update itself, or ``upgrade()``,
which runs it, requires success and then moves the stored times to the
present (see ``shift_times``).

What the snapshot holds is read from its manifest (``manifest``,
``lists``, ``archived_lists``, ``archive_volumes``) and from the scenario
module (``scenario``), so the class does not depend on one release.

Goldens go to tests/golden/upgrade/<SNAPSHOT>/<name>.txt.

The snapshot has a shunted message, so the shunt queue is not required
to be empty at the end of a test; it must not hold more entries than the
snapshot had (unless the test sets ``check_shunt`` to False).

The commands run with LC_ALL=C.UTF-8 (see mmtest.clibase) and TZ=UTC
(pipermail writes local times).
"""
from __future__ import print_function

import io
import os
import re
import tarfile
import time

from mmtest import env
from mmtest.admin import CGIBase
from mmtest.clibase import have_utf8_locale
from mmtest.compat import to_text
from mmtest.golden import assert_golden
from mmtest.normalize import (normalize_message, normalize_text,
                              sort_attributes)

FIXTURES = os.path.join(env.SRC, 'tests', 'fixtures', 'upgrade')
SCENARIO = os.path.join(env.SRC, 'tests', 'tools', 'oldinst_scenario.py')

# The senders of the scenario's posts to the russian list, copied from
# the posts in tests/tools/mkoldinst.py (a tool, not importable here);
# their names are those of scenario().MEMBERS and CLI_MEMBERS.
RUSSIAN_POSTERS = ('ivanov@example.ru', 'petrov@example.ru',
                   'smirnov@example.ru')

_scenario = []



def scenario():
    """The scenario module (its data only; its functions are for the old
    release and import Mailman when called)."""
    if not _scenario:
        ns = {'__name__': 'oldinst_scenario', '__file__': SCENARIO}
        with io.open(SCENARIO, 'rb') as f:
            code = compile(f.read(), SCENARIO, 'exec')
        exec(code, ns)

        class Scenario(object):
            pass
        mod = Scenario()
        mod.__dict__.update(ns)
        _scenario.append(mod)
    return _scenario[0]



def hex_version(release):
    """Mailman's HEX_VERSION of a final release such as '2.1.5'."""
    parts = [int(p) for p in release.split('.')] + [0, 0]
    return '0x%x' % ((parts[0] << 24) | (parts[1] << 16) |
                     (parts[2] << 8) | 0xf0)



class UpgradeBase(CGIBase):
    SNAPSHOT = '2.1.5'
    # Written by mailman2-python3 (jaredmauch's or cPanel's).
    MM2PY3 = False

    def setUp(self):
        super(UpgradeBase, self).setUp()
        if not have_utf8_locale():
            self.fail('the locale C.UTF-8 is not installed; the upgrade '
                      'tests run the tools with LC_ALL=C.UTF-8')
        self.env['LC_ALL'] = 'C.UTF-8'
        self.env['LANG'] = 'C.UTF-8'
        # pipermail writes the dates of the messages in local time.
        self.env['TZ'] = 'UTC'
        # MailmanTestCase.setUp has reset var/ already.
        self.snapshot_time = self._unpack()
        lmv = os.path.join(env.VAR, 'data', 'last_mailman_version')
        self.assertTrue(os.path.exists(lmv),
                        'the snapshot has no data/last_mailman_version')
        # Checked in tearDown instead (see the module docstring); a test
        # that expects more shunted messages sets check_shunt to False.
        self.allow_shunt = True
        self.check_shunt = True

    def tearDown(self):
        super(UpgradeBase, self).tearDown()
        shunted = self.queue_all('shunt')
        if self.check_shunt and len(shunted) > self.snapshot_shunted():
            self.fail('a runner shunted a message: var/qfiles/shunt has %s\n'
                      'tail of var/logs/error:\n%s' % (
                          ', '.join(shunted),
                          u''.join(self.log('error').splitlines(True)[-20:])))

    # -- the snapshot ------------------------------------------------------

    def tarball(self):
        return os.path.join(FIXTURES, self.SNAPSHOT + '.tar.gz')

    def _unpack(self):
        """Extract the snapshot into var/; return the time of its newest
        file (when the scenario ended)."""
        newest = 0
        with tarfile.open(self.tarball(), 'r:gz') as tar:
            members = tar.getmembers()
            for m in members:
                # Files, directories and pipermail's index.html links to
                # a page in the same directory.
                self.assertFalse(
                    m.name.startswith('/') or '..' in m.name.split('/') or
                    not (m.isfile() or m.isdir() or
                         m.issym() and '/' not in m.linkname), m.name)
                if m.isfile():
                    newest = max(newest, m.mtime)
            # The names were checked above; keep the modes as they are
            # with every Python.
            if hasattr(tarfile, 'fully_trusted_filter'):
                tar.extractall(env.VAR, members, filter='fully_trusted')
            else:
                tar.extractall(env.VAR, members)
        return newest

    def snapshot_file(self, path):
        """The bytes of ``path`` (relative to var/) as the snapshot holds
        it, before bin/update."""
        with tarfile.open(self.tarball(), 'r:gz') as tar:
            f = tar.extractfile(path)
            try:
                return f.read()
            finally:
                f.close()

    def manifest(self):
        """(header, files) of the snapshot's manifest: ``header`` maps the
        fields (release, commit, data_version, ...) to their text,
        ``files`` the paths to their sizes."""
        path = os.path.join(FIXTURES, self.SNAPSHOT + '.MANIFEST.txt')
        header, files = {}, {}
        with io.open(path, encoding='utf-8') as f:
            head, _, body = f.read().partition(u'\n\n')
        for line in head.splitlines():
            key, _, value = line.partition(u':')
            header[key.strip()] = value.strip()
        for line in body.splitlines():
            if line.strip():
                name, size = line.rsplit(u' ', 1)
                files[name] = int(size)
        return header, files

    def lists(self):
        """The lists of the snapshot, sorted."""
        files = self.manifest()[1]
        return sorted(set(f.split('/')[1] for f in files
                          if f.startswith('lists/')))

    def archive_volumes(self, listname):
        """The archive volumes (e.g. '2004-March') of a list, sorted by
        name, from the mbox texts pipermail keeps for each."""
        files = self.manifest()[1]
        found = []
        for f in files:
            m = re.match(r'archives/private/%s/([^/]+)\.txt$' %
                         re.escape(listname), f)
            if m:
                found.append(m.group(1))
        return sorted(found)

    def archived_lists(self):
        """The lists with archived posts (in the mbox that the volumes are
        rebuilt from; mailman2-python3 left the volumes unbuilt),
        sorted."""
        sizes = dict(self.manifest()[1])
        return [l for l in self.lists()
                if sizes.get('archives/private/%s.mbox/%s.mbox' % (l, l))]

    def volumes_now(self, listname):
        """The archive volumes of a list as they are in the install,
        sorted."""
        base = os.path.join(env.VAR, 'archives', 'private', listname)
        return sorted(n[:-4] for n in os.listdir(base) if n.endswith('.txt'))

    def snapshot_shunted(self):
        """How many messages the snapshot has in qfiles/shunt."""
        files = self.manifest()[1]
        return len(set(os.path.splitext(f)[0] for f in files
                       if f.startswith('qfiles/shunt/')))

    def site_pending(self):
        """Whether the snapshot keeps the pending confirmations of all
        lists in one data/pending.pck (releases before 2.1.5)."""
        return 'data/pending.pck' in self.manifest()[1]

    def snapshot_queued(self):
        """How many messages the snapshot has in qfiles/in."""
        files = self.manifest()[1]
        return len(set(os.path.splitext(f)[0] for f in files
                       if f.startswith('qfiles/in/')))

    def skipped_steps(self):
        """The scenario steps the release could not do, as the manifest
        records them (e.g. 'rich/bounce-probe'), without the reason."""
        value = self.manifest()[0].get('skipped', u'')
        return [re.sub(r'\s*\(.*', u'', s).strip()
                for s in value.split(u',') if s.strip()]

    def has_step(self, step):
        """Whether the release did the scenario step ``step``."""
        return step not in self.skipped_steps()

    def release_hex(self):
        """HEX_VERSION of the release that wrote the snapshot."""
        return hex_version(self.manifest()[0]['release'])

    def current_hex(self):
        """HEX_VERSION of the Mailman under test (from the release in its
        Mailman/Version.py, read as text)."""
        path = os.path.join(env.PREFIX, 'Mailman', 'Version.py')
        with io.open(path, encoding='utf-8') as f:
            m = re.search(r"^VERSION = '([\d.]+)'", f.read(), re.M)
        return hex_version(m.group(1))

    def is_current(self):
        """Whether the snapshot was written by the release under test."""
        return self.release_hex() == self.current_hex()

    def old_charset(self, lang):
        """The charset the snapshot's release used for ``lang``, as far as
        today's code recodes it: koi8-r for Russian in data older than
        data_version 108 (see Mailman/versions.py), else utf-8."""
        if lang == 'ru' and int(self.manifest()[0]['data_version']) < 108:
            return 'koi8-r'
        return 'utf-8'

    def mm_constant(self, name):
        """An integer constant of the installed Mailman/Defaults.py (read
        as text: the tests do not import Mailman)."""
        path = os.path.join(env.PREFIX, 'Mailman', 'Defaults.py')
        with io.open(path, encoding='utf-8', errors='replace') as f:
            m = re.search(r'^%s = (\d+)' % name, f.read(), re.M)
        return int(m.group(1))

    # -- upgrading ---------------------------------------------------------

    def run_update(self, *args):
        return self.run_bin('update', *args)

    def upgrade(self):
        """Run bin/update, which must succeed; then make the stored times
        as old as they were when the snapshot was written, and the queue
        paths stored in queued messages those of this install (see
        mmtest.wltools.relocate_queues), as after an upgrade in place."""
        res = self.run_update()
        self.assert_ok(res)
        self.after_update()
        return res

    def after_update(self):
        """What ``upgrade`` does after bin/update: ``shift_times`` and
        mmtest.wltools.relocate_queues.  Both load and save every list
        (which, for one, makes the archives/public links of the lists
        with public archives); a test about what bin/update itself does
        looks at the files before calling this."""
        self.shift_times()
        self._withlist('relocate_queues', self.lists()[0])

    def shift_times(self):
        """Move every stored time of every list (pending confirmations,
        held requests, autoresponse grace periods, bounce dates; see
        mmtest.wltools.shift_times) forward by the age of the snapshot.
        Without this, a pending confirmation of the snapshot would expire
        three days after the snapshot was made, and the tests would
        depend on the day they run."""
        delta = int(time.time() - self.snapshot_time)
        e = self._wl_env()
        res = self.run_bin('withlist', '-l', '-q', '-a', '-r',
                           'mmtest.wltools.shift_times', str(delta), env=e)
        self.assert_ok(res)

    def _wl_env(self):
        e = dict(self.env)
        tests_dir = os.path.dirname(os.path.dirname(
            os.path.abspath(__file__)))
        e['PYTHONPATH'] = os.pathsep.join(
            [tests_dir] + ([e['PYTHONPATH']] if e.get('PYTHONPATH') else []))
        return e

    def dump_state(self, listname):
        """What the list keeps that the tools do not show (see
        mmtest.wltools.dump_upgrade_state), as text."""
        return self._withlist('dump_upgrade_state', listname).out

    def pending_cookies(self, listname):
        """[(type, cookie)] of the list's pending confirmations."""
        out = self._withlist('pending_cookies', listname).out
        return [tuple(l.split()) for l in out.splitlines() if l.strip()]

    def drop_queued(self):
        """Remove the messages the snapshot left in qfiles/in, for a test
        that runs the queues for its own mail (the test of the queued
        messages is about them; see KNOWN-BUGS, "bin/update breaks queued
        plain text messages")."""
        base = os.path.join(env.VAR, 'qfiles', 'in')
        for name in os.listdir(base):
            os.remove(os.path.join(base, name))

    # -- goldens -----------------------------------------------------------

    def golden_name(self, name):
        return 'upgrade/%s/%s' % (self.SNAPSHOT, name)

    def golden(self, name, text, normalize=normalize_text):
        """Compare ``text`` (normalised with ``normalize`` unless that is
        None) with tests/golden/upgrade/<SNAPSHOT>/<name>.txt."""
        if normalize is not None:
            text = normalize(text)
        assert_golden(self, self.golden_name(name), text)

    def page_golden(self, name, response, mask=None):
        text = response.golden_text(sort=False)
        for regex, replacement in mask or ():
            text = re.sub(regex, replacement, text)
        self.golden(name, sort_attributes(text), normalize=None)

    def mail_golden(self, name, captured, mask=None):
        """A captured message as mmtest.mailflow renders it for its
        goldens."""
        rcpts = u', '.join(sorted(to_text(r) for r in captured.rcpttos))
        text = u'mailfrom: %s\nrcpttos:%s\n' % (
            to_text(captured.mailfrom), u' ' + rcpts if rcpts else u'')
        text += normalize_message(captured.data)
        for regex, replacement in mask or ():
            text = re.sub(regex, replacement, text)
        self.golden(name, text, normalize=None)
