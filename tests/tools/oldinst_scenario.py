# -*- coding: utf-8 -*-
"""The scenario that tests/tools/mkoldinst.py plays in an old release.

The data (list settings, members, text) is shared with the generator,
which imports this module under Python 3.  The functions below are run
inside the old release under Python 2.7 (or mailman2-python3 under
Python 3) with

    bin/withlist -l -r oldinst_scenario.FUNC LISTNAME [ARGS]

for what no command-line tool does in every release: members with
their options and passwords, bounce information, held and pending
requests and a shunted message.  They use only APIs that exist in the
release they run in; a step the release cannot do is printed as
"SKIP: <step>" and ends up in the manifest.  Mailman is imported
inside the functions only, so that the generator can import the data.
"""
from __future__ import print_function

import os
import time

# -- text -------------------------------------------------------------

# Everything the russian list keeps as text, in the list's charset
# (koi8-r up to 2.1.18, utf-8 from 2.1.19) where the list stores it.
RUSSIAN = {
    'description': u'Русский список рассылки',
    'info': u'Здесь обсуждают всё по-русски.\nПишите письма в КОИ-8.',
    'welcome_msg': u'Добро пожаловать в рассылку "Русский"!',
    'autoresponse_postings_text': u'Спасибо за письмо, мы ответим позже.',
    'autoresponse_admin_text': u'Владелец рассылки получил ваше письмо.',
    'autoresponse_request_text': u'Ваш запрос получен.',
    'msg_header': u'Сообщение рассылки "Русский"',
    'msg_footer': u'_______________________________________________\n'
                  u'Рассылка %(real_name)s\n'
                  u'%(web_page_url)slistinfo%(cgiext)s/%(_internal_name)s',
    'digest_header': u'Дайджест рассылки "Русский"',
    'digest_footer': u'Конец дайджеста',
    'listinfo': u'<p>Добро пожаловать на страницу рассылки "Русский".</p>',
    # Mail (always koi8-r: the mail clients of the time)
    'subject_hello': u'Привет всем',
    'body_hello': u'Здравствуйте!\nЭто первое письмо в рассылке.\n',
    'body_reply': u'И вам привет!\nОтвечаю на первое письмо.\n',
    'subject_question': u'Вопрос о кодировке',
    'body_question': u'Почему письма приходят в КОИ-8?\n',
    'subject_held': u'Можно вопрос?',
    'body_held': u'Я не подписан, но хочу спросить.\n',
    'subject_queued': u'Письмо в очереди',
    'body_queued': u'Это письмо осталось в очереди.\n',
}

GERMAN = {
    'description': u'Reichhaltige Liste für Übergänge',
    'info': u'Diese Liste prüft Umlaute: äöüß ÄÖÜ.\n'
            u'Japanisch: 日本語のテキスト.',
    'topic_desc': u'Ankündigungen',
    'msg_footer': u'_______________________________________________\n'
                  u'%(real_name)s Mailingliste\n'
                  u'Für %(user_name)s <%(user_address)s>: '
                  u'%(user_optionsurl)s\n',
    'digest_header': u'Zusammenfassung von %(real_name)s',
    'digest_footer': u'Ende der Zusammenfassung',
    'autoresponse_postings_text': u'Danke für Ihre Nachricht.',
    'autoresponse_admin_text': u'Der Besitzer bekommt Ihre Nachricht.',
    'autoresponse_request_text': u'Ihre Anfrage ist angekommen.',
    'subject_umlaut': u'Grüße aus Köln',
    'body_umlaut': u'Schöne Grüße aus Köln, wo es heute regnet.\n',
}

# The Japanese part of rich's info: a German (iso-8859-1) admin page
# cannot hold it, so the browser sent character references, which the
# old releases stored verbatim.
JAPANESE_NCR = u'&#26085;&#26412;&#35486;&#12398;&#12486;&#12461;' \
               u'&#12473;&#12488;'

# -- lists ------------------------------------------------------------

LIST_LANGUAGE = {'plain': 'en', 'rich': 'de', 'priv': 'en', 'russian': 'ru'}
LISTS = ['plain', 'rich', 'priv', 'russian']
OWNER = 'owner@example.com'
LIST_PASSWORD = 'listpass'
DOMAIN = 'localhost.localdomain'

DEFER, APPROVE, REJECT, DISCARD, ACCEPT, HOLD = 0, 1, 2, 3, 6, 7



def settings(listname):
    """The (attribute, value) pairs that config_list -i sets on the list;
    str values are text, which the generator encodes in the list's
    charset."""
    if listname == 'rich':
        g = GERMAN
        info = g['info'].replace(u'日本語のテキスト', JAPANESE_NCR)
        return [
            ('preferred_language', 'de'),
            ('available_languages', ['de', 'en', 'ja']),
            ('description', g['description']),
            ('info', info),
            ('subject_prefix', '[rich] '),
            ('topics_enabled', 1),
            ('topics', [('Announcements', 'announce|ankuendigung',
                         g['topic_desc'], False),
                        ('Bugs', 'bug|fehler', u'Fehlerberichte', False)]),
            ('accept_these_nonmembers',
             ['friend@example.net', r'^.*@partner\.example\.org$']),
            ('hold_these_nonmembers',
             ['suspect@example.net', r'^.*@doubtful\.example\.org$']),
            ('ban_list', ['spammer@example.com',
                          r'^.*@spam\.example\.com$']),
            ('header_filter_rules',
             [('^X-Spam-Flag: YES', HOLD, False),
              ('^Subject: .*viagra', DISCARD, False)]),
            ('bounce_matching_headers',
             u'From: .*@bounce-me\\.example\\.com\n'
             u'X-Spam-Status: Yes\n'),
            ('personalize', 1),
            ('msg_footer', g['msg_footer']),
            ('digestable', 1),
            ('digest_is_default', 0),
            ('mime_is_default_digest', 1),
            ('digest_size_threshhold', 200),
            ('digest_send_periodic', 0),
            ('digest_header', g['digest_header']),
            ('digest_footer', g['digest_footer']),
            ('digest_volume_frequency', 1),
            ('autorespond_postings', 1),
            ('autoresponse_postings_text',
             g['autoresponse_postings_text']),
            ('autorespond_admin', 1),
            ('autoresponse_admin_text', g['autoresponse_admin_text']),
            ('autorespond_requests', 1),
            ('autoresponse_request_text', g['autoresponse_request_text']),
            ('umbrella_list', 1),
            ('umbrella_member_suffix', '-owner'),
            ('max_message_size', 100),
            ('archive_volume_frequency', 1),
        ]
    if listname == 'priv':
        return [
            ('description', u'Private list'),
            ('advertised', 0),
            ('archive_private', 1),
            ('private_roster', 2),
            ('subscribe_policy', 2),
            ('unsubscribe_policy', 1),
            ('obscure_addresses', 1),
            ('archive_volume_frequency', 1),
        ]
    if listname == 'russian':
        r = RUSSIAN
        return [
            ('preferred_language', 'ru'),
            ('available_languages', ['ru', 'en']),
            ('description', r['description']),
            ('info', r['info']),
            ('subject_prefix', '[russian] '),
            ('welcome_msg', r['welcome_msg']),
            ('msg_header', r['msg_header']),
            ('msg_footer', r['msg_footer']),
            ('digest_header', r['digest_header']),
            ('digest_footer', r['digest_footer']),
            ('autorespond_postings', 1),
            ('autoresponse_postings_text', r['autoresponse_postings_text']),
            ('autorespond_admin', 1),
            ('autoresponse_admin_text', r['autoresponse_admin_text']),
            ('autorespond_requests', 1),
            ('autoresponse_request_text', r['autoresponse_request_text']),
            ('archive_volume_frequency', 1),
        ]
    return []


# -- members ----------------------------------------------------------

# (address, real name, language or None for the list's, flags, password)
# Flags: digest, plain (plain-text digest), mod (moderated), byuser,
# byadmin (delivery disabled).  The real name goes through
# Utils.canonstr() as the admin's mass subscription page does.
MEMBERS = {
    'plain': [
        ('paula@example.com', u'Paula Plain', None, '', 'paula-pw'),
        ('quentin@example.com', u'Quentin Quitting', None, '',
         'quentin-pw'),
        ('rachel@example.com', u'Rachel Moving', None, '', 'rachel-pw'),
    ],
    'rich': [
        ('alice@example.com', u'Alice Example', None, '', 'alice-pw'),
        ('Bob.Upper@Example.COM', u'Bob Upper', 'en', '', 'bob-pw'),
        ('carol@example.com', u'Carol Müller', None, 'digest', 'carol-pw'),
        ('dave@example.com', u'Dave Plain', 'en', 'digest plain',
         'dave-pw'),
        ('erin@example.com', u'Erin Away', None, 'byuser', 'erin-pw'),
        ('frank@example.com', u'Frank Stopped', None, 'byadmin',
         'frank-pw'),
        ('grace@example.com', u'Grace Bouncing', None, '', 'grace-pw'),
        ('heidi@example.com', u'Heidi Moderated', None, 'mod', 'heidi-pw'),
        ('ivan@example.com', u'Ivan Bouncy', None, '', 'ivan-pw'),
        ('Joerg.Gross@Example.DE', u'Jörg Groß', None, '', 'joerg-pw'),
        ('kenji@example.jp', u'山田健二', 'ja', '', 'kenji-pw'),
        ('priv@' + DOMAIN, u'', 'en', '', 'umbrella-pw'),
    ],
    'priv': [
        ('sam@example.com', u'Sam Private', None, '', 'sam-pw'),
        ('tina@example.com', u'Tina Leaving', None, '', 'tina-pw'),
    ],
    'russian': [
        ('ivanov@example.ru', u'Иван Иванов', None, '', 'ivanov-pw'),
        ('Petrov@Example.RU', u'Пётр Петров', None, 'digest', 'petrov-pw'),
        ('sidorova@example.ru', u'Анна Сидорова', None, 'digest plain',
         'sidorova-pw'),
        ('john@example.com', u'John Smith', 'en', '', 'john-pw'),
    ],
}

# Members that bin/add_members subscribes (its real names are not
# canonicalised: they stay in the encoding of the input file); their
# passwords are set afterwards with set_passwords.
CLI_MEMBERS = {
    'russian': [
        ('smirnov@example.ru', u'Сергей Смирнов', '', 'smirnov-pw'),
        ('kuznetsova@example.ru', u'Ольга Кузнецова', 'digest',
         'kuznetsova-pw'),
    ],
}

# Requests left waiting.
HELD_SUBSCRIPTION = ('uma@example.com', u'Uma Waiting', 'uma-pw')
HELD_UNSUBSCRIPTION = 'tina@example.com'
PENDING_SUBSCRIPTION = ('victor@example.com', u'Victor Pending',
                        'victor-pw')
PENDING_UNSUBSCRIPTION = 'quentin@example.com'
PENDING_ADDRESS_CHANGE = ('rachel@example.com', 'rachel@example.org')
BOUNCE_SCORED = 'ivan@example.com'
BOUNCE_DISABLED = 'grace@example.com'


# -- withlist callables (Python 2.7, inside the old release) -----------



def _skip(step, why):
    print('SKIP: %s (%s)' % (step, why))



def _charset(mlist, lang):
    from Mailman import Utils
    cs = Utils.GetCharSet(lang or mlist.preferred_language)
    if cs == 'us-ascii':
        cs = 'iso-8859-1'
    return cs



def add_members(mlist):
    """Subscribe MEMBERS[list] with fixed passwords and options."""
    from Mailman import mm_cfg, MemberAdaptor, Utils
    from Mailman.UserDesc import UserDesc
    name = mlist.internal_name()
    warned = []
    for addr, fullname, lang, flags, password in MEMBERS.get(name, []):
        lang = lang or mlist.preferred_language
        if str is bytes:
            # mailman2-python3 gets the browser's text decoded.
            fullname = fullname.encode(_charset(mlist, lang))
        if hasattr(Utils, 'canonstr'):
            fullname = Utils.canonstr(fullname, lang)
        elif fullname and not warned:
            # The admin page of such a release stored the name as the
            # browser sent it: bytes in the page's charset.
            warned.append(addr)
            _skip('%s/canonstr-names' % name,
                  'no Utils.canonstr: names stored as bytes')
        flags = flags.split()
        # No welcome message: the bundled email package of old releases
        # wants the JapaneseCodecs package, which Python 2.7 lacks.
        mlist.ApprovedAddMember(
            UserDesc(addr, fullname, password, 'digest' in flags, lang),
            0, 0)
        mlist.setMemberOption(addr, mm_cfg.DisableMime, 'plain' in flags)
        if 'mod' in flags:
            mlist.setMemberOption(addr, mm_cfg.Moderate, 1)
        for flag, status in (('byuser', 'BYUSER'), ('byadmin', 'BYADMIN')):
            if flag in flags:
                if hasattr(MemberAdaptor, status):
                    mlist.setDeliveryStatus(
                        addr, getattr(MemberAdaptor, status))
                else:
                    _skip('%s/nomail-%s' % (name, flag),
                          'no MemberAdaptor.' + status)
    mlist.Save()



def set_passwords(mlist):
    """Fixed passwords for the members bin/add_members subscribed."""
    for addr, fullname, flags, password in \
            CLI_MEMBERS.get(mlist.internal_name(), []):
        mlist.setMemberPassword(addr, password)
    mlist.Save()



def bounces(mlist):
    """A bounce score on one member, a probe and a disabling bounce on
    another, as BounceRunner records them."""
    from Mailman import Message, MemberAdaptor
    name = mlist.internal_name()
    msg = Message.Message()
    msg['From'] = 'MAILER-DAEMON@example.com'
    msg['To'] = mlist.GetBouncesEmail()
    msg['Subject'] = 'Undelivered Mail Returned to Sender'
    msg.set_payload('This is the mail system.\n')
    mlist.registerBounce(BOUNCE_SCORED, msg, 1.0)
    mlist.registerBounce(BOUNCE_DISABLED, msg,
                         mlist.bounce_score_threshold)
    if mlist.getDeliveryStatus(BOUNCE_DISABLED) == MemberAdaptor.ENABLED:
        # The score reached the threshold and a probe went out; its bounce
        # disables the member (BounceRunner._probe_bounce).
        if hasattr(mlist, 'disableBouncingMember'):
            info = mlist.getBounceInfo(BOUNCE_DISABLED)
            mlist.disableBouncingMember(BOUNCE_DISABLED, info, msg)
        else:
            _skip('%s/nomail-bybounce' % name, 'member not disabled')
    if not hasattr(mlist, 'sendProbe'):
        _skip('%s/bounce-probe' % name, 'no MailList.sendProbe')
    mlist.Save()



def held_requests(mlist):
    """A subscription and an unsubscription awaiting the moderator, as
    the subscribe and options pages leave them."""
    from Mailman import Errors
    from Mailman.UserDesc import UserDesc
    name = mlist.internal_name()
    addr, fullname, password = HELD_SUBSCRIPTION
    lang = mlist.preferred_language
    try:
        mlist.AddMember(UserDesc(addr, fullname, password, 0, lang),
                        'held_requests')
    except Errors.MMNeedApproval:
        pass
    else:
        _skip('%s/held-subscription' % name, 'not held')
    # DeleteMember raises MMNeedApproval where it honours
    # unsubscribe_policy; without the attribute it would just remove
    # the member.
    if hasattr(mlist, 'unsubscribe_policy'):
        try:
            mlist.DeleteMember(HELD_UNSUBSCRIPTION, 'held_requests')
        except Errors.MMNeedApproval:
            pass
        else:
            _skip('%s/held-unsubscription' % name,
                  'DeleteMember did not hold it; member removed')
    else:
        _skip('%s/held-unsubscription' % name, 'no unsubscribe_policy')
    mlist.Save()



def held_confirmation(mlist):
    """Check that holding a post pended a held-message confirmation
    (the cookie in the notice to the poster): per list in pending.pck
    from 2.1.5, in the site-wide data/pending.pck before."""
    try:
        import cPickle
    except ImportError:
        import pickle as cPickle
    from Mailman import mm_cfg, Pending
    name = mlist.internal_name()
    op = getattr(Pending, 'HELD_MESSAGE', None)
    if op is None:
        _skip('%s/held-message-confirmation' % name,
              'no Pending.HELD_MESSAGE')
        return
    path = os.path.join(mlist.fullpath(), 'pending.pck')
    if not os.path.exists(path):
        path = os.path.join(mm_cfg.DATA_DIR, 'pending.pck')
    db = {}
    if os.path.exists(path):
        fp = open(path, 'rb')
        try:
            db = cPickle.load(fp)
        finally:
            fp.close()
    ids = mlist.GetHeldMessageIds()
    found = [k for k, v in db.items()
             if isinstance(v, tuple) and v[:1] == (op,) and v[1:2] and
             v[1] in ids]
    if not found:
        _skip('%s/held-message-confirmation' % name, 'none pended')



def pending(mlist):
    """Confirmations a member has not answered yet: subscription,
    unsubscription and address change."""
    from Mailman import Errors
    from Mailman.UserDesc import UserDesc
    name = mlist.internal_name()
    addr, fullname, password = PENDING_SUBSCRIPTION
    try:
        mlist.AddMember(UserDesc(addr, fullname, password, 0,
                                 mlist.preferred_language), 'pending')
    except Errors.MMSubscribeNeedsConfirmation:
        pass
    else:
        _skip('%s/pending-subscription' % name, 'not pended')
    if hasattr(mlist, 'ConfirmUnsubscription'):
        mlist.ConfirmUnsubscription(PENDING_UNSUBSCRIPTION)
    else:
        _skip('%s/pending-unsubscription' % name,
              'no MailList.ConfirmUnsubscription')
    old, new = PENDING_ADDRESS_CHANGE
    if hasattr(mlist, 'ChangeMemberAddress'):
        mlist.ChangeMemberAddress(old, new, 0)
    else:
        _skip('%s/pending-address-change' % name,
              'no MailList.ChangeMemberAddress')
    mlist.Save()



def shunt(mlist, path):
    """Put the message in path into qfiles/shunt, as a runner does when
    its handler fails (the metadata of a message from qfiles/in)."""
    from Mailman import mm_cfg, Message
    from Mailman.Queue.Switchboard import Switchboard
    import email
    fp = open(path)
    try:
        msg = email.message_from_file(fp, Message.Message)
    finally:
        fp.close()
    Switchboard(mm_cfg.SHUNTQUEUE_DIR).enqueue(
        msg, listname=mlist.internal_name(), tolist=1,
        received_time=time.time(), whichq=mm_cfg.INQUEUE_DIR)
