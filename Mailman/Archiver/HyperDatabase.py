# Copyright (C) 1998-2018 by the Free Software Foundation, Inc.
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

from __future__ import annotations

#
# site modules
#
import os
import time
import errno
from typing import TYPE_CHECKING, Any

#
# package/project modules
#
from Mailman.Archiver import pipermail
from Mailman import LockFile
from Mailman import Storage
from Mailman import Utils
from Mailman import Version
from Mailman.Logging.Syslog import syslog

if TYPE_CHECKING:
    from Mailman.Archiver.HyperArch import Article
    from Mailman.MailList import MailList

CACHESIZE = pipermail.CACHESIZE

#
# we're using a python dict in place of
# of bsddb.btree database.  only defining
# the parts of the interface used by class HyperDatabase
# only one thing can access this at a time.
#
class DumbBTree:
    """Stores pickles of Article objects

    This dictionary-like object stores pickles of all the Article
    objects.  The object itself is stored as a pickle.  It would be
    much simpler, and probably faster, to store the actual objects in
    the DumbBTree and pickle it.

    The file is read by Mailman.Storage: charset is the charset of the
    list's language, in which the byte strings of a file that Python 2
    wrote are text, and index the name of the index (see
    Storage.load_archive_index()).

    TBD: Also needs a more sensible name, like IteratableDictionary or
    SortedDictionary.
    """

    def __init__(self, path: str, charset: str = 'us-ascii',
                 index: str | None = None) -> None:
        self.current_index = 0
        self.path = path
        self.charset = charset
        self.index = index
        self.lockfile = LockFile.LockFile(self.path + ".lock")
        self.lock()
        self.__dirty = 0
        self.dict: dict[Any, Any] = {}
        self.sorted: list[Any] = []
        # The version of the file read; a new one is current.
        self.version = Version.ARCHIVE_DB_SCHEMA_VERSION
        self.load()

    def __repr__(self) -> str:
        return "DumbBTree(%s)" % self.path

    def __sort(self, dirty: int | None = None) -> None:
        if self.__dirty == 1 or dirty:
            self.sorted = sorted(self.dict)
            self.__dirty = 0

    def lock(self) -> None:
        self.lockfile.lock()

    def unlock(self) -> None:
        try:
            self.lockfile.unlock()
        except LockFile.NotLockedError:
            pass

    def __delitem__(self, item: Any) -> None:
        # if first hasn't been called, we can skip the sort
        if self.current_index == 0:
            del self.dict[item]
            self.__dirty = 1
            return
        try:
            ci = self.sorted[self.current_index]
        except IndexError:
            ci = None
        if ci == item:
            try:
                ci = self.sorted[self.current_index + 1]
            except IndexError:
                ci = None
        del self.dict[item]
        self.__sort(dirty=1)
        if ci is not None:
            self.current_index = self.sorted.index(ci)
        else:
            self.current_index = self.current_index + 1

    def clear(self) -> None:
        # bulk clearing much faster than deleting each item, esp. with the
        # implementation of __delitem__() above :(
        self.dict = {}

    def first(self) -> tuple[Any, Any]:
        self.__sort() # guarantee that the list is sorted
        if not self.sorted:
            raise KeyError
        else:
            key = self.sorted[0]
            self.current_index = 1
            return key, self.dict[key]

    def last(self) -> tuple[Any, Any]:
        if not self.sorted:
            raise KeyError
        else:
            key = self.sorted[-1]
            self.current_index = len(self.sorted) - 1
            return key, self.dict[key]

    def next(self) -> tuple[Any, Any]:
        try:
            key = self.sorted[self.current_index]
        except IndexError:
            raise KeyError
        self.current_index = self.current_index + 1
        return key, self.dict[key]

    def has_key(self, key: Any) -> bool:
        return key in self.dict

    def set_location(self, loc: str) -> tuple[Any, Any]:
        index = 0
        self.__sort()
        for key in self.sorted:
            if key[0] == loc:
                self.current_index = index
                return key,self.dict[key]
            index = index + 1
        raise KeyError(loc)

    def __getitem__(self, item: Any) -> Any:
        return self.dict[item]

    def __setitem__(self, item: Any, val: Any) -> None:
        # if first hasn't been called, then we don't need to worry
        # about sorting again
        if self.current_index == 0:
            self.dict[item] = val
            self.__dirty = 1
            return
        try:
            current_item = self.sorted[self.current_index]
        except IndexError:
            current_item = item
        self.dict[item] = val
        self.__sort(dirty=1)
        self.current_index = self.sorted.index(current_item)

    def __len__(self) -> int:
        return len(self.sorted)

    def load(self) -> None:
        # A file that cannot be read is set aside and started over.
        try:
            fp = open(self.path, 'rb')
        except IOError as e:
            if e.errno != errno.ENOENT: raise
            return
        try:
            self.dict = Storage.load_archive_index(fp, self.charset,
                                                   self.index)
            # shortcut: the file is unpickled twice; have Storage return
            # the version with the dict if opening a volume gets slow.
            fp.seek(0)
            self.version = Storage.archive_version(fp)
        except (Storage.CorruptDataError, MemoryError) as e:
            pipermail.set_aside(self.path, e)
        finally:
            fp.close()
        self.__sort(dirty=1)

    def close(self) -> None:
        pipermail.save(self.path, self.dict)
        self.unlock()


# this is lifted straight out of pipermail with
# the bsddb.btree replaced with above class.
# didn't use inheritance because of all the
# __internal stuff that needs to be here -scott
#
class HyperDatabase(pipermail.Database):
    __super_addArticle = pipermail.Database.addArticle

    # Set by __openIndices().
    dateIndex: DumbBTree
    authorIndex: DumbBTree
    subjectIndex: DumbBTree
    articleIndex: DumbBTree
    threadIndex: DumbBTree

    def __init__(self, basedir: str, mlist: MailList | None) -> None:
        self.__cache: dict[str, Article] = {}
        # The currently open indices
        self.__currentOpenArchive: str | None = None
        self._mlist = mlist
        if mlist is None:
            self.charset = 'us-ascii'
        else:
            self.charset = Storage.py2_charset(
                mlist.preferred_language, None) or 'us-ascii'
        self.basedir = os.path.expanduser(basedir)
        # Recently added articles, indexed only by message ID
        self.changed={}

    def firstdate(self, archive: str) -> str:
        self.__openIndices(archive)
        date = 'None'
        try:
            datekey, msgid = self.dateIndex.first()
            date = time.asctime(time.localtime(float(datekey[0])))
        except KeyError:
            pass
        return date

    def lastdate(self, archive: str) -> str:
        self.__openIndices(archive)
        date = 'None'
        try:
            datekey, msgid = self.dateIndex.last()
            date = time.asctime(time.localtime(float(datekey[0])))
        except KeyError:
            pass
        return date

    def numArticles(self, archive: str) -> int:
        self.__openIndices(archive)
        return len(self.dateIndex)

    def addArticle(self, archive: str, article: pipermail.Article,
                   subject: str | None = None, author: str | None = None,
                   date: str | None = None) -> None:
        self.__openIndices(archive)
        self.__super_addArticle(archive, article, subject, author, date)

    def __openIndices(self, archive: str) -> None:
        if self.__currentOpenArchive == archive:
            return
        self.__closeIndices()
        arcdir = os.path.join(self.basedir, 'database')
        omask = os.umask(0)
        try:
            try:
                os.mkdir(arcdir, 0o2770)
            except OSError as e:
                if e.errno != errno.EEXIST: raise
        finally:
            os.umask(omask)
        legacy = False
        for i in ('date', 'author', 'subject', 'article', 'thread'):
            t = DumbBTree(os.path.join(arcdir, archive + '-' + i),
                          self.charset, i)
            setattr(self, i + 'Index', t)
            legacy = legacy or t.version < Version.ARCHIVE_DB_SCHEMA_VERSION
        self.__currentOpenArchive = archive
        # A volume of Python 2 (the whole database before convert(), or
        # files restored into a converted one) is converted as a whole:
        # closing the indexes writes them, with the articles pickled
        # again.
        if legacy:
            for msgid in list(self.articleIndex.dict):
                try:
                    article = self.__load(archive, msgid)
                except KeyError:
                    continue
                self.articleIndex[msgid] = Storage.dumps(article)

    def __closeIndices(self) -> None:
        for i in ('date', 'author', 'subject', 'thread', 'article'):
            attr = i + 'Index'
            if hasattr(self, attr):
                index = getattr(self, attr)
                if i == 'article':
                    if not hasattr(self, 'archive_length'):
                        self.archive_length: dict[str | None, int] = {}
                    l = len(index)
                    self.archive_length[self.__currentOpenArchive] = l
                index.close()
                delattr(self, attr)
        self.__currentOpenArchive = None

    def close(self) -> None:
        self.__closeIndices()

    def hasArticle(self, archive: str, msgid: str) -> bool:
        self.__openIndices(archive)
        return self.articleIndex.has_key(msgid)

    def setThreadKey(self, archive: str, key: tuple[str, str],
                     msgid: str) -> None:
        self.__openIndices(archive)
        self.threadIndex[key]=msgid

    def convert(self) -> None:
        """Write every index and article of the database in the current
        format: those of an archive that Python 2 or mailman2-python3
        wrote, or of one whose conversion was interrupted, with files of
        both kinds."""
        try:
            names = os.listdir(os.path.join(self.basedir, 'database'))
        except OSError as e:
            if e.errno != errno.ENOENT: raise
            return
        archives = set()
        for name in names:
            archive, sep, index = name.rpartition('-')
            if sep and index in Storage.ARCHIVE_INDEXES:
                archives.add(archive)
        for archive in sorted(archives):
            # Opening a volume converts it; closing it writes it.
            self.__openIndices(archive)
        self.__closeIndices()

    def __load(self, archive: str, msgid: str) -> Article:
        from Mailman.Archiver.HyperArch import Article
        buf = self.articleIndex[msgid]
        try:
            state = Storage.loads_article(buf, self.charset)
        except (Storage.CorruptDataError, MemoryError) as e:
            self.__set_aside(archive, msgid, buf, e)
            raise KeyError(msgid) from None
        article = Article.__new__(Article)
        article.__setstate__(state)
        return article

    def getArticle(self, archive: str, msgid: str) -> Article:
        # Raises KeyError for an article the archive does not have, and for
        # one whose pickle cannot be read, which is set aside.
        self.__openIndices(archive)
        if msgid not in self.__cache:
            # get the pickled object out of the DumbBTree
            article = self.__cache[msgid] = self.__load(archive, msgid)
            # For upgrading older archives
            article.setListIfUnset(self._mlist)
        else:
            article = self.__cache[msgid]
        return article

    def __set_aside(self, archive: str, msgid: str, buf: bytes,
                    error: BaseException) -> None:
        # Keep the pickle in database/<archive>-article.bad.<time> and drop
        # the article from the article index; readers of the other indexes
        # skip it.  (Python 2 failed on every message instead.)
        path = pipermail.bad_name(os.path.join(self.basedir, 'database',
                                               archive + '-article'))
        omask = os.umask(0o07)
        try:
            with open(path, 'wb') as fp:
                fp.write(buf)
        finally:
            os.umask(omask)
        del self.articleIndex[msgid]
        syslog('error', 'archive article %s of %s cannot be read (%s); '
               'moved to %s', msgid, archive,
               str(error) or type(error).__name__, path)

    def first(self, archive: str, index: str) -> str | None:
        self.__openIndices(archive)
        index = getattr(self, index + 'Index')
        try:
            key, msgid = index.first()  # type: ignore[attr-defined]
            return msgid
        except KeyError:
            return None

    def next(self, archive: str, index: str) -> str | None:
        self.__openIndices(archive)
        index = getattr(self, index + 'Index')
        try:
            key, msgid = index.next()  # type: ignore[attr-defined]
            return msgid
        except KeyError:
            return None

    def getOldestArticle(self, archive: str,  # type: ignore[override]
                         subject: str) -> str | None:
        self.__openIndices(archive)
        subject = subject.lower()
        try:
            self.subjectIndex.set_location(subject)
            key, tempid = self.subjectIndex.next()
            [subject2, date]= key[:2]
            if subject!=subject2: return None
            return tempid
        except KeyError:
            return None

    def newArchive(self, archive: str) -> None:
        pass

    def clearIndex(self, archive: str, index: str) -> None:
        self.__openIndices(archive)
        if hasattr(self.threadIndex, 'clear'):
            self.threadIndex.clear()
            return
        finished=0
        try:
            key, msgid=self.threadIndex.first()
        except KeyError: finished=1
        while not finished:
            del self.threadIndex[key]
            try:
                key, msgid=self.threadIndex.next()
            except KeyError: finished=1
