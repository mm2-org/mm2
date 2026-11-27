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
import os
import pickle
import stat
import sys
import time

from mmtest import env
from unit.base import UnitTestCase
from unit.test_pipermail import ArchiveTestCase, day, post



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
        # an empty file reads as an empty tree (EOFError from marshal)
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
        # A byte string template with 8-bit characters and a text value:
        # interpolating fails, so the template is decoded and the result
        # is converted back to the language's charset.
        self.speak('de')
        self.list_template('de', b'Gr\xfc\xdfe %(archive)s')
        text = self.HyperArch.quick_maketext(
            'archtocentry.html', {'archive': u'J\xf6rg'}, mlist=self.mlist)
        self.assertEqual(text, b'Gr\xfc\xdfe J\xf6rg')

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
        self.assertEqual(text.count('\nSubject: '), 2)
        self.assertTrue(text.index('One') < text.index('Two'))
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
