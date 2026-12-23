"""
Making sure only ONE monitor runs at a time.

Why it matters: if the monitor starts with Windows and you also start it by hand, two
copies would send every alert twice, visit each shop twice as often (and get slowed down
sooner), and write the same data files at the same time, which can damage them.

How: a "lock" on the file data/monitor.lock. A lock is a request to the operating system:
"this file is mine, don't let anyone else take it". The first monitor gets it; a second one
is refused and stops with a clear message.

The important detail: the operating system owns the lock, not our program. If the monitor
crashes, is killed, or the computer loses power, Windows releases the lock by itself. The
usual alternative, "write a file while running and delete it at the end", gets stuck after
a crash ("a monitor is already running" forever) and then someone has to delete it by hand.
"""
import sys

# Windows and Linux/macOS have different lock functions, so we import the one that exists here
if sys.platform == "win32":
    import msvcrt
else:
    import fcntl

class AlreadyRunningError(Exception):
    """Another monitor already holds the lock."""

def _lock(file):
    """Asks the operating system for the lock WITHOUT waiting. Raises OSError if someone else has it."""
    if sys.platform == "win32":
        file.seek(0)
        # LK_NBLCK = "non-blocking lock": fail right away instead of waiting. 1 = lock 1 byte.
        msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        # LOCK_EX = exclusive (only one owner); LOCK_NB = don't wait
        fcntl.flock(file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)

def acquire(lock_path):
    """
    Takes the lock and returns the open file. THE CALLER MUST KEEP IT (in a variable) for as
    long as the monitor runs: the lock lasts exactly as long as the file stays open. When the
    file is closed, or the program ends for any reason, the lock is released.
    Raises AlreadyRunningError if another monitor has it.
    """
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    # "a" opens for adding: creates the file if it's missing and never erases anything
    file = open(lock_path, "a")
    try:
        _lock(file)
    except OSError as error:
        file.close()
        raise AlreadyRunningError("another monitor is already running") from error
    return file
