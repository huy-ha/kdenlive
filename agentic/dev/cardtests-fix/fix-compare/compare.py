# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""Checks for the look compare view (README 16), with real clicks and keys on SYNTHETIC media only (the grade-options
five synthetic 3840 x 2160 10-bit HEVC clips of synth4k.py, as the camera records, ingested through the real
pipeline; --footage hd uses the grade-options checks' eight HD test patterns).

    /path/to/_venv/bin/python compare.py [--only a,b,...] [--keep] [--reuse] [--agent]

Instance: fix-compare (hidden). --agent also sends "show me a few looks for the <shoot> shoot" to the chat agent
(claude-sonnet-5-5, a few cents) and checks that a look-compare card arrives.

  open     grade.compare picks the frames and posts a look-compare card at once; every look at the same moments; the
           first picture within 1 s of the card opening; the full-quality frames replace the small ones in place
  cut      grade.frames for a cut works out the cut's shots itself
  lines    every look gets how it feels and what is technically different, stored with the options; one recommended
           (not the base); the card's height does not change when they arrive
  keys     1-9 show a look in under 50 ms (and the picture changes), Right / Left change the moment, the Before button
           held shows the technical base and lets go back, G side by side (the card keeps its height), Z 100 %
           (the picture is larger than the stage and a drag pans every look together)
  spatial  a look with glow and grain draws them (lookfx pass on), the base does not
  use      Return uses the shown look on every shot of the cut in ONE undo step; the row says In use; Edit > Undo takes
           it away and the card stops saying In use
  slash    /compare in the composer opens the card on the open cut (the instant layer, no model)
  scrub    [scrub] the moment's take scrubs under the picture (README "Scrubbing"): its scrub proxy made in the background,
           a real drag on the strip shows the take through the same look (the LUT), every look of the side by side view
           scrubs with it, comma / period step a frame, M goes back to the picked moment (the full-quality frame)
  agent    (--agent) the chat agent answers "show me a few looks for the <shoot> shoot" with the card
"""
import argparse
import json
import os
import shutil
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..', 'fix-options'))
import optionsfix as of  # noqa: E402  (kit paths, instance, helpers)
from common.cards import Chat  # noqa: E402
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import chatwin  # noqa: E402,F401  (card queries bring the card into view first)
import synth  # noqa: E402
sys.path.insert(0, HERE)
import synth4k  # noqa: E402

check, wait_for, FAILS = of.check, of.wait_for, of.FAILS
OUT = ''


def payload(chat, cid):
    return chat.message(cid)['payload']


def ev(chat, cid, js):
    return chat.card_eval(cid, js)


def post(chat, **args):
    t = time.time()
    r = chat.as_user('grade.compare', args, timeout=60)
    return r['cardId'], time.time() - t


def visible(chat, cid, item, margin=8):
    try:
        return chat.ensure_visible(cid, item=item, margin=margin) or item
    except RuntimeError:
        return item


def clear_of_band(chat, cid, name):
    """[lookfix] the control `name`, scrolled into the list AND clear of the "Latest" band at the list's foot (ChatView:
    the band swallows clicks by design; the kit's viewport still counts the rows under it as visible)"""
    for margin in (8, 56, 96):
        btn = [i for i in chat.card_items(cid) if i.get('name') == name][0]
        btn = visible(chat, cid, btn, margin)
        time.sleep(0.25)
        btn = [i for i in chat.card_items(cid) if i.get('name') == name][0]
        band = [e for e in chat.find(text='Latest') if e['h'] > 0]
        if not band or btn['y'] + btn['h'] < band[0]['y'] - 16:
            return btn
    return btn


def focus_keys(chat, cid):
    pic = [i for i in chat.card_items(cid) if i.get('name') == 'lookCompareStage'][0]
    visible(chat, cid, pic)
    pic = [i for i in chat.card_items(cid) if i.get('name') == 'lookCompareStage'][0]
    chat.click(pic['x'] + pic['w'] / 2, pic['y'] + pic['h'] / 2)
    time.sleep(0.2)
    return pic


def stage_png(chat, cid, name):
    pic = [i for i in chat.card_items(cid) if i.get('name') == 'lookCompareStage'][0]
    p = os.path.join(OUT, name)
    chat.shot_card(cid, p, item=pic, pad=-2)
    return p


def mean_diff(a, b):
    from PIL import Image
    import numpy as np
    x = np.asarray(Image.open(a).convert('RGB').resize((160, 90)), np.float32)
    y = np.asarray(Image.open(b).convert('RGB').resize((160, 90)), np.float32)
    return float(abs(x - y).mean())


def sec_open(chat, st):
    chat.clear()
    t_open = time.time()
    cid, dt = post(chat)
    st['cid'] = cid
    m = chat.message(cid)
    p = m['payload']
    check('open: grade.compare posts a look-compare card (%.2f s)' % dt, m.get('card') == 'look-compare' and dt < 5, (m.get('card'), dt))
    fr = p.get('frames') or []
    check('open: 5 informative moments, each with its reason', len(fr) == 5 and all(f.get('why') and f.get('small') for f in fr), len(fr))
    opts = p.get('options') or []
    check('open: the base first, then the looks', len(opts) >= 3 and opts[0]['kind'] == 'technical', [o['id'] for o in opts])
    chat.ensure_visible(cid)
    ok = wait_for(lambda: ev(chat, cid, 'card.lcFirstPictureMs') >= 0, 10)
    first = ev(chat, cid, 'card.lcFirstPictureMs')
    check('open: the first picture within 1 s of the card opening (%s ms)' % first, ok and 0 <= first < 1000, first)
    ok = wait_for(lambda: all(f.get('full') for f in payload(chat, cid)['frames']), 20)
    check('open: every moment decoded at full quality (%s s in the worker)' % payload(chat, cid).get('fullSeconds'), ok)
    h0 = chat.card_rect(cid)['h']
    ok = wait_for(lambda: ev(chat, cid, 'card.lcFullMs') >= 0, 15)
    check('open: the full-quality frame replaces the small one (%s ms after opening)' % ev(chat, cid, 'card.lcFullMs'), ok)
    time.sleep(max(0, 4.2 - (time.time() - t_open)))
    gap = ev(chat, cid, 'card.lcMaxGapMs')
    check('open: the interface never stalls while the frames decode (longest gap %s ms)' % gap, gap is not None and gap < 100, gap)
    check('open: nothing moved when it did (card height %s -> %s)' % (h0, chat.card_rect(cid)['h']), abs(chat.card_rect(cid)['h'] - h0) < 1)
    stage_png(chat, cid, 'open.png')
    chat.shot_card(cid, os.path.join(OUT, 'card.png'))


def sec_cut(chat, st):
    seq = chat.tool('sequence.get', {'effects': False})
    r = chat.as_user('grade.frames', {'sequence': seq['uuid']}, timeout=30)
    stems = {os.path.splitext(os.path.basename(c.get('file') or c.get('name') or ''))[0] for c in seq.get('clips', [])}
    got = {f['clip'] for f in r.get('frames', [])}
    check('cut: grade.frames for a cut works out its shots itself', len(r.get('frames', [])) == 5 and got <= stems, (got, stems))


def sec_lines(chat, st):
    cid = st['cid']
    ok = wait_for(lambda: not payload(chat, cid).get('linesPending'), 15)
    p = payload(chat, cid)
    opts = p['options']
    check('lines: every look has how it feels and what is technically different, stored with the options',
          ok and all(o.get('feel') and o.get('technical') for o in opts), [(o['id'], o.get('feel'), o.get('technical')) for o in opts])
    rec = p.get('recommended')
    check('lines: one look is recommended, never the base', rec and rec != 'neutral' and any(o['id'] == rec for o in opts), rec)
    feels = [o['feel'] for o in opts]
    check('lines: the feel lines differ from each other', len(set(feels)) == len(feels), feels)
    txt = ' '.join(chat.texts(chat.card_items(cid)))
    check('lines: the card shows them and marks the recommended look', '★ Recommended' in txt and opts[1]['technical'][:20] in txt, txt[:300])
    for o in opts:
        print('     %-22s | %s | %s' % (o['name'], o['feel'], o['technical']))


def sec_keys(chat, st):
    cid = st['cid']
    focus_keys(chat, cid)
    h0 = chat.card_rect(cid)['h']
    chat.key('1')
    wait_for(lambda: ev(chat, cid, 'card.lcShown') == 0, 3)
    time.sleep(0.6)
    a = stage_png(chat, cid, 'look1.png')
    times = []
    for k, want in (('2', 1), ('3', 2), ('2', 1), ('1', 0), ('3', 2)):
        chat.key(k)
        ok = wait_for(lambda: ev(chat, cid, 'card.lcShown') == want and ev(chat, cid, 'card._lcSwitchT0') == 0, 3, 0.05)
        times.append(ev(chat, cid, 'card.lcLastSwitchMs'))
    check('keys: 1-9 flip the look in place, each switch on screen in under 50 ms (%s ms)' % times,
          all(t is not None and 0 <= t < 50 for t in times), times)
    chat.key('2')
    time.sleep(0.6)
    b = stage_png(chat, cid, 'look2.png')
    d = mean_diff(a, b)
    check('keys: the picture changes between look 1 and 2 (mean difference %.1f)' % d, d > 1.0)
    s0 = ev(chat, cid, 'card.lcShot')
    chat.key('Right')
    check('keys: Right shows the next moment', wait_for(lambda: ev(chat, cid, 'card.lcShot') == (s0 + 1) % 5, 3))
    chat.key('Left')
    check('keys: Left goes back', wait_for(lambda: ev(chat, cid, 'card.lcShot') == s0, 3))
    # hold for the base: the Before button pressed and held (the B key does the same)
    btn = clear_of_band(chat, cid, 'lookBefore')
    y0 = chat.card_rect(cid)['y']
    chat.click(btn['x'] + btn['w'] / 2, btn['y'] + btn['h'] / 2, kind='press')
    held = wait_for(lambda: ev(chat, cid, 'card.lcBefore') is True, 2)
    check('keys: the card did not move under the pointer while Before was pressed', abs(chat.card_rect(cid)['y'] - y0) < 1,
          (y0, chat.card_rect(cid)['y']))
    # the base is on screen once the picture differs from the look (painted a frame or two after the press)
    c = None
    t_end = time.time() + 3
    while time.time() < t_end:
        time.sleep(0.25)
        c = stage_png(chat, cid, 'before-held.png')
        if mean_diff(b, c) > 0.5:
            break
    chat.click(btn['x'] + btn['w'] / 2, btn['y'] + btn['h'] / 2, kind='release')
    back = wait_for(lambda: ev(chat, cid, 'card.lcBefore') is False, 2)
    check('keys: holding Before shows the technical base, letting go goes back', held and back and mean_diff(b, c) > 0.5, mean_diff(b, c))
    focus_keys(chat, cid)
    chat.key('G')
    ok = wait_for(lambda: ev(chat, cid, 'card.lcGrid') is True, 2)
    time.sleep(0.6)
    stage_png(chat, cid, 'side-by-side.png')
    check('keys: G shows every look side by side, the card keeps its height', ok and abs(chat.card_rect(cid)['h'] - h0) < 1,
          (ok, h0, chat.card_rect(cid)['h']))
    chat.key('G')
    chat.key('Z')
    ok = wait_for(lambda: ev(chat, cid, 'card.lcZoom') is True, 2)
    over = ev(chat, cid, 'card.lcZoom')
    time.sleep(0.6)
    stage_png(chat, cid, 'zoom100.png')
    pic = [i for i in chat.card_items(cid) if i.get('name') == 'lookCompareStage'][0]
    x0 = ev(chat, cid, 'card.lcPanX')
    chat.drag(pic['x'] + pic['w'] / 2, pic['y'] + pic['h'] / 2, pic['x'] + pic['w'] / 2 - 80, pic['y'] + pic['h'] / 2)
    x1 = ev(chat, cid, 'card.lcPanX')
    check('keys: Z shows 100 %%; a drag pans (%.2f -> %.2f), one position for every look' % (x0 or 0, x1 or 0), ok and x1 is not None and x1 > x0, over)
    chat.key('3')
    check('keys: another look at 100 % keeps the same place', ev(chat, cid, 'card.lcPanX') == x1)
    chat.key('Escape')
    wait_for(lambda: ev(chat, cid, 'card.lcZoom') is False, 2)


def sec_spatial(chat, st):
    cid = st['cid']
    p = payload(chat, cid)
    with_sp = [i for i, o in enumerate(p['options']) if (o.get('spatial') or {}).get('glow', {}).get('amount', 0) > 0]
    check('spatial: the looks carry their glow and grain', bool(with_sp), [o.get('spatial') for o in p['options']])
    if not with_sp:
        return
    focus_keys(chat, cid)
    chat.key(str(with_sp[0] + 1))
    time.sleep(0.4)
    on = [i for i in chat.card_items(cid) if i.get('name') == 'lookSpatial' and i.get('visible', True)]
    check('spatial: the glow and grain pass draws the look', bool(on))
    chat.key('1')
    time.sleep(0.4)
    on = [i for i in chat.card_items(cid) if i.get('name') == 'lookSpatial' and i.get('visible', True)]
    check('spatial: the base has none', not on)


def sec_use(chat, st):
    cid = st['cid']
    p = payload(chat, cid)
    ids = [c['id'] for c in of.v_clips(chat)]
    k = 2 if len(p['options']) > 2 else 1
    o = p['options'][k]
    focus_keys(chat, cid)
    chat.key(str(k + 1))
    u0 = of.undo_index(chat)
    chat.key('Return')
    ok = wait_for(lambda: (payload(chat, cid).get('applied') or {}).get('option') == o['id'], 20)
    g = of.grades(chat, ids)
    check('use: Return uses the shown look on every shot of the cut', ok and all(of.look_of(x) == o['look']['name'] for x in g.values()),
          [of.look_of(x) for x in g.values()])
    check('use: one undo step', of.undo_index(chat) == u0 + 1, of.undo_index(chat) - u0)
    txt = chat.texts(chat.card_items(cid))
    check('use: the row says In use', 'In use' in txt)
    chat.undo()
    ok = wait_for(lambda: ev(chat, cid, 'card.lcAppliedId') == '', 10)
    check('use: after Edit > Undo the card no longer says In use', ok, ev(chat, cid, '[card.lcAppliedId, card.lcAppliedStale]'))


def sec_slash(chat, st):
    before = {m['id'] for m in chat.cards('look-compare')}
    chat.composer_send('/compare')
    new = wait_for(lambda: [m for m in chat.cards('look-compare') if m['id'] not in before], 20)
    check('slash: /compare opens the card on the open cut', bool(new))


def sec_scrub(chat, st):
    cid = st['cid']
    ok = wait_for(lambda: ev(chat, cid, 'card.lcScrub.status') == 'ready', 240, 0.5)
    check('scrub: the take of the moment is ready to scrub (its proxy made in the background)', ok, ev(chat, cid, 'card.lcScrub.status'))
    strip = [i for i in chat.card_items(cid) if i.get('name') == 'lookScrubStrip']
    strip = [visible(chat, cid, strip[0], 56)] if strip else strip
    strip = [i for i in chat.card_items(cid) if i.get('name') == 'lookScrubStrip']
    if not strip:
        check('scrub: the strip is shown', False)
        return
    s0 = stage_png(chat, cid, 'scrub-before.png')
    sx, sy = strip[0]['x'], strip[0]['y'] + strip[0]['h'] / 2
    chat.drag(sx + strip[0]['w'] * 0.05, sy, sx + strip[0]['w'] * 0.6, sy, steps=16, step_ms=16)
    ok = wait_for(lambda: ev(chat, cid, 'card.lcScrubbing'), 5)
    t = ev(chat, cid, 'card.lcScrubT')
    dur = ev(chat, cid, 'card.lcScrub.duration')
    check('scrub: a drag on the strip moves through the take', ok and abs(t - 0.6 * dur) < 0.1 * dur + 0.2, '%.2f s of %.2f' % (t or -1, dur or -1))
    time.sleep(0.5)
    s1 = stage_png(chat, cid, 'scrub-after.png')
    shown = [i for i in chat.card_items(cid) if i.get('name') == 'lookScrubFrame']
    eng = ev(chat, cid, '({shown: card.lcScrub.shownFrame, pos: card.lcScrub.position, lut: card.lcLut(card.lcShown, card.lcFrame.clip) !== null})')
    # (the first moment's synthetic take is a still pattern: the picture itself may not change; the engine shows the frame)
    check('scrub: the picture is the scrubbed take, through the look', shown and eng['shown'] == eng['pos'] and eng['lut'],
          '%s; mean difference to the moment %.1f' % (eng, mean_diff(s0, s1)))
    focus_keys(chat, cid)
    f0 = ev(chat, cid, 'card.lcScrub.position')
    chat.key('.')
    f1 = ev(chat, cid, 'card.lcScrub.position')
    chat.key(',')
    f2 = ev(chat, cid, 'card.lcScrub.position')
    check('scrub: period / comma step a frame', f1 == f0 + 1 and f2 == f0, '%s -> %s -> %s' % (f0, f1, f2))
    chat.key('G')
    grid = [i for i in chat.card_items(cid) if i.get('name') == 'lookScrubFrame']
    check('scrub: side by side, every look scrubs together', len(grid) >= len(payload(chat, cid)['options']), '%d scrubbed pictures' % len(grid))
    chat.key('G')
    chat.key('M')
    check('scrub: M goes back to the picked moment', not ev(chat, cid, 'card.lcScrubbing'))


def sec_agent(chat, st, inst):
    lib = chat.tool('library.get', {})
    shoots = ((lib.get('groups') or {}).get('shoots') or [{}])
    name = shoots[0].get('title') or 'first'
    before = {m['id'] for m in chat.cards('look-compare')}
    chat.composer_send('show me a few looks for the %s shoot' % name)
    new = wait_for(lambda: [m for m in chat.cards('look-compare') if m['id'] not in before], 90, 1)
    check('agent: "show me a few looks for the %s shoot" brings the card' % name, bool(new))


def main():
    global OUT
    ap = argparse.ArgumentParser()
    ap.add_argument('--only', default='open,cut,lines,keys,spatial,use,slash,scrub')
    ap.add_argument('--keep', action='store_true')
    ap.add_argument('--reuse', action='store_true')
    ap.add_argument('--agent', action='store_true')
    ap.add_argument('--footage', default='4k', help='4k: five synthetic 3840x2160 10-bit HEVC clips (default); hd: the options checks\' eight HD clips')
    a = ap.parse_args()
    only = a.only.split(',') + (['agent'] if a.agent else [])
    inst = of.make_instance('fix-compare')
    OUT = os.path.join(os.path.dirname(inst.library_root), 'compare')
    os.makedirs(OUT, exist_ok=True)
    env = {'KDL_CHAT_MODEL': 'claude-sonnet-5-5', 'KDL_EDITOR_MODEL': 'claude-opus-5-5'}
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
        lib = (synth4k if a.footage == '4k' else synth).ingest(inst)
        print('library', os.path.basename(lib), flush=True)
    wait_for(lambda: of.v_clips(chat), 90, 1)
    st = {}
    try:
        for name, fn in (('open', sec_open), ('cut', sec_cut), ('lines', sec_lines), ('keys', sec_keys), ('spatial', sec_spatial), ('use', sec_use),
                         ('slash', sec_slash), ('scrub', sec_scrub), ('agent', None)):
            if name not in only:
                continue
            if name != 'open' and name not in ('slash', 'agent') and ('cid' not in st or name == 'scrub'):
                sec_open(chat, st)
            try:
                if name == 'agent':
                    sec_agent(chat, st, inst)
                else:
                    fn(chat, st)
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
