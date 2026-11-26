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



def bin_path(name):
    return os.path.join(PREFIX, 'bin', name)



def script_path(name):
    return os.path.join(PREFIX, 'scripts', name)



def cron_path(name):
    return os.path.join(PREFIX, 'cron', name)



def reset_var():
    """Replace PREFIX/var with a fresh copy of PREFIX/var.pristine."""
    if os.path.isdir(VAR):
        shutil.rmtree(VAR)
    shutil.copytree(os.path.join(PREFIX, 'var.pristine'), VAR, symlinks=True)
    # The legacy tests run in PREFIX and hold messages for a list made by
    # MailList.Create(), whose pending database is then PREFIX/pending.pck.
    pending = os.path.join(PREFIX, 'pending.pck')
    if os.path.exists(pending):
        os.remove(pending)
