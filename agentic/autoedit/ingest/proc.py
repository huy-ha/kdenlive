# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""Child processes of the ingest: every one is tracked, has a timeout and is killed on cancellation.

run()        like subprocess.run(capture_output=True) but: a timeout (TimeoutError), registration in a process set so
             that cancel() can kill everything at once (raises Cancelled in the waiting worker), stderr to a temporary
             file (no pipe deadlock), optional stdout to a file instead of memory (large binary outputs).
safe_lut()   a path to a LUT that can be written inside an ffmpeg filter graph without quoting problems.
"""
import os
import re
import shutil
import signal
import subprocess
import tempfile
import threading

_procs = set()
_lock = threading.Lock()
cancelled = threading.Event()
_tmp = None


class Cancelled(Exception):
    pass


def tmpdir():
    """A private temporary directory whose path is plain ASCII without filter-graph metacharacters."""
    global _tmp
    with _lock:
        if _tmp is None:
            base = tempfile.gettempdir()
            if not re.fullmatch(r'[A-Za-z0-9_./-]+', base):
                base = '/tmp'
            _tmp = tempfile.mkdtemp(prefix='kdl-ingest-', dir=base)
        return _tmp


def cleanup():
    global _tmp
    with _lock:
        if _tmp:
            shutil.rmtree(_tmp, ignore_errors=True)
            _tmp = None


def check():
    if cancelled.is_set():
        raise Cancelled()


def run(cmd, timeout, text=False, stdout_path=None, cwd=None):
    """Returns (returncode, stdout, stderr). stdout is None when stdout_path is given."""
    check()
    errf = tempfile.TemporaryFile(dir=tmpdir())
    outf = open(stdout_path, 'wb') if stdout_path else tempfile.TemporaryFile(dir=tmpdir())
    try:
        p = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=outf, stderr=errf, cwd=cwd, start_new_session=True)
        with _lock:
            _procs.add(p)
        try:
            p.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            _kill(p)
            raise TimeoutError('%s timed out after %.0f s' % (os.path.basename(cmd[0]), timeout))
        finally:
            with _lock:
                _procs.discard(p)
        check()
        errf.seek(0)
        err = errf.read().decode('utf8', 'replace')
        out = None
        if not stdout_path:
            outf.seek(0)
            out = outf.read()
            if text:
                out = out.decode('utf8', 'replace')
        return p.returncode, out, err
    finally:
        errf.close()
        outf.close()


def _kill(p):
    try:
        os.killpg(p.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError, OSError):
        try:
            p.kill()
        except OSError:
            pass
    try:
        p.wait(timeout=5)
    except subprocess.TimeoutExpired:
        pass


def cancel():
    """Stop everything: workers raise Cancelled at their next child process or check()."""
    cancelled.set()
    with _lock:
        ps = list(_procs)
    for p in ps:
        _kill(p)


SAFE = re.compile(r'[A-Za-z0-9_./-]+')


def safe_lut(path):
    """ffmpeg parses filter arguments twice (graph level: , ; [ ] ' \\ and option level: : ' \\), so a LUT path with any of
    those characters breaks the graph. Paths that are plain are used as they are; others are copied once to the private
    temporary directory under a plain name."""
    if not path or SAFE.fullmatch(path):
        return path
    import hashlib
    st = os.stat(path)
    key = hashlib.sha1(('%s|%d|%d' % (path, st.st_size, st.st_mtime_ns)).encode()).hexdigest()[:16]
    dst = os.path.join(tmpdir(), 'lut_%s%s' % (key, os.path.splitext(path)[1] if SAFE.fullmatch(os.path.splitext(path)[1] or 'x') else '.cube'))
    if not os.path.exists(dst):
        part = '%s.%d.part' % (dst, threading.get_ident())
        shutil.copyfile(path, part)
        os.replace(part, dst)
    return dst
