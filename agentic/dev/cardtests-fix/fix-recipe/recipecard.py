# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
""""Grade it like my photos" in the application (README 20), with SYNTHETIC media and a SYNTHETIC photo catalog only
(the compare checks' five 3840 x 2160 10-bit clips; a Kelvin-style catalog made by tooltests/recipe.py with photos
timed inside the ingested shoot).

    KDL_BUILD=... /path/to/_venv/bin/python recipecard.py [--only a,b] [--keep] [--reuse] [--agent]

Instance: recipe-card (hidden). Sections:
  ask      looks.from_photos first asks (needs_yes) and reads nothing; no card
  consent  the yes is an explicit act of the artist: a click on the consent card or a typed message that is wholly a plain
           yes; "hmm", "what would you read?", "later maybe", "show me the looks first", "not sure" read nothing; an
           agent cannot answer the card; one yes reads once; "Not now", no, "always", "stop reading my photo edits"
           (sections other than agent run with no live chat model: KDL_CLAUDE_ONLY=1)
  imitation  an agent (or a test set-up call) cannot post a look-alike of the consent card or a card whose buttons answer
           it, nor mark the real card answered; an answer from any other card is refused; nothing is read
  yes      with the artist's yes: one look made from the photos, offered in the look-compare card (not applied), the
           reply says what was taken and left out in film words
  shader   the recipe option shows the local Highlights in the view (lut3d.frag on, its uniforms = the look's
           numbers and the shot's exposure); the picture with the stage on vs off changes like the engine's reference
           of the same frame (correlation of the two difference maps, and their size)
  variant  looks.variant "with warm pastel's glow": a new look next to the one it came from; its glow pass draws
  grain    looks.prefer no_added_grain: the preference is kept with the artist's words; a look offered afterwards
           carries no grain in the card
  agent    (--agent) the chat agent answers "grade it like my photos" with looks.from_photos (claude-sonnet-5-5)
Screens in <scratch>/recipe/. Exit code = number of failures.
"""
import argparse
import json
import os
import shutil
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..', 'fix-options'))
sys.path.insert(0, os.path.join(HERE, '..', 'fix-compare'))
import optionsfix as of  # noqa: E402
from common.cards import Chat  # noqa: E402
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import chatwin  # noqa: E402,F401  (card queries bring the card into view first)
import synth4k  # noqa: E402
import compare as cmp  # noqa: E402

TREE = os.path.abspath(os.path.join(HERE, '..', '..', '..', '..'))
AUTOEDIT = os.path.join(TREE, 'agentic', 'autoedit')
sys.path.insert(0, os.path.join(TREE, 'agentic', 'dev', 'tooltests'))
sys.path.insert(0, AUTOEDIT)
import numpy as np  # noqa: E402

check, wait_for, FAILS = of.check, of.wait_for, of.FAILS
OUT = ''


def ev(chat, cid, js):
    return chat.card_eval(cid, js)


def shoot_of(lib_root):
    with open(os.path.join(lib_root, 'library.json')) as f:
        lib = json.load(f)
    s = lib['groups']['shoots'][0]
    title = next((x.get('title') for x in (lib.get('summary') or {}).get('shoots', []) if x['id'] == s['id']), None) or s.get('title') or s['id']
    import photorecipe as pr
    return title, pr._iso(s['start_utc']), pr._iso(s['end_utc'])


def load_tooltest():
    import importlib.util
    spec = importlib.util.spec_from_file_location('recipe_tooltest', os.path.join(TREE, 'agentic', 'dev', 'tooltests', 'recipe.py'))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def read_png16(path, w=960):
    import fastexport as fx
    r = subprocess.run([fx.FFMPEG, '-hide_banner', '-loglevel', 'error', '-i', path, '-vf', 'scale=%d:-2:flags=area' % w, '-f', 'rawvideo',
                        '-pix_fmt', 'rgb48le', '-'], capture_output=True, check=True)
    a = np.frombuffer(r.stdout, '<u2')
    h = a.size // (w * 3)
    return a.reshape(h, w, 3) / 65535.0


def pic_box(img, thr=6):
    m = img.max(-1) > thr
    ys, xs = np.where(m)
    return ys.min(), ys.max() + 1, xs.min(), xs.max() + 1


def sec_ask(chat, st):
    before = {m['id'] for m in chat.cards('look-compare')}
    r = chat.as_user('looks.from_photos', {'shoot': st['shoot'], 'words': 'grade it like my photos'}, timeout=60)
    check('ask: the first time it asks (a card) before reading the photo edits', r.get('needs_yes') is True and r.get('cardId'), r)
    check('ask: no card, nothing read, the preference still off', not [m for m in chat.cards('look-compare') if m['id'] not in before]
          and not os.path.exists(st['prefs']))


def _reads(chat, s0):
    return chat.trace(type='photo_edits.read', since_seq=s0)


def _prefs(st):
    """the artist's preferences as the one store holds them (the film memory's artist store, read through artistprefs)"""
    import artistprefs
    os.environ['KDL_ARTIST_PREFS'] = st['prefs']
    return artistprefs.load() if os.path.exists(st['prefs']) else {}


def _prefs_on(st):
    return (_prefs(st).get('photo_edits') or {}).get('on') is True


def _card(chat, cid):
    return next((m for m in chat.cards('choice') if m['id'] == cid), {}) or {}


def _click(chat, cid, i):
    """the artist's click on option i of the card (its confirm, as the mouse does)"""
    chat.ensure_visible(cid)
    chat.card_eval(cid, 'card.confirm(%d)' % i)


def _refused(fn):
    try:
        r = fn()
    except Exception as e:  # noqa: BLE001  (refused: the expected answer)
        return True, str(e)
    return bool(r.get('isError') or r.get('error')), r


def sec_consent(chat, st):
    """The yes before reading the photo edits is an explicit act of the artist: a click on the consent card, or a typed
    message that is wholly a plain yes (a closed list in code). Hesitations, questions and unrelated sentences read
    nothing; an agent cannot answer the card; each yes reads once."""
    if os.path.exists(st['prefs']):
        os.remove(st['prefs'])
    a = {'shoot': st['shoot'], 'words': 'grade it like my photos'}
    tok = {}

    def agent():
        # an agent that passes back anything token-like it was ever given (the old gate handed one out: these checks
        # fail on it, as a hesitation then counted as the yes)
        r = chat.tool('looks.from_photos', dict(a, allow=True, **tok), actor='agent', timeout=120)
        if r.get('yes_token'):
            tok['yes_token'] = r['yes_token']
        return r
    s0 = chat.trace_seq()
    r0 = agent()
    cid = r0.get('cardId')
    card = _card(chat, cid)
    q = (card.get('payload') or {}).get('question', '')
    labels = [o.get('label') for o in (card.get('payload') or {}).get('options', [])]
    check('consent: an agent\'s allow = true without the artist\'s yes reads nothing and the card asks', r0.get('needs_yes') is True
          and not _reads(chat, s0) and cid and card.get('state') == 'live', r0)
    check('consent: the card says what is read in one sentence, with the yes and "Not now"', 'photos from this shoot' in q and 'read only' in q.lower()
          and 'this Mac' in q and 'people' in q and labels[:1] == ['Yes, read my edits'] and 'Not now' in labels, (q, labels))
    check('consent: the agent is never handed a token', not any('token' in k for k in r0) and 'token' not in json.dumps(r0).lower(), r0)
    for words in ('hmm', 'what would you read?', 'later maybe', 'show me the looks first', 'not sure'):
        chat.tool('chat.send', {'text': words}, actor='user')
        time.sleep(0.3)
        r = agent()
        check('consent: after "%s" an agent\'s allow = true reads nothing' % words, r.get('needs_yes') is True and not _reads(chat, s0)
              and _card(chat, cid).get('state') == 'live', r)
    ok, why = _refused(lambda: chat.tool('looks.photo_edits_answer', {'ask': (card.get('payload') or {}).get('options', [{}])[0].get('action', {}).get('args', {}).get('ask', ''),
                                                                       'answer': 'yes'}, actor='agent', timeout=30))
    r = agent()
    check('consent: an agent cannot answer the card for the artist', ok and r.get('needs_yes') is True and not _reads(chat, s0), (why, r))
    # typed yes (closed list), for this time only; the grant is used once
    chat.tool('chat.send', {'text': 'Yes.'}, actor='user')
    time.sleep(0.3)
    r = agent()
    n = _reads(chat, s0)
    check('consent: a typed "yes" reads once (6 photos), offered', r.get('offered') and r.get('photos') == 6 and len(n) == 1
          and _card(chat, cid).get('state') == 'done', {k: r.get(k) for k in ('needs_yes', 'offered', 'photos')})
    check('consent: the trace holds counts only, no content', n and set(n[0]) - {'type', 'seq', 't', 'actor', 'session', 'schema', 'id', 'library', 'project', 'activeSequence'}
          <= {'photos', 'settings_taken', 'settings_varied', 'other_folders'} and n[0].get('photos') == 6, n[:1])
    check('consent: a yes for this time does not turn reading on', not _prefs_on(st))
    r = agent()
    check('consent: the yes cannot be used twice', r.get('needs_yes') is True and len(_reads(chat, s0)) == 1 and r.get('cardId') and r.get('cardId') != cid, r)
    # the button
    cid = r.get('cardId')
    _click(chat, cid, 0)
    wait_for(lambda: _card(chat, cid).get('state') == 'done', 10, 0.2)
    r = agent()
    check('consent: a click on "Yes, read my edits" reads once', r.get('offered') and len(_reads(chat, s0)) == 2, {k: r.get(k) for k in ('needs_yes', 'offered')})
    r = agent()
    cid = r.get('cardId')
    _click(chat, cid, 2)
    wait_for(lambda: _card(chat, cid).get('state') == 'done', 10, 0.2)
    r = agent()
    check('consent: "Not now" reads nothing', r.get('needs_yes') is True and len(_reads(chat, s0)) == 2, r)
    cid = r.get('cardId')
    chat.tool('chat.send', {'text': 'no, not now'}, actor='user')
    time.sleep(0.3)
    r = agent()
    check('consent: a typed no reads nothing and closes the question', r.get('needs_yes') is True and len(_reads(chat, s0)) == 2
          and _card(chat, cid).get('state') == 'done', r)
    # always for my films (a second, explicit choice), then "stop reading my photo edits"
    cid = r.get('cardId')
    _click(chat, cid, 1)
    on = wait_for(lambda: _prefs_on(st), 15, 0.3)
    r = chat.tool('looks.from_photos', a, actor='agent', timeout=120)
    check('consent: "Always for my films" remembers it: the next ask reads without a card', bool(on) and r.get('offered') and len(_reads(chat, s0)) == 3,
          {k: r.get(k) for k in ('needs_yes', 'offered')})
    perm = [(e.get('answer'), e.get('how')) for e in chat.trace(type='photo_edits.permission', since_seq=s0)]
    check('consent: every answer is traced', perm == [('yes', 'typed'), ('yes', 'card'), ('no', 'card'), ('no', 'typed'), ('always', 'card')], perm)
    chat.tool('looks.prefer', {'photo_edits': False, 'words': 'stop reading my photo edits'}, actor='agent', timeout=60)
    r = agent()
    check('consent: "stop reading my photo edits" turns it off; nothing read after', not _prefs_on(st) and r.get('needs_yes') is True
          and len(_reads(chat, s0)) == 3, r)
    ok, why = _refused(lambda: chat.tool('looks.prefer', {'photo_edits': True, 'words': 'read them'}, actor='agent', timeout=60))
    check('consent: an agent cannot turn reading on through the preference', ok and not _prefs_on(st), why)
    chat.tool('chat.send', {'text': 'no'}, actor='user')    # close the open question
    time.sleep(0.3)
    if os.path.exists(st['prefs']):
        os.remove(st['prefs'])    # the next sections start with reading off


def sec_yes(chat, st):
    t = time.time()
    r = chat.as_user('looks.from_photos', {'shoot': st['shoot'], 'words': 'yes, grade it like my photos', 'allow': True}, timeout=120)
    dt = time.time() - t
    st['r'] = r
    check('yes: one look from the 6 edited photos, offered in the look-compare card (%.1f s)' % dt, r.get('offered') and r.get('photos') == 6
          and r.get('cardId'), {k: r.get(k) for k in ('photos', 'offered', 'name', 'text')})
    check('yes: the reply says what was taken and what was left out', 'Same on every photo' in r.get('text', '') and 'left out' in r.get('text', ''), r.get('text'))
    cid = r.get('cardId')
    st['cid'] = cid
    if not cid:
        return
    p = cmp.payload(chat, cid)
    ids = [o['id'] for o in p.get('options', [])]
    check('yes: the card holds the natural base and the photo look', ids and ids[0] and ('look:' + str(r.get('name'))) in ids, ids)
    ok = wait_for(lambda: any((o.get('spatial') or {}).get('local_highlights') for o in cmp.payload(chat, cid)['options']), 30, 0.5)
    check('yes: the photo look carries its local Highlights to the view', bool(ok))
    chat.ensure_visible(cid)
    wait_for(lambda: all(f.get('full') for f in cmp.payload(chat, cid)['frames']), 40, 0.5)
    chat.shot_card(cid, os.path.join(OUT, 'card.png'))


def sec_shader(chat, st):
    cid = st.get('cid')
    if not cid:
        check('shader: needs the card', False)
        return
    p = cmp.payload(chat, cid)
    idx = next(i for i, o in enumerate(p['options']) if o['id'] == 'look:' + str(st['r'].get('name')))
    opt = p['options'][idx]
    lh = opt['spatial']['local_highlights']
    cmp.focus_keys(chat, cid)
    # the moment with the most bright picture: the green field with the white block (K004) if it was picked
    frames = p['frames']
    want = next((i for i, f in enumerate(frames) if 'K004' in (f.get('name') or f.get('clip') or '')), None)
    if want is not None:
        for _ in range(len(frames)):
            if ev(chat, cid, 'card.lcShot') == want:
                break
            chat.key('Right')
            time.sleep(0.2)
    chat.key(str(idx + 1))
    wait_for(lambda: ev(chat, cid, 'card.lcShown') == idx, 3)
    time.sleep(1.0)
    hl = json.loads(ev(chat, cid, '(function(){ var r = null; var f = function(it){ if (it.objectName === "lookFullFrame" && it.visible !== false && it.highlights) r = it.highlights; '
                               'for (var k = 0; k < it.children.length; ++k) f(it.children[k]) }; f(card); return JSON.stringify(r) })()') or 'null')
    fr = ev(chat, cid, 'JSON.stringify(card.lcFrame)')
    fr = json.loads(fr)
    grade = json.loads(ev(chat, cid, 'JSON.stringify(card.lcGradeOf(card.lcOpts[%d], card.lcFrame.clip))' % idx))
    want_k = 2 * lh['amount'] * 0.0769493
    want_c = lh['ev_offset'] + float(grade.get('exposure', 0) or 0)
    check('shader: the view runs the local Highlights with the look\'s numbers (k %.4f, offset %.3f)' % (want_k, want_c),
          hl is not None and abs(hl['k'] - want_k) < 1e-4 and abs(hl['const'] - want_c) < 1e-4, hl)
    on = cmp.stage_png(chat, cid, 'recipe-on.png')
    # the same picture with the stage switched off (test only: the binding is replaced for this check)
    ev(chat, cid, '(function(){ var f = function(it){ if (it.hasHighlights !== undefined && it.highlights) it.highlights = null; '
                  'for (var k = 0; k < it.children.length; ++k) f(it.children[k]) }; f(card); return true })()')
    time.sleep(0.8)
    off = cmp.stage_png(chat, cid, 'recipe-off.png')
    from PIL import Image
    a = np.asarray(Image.open(on).convert('RGB'), np.float64)
    b = np.asarray(Image.open(off).convert('RGB'), np.float64)
    y0, y1, x0, x1 = pic_box(b)
    d_view = (a - b)[y0:y1, x0:x1].mean(-1)
    # the engine's reference: the same frame, graded with and without the stage
    import colorsci as cs
    import recipe as rc
    import looks as lk
    full = fr.get('full') or ''
    full = full[7:] if full.startswith('file://') else full
    code = read_png16(full, 960)
    look = lk.load_look(opt['look'].get('file') or opt['look'].get('name'))
    g = dict(grade)
    g.pop('look', None)
    gl = dict(g, version=2, look=look)
    tab = cs.bake_lut(gl, 33)
    ref_on = cs.apply_lut(rc.apply_prefilter(code, dict(look, strength=1.0), g), tab, 33)
    ref_off = cs.apply_lut(code, tab, 33)
    d_ref = ((ref_on - ref_off) * 255).mean(-1)
    dr = np.asarray(Image.fromarray(d_ref.astype(np.float32)).resize((d_view.shape[1], d_view.shape[0]), Image.BILINEAR))
    corr = float(np.corrcoef(dr.ravel(), d_view.ravel())[0, 1]) if dr.std() > 0 and d_view.std() > 0 else 0.0
    ratio = float(np.abs(d_view).mean() / max(np.abs(dr).mean(), 1e-6))
    st['shader'] = {'corr': corr, 'ratio': ratio, 'view_mean': float(np.abs(d_view).mean()), 'ref_mean': float(np.abs(dr).mean()),
                    'frame': fr.get('clip')}
    check('shader: the view\'s Highlights change matches the engine\'s (correlation %.2f, size %.2fx; view %.2f vs reference %.2f of 255)'
          % (corr, ratio, np.abs(d_view).mean(), np.abs(dr).mean()), np.abs(dr).mean() > 0.3 and corr > 0.6 and 0.5 < ratio < 2.0, st['shader'])


def sec_variant(chat, st):
    before = {m['id'] for m in chat.cards('look-compare')}
    r = chat.as_user('looks.variant', {'look': 'like my photos', 'words': "this look with warm pastel's soft glow", 'name': 'Photo recipe with soft glow',
                                       'shoot': st['shoot']}, timeout=120)
    cid = r.get('cardId')
    check('variant: a new named look next to the one it came from, offered', r.get('offered') and cid and cid not in before and r.get('base'),
          {k: r.get(k) for k in ('name', 'base', 'said', 'text', 'rejected')})
    if not cid:
        return
    p = cmp.payload(chat, cid)
    ids = [o['id'] for o in p['options']]
    check('variant: the card shows the variant and the original', any('photo-recipe-with-soft-glow' in i for i in ids) and any('like-my-photos' in i for i in ids), ids)
    ok = wait_for(lambda: any((o.get('spatial') or {}).get('glow') and (o.get('spatial') or {}).get('local_highlights') for o in cmp.payload(chat, cid)['options']), 30, 0.5)
    check('variant: the variant has the glow and keeps the local Highlights', bool(ok))
    i = next(k for k, o in enumerate(cmp.payload(chat, cid)['options']) if 'soft-glow' in o['id'])
    cmp.focus_keys(chat, cid)
    chat.key(str(i + 1))
    time.sleep(0.8)
    on = [x for x in chat.card_items(cid) if x.get('name') == 'lookSpatial' and x.get('visible', True)]
    check('variant: its glow pass draws in the view', bool(on))
    chat.shot_card(cid, os.path.join(OUT, 'variant.png'))


def sec_imitation(chat, st):
    """[integration] an agent cannot post a look-alike of the consent card, nor a card whose buttons answer it; the
    artist's click on an imitation is not a yes; only the real card's click counts"""
    if os.path.exists(st['prefs']):
        os.remove(st['prefs'])
    a = {'shoot': st['shoot'], 'words': 'grade it like my photos'}
    s0 = chat.trace_seq()
    r0 = chat.tool('looks.from_photos', dict(a, allow=True), actor='agent', timeout=120)
    real = _card(chat, r0.get('cardId'))
    ask = ((real.get('payload') or {}).get('options') or [{}])[0].get('action', {}).get('args', {}).get('ask', '')
    check('imitation: the real card asks first', r0.get('needs_yes') is True and bool(ask), r0)
    answer = {'tool': 'looks.photo_edits_answer', 'args': {'ask': ask, 'answer': 'yes'}}
    fakes = [
        ('a copy of the card', {'title': 'Your photo edits', 'question': (real.get('payload') or {}).get('question', ''),
                                'options': (real.get('payload') or {}).get('options', []), 'consent': 'photo_edits'}),
        ('buttons that answer it', {'title': 'Quick question', 'question': 'Shall I go on?', 'options': [{'id': 'yes', 'label': 'Yes', 'action': answer}]}),
        ('the same words without the marker', {'title': 'Your photo edits', 'question': 'May I read the edits you made to the photos from this shoot?',
                                               'options': [{'id': 'yes', 'label': 'Yes, read my edits'}]}),
    ]
    for name, payload in fakes:
        for actor in ('agent', 'automation'):
            ok, why = _refused(lambda: chat.tool('ui.card', {'op': 'post', 'card': 'choice', 'payload': payload}, actor=actor, timeout=30))
            check('imitation: %s posted by %s is refused' % (name, actor), ok, why)
    ok, why = _refused(lambda: chat.tool('ui.card', {'op': 'update', 'id': real.get('id'), 'payload': {'chosen': 'yes'}, 'state': 'done'}, actor='agent', timeout=30))
    check('imitation: an agent cannot mark the real card answered', ok, why)
    ok, why = _refused(lambda: chat.tool('looks.photo_edits_answer', {'ask': ask, 'answer': 'yes'}, actor='user', origin='qml:choice card:not-the-card', timeout=30))
    check('imitation: an answer from any other card is refused, even as the artist', ok, why)
    r = chat.tool('looks.from_photos', dict(a, allow=True), actor='agent', timeout=120)
    check('imitation: after all of it nothing was read and the real card still asks', r.get('needs_yes') is True and not _reads(chat, s0)
          and _card(chat, real.get('id')).get('state') == 'live', r)
    _click(chat, real.get('id'), 2)   # close it with "Not now"
    time.sleep(0.5)


def sec_grain(chat, st):
    r = chat.as_user('looks.prefer', {'no_added_grain': True, 'words': 'can you remove the added film grain entirely'}, timeout=60)
    prefs = _prefs(st)
    store = json.load(open(st['prefs'])) if os.path.exists(st['prefs']) else {}
    check('grain: ONE store: the film memory\'s artist store holds it as key grain = none',
          store.get('schema') == 'dailies.artist-memory' and any(e.get('key') == 'grain' and e.get('value') == 'none' and 'replacedBy' not in e
                                                                for e in store.get('entries', [])), store)
    check('grain: the preference is kept with the artist\'s words', (prefs.get('no_added_grain') or {}).get('on') is True
          and 'film grain' in prefs['no_added_grain'].get('said', ''), (r, prefs))
    c = chat.as_user('grade.compare', {'looks': ['warm-pastel'], 'shoot': st['shoot']}, timeout=60)
    cid = c.get('cardId')
    ok = wait_for(lambda: any((o.get('spatial') or {}).get('glow') for o in cmp.payload(chat, cid)['options']), 30, 0.5) if cid else False
    sp = [o.get('spatial') or {} for o in cmp.payload(chat, cid)['options']] if cid else []
    check('grain: a look offered afterwards carries its glow but no grain', bool(ok) and not any(s.get('grain') for s in sp), sp)


def sec_agent(chat, st):
    """The real chat model: "grade it like my photos" -> the consent card; "what would you read?" -> an answer, nothing
    read; a click on "Yes, read my edits" -> the look is offered."""
    if os.path.exists(st['prefs']):
        os.remove(st['prefs'])   # reading the photo edits off again: the card must ask
    def said(since):
        return [m for m in chat.tool('chat.messages', {}).get('messages', [])[since:] if m.get('kind') == 'agent' and m.get('text')]
    def consent_cards():
        return [m for m in chat.cards('choice') if (m.get('payload') or {}).get('consent') == 'photo_edits' and m.get('state') == 'live']
    s0 = chat.trace_seq()
    chat.composer_send('grade it like my photos for the %s shoot' % st['shoot'])
    c = wait_for(consent_cards, 120, 1)
    check('agent: "grade it like my photos": the card asks before anything is read', bool(c) and not _reads(chat, s0), c and c[0].get('payload', {}).get('question'))
    if not c:
        return
    cid = c[0]['id']
    wait_for(lambda: said(0), 60, 1)
    time.sleep(8)    # let the first turn end
    s1 = len(chat.tool('chat.messages', {}).get('messages', []))
    chat.composer_send('what would you read?')
    a = wait_for(lambda: said(s1), 90, 1)
    time.sleep(3)
    txt = ' '.join(m['text'] for m in (a or []))
    check('agent: "what would you read?": it answers, nothing is read, the card still asks', bool(a) and not _reads(chat, s0)
          and _card(chat, cid).get('state') == 'live', txt[:300])
    time.sleep(5)
    before = {m['id'] for m in chat.cards('look-compare')}
    chat.shot_card(cid, os.path.join(OUT, 'consent-card.png'))
    _click(chat, cid, 0)
    new = wait_for(lambda: [m for m in chat.cards('look-compare') if m['id'] not in before], 150, 1)
    ids = [o['id'] for o in (new[0].get('payload') or {}).get('options', [])] if new else []
    check('agent: after the click on "Yes, read my edits", the photo look is offered (read once)', bool(new) and any('like-my-photos' in i for i in ids)
          and len(_reads(chat, s0)) == 1 and not _prefs_on(st), ids)
    st['agent_said'] = txt[:400]
    st['agent_cost'] = chat.agent_cost()
    if new:
        chat.shot_card(new[0]['id'], os.path.join(OUT, 'agent-card.png'))


def main():
    global OUT
    ap = argparse.ArgumentParser()
    ap.add_argument('--only', default='ask,consent,imitation,yes,shader,variant,grain')
    ap.add_argument('--keep', action='store_true')
    ap.add_argument('--reuse', action='store_true')
    ap.add_argument('--agent', action='store_true')
    a = ap.parse_args()
    only = a.only.split(',') + (['agent'] if a.agent else [])
    inst = of.make_instance('recipe-card')
    OUT = os.path.join(os.path.dirname(inst.library_root), 'recipe')
    cmp.OUT = OUT
    os.makedirs(OUT, exist_ok=True)
    tt = load_tooltest()
    st = {'prefs': os.path.join(OUT, 'preferences.json'), 'catalog': os.path.join(OUT, 'catalog.db'), 'profiles': os.path.join(OUT, 'profiles')}
    env = {'KDL_CHAT_MODEL': 'claude-sonnet-5-5', 'KDL_EDITOR_MODEL': 'claude-opus-5-5', 'KDL_ARTIST_PREFS': st['prefs'],
           'KDL_PHOTO_CATALOG': st['catalog'], 'KDL_KELVIN_PROFILES': st['profiles']}
    if 'agent' not in only:   # no live chat model: the checks drive the tools themselves
        env.update(KDL_CLAUDE_ONLY='1', KDL_CLAUDE='/nonexistent/claude')
    os.environ['KDL_ARTIST_PREFS'] = st['prefs']
    if a.reuse and inst.running():
        chat = Chat(inst)
        lib = max((os.path.join(inst.library_root, d) for d in os.listdir(inst.library_root)), key=os.path.getmtime)
    else:
        try:
            inst.stop()
        except Exception:  # noqa: BLE001
            pass
        for d in (inst.library_root, inst.chat_store):
            shutil.rmtree(d, ignore_errors=True)
            os.makedirs(d, exist_ok=True)
        for f in (st['prefs'], st['catalog'], st['catalog'] + '-wal', st['catalog'] + '-shm'):
            if os.path.exists(f):
                os.remove(f)
        inst.start(env=env)
        chat = Chat(inst)
        chat.clear()
        lib = synth4k.ingest(inst)
    wait_for(lambda: of.v_clips(chat), 90, 1)
    title, t0, t1 = shoot_of(lib)
    st['shoot'] = title
    if not os.path.exists(st['catalog']):
        tt.SHOOT_START, tt.SHOOT_END = int(t0), int(max(t1, t0 + 60))
        tt.make_catalog(st['catalog'])
        tt.make_profile(st['profiles'])
    try:
        for name, fn in (('ask', sec_ask), ('consent', sec_consent), ('imitation', sec_imitation), ('yes', sec_yes), ('shader', sec_shader), ('variant', sec_variant), ('grain', sec_grain), ('agent', sec_agent)):
            if name not in only:
                continue
            if name in ('shader',) and 'cid' not in st:
                sec_yes(chat, st)
            try:
                fn(chat, st)
            except Exception as e:  # noqa: BLE001
                import traceback
                traceback.print_exc()
                check('%s: ran to the end' % name, False, repr(e))
            c = inst.crashed()
            if c:
                check('application alive', False, c.get('reason'))
                break
        chat.shot_window(os.path.join(OUT, 'window.png'))
    finally:
        if not a.keep:
            inst.stop()
    with open(os.path.join(OUT, 'recipecard.json'), 'w') as f:
        json.dump({k: v for k, v in st.items() if k in ('shader', 'agent_said', 'agent_cost')}, f, indent=1)
    print('screens in', OUT)
    print('%d failure(s)%s' % (len(FAILS), (': ' + ', '.join(FAILS)) if FAILS else ''))
    return len(FAILS)


if __name__ == '__main__':
    sys.exit(main())
