"""Callables for ``bin/withlist -l -r mmtest.wltools.<name> <list> ...``.

They run inside the withlist subprocess (which is where Mailman is
imported), never in the test process: Mailman is imported lazily inside
the functions.  They exist for per-member flags that no command line tool
can set.
"""
from __future__ import print_function

import binascii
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
