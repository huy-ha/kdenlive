# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""Preferences that outlive one film (SESSION-2026-12-05-ASKS C2), as a small JSON file private to this Mac.

    ~/Library/Application Support/kdenlive/agentic/preferences.json   (KDL_ARTIST_PREFS overrides the path)
    {"no_added_grain": {"on": true, "said": "can you remove the added film grain entirely", "at": 1765000000},
     "photo_edits": {"on": true, "said": "grade it like my photos", "at": ..., "catalog": "/path/catalog.db"}}

Written by tools as the artist says things (never by a model summarising). Read by looks.py (no grain unless asked)
and photorecipe.py (the reader of the artist's photo edits runs only when this is on). The film memory of another team
(stream C) is expected to absorb this file: same keys, one entry per preference, with the artist's words.
"""
import json
import os
import time

DEFAULT = os.path.expanduser('~/Library/Application Support/kdenlive/agentic/preferences.json')
KNOWN = {'no_added_grain', 'photo_edits', 'steady_crop'}   # steady_crop: {on, max_crop, said} (steady.py use)


def path():
    return os.environ.get('KDL_ARTIST_PREFS') or DEFAULT


def load():
    try:
        with open(path()) as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def stamp():
    """Changes whenever the file does (for caches keyed on preferences)."""
    try:
        return os.stat(path()).st_mtime_ns
    except OSError:
        return 0


def is_on(key):
    return bool((load().get(key) or {}).get('on'))


def set_pref(key, on, said='', **extra):
    if key not in KNOWN:
        raise ValueError('unknown preference %r (known: %s)' % (key, ', '.join(sorted(KNOWN))))
    d = load()
    e = dict(d.get(key) or {})
    e.update(extra)
    e.update(on=bool(on), said=str(said)[:300], at=time.time())
    d[key] = e
    p = path()
    os.makedirs(os.path.dirname(p), exist_ok=True)
    tmp = p + '.tmp%d' % os.getpid()
    with open(tmp, 'w') as f:
        json.dump(d, f, indent=1, sort_keys=True)
    os.replace(tmp, p)
    return e


def main(argv):
    """artistprefs.py set KEY on|off [WORDS]  |  artistprefs.py get"""
    import sys
    if len(argv) >= 4 and argv[1] == 'set':
        e = set_pref(argv[2], argv[3] == 'on', ' '.join(argv[4:]))
        json.dump({'key': argv[2], 'on': e['on'], 'said': e['said']}, sys.stdout)
    elif len(argv) == 2 and argv[1] == 'get':
        json.dump(load(), sys.stdout)
    else:
        raise SystemExit('usage: artistprefs.py set KEY on|off [WORDS] | get')
    return 0


if __name__ == '__main__':
    import sys
    sys.exit(main(sys.argv))
