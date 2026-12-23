"""Tests for running the monitor unattended: starting with Windows (feature H)."""
import logging
import subprocess
import sys
from pathlib import Path

import pytest

from src import single_instance
from src.log_setup import logger, setup_logging
from src.main import MIN_INTERVAL_MINUTES, acquire_instance_lock
from src.single_instance import AlreadyRunningError, acquire

PROJECT = Path(__file__).parent.parent

@pytest.fixture
def clean_logger():
    """setup_logging changes the shared logger: undo it after the test (see test_stock_detector.py)."""
    yield logger
    for handler in logger.handlers[:]:
        logger.removeHandler(handler)
        handler.close()
    logger.setLevel(logging.NOTSET)

# --- Only one monitor at a time ---

def test_second_monitor_is_refused(tmp_path):
    first = acquire(tmp_path / "data" / "monitor.lock") # the data folder doesn't exist yet

    with pytest.raises(AlreadyRunningError):
        acquire(tmp_path / "data" / "monitor.lock")

    first.close()

def test_lock_is_free_again_after_the_first_monitor_stops(tmp_path):
    lock_path = tmp_path / "monitor.lock"
    acquire(lock_path).close() # a monitor that ran and finished

    acquire(lock_path).close() # a new one can start

def test_lock_is_released_when_the_process_dies(tmp_path):
    """
    The key property: if the monitor is killed (crash, power cut), the lock must NOT stay
    behind and block every future start. This uses a REAL second program, because a lock
    held by a program that is killed is exactly what we want to prove.
    """
    lock_path = tmp_path / "monitor.lock"
    code = (
        "import sys, time\n"
        "from pathlib import Path\n"
        "from src import single_instance\n"
        "held = single_instance.acquire(Path(sys.argv[1]))\n"
        "print('locked', flush=True)\n"
        "time.sleep(60)\n"
    )
    other = subprocess.Popen(
        [sys.executable, "-c", code, str(lock_path)], cwd=PROJECT, stdout=subprocess.PIPE, text=True,
    )
    try:
        assert other.stdout.readline().strip() == "locked"
        with pytest.raises(AlreadyRunningError): # held by the other program
            acquire(lock_path)

        other.kill() # not a polite stop: the program is just killed
        other.wait(timeout=10)

        acquire(lock_path).close() # the operating system released the lock by itself
    finally:
        other.kill() # in case an assert failed above
        other.wait(timeout=10)
        other.stdout.close()

def test_main_stops_with_a_clear_message_when_another_monitor_runs(tmp_path, caplog):
    running = acquire(tmp_path / "monitor.lock")

    with pytest.raises(SystemExit) as stopped:
        acquire_instance_lock(tmp_path / "monitor.lock")

    assert stopped.value.code == 1 # "it did not work"
    assert "Another monitor is already running" in caplog.text
    assert "--inspect" in caplog.text # points to what CAN be done meanwhile
    running.close()

def test_main_keeps_the_lock_it_gets(tmp_path):
    lock_file = acquire_instance_lock(tmp_path / "monitor.lock")

    with pytest.raises(AlreadyRunningError):
        single_instance.acquire(tmp_path / "monitor.lock")

    lock_file.close()

# --- Running without a window ---

def test_logging_without_a_terminal_only_uses_the_file(tmp_path, monkeypatch, clean_logger):
    # pythonw.exe (no window) has no console: sys.stderr is None
    monkeypatch.setattr(sys, "stderr", None)
    log_path = tmp_path / "logs" / "stock_monitor.log"

    setup_logging(log_path)
    logger.info("Añadir al carrito - 29,99 €")
    for handler in logger.handlers:
        handler.flush()

    assert len(logger.handlers) == 1 # the file only
    assert "Añadir al carrito - 29,99 €" in log_path.read_text(encoding="utf-8")

def test_logging_with_a_terminal_still_uses_both(tmp_path, clean_logger):
    setup_logging(tmp_path / "stock_monitor.log")

    assert len(logger.handlers) == 2

# --- The Windows startup script ---

SCRIPT = PROJECT / "scripts" / "startup.ps1"

def test_startup_script_is_plain_ascii():
    # Windows PowerShell 5.1 reads a script without a special start mark as an old "ANSI"
    # encoding, so an accent or a fancy dash in it could break the script on a real PC.
    SCRIPT.read_bytes().decode("ascii")

def test_startup_script_uses_the_same_minimum_interval_as_the_monitor():
    text = SCRIPT.read_text(encoding="ascii")

    assert f"$Interval -lt {MIN_INTERVAL_MINUTES}" in text

def test_startup_script_runs_the_watch_mode_without_a_window_or_admin_rights():
    text = SCRIPT.read_text(encoding="ascii")

    assert "pythonw.exe" in text # python without a console window
    assert "-m src.main --watch" in text
    assert "-RunLevel Limited" in text # no administrator rights
    assert "-MultipleInstances IgnoreNew" in text
    assert "-ExecutionTimeLimit ([TimeSpan]::Zero)" in text # Windows would stop it after 72 hours
