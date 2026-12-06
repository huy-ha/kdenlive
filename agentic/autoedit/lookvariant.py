#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""Look variants in words: "this look with that glow", "without the glow", "a little less contrast", "no grain".

A variant is a NEW named look in the film's look store (lookauthor.py's store: <root>/looks/index.json and one file per
version), made from a base look (a film look or a built-in one) and the artist's words; the base is never changed.
Works for ordinary looks (LOOKS.md; their other words go through lookauthor.apply_words) and for the photo recipe
(recipe.py: contrast, saturation, brightness move the recipe's own controls).

    variant(root, {look, words, name?, glow_from?, grain_from?}) -> {look: entry, slug, said, base}

usage:  lookvariant.py variant ROOT REQ   (JSON on stdin with REQ = -)
"""
import copy
import json
import os
import re
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import looks as lk  # noqa: E402
import lookauthor as la  # noqa: E402


def _amount(w):
    return la._amount(w)


def find_look(root, name):
    """(slug or None, look dict, title) of a film look (slug, title or 'slug@v') or a built-in look."""
    n = str(name or '').strip()
    idx = la._index(root) if root else {'looks': {}}
    slug, v = n.split('@', 1) if '@' in n else (n, None)
    want = slug.lower().replace(' look', '').strip()
    for s, e in idx['looks'].items():
        if want in (s.lower(), str(e.get('title', '')).lower(), s.lower().replace('-', ' ')):
            ver = int(v) if v else e['current']
            with open(la.version_file(root, s, ver)) as f:
                return s, json.load(f), e.get('title') or s
    try:
        return None, lk.load_look(want.replace(' ', '-')), want.replace('-', ' ').capitalize()
    except lk.LookError:
        raise ValueError('no look called %r in this film or among the built-in looks' % name)


def _raw(root, name):
    """The look as stored (preferences NOT applied: a variant keeps what the artist made; offering honours them)."""
    s, lo, t = find_look(root, name)
    if s is None:
        p = os.path.join(lk.LOOK_DIR, str(name).strip().lower().replace(' ', '-') + '.json')
        if os.path.exists(p):
            with open(p) as f:
                lo = json.load(f)
    return s, lo, t


def apply(root, base, words, glow_from=None, grain_from=None):
    """(new look, what changed in words)."""
    lo = copy.deepcopy(base)
    w = (words or '').lower()
    k = _amount(w)
    said = []
    recipe = lo.get('type') == 'recipe'
    # glow: from another look ("with honey's glow", "with the glow of honey", glow_from), or away
    gm = re.search(r"\bwith (?:the |that |a )?(?:(?:soft |softening )?glow of (?:the )?([\w -]+?)(?: look)?(?=\s*(?:[,.;!]|$|\band\b|\bwith\b|\bwithout\b|\bbut\b|\bplus\b))|([\w -]*?)(?:'s)?\s*(?:soft |softening )?glow\b)", w)
    if glow_from or gm:
        src = glow_from or (gm.group(1) or gm.group(2) or '').strip()
        if src in ('', 'soft', 'softening', 'some', 'that', 'this'):
            raise ValueError('which look\'s glow? (name the look whose glow to take)')
        _, other, title = _raw(root, src)
        g = (other.get('spatial') or {}).get('glow')
        if not g:
            raise ValueError('%s has no glow to take' % title)
        lo.setdefault('spatial', {})['glow'] = copy.deepcopy(g)
        said.append('with the glow of %s' % title)
    elif re.search(r'\b(without (?:the |any )?glow|no glow|remove (?:the )?glow)\b', w):
        (lo.get('spatial') or {}).pop('glow', None)
        said.append('without the glow')
    if re.search(r'\b(without (?:the |any )?(?:added )?(?:film )?grain|no (?:added )?(?:film )?grain|remove (?:the |any )?(?:added )?(?:film )?grain)\b', w):
        (lo.get('spatial') or {}).pop('grain', None)
        said.append('without grain')
    elif grain_from or re.search(r'\b(with (?:some |a little |film )?grain|add (?:some )?(?:film )?grain|more grain)\b', w):
        if grain_from:
            _, other, title = _raw(root, grain_from)
            g = copy.deepcopy((other.get('spatial') or {}).get('grain') or {'amount': 0.015, 'size': 1.2})
        else:
            g = copy.deepcopy((lo.get('spatial') or {}).get('grain') or {'amount': 0.0, 'size': 1.2})
            g['amount'] = round(min(0.2, g.get('amount', 0) + 0.012 * k), 4)
        g['asked'] = True                       # the artist asked: kept even with "no added grain" on
        lo.setdefault('spatial', {})['grain'] = g
        said.append('with grain')
    rest = re.sub(r"\bwith (?:the |that |a )?(?:(?:soft |softening )?glow of [\w -]+?(?=\s*(?:[,.;!]|$|\band\b|\bwith\b|\bwithout\b|\bbut\b|\bplus\b))|[\w\s'-]*?glow)\b|\bwithout (?:the |any )?glow\b|\bno glow\b|"
                  r"\b(?:without|no|remove|with|add)\s+(?:the |any |some |a little |added |film )*grain\b", ' ', w)
    if recipe:
        r = lo.setdefault('recipe', {})
        for pat, key, step, lo_, hi_, word in ((r'\b(more contrast|punchier|crisper)\b', 'contrast', 10, -100, 100, 'more contrast'),
                                               (r'\b(less contrast|lower contrast|flatter|softer contrast)\b', 'contrast', -10, -100, 100, 'less contrast'),
                                               (r'\b(more colou?r|richer|more saturat\w*)\b', 'saturation', 8, -100, 100, 'richer colour'),
                                               (r'\b(less colou?r|quieter|muted|less saturat\w*)\b', 'saturation', -8, -100, 100, 'quieter colour'),
                                               (r'\b(brighter|lighter)\b', 'exposure', 0.25, -5, 5, 'brighter'),
                                               (r'\b(darker|dimmer)\b', 'exposure', -0.25, -5, 5, 'darker')):
            if re.search(pat, rest):
                r[key] = round(max(lo_, min(hi_, float(r.get(key, 0.0)) + step * k)), 3)
                said.append(word)
        import photorecipe
        photorecipe.finalize(lo)
    elif re.search(r'\b(contrast|warm|cool|colder|soft|mood|dark|bright|light|airier|punch|harder|crisper|flatter|colou?r|saturat|'
                   r'richer|quieter|muted|haze|dream|fuzz|gentler)', rest):
        try:
            lo, more = la.apply_words(lo, rest)
            said.append(more)
        except ValueError:
            if not said:
                raise
    if 'spatial' in lo and not lo['spatial']:
        lo.pop('spatial')
    if not said:
        raise ValueError('no change I know in %r (with <look>\'s glow, without the glow, no grain, with grain, more / less '
                         'contrast, richer / quieter colour, brighter, darker)' % words)
    return lo, ', '.join(said)


def _short_slug_name(title, limit=32):
    """A slug source no longer than the store's slug limit, cut at a word boundary (never mid-word)."""
    words = re.sub(r'[^a-z0-9]+', ' ', title.lower()).split()
    out = ''
    for wd in words:
        nxt = (out + ' ' + wd).strip()
        if len(nxt) > limit:
            break
        out = nxt
    return out or (words[0][:limit] if words else 'look')


def _content(look):
    return json.dumps({k: v for k, v in look.items() if k not in ('name', 'version', 'description')}, sort_keys=True)


def _same_look(root, idx, look, variant_of):
    """slug of a stored look with the same content made from the same base (asking twice makes no copies)."""
    want = _content(look)
    for s, e in idx['looks'].items():
        if e.get('variant_of') != variant_of:
            continue
        try:
            with open(la.version_file(root, s, e['current'])) as f:
                if _content(json.load(f)) == want:
                    return s
        except (OSError, ValueError):
            continue
    return None


def variant(root, req):
    slug, base, title = _raw(root, req.get('look'))
    new, said = apply(root, base, req.get('words', ''), req.get('glow_from'), req.get('grain_from'))
    title_new = (req.get('name') or '%s, %s' % (title, said)).strip()
    name = _short_slug_name(title_new)
    for key in ('version',):
        new.pop(key, None)
    new['name'] = la.slug_of(name, ())
    new['description'] = ((base.get('description') or '').rstrip('.') + '. Variant: %s.' % said).strip('. ') + ''
    frames = None
    try:
        frames = la.default_frames(root, dict(req, **{'for': req.get('for') or {}}), wait=0) if req.get('check_frames', True) else None
    except Exception:  # noqa: BLE001  (no footage pictures yet: the format and levels are still checked)
        frames = None
    clean, c, bad = la.check(root, new, frames)
    if clean.get('type') == 'recipe':
        # the artist's own photo recipe: the frame checks measure it without its local Highlights (a spatial stage the
        # per-pixel tables leave out), so clipping and crushing are reported, not refused
        c['reported'] = [b for b in bad if b.startswith(('highlights clip', 'shadows crush'))]
        bad = [b for b in bad if b not in c['reported']]
    if bad:
        return {'rejected': bad, 'checks': c, 'said': said}
    with la._locked(root):
        idx = la._index(root)
        d = la._dir(root)
        os.makedirs(d, exist_ok=True)
        taken = set(idx['looks']) | {n for n in os.listdir(d) if os.path.isdir(os.path.join(d, n))}
        same = _same_look(root, idx, clean, slug or title)
        if same:
            return {'look': la._entry_out(root, same, idx['looks'][same]), 'slug': same, 'said': said, 'reused': True,
                    'base': ('%s@%d' % (slug, idx['looks'][slug]['current'])) if slug else None, 'base_title': title}
        s = la.slug_of(name, taken)
        clean['name'], clean['version'] = s, 1
        la._write_new(la.version_file(root, s, 1), clean)
        now = time.time()
        feel = req.get('feel') or ('%s, %s.' % (title, said))
        base_e = idx['looks'].get(slug) or {}
        idx['looks'][s] = {'title': title_new[:1].upper() + title_new[1:], 'feel': feel, 'technical': req.get('technical') or said,
                           'words': req.get('words', ''), 'for': req.get('for') or base_e.get('for') or {},
                           'group': base_e.get('group') or 'variant.%d' % int(now * 1000), 'current': 1, 'kept': False, 'made': now,
                           'variant_of': slug or title, 'kind': base_e.get('kind') or ('recipe' if clean.get('type') == 'recipe' else 'look'),
                           'versions': [{'v': 1, 'words': req.get('words', ''), 'said': said, 'checks': c, 'at': now,
                                         'feel': feel, 'technical': req.get('technical') or said}]}
        la._save_index(root, idx)
        entry = la._entry_out(root, s, idx['looks'][s])
    base_name = ('%s@%d' % (slug, la._index(root)['looks'][slug]['current'])) if slug else None
    return {'look': entry, 'slug': s, 'said': said, 'base': base_name, 'base_title': title}


def main(argv):
    if len(argv) < 4 or argv[1] != 'variant':
        raise SystemExit('usage: lookvariant.py variant ROOT REQ')
    req = json.load(sys.stdin if argv[3] == '-' else open(argv[3]))
    try:
        out = variant(argv[2], req)
    except ValueError as e:
        out = {'isError': True, 'text': str(e)}
    json.dump(out, sys.stdout)
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv))
