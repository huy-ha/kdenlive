# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""A file named inside an ffmpeg filter string (lut3d=file=..., sendcmd=f=...) must never carry the artist's words.

ffmpeg parses filter arguments twice (graph level: , ; [ ] ' \\ and option level: : ' \\), so a film or shoot title
with any of those characters (a folder "Picnic, day 1" under the exports) breaks the graph. Every path that goes into a
filter string passes through `fpath`: a plain path is used as it is; any other is copied once, by its content, into a
neutral cache folder with a plain name (KDL_FILTER_CACHE, else <tmp>/kdl-filterfiles). The copies are small (LUTs,
sendcmd scripts) and are left to the app's own scratch cleaning (scratch.py).
"""
import hashlib
import os
import re
import shutil
import tempfile
import threading

PLAIN = re.compile(r'[A-Za-z0-9_./-]+')
_lock = threading.Lock()


def cache_dir():
    d = os.environ.get('KDL_FILTER_CACHE')
    if not d or not PLAIN.fullmatch(d):
        base = tempfile.gettempdir()
        if not PLAIN.fullmatch(base):
            base = '/tmp'
        d = os.path.join(base, 'kdl-filterfiles')
    os.makedirs(d, exist_ok=True)
    return d


def fpath(path):
    """`path` as it may be written into a filter string (a copy under a plain name when it is not plain)."""
    if not path or PLAIN.fullmatch(path):
        return path
    h = hashlib.sha1()
    with open(path, 'rb') as f:
        for b in iter(lambda: f.read(1 << 20), b''):
            h.update(b)
    ext = os.path.splitext(path)[1]
    if not PLAIN.fullmatch(ext or 'x'):
        ext = ''
    dst = os.path.join(cache_dir(), 'f_%s%s' % (h.hexdigest()[:20], ext))
    with _lock:
        if not os.path.exists(dst):
            part = '%s.%d.part' % (dst, threading.get_ident())
            shutil.copyfile(path, part)
            os.replace(part, dst)
    return dst
