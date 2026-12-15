#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""J4: the app cleans its own scratch by itself, under a budget, and says in film words what it keeps.

The scratch is what the app makes to work fast and can make again: comparisons and size trials (the size card, the
reference-picture match, listening to sound levels), sound versions made to listen to, the exporter's work files,
pieces prepared in the background for an export, small copies for the exporter. Each area is a list of entries (a
folder or a file); an entry is removed whole, the oldest first (its newest file), until the scratch fits the budget;
entries older than the age limit go too.

Never removed: anything under the exports folder (the artist's films), an entry holding a `.keep` file or named in
<jobs>/keep.json ({"keep": [paths]}: what the artist chose to keep), an entry touched in the last 10 minutes (in use).

    scratch.py report --jobs J [--library L] [--movies M]            -> one JSON line: {areas, total_bytes, budget_bytes, line}
    scratch.py clean  --jobs J [--library L] [--movies M] [--budget-gb G] [--max-age-days D] [--dry-run]
                                                                     -> one JSON line: {removed: [...], freed_bytes, line}
Environment: KDL_SCRATCH_BUDGET_GB (default 15), KDL_SCRATCH_MAX_AGE_DAYS (default 14), KDL_EXPORT_WORK,
KDL_PRERENDER, KDL_FILTER_CACHE (the areas' folders when they are moved for tests).
"""
import argparse
import glob
import json
import os
import shutil
import sys
import time


def _userhome(p):
    """[testhome] ~ under a test instance's own home (CFFIXED_USER_HOME, agentic/run-dev.sh), else the user's: a test
    never writes the real stores (only Apple's frameworks honour CFFIXED_USER_HOME by themselves)"""
    h = os.environ.get('CFFIXED_USER_HOME')
    return os.path.join(h, p[2:]) if h and p.startswith('~/') else os.path.expanduser(p)

HERE = os.path.dirname(os.path.abspath(__file__))
IN_USE_S = 600


def _size_and_newest(path):
    if os.path.isfile(path):
        st = os.stat(path)
        return st.st_size, st.st_mtime
    total, newest = 0, os.stat(path).st_mtime
    for d, _dirs, files in os.walk(path):
        for f in files:
            try:
                st = os.stat(os.path.join(d, f))
            except OSError:
                continue
            total += st.st_size
            newest = max(newest, st.st_mtime)
    return total, newest


def areas(jobs, library=None):
    """[(key, words, [entry paths])]: what may be cleaned, in the artist's words"""
    sys.path.insert(0, HERE)
    work = os.environ.get('KDL_EXPORT_WORK') or _userhome('~/Library/Caches/kdenlive/agentic/fastexport')
    pre = os.environ.get('KDL_PRERENDER') or _userhome('~/Library/Caches/kdenlive/agentic/prerender')
    import filterpath
    out = [('comparisons', 'comparisons and size trials',
            sorted(glob.glob(os.path.join(jobs, 'deliver', '*'))) if jobs else [])]
    samples = sorted(glob.glob(os.path.join(library, 'sound', '*', 'samples'))) if library else []
    out.append(('samples', 'sound versions made to listen to', samples))
    out.append(('export work', 'the exporter\'s work files', sorted(glob.glob(os.path.join(work, '*')))))
    out.append(('prepared', 'pieces prepared in the background for an export', sorted(glob.glob(os.path.join(pre, '*', '*')))))
    fc = filterpath.cache_dir()
    out.append(('copies', 'small copies for the exporter', sorted(glob.glob(os.path.join(fc, 'f_*')))))
    return out


def kept(jobs):
    try:
        return {os.path.realpath(p) for p in json.load(open(os.path.join(jobs, 'keep.json'))).get('keep', [])}
    except (OSError, ValueError, AttributeError):
        return set()


def protected(path, movies, keep):
    rp = os.path.realpath(path)
    for m in movies:
        if m and (rp == os.path.realpath(m) or rp.startswith(os.path.realpath(m).rstrip('/') + '/')):
            return 'an export'
    if rp in keep or any(rp.startswith(k.rstrip('/') + '/') for k in keep):
        return 'kept by you'
    if os.path.isdir(path) and os.path.exists(os.path.join(path, '.keep')):
        return 'kept by you'
    return None


def survey(a):
    movies = [a.movies or os.environ.get('KDL_EXPORT_ROOT') or _userhome('~/Movies')]
    keep = kept(a.jobs)
    now = time.time()
    res = []
    for key, words, entries in areas(a.jobs, a.library):
        es = []
        for p in entries:
            if not os.path.exists(p) or os.path.basename(p) in ('.keep', 'keep.json'):
                continue
            try:
                size, newest = _size_and_newest(p)
            except OSError:
                continue
            why = protected(p, movies, keep)
            es.append({'path': p, 'bytes': size, 'newest': newest, 'protected': why, 'in_use': now - newest < IN_USE_S})
        res.append({'key': key, 'words': words, 'entries': es})
    return res


def gb(b):
    return '%.1f GB' % (b / 1e9) if b >= 1e9 else '%d MB' % max(1, round(b / 1e6)) if b > 0 else 'nothing'


def day(t):
    return time.strftime('%-d %b', time.localtime(t))


def report_line(res, budget):
    parts, total = [], 0
    for ar in res:
        es = ar['entries']
        b = sum(e['bytes'] for e in es)
        total += b
        if not es or b == 0:
            continue
        kept_n = sum(1 for e in es if e['protected'])
        parts.append('%s: %s (%d, since %s%s)' % (ar['words'][0].upper() + ar['words'][1:], gb(b), len(es), day(min(e['newest'] for e in es)),
                                                  ', %d kept by you' % kept_n if kept_n else ''))
    if not parts:
        return total, 'I keep nothing of my own just now. Your exports are never touched.'
    return total, ('What I keep to work fast, all of it made again when needed: ' + '; '.join(parts) + '. '
                   'In all %s of the %s I allow myself; I clear the oldest by myself. Your exports and what you chose to keep '
                   'are never touched.' % (gb(total), gb(budget)))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('cmd', choices=('report', 'clean'))
    ap.add_argument('--jobs', required=True)
    ap.add_argument('--library')
    ap.add_argument('--movies')
    ap.add_argument('--budget-gb', type=float, default=float(os.environ.get('KDL_SCRATCH_BUDGET_GB', '15')))
    ap.add_argument('--max-age-days', type=float, default=float(os.environ.get('KDL_SCRATCH_MAX_AGE_DAYS', '14')))
    ap.add_argument('--dry-run', action='store_true')
    a = ap.parse_args()
    budget = int(a.budget_gb * 1e9)
    res = survey(a)
    if a.cmd == 'report':
        total, line = report_line(res, budget)
        print(json.dumps({'areas': [{'key': r['key'], 'words': r['words'], 'bytes': sum(e['bytes'] for e in r['entries']),
                                     'entries': len(r['entries'])} for r in res],
                          'total_bytes': total, 'budget_bytes': budget, 'line': line}))
        return 0
    now = time.time()
    cands = [dict(e, area=r['key']) for r in res for e in r['entries'] if not e['protected'] and not e['in_use']]
    total = sum(e['bytes'] for r in res for e in r['entries'])
    removed, freed = [], 0
    old = [e for e in cands if now - e['newest'] > a.max_age_days * 86400]
    rest = sorted([e for e in cands if e not in old], key=lambda e: e['newest'])
    for e in old + rest:
        if e not in old and total - freed <= budget:
            break
        if not a.dry_run:
            try:
                if os.path.isdir(e['path']) and not os.path.islink(e['path']):
                    shutil.rmtree(e['path'])
                else:
                    os.remove(e['path'])
            except OSError:
                continue
        removed.append({'path': e['path'], 'bytes': e['bytes'], 'area': e['area']})
        freed += e['bytes']
    line = ('Cleared %s of my own work (%d items, the oldest first).' % (gb(freed), len(removed))) if removed else 'Nothing to clear.'
    print(json.dumps({'removed': removed, 'freed_bytes': freed, 'total_bytes': total - freed, 'budget_bytes': budget, 'line': line}))
    return 0


if __name__ == '__main__':
    sys.exit(main())
