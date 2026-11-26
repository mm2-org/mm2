# Test configuration, installed over the generated Mailman/mm_cfg.py.
from Defaults import *

import os
SMTPHOST = '127.0.0.1'
SMTPPORT = int(os.environ.get('MMTEST_SMTP_PORT', '9'))
DMARC_ORGANIZATIONAL_DOMAIN_DATA_URL = None
MTA = os.environ.get('MMTEST_MTA') or None
# Per-test overrides of global settings, set through self.env.
if os.environ.get('MMTEST_HTML2TEXT'):
    HTML_TO_PLAIN_TEXT_COMMAND = os.environ['MMTEST_HTML2TEXT'] + \
        ' %(filename)s'
if os.environ.get('MMTEST_REMOVE_DKIM_HEADERS'):
    REMOVE_DKIM_HEADERS = int(os.environ['MMTEST_REMOVE_DKIM_HEADERS'])
# Seconds a pending confirmation lives (default: three days).
if os.environ.get('MMTEST_PENDING_REQUEST_LIFE'):
    PENDING_REQUEST_LIFE = int(os.environ['MMTEST_PENDING_REQUEST_LIFE'])
# Send VERP probes instead of disabling at the bounce threshold.
if os.environ.get('MMTEST_VERP_PROBES'):
    VERP_PROBES = int(os.environ['MMTEST_VERP_PROBES'])
# Archive date policy (0: keep the Date: header, 1: always use the arrival
# time, 2: arrival time only for dates far from now).
if os.environ.get('MMTEST_CLOBBER_DATE_POLICY'):
    ARCHIVER_CLOBBER_DATE_POLICY = int(
        os.environ['MMTEST_CLOBBER_DATE_POLICY'])
if os.environ.get('MMTEST_ARCHIVER_OBSCURES_EMAILADDRS'):
    ARCHIVER_OBSCURES_EMAILADDRS = int(
        os.environ['MMTEST_ARCHIVER_OBSCURES_EMAILADDRS'])
# Seconds before a temporarily failed delivery is retried (default: an
# hour); 0 makes the retry entry due at once.
if os.environ.get('MMTEST_DELIVERY_RETRY_WAIT'):
    DELIVERY_RETRY_WAIT = int(os.environ['MMTEST_DELIVERY_RETRY_WAIT'])
# Seconds a retried delivery is kept trying without progress (default: five
# days); 0 gives up at the second failed attempt.
if os.environ.get('MMTEST_DELIVERY_RETRY_PERIOD'):
    DELIVERY_RETRY_PERIOD = int(os.environ['MMTEST_DELIVERY_RETRY_PERIOD'])
# Where cron/cull_bad_shunt moves old files instead of deleting them.
if os.environ.get('MMTEST_BAD_SHUNT_ARCHIVE_DIRECTORY'):
    BAD_SHUNT_ARCHIVE_DIRECTORY = os.environ[
        'MMTEST_BAD_SHUNT_ARCHIVE_DIRECTORY']
# Seconds a CSRF token of a web form is valid (default: an hour).
if os.environ.get('MMTEST_FORM_LIFETIME'):
    FORM_LIFETIME = int(os.environ['MMTEST_FORM_LIFETIME'])
# Let list owners delete their lists through the rmlist CGI (default: No,
# which makes the CGI refuse everybody).
if os.environ.get('MMTEST_OWNERS_CAN_DELETE_THEIR_OWN_LISTS'):
    OWNERS_CAN_DELETE_THEIR_OWN_LISTS = int(
        os.environ['MMTEST_OWNERS_CAN_DELETE_THEIR_OWN_LISTS'])
# Commands run for MTA = 'Postfix' (default: /usr/sbin/postalias and
# /usr/sbin/postmap); the tests use mmtest/fakepostfix.py.
if os.environ.get('MMTEST_POSTFIX_ALIAS_CMD'):
    POSTFIX_ALIAS_CMD = os.environ['MMTEST_POSTFIX_ALIAS_CMD']
if os.environ.get('MMTEST_POSTFIX_MAP_CMD'):
    POSTFIX_MAP_CMD = os.environ['MMTEST_POSTFIX_MAP_CMD']
# The Postfix virtual domains (separated by spaces), and the local domain
# the virtual-mailman entries point to.
if os.environ.get('MMTEST_POSTFIX_STYLE_VIRTUAL_DOMAINS'):
    POSTFIX_STYLE_VIRTUAL_DOMAINS = os.environ[
        'MMTEST_POSTFIX_STYLE_VIRTUAL_DOMAINS'].split()
if os.environ.get('MMTEST_VIRTUAL_MAILMAN_LOCAL_DOMAIN'):
    VIRTUAL_MAILMAN_LOCAL_DOMAIN = os.environ[
        'MMTEST_VIRTUAL_MAILMAN_LOCAL_DOMAIN']
# Deliver to var/qfiles/maildir (the aliases point there) instead of
# through the mail wrapper.
if os.environ.get('MMTEST_USE_MAILDIR'):
    USE_MAILDIR = int(os.environ['MMTEST_USE_MAILDIR'])
# The secret of the subscribe form's hidden token (default: none), the
# seconds the form must at least be open (default: five) and the
# question-answer CAPTCHAs as a Python literal, so that the strings are
# native ones as in a site's mm_cfg.py: "{'en': [('question', 'regex')]}".
if os.environ.get('MMTEST_SUBSCRIBE_FORM_SECRET'):
    SUBSCRIBE_FORM_SECRET = os.environ['MMTEST_SUBSCRIBE_FORM_SECRET']
if os.environ.get('MMTEST_SUBSCRIBE_FORM_MIN_TIME'):
    SUBSCRIBE_FORM_MIN_TIME = int(os.environ['MMTEST_SUBSCRIBE_FORM_MIN_TIME'])
if os.environ.get('MMTEST_CAPTCHAS'):
    import ast
    CAPTCHAS = ast.literal_eval(os.environ['MMTEST_CAPTCHAS'])
# Refuse a second (un)subscription request while one is pending (default:
# No).
if os.environ.get('MMTEST_REFUSE_SECOND_PENDING'):
    REFUSE_SECOND_PENDING = int(os.environ['MMTEST_REFUSE_SECOND_PENDING'])
# The sort buttons of admindb's summary and their default (1: by sender,
# 2: by sender and time, 3: by time; default: No, no buttons).
if os.environ.get('MMTEST_DISPLAY_HELD_SUMMARY_SORT_BUTTONS'):
    DISPLAY_HELD_SUMMARY_SORT_BUTTONS = int(
        os.environ['MMTEST_DISPLAY_HELD_SUMMARY_SORT_BUTTONS'])
# The reCAPTCHA keys (default: none, no reCAPTCHA).
if os.environ.get('MMTEST_RECAPTCHA_SITE_KEY'):
    RECAPTCHA_SITE_KEY = os.environ['MMTEST_RECAPTCHA_SITE_KEY']
if os.environ.get('MMTEST_RECAPTCHA_SECRET_KEY'):
    RECAPTCHA_SECRET_KEY = os.environ['MMTEST_RECAPTCHA_SECRET_KEY']
# The user and group Mailman is configured to run as (default: those of
# the install), for the checks of check_perms and mailmanctl.
if os.environ.get('MMTEST_MAILMAN_USER'):
    MAILMAN_USER = os.environ['MMTEST_MAILMAN_USER']
if os.environ.get('MMTEST_MAILMAN_GROUP'):
    MAILMAN_GROUP = os.environ['MMTEST_MAILMAN_GROUP']
# Any other settings, as a Python literal dict, so that the strings are
# native ones as in a site's mm_cfg.py: "{'SMTP_AUTH': 1}".
if os.environ.get('MMTEST_SETTINGS'):
    import ast as _ast
    globals().update(_ast.literal_eval(os.environ['MMTEST_SETTINGS']))
