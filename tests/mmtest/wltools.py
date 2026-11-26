"""Callables for ``bin/withlist -l -r mmtest.wltools.<name> <list> ...``.

They run inside the withlist subprocess (which is where Mailman is
imported), never in the test process: Mailman is imported lazily inside
the functions.  They exist for per-member flags that no command line tool
can set.
"""
from __future__ import print_function

import binascii
import os
import re
import sys
import time



def set_member_option(mlist, address, option, value):
    """Set member option ``option`` (a mm_cfg name such as 'Moderate',
    'AcknowledgePosts', 'DontReceiveOwnPosts') to ``value`` ('1' or '0')."""
    from Mailman import mm_cfg
    mlist.setMemberOption(address, getattr(mm_cfg, option), int(value))
    mlist.Save()



def set_member_topics(mlist, address, topics):
    """Set the member's topics of interest; ``topics`` is a comma separated
    string of topic names."""
    mlist.setMemberTopics(address, [t for t in topics.split(',') if t])
    mlist.Save()



def set_delivery_status(mlist, address, status):
    """Set the delivery status of a member: ``status`` is the name of a
    MemberAdaptor constant (ENABLED, BYUSER, BYADMIN, BYBOUNCE, UNKNOWN)."""
    from Mailman import MemberAdaptor
    mlist.setDeliveryStatus(address, getattr(MemberAdaptor, status))
    mlist.Save()



def age_bounce_info(mlist, address, days):
    """Move the date of the member's last bounce ``days`` days into the
    past, so that time based bounce handling can be tested without
    waiting."""
    info = mlist.getBounceInfo(address)
    info.date = time.localtime(time.time() - int(days) * 86400)[:3]
    mlist.setBounceInfo(address, info)
    mlist.Save()



def set_member_password(mlist, address, password):
    """Give a member a known password (add_members assigns random ones)."""
    mlist.setMemberPassword(address, password)
    mlist.Save()



def member_info(mlist, address):
    """Print what the list stores about a member as ``key=value`` lines:
    options (names of the set option flags), delivery (name of the delivery
    status), language, topics, name_type (str, unicode or None) and
    name_hex (the stored real name as hex of its bytes; UTF-8 when it is
    stored as text)."""
    from Mailman import mm_cfg
    from Mailman import MemberAdaptor
    names = ['Digests', 'DisableMime', 'DontReceiveOwnPosts',
             'AcknowledgePosts', 'ConcealSubscription',
             'SuppressPasswordReminder', 'ReceiveNonmatchingTopics',
             'DontReceiveDuplicates', 'Moderate']
    flags = [n for n in names
             if mlist.getMemberOption(address, getattr(mm_cfg, n))]
    status = mlist.getDeliveryStatus(address)
    delivery = [n for n in ('ENABLED', 'UNKNOWN', 'BYUSER', 'BYADMIN',
                            'BYBOUNCE')
                if getattr(MemberAdaptor, n) == status][0]
    print('options=' + ','.join(flags))
    print('delivery=' + delivery)
    print('language=' + mlist.getMemberLanguage(address))
    print('topics=' + ','.join(mlist.getMemberTopics(address)))
    name = mlist.getMemberName(address)
    if name is None:
        print('name_type=None')
    else:
        print('name_type=' + type(name).__name__)
        if not isinstance(name, bytes):
            name = name.encode('utf-8')
        print('name_hex=' + binascii.hexlify(name).decode('ascii'))



def add_raw_member(mlist, address, digest, text):
    """Put an address into the membership dictionaries as it is, without
    the checks of the subscription code, so that a list can hold what
    old databases held: an invalid address (``text`` '0') or one stored as a
    text (unicode) object (``text`` '1'; ``address`` is UTF-8).  ``digest``
    is '1' for a digest member."""
    if int(text) and isinstance(address, bytes):
        address = address.decode('utf-8')
    key = address.lower()
    members = mlist.digest_members if int(digest) else mlist.members
    members[key] = 0
    mlist.passwords[key] = 'secret'
    mlist.Save()



def member_passwords(mlist):
    """Print ``address=password`` for every member, sorted by address."""
    for member in sorted(mlist.getMembers()):
        print('%s=%s' % (member, mlist.getMemberPassword(member)))



def check_list_password(mlist, password):
    """Print 1 when ``password`` is the list administrator password of the
    list, 0 when it is not."""
    from Mailman import mm_cfg
    ok = mlist.Authenticate([mm_cfg.AuthListAdmin], password)
    print(int(bool(ok)))



def check_site_password(mlist, password):
    """Print 1 when ``password`` is accepted as the site administrator
    password of the list, 0 when it is not."""
    from Mailman import mm_cfg
    ok = mlist.Authenticate([mm_cfg.AuthSiteAdmin], password)
    print(int(bool(ok)))



def check_creator_password(mlist, password):
    """Print 1 when ``password`` is the list creator password of the site,
    0 when it is not."""
    from Mailman import Utils
    print(int(bool(Utils.check_global_password(password, siteadmin=0))))



def age_requests(mlist, days):
    """Make every held message and pending subscription ``days`` days old,
    so that the expiry of old requests can be tested without waiting."""
    mlist._ListAdmin__opendb()
    db = mlist._ListAdmin__db
    for key, (op, data) in list(db.items()):
        if key == 'version' or not isinstance(data, tuple):
            continue
        db[key] = op, (data[0] - int(days) * 86400,) + data[1:]
    mlist.SaveRequestsDb()
    mlist.Save()



def remove_member_password(mlist, address):
    """Forget the member's password, as in a database written by a very
    old version."""
    del mlist.passwords[address.lower()]
    mlist.Save()


# -- upgraded lists ----------------------------------------------------



def _charset_text(mlist, value):
    """A stored string as text: unicode as it is, a byte string decoded
    in the charset of the list's preferred language; bytes that do not
    decode are shown as ``<undecodable 'repr'>``."""
    from Mailman import Utils
    if value is None or not isinstance(value, bytes):
        return value
    charset = Utils.GetCharSet(mlist.preferred_language)
    try:
        return value.decode(charset)
    except (UnicodeError, LookupError):
        return u'<undecodable %r>' % (value,)



def _show(mlist, value):
    """A one-line text form of a pended or held value."""
    from Mailman.UserDesc import UserDesc
    from email.message import Message
    if isinstance(value, UserDesc):
        return u'UserDesc(address=%s, fullname=%s, digest=%s, language=%s)' % (
            _show(mlist, getattr(value, 'address', None)),
            _show(mlist, getattr(value, 'fullname', None)),
            getattr(value, 'digest', None),
            getattr(value, 'language', None))
    if isinstance(value, Message):
        return u'Message(to=%s, subject=%s)' % (
            _show(mlist, value.get('to')), _show(mlist, value.get('subject')))
    if isinstance(value, (tuple, list)):
        return u'(%s)' % u', '.join(_show(mlist, v) for v in value)
    text = _charset_text(mlist, value)
    if isinstance(text, type(u'')):
        return u' '.join(text.split()) or u"''"
    return u'%r' % (value,)



def _header_text(mlist, value):
    """A header value with its RFC 2047 words decoded."""
    from email.header import decode_header
    if not value:
        return _show(mlist, value)
    parts = []
    for text, charset in decode_header(value):
        if charset:
            try:
                text = text.decode(charset)
            except (UnicodeError, LookupError):
                text = u'<undecodable %r>' % (text,)
        else:
            text = _charset_text(mlist, text)
        parts.append(text)
    return u' '.join(u''.join(parts).split())



def _write_lines(lines):
    out = getattr(sys.stdout, 'buffer', sys.stdout)
    for line in lines:
        out.write(line.encode('utf-8') + b'\n')
    sys.stdout.flush()



def dump_upgrade_state(mlist):
    """Print what an upgrade keeps that the command-line tools do not
    show, one item per line and sorted within each section: the data
    version, the available languages, the digest counters, the held
    requests (id, type, sender, subject, reason; times left out), the
    pending confirmations (type and content; cookies and eviction times
    left out), the bounce information of each member (score and notices
    left; dates as <DATE>, a set cookie as <CONFIRM>), each member's
    stored real name and language (list_members writes names in ASCII)
    and the topics.  Byte strings are decoded in the list's charset, so a
    name shows the same whether it is stored as bytes or as text (see
    member_info for the type)."""
    lines = []
    lines.append(u'data_version: %s' % mlist.data_version)
    lines.append(u'available_languages: %s' % u' '.join(
        sorted(mlist.available_languages)))
    lines.append(u'next_digest_number: %s' % mlist.next_digest_number)
    lines.append(u'volume: %s' % mlist.volume)

    lines.append(u'held requests:')
    held = []
    for rid in mlist.GetHeldMessageIds():
        data = mlist.GetRecord(rid)
        held.append(u'  %d message sender=%s subject=%s reason=%s' % (
            rid, _show(mlist, data[1]), _header_text(mlist, data[2]),
            _show(mlist, data[3])))
    for rid in mlist.GetSubscriptionIds():
        data = mlist.GetRecord(rid)
        held.append(u'  %d subscription address=%s fullname=%s digest=%s '
                    u'language=%s' % (rid, _show(mlist, data[1]),
                                      _show(mlist, data[2]), data[4],
                                      data[5]))
    for rid in mlist.GetUnsubscriptionIds():
        held.append(u'  %d unsubscription address=%s' % (
            rid, _show(mlist, mlist.GetRecord(rid))))
    lines.extend(sorted(held))

    lines.append(u'pending confirmations:')
    db = mlist._Pending__load()
    pended = []
    for cookie, data in db.items():
        if cookie in ('evictions', 'version'):
            continue
        pended.append(u'  <CONFIRM> %s %s' % (
            data[0], _show(mlist, tuple(data[1:]))))
    lines.extend(sorted(pended))

    lines.append(u'bounce info:')
    bounces = []
    for member in mlist.getBouncingMembers():
        info = mlist.getBounceInfo(member)
        bounces.append(
            u'  %s score=%s noticesleft=%s date=<DATE> lastnotice=<DATE> '
            u'cookie=%s' % (member, info.score, info.noticesleft,
                            info.cookie and u'<CONFIRM>' or info.cookie))
    lines.extend(sorted(bounces))

    lines.append(u'members:')
    members = []
    for member in mlist.getMembers():
        name = mlist.getMemberName(member)
        members.append(u'  %s name=%s language=%s' % (
            mlist.getMemberCPAddress(member), _show(mlist, name),
            mlist.getMemberLanguage(member)))
    lines.extend(sorted(members))

    lines.append(u'topics:')
    for name, pattern, desc, empty in mlist.topics:
        lines.append(u'  %s | %s | %s | %s' % (
            _show(mlist, name), _show(mlist, pattern), _show(mlist, desc),
            empty))
    _write_lines(lines)



def shift_times(mlist, seconds):
    """Move every stored time of the list ``seconds`` later: the
    eviction times of the pending confirmations, the times of the held
    requests, the autoresponse grace periods and counters, the bounce
    dates and the time of the last digest.  An upgrade test calls this
    with the age of its snapshot, so that the data behaves as if it had
    been written just now (a pending confirmation expires three days
    after it was made)."""
    from Mailman.Bouncer import ZEROHOUR_PLUSONEDAY
    try:
        import cPickle as pickle
    except ImportError:
        import pickle
    delta = float(seconds)

    def day(date):
        t = time.mktime(tuple(date)[:3] + (12, 0, 0, 0, 0, -1)) + delta
        return time.localtime(t)[:3]

    db = mlist._Pending__load()
    evictions = db.get('evictions', {})
    for cookie in list(evictions):
        evictions[cookie] += delta
    if len(db) > 1:
        path = os.path.join(mlist.fullpath(), 'pending.pck')
        tmp = path + '.shift'
        fp = open(tmp, 'wb')
        try:
            pickle.dump(db, fp, 1)
        finally:
            fp.close()
        os.rename(tmp, path)

    mlist._ListAdmin__opendb()
    requests = mlist._ListAdmin__db
    for key, (op, data) in list(requests.items()):
        if key != 'version' and isinstance(data, tuple):
            requests[key] = op, (data[0] + delta,) + data[1:]
    mlist.SaveRequestsDb()

    for attr in ('postings_responses', 'admin_responses',
                 'request_responses'):
        responses = getattr(mlist, attr)
        for sender in list(responses):
            responses[sender] += delta
    counters = mlist.hold_and_cmd_autoresponses
    for sender, (date, count) in list(counters.items()):
        counters[sender] = (day(date), count)
    for member in mlist.getBouncingMembers():
        info = mlist.getBounceInfo(member)
        info.date = day(info.date)
        # The start value of lastnotice means "never"; keep it.
        if tuple(info.lastnotice) != tuple(ZEROHOUR_PLUSONEDAY):
            info.lastnotice = day(info.lastnotice)
        mlist.setBounceInfo(member, info)
    if mlist.digest_last_sent_at:
        mlist.digest_last_sent_at += delta
    mlist.Save()



def pending_cookies(mlist):
    """Print ``<type> <cookie>`` for every pending confirmation of the
    list, sorted."""
    db = mlist._Pending__load()
    found = ['%s %s' % (data[0], cookie) for cookie, data in db.items()
             if cookie not in ('evictions', 'version')]
    for line in sorted(found):
        print(line)



def relocate_queues(mlist):
    """Point the ``whichq`` of every queued message that names a queue
    directory of another installation (where the upgrade snapshot was
    made) at the same queue of this one, as it would be after an upgrade
    in place.  ``mlist`` is not used."""
    try:
        import cPickle as pickle
    except ImportError:
        import pickle
    from Mailman import mm_cfg
    for name in sorted(os.listdir(mm_cfg.QUEUE_DIR)):
        qdir = os.path.join(mm_cfg.QUEUE_DIR, name)
        if not os.path.isdir(qdir):
            continue
        for filename in sorted(os.listdir(qdir)):
            if not filename.endswith('.pck'):
                continue
            path = os.path.join(qdir, filename)
            fp = open(path, 'rb')
            try:
                pickle.load(fp)
                msgsave = fp.tell()
                data = pickle.load(fp)
                fp.seek(0)
                msgsave = fp.read(msgsave)
            finally:
                fp.close()
            whichq = data.get('whichq')
            m = whichq and re.search(r'/qfiles/([^/]+)/?$', whichq)
            if not m or os.path.dirname(whichq.rstrip('/')) == \
                    mm_cfg.QUEUE_DIR:
                continue
            data['whichq'] = os.path.join(mm_cfg.QUEUE_DIR, m.group(1))
            protocol = 0 if data.get('_parsemsg') else 1
            tmp = path + '.tmp'
            fp = open(tmp, 'wb')
            try:
                fp.write(msgsave)
                pickle.dump(data, fp, protocol)
            finally:
                fp.close()
            os.rename(tmp, path)
