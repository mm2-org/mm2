# -*- coding: utf-8 -*-
"""The parts of the archiver that test_pipermail and e2e/test_archive do
not reach: the DumbBTree and HyperDatabase indexes, the pickled state of
articles, the gzip'd text volumes, the volume names, the archiver
settings of mm_cfg (ARCHIVE_TO_MBOX, the external archivers, PUBLIC_MBOX,
PUBLIC_ARCHIVE_URL), bin/arch's --start and --end, and the unusual
inputs of the formatting code.

Settings that HyperArch reads at import time (GZIP_ARCHIVE_TXT_FILES
binds the module's ``gzip``) and class attributes of HyperArchive are
patched on the module and the class for one test.
"""
from __future__ import print_function

import errno
import gzip
import io
import os
import pickle
import re
import shutil
import stat
import sys
import tarfile
import tempfile
import time
import unittest

from mmtest import env
from unit.base import UnitTestCase
from unit.test_pipermail import ArchiveTestCase, JOERG_MUELLER_B64, day, post
from unit.test_storage import MM2PY3_SNAPSHOTS, bytes_in, plain_load



class DumbBTreeTest(UnitTestCase):
    """The sorted dictionary that HyperDatabase keeps each index in."""

    def setUp(self):
        UnitTestCase.setUp(self)
        from Mailman.Archiver import HyperDatabase
        self.HD = HyperDatabase
        self.path = os.path.join(env.VAR, 'btree')
        self.trees = []

    def tearDown(self):
        for tree in self.trees:
            tree.unlock()
        UnitTestCase.tearDown(self)

    def tree(self, items=()):
        tree = self.HD.DumbBTree(self.path)
        self.trees.append(tree)
        for key, value in items:
            tree[key] = value
        return tree

    def walk(self, tree):
        out = []
        try:
            out.append(tree.first())
            while True:
                out.append(tree.next())
        except KeyError:
            pass
        return out

    def test_a_new_tree_is_empty_and_locked(self):
        tree = self.tree()
        self.assertEqual(len(tree), 0)
        self.assertRaises(KeyError, tree.first)
        self.assertRaises(KeyError, tree.last)
        self.assertTrue(tree.lockfile.locked())
        self.assertEqual(repr(tree), 'DumbBTree(%s)' % self.path)
        # an empty file reads as an empty tree
        tree.close()
        open(self.path, 'w').close()
        self.assertEqual(len(self.tree()), 0)

    def test_items_come_out_in_key_order(self):
        tree = self.tree([(('b', 2), 'B'), (('a', 1), 'A'), (('c', 3), 'C')])
        self.assertEqual(self.walk(tree), [(('a', 1), 'A'), (('b', 2), 'B'),
                                           (('c', 3), 'C')])
        self.assertEqual(len(tree), 3)
        self.assertTrue(tree.has_key(('a', 1)))
        self.assertFalse(tree.has_key('a'))
        self.assertEqual(tree[('b', 2)], 'B')
        self.assertEqual(tree.last(), (('c', 3), 'C'))

    def test_last_does_not_sort(self):
        # last() uses the sorted keys as they were at the last sort: items
        # added since are not seen until first() or set_location() sorts.
        # (HyperDatabase calls firstdate(), which sorts, before lastdate().)
        tree = self.tree([('a', 1)])
        tree.first()
        tree.current_index = 0
        tree['z'] = 26
        self.assertEqual(tree.last(), ('a', 1))
        tree.first()
        self.assertEqual(tree.last(), ('z', 26))

    def test_set_location_finds_the_first_element_of_a_key(self):
        tree = self.tree([(('s', '01'), 'm1'), (('s', '02'), 'm2'),
                          (('t', '03'), 'm3')])
        self.assertEqual(tree.set_location('s'), (('s', '01'), 'm1'))
        # and iteration goes on from there (the found key comes again)
        self.assertEqual(tree.next(), (('s', '01'), 'm1'))
        self.assertEqual(tree.next(), (('s', '02'), 'm2'))
        self.assertEqual(tree.set_location('t'), (('t', '03'), 'm3'))
        try:
            tree.set_location('x')
        except KeyError as e:
            self.assertEqual(e.args, ('x',))
        else:
            self.fail('KeyError not raised')

    def test_adding_while_iterating_keeps_the_position(self):
        # The position is the item next() returns next; it stays on that
        # item, so an item added before it is not returned.
        tree = self.tree([('b', 2), ('d', 4)])
        self.assertEqual(tree.first(), ('b', 2))
        tree['a'] = 1
        tree['c'] = 3
        self.assertEqual(tree.next(), ('d', 4))
        # past the end, a new item becomes the position
        tree['e'] = 5
        self.assertEqual(tree.next(), ('e', 5))
        self.assertRaises(KeyError, tree.next)

    def test_deleting(self):
        # before any iteration
        tree = self.tree([('a', 1), ('b', 2), ('c', 3), ('d', 4)])
        del tree['a']
        self.assertEqual(self.walk(tree), [('b', 2), ('c', 3), ('d', 4)])
        # the item at the position: the position moves to the next one
        tree.first()
        del tree['c']
        self.assertEqual(tree.next(), ('d', 4))
        # another item: the position stays on its item
        tree['c'] = 3
        tree.first()
        del tree['d']
        self.assertEqual(tree.next(), ('c', 3))
        # the last item at the end of an iteration
        tree['d'] = 4
        self.assertEqual(self.walk(tree)[-1], ('d', 4))
        del tree['d']
        self.assertRaises(KeyError, tree.next)
        self.assertEqual(self.walk(tree), [('b', 2), ('c', 3)])

    def test_clear(self):
        tree = self.tree([('a', 1), ('b', 2)])
        tree.clear()
        self.assertEqual(self.walk(tree), [])

    def test_close_saves_and_unlocks(self):
        tree = self.tree([(('k', '1'), 'v1'), (('k', '2'), 'v2')])
        old = os.umask(0)
        try:
            tree.close()
        finally:
            os.umask(old)
        self.assertFalse(tree.lockfile.locked())
        # group read-write, nothing for others (umask 007 while writing)
        self.assertEqual(stat.S_IMODE(os.stat(self.path).st_mode), 0o660)
        again = self.tree()
        self.assertEqual(self.walk(again), [(('k', '1'), 'v1'),
                                            (('k', '2'), 'v2')])
        # unlocking twice is harmless
        tree.unlock()

    def test_an_unreadable_file_is_set_aside(self):
        # Started over, as Python 2 did with a truncated one, but kept.
        for n, data in enumerate((b'{s\x05\x00\x00\x00ab', b'garbage')):
            with open(self.path, 'wb') as fp:
                fp.write(data)
            tree = self.tree()
            self.assertEqual(len(tree), 0)
            tree['k'] = 'v'
            tree.close()
            bad = sorted(f for f in os.listdir(env.VAR)
                         if f.startswith('btree.bad.'))
            self.assertEqual(len(bad), n + 1)
            with open(os.path.join(env.VAR, bad[-1]), 'rb') as fp:
                self.assertEqual(fp.read(), data)
            self.assertEqual(self.walk(self.tree()), [('k', 'v')])
        log = open(os.path.join(env.VAR, 'logs', 'error')).read()
        self.assertIn('archive file %s cannot be read' % self.path, log)
        self.assertIn('moved to %s' % os.path.join(env.VAR, bad[0]), log)

    def test_a_file_too_big_for_memory_is_set_aside(self):
        tree = self.tree([('k', 'v')])
        tree.close()
        def loads(*args):
            raise MemoryError
        self.patch(self.HD.Storage, 'load_archive_index', loads)
        self.assertEqual(len(self.tree()), 0)
        self.assertEqual(len([f for f in os.listdir(env.VAR)
                              if f.startswith('btree.bad.')]), 1)
        from Mailman.Logging.Syslog import syslog
        syslog.close()
        log = open(os.path.join(env.VAR, 'logs', 'error')).read()
        self.assertIn('archive file %s cannot be read (MemoryError)'
                      % self.path, log)

    def test_a_directory_in_the_way_is_an_error(self):
        os.mkdir(self.path)
        self.assertRaises(IOError, self.tree)



class HyperDatabaseTest(ArchiveTestCase):
    def database(self):
        from Mailman.Archiver import HyperDatabase
        db = HyperDatabase.HyperDatabase(self.mlist.archive_dir(),
                                         self.mlist)
        self.addCleanup(db.close)
        return db

    def test_empty_archive(self):
        db = self.database()
        db.newArchive('2023-January')
        self.assertEqual(db.numArticles('2023-January'), 0)
        self.assertEqual(db.firstdate('2023-January'), 'None')
        self.assertEqual(db.lastdate('2023-January'), 'None')
        self.assertEqual(db.first('2023-January', 'date'), None)
        self.assertEqual(db.next('2023-January', 'date'), None)
        self.assertEqual(db.getOldestArticle('2023-January', 'x'), None)
        self.assertFalse(db.hasArticle('2023-January', 'm@x'))
        db.close()
        self.assertEqual(db.archive_length, {'2023-January': 0})
        self.assertEqual(sorted(os.listdir(os.path.join(
            self.mlist.archive_dir(), 'database'))),
            ['2023-January-article', '2023-January-author',
             '2023-January-date', '2023-January-subject',
             '2023-January-thread'])

    def test_indexes_of_an_archive(self):
        self.archive([post(b'a@example.com', b'First', msgid=b'<m1@x>',
                           date=day(15, 9)),
                      post(b'b@example.com', b'Re: First',
                           msgid=b'<m2@x>', date=day(16),
                           extra=[b'In-Reply-To: <m1@x>']),
                      post(b'c@example.com', b'Other', msgid=b'<m3@x>',
                           date=day(17))])
        db = self.database()
        arch = '2023-January'
        self.assertEqual(db.numArticles(arch), 3)
        self.assertEqual(db.firstdate(arch), 'Sun Jan 15 09:00:00 2023')
        self.assertEqual(db.lastdate(arch), 'Tue Jan 17 10:00:00 2023')
        ids = [db.first(arch, 'author')]
        while ids[-1] is not None:
            ids.append(db.next(arch, 'author'))
        self.assertEqual(ids, ['m1@x', 'm2@x', 'm3@x', None])
        self.assertEqual(db.getOldestArticle(arch, 'FIRST'), 'm1@x')
        self.assertEqual(db.getOldestArticle(arch, 'none such'), None)
        art = db.getArticle(arch, 'm2@x')
        self.assertEqual(art.in_reply_to, 'm1@x')
        # the unpickled article has its list again, and is cached
        self.assertEqual(art._mlist.internal_name(), 'u')
        self.assertTrue(db.getArticle(arch, 'm2@x') is art)
        # the thread index nests the reply under its parent
        keys = []
        msgid = db.first(arch, 'thread')
        while msgid is not None:
            keys.append(msgid)
            msgid = db.next(arch, 'thread')
        self.assertEqual(keys, ['m1@x', 'm2@x', 'm3@x'])
        db.clearIndex(arch, 'thread')
        self.assertEqual(db.first(arch, 'thread'), None)

    def test_an_unreadable_article_is_set_aside(self):
        # The archiver goes on without it, instead of failing on every
        # message, and keeps its pickle.
        arch = '2023-January'
        self.archive([post(b'a@example.com', b'First', msgid=b'<m1@x>',
                           date=day(15)),
                      post(b'b@example.com', b'Second', msgid=b'<m2@x>',
                           date=day(16))])
        from Mailman.Archiver import HyperDatabase
        dbdir = os.path.join(self.mlist.archive_dir(), 'database')
        tree = HyperDatabase.DumbBTree(os.path.join(dbdir, arch + '-article'),
                                       'us-ascii', 'article')
        tree['m1@x'] = b'garbage'
        tree.close()
        self.archive([post(b'c@example.com', b'Re: Both', msgid=b'<m3@x>',
                           date=day(17),
                           extra=[b'References: <m1@x> <m2@x>'])])
        db = self.database()
        self.assertFalse(db.hasArticle(arch, 'm1@x'))
        self.assertRaises(KeyError, db.getArticle, arch, 'm1@x')
        self.assertEqual(db.getArticle(arch, 'm3@x').parentID, 'm2@x')
        bad = [f for f in os.listdir(dbdir)
               if f.startswith(arch + '-article.bad.')]
        self.assertEqual(len(bad), 1)
        with open(os.path.join(dbdir, bad[0]), 'rb') as fp:
            self.assertEqual(fp.read(), b'garbage')
        self.assertIn('archive article m1@x of %s cannot be read' % arch,
                      self.error_log())
        # The thread index holds the others, the reply under its parent.
        thread = self.read(arch, 'thread.html')
        self.assertNotIn(b'000000.html', thread)
        self.assertIn(b'<LI><A HREF="000001.html">Second\n</A>', thread)
        self.assertIn(b'<UL>\n<!--1 01673863200.1-01673949600.2- -->\n'
                      b'<LI><A HREF="000002.html">Both\n</A>', thread)

    def test_clear_index_without_a_clear_method(self):
        # the loop over the keys, for an index object that cannot clear()
        self.archive([post(b'a@example.com', b'One', msgid=b'<m1@x>',
                           date=day(15)),
                      post(b'a@example.com', b'Two', msgid=b'<m2@x>',
                           date=day(16))])
        db = self.database()
        arch = '2023-January'
        db.first(arch, 'thread')

        class NoClear(object):
            def __init__(self, tree):
                self.tree = tree

            def first(self):
                return self.tree.first()

            def next(self):
                return self.tree.next()

            def __delitem__(self, key):
                del self.tree[key]

            def close(self):
                self.tree.close()

        tree = db.threadIndex
        db.threadIndex = NoClear(tree)
        db.clearIndex(arch, 'thread')
        db.threadIndex = tree
        self.assertEqual(len(tree), 0)

    def test_switching_archives_closes_the_indexes(self):
        self.archive([post(b'a@example.com', b'Jan', msgid=b'<m1@x>',
                           date=day(15)),
                      post(b'a@example.com', b'Feb', msgid=b'<m2@x>',
                           date=b'Wed, 15 Feb 2023 10:00:00 +0000')])
        db = self.database()
        self.assertTrue(db.hasArticle('2023-January', 'm1@x'))
        self.assertFalse(db.hasArticle('2023-February', 'm1@x'))
        self.assertTrue(db.hasArticle('2023-February', 'm2@x'))
        self.assertEqual(db.archive_length, {'2023-January': 1})



class PipermailTest(ArchiveTestCase):
    def test_article_without_a_message(self):
        art = self.pipermail.Article()
        self.assertFalse(hasattr(art, 'sequence'))
        art = self.pipermail.Article(self.parse(
            b'Subject: s\nMessage-ID: <k@x>\nX-Keep: yes\n\nbody\n'),
            keepHeaders=['X-Keep', 'X-Missing'])
        self.assertEqual(art.headers, {'X-Keep': 'yes'})
        self.assertEqual(repr(art), "<Article ID = 'k@x'>")
        art.finished_update_article()

    def test_date_too_far_in_the_future_is_not_used(self):
        future = time.strftime('%a, %d %b %Y %H:%M:%S +0000',
                               time.gmtime(time.time() + 30 * 86400))
        art = self.pipermail.Article(self.parse(
            b'Subject: s\nDate: ' + future.encode('ascii') +
            b'\nX-List-Received-Date: Mon, 16 Jan 2023 10:00:00 +0000'
            b'\n\nbody\n'))
        self.assertEqual(art.date, '01673863200')
        self.assertEqual(art.datestr, future)

    def test_date_from_the_unix_from_line(self):
        msg = self.parse(b'Subject: s\n\nbody\n')
        msg.set_unixfrom('From someone@example.com Wed Jan 18 10:00:00 2023')
        art = self.pipermail.Article(msg)
        self.assertEqual(art.date, '01674036000')
        # without a Date: header the date is formatted
        self.assertEqual(art.datestr, 'Wed, 18 Jan 2023 10:00:00 -0000')

    def test_formatter_defaults(self):
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(env.VAR)
        db = self.pipermail.Database()
        self.assertEqual((db.dateIndex, db.authorIndex, db.subjectIndex,
                          db.articleIndex, db.changed), ({},) * 5)
        # Without a base directory T works in the current directory, but
        # the end of __init__ sets basedir to the None it was given.
        # (Mailman always passes one.)
        t = self.pipermail.T(database=db)
        self.assertEqual(t.basedir, None)
        self.assertTrue(t.getstate() is t.__dict__)

    def test_formatter_reload(self):
        base = os.path.join(env.VAR, 'pm')
        t = self.pipermail.T(base, database=self.pipermail.Database())
        self.assertTrue(os.path.isdir(base))
        t.sequence = 42
        t.close()
        again = self.pipermail.T(base, database=self.pipermail.Database())
        self.assertEqual(again.sequence, 42)
        fresh = self.pipermail.T(base, reload=0,
                                 database=self.pipermail.Database())
        self.assertEqual(fresh.sequence, 0)

    def test_unreadable_state_is_set_aside(self):
        base = os.path.join(env.VAR, 'pm')
        t = self.pipermail.T(base, database=self.pipermail.Database())
        t.sequence = 42
        t.close()
        pck = os.path.join(base, 'pipermail.pck')
        with open(pck, 'rb') as fp:
            data = fp.read()
        with open(pck, 'wb') as fp:
            fp.write(data[:-5])
        again = self.pipermail.T(base, database=self.pipermail.Database())
        self.assertEqual(again.sequence, 0)
        bad = [f for f in os.listdir(base)
               if f.startswith('pipermail.pck.bad.')]
        self.assertEqual(len(bad), 1)
        with open(os.path.join(base, bad[0]), 'rb') as fp:
            self.assertEqual(fp.read(), data[:-5])
        self.assertIn('archive file %s cannot be read' % pck,
                      self.error_log())

    def test_no_pickle_module_and_no_bsddb_database(self):
        # The archive's data is read and written by Mailman.Storage only;
        # the database on Python 2's bsddb module was never used.
        self.assertFalse(hasattr(self.pipermail, 'pickle'))
        self.assertFalse(hasattr(self.pipermail, 'BSDDBdatabase'))

    def test_state_too_big_for_memory_is_set_aside(self):
        base = os.path.join(env.VAR, 'pm')
        t = self.pipermail.T(base, database=self.pipermail.Database())
        t.sequence = 42
        t.close()
        def loads(data):
            raise MemoryError
        self.patch(self.pipermail.Storage, 'load_pipermail_state', loads)
        again = self.pipermail.T(base, database=self.pipermail.Database())
        self.assertEqual(again.sequence, 0)
        self.assertEqual(len([f for f in os.listdir(base)
                              if f.startswith('pipermail.pck.bad.')]), 1)
        self.assertIn('archive file %s cannot be read'
                      % os.path.join(base, 'pipermail.pck'),
                      self.error_log())

    def test_formatter_base_dir_under_a_file(self):
        path = os.path.join(env.VAR, 'file')
        open(path, 'w').close()
        try:
            self.pipermail.T(os.path.join(path, 'pm'),
                             database=self.pipermail.Database())
        except OSError as e:
            self.assertEqual(e.errno, errno.ENOTDIR)
        else:
            self.fail('OSError not raised')

    def test_start_and_end_select_messages(self):
        # bin/arch --start=1 --end=2: message numbers count from 0, the
        # skipped ones are not scrubbed, and --end is inclusive.
        from io import BytesIO as StringIO
        msgs = [post(b'a@example.com', b'Msg %d' % i,
                     msgid=b'<m%d@x>' % i, date=day(10 + i))
                for i in range(5)]
        archive = self.HyperArch.HyperArchive(self.mlist)
        archive.processUnixMailbox(StringIO(b''.join(msgs)), 1, 2)
        archive.close()
        self.assertEqual(self.subjects(), ['Msg 1', 'Msg 2'])
        # a start past the end of the mbox archives nothing
        archive = self.HyperArch.HyperArchive(self.mlist)
        archive.processUnixMailbox(StringIO(b''.join(msgs)), 7)
        archive.close()
        self.assertEqual(self.subjects(), ['Msg 1', 'Msg 2'])

    def subjects(self):
        page = self.read('2023-January', 'date.html').decode('ascii')
        return [s for f, s, a in self.entries(page)]

    def test_discarded_message_is_skipped(self):
        # With ARCHIVE_HTML_SANITIZER 0, the scrubber discards a message
        # that is only HTML.
        self.patch(self.mm_cfg, 'ARCHIVE_HTML_SANITIZER', 0)
        self.archive([post(b'a@example.com', b'Plain', msgid=b'<m1@x>',
                           date=day(15)),
                      post(b'a@example.com', b'Html', msgid=b'<m2@x>',
                           date=day(16), body=b'<p>hi</p>',
                           ctype=b'text/html; charset=us-ascii'),
                      post(b'a@example.com', b'After', msgid=b'<m3@x>',
                           date=day(17))])
        self.assertEqual(self.subjects(), ['Plain', 'After'])

    def test_error_in_the_mbox_is_logged_with_the_position(self):
        from io import BytesIO as StringIO
        from Mailman import Mailbox
        msgs = [post(b'a@example.com', b'Msg %d' % i, msgid=b'<e%d@x>' % i,
                     date=day(10 + i)) for i in range(2)]

        def scrub(self, msg):
            if msg['subject'] == 'Msg 1':
                raise RuntimeError('boom')
            return msg
        self.patch(Mailbox.ArchiverMailbox, 'scrub', scrub)
        archive = self.HyperArch.HyperArchive(self.mlist)
        self.assertRaises(RuntimeError, archive.processUnixMailbox,
                          StringIO(b''.join(msgs)))
        archive.close()
        self.assertIn('uncaught archiver exception at filepos: %d'
                      % len(msgs[0]), self.error_log())



class HyperArchTest(ArchiveTestCase):
    def test_sizeof(self):
        path = os.path.join(env.VAR, 'f')
        self.assertEqual(self.HyperArch.sizeof(path, 'en'),
                         'size not available')
        with open(path, 'wb') as fp:
            fp.write(b'x' * 999)
        self.assertEqual(self.HyperArch.sizeof(path, 'en'), ' 999 bytes ')
        with open(path, 'wb') as fp:
            fp.write(b'x' * 2500000)
        self.assertEqual(self.HyperArch.sizeof(path, 'en'), ' 2 MB ')
        # an error other than ENOENT is raised

        def getsize(path):
            raise OSError(errno.EACCES, 'denied')
        self.patch(os.path, 'getsize', getsize)
        self.assertRaises(OSError, self.HyperArch.sizeof, path, 'en')

    def test_quick_maketext_without_a_list(self):
        text = self.HyperArch.quick_maketext(
            'archtocentry.html', {'archive': 'A', 'archivelabel': 'L',
                                  'textlink': 'T'})
        self.assertIn('L', text)

    def list_template(self, lang, data):
        """A template archtocentry.html of the list's own."""
        self.HyperArch._templatefilepathcache.clear()
        self.addCleanup(self.HyperArch._templatefilepathcache.clear)
        os.mkdir(os.path.join(self.mlist.fullpath(), lang))
        tmpl = os.path.join(self.mlist.fullpath(), lang, 'archtocentry.html')
        with open(tmpl, 'wb') as fp:
            fp.write(data)
        return tmpl

    def test_quick_maketext_retries_with_a_text_template(self):
        # A template with 8-bit characters and a text value: the template
        # is read as text in the charset of the pages, and the result
        # holds only characters of that charset.
        self.speak('de')
        self.list_template('de', u'Gr\xfc\xdfe %(archive)s'.encode('utf-8'))
        text = self.HyperArch.quick_maketext(
            'archtocentry.html', {'archive': u'J\xf6rg'}, mlist=self.mlist)
        self.assertEqual(text, u'Gr\xfc\xdfe J\xf6rg')

    def test_broken_template_is_logged(self):
        tmpl = self.list_template('en', b'%(archive)d items')
        text = self.HyperArch.quick_maketext(
            'archtocentry.html', {'archive': 'many'}, mlist=self.mlist)
        # the template is returned as it is
        self.assertEqual(text, '%(archive)d items')
        self.assertIn('broken template: %s' % tmpl, self.error_log())

    def article(self, raw, **kw):
        return self.HyperArch.Article(self.parse(raw), 3, lang='en',
                                      mlist=self.mlist, **kw)

    def test_single_quoted_charset(self):
        art = self.article(
            b"Subject: s\nContent-Type: text/plain; charset=\"'iso-8859-1'\""
            b"\n\nGr\xfc\xdfe\n")
        self.assertEqual(art.body, [u'Gr\xfc\xdfe\n'])

    def test_pickled_article_keeps_only_the_list_name(self):
        art = self.article(b'Subject: s\nMessage-ID: <p@x>\n\nline\n')
        art.prev = art.next = 'x'
        state = art.__getstate__()
        self.assertEqual(state['__listname'], self.mlist.internal_name())
        self.assertFalse('_mlist' in state)
        self.assertFalse('prev' in state or 'next' in state)
        self.assertEqual(state['body'], [])
        again = pickle.loads(pickle.dumps(art))
        self.assertEqual(again._mlist.internal_name(),
                         self.mlist.internal_name())
        self.assertEqual(again.msgid, 'p@x')
        # without a list
        art._mlist = None
        self.assertEqual(art.__getstate__()['__listname'], None)
        del art._mlist
        self.assertEqual(art.__getstate__()['__listname'], None)

    def test_article_pickled_before_i18n(self):
        # An article of an old archive, pickled before Mailman 2.1 added
        # _lang, cenc and decoded and kept a reference to the list.
        art = self.article(b'Subject: s\nMessage-ID: <o@x>\n\nline\n')
        for key in ('_lang', 'cenc', 'decoded', '_mlist'):
            delattr(art, key)
        old = pickle.loads(pickle.dumps(art))
        self.assertEqual(old._lang, self.mm_cfg.DEFAULT_SERVER_LANGUAGE)
        self.assertEqual(old.cenc, None)
        self.assertEqual(old.decoded, {})
        self.assertFalse(hasattr(old, '_mlist'))
        self.assertEqual(old.msgid, 'o@x')
        old.setListIfUnset(self.mlist)
        self.assertTrue(old._mlist is self.mlist)
        # with a list but no _lang: the language of the list
        self.speak('de')
        self.mlist.Save()
        art._mlist = self.mlist
        old = pickle.loads(pickle.dumps(art))
        self.assertEqual(old._lang, 'de')
        self.assertEqual(old._mlist.internal_name(), 'u')
        listed = old._mlist
        old.setListIfUnset(None)
        self.assertTrue(old._mlist is listed)

    def test_pickled_article_of_a_removed_list(self):
        class Gone:
            def internal_name(self):
                return 'gone'
        art = self.article(b'Subject: s\nMessage-ID: <o@x>\n\nline\n')
        art._mlist = Gone()
        old = pickle.loads(pickle.dumps(art))
        self.assertEqual(old._mlist, None)
        self.assertIn('error opening list: gone', self.error_log())

    def test_text_form_of_an_article_without_sender_or_date(self):
        art = self.article(b'Subject: s\n\nline\n')
        art.email = art.datestr = art.fromdate = ''
        text = art.as_text()
        lines = text.split('\n')
        self.assertTrue(lines[0].startswith('From bogus@does.not.exist.com  '))
        self.assertEqual(lines[1], 'From: bogus@does.not.exist.com ()')
        self.assertTrue(lines[2].startswith('Date: '))
        self.assertNotEqual(lines[2], 'Date: ')

    def test_volume_names(self):
        archive = self.HyperArch.HyperArchive(self.mlist)
        self.addCleanup(archive.close)
        names = []
        for period in ('year', 'quarter', 'month', 'week', 'day'):
            archive.ARCHIVE_PERIOD = period
            for month in (1, 5, 8, 11):
                date = time.mktime((2023, month, 17, 12, 0, 0, 0, 1, -1))
                names.append(archive.dateToVolName(date))
        self.assertEqual(names, [
            '2023', '2023', '2023', '2023',
            '2023q1', '2023q2', '2023q3', '2023q4',
            '2023-January', '2023-May', '2023-August', '2023-November',
            'Week-of-Mon-20230116', 'Week-of-Mon-20230515',
            'Week-of-Mon-20230814', 'Week-of-Mon-20231113',
            '20230117', '20230517', '20230817', '20231117'])
        self.assertEqual(
            [archive.volNameToDesc(n) for n in names[3::4]],
            ['2023', 'Fourth quarter 2023', 'November 2023',
             'The Week Of Monday 13 November 2023', '17 November 2023'])
        self.assertRaises(ValueError, archive.volNameToDesc, '2023-Smarch')
        self.assertRaises(ValueError, archive.volNameToDesc, 'junk')

    def test_volume_dates(self):
        archive = self.HyperArch.HyperArchive(self.mlist)
        self.addCleanup(archive.close)

        def date(name):
            when = archive.volNameToDate(name)
            return when and time.strftime('%Y-%m-%d',
                                          time.localtime(when))
        # The day of a week or day volume is not used: only the year and
        # the month are (sortarchives() sorts those volumes by name).
        self.assertEqual(
            [date(n) for n in ('2023', '2023q3', '2023-August',
                               'Week-of-Mon-20230814', '20230817')],
            ['2023-01-01', '2023-07-01', '2023-08-01', '2023-08-01',
             '2023-08-01'])
        # an unknown month name counts as January; junk is 0
        self.assertEqual(date('2023-Smarch'), '2023-01-01')
        self.assertEqual(archive.volNameToDate('junk'), 0.0)

        def overflow(t):
            raise OverflowError
        self.patch(time, 'mktime', overflow)
        self.assertEqual(archive.volNameToDate('2023'), 0.0)

    def test_volumes_are_sorted_newest_first(self):
        archive = self.HyperArch.HyperArchive(self.mlist)
        self.addCleanup(archive.close)
        archive.ARCHIVE_PERIOD = 'quarter'
        archive.archives = ['2022q4', '2023q2', '2023q1', '2023q2']
        archive.sortarchives()
        self.assertEqual(archive.archives,
                         ['2023q2', '2023q2', '2023q1', '2022q4'])
        archive.ARCHIVE_PERIOD = 'day'
        archive.archives = ['20230102', '20221231', '20230101']
        archive.sortarchives()
        self.assertEqual(archive.archives,
                         ['20230102', '20230101', '20221231'])

    def test_gzipped_text_volumes(self):
        # GZIP_ARCHIVE_TXT_FILES: each update appends the new text to
        # <volume>.txt.gz and removes <volume>.txt; the table of contents
        # links to the .txt.gz file.
        self.patch(self.HyperArch, 'gzip', gzip)
        self.archive([post(b'a@example.com', b'One', date=day(15))])
        names = os.listdir(self.mlist.archive_dir())
        self.assertIn('2023-January.txt.gz', names)
        self.assertNotIn('2023-January.txt', names)
        self.assertNotIn('2023-January.old.txt.gz', names)
        self.archive([post(b'a@example.com', b'Two', date=day(16))])
        fp = gzip.open(os.path.join(self.mlist.archive_dir(),
                                    '2023-January.txt.gz'))
        text = fp.read()
        fp.close()
        self.assertEqual(text.count(b'\nSubject: '), 2)
        self.assertTrue(text.index(b'One') < text.index(b'Two'))
        toc = self.read('index.html')
        self.assertIn(b'<A href="2023-January.txt.gz">[ Gzip\'d Text', toc)
        self.assertNotIn('2023-January.txt', os.listdir(
            self.mlist.archive_dir()))

    def test_gzip_without_a_text_file_does_nothing(self):
        self.patch(self.HyperArch, 'gzip', gzip)
        self.archive([post(b'a@example.com', b'One', date=day(15))])
        gz = os.path.join(self.mlist.archive_dir(), '2023-January.txt.gz')
        before = os.stat(gz).st_size
        archive = self.HyperArch.HyperArchive(self.mlist)
        self.addCleanup(archive.close)
        archive.update_archive('2023-January')
        self.assertEqual(os.stat(gz).st_size, before)

    def test_table_of_contents_without_a_text_volume(self):
        self.archive([post(b'a@example.com', b'One', date=day(15))])
        os.unlink(os.path.join(self.mlist.archive_dir(),
                               '2023-January.txt'))
        archive = self.HyperArch.HyperArchive(self.mlist)
        self.addCleanup(archive.close)
        entry = archive.html_TOC_entry('2023-January')
        self.assertNotIn('Text', entry)
        self.assertIn('January 2023', entry)

    def test_table_of_contents_with_a_public_mbox(self):
        self.archive([post(b'a@example.com', b'One', date=day(15))])
        archive = self.HyperArch.HyperArchive(self.mlist)
        self.addCleanup(archive.close)
        self.assertNotIn('Download the full raw archive', archive.html_TOC())
        self.patch(self.mm_cfg, 'PUBLIC_MBOX', 1)
        toc = archive.html_TOC()
        self.assertIn('../u.mbox/u.mbox', toc)
        self.assertIn('size not available', toc)

    def test_index_head_without_a_charset(self):
        archive = self.HyperArch.HyperArchive(self.mlist)
        self.addCleanup(archive.close)
        self.archive([post(b'a@example.com', b'One', date=day(15))])
        archive.charset = None
        archive.archive = '2023-January'
        archive.type = 'Date'
        archive.firstdate = archive.lastdate = archive.archivedate = 'x'
        archive.size = 1
        self.assertNotIn('<META http-equiv', archive.html_head())

    def test_non_ascii_author_is_not_obscured(self):
        # write_index_entry replaces "@" with " at " in the author; a text
        # author with non-ASCII characters and a translation of " at " with
        # 8-bit bytes cannot be combined, and the author is left as it is.
        self.speak('de')
        archive = self.HyperArch.HyperArchive(self.mlist)
        self.addCleanup(archive.close)
        art = self.article(b'Subject: s\nMessage-ID: <n@x>\n\nline\n')
        art.filename = '000003.html'
        art.decoded['author'] = u'J\xf6rg@example.com'
        self.patch(self.HyperArch, '_', lambda s: ' \xe4t ')
        from io import StringIO
        out = StringIO()
        self.patch(sys, 'stdout', out)
        archive.write_index_entry(art)
        self.assertIn('<I>J\xf6rg@example.com\n</I>', out.getvalue())

    def body_html(self, body, **attrs):
        archive = self.HyperArch.HyperArchive(self.mlist)
        self.addCleanup(archive.close)
        for name, value in attrs.items():
            setattr(archive, name, value)
        art = self.article(b'Subject: s\nMessage-ID: <b@x>\n\n' + body)
        return archive.format_article(art).html_body

    def test_html_directive_changes_nothing(self):
        # ALLOWHTML is on, but __processbody_HTML() only marks the lines
        # of a copy of the body, so the <HTML> and </HTML> lines and the
        # lines between them are escaped like all others.
        html = self.body_html(b'before <b>\n<html>\n<b>bold</b>\n</HTML>\n'
                              b'after <i>\n')
        self.assertEqual(html, ['<PRE>', 'before &lt;b&gt;\n',
                                '&lt;html&gt;\n',
                                '&lt;b&gt;bold&lt;/b&gt;\n',
                                '&lt;/HTML&gt;\n', 'after &lt;i&gt;\n',
                                '</PRE>'])
        html = self.body_html(b'<HTML>\n<b>x</b>\n')
        self.assertEqual(html, ['<PRE>', '&lt;HTML&gt;\n',
                                '&lt;b&gt;x&lt;/b&gt;\n', '</PRE>'])

    def test_showhtml_formatting(self):
        body = b'text\n> quoted\n> more\n indented\n'
        self.assertEqual(self.body_html(body, SHOWHTML=1), [
            'text\n', '<BR>&gt;<i> quoted\n</I><BR>',
            '&gt;<i> more\n</I><BR>', '<P> indented\n'])
        self.assertEqual(self.body_html(body, SHOWHTML=1, SHOWBR=1), [
            'text\n<BR>', '<BR>&gt;<i> quoted\n</I><BR><BR>',
            '&gt;<i> more\n</I><BR><BR>', ' indented\n<BR>'])

    def test_missing_article_file_is_rewritten(self):
        # Adding an article rewrites its neighbour's page for the "next"
        # link; a neighbour page that is gone is written again, with an
        # empty body.
        self.archive([post(b'a@example.com', b'One', msgid=b'<m1@x>',
                           date=day(15), body=b'first body\n')])
        page = os.path.join(self.mlist.archive_dir(), '2023-January',
                            '000000.html')
        os.unlink(page)
        self.archive([post(b'a@example.com', b'Two', msgid=b'<m2@x>',
                           date=day(16))])
        text = self.read('2023-January', '000000.html')
        self.assertIn(b'000001.html', text)
        self.assertNotIn(b'first body', text)
        # other errors are raised (the neighbour of the next one is #1)
        page = os.path.join(self.mlist.archive_dir(), '2023-January',
                            '000001.html')
        os.unlink(page)
        os.mkdir(page)
        self.assertRaises(IOError, self.archive, [
            post(b'a@example.com', b'Three', msgid=b'<m3@x>',
                 date=day(17))])



class ArchiverSettingsTest(ArchiveTestCase):
    """Mailman/Archiver/Archiver.py, the list's side of archiving."""

    def message(self, subject='Hello'):
        return self.parse(post(b'a@example.com', subject.encode('ascii'),
                               msgid=b'<s@x>', date=day(15)))

    def html_volumes(self):
        return [n for n in os.listdir(self.mlist.archive_dir())
                if n.startswith('2023')]

    def mbox(self):
        path = self.mlist.ArchiveFileName()
        return os.path.exists(path) and open(path).read() or ''

    def test_archiving_off(self):
        self.patch(self.mm_cfg, 'ARCHIVE_TO_MBOX', -1)
        self.mlist.ArchiveMail(self.message())
        self.assertEqual(self.mbox(), '')
        self.assertEqual(self.html_volumes(), [])

    def test_mbox_only(self):
        self.patch(self.mm_cfg, 'ARCHIVE_TO_MBOX', 1)
        self.mlist.ArchiveMail(self.message())
        self.assertIn('Subject: Hello', self.mbox())
        self.assertEqual(self.html_volumes(), [])

    def test_html_only(self):
        self.patch(self.mm_cfg, 'ARCHIVE_TO_MBOX', 0)
        self.mlist.ArchiveMail(self.message())
        self.assertEqual(self.mbox(), '')
        self.assertEqual(sorted(self.html_volumes()),
                         ['2023-January', '2023-January.txt'])

    def test_unwritable_mbox_is_logged_and_raised(self):
        path = self.mlist.ArchiveFileName()
        os.mkdir(path)
        self.assertRaises(IOError, self.mlist.ArchiveMail, self.message())
        self.assertIn('Archive file access failure:\n\t%s' % path,
                      self.error_log())

    def test_external_archivers(self):
        out = os.path.join(env.VAR, 'ext')
        self.patch(self.mm_cfg, 'PUBLIC_EXTERNAL_ARCHIVER',
                   'cat > %s-pub-%%(listname)s-%%(hostname)s' % out)
        self.patch(self.mm_cfg, 'PRIVATE_EXTERNAL_ARCHIVER',
                   'cat > %s-priv-%%(listname)s; exit 3' % out)
        self.mlist.ArchiveMail(self.message('Public'))
        with open('%s-pub-u-%s' % (out, self.mlist.host_name)) as fp:
            self.assertIn('Subject: Public', fp.read())
        self.mlist.archive_private = 1
        self.mlist.ArchiveMail(self.message('Private'))
        with open('%s-priv-u' % out) as fp:
            self.assertIn('Subject: Private', fp.read())
        self.assertIn('external archiver non-zero exit status: 3',
                      self.error_log())
        # the internal archiver was not used; the mbox was still written
        self.assertEqual(self.html_volumes(), [])
        self.assertEqual(self.mbox().count('\nSubject: '), 2)

    def test_public_archive_url(self):
        self.patch(self.mm_cfg, 'PUBLIC_ARCHIVE_URL',
                   'http://%(hostname)s/arch/%(listname)s')
        url = self.mlist.GetBaseArchiveURL()
        self.assertTrue(url.endswith('/arch/u/'), url)
        self.mlist.archive_private = 1
        self.assertTrue(self.mlist.GetBaseArchiveURL().endswith(
            '/private/u/'))

    def test_archive_links(self):
        from Mailman import Site
        pubdir = Site.get_archpath('u', public=True)
        self.mlist.CheckHTMLArchiveDir()
        self.assertTrue(os.path.islink(pubdir))
        self.assertFalse(os.path.lexists(pubdir + '.mbox'))
        self.patch(self.mm_cfg, 'PUBLIC_MBOX', 1)
        self.mlist.CheckHTMLArchiveDir()
        self.assertEqual(os.readlink(pubdir + '.mbox'),
                         self.mlist.archive_dir() + '.mbox')
        self.mlist.archive_private = 1
        self.mlist.CheckHTMLArchiveDir()
        self.assertFalse(os.path.lexists(pubdir))
        self.assertFalse(os.path.lexists(pubdir + '.mbox'))
        # archiving off: nothing is checked
        self.mlist.archive_private = 0
        self.patch(self.mm_cfg, 'ARCHIVE_TO_MBOX', -1)
        self.mlist.CheckHTMLArchiveDir()
        self.assertFalse(os.path.lexists(pubdir))

    def test_link_errors_are_raised(self):
        Archiver = sys.modules['Mailman.Archiver.Archiver']
        where = os.path.join(env.VAR, 'nodir', 'link')
        try:
            Archiver.makelink('/x', where)
        except OSError as e:
            self.assertEqual(e.errno, errno.ENOENT)
        else:
            self.fail('OSError not raised')
        os.mkdir(os.path.join(env.VAR, 'adir'))
        self.assertRaises(OSError, Archiver.breaklink,
                          os.path.join(env.VAR, 'adir'))
        # an existing link and a missing one are fine
        Archiver.makelink('/x', os.path.join(env.VAR, 'l'))
        Archiver.makelink('/x', os.path.join(env.VAR, 'l'))
        Archiver.breaklink(os.path.join(env.VAR, 'l'))
        Archiver.breaklink(os.path.join(env.VAR, 'l'))


SNAPSHOTS = ('2.1.3', '2.1.5', '2.1.9', '2.1.14', '2.1.20', '2.1.29',
             '2.1.33', '2.1.39')
# The language of the lists of the snapshots with archives.
SNAPSHOT_LANGUAGES = {'priv': 'en', 'rich': 'de', 'russian': 'ru'}



class Python2ArchiveTest(ArchiveTestCase):
    """The archives that Mailman 2.1 wrote on Python 2 (those of the
    upgrade snapshots, tests/fixtures/upgrade) are read and continued."""

    def unpack(self, release, listname):
        """Make the list listname and put the snapshot's archive of it
        in its place; return the archive's state (pipermail.pck)."""
        from Mailman import Storage
        self.mlist = self.reopen_list(self.make_list(listname))
        self.speak(SNAPSHOT_LANGUAGES[listname])
        prefix = 'archives/private/%s/' % listname
        path = os.path.join(env.SRC, 'tests', 'fixtures', 'upgrade',
                            release + '.tar.gz')
        base = self.mlist.archive_dir()
        with tarfile.open(path, 'r:gz') as tar:
            for member in tar.getmembers():
                if not member.name.startswith(prefix) or not member.isfile():
                    continue
                dest = os.path.join(base, member.name[len(prefix):])
                if not os.path.isdir(os.path.dirname(dest)):
                    os.makedirs(os.path.dirname(dest))
                with open(dest, 'wb') as fp:
                    fp.write(tar.extractfile(member).read())
        with open(os.path.join(base, 'pipermail.pck'), 'rb') as fp:
            return Storage.load_pipermail_state(fp)

    def pages(self):
        """What the archive's pages show: all of a page of March, the
        entries of an index of April and the text of an article of it."""
        found = {}
        for volume in ('2004-March', '2004-April'):
            for name in os.listdir(os.path.join(self.mlist.archive_dir(),
                                                volume)):
                page = self.read(volume, name)
                if volume == '2004-March':
                    found[volume + '/' + name] = page
                elif name[0].isdigit():
                    # (Every rewrite of a page adds an empty line.)
                    found[name] = page.split(b'<!--beginarticle-->')[1].split(
                        b'<!--endarticle-->')[0].rstrip(b'\n')
                else:
                    found[name] = [entry.split(b'</I>')[0] for entry
                                   in page.split(b'<LI><A HREF="')[1:]]
        return found

    def walk(self, db, archive, index):
        found = [db.first(archive, index)]
        while found[-1] is not None:
            found.append(db.next(archive, index))
        return found[:-1]

    def test_snapshot_archives_are_read(self):
        from Mailman.Archiver import HyperDatabase
        for release in SNAPSHOTS:
            for listname in sorted(SNAPSHOT_LANGUAGES):
                with self.subTest(release=release, listname=listname):
                    # A fresh var/ for each.
                    self.tearDown()
                    self.setUp()
                    state = self.unpack(release, listname)
                    self.assertEqual(sorted(state['archives']),
                                     ['2004-April', '2004-March'])
                    db = HyperDatabase.HyperDatabase(
                        self.mlist.archive_dir(), self.mlist)
                    try:
                        for archive in state['archives']:
                            msgids = self.walk(db, archive, 'date')
                            self.assertEqual(len(msgids),
                                             db.numArticles(archive))
                            for index in ('author', 'subject', 'thread'):
                                self.assertEqual(
                                    sorted(self.walk(db, archive, index)),
                                    sorted(msgids))
                            for msgid in msgids:
                                art = db.getArticle(archive, msgid)
                                self.assertEqual(art.msgid, msgid)
                                self.assertEqual(
                                    art._mlist.internal_name(), listname)
                                self.assertIsInstance(art.decoded, dict)
                    finally:
                        db.close()
                    self.assertFalse(os.path.exists(os.path.join(
                        env.VAR, 'logs', 'error')))

    def test_snapshot_archives_are_continued(self):
        # A reply to the first article of April, archived next to the
        # articles Python 2 archived: the pages of the volume list them
        # all, the reply under its parent.
        from Mailman.Archiver import HyperDatabase
        for release in SNAPSHOTS:
            for listname in sorted(SNAPSHOT_LANGUAGES):
                with self.subTest(release=release, listname=listname):
                    # A fresh var/ for each.
                    self.tearDown()
                    self.setUp()
                    state = self.unpack(release, listname)
                    pages = self.pages()
                    db = HyperDatabase.HyperDatabase(
                        self.mlist.archive_dir(), self.mlist)
                    try:
                        old = self.walk(db, '2004-April', 'date')
                        parent = old[0]
                    finally:
                        db.close()
                    self.archive([post(
                        b'new@example.com', b'Re: continued',
                        msgid=b'<new-%s@x>' % listname.encode(),
                        date=b'Fri, 30 Apr 2004 12:00:00 +0000',
                        extra=[b'In-Reply-To: <%s>' % parent.encode()])],
                        lang=SNAPSHOT_LANGUAGES[listname])
                    page = self.read('2004-April', 'date.html')
                    # (The Russian template has no line breaks.)
                    entries = re.findall(br'<LI><A HREF="(\d+\.html)"', page)
                    self.assertEqual(len(entries), len(old) + 1)
                    new = '%06d.html' % state['sequence']
                    self.assertEqual(entries[-1], new.encode())
                    thread = self.read('2004-April', 'thread.html')
                    self.assertIn(b'<UL>\n<!--1 ', thread)
                    # The pages are those that Python 2 wrote, with the
                    # new article: the entries of every index in their
                    # order, the text of every article, and all of the
                    # volume that got no message.
                    now = self.pages()
                    self.assertNotIn(new, pages)
                    del now[new]
                    for name, entries in now.items():
                        if type(entries) is list:
                            now[name] = [e for e in entries
                                         if not e.startswith(new.encode())]
                            self.assertEqual(len(now[name]),
                                             len(entries) - 1)
                    from Mailman import Storage, Utils
                    charset = Utils.GetCharSet(SNAPSHOT_LANGUAGES[listname])
                    self.assertEqual(sorted(now), sorted(pages))
                    recoded = []
                    for name, was in pages.items():
                        try:
                            for part in was if type(was) is list else [was]:
                                if '/' not in name:
                                    part.decode(charset)
                        except UnicodeDecodeError:
                            # Pages in the charset of the language, which
                            # is UTF-8 now (KOI8-R of the Russian list,
                            # UTF-8 since 2.1.19; ISO-8859-1 of the
                            # German one): the entries are written anew
                            # in UTF-8, and so is the text of an article
                            # whose page is rewritten, read in the
                            # charset that page declares.  2.1.3 kept
                            # that text in the database (html_body),
                            # where the bytes of the Russian list are not
                            # text in its charset: they become character
                            # references, as with Python 2.
                            oldcs = ('koi8-r' if listname == 'russian'
                                   else Storage.py2_charset(
                                       SNAPSHOT_LANGUAGES[listname], None))
                            if type(was) is list:
                                self.assertEqual([e[:11] for e in now[name]],
                                                 [e[:11] for e in was], name)
                            elif release == '2.1.3' and oldcs == 'koi8-r':
                                self.assertIn(b'&#240;&#207;', now[name])
                            else:
                                recoded.append(name)
                                self.assertEqual(
                                    now[name],
                                    was.decode(oldcs).encode(charset),
                                    name)
                            continue
                        self.assertEqual(now[name], was, name)
                    self.assertEqual(
                        bool(recoded),
                        listname == 'rich'
                        or listname == 'russian'
                        and release in ('2.1.5', '2.1.9', '2.1.14'))
                    db = HyperDatabase.HyperDatabase(
                        self.mlist.archive_dir(), self.mlist)
                    try:
                        art = db.getArticle('2004-April',
                                            'new-%s@x' % listname)
                        self.assertEqual(art.parentID, parent)
                        self.assertEqual(
                            len(self.walk(db, '2004-April', 'thread')),
                            len(old) + 1)
                    finally:
                        db.close()



class ArchiveDatabaseTest(ArchiveTestCase):
    """The files the archiver writes, and the conversion of the archives
    that Python 2 wrote."""

    unpack = Python2ArchiveTest.unpack
    walk = Python2ArchiveTest.walk

    def assertCurrent(self):
        """Every file of the archive's database is a protocol 4 pickle
        that says its version, the articles in it too."""
        from Mailman import Storage
        base = self.mlist.archive_dir()
        dbdir = os.path.join(base, 'database')
        paths = [os.path.join(dbdir, name) for name in os.listdir(dbdir)
                 if not name.endswith('.lock')]
        self.assertEqual(len(paths) % 5, 0, paths)
        for path in paths + [os.path.join(base, 'pipermail.pck')]:
            with open(path, 'rb') as fp:
                data = fp.read()
            self.assertEqual(data[:2], b'\x80\x04', path)
            self.assertEqual(Storage.archive_version(io.BytesIO(data)), 1,
                             path)
            if not path.endswith('-article'):
                continue
            articles = Storage.load_archive_index(io.BytesIO(data),
                                                  'us-ascii', 'article')
            for pickled in articles.values():
                self.assertEqual(pickled[:2], b'\x80\x04', path)
                state = Storage.loads_pickle(pickled).state
                self.assertEqual(list(bytes_in(state)), [], path)

    def listing(self):
        """The message ids of every index of the archive, in its order,
        and the author and subject of every article."""
        from Mailman.Archiver import HyperDatabase
        db = HyperDatabase.HyperDatabase(self.mlist.archive_dir(),
                                         self.mlist)
        found = {}
        try:
            for archive in ('2004-March', '2004-April'):
                for index in ('date', 'author', 'subject', 'thread'):
                    found[archive, index] = self.walk(db, archive, index)
                for msgid in found[archive, 'date']:
                    art = db.getArticle(archive, msgid)
                    found[msgid] = (art.author, art.subject, art.decoded,
                                    art.threadKey, art.sequence)
        finally:
            db.close()
        return found

    def open_archive(self):
        self.HyperArch.HyperArchive(self.mlist).close()

    def test_new_archive(self):
        from Mailman import Storage
        self.archive([
            post(JOERG_MUELLER_B64 + b' <a@example.com>',
                 b'Gr\xc3\xbc\xc3\x9fe',
                 body=b'J\xf6rg\n', msgid=b'<1@x>', date=day(15),
                 ctype=b'text/plain; charset=iso-8859-1', cte=b'8bit'),
            post(b'b@example.com', b'Re: Gr\xc3\xbc\xc3\x9fe',
                 msgid=b'<2@x>',
                 date=day(16), extra=[b'In-Reply-To: <1@x>'])], lang='de')
        self.assertCurrent()
        with open(os.path.join(self.mlist.archive_dir(), 'database',
                               '2023-January-article'), 'rb') as fp:
            articles = Storage.load_archive_index(fp, 'iso-8859-1',
                                                  'article')
        self.assertEqual(Storage.loads_article(articles['1@x'], 'us-ascii'),
                         ARTICLE_1)
        self.assertFalse(os.path.exists(os.path.join(
            env.VAR, 'logs', 'error')))

    def test_archive_of_python2_is_converted_when_opened(self):
        for release in SNAPSHOTS:
            for listname in sorted(SNAPSHOT_LANGUAGES):
                with self.subTest(release=release, listname=listname):
                    # A fresh var/ for each.
                    self.tearDown()
                    self.setUp()
                    state = self.unpack(release, listname)
                    self.open_archive()
                    self.assertCurrent()
                    found = self.listing()
                    self.assertEqual(
                        sum(len(found[a, 'date']) for a in state['archives']),
                        state['sequence'])
                    self.assertFalse(os.path.exists(os.path.join(
                        env.VAR, 'logs', 'error')))

    def test_archive_of_mailman2_python3_is_converted_when_opened(self):
        # tests/fixtures/mailman2-python3: indexes of Python 3's
        # marshal, articles of Python 3's pickle, every string a str.
        from Mailman import Storage
        from Mailman.Archiver import HyperDatabase
        fixtures = os.path.join(env.SRC, 'tests', 'fixtures',
                                'mailman2-python3')
        for port in MM2PY3_SNAPSHOTS:
            with self.subTest(port=port):
                self.tearDown()
                self.setUp()
                self.mlist = self.reopen_list(self.make_list('deutsch'))
                self.speak('de')
                dbdir = os.path.join(self.mlist.archive_dir(), 'database')
                os.makedirs(dbdir)
                theirs = {}
                for index in Storage.ARCHIVE_INDEXES:
                    name = '2026-November-' + index
                    shutil.copy(os.path.join(fixtures, port + '-' + name),
                                os.path.join(dbdir, name))
                    with open(os.path.join(dbdir, name), 'rb') as fp:
                        self.assertEqual(fp.read(1), b'\xfb')
                        fp.seek(0)
                        theirs[index] = Storage.load_archive_index(
                            fp, 'utf-8', index)
                self.open_archive()
                self.assertCurrent()
                self.assertEqual(sorted(os.listdir(dbdir)),
                                 sorted('2026-November-' + index for index
                                        in Storage.ARCHIVE_INDEXES))
                db = HyperDatabase.HyperDatabase(self.mlist.archive_dir(),
                                                 self.mlist)
                try:
                    for index in ('date', 'author', 'subject', 'thread'):
                        self.assertEqual(
                            self.walk(db, '2026-November', index),
                            [theirs[index][key]
                             for key in sorted(theirs[index])])
                    for msgid, pickled in theirs['article'].items():
                        art = db.getArticle('2026-November', msgid)
                        # the str they stored, not decoded once more
                        stored = plain_load(pickled).__dict__
                        for name in ('author', 'subject', 'email', 'msgid',
                                     'decoded', 'threadKey', 'sequence',
                                     'body', 'headers'):
                            self.assertEqual(getattr(art, name),
                                             stored[name], name)
                finally:
                    db.close()
                self.assertFalse(os.path.exists(os.path.join(
                    env.VAR, 'logs', 'error')))

    def test_converted_archive_is_not_converted_again(self):
        self.unpack('2.1.39', 'rich')
        self.open_archive()
        def convert(db):
            raise AssertionError('converted again')
        from Mailman.Archiver import HyperDatabase
        self.patch(HyperDatabase.HyperDatabase, 'convert', convert)
        self.open_archive()

    def tree(self):
        """Every file of the archive but its database: path -> bytes."""
        base = self.mlist.archive_dir()
        found = {}
        for top, dirs, files in os.walk(base):
            if top == base and 'database' in dirs:
                dirs.remove('database')
            for name in files:
                path = os.path.join(top, name)
                with open(path, 'rb') as fp:
                    found[os.path.relpath(path, base)] = fp.read()
        return found

    def state(self):
        from Mailman import Storage
        with open(os.path.join(self.mlist.archive_dir(), 'pipermail.pck'),
                  'rb') as fp:
            return Storage.load_pipermail_state(fp)

    def test_conversion_interrupted_at_any_save_is_finished(self):
        # The conversion itself, stopped at each file it writes: the
        # archive opened next is the one of a conversion that ran
        # through.
        save = self.pipermail.save
        for release in SNAPSHOTS:
            for listname in sorted(SNAPSHOT_LANGUAGES):
                with self.subTest(release=release, listname=listname):
                    self.tearDown()
                    self.setUp()
                    self.unpack(release, listname)
                    saved = []
                    def counting(path, data):
                        saved.append(path)
                        save(path, data)
                    self.patch(self.pipermail, 'save', counting)
                    self.open_archive()
                    self.pipermail.save = save
                    self.assertEqual(len(saved), 11, saved)
                    self.assertTrue(saved[-1].endswith('pipermail.pck'))
                    whole = self.listing(), self.state(), self.tree()
                    for n in range(1, len(saved) + 1):
                        self.tearDown()
                        self.setUp()
                        self.unpack(release, listname)
                        calls = []
                        def failing(path, data):
                            calls.append(path)
                            if len(calls) == n:
                                raise OSError(errno.ENOSPC, 'interrupted')
                            save(path, data)
                        self.patch(self.pipermail, 'save', failing)
                        with self.assertRaises(OSError):
                            self.open_archive()
                        self.pipermail.save = save
                        # The process is gone, and its locks with it.
                        dbdir = os.path.join(self.mlist.archive_dir(),
                                             'database')
                        for name in os.listdir(dbdir):
                            if '.lock' in name:
                                os.remove(os.path.join(dbdir, name))
                        self.open_archive()
                        self.assertCurrent()
                        self.assertEqual(
                            (self.listing(), self.state(), self.tree()),
                            whole, n)
                    self.assertFalse(os.path.exists(os.path.join(
                        env.VAR, 'logs', 'error')))

    def test_legacy_volume_in_a_converted_archive_is_converted(self):
        # A volume's database files restored from a backup of Python 2,
        # next to a pipermail.pck that has its version: opening the
        # volume converts all of it, the articles too.
        for release in ('2.1.3', '2.1.39'):
            for listname in sorted(SNAPSHOT_LANGUAGES):
                with self.subTest(release=release, listname=listname):
                    self.tearDown()
                    self.setUp()
                    self.unpack(release, listname)
                    dbdir = os.path.join(self.mlist.archive_dir(),
                                         'database')
                    legacy = {}
                    for name in os.listdir(dbdir):
                        if name.startswith('2004-March-'):
                            with open(os.path.join(dbdir, name), 'rb') as fp:
                                legacy[name] = fp.read()
                    self.assertEqual(len(legacy), 5)
                    self.open_archive()
                    whole = self.listing()
                    for name, data in legacy.items():
                        with open(os.path.join(dbdir, name), 'wb') as fp:
                            fp.write(data)
                    def convert(db):
                        raise AssertionError('the whole archive converted')
                    from Mailman.Archiver import HyperDatabase
                    self.patch(HyperDatabase.HyperDatabase, 'convert',
                               convert)
                    # A message for the other volume; the pages of both
                    # are written.
                    self.archive([post(
                        b'new@example.com', b'new', msgid=b'<new@x>',
                        date=b'Fri, 30 Apr 2004 12:00:00 +0000')],
                        lang=SNAPSHOT_LANGUAGES[listname])
                    db = HyperDatabase.HyperDatabase(
                        self.mlist.archive_dir(), self.mlist)
                    try:
                        self.assertEqual(db.numArticles('2004-March'),
                                         len(whole['2004-March', 'date']))
                    finally:
                        db.close()
                    self.assertCurrent()
                    now = self.listing()
                    for key in whole:
                        if key[0] != '2004-April' and key != 'new@x':
                            self.assertEqual(now[key], whole[key], key)

    def test_unreadable_state_of_an_archive_with_articles_is_an_error(self):
        from Mailman import Storage
        self.archive([post(b'a@example.com', b'one', msgid=b'<1@x>',
                           date=day(15))])
        before = self.tree()
        self.assertIn(os.path.join('2023-January', '000000.html'), before)
        pck = os.path.join(self.mlist.archive_dir(), 'pipermail.pck')
        with open(pck, 'wb') as fp:
            fp.write(b'garbage\n')
        before['pipermail.pck'] = b'garbage\n'
        with self.assertRaises(Storage.CorruptDataError) as cm:
            self.archive([post(b'b@example.com', b'two', msgid=b'<2@x>',
                               date=day(16))])
        self.assertIn(pck, str(cm.exception))
        self.assertEqual(self.tree(), before)

    def test_message_for_an_archive_with_unreadable_state_is_shunted(self):
        from Mailman import mm_cfg
        from Mailman.Queue.ArchRunner import ArchRunner
        from Mailman.Queue.Switchboard import Switchboard
        self.archive([post(b'a@example.com', b'one', msgid=b'<1@x>',
                           date=day(15))])
        with open(os.path.join(self.mlist.archive_dir(), 'pipermail.pck'),
                  'wb') as fp:
            fp.write(b'garbage\n')
        before = self.tree()
        self.mlist.Unlock()
        msg = self.parse(b'From: b@example.com\nSubject: two\n'
                         b'Message-ID: <2@x>\n\nbody\n')
        Switchboard(mm_cfg.ARCHQUEUE_DIR).enqueue(
            msg, listname='u', received_time=time.time())
        ArchRunner()._oneloop()
        self.assertEqual(Switchboard(mm_cfg.ARCHQUEUE_DIR).files(), [])
        shunt = Switchboard(mm_cfg.SHUNTQUEUE_DIR)
        files = shunt.files()
        self.assertEqual(len(files), 1)
        shunted, data = shunt.dequeue(files[0])
        self.assertEqual((shunted['message-id'], data['whichq']),
                         ('<2@x>', mm_cfg.ARCHQUEUE_DIR))
        self.assertEqual(self.tree(), before)
        self.assertFalse(self.mlist.Locked())
        self.assertIn('pipermail.pck cannot be read', self.error_log())

    def test_save_syncs_the_file_before_it_takes_its_name(self):
        path = os.path.join(env.VAR, 'saved')
        calls = []
        fsync, rename = os.fsync, os.rename
        def synced(fd):
            calls.append(('fsync', os.fstat(fd).st_size > 0))
            fsync(fd)
        def renamed(src, dst):
            calls.append(('rename', dst))
            rename(src, dst)
        self.patch(os, 'fsync', synced)
        self.patch(os, 'rename', renamed)
        self.pipermail.save(path, {'a': 1})
        self.assertEqual(calls, [('fsync', True), ('rename', path)])


# The state of the first article of test_new_archive.
ARTICLE_1 = {
    '__listname': 'u', '_lang': 'de', 'sequence': 0,
    'subject': 'Gr\xfc\xdfe',
    'author': '=?utf-8?b?SsO2cmcgTcO8bGxlcg==?=',
    'email': 'a at example.com', 'msgid': '1@x',
    '_message_id': '<1@x>', '_in_reply_to': None, '_references': None,
    'in_reply_to': '', 'references': [], 'parentID': None,
    'threadKey': '01673776800.0-', 'date': '01673776800',
    'datestr': 'Sun, 15 Jan 2023 10:00:00 +0000',
    'fromdate': 'Sun Jan 15 10:00:00 2023', 'filename': '000000.html',
    '_last_article_time': 1673776800, 'headers': {}, 'body': [],
    'ctype': 'text/plain; charset=iso-8859-1', 'cenc': '8bit',
    'decoded': {'author': 'J\xf6rg M\xfcller', 'email': 'a at example.com',
                'subject': 'Gr\xfc\xdfe', 'stripped': 'Gr\xfc\xdfe'},
}
