""" Host-wide locks shared by all worker processes using the same index. """

import contextlib
import fcntl
import hashlib
import os
import tempfile


@contextlib.contextmanager
def index_lock(name, db_uri, blocking):
    """ Yields True while holding the lock, False if it is taken (only if not
        blocking). The OS releases it if the process dies.
    """

    digest = hashlib.sha256(db_uri.encode()).hexdigest()[:16]
    path = os.path.join(tempfile.gettempdir(), 'canvas-indexer-{}-{}-{}.lock'
                        .format(os.getuid(), digest, name))
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC,
                 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX |
                        (0 if blocking else fcntl.LOCK_NB))
        except BlockingIOError:
            yield False
            return
        yield True
    finally:
        os.close(fd)
