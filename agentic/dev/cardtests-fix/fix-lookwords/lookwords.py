# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""Checks for new looks from the artist's words (src/agent/README.md 15), on SYNTHETIC media only (the compare checks'
five synthetic 3840 x 2160 10-bit HEVC clips, ingested through the real pipeline).

    /path/to/_venv/bin/python lookwords.py [--only a,b,...] [--keep] [--reuse] [--standin] [--agent]

Instance: lookfix-words (hidden).

  study    looks.study: the moments through the natural base as one picture, their measures, the format, the limits
  author   looks.author with three looks: the two sound ones are kept with the film (one file per version, outside the
           repository) and offered in a look-compare card at the same moments (base first, the agent's own two lines);
           the one that clips is refused with its reason; nothing is applied to any shot
  refine   "warmer" makes version 2 (version 1 unchanged on disk), measured warmer on the same frames, offered next to
           version 1; "less contrast" and "more glow" change exactly those; "between" blends two looks; back_to goes back
  use      the artist uses the refined look in the card (one undo step): the film keeps it as theirs (kept, version)
  reuse    "use the honey look here": grade.compare with looks ["Honey"] offers that version on other footage
  refuse   an agent cannot keep a look (looks.keep); the stand-in section checks it cannot apply one
  parallel two refinements and two new sets of looks at the same time: no version file is written twice, every look and
           version is in the index (the store's lock)
  chat     the CHAT agent's grade.compare with a film look ("use the honey look here") posts the card (its inner
           grade.options is the tool's own business, not refused by the chat's role filter)
  waiting  (lookfix) one shot's pictures still being made: the chat says it waits, the looks are made once they exist
  launcher (lookfix) the Looks launcher, "compare looks" and "show me a few looks" open the look-compare card, no model
  nested   (lookfix) setup.steps naming grade.apply_option, called by an editor agent, applies nothing (its steps are
           checked as the agent's own calls); the chat agent cannot reach grade.options through it
  refine3  (lookfix) "warmer" on three looks: the last card holds each refined look and its earlier version
  words    (lookfix) an empty look is refused in a film sentence; two uses and one release restore the earlier state
  notready a request before the footage's pictures are ready: refused in film words, nothing stored (no look is kept
           whose checks on the footage did not run)
  (refine also checks that every look on a refined card reads with its authored lines; use checks that an undo clears
   the card's "in use" and the look is no longer kept because of that use)
  standin  (--standin) the scripted editor stand-in, started by task.start mode options, studies, authors and offers
  agent    (--agent) the real editor agent (claude-opus-5-5) for a described feeling: reports what it made
"""
import argparse
import json
import os
import shutil
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..', 'fix-options'))
import optionsfix as of  # noqa: E402
from common.cards import Chat  # noqa: E402
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import chatwin  # noqa: E402,F401  (card queries bring the card into view first)
sys.path.insert(0, os.path.join(HERE, '..', 'fix-compare'))
import synth4k  # noqa: E402

check, wait_for, FAILS = of.check, of.wait_for, of.FAILS
TREE = os.path.abspath(os.path.join(HERE, '..', '..', '..', '..'))
OUT = ''

SOFT = {"tone": {"strength": 1.0, "contrast": 0.96, "black": 0.02, "ceiling": 0.94, "softness": 0.6},
        "tint": {"strength": 1.0, "points": [{"at": 0.0, "hue": 75, "chroma": 0.0}, {"at": 0.5, "hue": 78, "chroma": 0.008},
                                             {"at": 1.0, "hue": 82, "chroma": 0.01}]},
        "skin": {"strength": 1.0, "hue": 38, "width": 64, "limit": 0.01}}
HONEY = {"tone": {"strength": 1.0, "contrast": 1.03, "pivot": 0.42, "mid_lift": 0.035, "black": 0.03, "ceiling": 0.92, "softness": 0.7},
         "tint": {"strength": 1.0, "points": [{"at": 0.0, "hue": 75, "chroma": 0.0015}, {"at": 0.5, "hue": 86, "chroma": 0.016},
                                              {"at": 1.0, "hue": 88, "chroma": 0.019}]},
         "saturation": {"strength": 1.0, "vs_lum": [[0.0, 0.8], [0.5, 1.03], [1.0, 0.8]]},
         "skin": {"strength": 1.0, "hue": 38, "width": 64, "limit": 0.01},
         "spatial": {"glow": {"amount": 0.28, "threshold": 0.55, "radius": 28, "tint": [1.0, 0.9, 0.76]}}}
HARSH = {"tone": {"strength": 1.5, "contrast": 2.0, "pivot": 0.5, "ceiling": 1.0, "softness": 0.0},
         "tint": {"strength": 1.5, "points": [{"at": 0.0, "hue": 30, "chroma": 0.05}, {"at": 1.0, "hue": 30, "chroma": 0.05}]}}


def payload(chat, cid):
    return chat.message(cid)['payload']


def index(inst):
    with open(os.path.join(inst.library_root_lib, 'looks', 'index.json')) as f:
        return json.load(f)['looks']


def opts_after_lines(chat, cid, timeout=40):
    wait_for(lambda: not payload(chat, cid).get('linesPending'), timeout)
    return payload(chat, cid)['options']


def sec_study(chat, st, inst):
    r = chat.as_user('looks.study', {}, timeout=120)
    img = (r.get('image') or {}).get('path', '')
    check('study: the moments through the base as one picture (%d moments)' % len(r.get('frames', [])),
          len(r.get('frames', [])) >= 3 and os.path.exists(img), (len(r.get('frames', [])), img))
    check('study: measures per moment, the format and the limits',
          all('whites' in f and 'warm' in f for f in r['frames']) and 'tone' in r.get('format', '') and 'skin' in r.get('limits', ''))
    check('study: skin is measured where skin-coloured pixels are seen', any('skin_angle' in f for f in r['frames']),
          [f.get('skin_angle') for f in r['frames']])
    if img:
        shutil.copy(img, os.path.join(OUT, 'study.jpg'))


def sec_author(chat, st, inst):
    t = time.time()
    r = chat.as_user('looks.author', {'words': "should feel warm and fuzzy and soft", 'looks': [
        {'name': 'Soft', 'feel': 'Gentle and warm, like a quiet morning.', 'technical': 'A touch less contrast, lifted blacks, a light amber tint.', 'look': SOFT},
        {'name': 'Honey', 'feel': 'Clearly warm and soft; highlights melt into a honey haze.', 'technical': 'Honey tint in mids and highlights, white at 92 %, a warm glow.', 'look': HONEY},
        {'name': 'Harsh', 'feel': 'Hard and red.', 'technical': 'Doubled contrast, heavy red tint.', 'look': HARSH}]}, timeout=180)
    st['author_s'] = time.time() - t
    made = [l['slug'] for l in r.get('looks', [])]
    check('author: the two sound looks are made (%s) in %.1f s' % (made, st['author_s']), made == ['soft', 'honey'], r)
    rej = r.get('rejected') or []
    check('author: the look that clips is refused with its reason', len(rej) == 1 and rej[0]['name'] == 'Harsh' and rej[0]['why'],
          rej)
    if rej:
        print('     refused: %s' % '; '.join(rej[0]['why']))
    for l in r.get('looks', []):
        print('     %s checks %s' % (l['slug'], {k: v for k, v in l['checks'].items() if k != 'lint'}))
    root = inst.library_root_lib
    files = [os.path.join(root, 'looks', s, 'v1.json') for s in made]
    check('author: one file per look in the film\'s own data, not in the repository',
          all(os.path.exists(f) for f in files) and not any(f.startswith(TREE) for f in files), files)
    cid = r.get('cardId')
    st['cid'] = cid
    m = chat.message(cid) if cid else {}
    check('author: offered in a look-compare card', m.get('card') == 'look-compare', m.get('card'))
    opts = opts_after_lines(chat, cid)
    ids = [o['id'] for o in opts]
    check('author: the natural base first, then exactly the new looks', ids == ['neutral', 'look:soft@1', 'look:honey@1'], ids)
    o = {x['id']: x for x in opts}
    check('author: each look carries the agent\'s two lines (how it feels, what is technically different)',
          o.get('look:honey@1', {}).get('feel', '').startswith('Clearly warm') and o['look:soft@1'].get('technical', '').startswith('A touch'),
          [(x.get('feel'), x.get('technical')) for x in opts])
    check('author: the honey look\'s glow reaches the card', ((o.get('look:honey@1', {}).get('spatial') or {}).get('glow') or {}).get('amount', 0) > 0,
          o.get('look:honey@1', {}).get('spatial'))
    check('author: the options refer to the version files', o['look:honey@1']['look'].get('file', '').endswith('/looks/honey/v1.json'))
    g = of.grades(chat, [c['id'] for c in of.v_clips(chat)])
    check('author: nothing is applied to any shot', not any((x or {}).get('look') for x in g.values()), g)
    st['warm1'] = (o['look:honey@1'].get('measured') or {}).get('warm')
    chat.ensure_visible(cid)
    wait_for(lambda: chat.card_eval(cid, 'card.lcFirstPictureMs') >= 0, 10)
    chat.shot_card(cid, os.path.join(OUT, 'author.png'))


def sec_refine(chat, st, inst):
    root = inst.library_root_lib
    v1 = open(os.path.join(root, 'looks', 'honey', 'v1.json')).read()
    r = chat.as_user('looks.refine', {'look': 'Honey', 'words': 'warmer'}, timeout=180)
    check('refine: "warmer" makes version 2', (r.get('look') or {}).get('version') == 2, r)
    check('refine: version 1 is kept unchanged', open(os.path.join(root, 'looks', 'honey', 'v1.json')).read() == v1)
    cid = r.get('cardId')
    opts = opts_after_lines(chat, cid) if cid else []
    ids = [o['id'] for o in opts]
    check('refine: offered next to the version before and the other new look', ids == ['neutral', 'look:honey@2', 'look:honey@1', 'look:soft@1'], ids)
    o = {x['id']: x for x in opts}
    w1, w2 = (o.get('look:honey@1', {}).get('measured') or {}).get('warm'), (o.get('look:honey@2', {}).get('measured') or {}).get('warm')
    check('refine: version 2 measures warmer on the same frames (%s -> %s)' % (w1, w2), w1 is not None and w2 is not None and w2 > w1 + 0.003)
    check('refine: the row is named by the change', 'warmer' in o.get('look:honey@2', {}).get('name', ''), o.get('look:honey@2', {}).get('name'))
    check('refine: every look reads with its authored lines (the earlier version and the sibling too)',
          o.get('look:honey@1', {}).get('feel', '').startswith('Clearly warm') and o.get('look:honey@2', {}).get('feel', '').startswith('Clearly warm')
          and o.get('look:soft@1', {}).get('feel', '').startswith('Gentle and warm') and o.get('look:soft@1', {}).get('technical', '').startswith('A touch')
          and 'warmer' in o.get('look:honey@2', {}).get('technical', ''),
          [(k, v.get('feel'), v.get('technical')) for k, v in o.items()])
    if cid:
        chat.ensure_visible(cid)
        time.sleep(1.0)
        chat.shot_card(cid, os.path.join(OUT, 'refine.png'))

    def cur(slug):
        e = index(inst)[slug]
        return json.load(open(os.path.join(root, 'looks', slug, 'v%d.json' % e['current'])))
    c0 = cur('honey')['tone']['contrast']
    chat.as_user('looks.refine', {'look': 'honey', 'words': 'less contrast'}, timeout=180)
    c1 = cur('honey')['tone']['contrast']
    check('refine: "less contrast" lowers the contrast (%.3f -> %.3f)' % (c0, c1), c1 < c0 - 0.03)
    g0 = cur('honey')['spatial']['glow']['amount']
    chat.as_user('looks.refine', {'look': 'honey', 'words': 'a bit more glow'}, timeout=180)
    g1 = cur('honey')['spatial']['glow']['amount']
    check('refine: "a bit more glow" raises the glow by half a step (%.2f -> %.2f)' % (g0, g1), abs(g1 - g0 - 0.05) < 1e-6)
    r = chat.as_user('looks.refine', {'look': 'soft', 'between': ['soft', 'honey']}, timeout=180)
    b = cur('soft')
    check('refine: "between Soft and Honey" blends them (glow %.3f, version %s)' % (((b.get('spatial') or {}).get('glow') or {}).get('amount', 0),
                                                                                   index(inst)['soft']['current']),
          index(inst)['soft']['current'] == 2 and 0 < b['spatial']['glow']['amount'] < g1)
    n = len(index(inst)['honey']['versions'])
    r = chat.as_user('looks.refine', {'look': 'honey', 'back_to': 2}, timeout=180)
    check('refine: going back to version 2 keeps all %d versions' % n, index(inst)['honey']['current'] == 2 and len(index(inst)['honey']['versions']) == n)
    st['refine_cid'] = r.get('cardId')


def sec_use(chat, st, inst):
    cid = st.get('refine_cid')
    if not cid:
        r = chat.as_user('looks.refine', {'look': 'honey', 'back_to': 2}, timeout=180)
        cid = r['cardId']
    opts = opts_after_lines(chat, cid)
    u0 = of.undo_index(chat)
    chat.as_user('grade.apply_option', {'card': cid, 'option': 'look:honey@2'}, timeout=60)
    g = of.grades(chat, [c['id'] for c in of.v_clips(chat)])
    files = {((x or {}).get('look') or {}).get('file', '') for x in g.values()}
    check('use: every shot gets the honey look, version 2', files and all(f.endswith('/looks/honey/v2.json') for f in files), files)
    check('use: one undo step', of.undo_index(chat) == u0 + 1, (u0, of.undo_index(chat)))
    wait_for(lambda: index(inst)['honey'].get('kept'), 10, 0.2)   # kept by the store's own worker, a moment later
    e = index(inst)['honey']
    check('use: the film keeps it as the artist\'s own look', e.get('kept') and e['current'] == 2, e.get('kept'))
    lst = chat.as_user('looks.list', {})
    check('use: looks.list shows it kept first', lst['film'][0]['slug'] == 'honey' and lst['film'][0]['kept'], [(x['slug'], x['kept']) for x in lst['film']])
    chat.ensure_visible(cid)   # the card is read where the artist would see it (a delegate far out of view is not made)
    wait_for(lambda: chat.card_eval(cid, 'card.lcAppliedId') == 'look:honey@2', 10)
    check('use: the card says the look is in use', chat.card_eval(cid, 'card.lcAppliedId') == 'look:honey@2')
    chat.undo()
    g = of.grades(chat, [c['id'] for c in of.v_clips(chat)])
    check('use: undo takes the look off the shots', not any((x or {}).get('look') for x in g.values()), g)
    gone = wait_for(lambda: chat.card_eval(cid, 'card.lcAppliedId') == '', 15, 0.3)
    check('use: after the undo the card no longer says "in use"', gone, chat.card_eval(cid, 'card.lcAppliedId'))
    wait_for(lambda: not index(inst)['honey'].get('kept'), 10, 0.3)
    e = index(inst)['honey']
    check('use: after the undo the look is no longer kept because of that use', not e.get('kept') and e['current'] == 2, (e.get('kept'), e['current']))


def sec_reuse(chat, st, inst):
    r = chat.as_user('grade.compare', {'looks': ['Honey'], 'shoot': (((chat.tool('library.get', {}).get('groups') or {}).get('shoots') or [{}])[0].get('title') or '')},
                     timeout=120)
    ids = [o['id'] for o in payload(chat, r['cardId'])['options']]
    check('reuse: "use the honey look here" offers the kept version', ids == ['neutral', 'look:honey@2'], ids)


def sec_refuse(chat, st, inst):
    try:
        chat.tool('looks.keep', {'look': 'soft'}, actor='agent')
        ok = False
    except Exception as e:  # noqa: BLE001
        ok = 'artist' in str(e)
    check('refuse: an agent cannot keep a look', ok)


def _lookauthor(cmd, root, req, env=None):
    import subprocess
    p = subprocess.run([sys.executable, '-I', os.path.join(TREE, 'agentic', 'autoedit', 'lookauthor.py'), cmd, root, '-'],
                       input=json.dumps(req), capture_output=True, text=True, timeout=300, env=dict(os.environ, **(env or {})))
    try:
        return p.returncode, json.loads(p.stdout or '{}'), p.stderr.strip()
    except ValueError:
        return p.returncode, {}, p.stderr.strip()


def sec_parallel(chat, st, inst):
    from concurrent.futures import ThreadPoolExecutor
    root = inst.library_root_lib
    before = {k: [v['v'] for v in e['versions']] for k, e in index(inst).items()}
    # [lookfix] two refinements and SIX authors at the same moment (several with the same name), each its own process
    authors = [('author', {'words': 'race %d' % i, 'looks': [{'name': 'Race%s' % 'AABBCA'[i], 'feel': 'f%d' % i, 'technical': 't%d' % i,
                                                              'look': SOFT if i % 2 else HONEY}]}) for i in range(6)]
    jobs = [('refine', {'look': 'soft', 'words': 'warmer'}), ('refine', {'look': 'soft', 'words': 'cooler'})] + authors
    with ThreadPoolExecutor(len(jobs)) as ex:
        res = list(ex.map(lambda j: _lookauthor(j[0], root, j[1]), jobs))
    check('parallel: all %d calls finished' % len(jobs), all(r[0] == 0 for r in res), [(r[0], r[2][-200:]) for r in res])
    vs = sorted(r[1]['look']['version'] for r in res[:2] if r[0] == 0)
    idx = index(inst)
    sv = [v['v'] for v in idx['soft']['versions']]
    check('parallel: two refinements at once make two different versions (%s), both in the index (%s)' % (vs, sv),
          len(set(vs)) == 2 and all(v in sv for v in vs) and all(v in sv for v in before.get('soft', [])))
    words = {}
    for v in vs:
        with open(os.path.join(root, 'looks', 'soft', 'v%d.json' % v)) as f:
            words[v] = json.load(f).get('description', '')
    check('parallel: each version file holds its own refinement', sorted('warmer' in w for w in words.values()) == [False, True]
          and sorted('cooler' in w for w in words.values()) == [False, True], words)
    made = sorted(l['slug'] for r in res[2:] for l in r[1].get('looks', []))
    check('parallel: six sets at once are all in the index under different names (%s)' % made,
          len(made) == 6 and len(set(made)) == 6 and all(m in idx and os.path.exists(os.path.join(root, 'looks', m, 'v1.json')) for m in made))
    feels = sorted(idx[m]['feel'] for m in made if m in idx)
    check('parallel: each kept its own lines (%s)' % feels, feels == ['f%d' % i for i in range(6)])
    check('parallel: the looks there before are all still there, with every version', all(k in idx and all(v in [x['v'] for x in idx[k]['versions']] for v in vs0)
                                                                                         for k, vs0 in before.items()), sorted(idx))
    left = [n for n in os.listdir(os.path.join(root, 'looks')) if n.endswith('.tmp')]
    check('parallel: no half-written file left behind', not left, left)
    # the lock is bounded: a writer that holds it too long makes the others refuse in film words, nothing half done
    import fcntl
    fd = os.open(os.path.join(root, 'looks', '.lock'), os.O_RDWR | os.O_CREAT)
    fcntl.flock(fd, fcntl.LOCK_EX)
    try:
        t = time.time()
        code, out, err = _lookauthor('author', root, {'words': 'busy', 'looks': [{'name': 'Busy', 'feel': 'f', 'technical': 't', 'look': SOFT}]},
                                     env={'KDL_LOOK_LOCK_WAIT': '1.5'})
        dt = time.time() - t
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)
    check('parallel: a held lock times out (%.1f s) with a sentence, nothing stored' % dt,
          code == 2 and 'busy' in err and 'busy' not in index(inst) and not os.path.exists(os.path.join(root, 'looks', 'busy')), (code, err))


def sec_chat(chat, st, inst):
    shoot = (((chat.tool('library.get', {}).get('groups') or {}).get('shoots') or [{}])[0].get('title') or '')
    before = {m['id'] for m in chat.cards('look-compare')}
    try:
        r = inst.call('grade.compare', {'looks': ['Honey'], 'shoot': shoot}, ctx={'actor': 'agent', 'role': 'chat', 'origin': 'lookwords'}, timeout=120)
        err = ''
    except Exception as e:  # noqa: BLE001
        r, err = {}, str(e)
    check('chat: the chat agent\'s "use the honey look here" posts a card', bool(r.get('cardId')) and r['cardId'] not in before, err or r)
    if r.get('cardId'):
        ids = [o['id'] for o in payload(chat, r['cardId'])['options']]
        check('chat: the card offers the honey look', any(i.startswith('look:honey@') for i in ids), ids)
        opts = opts_after_lines(chat, r['cardId'])
        h = [o for o in opts if o['id'].startswith('look:honey@')]
        check('chat: the honey look reads with its authored line', h and h[0].get('feel', '').startswith('Clearly warm'), [o.get('feel') for o in h])
    try:
        inst.call('grade.options', {}, ctx={'actor': 'agent', 'role': 'chat', 'origin': 'lookwords'}, timeout=60)
        refused = False
    except Exception as e:  # noqa: BLE001
        refused = 'not available' in str(e)
    check('chat: the chat agent still cannot call grade.options itself', refused)


def sec_notready(chat, st, inst):
    import tempfile
    d = tempfile.mkdtemp(prefix='lw-notready-', dir=OUT)
    with open(os.path.join(d, 'library.json'), 'w') as f:
        json.dump({'clips': [{'id': 'c1', 'frames': {'count': 0, 'dir': 'frames/c1'}}],
                   'groups': {'shoots': [{'id': 's1', 'title': 'New', 'clips': ['c1']}]}}, f)
    t = time.time()
    code, out, err = _lookauthor('author', d, {'words': 'warm', 'for': {'shoot': 'New'},
                                               'looks': [{'name': 'Soft', 'feel': 'f', 'technical': 't', 'look': SOFT}]}, env={'KDL_LOOK_FRAME_WAIT': '2'})
    check('notready: refused while the pictures are not ready, in film words (%.1f s)' % (time.time() - t),
          code == 2 and 'still being prepared' in err and not out, (code, err, out))
    check('notready: nothing stored', not os.path.exists(os.path.join(d, 'looks', 'soft')) and not os.path.exists(os.path.join(d, 'looks', 'index.json')))
    code, out, err = _lookauthor('study', d, {'for': {'shoot': 'New'}}, env={'KDL_LOOK_FRAME_WAIT': '1'})
    check('notready: the study says so too', code == 2 and 'still being prepared' in err, (code, err))
    with open(os.path.join(d, 'library.json'), 'w') as f:
        json.dump({'clips': [], 'groups': {'shoots': []}}, f)
    code, out, err = _lookauthor('author', d, {'words': 'warm', 'looks': [{'name': 'Soft', 'feel': 'f', 'technical': 't', 'look': SOFT}]})
    check('notready: no footage at all is refused in film words', code == 2 and 'no footage' in err, (code, err))
    shutil.rmtree(d, ignore_errors=True)


def sec_waiting(chat, st, inst):
    """[lookfix] a feeling asked for while one shot's pictures are still being made: the chat says it waits, the looks
    are made once the pictures exist (checked on all of them), and the line goes."""
    import threading
    root = inst.library_root_lib
    lib = json.load(open(os.path.join(root, 'library.json')))
    c = [x for x in lib['clips'] if (x.get('frames') or {}).get('count')][0]
    d = os.path.join(root, c['frames']['dir'])
    hidden = d + '.lw-hidden'
    os.rename(d, hidden)
    threading.Timer(4.0, lambda: os.rename(hidden, d)).start()
    box = {}
    t = time.time()

    def go():
        try:
            box['r'] = chat.as_user('looks.author', {'words': 'gentle', 'clips': [c['id']], 'looks': [
                {'name': 'Gentle', 'feel': 'Quiet and gentle.', 'technical': 'Slightly lower contrast.', 'look': SOFT}]}, timeout=120)
        except Exception as e:  # noqa: BLE001
            box['e'] = str(e)
    th = threading.Thread(target=go)
    th.start()
    line = wait_for(lambda: [m for m in chat.messages() if m.get('kind') == 'status' and 'Waiting for the new footage' in str(m.get('text'))], 3.5, 0.2)
    check('waiting: the chat says it waits for the new footage\'s pictures', bool(line), [m.get('text') for m in chat.messages()[-4:]])
    th.join(130)
    r = box.get('r') or {}
    check('waiting: the look is made once the pictures exist (%.1f s), checked on them' % (time.time() - t),
          bool(r.get('cardId')) and (r.get('looks') or [{}])[0].get('checks', {}).get('frames', 0) > 0 if r else False, box)
    gone = wait_for(lambda: not [m for m in chat.messages() if m.get('kind') == 'status' and 'Waiting for the new footage' in str(m.get('text'))], 5, 0.2)
    check('waiting: the line goes when the looks are made', gone)
    if os.path.exists(hidden):
        os.rename(hidden, d)


def sec_nested(chat, st, inst):
    """(lookfix) an agent cannot apply a look by wrapping grade.apply_option in setup.steps: the steps it names are its own
    calls and are checked as such (role filter, look guard, version guard)"""
    clips = [c['id'] for c in of.v_clips(chat)]
    before = of.grades(chat, clips)
    looked0 = sorted(k for k, x in before.items() if (x or {}).get('look'))
    cid = st.get('refine_cid') or st.get('cid')
    applied, err = None, ''
    try:
        r = inst.call('setup.steps', {'label': 'x', 'steps': [{'tool': 'grade.apply_option', 'args': {'card': cid, 'option': 'look:honey@2'}}]},
                      ctx={'actor': 'agent', 'role': 'editor', 'origin': 'mcp'}, timeout=60)
        steps = r.get('steps') or []
        applied = bool(steps) and all(x.get('ok') for x in steps)
        err = json.dumps(steps)[:300]
    except Exception as e:  # noqa: BLE001
        applied, err = False, str(e)[:300]
    after = of.grades(chat, clips)
    looked1 = sorted(k for k, x in after.items() if (x or {}).get('look'))
    check('nested: an editor agent\'s setup.steps cannot apply a look to the cut', applied is False and looked1 == looked0, (applied, err, looked0, looked1))
    try:
        r = inst.call('setup.steps', {'label': 'x', 'steps': [{'tool': 'grade.options', 'args': {}}]},
                      ctx={'actor': 'agent', 'role': 'chat', 'origin': 'mcp'}, timeout=60)
        refused = not all(x.get('ok') for x in (r.get('steps') or [{}]))
    except Exception:  # noqa: BLE001
        refused = True
    check('nested: the chat agent cannot reach a tool it is not given through setup.steps', refused)
    # a technical step on the artist's behalf still works (the 'Took care of' lines)
    r = chat.as_user('setup.steps', {'label': 'nothing', 'steps': [{'tool': 'looks.list', 'args': {}}]}, timeout=60)
    check('nested: the artist\'s own setup.steps still run their steps', (r.get('steps') or [{}])[0].get('ok') is True, r)


def sec_refine3(chat, st, inst):
    """(lookfix) "warmer" on three looks made together: the last card shows every refined look next to its earlier version"""
    import copy
    looks = []
    for n, lk in (('Dusk', SOFT), ('Amber', HONEY), ('Mist', SOFT)):
        l2 = copy.deepcopy(lk)
        if n == 'Mist':
            l2['tone']['contrast'] = 0.92
        looks.append({'name': n, 'feel': '%s feel line.' % n, 'technical': '%s technical line.' % n, 'look': l2})
    r = chat.as_user('looks.author', {'words': 'three for refine', 'looks': looks}, timeout=180)
    made = [l['slug'] for l in r.get('looks', [])]
    check('refine3: three looks made', len(made) == 3, r)
    cid = None
    for slug in made:
        rr = chat.as_user('looks.refine', {'look': slug, 'words': 'warmer'}, timeout=180)
        cid = rr.get('cardId')
    opts = opts_after_lines(chat, cid) if cid else []
    ids = [o['id'] for o in opts]
    want = {'look:%s@%d' % (s, v) for s in made for v in (1, 2)}
    check('refine3: after "warmer" on three looks the card holds each refined look and its earlier version', want <= set(ids), ids)
    o = {x['id']: x for x in opts}
    check('refine3: earlier versions keep their own lines',
          all(o.get('look:%s@1' % s, {}).get('feel', '').endswith('feel line.') for s in made), [(k, v.get('feel')) for k, v in o.items()])
    if cid:
        for _ in range(4):   # the newest card's delegate is made a moment after the list settles
            try:
                chat.ensure_visible(cid)
                break
            except RuntimeError:
                time.sleep(1.0)
        time.sleep(1.0)
        rect = chat.card_rect(cid) or {'h': -1}
        chat.shot_card(cid, os.path.join(OUT, 'refine3.png'))
        check('refine3: a card of %d looks stays inside the window' % len(ids), rect['h'] > 0 and rect['h'] < 2000, rect)


def sec_words(chat, st, inst):
    """(lookfix) a look with nothing inside is refused in a film sentence; keep-by-use is idempotent"""
    r = chat.as_user('looks.author', {'words': 'nothing', 'looks': [{'name': 'Empty', 'feel': 'x', 'technical': 'y', 'look': {}}]}, timeout=120)
    rej = r.get('rejected') or []
    txt = json.dumps(rej)
    check('words: an empty look is refused without internal names', rej and "'check'" not in txt and 'available' not in txt
          and 'Traceback' not in txt, txt[:300])
    idx = index(inst)
    slug = 'soft' if 'soft' in idx else sorted(idx)[0]
    e0 = idx[slug]
    k0, c0 = e0.get('kept', False), e0['current']
    chat.as_user('looks.keep', {'look': slug, 'version': 1, 'by_use': True})
    chat.as_user('looks.keep', {'look': slug, 'version': e0['versions'][-1]['v'], 'by_use': True})
    chat.as_user('looks.keep', {'look': slug, 'release': True})
    e1 = index(inst)[slug]
    check('words: two uses then one release put back the state from before the first use', (e1.get('kept', False), e1['current']) == (k0, c0),
          ((k0, c0), (e1.get('kept'), e1['current'])))


def sec_launcher(chat, st, inst):
    """[lookfix] the Looks launcher and the plain phrasings open the compare view, without a model"""
    for text in ('compare looks', 'show me a few looks', 'looks'):
        r = chat.tool('instant.recognise', {'text': text})
        check('launcher: "%s" is recognised locally as the compare view (%s)' % (text, r.get('tool')), r.get('local') is True and r.get('tool') == 'grade.compare', r)
    before = {m['id'] for m in chat.cards('look-compare')}
    chat.as_user('instant.run', {'command': 'looks', 'origin': 'launcher'})
    new = wait_for(lambda: [m for m in chat.cards('look-compare') if m['id'] not in before], 60, 0.5)
    check('launcher: the Looks launcher opens the look-compare card', bool(new))
    gone = [m for m in chat.cards('grade-options') if m['id'] not in st.get('go_before', set())]
    check('launcher: and not the older grade-options card', not gone, [m['id'] for m in gone])


def run_task(chat, words, control, ctl_text, timeout=180):
    with open(control, 'w') as f:
        f.write(ctl_text)
    before = {m['id'] for m in chat.cards('look-compare')}
    chat.as_user('task.start', {'brief': words, 'mode': 'options', 'words': words})
    new = wait_for(lambda: [m for m in chat.cards('look-compare') if m['id'] not in before], timeout, 1)
    wait_for(lambda: not chat.tool('task.status', {}).get('running'), timeout, 1)
    with open(control, 'w') as f:
        f.write('')
    return new


def sec_standin(chat, st, inst, control):
    new = run_task(chat, 'the skin shoot should feel warm and fuzzy and soft', control, '[standin:lookwords]')
    ok = bool(new)
    check('standin: a task in options mode makes looks and offers them in the card', ok)
    if ok:
        opts = opts_after_lines(chat, new[0]['id'])
        names = [o['name'] for o in opts]
        check('standin: the base and the two sound looks, never the one that clips', len(opts) == 3 and not any('Harsh' in n for n in names), names)
        g = of.grades(chat, [c['id'] for c in of.v_clips(chat)])
        check('standin: nothing applied', not any((x or {}).get('look') for x in g.values()))
        slug = [o['id'] for o in opts if o['id'].startswith('look:honey')][0][5:].split('@')[0]
        new2 = run_task(chat, 'warmer please', control, '[standin:refine=warmer] look=%s' % slug)
        ids = [o['id'] for o in payload(chat, new2[0]['id'])['options']] if new2 else []
        check('standin: "warmer" is refined and offered next to the one before', ('look:%s@2' % slug) in ids and ('look:%s@1' % slug) in ids, ids)
    said = [m for m in chat.messages() if m.get('kind') == 'agent' and m.get('text')]
    last = [str(m.get('text', '')) for m in said][-3:]
    check('standin: the closing words speak of looks, not of a version', last and not any('In a new version' in t for t in last)
          and any('you choose' in t for t in last), last)


def sec_agent(chat, st, inst):
    words = 'the skin shoot should feel warm and fuzzy and soft, like a memory'
    before = {m['id'] for m in chat.cards('look-compare')}
    c0 = chat.agent_cost() if hasattr(chat, 'agent_cost') else None
    t = time.time()
    chat.as_user('task.start', {'brief': 'Looks for the first shoot from the artist\'s words.', 'mode': 'options', 'words': words})
    new = wait_for(lambda: [m for m in chat.cards('look-compare') if m['id'] not in before], 600, 2)
    wait_for(lambda: not chat.tool('task.status', {}).get('running'), 600, 2)
    dt = time.time() - t
    check('agent: the editor agent made looks and offered them (%.0f s)' % dt, bool(new))
    if new:
        opts = opts_after_lines(chat, new[-1]['id'])
        for o in opts:
            print('     %-24s | %s | %s' % (o['name'], o.get('feel'), o.get('technical')))
        chat.ensure_visible(new[-1]['id'])
        time.sleep(1.5)
        chat.shot_card(new[-1]['id'], os.path.join(OUT, 'agent.png'))
    try:
        print('     index:', json.dumps({k: {'title': v['title'], 'checks': v['versions'][-1]['checks']} for k, v in index(inst).items()}, indent=None)[:3000])
    except Exception:  # noqa: BLE001
        pass
    print('     cost: %s -> %s' % (c0, chat.agent_cost() if hasattr(chat, 'agent_cost') else None))


def main():
    global OUT
    ap = argparse.ArgumentParser()
    ap.add_argument('--only', default='study,author,refine,use,reuse,refuse,parallel,chat,nested,refine3,words,notready,waiting,launcher')
    ap.add_argument('--keep', action='store_true')
    ap.add_argument('--reuse', action='store_true')
    ap.add_argument('--standin', action='store_true')
    ap.add_argument('--agent', action='store_true')
    a = ap.parse_args()
    only = a.only.split(',') + (['standin'] if a.standin else []) + (['agent'] if a.agent else [])
    inst = of.make_instance('lookfix-words')
    OUT = os.path.join(os.path.dirname(inst.library_root), 'lookwords')
    os.makedirs(OUT, exist_ok=True)
    control = os.path.join(OUT, 'standin-control.txt')
    env = {'KDL_CHAT_MODEL': 'claude-sonnet-5-5', 'KDL_EDITOR_MODEL': 'claude-opus-5-5'}
    if a.standin and not a.agent:
        env.update({'KDL_DEEP_STANDIN': os.path.join(TREE, 'agentic', 'dev', 'agenttests', 'standin_editor.py'), 'KDL_STANDIN_SECONDS': '2',
                    'KDL_STANDIN_CONTROL': control})
    if a.reuse and inst.running():
        chat = Chat(inst)
    else:
        try:
            inst.stop()
        except Exception:  # noqa: BLE001
            pass
        for d in (inst.library_root, inst.chat_store):
            shutil.rmtree(d, ignore_errors=True)
            os.makedirs(d, exist_ok=True)
        inst.start(env=env)
        chat = Chat(inst)
        chat.clear()
        synth4k.ingest(inst)
    wait_for(lambda: of.v_clips(chat), 90, 1)
    inst.library_root_lib = chat.tool('library.get', {}).get('root') or ''
    if not inst.library_root_lib:
        import glob
        inst.library_root_lib = sorted(glob.glob(os.path.join(inst.library_root, '*', 'library.json')))[-1].rsplit('/', 1)[0]
    print('film data', inst.library_root_lib, flush=True)
    st = {}
    try:
        st['go_before'] = {m['id'] for m in chat.cards('grade-options')}
        for name in ('study', 'author', 'refine', 'use', 'reuse', 'refuse', 'parallel', 'chat', 'nested', 'refine3', 'words', 'notready', 'waiting', 'launcher', 'standin', 'agent'):
            if name not in only:
                continue
            if name in ('refine', 'use', 'reuse', 'parallel', 'chat', 'nested') and 'cid' not in st and not os.path.exists(os.path.join(inst.library_root_lib, 'looks', 'honey')):
                sec_author(chat, st, inst)
            try:
                if name == 'standin':
                    sec_standin(chat, st, inst, control)
                else:
                    globals()['sec_' + name](chat, st, inst)
            except Exception as e:  # noqa: BLE001
                import traceback
                traceback.print_exc()
                check('%s: ran to the end' % name, False, repr(e))
            c = inst.crashed()
            if c:
                check('application alive', False, c.get('reason'))
                break
    finally:
        if not a.keep:
            inst.stop()
    print('screens in', OUT)
    print('%d failure(s)%s' % (len(FAILS), (': ' + ', '.join(FAILS)) if FAILS else ''))
    return len(FAILS)


if __name__ == '__main__':
    sys.exit(main())
