#!/usr/bin/env python2
"""Write the old-format list data of tests/fixtures/oldfmt/.

Usage: python2 tests/tools/mkoldfmt.py OUTDIR

This tool is Python 2 only, and it has to be: the files must hold what
Python 2 wrote (str objects, marshal and cPickle as Mailman 2.0 and 2.1
used them), so that tests/unit/test_upgrade_records.py and
tests/e2e/test_bin_update.py check the same bytes whichever Python runs
Mailman.  The tests only copy the files; they never pickle or marshal
anything themselves.

The descriptions below are the source of truth: each file's content is
written out literally, with a comment saying which Mailman code wrote
that format.  The 2.0 formats were checked against the Mailman 2.0.13
release tarball (mailman-2.0.13.tgz from ftp.gnu.org; this repository's
history starts at 2.1), the 2.1 formats against this repository's
history.  Run the tool and commit the files and MANIFEST.txt it writes:

    python2 tests/tools/mkoldfmt.py tests/fixtures/oldfmt
"""

import cPickle
import crypt
import marshal
import os
import sys
import types

try:
    from hashlib import sha1 as sha_new
except ImportError:
    from sha import new as sha_new

# ListAdmin's request types: IGN is the type of the 'version' entry that
# 2.1 adds; 2.0 knew only HELDMSG and SUBSCRIPTION.
IGN, HELDMSG, SUBSCRIPTION, UNSUBSCRIPTION = 0, 1, 2, 3

LISTNAME = 'oldlist'

# The salt of the 2.0 list password: two letters, as 2.0.13's
# Utils.GetRandomSeed() chose them.
CRYPT_SALT = 'mM'

# The default msg_footer of 2.0.13 (Defaults.py.in DEFAULT_MSG_FOOTER),
# which 2.0 stored unexpanded.
FOOTER_20 = """_______________________________________________
%(real_name)s mailing list
%(real_name)s@%(host_name)s
%(web_page_url)slistinfo%(cgiext)s/%(_internal_name)s
"""


# --------------------------------------------------------------------------
# config.db: the list as Mailman 2.0 saved it.
#
# 2.0.13 MailList.Save() copies every attribute not starting with '_'
# into a dict and __save() writes it with marshal.dump() to config.db.
# The attributes are those of 2.0.13 MailList.InitVars() and the mixins'
# InitVars() (Digester, SecurityManager, Archiver, ListAdmin, Bouncer,
# GatewayManager, Autoresponder), in that order, with 2.0.13's defaults
# except where noted.  DATA_FILE_VERSION was 21 (Mailman/Version.py).
#
# The membership is in the 2.0 dicts: keys are lowercased addresses
# (MailList.__AddMember()), the value is 0, or the address as given when
# its local part has upper case letters; passwords are clear text under
# the lowercased address (ApprovedAddMember()).  ApprovedAddMember() set
# DisableMime (8) for every new member because mime_is_default_digest
# was 0; alice also has DisableDelivery (1).  Bounce records are lists
# [time, post_id, post_id] (Bouncer.RegisterBounce()).
#
# The list password is a crypt() string, as 2.0.13 stored it by default:
# bin/newlist set it to Mailman.Crypt.crypt(list_pw,
# Utils.GetRandomSeed()), which is crypt.crypt() with USE_CRYPT = 1
# (Defaults.py.in), and GetRandomSeed() returns two random ASCII letters;
# CRYPT_SALT fixes them.  Python 3.13 has no crypt module, so a port must
# still be able to check (or replace) such a password.
#
# member_posting_only = 1 with a non-member on posters, and a forbidden
# poster, exercise versions.UpdateOldVars().  description holds
# ISO-8859-1 bytes: 2.0 had no languages and stored whatever was typed.
CONFIG_DB = {
    # MailList.InitVars()
    'volume': 1,
    'members': {'alice@example.com': 0,
                'bob.smith@example.com': 'Bob.Smith@example.com'},
    'data_version': 21,
    'last_post_time': 1012345000.5,
    'post_id': 5.0,
    'user_options': {'alice@example.com': 9,
                     'bob.smith@example.com': 8,
                     'carol@example.com': 8},
    'filter_prog': '',
    'dont_respond_to_post_requests': 0,
    'advertised': 1,
    'max_num_recipients': 10,
    'max_message_size': 40,
    'web_page_url': 'http://lists.example.com/mailman/',
    'owner': ['owner@example.com'],
    'reply_goes_to_list': 0,
    'reply_to_address': '',
    'posters': ['outsider@example.org'],
    'forbidden_posters': ['spammer@example.net'],
    'admin_immed_notify': 1,
    'admin_notify_mchanges': 0,
    'moderated': 0,
    'require_explicit_destination': 1,
    'acceptable_aliases': '\n',
    'umbrella_list': 0,
    'umbrella_member_suffix': '-owner',
    'send_reminders': 1,
    'send_welcome_msg': 1,
    # The 2.0.13 default, shortened to its first lines.
    'bounce_matching_headers': (
        "\n# Lines that *start* with a '#' are comments.\n"
        "to: friend@public.com\n"),
    'anonymous_list': 0,
    'real_name': 'Oldlist',
    'description': 'Liste f\xfcr alte Daten',
    'info': 'A list that Mailman 2.0 made.',
    'welcome_msg': '',
    'goodbye_msg': '',
    'subscribe_policy': 1,
    'private_roster': 0,
    'obscure_addresses': 1,
    'member_posting_only': 1,
    'host_name': 'lists.example.com',
    'admin_member_chunksize': 30,
    'administrivia': 1,
    'nondigestable': 1,
    # Digester.InitVars()
    'digestable': 1,
    'digest_is_default': 0,
    'mime_is_default_digest': 0,
    'digest_size_threshhold': 30,
    'digest_send_periodic': 1,
    'next_post_number': 5,
    'digest_header': '',
    'digest_footer': FOOTER_20,
    'digest_members': {'carol@example.com': 0},
    'next_digest_number': 2,
    # SecurityManager.InitVars()
    'password': crypt.crypt('listpw', CRYPT_SALT),
    'passwords': {'alice@example.com': 'alicepw',
                  'bob.smith@example.com': 'bobpw',
                  'carol@example.com': 'carolpw'},
    # Archiver.InitVars()
    'archive': 1,
    'archive_private': 0,
    'archive_volume_frequency': 1,
    'clobber_date': 0,
    'public_archive_file_dir': '/home/mailman/archives/public',
    'private_archive_file_dir':
        '/home/mailman/archives/private/oldlist.mbox',
    'archive_directory': '/home/mailman/archives/private/oldlist',
    # ListAdmin.InitVars()
    'next_request_id': 8,
    # Bouncer.InitVars()
    'bounce_info': {'carol@example.com': [1012300000.0, 3.0, 4.0]},
    'bounce_processing': 1,
    'minimum_removal_date': 5,
    'minimum_post_count_before_bounce_action': 3,
    'automatic_bounce_action': 1,
    'max_posts_between_bounces': 5,
    # GatewayManager.InitVars()
    'nntp_host': '',
    'linked_newsgroup': '',
    'gateway_to_news': 0,
    'gateway_to_mail': 0,
    # Autoresponder.InitVars()
    'autorespond_postings': 0,
    'autorespond_admin': 0,
    'autorespond_requests': 0,
    'autoresponse_postings_text': '',
    'autoresponse_admin_text': '',
    'autoresponse_request_text': '',
    'autoresponse_graceperiod': 90,
    'postings_responses': {},
    'admin_responses': {},
    'request_responses': {},
    # The end of MailList.InitVars()
    'subject_prefix': '[Oldlist] ',
    'msg_header': '',
    'msg_footer': FOOTER_20,
}


# --------------------------------------------------------------------------
# The held requests, by shape.  Each record is (type, info).
#
# 2.0.13 ListAdmin.HoldSubscription(): info = (time, addr, password,
# digest), 4 items.  2.1a2 appended the language (5 items), 2.1a4 put
# the full name after the address (6 items, today's layout); 2.1 kept
# the marshal request.db until 2.1.5 (ListAdmin._UpdateRecords() and its
# comments).
SUB_4 = (SUBSCRIPTION, (1012345678.25, 'dave@example.com', 'davepw', 0))
SUB_5 = (SUBSCRIPTION, (1012345679.5, 'erin@example.com', 'erinpw', 1, 'de'))
SUB_6 = (SUBSCRIPTION, (1012345680.75, 'frank@example.com', 'Frank Old',
                        'frankpw', 0, 'fr'))
# 2.0.13 ListAdmin.HoldMessage(): info = (time, sender, subject, reason,
# filename, msgdata), 6 items; before 2.0beta3 the msgdata dict was
# missing (5 items, see 2.0.13 __handlepost()).  The file name is that of
# the message text in $prefix/data.  2.0's msgdata came from
# Message.Enqueue(mlist, tolist=1) in scripts/post.
HELD_5 = (HELDMSG, (1012345681.0, 'gina@example.com', 'Old style hold',
                    'Post by non-member to a members-only list',
                    'heldmsg-oldlist-6.txt'))
HELD_6 = (HELDMSG, (1012345682.125, 'hank@example.com', 'Too big',
                    "Message body is too big: 50000 bytes but there's a"
                    " limit of 40 KB",
                    'heldmsg-oldlist-7.txt',
                    {'listname': 'oldlist', 'tolist': 1}))
# 2.1 ListAdmin.HoldUnsubscription(): (UNSUBSCRIPTION, addr).
UNSUB = (UNSUBSCRIPTION, 'ivan@example.com')
# 2.1 ListAdmin.__closedb() adds this entry; 2.0 did not.
VERSION_ENTRY = (IGN, 1)

# request.db: marshal, every old shape.  2.0.13 __closedb() wrote the
# dict with marshal.dump() and no version entry.  No single release
# wrote all of these shapes, but each record is converted on its own,
# and a list upgraded through 2.1 alphas could hold several.
REQUEST_DB = {3: SUB_4, 4: SUB_5, 5: SUB_6, 6: HELD_5, 7: HELD_6}



def bare(record):
    """What 2.1.1-2.1.11 _UpdateRecords() stored: the new info alone."""
    op, info = record
    if op == SUBSCRIPTION and len(info) == 4:
        when, addr, passwd, digest = info
        return when, addr, '', passwd, digest, 'en'
    if op == SUBSCRIPTION and len(info) == 5:
        when, addr, passwd, digest, lang = info
        return when, addr, '', passwd, digest, lang
    if op == HELDMSG and len(info) == 5:
        return info + ({},)
    raise ValueError(record)


# request-buggy.pck: request.db above after bin/update of 2.1.5-2.1.11.
# Their _UpdateRecords() converted the 4- and 5-item records but stored
# the bare 6-tuple instead of (op, info) (fixed in 2.1.12, commits
# 01e744c4 and d971e808), left the 6-item records alone, and
# __closedb() pickled the dict with cPickle protocol 1 and the version
# entry.  The list's preferred_language was 'en'.
REQUEST_BUGGY = {'version': VERSION_ENTRY,
                 3: bare(SUB_4), 4: bare(SUB_5), 5: SUB_6,
                 6: bare(HELD_5), 7: HELD_6}

# request-new.pck: today's format (2.1.12 on), cPickle protocol 1.
REQUEST_NEW = {'version': VERSION_ENTRY, 5: SUB_6, 7: HELD_6, 8: UNSUB}


# --------------------------------------------------------------------------
# config-good.pck.last: a config.pck as 2.1.9 saved it (MailList.__save():
# cPickle protocol 1, data_version 96), trimmed to the attributes the
# tests look at; MailList.CheckVersion() fills the others from InitVars()
# and versions.Update().  The membership is in the OldStyleMemberships
# dicts of 2.1.
CONFIG_GOOD = {
    'data_version': 96,
    'real_name': 'Rescued',
    'owner': ['owner@example.com'],
    'moderator': [],
    'host_name': 'lists.example.com',
    'web_page_url': 'http://lists.example.com/mailman/',
    'description': 'A list saved by Mailman 2.1.9',
    'info': '',
    'subject_prefix': '[Rescued] ',
    'preferred_language': 'en',
    'available_languages': ['en'],
    'password': sha_new('listpw').hexdigest(),
    'members': {'alice@example.com': 0,
                'bob.smith@example.com': 'Bob.Smith@example.com'},
    'digest_members': {'carol@example.com': 0},
    'passwords': {'alice@example.com': 'alicepw',
                  'bob.smith@example.com': 'bobpw',
                  'carol@example.com': 'carolpw'},
    'user_options': {'carol@example.com': 8},
    'language': {'alice@example.com': 'en',
                 'bob.smith@example.com': 'en',
                 'carol@example.com': 'en'},
    'usernames': {'alice@example.com': 'Alice'},
    'bounce_info': {},
    'delivery_status': {},
    'useropts_version': 1,
    'next_request_id': 1,
}



def dump_marshal(obj):
    # Version 0: no interned strings, floats as text.  That is the format
    # of the interpreters 2.0 ran on (Python 1.5.2 to 2.3); version 1
    # (interning) came with 2.4.  Only dict order may differ.
    return marshal.dumps(obj, 0)



def dump_pickle(obj):
    return cPickle.dumps(obj, 1)



def corrupt(data):
    """A truncated pickle, as a crash in the middle of a write leaves."""
    cut = data[:len(data) // 2]
    try:
        cPickle.loads(cut)
    except (EOFError, ValueError, cPickle.UnpicklingError):
        return cut
    raise AssertionError('the truncated pickle still loads')


GOOD = dump_pickle(CONFIG_GOOD)


# --------------------------------------------------------------------------
# Queue files and pending databases of 2.0 and of 2.1 before 2.1.5, for
# tests/e2e/test_bin_update.py, which puts them into var/ and runs
# bin/update.  They name the list 'oldlist' on the host of the test site
# (tests/mmtest/mailflow.py HOST), so that today's runners can process
# the messages once bin/update has queued them again.
HOST = 'localhost.localdomain'
LISTADDR = '%s@%s' % (LISTNAME, HOST)

# 2.0.13 Message.Enqueue(): every queued message is two files in
# $prefix/qfiles: <sha>.msg, the text of the message as repr() of the
# rfc822-based Message gave it (the Unix From line, the header lines, a
# blank line, the body), and <sha>.db, a marshal dict of metadata that
# starts as {'listname', 'version': QFILE_SCHEMA_VERSION (2), 'filebase'}.
# Enqueue() writes the text to <sha>.msg.tmp and renames it; a crash
# between the two leaves the .tmp file behind.
QFILE_TIME_20 = 1012212000.0



def filebase_20(text):
    # Enqueue(): sha.new(text + mlist.internal_name() + `time.time()`)
    return sha_new(text + LISTNAME + repr(QFILE_TIME_20)).hexdigest()


# A post, as scripts/post queued it: msg.Enqueue(mlist, tolist=1).  The
# MTA's Unix From line is part of the text.
MSG_20_POST = (
    'From alice@example.com  Mon Jan 28 10:00:00 2002\n'
    'Return-Path: <alice@example.com>\n'
    'From: alice@example.com\n'
    'To: %(LISTADDR)s\n'
    'Subject: Queued by Mailman 2.0\n'
    'Message-ID: <q20-post@example.com>\n'
    'Date: Mon, 28 Jan 2002 10:00:00 +0000\n'
    '\n'
    'A post that Mailman 2.0 queued.\n' % globals())
# A non-member post that Hold.hold_for_approval() held (it stored the
# msgdata with 'rejection-notice', the NonMemberPost.rejection text) and
# the list owner approved: ListAdmin.__handlepost() read the held text
# back, set msgdata['approved'] = 1, dropped 'filebase' and called
# msg.Enqueue(self, newdata=msgdata).
MSG_20_APPROVED = (
    'From: outsider@example.org\n'
    'To: %(LISTADDR)s\n'
    'Subject: Approved by Mailman 2.0\n'
    'Message-ID: <q20-approved@example.com>\n'
    'Date: Mon, 28 Jan 2002 10:05:00 +0000\n'
    '\n'
    'A non-member post that Mailman 2.0 held and the owner approved.\n'
    % globals())
# A post whose delivery failed for one recipient: HandlerAPI.do_pipeline()
# got SomeRecipientsFailed from SMTPDirect, put 'SMTPDirect' back in
# front of the rest of the pipeline and DeliverToList() queued the message
# with that pipeline, the recipients that failed and the retry counters.
# CookHeaders and Decorate had rewritten the text (msgdata['_dirty']):
# the subject prefix, Sender and Errors-To, X-BeenThere and the other
# headers appended in that order, the List-* headers (in the order of a
# dict) and the default footer.
MSG_20_RETRY = (
    'From: alice@example.com\n'
    'To: %(LISTADDR)s\n'
    'Message-ID: <q20-retry@example.com>\n'
    'Date: Mon, 28 Jan 2002 10:10:00 +0000\n'
    'Subject: [Oldlist] Retried by Mailman 2.0\n'
    'Sender: oldlist-admin@%(HOST)s\n'
    'Errors-To: oldlist-admin@%(HOST)s\n'
    'X-BeenThere: %(LISTADDR)s\n'
    'X-Mailman-Version: 2.0.13\n'
    'Precedence: bulk\n'
    'List-Help: <mailto:oldlist-request@%(HOST)s?subject=help>\n'
    'List-Post: <mailto:%(LISTADDR)s>\n'
    'List-Subscribe: <http://%(HOST)s/mailman/listinfo/oldlist>,\n'
    '\t<mailto:oldlist-request@%(HOST)s?subject=subscribe>\n'
    'List-Id: <oldlist.%(HOST)s>\n'
    'List-Unsubscribe: <http://%(HOST)s/mailman/listinfo/oldlist>,\n'
    '\t<mailto:oldlist-request@%(HOST)s?subject=unsubscribe>\n'
    'List-Archive: <http://%(HOST)s/pipermail/oldlist/>\n'
    '\n'
    'A post whose delivery Mailman 2.0 retried.\n'
    '_______________________________________________\n'
    'Oldlist mailing list\n'
    '%(LISTADDR)s\n'
    'http://%(HOST)s/mailman/listinfo/oldlist\n' % globals())

QFILES_20 = []
for _text, _data in [
        (MSG_20_POST, {'tolist': 1}),
        (MSG_20_APPROVED, {
            'tolist': 1, 'approved': 1,
            'rejection-notice':
                'Non-members are not allowed to post messages to this list.'}),
        (MSG_20_RETRY, {
            'tolist': 1, 'original_sender': 'alice@example.com',
            'recips': ['bob@example.com'],
            'pipeline': ['SMTPDirect', 'AfterDelivery', 'Acknowledge'],
            'last_recip_count': 1,
            'deliver_until': QFILE_TIME_20 + 3 * 24 * 3600}),
        ]:
    _base = filebase_20(_text)
    _meta = {'listname': LISTNAME, 'version': 2, 'filebase': _base}
    _meta.update(_data)
    QFILES_20.append((_base, _text, _meta))
del _text, _data, _base, _meta

# The leftover of a crash in Enqueue() (see above): half a message text.
QFILE_20_TMP = (QFILES_20[0][0] + '.msg.tmp', MSG_20_POST[:120])



# 2.1.0-2.1.4 Switchboard: <received_time>+<sha>.pck holds the message
# object pickled with cPickle protocol 1 (SAVE_MSGS_AS_PICKLES; text
# queued with _plaintext went to a .msg file instead) and
# <received_time>+<sha>.db the metadata, a marshal dict
# (MarshalSwitchboard) whose received_time is stored as its repr()
# string, with 'version': QFILE_SCHEMA_VERSION (3) and without the keys
# that start with '_'.
#
# The message objects are instances of the classic classes
# Mailman.Message.Message and UserNotification, subclasses of email 2.5.4
# (the email package in 2.1.4's pythonlib) email.Message.Message, whose
# headers hold email.Header.Header instances with email.Charset.Charset
# instances in them.  The tool does not import Mailman or that email
# package: it gives the instances the state they had in 2.1.4, listed
# below, under the class names that cPickle records (classes made here
# and registered under those module names).  The state was checked
# against objects that the 2.1.4 code built with email 2.5.4.
def _module(name):
    if name not in sys.modules:
        sys.modules[name] = types.ModuleType(name)
        parent, _, child = name.rpartition('.')
        if parent:
            setattr(_module(parent), child, sys.modules[name])
    return sys.modules[name]



def _classic(module, name):
    klass = types.ClassType(name, (), {'__module__': module})
    setattr(_module(module), name, klass)
    return klass


EmailCharset = _classic('email.Charset', 'Charset')
EmailHeader = _classic('email.Header', 'Header')
MMMessage = _classic('Mailman.Message', 'Message')
MMUserNotification = _classic('Mailman.Message', 'UserNotification')
MMUserDesc = _classic('Mailman.UserDesc', 'UserDesc')

# email 2.5.4 Charset.__init__() state; 1 is email.Charset.QP.
CHARSET_STATE = {
    'us-ascii': {'input_charset': 'us-ascii', 'header_encoding': None,
                 'body_encoding': None, 'output_charset': None,
                 'input_codec': None, 'output_codec': None},
    'iso-8859-1': {'input_charset': 'iso-8859-1', 'header_encoding': 1,
                   'body_encoding': 1, 'output_charset': None,
                   'input_codec': 'iso-8859-1',
                   'output_codec': 'iso-8859-1'},
}



def charset_214(name):
    return types.InstanceType(EmailCharset, dict(CHARSET_STATE[name]))



def header_214(chunks, charset, continuation_ws, firstlinelen,
               maxlinelen):
    """An email 2.5.4 Header: chunks are (text, charset name) pairs.  The
    line lengths are those __init__() computed from MAXLINELEN (76), the
    header name and continuation_ws (a tab counts as 8)."""
    return types.InstanceType(EmailHeader, {
        '_charset': charset_214(charset),
        '_chunks': [(s, charset_214(c)) for s, c in chunks],
        '_continuation_ws': continuation_ws,
        '_firstlinelen': firstlinelen,
        '_maxlinelen': maxlinelen,
    })



def message_214(klass, headers, payload, charset=None, **extra):
    """A Mailman 2.1.4 Message: email 2.5.4 Message.__init__() state plus
    Mailman's __version__ (the email version, 2.5.4)."""
    state = {
        '__version__': (2, 5, 4),
        '_headers': headers,
        '_unixfrom': None,
        '_payload': payload,
        '_charset': charset and charset_214(charset),
        'preamble': None,
        'epilogue': None,
        '_default_type': 'text/plain',
    }
    state.update(extra)
    return types.InstanceType(klass, state)


QFILE_TIME_214 = 1075000000.25
# qfiles/out: a post after the 2.1.4 incoming pipeline.  scripts/post had
# queued the text (_plaintext); IncomingRunner parsed it into a Message;
# CookHeaders.prefix_subject() replaced the Subject with a Header made by
# uheader() (iso-8859-1 for an English list, continuation_ws '\t',
# header name 'Subject') with the decoded subject appended (both chunks
# stored as us-ascii) and added X-BeenThere, X-Mailman-Version,
# Precedence, List-Id and the RFC 2369 headers (in the order of a dict);
# CalcRecips set the recipients; ToOutgoing queued it in qfiles/out.  The
# footer is not there yet: 2.1.4's SMTPDirect decorated the message when
# it delivered it (the GLOBAL_PIPELINE had no Decorate).
OUT_214 = message_214(MMMessage, [
    ('From', 'alice@example.com'),
    ('To', LISTADDR),
    ('Message-ID', '<q214-out@example.com>'),
    ('Date', 'Sun, 25 Jan 2004 03:06:40 +0000'),
    ('Subject', header_214([('[Oldlist] ', 'us-ascii'),
                            ('Queued by Mailman 2.1.4', 'us-ascii')],
                           'iso-8859-1', '\t', 67, 68)),
    ('X-BeenThere', LISTADDR),
    ('X-Mailman-Version', '2.1.4'),
    ('Precedence', 'list'),
    ('List-Id', '<oldlist.%s>' % HOST),
    ('List-Unsubscribe',
     '<http://%s/mailman/listinfo/oldlist>,\n'
     '\t<mailto:oldlist-request@%s?subject=unsubscribe>' % (HOST, HOST)),
    ('List-Archive', '<http://%s/pipermail/oldlist>' % HOST),
    ('List-Post', '<mailto:%s>' % LISTADDR),
    ('List-Help', '<mailto:oldlist-request@%s?subject=help>' % HOST),
    ('List-Subscribe',
     '<http://%s/mailman/listinfo/oldlist>,\n'
     '\t<mailto:oldlist-request@%s?subject=subscribe>' % (HOST, HOST)),
], 'A post that Mailman 2.1.4 queued for delivery.\n')
OUT_214_DATA = {
    'listname': LISTNAME, 'tolist': 1,
    'received_time': repr(QFILE_TIME_214), 'version': 3,
    'original_sender': 'alice@example.com',
    'origsubj': 'Queued by Mailman 2.1.4',
    'recips': ['alice@example.com', 'bob@example.com'],
}

# qfiles/virgin: a welcome message, a UserNotification as
# Deliverer.SendSubscribeAck() made it (lang 'en': us-ascii payload and
# Subject) and UserNotification.send() queued it with
# _enqueue(): recips, nodecorate and reduced_list_headers.
VIRGIN_214 = message_214(MMUserNotification, [
    ('MIME-Version', '1.0'),
    ('Content-Type', 'text/plain; charset="us-ascii"'),
    ('Content-Transfer-Encoding', '7bit'),
    ('Subject', header_214([('Welcome to the "Oldlist" mailing list',
                             'us-ascii')], 'us-ascii', ' ', 67, 75)),
    ('From', 'oldlist-request@%s' % HOST),
    ('To', 'bob@example.com'),
    ('Message-ID', '<mailman.1.1075000100.4242.oldlist@%s>' % HOST),
    ('Date', 'Sun, 25 Jan 2004 03:08:20 +0000'),
    ('Precedence', 'bulk'),
], 'Welcome to the Oldlist@%s mailing list!\n' % HOST, 'us-ascii',
    recips=['bob@example.com'])
VIRGIN_214_DATA = {
    'listname': LISTNAME, 'recips': ['bob@example.com'], 'nodecorate': 1,
    'reduced_list_headers': 1, 'received_time': repr(QFILE_TIME_214 + 100),
    'version': 3,
}



def filebase_214(when, pickled):
    # Switchboard.enqueue(): `rcvtime` + '+' + sha.new(hashfood), hashfood
    # being msgsave + listname + `now`
    return repr(when) + '+' + sha_new(pickled + LISTNAME +
                                      repr(when)).hexdigest()


QFILES_214 = []
for _queue, _msg, _data in [('out', OUT_214, OUT_214_DATA),
                            ('virgin', VIRGIN_214, VIRGIN_214_DATA)]:
    _pickled = dump_pickle(_msg)
    _base = filebase_214(float(_data['received_time']), _pickled)
    QFILES_214.append((_queue, _base, _pickled, dump_marshal(_data)))
del _queue, _msg, _data, _pickled, _base

# qfiles/out/<...>.bak: what a bug of 2.1.9 left behind (bin/update
# removes these unread).  2.1.6-2.1.9 Switchboard.dequeue() renamed the
# .pck file to .bak while the message was processed; the file holds the
# message text and the metadata, two cPickle protocol 1 pickles.
BAK_219 = (
    repr(1170000000.5) + '+' + sha_new('bak').hexdigest() + '.bak',
    dump_pickle('From: alice@example.com\nTo: %s\nSubject: Left over by'
                ' Mailman 2.1.9\n\nA backup file.\n' % LISTADDR) +
    dump_pickle({'listname': LISTNAME, 'tolist': 1, '_parsemsg': True,
                 'received_time': 1170000000.5, 'version': 3}))


# data/pending_subscriptions.db: the pending subscriptions of 2.0.13
# (Pending.Pending), a marshal dict of cookie (a 6-digit int) to
# (address, password, digest, time of the request) -- MailList's
# Pending().new(name, password, digest) plus the time -- and
# 'lastculltime'.
PENDING_TIME_20 = 1012345600
PENDING_20 = {
    'lastculltime': PENDING_TIME_20 - 600,
    123456: ('victor@example.com', 'victorpw', 0, PENDING_TIME_20),
    234567: ('alice@example.com', 'alicepw', 1, PENDING_TIME_20 + 60),
}


# data/pending.pck: the site-wide pending database of 2.1.0-2.1.4
# (Mailman/Pending.py), cPickle.dump() with protocol 0: cookie (a sha
# hexdigest) -> the record that Pending.new() got, 'evictions' (cookie ->
# time) and 'version' (PENDING_FILE_SCHEMA_VERSION, 1).  The records, by
# their callers: SUBSCRIPTION (MailList: a UserDesc instance),
# UNSUBSCRIPTION (MailList: the address), CHANGE_OF_ADDRESS (MailList:
# old address, new address, globally), RE_ENABLE (Bouncer: list name and
# member) and HELD_MESSAGE (Hold.py: the request id).  Request 1 is held
# twice (two notices of the same id); request 99 is held by no list; the
# last record is empty, as only a damaged file would hold it.
PENDING_TIME_214 = 1075000000.0



def cookie_214(n):
    return sha_new('pending %d' % n).hexdigest()



def userdesc_214(address, fullname, password, digest, language):
    # Mailman 2.1.4 UserDesc.__init__() sets the attributes it is given.
    return types.InstanceType(MMUserDesc, {
        'address': address, 'fullname': fullname, 'password': password,
        'digest': digest, 'language': language})


PENDING_214_RECORDS = [
    ('S', userdesc_214('victor@example.com', 'Victor Old', 'victorpw', 0,
                       'en')),
    ('S', userdesc_214('alice@example.com', 'Alice Old', 'alicepw', 1,
                       'en')),
    ('U', 'alice@example.com'),
    ('C', 'alice@example.com', 'alice@example.net', 0),
    ('E', LISTNAME, 'bob@example.com'),
    ('H', 1),
    ('H', 1),
    ('H', 99),
    (),
]
PENDING_214 = {'evictions': {}, 'version': 1}
for _n, _record in enumerate(PENDING_214_RECORDS):
    PENDING_214[cookie_214(_n)] = _record
    PENDING_214['evictions'][cookie_214(_n)] = (
        PENDING_TIME_214 + _n + 3 * 24 * 3600)
del _n, _record



def queue_files():
    """(file, bytes, what, writer) of the queue files."""
    found = []
    for base, text, meta in QFILES_20:
        what = 'qfiles of 2.0: %s, %s' % (
            text.split('Subject: ', 1)[1].split('\n', 1)[0],
            ', '.join(sorted(k for k in meta
                             if k not in ('listname', 'version',
                                          'filebase'))))
        found.append(('qfiles-2.0/%s.msg' % base, text, what + ' (text)',
                      'Mailman 2.0.13 Message.Enqueue()'))
        found.append(('qfiles-2.0/%s.db' % base, dump_marshal(meta),
                      what + ' (metadata)',
                      'Mailman 2.0.13 Message.Enqueue() (marshal)'))
    found.append(('qfiles-2.0/' + QFILE_20_TMP[0], QFILE_20_TMP[1],
                  'half a message text', 'a crash in Mailman 2.0.13'
                  ' Message.Enqueue()'))
    for queue, base, pickled, meta in QFILES_214:
        what = {'out': 'a post after the incoming pipeline, Subject a'
                       ' Header',
                'virgin': 'a UserNotification (welcome), Subject a'
                          ' Header'}[queue]
        found.append(('qfiles-2.1/%s/%s.pck' % (queue, base), pickled,
                      what + ' (message object)',
                      'Mailman 2.1.4 Switchboard.enqueue() (cPickle'
                      ' protocol 1, email 2.5.4 classes)'))
        found.append(('qfiles-2.1/%s/%s.db' % (queue, base), meta,
                      what + ' (metadata)',
                      'Mailman 2.1.4 MarshalSwitchboard (marshal)'))
    found.append(('qfiles-2.1/out/' + BAK_219[0], BAK_219[1],
                  'a backup file left behind', 'Mailman 2.1.9'
                  ' Switchboard.dequeue() (cPickle protocol 1)'))
    return found


# (file, bytes, what it holds, which code wrote that format)
FILES = [
    ('config.db', dump_marshal(CONFIG_DB),
     'list "Oldlist", data_version 21: members alice, Bob.Smith (case kept'
     ' in the value), digest member carol, clear-text passwords, 2.0'
     ' bounce lists, the list password as 2.0 stored it with crypt()'
     ' (Python 3.13 has no crypt module), member_posting_only with'
     ' posters and forbidden_posters, ISO-8859-1 description',
     'Mailman 2.0.13 MailList.Save() (marshal)'),
    ('request.db', dump_marshal(REQUEST_DB),
     'held requests 3-7: subscriptions of 4, 5 and 6 items, held messages'
     ' of 5 and 6 items, no version entry',
     'Mailman 2.0.13 ListAdmin.__closedb() (marshal); 5/6-item'
     ' subscriptions: 2.1a2-2.1.4'),
    ('request-buggy.pck', dump_pickle(REQUEST_BUGGY),
     'request.db converted with the 2.1.1-2.1.11 bug: 3, 4 and 6 are bare'
     ' 6-tuples, 5 and 7 (op, info), version entry',
     'Mailman 2.1.5-2.1.11 ListAdmin._UpdateRecords() and __closedb()'
     ' (cPickle protocol 1)'),
    ('request-new.pck', dump_pickle(REQUEST_NEW),
     'held requests 5, 7 and the unsubscription 8 in today\'s format,'
     ' version entry',
     'Mailman 2.1.12 and later ListAdmin.__closedb() (cPickle protocol 1)'),
    ('config-good.pck.last', GOOD,
     'list "Rescued", data_version 96, members alice, Bob.Smith, digest'
     ' member carol (attributes trimmed)',
     'Mailman 2.1.9 MailList.__save() (cPickle protocol 1)'),
    ('config-corrupt.pck', corrupt(GOOD),
     'the first half of config-good.pck.last: a truncated pickle',
     'a crash during MailList.__save()'),
    ('pending_subscriptions.db', dump_marshal(PENDING_20),
     'pending subscriptions 123456 (victor) and 234567 (alice, digest),'
     ' lastculltime',
     'Mailman 2.0.13 Pending.Pending (marshal)'),
    ('pending.pck', cPickle.dumps(PENDING_214, 0),
     'site-wide pending confirmations: subscriptions of victor and alice'
     ' (UserDesc instances), unsubscription and change of address of'
     ' alice, re-enable of bob on oldlist, held messages 1 (twice) and 99,'
     ' an empty record',
     'Mailman 2.1.4 Pending._save() (cPickle protocol 0)'),
] + queue_files()

MANIFEST_HEAD = """\
Old-format list data, written by tests/tools/mkoldfmt.py under Python %s
(marshal version 0, cPickle protocol 1 unless noted).  The descriptions in
that tool are the source of truth; tests/unit/test_upgrade_records.py
copies these files into list directories, tests/e2e/test_bin_update.py
the pending databases into data/ and the qfiles-* trees into qfiles/
(2.0: qfiles/ itself).  Python 2.7's marshal stands in for the
older interpreters that 2.0 ran on: version 0 is their format (floats as
text, no interning); only the order of dict entries may differ.

file size: what it holds; which code wrote that format
"""



def main(argv):
    if len(argv) != 2:
        sys.stderr.write('usage: python2 mkoldfmt.py OUTDIR\n')
        return 2
    if sys.version_info[0] != 2:
        sys.stderr.write('mkoldfmt.py must be run with Python 2\n')
        return 2
    # Fix the dict order (and so the bytes) of what marshal and cPickle
    # write: the same tool writes the same files.
    if os.environ.get('PYTHONHASHSEED') != '0':
        os.environ['PYTHONHASHSEED'] = '0'
        os.execv(sys.executable, [sys.executable] + argv)
    outdir = argv[1]
    if not os.path.isdir(outdir):
        os.makedirs(outdir)
    lines = [MANIFEST_HEAD % sys.version.split()[0]]
    for name, data, what, writer in FILES:
        path = os.path.join(outdir, name)
        if not os.path.isdir(os.path.dirname(path)):
            os.makedirs(os.path.dirname(path))
        fp = open(path, 'wb')
        try:
            fp.write(data)
        finally:
            fp.close()
        lines.append('%s %d: %s; %s\n' % (name, len(data), what, writer))
    fp = open(os.path.join(outdir, 'MANIFEST.txt'), 'w')
    try:
        fp.write(''.join(lines))
    finally:
        fp.close()
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv))
