#! /usr/bin/env python
#
# Copyright (C) 2026 The mm2 developers.

from __future__ import nested_scopes
from __future__ import print_function
from __future__ import annotations

import io
import mailbox
import os
import re
import sys
import time
from email._parseaddr import _parsedate_tz  # type: ignore[import-not-found]
from email.utils import mktime_tz, formatdate
from string import ascii_lowercase as lowercase
from typing import IO, TYPE_CHECKING, Any

__version__ = '0.09 (Mailman edition)'
VERSION = __version__
CACHESIZE = 100    # Number of slots in the cache

from Mailman import mm_cfg
from Mailman.Utils import parseaddr
from Mailman import Errors
from Mailman import Storage
from Mailman import Version
from Mailman.Mailbox import ArchiverMailbox
from Mailman.Logging.Syslog import syslog
from Mailman.i18n import _, C_

if TYPE_CHECKING:
    from Mailman.MailList import MailList
    from Mailman.Message import Message

SPACE = ' '



msgid_pat = re.compile(r'(<.*>)')
def strip_separators(s: str | None) -> str:
    "Remove quotes or parenthesization from a Message-ID string"
    if not s:
        return ""
    if s[0] in '"<([' and s[-1] in '">)]':
        s = s[1:-1]
    return s

smallNameParts = ['van', 'von', 'der', 'de']



def bad_name(path: str) -> str:
    """Return <path>.bad.<time>, with .<n> added if that exists."""
    base = new = '%s.bad.%d' % (path, int(time.time()))
    count = 0
    while os.path.exists(new):
        count += 1
        new = '%s.%d' % (base, count)
    return new



def set_aside(path: str, error: BaseException) -> str:
    """Rename the unreadable archive file path to bad_name(path), so that
    it is started over without losing it; returns the new name."""
    new = bad_name(path)
    os.rename(path, new)
    syslog('error', 'archive file %s cannot be read (%s); moved to %s, '
           'starting it over', path,
           str(error) or type(error).__name__, new)
    return new



def has_database(basedir: str) -> bool:
    """Whether the archive in basedir has index files in its database."""
    try:
        names = os.listdir(os.path.join(basedir, 'database'))
    except OSError:
        return False
    return any(name.rpartition('-')[2] in Storage.ARCHIVE_INDEXES
               for name in names)



def save(path: str, data: dict[Any, Any]) -> None:
    """Write the dict data as the archive database file path: with its
    version, see Mailman.Storage, and in one step, so that a crash
    leaves the old file or the new one."""
    omask = os.umask(0o07)
    try:
        fp = open(path + '.tmp', 'wb')
    finally:
        os.umask(omask)
    with fp:
        Storage.dump({'version': Version.ARCHIVE_DB_SCHEMA_VERSION,
                      'data': data}, fp)
        fp.flush()
        os.fsync(fp.fileno())
    os.rename(path + '.tmp', path)

# A zone of -0000 (Python 3's parser takes it for an unknown zone).
_minus_zero = re.compile(r'(?:^|\s)-00:?00(?![0-9])', re.ASCII)



def parsedate_tz(data: str) -> tuple[int | None, ...] | None:
    """parsedate_tz() as Python 2 had it: no (or an unknown) zone is None,
    i.e. local time, not UTC as Python 3 has it; -0000 is UTC."""
    date = _parsedate_tz(data)
    if date is None:
        return None
    if date[9] is None and _minus_zero.search(data):
        date[9] = 0
    return tuple(date)

def fixAuthor(author: str) -> str:
    "Canonicalize a name into Last, First format"
    # If there's a comma, guess that it's already in "Last, First" format
    if ',' in author:
        return author
    L = author.split()
    i = len(L) - 1
    if i == 0:
        return author # The string's one word--forget it
    if author.upper() == author or author.lower() == author:
        # Damn, the name is all upper- or lower-case.
        while i > 0 and L[i-1].lower() in smallNameParts:
            i = i - 1
    else:
        # Mixed case; assume that small parts of the last name will be
        # in lowercase, and check them against the list.
        while i>0 and (L[i-1][0] in lowercase or
                       L[i-1].lower() in smallNameParts):
            i = i - 1
    author = SPACE.join(L[-1:] + L[i:-1]) + ', ' + SPACE.join(L[:i])
    return author

# Abstract class for databases

class DatabaseInterface:
    def __init__(self) -> None: pass
    def close(self) -> None: pass
    def getArticle(self, archive: str, msgid: str) -> Article: pass  # type: ignore[empty-body]
    def hasArticle(self, archive: str, msgid: str) -> bool: pass  # type: ignore[empty-body]
    def addArticle(self, archive: str, article: Article,
                   subject: str | None = None, author: str | None = None,
                   date: str | None = None) -> None: pass
    def firstdate(self, archive: str) -> str: pass  # type: ignore[empty-body]
    def lastdate(self, archive: str) -> str: pass  # type: ignore[empty-body]
    def first(self, archive: str, index: str) -> str | None: pass
    def next(self, archive: str, index: str) -> str | None: pass
    def numArticles(self, archive: str) -> int: pass  # type: ignore[empty-body]
    def newArchive(self, archive: str) -> None: pass
    def setThreadKey(self, archive: str, key: tuple[str, str],
                     msgid: str) -> None: pass
    def getOldestArticle(self, subject: str) -> str | None: pass
    def convert(self) -> None: pass

class Database(DatabaseInterface):
    """Define the basic sorting logic for a database

    Assumes that the database internally uses dateIndex, authorIndex,
    etc.
    """

    # TBD Factor out more of the logic of HyperDatabase and place it in
    # this class.

    def __init__(self) -> None:
        # This method need not be called by subclasses that do their
        # own initialization.
        self.dateIndex: Any = {}
        self.authorIndex: Any = {}
        self.subjectIndex: Any = {}
        self.articleIndex: Any = {}
        self.changed: dict[tuple[str, str], None] = {}

    def addArticle(self, archive: str, article: Article,
                   subject: str | None = None, author: str | None = None,
                   date: str | None = None) -> None:
        # create the keys; always end w/ msgid which will be unique
        authorkey = (author or article.author, article.date,
                     article.msgid)
        subjectkey = (subject or article.subject, article.date,
                      article.msgid)
        datekey = date or article.date, article.msgid

        # Add the new article
        self.dateIndex[datekey] = article.msgid
        self.authorIndex[authorkey] = article.msgid
        self.subjectIndex[subjectkey] = article.msgid

        self.store_article(article)
        self.changed[archive, article.msgid] = None

        parentID = article.parentID
        parent = None
        if parentID is not None and self.articleIndex.has_key(parentID):
            try:
                parent = self.getArticle(archive, parentID)
            except KeyError:
                # An article that cannot be read
                pass
        if parent is not None:
            myThreadKey = (parent.threadKey + article.date + '.'
                           + str(article.sequence) + '-')
        else:
            myThreadKey = article.date + '.' + str(article.sequence) + '-'
        article.threadKey = myThreadKey
        key = myThreadKey, article.msgid
        self.setThreadKey(archive, key, article.msgid)

    def store_article(self, article: Article) -> None:
        """Store article without message body to save space"""
        # TBD this is not thread safe!
        temp = article.body
        temp2 = article.html_body
        article.body = []
        del article.html_body
        self.articleIndex[article.msgid] = Storage.dumps(article)
        article.body = temp
        article.html_body = temp2


# The Article class encapsulates a single posting.  The attributes
# are:
#
# sequence   : Sequence number, unique for each article in a set of archives
# subject    : Subject
# datestr    : The posting date, in human-readable format
# date       : The posting date, in purely numeric format
# headers    : Any other headers of interest
# author     : The author's name (and possibly organization)
# email      : The author's e-mail address
# msgid      : A unique message ID
# in_reply_to: If != "", this is the msgid of the article being replied to
# references : A (possibly empty) list of msgid's of earlier articles
#              in the thread
# body       : A list of strings making up the message body

class Article:
    _last_article_time = time.time()

    # Set by the archiver (T) and the HyperArch subclass.
    filename: str
    decoded: dict[str, str]
    html_body: list[str]
    threadKey: str

    def __init__(self, message: Message | None = None, sequence: int = 0,
                 keepHeaders: list[str] = []) -> None:
        if message is None:
            return
        self.sequence = sequence

        self.parentID: str | None = None
        self.threadKey = None  # type: ignore[assignment]
        # otherwise the current sequence number is used.
        id = strip_separators(message['Message-Id'])
        if id == "":
            self.msgid = str(self.sequence)
        else: self.msgid = id

        if 'Subject' in message:
            self.subject = str(message['Subject'])
        else:
            self.subject = _('No subject')
        if self.subject == "": self.subject = _('No subject')

        self._set_date(message)

        # Figure out the e-mail address and poster's name.  Use the From:
        # field first, followed by Reply-To:
        self.author, self.email = parseaddr(message.get('From', ''))
        e = message['Reply-To']
        if not self.email and e is not None:
            ignoreauthor, self.email = parseaddr(e)
        self.email = strip_separators(self.email)
        self.author = strip_separators(self.author)

        if self.author == "":
            self.author = self.email

        # Save the In-Reply-To:, References:, and Message-ID: lines
        #
        # TBD: The original code does some munging on these fields, which
        # shouldn't be necessary, but changing this may break code.  For
        # safety, I save the original headers on different attributes for use
        # in writing the plain text periodic flat files.
        self._in_reply_to = message['in-reply-to']
        self._references = message['references']
        self._message_id = message['message-id']

        i_r_t = message['In-Reply-To']
        if i_r_t is None:
            self.in_reply_to = ''
        else:
            match = msgid_pat.search(i_r_t)
            if match is None: self.in_reply_to = ''
            else: self.in_reply_to = strip_separators(match.group(1))

        references = message['References']
        if references is None:
            self.references = []
        else:
            self.references = list(map(strip_separators, references.split()))

        # Save any other interesting headers
        self.headers = {}
        for i in keepHeaders:
            if i in message:
                self.headers[i] = message[i]

        # Read the message body: its lines as text, the bytes that are not
        # ASCII as surrogate escapes.
        s = io.BytesIO(message.get_payload(decode=True)
                       or message.as_bytes(mangle_from_=True).split(
                           b'\n\n', 1)[1])
        self.body = [line.decode('ascii', 'surrogateescape')
                     for line in s.readlines()]

    def _set_date(self, message: Message) -> None:
        def floatdate(datestr: str | None) -> float | None:
            if not datestr:
                return None
            # A date tuple, then the time; mktime_tz() of None is a TypeError.
            date: Any = parsedate_tz(datestr)
            try:
                date = mktime_tz(date)
                if (date < 0 or
                    date - time.time() >
                        mm_cfg.ARCHIVER_ALLOWABLE_SANE_DATE_SKEW
                   ):
                    return None
                return date
            except (TypeError, ValueError, OverflowError):
                return None
        date = floatdate(message.get('date'))
        if date is None:
            date = floatdate(message.get('x-list-received-date'))
        if date is None:
            rec_re = re.compile(r'^.*;\s*', re.DOTALL | re.ASCII)
            date = floatdate(rec_re.sub('', message.get('received', '')))
        if date is None:
            date = floatdate(re.sub(r'From \s*\S+\s+', '',
                                    message.get_unixfrom() or '',
                                    flags=re.ASCII))
        if date is None:
            date = self._last_article_time + 1
        self._last_article_time = date
        self.date = '%011i' % date
        self.datestr = message.get('date') \
                       or message.get('x-list-received-date') \
                       or formatdate(date)

    def __repr__(self) -> str:
        return '<Article ID = '+repr(self.msgid)+'>'

    def finished_update_article(self) -> None:
        pass    

# Pipermail formatter class

class T:
    DIRMODE = 0o755      # Mode to give to created directories
    FILEMODE = 0o644     # Mode to give to created files
    INDEX_EXT = ".html" # Extension for indexes
    charset = 'us-ascii' # Charset of the pages written

    # Set by the subclass (HyperArchive).
    maillist: MailList
    database: Database

    def __init__(self, basedir: str | None = None, reload: int = 1,
                 database: Database | None = None) -> None:
        # If basedir isn't provided, assume the current directory
        if basedir is None:
            self.basedir = os.getcwd()
        else:
            basedir = os.path.expanduser(basedir)
            self.basedir = basedir
        self.database = database  # type: ignore[assignment]

        # If the directory doesn't exist, create it.  This code shouldn't get
        # run anymore, we create the directory in Archiver.py.  It should only
        # get used by legacy lists created that are only receiving their first
        # message in the HTML archive now -- Marc
        try:
            os.stat(self.basedir)
        except os.error as errdata:
            if errdata.errno != 2:
                raise
            else:
                self.message(C_('Creating archive directory ') + self.basedir)
                omask = os.umask(0)
                try:
                    os.mkdir(self.basedir, self.DIRMODE)
                finally:
                    os.umask(omask)

        # Try to load previously pickled state
        path = os.path.join(self.basedir, 'pipermail.pck')
        version = 0
        try:
            if not reload:
                raise IOError
            f = open(path, 'rb')
            self.message(C_('Reloading pickled archive state'))
            try:
                d = Storage.load_pipermail_state(f)
                f.seek(0)
                version = Storage.archive_version(f)
            except (Storage.CorruptDataError, MemoryError) as e:
                # Starting over would number the articles from 0 again
                # and write over the pages of those the archive has.
                if has_database(self.basedir):
                    raise Storage.CorruptDataError(
                        'archive state %s cannot be read (%s) and the '
                        'archive has articles: restore the file, or '
                        'rebuild the archive with bin/arch --wipe'
                        % (path, str(e) or type(e).__name__)) from e
                set_aside(path, e)
                raise EOFError
            finally:
                f.close()
            # An empty file is no state, as pickle's EOFError made it.
            if not d:
                raise EOFError
            for key, value in d.items():
                setattr(self, key, value)
        except (IOError, EOFError):
            # No pickled version, so initialize various attributes
            self.archives: list[str] = []        # Archives
            # Archives that will have to be updated
            self._dirty_archives: list[str] = []
            self.sequence = 0         # Sequence variable used for
                                      #   numbering articles
            self.update_TOC = 0       # Does the TOC need updating?
        #
        # make the basedir variable work when passed in as an __init__ arg
        # and different from the one in the pickle.  Let the one passed in
        # as an __init__ arg take precedence if it's stated.  This way, an
        # archive can be moved from one place to another and still work.
        #
        if basedir != self.basedir:
            self.basedir = basedir  # type: ignore[assignment]
        # A database older than the state that close() writes is
        # converted as a whole.  pipermail.pck gets its version last, so
        # an interrupted conversion is taken up again here.
        if version < Version.ARCHIVE_DB_SCHEMA_VERSION:
            self.database.convert()

    def close(self) -> None:
        "Close an archive, save its state, and update any changed archives."
        self.update_dirty_archives()
        self.update_TOC = 0
        self.write_TOC()
        self.save_state()

    def save_state(self) -> None:
        "Close the database and save the archive's state; writes no page."
        # Save the collective state
        self.message(C_('Pickling archive state into ')
                     + os.path.join(self.basedir, 'pipermail.pck'))
        self.database.close()
        del self.database

        save(os.path.join(self.basedir, 'pipermail.pck'), self.getstate())

    def getstate(self) -> dict[str, Any]:
        # can override this in subclass
        return self.__dict__

    #
    # Private methods
    #
    # These will be neither overridden nor called by custom archivers.
    #


    # Create a dictionary of various parameters that will be passed
    # to the write_index_{header,footer} functions
    def __set_parameters(self, archive: str) -> None:
        # Determine the earliest and latest date in the archive
        firstdate = self.database.firstdate(archive)
        lastdate = self.database.lastdate(archive)

        # Get the current time
        now = time.asctime(time.localtime(time.time()))
        self.firstdate = firstdate
        self.lastdate = lastdate
        self.archivedate = now
        self.size = self.database.numArticles(archive)
        self.archive = archive
        self.version = __version__

    # Find the message ID of an article's parent, or return None
    # if no parent can be found.

    def __findParent(self, article: Article,
                     children: list[str] = []) -> str | None:
            parentID = None
            if article.in_reply_to:
                parentID = article.in_reply_to
            elif article.references:
                # Remove article IDs that aren't in the archive
                refs = list(filter(self.articleIndex.has_key,  # type: ignore[attr-defined]
                                   article.references))
                if not refs:
                    return None
                maxdate = self.database.getArticle(self.archive,
                                                   refs[0])
                for ref in refs[1:]:
                    a = self.database.getArticle(self.archive, ref)
                    if a.date > maxdate.date:
                        maxdate = a
                parentID = maxdate.msgid
            else:
                # Look for the oldest matching subject
                try:
                    key, tempid = \
                         self.subjectIndex.set_location(article.subject)  # type: ignore[attr-defined]
                    print(key, tempid)
                    self.subjectIndex.next()  # type: ignore[attr-defined]
                    [subject, date] = key.split('\0')
                    print(article.subject, subject, date)
                    if subject == article.subject and tempid not in children:
                        parentID = tempid
                except KeyError:
                    pass
            return parentID

    # Update the threaded index completely
    def updateThreadedIndex(self) -> None:
        # Erase the threaded index
        self.database.clearIndex(self.archive, 'thread')  # type: ignore[attr-defined]

        # Loop over all the articles
        msgid = self.database.first(self.archive, 'date')
        while msgid is not None:
            try:
                article = self.database.getArticle(self.archive, msgid)
            except KeyError:
                pass
            else:
                parent = None
                if article.parentID is not None and \
                   self.database.hasArticle(self.archive, article.parentID):
                    try:
                        parent = self.database.getArticle(self.archive,
                                                          article.parentID)
                    except KeyError:
                        # An article that cannot be read
                        pass
                if parent is not None:
                    article.threadKey = (parent.threadKey + article.date + '.'
                                         + str(article.sequence) + '-')
                self.database.setThreadKey(self.archive,
                    (article.threadKey, article.msgid),
                    msgid)
            msgid = self.database.next(self.archive, 'date')

    #
    # Public methods:
    #
    # These are part of the public interface of the T class, but will
    # never be overridden (unless you're trying to do something very new).

    # Update a single archive's indices, whether the archive's been
    # dirtied or not.
    def update_archive(self, archive: str) -> None:
        self.archive = archive
        self.message(C_("Updating index files for archive [%(archive)s]"))
        arcdir = os.path.join(self.basedir, archive)
        self.__set_parameters(archive)

        for hdr in ('Date', 'Subject', 'Author'):
            self._update_simple_index(hdr, archive, arcdir)

        self._update_thread_index(archive, arcdir)

    def _update_simple_index(self, hdr: str, archive: str,
                             arcdir: str) -> None:
        self.message("  " + hdr)
        self.type = hdr
        hdr = hdr.lower()

        self._open_index_file_as_stdout(arcdir, hdr)
        self.write_index_header()
        count = 0
        # Loop over the index entries
        msgid = self.database.first(archive, hdr)
        while msgid is not None:
            try:
                article = self.database.getArticle(self.archive, msgid)
            except KeyError:
                pass
            else:
                count = count + 1
                self.write_index_entry(article)
            msgid = self.database.next(archive, hdr)
        # Finish up this index
        self.write_index_footer()
        self._restore_stdout()

    def _update_thread_index(self, archive: str, arcdir: str) -> None:
        self.message(C_("  Thread"))
        self._open_index_file_as_stdout(arcdir, "thread")
        self.type = 'Thread'
        self.write_index_header()

        # To handle the prev./next in thread pointers, we need to
        # track articles 5 at a time.

        # Get the first 5 articles
        L: list[Article | None] = [None] * 5
        i = 2
        msgid = self.database.first(self.archive, 'thread')

        # (skipping the articles that cannot be read)
        while msgid is not None and i < 5:
            try:
                L[i] = self.database.getArticle(self.archive, msgid)
            except KeyError:
                pass
            else:
                i = i + 1
            msgid = self.database.next(self.archive, 'thread')

        article: Article | None
        while L[2] is not None:
            article = L[2]
            artkey = None
            if article is not None:
                artkey = article.threadKey
            if artkey is not None:
                self.write_threadindex_entry(article, artkey.count('-') - 1)
                if (archive,article.msgid) in self.database.changed:
                    a1 = L[1]
                    a3 = L[3]
                    self.update_article(arcdir, article, a1, a3)
                    if a3 is not None:
                        self.database.changed[(archive, a3.msgid)] = None
                    if a1 is not None:
                        key = archive, a1.msgid
                        if key not in self.database.changed:
                            self.update_article(arcdir, a1, L[0], L[2])
                        else:
                            del self.database.changed[key]
            if L[0]:
                L[0].finished_update_article()
            L = L[1:]                   # Rotate the list
            article = None
            while msgid is not None and article is None:
                try:
                    article = self.database.getArticle(self.archive, msgid)
                except KeyError:
                    pass
                msgid = self.database.next(self.archive, 'thread')
            L.append(article)

        self.write_index_footer()
        self._restore_stdout()

    def _open_index_file_as_stdout(self, arcdir: str,
                                   index_name: str) -> None:
        path = os.path.join(arcdir, index_name + self.INDEX_EXT)
        omask = os.umask(0o02)
        try:
            self.__f = open(path, 'w', encoding=self.charset or 'us-ascii',
                            errors='mailman-html')
        finally:
            os.umask(omask)
        self.__stdout = sys.stdout
        sys.stdout = self.__f

    def _restore_stdout(self) -> None:
        sys.stdout = self.__stdout
        self.__f.close()
        del self.__f
        del self.__stdout

    # Update only archives that have been marked as "changed".
    def update_dirty_archives(self) -> None:
        for i in self._dirty_archives:
            self.update_archive(i)
        self._dirty_archives = []

    # Read a Unix mailbox file from the file object <input>,
    # and create a series of Article objects.  Each article
    # object will then be archived.

    def _makeArticle(self, msg: Message, sequence: int) -> Article:
        return Article(msg, sequence)

    def processUnixMailbox(self, input: IO[bytes], start: int | None = None,
                           end: int | None = None) -> None:
        mbox = ArchiverMailbox(input, self.maillist)
        if start is None:
            start = 0
        counter = 0
        if start:
            mbox.skipping(True)
        while counter < start:
            try:
                m = mbox.next()
            except Errors.DiscardMessage:
                continue
            if m is None:
                return
            counter += 1
        if start:
            mbox.skipping(False)
        while 1:
            try:
                pos = input.tell()
                m = mbox.next()
            except Errors.DiscardMessage:
                continue
            except Exception:
                syslog('error', 'uncaught archiver exception at filepos: %s',
                       pos)
                raise
            if m is None:
                break
            if m == '':
                # It was an unparseable message
                continue
            msgid = m.get('message-id', 'n/a')
            self.message(C_('#%(counter)05d %(msgid)s'))
            a = self._makeArticle(m, self.sequence)
            self.sequence += 1
            self.add_article(a)
            if end is not None and counter >= end:
               break
            counter += 1

    def new_archive(self, archive: str, archivedir: str) -> None:
        self.archives.append(archive)
        self.update_TOC = 1
        self.database.newArchive(archive)
        # If the archive directory doesn't exist, create it
        try:
            os.stat(archivedir)
        except os.error as errdata:
            if errdata.errno == 2:
                omask = os.umask(0)
                try:
                    os.mkdir(archivedir, self.DIRMODE)
                finally:
                    os.umask(omask)
            else:
                raise
        self.open_new_archive(archive, archivedir)

    def add_article(self, article: Article) -> None:
        archives = self.get_archives(article)
        if not archives:
            return
        if type(archives) == type(''):
            archives = [archives]

        article.filename = filename = self.get_filename(article)
        temp = self.format_article(article)
        for arch in archives:
            self.archive = arch # why do this???
            archivedir = os.path.join(self.basedir, arch)
            if arch not in self.archives:
                self.new_archive(arch, archivedir)

            # Write the HTML-ized article
            self.write_article(arch, temp, os.path.join(archivedir,
                                                        filename))

            if 'author' in article.decoded:
                author = fixAuthor(article.decoded['author'])
            else:
                author = fixAuthor(article.author)
            if 'stripped' in article.decoded:
                subject = article.decoded['stripped'].lower()
            else:
                subject = article.subject.lower()

            article.parentID = parentID = self.get_parent_info(arch, article)
            parent = None
            if parentID:
                try:
                    parent = self.database.getArticle(arch, parentID)
                except KeyError:
                    # An article that cannot be read
                    pass
            if parent is not None:
                article.threadKey = (parent.threadKey + article.date + '.'
                                     + str(article.sequence) + '-')
            else:
                article.threadKey = (article.date + '.'
                                     + str(article.sequence) + '-')
            key = article.threadKey, article.msgid

            self.database.setThreadKey(arch, key, article.msgid)
            self.database.addArticle(arch, temp, author=author,
                                     subject=subject)

            if arch not in self._dirty_archives:
                self._dirty_archives.append(arch)

    def get_parent_info(self, archive: str, article: Article) -> str | None:
        parentID = None
        if article.in_reply_to:
            if self.database.hasArticle(archive, article.in_reply_to):
                # Only use In-Reply-To if it's in the archive.
                parentID = article.in_reply_to
        if not parentID and article.references:
            refs = self._remove_external_references(article.references)
            maxdate = None
            for ref in refs:
                try:
                    a = self.database.getArticle(archive, ref)
                except KeyError:
                    # An article that cannot be read
                    continue
                if maxdate is None or a.date > maxdate.date:
                    maxdate = a
            if maxdate is not None:
                parentID = maxdate.msgid
        if not parentID:
            # Get the oldest article with a matching subject, and
            # assume this is a follow-up to that article
            # But, use the subject that's in the database
            if 'stripped' in article.decoded:
                subject = article.decoded['stripped'].lower()
            else:
                subject = article.subject.lower()
            parentID = self.database.getOldestArticle(archive, subject)  # type: ignore[call-arg]

        if parentID and not self.database.hasArticle(archive, parentID):
            parentID = None
        return parentID

    def write_article(self, index: str, article: Article, path: str) -> None:
        omask = os.umask(0o02)
        try:
            f = open(path, 'w')
        finally:
            os.umask(omask)
        temp_stdout, sys.stdout = sys.stdout, f
        self.write_article_header(article)
        sys.stdout.writelines(article.body)
        self.write_article_footer(article)
        sys.stdout = temp_stdout
        f.close()

    def _remove_external_references(self, refs: list[str]) -> list[str]:
        keep = []
        for ref in refs:
            if self.database.hasArticle(self.archive, ref):
                keep.append(ref)
        return keep

    # Abstract methods: these will need to be overridden by subclasses
    # before anything useful can be done.

    def get_filename(self, article: Article) -> str:  # type: ignore[empty-body]
        pass
    def get_archives(self, article: Article) -> str | list[str] | None:
        """Return a list of indexes where the article should be filed.
        A string can be returned if the list only contains one entry,
        and the empty list is legal."""
        pass
    def format_article(self, article: Article) -> Article:  # type: ignore[empty-body]
        pass
    def write_index_header(self) -> None:
        pass
    def write_index_footer(self) -> None:
        pass
    def write_index_entry(self, article: Article) -> None:
        pass
    def write_threadindex_entry(self, article: Article, depth: int) -> None:
        pass
    def write_article_header(self, article: Article) -> None:
        pass
    def write_article_footer(self, article: Article) -> None:
        pass
    def write_article_entry(self, article: Article) -> None:
        pass
    def update_article(self, archivedir: str, article: Article,
                       prev: Article | None, next: Article | None) -> None:
        pass
    def write_TOC(self) -> None:
        pass
    def open_new_archive(self, archive: str, dir: str) -> None:
        pass
    def message(self, msg: str) -> None:
        pass
