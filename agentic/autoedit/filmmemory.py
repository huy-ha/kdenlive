# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""[filmmemory] The artist's preferences as the colour engine honours them (src/agent/README.md section 21).

The editor keeps the artist's lasting preferences in one JSON file (schema "dailies.artist-memory", version 1) and
publishes its place as KDL_ARTIST_MEMORY to every process it starts. Look authoring and exports read it here, so a
preference is honoured by the tools, not only by the models:

    import filmmemory
    look, changed = filmmemory.honour_look(look)      # no added grain when the artist said so
    defaults = filmmemory.export_defaults()           # {"encode": "fast", "export_scope": "whole", "sound": "untouched"}

looks.filtergraph() calls honour_spatial() itself, so every render that uses a look honours "no grain".
"""
import json
import os


def _userhome(p):
    """[testhome] ~ under a test instance's own home (CFFIXED_USER_HOME, agentic/run-dev.sh), else the user's: a test
    never writes the real stores (only Apple's frameworks honour CFFIXED_USER_HOME by themselves)"""
    h = os.environ.get('CFFIXED_USER_HOME')
    return os.path.join(h, p[2:]) if h and p.startswith('~/') else os.path.expanduser(p)

DEFAULT = _userhome('~/Library/Application Support/kdenlive/artist-memory.json')


def _path():
    # [integration] ONE store: the editor publishes KDL_ARTIST_MEMORY; artistprefs.py (KDL_ARTIST_PREFS in tests) is a view of it
    return os.environ.get('KDL_ARTIST_MEMORY') or os.environ.get('KDL_ARTIST_PREFS') or DEFAULT


def preferences(path=None):
    """{key: value} of the preferences in force (the newest of each key)."""
    try:
        with open(path or _path()) as f:
            store = json.load(f)
    except (OSError, ValueError):
        return {}
    if store.get('schema') != 'dailies.artist-memory':
        return {}
    out = {}
    for e in store.get('entries', []):
        if e.get('kind') == 'preference' and 'replacedBy' not in e and e.get('key'):
            out[e['key']] = e.get('value')
    return out


def no_grain(prefs=None):
    v = (preferences() if prefs is None else prefs).get('grain', None)
    if v is None:
        return False
    if isinstance(v, bool):
        return not v
    if isinstance(v, (int, float)):
        return v == 0
    t = str(v).lower().strip()
    if t in ('none', 'off', 'no', '0', 'false'):
        return True
    # a value in words ("no film grain"): the editor stores "none" / "added", older notes may differ
    words = set(t.replace(',', ' ').split())
    return bool(words & {'no', 'none', 'without', 'remove', 'removed', 'off', 'never'}) and not (words & {'back', 'add', 'added', 'more', 'some'})


def honour_spatial(spatial, prefs=None):
    """the look's spatial part without grain when the artist said no grain"""
    sp = dict(spatial or {})
    if no_grain(prefs) and 'grain' in sp and not (sp.get('grain') or {}).get('asked'):   # grain the artist asked for on this look stays
        sp.pop('grain')
    return sp


def honour_look(look, prefs=None):
    """(look, changed): a copy of the look dict as the preferences allow it"""
    look = dict(look)
    changed = []
    if 'spatial' in look:
        sp = honour_spatial(look['spatial'], prefs)
        if sp != look['spatial']:
            changed.append('grain')
        if sp:
            look['spatial'] = sp
        else:
            look.pop('spatial')
    return look, changed


def export_defaults(prefs=None):
    p = preferences() if prefs is None else prefs
    return {k: p[k] for k in ('encode', 'export_scope', 'sound') if k in p}
