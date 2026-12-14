"""Paths of the test install, taken from the environment set by run.py."""
import os
import shutil

PREFIX = os.environ.get('MMTEST_PREFIX', '')
SRC = os.environ.get(
    'MMTEST_SRC',
    os.path.dirname(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__)))))
PYTHON = os.environ.get('MMTEST_PYTHON', 'python')
VAR = os.path.join(PREFIX, 'var')



def version():
    """VERSION and HEX_VERSION of the Mailman under test."""
    ns = {}
    with open(os.path.join(PREFIX, 'Mailman', 'Version.py')) as f:
        exec(f.read(), ns)
    return ns['VERSION'], ns['HEX_VERSION']



def bin_path(name):
    return os.path.join(PREFIX, 'bin', name)



def script_path(name):
    return os.path.join(PREFIX, 'scripts', name)



def cron_path(name):
    return os.path.join(PREFIX, 'cron', name)



def reset_var(prefix=None):
    """Replace <prefix>/var with a fresh copy of <prefix>/var.pristine
    (prefix: the install, PREFIX by default)."""
    prefix = prefix or PREFIX
    var = os.path.join(prefix, 'var')
    if os.path.isdir(var):
        shutil.rmtree(var)
    shutil.copytree(os.path.join(prefix, 'var.pristine'), var, symlinks=True)
    # The legacy tests run in PREFIX and hold messages for a list made by
    # MailList.Create(), whose pending database is then PREFIX/pending.pck.
    pending = os.path.join(prefix, 'pending.pck')
    if os.path.exists(pending):
        os.remove(pending)
