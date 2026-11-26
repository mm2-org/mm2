"""A throw-away self-signed certificate for the STARTTLS tests."""
import os
import subprocess



def make_cert(directory):
    """Write cert.pem and key.pem into ``directory`` with openssl; return
    (certfile, keyfile), or None when openssl is not available."""
    certfile = os.path.join(directory, 'cert.pem')
    keyfile = os.path.join(directory, 'key.pem')
    try:
        with open(os.devnull, 'wb') as null:
            rc = subprocess.call(
                ['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes',
                 '-days', '1', '-subj', '/CN=127.0.0.1',
                 '-keyout', keyfile, '-out', certfile],
                stdout=null, stderr=null)
    except OSError:
        return None
    if rc != 0:
        return None
    return certfile, keyfile
