"""One git command at a time across programs (live bots and the paper forward test share
the repo). A lock file in .git; a stale one (over 10 minutes old, from a crash) is cleared."""
import contextlib
import os
import threading
import time

STALE = 10 * 60
WAIT = 120
_local = threading.local()


@contextlib.contextmanager
def held(repo):
    if getattr(_local, "depth", 0):              # already held by this thread
        _local.depth += 1
        try:
            yield
        finally:
            _local.depth -= 1
        return
    path = os.path.join(repo, ".git", "financeview-git.lock")
    deadline = time.time() + WAIT
    fd = None
    while fd is None:
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            try:
                if time.time() - os.path.getmtime(path) > STALE:
                    os.remove(path)
                    continue
            except FileNotFoundError:
                continue
            if time.time() > deadline:
                raise TimeoutError("another program has held the git lock for 2 minutes")
            time.sleep(0.5)
        except FileNotFoundError:                # no .git folder (tests): nothing to coordinate
            yield
            return
    _local.depth = 1
    try:
        os.write(fd, str(os.getpid()).encode())
        yield
    finally:
        _local.depth = 0
        os.close(fd)
        try:
            os.remove(path)
        except FileNotFoundError:
            pass
