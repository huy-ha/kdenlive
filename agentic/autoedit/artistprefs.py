# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""Preferences that outlive one film (SESSION-2026-12-05-ASKS C2), kept in ONE store: the artist's memory.

[integration] This module is a view of the film memory's global preferences (src/agent/README.md sections 21, 22.4;
schema "dailies.artist-memory"), the same file the editor writes with memory.note kind=preference and publishes to
every process as KDL_ARTIST_MEMORY. There is no second preferences file:

    no_added_grain  <->  preference key "grain", value "none" (on) or "added" (off)
    photo_edits     <->  preference key "photo_edits", value true / false, with the catalog it was said for

Written by tools as the artist says things (never by a model summarising). Read by looks.py (no grain unless asked)
and photorecipe.py (the reader of the artist's photo edits runs only when this is on). The older file of this module
(~/Library/Application Support/kdenlive/agentic/preferences.json) is read once and carried into the store.
"""
import json
import os
import time
from datetime import datetime


def _userhome(p):
    """[testhome] ~ under a test instance's own home (CFFIXED_USER_HOME, agentic/run-dev.sh), else the user's: a test
    never writes the real stores (only Apple's frameworks honour CFFIXED_USER_HOME by themselves)"""
    h = os.environ.get('CFFIXED_USER_HOME')
    return os.path.join(h, p[2:]) if h and p.startswith('~/') else os.path.expanduser(p)

DEFAULT = _userhome('~/Library/Application Support/kdenlive/artist-memory.json')
LEGACY = _userhome('~/Library/Application Support/kdenlive/agentic/preferences.json')
SCHEMA = 'dailies.artist-memory'
KNOWN = {'no_added_grain', 'photo_edits', 'steady_crop'}   # steady_crop: {on, max_crop, said} (steady.py use)
KEY = {'no_added_grain': 'grain', 'photo_edits': 'photo_edits', 'steady_crop': 'steady_crop'}
TEXT = {('no_added_grain', True): 'No added film grain', ('no_added_grain', False): 'Film grain is welcome',
        ('photo_edits', True): 'Looks may follow your own photo edits', ('photo_edits', False): 'Your photo edits are not read',
        ('steady_crop', True): 'Shaky shots are steadied within the crop you allow', ('steady_crop', False): 'Shots are not steadied'}


def path():
    """the one store: KDL_ARTIST_MEMORY (the editor publishes it), else KDL_ARTIST_PREFS (tests), else the default"""
    return os.environ.get('KDL_ARTIST_MEMORY') or os.environ.get('KDL_ARTIST_PREFS') or DEFAULT


def _read(p):
    try:
        with open(p) as f:
            d = json.load(f)
    except (OSError, ValueError):
        return None
    return d if isinstance(d, dict) and d.get('schema') == SCHEMA else None


def _epoch(at):
    if isinstance(at, (int, float)):
        return float(at)
    try:
        return datetime.fromisoformat(str(at)).timestamp()
    except ValueError:
        return 0.0


def _value_on(name, v):
    if name == 'no_added_grain':
        if isinstance(v, bool):
            return not v
        if isinstance(v, (int, float)):
            return v == 0
        return str(v).lower() in ('none', 'off', 'no', '0', 'false')
    if isinstance(v, str):
        return v.lower() in ('on', 'yes', 'true', '1', 'always')
    return bool(v)


def _legacy():
    """the older preferences file, carried over once when the store has none of its keys"""
    if os.environ.get('KDL_ARTIST_MEMORY') or os.environ.get('KDL_ARTIST_PREFS') or not os.path.exists(LEGACY):
        return {}
    try:
        with open(LEGACY) as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def load():
    """{name: {on, said, at, ...}} for the preferences this module knows, from the one store"""
    store = _read(path()) or {}
    out = {}
    for e in store.get('entries', []):
        if e.get('kind') != 'preference' or 'replacedBy' in e:
            continue
        for name, key in KEY.items():
            if e.get('key') == key:
                rec = {k: v for k, v in e.items() if k not in ('id', 'kind', 'key', 'value', 'text', 'words', 'at', 'source')}
                rec.update(on=_value_on(name, e.get('value')), said=e.get('words', ''), at=_epoch(e.get('at')))
                out[name] = rec
    legacy = _legacy()
    for name in KNOWN:
        if name not in out and isinstance(legacy.get(name), dict):
            old = legacy[name]
            extra = {k: v for k, v in old.items() if k not in ('on', 'said', 'at')}
            out[name] = set_pref(name, old.get('on'), old.get('said', ''), **extra)
    return out


def stamp():
    """Changes whenever the store does (for caches keyed on preferences)."""
    try:
        return os.stat(path()).st_mtime_ns
    except OSError:
        return 0


def is_on(key):
    return bool((load().get(key) or {}).get('on'))


def set_pref(key, on, said='', **extra):
    """one preference entry in the store, with the artist's words; an older one of the same key is replaced"""
    if key not in KNOWN:
        raise ValueError('unknown preference %r (known: %s)' % (key, ', '.join(sorted(KNOWN))))
    p = path()
    store = _read(p) or {'schema': SCHEMA, 'version': 1, 'entries': [], 'next': 1}
    n = int(store.get('next') or 1)
    pid = 'p%d' % n
    store['next'] = n + 1
    on = bool(on)
    entries = store.setdefault('entries', [])
    for e in entries:
        if e.get('kind') == 'preference' and e.get('key') == KEY[key] and 'replacedBy' not in e:
            e['replacedBy'] = pid
    now = datetime.now().astimezone().replace(microsecond=0).isoformat()
    e = {'id': pid, 'kind': 'preference', 'key': KEY[key], 'text': TEXT[(key, on)], 'at': now, 'source': 'said',
         'value': ('none' if on else 'added') if key == 'no_added_grain' else on}
    if said:
        e['words'] = str(said)[:300]
    for k, v in extra.items():
        if k not in e:
            e[k] = v
    entries.append(e)
    store['updated'] = now
    os.makedirs(os.path.dirname(p) or '.', exist_ok=True)
    tmp = p + '.tmp%d' % os.getpid()
    with open(tmp, 'w') as f:
        json.dump(store, f, indent=1)
    os.replace(tmp, p)
    rec = dict(extra)
    rec.update(on=on, said=str(said)[:300], at=time.time())
    return rec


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
