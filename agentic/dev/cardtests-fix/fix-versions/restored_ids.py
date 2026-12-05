#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""J-3: a card restored after a restart acts on its own clips, although timeline clip ids are per session.

Synthetic media ingested in this session (its clip ids differ from those of the reopened file), an audio card, save,
quit, start again; then:
  - the restored card's clip ids are rewritten to this session's ids of the same clips (CardFrame's targetKeys);
  - a real drag on the gain of the third row changes the gain of the clip that row names, and of no other clip;
  - the same for a trim card (its cut's two clips) and a colour card (its clip): after the restart their clip ids are
    this session's ids of the same clips (same media, track and place), and a real press (+5) / drag (a colour slider)
    changes those clips and no other (repair2b).
(The list view keeps released row delegates in its pool, so rows are matched by the card's payload, not by the walk.)
No agent cost.

  python restored_ids.py        (exit code: number of failures)
"""
import os
import shutil
import sys
import time

import versions as V
from versions import Chat, check, library, make_instance, wait_for


def audio_gains(chat):
    return {(x['name'], x['track']): x.get('effects') for x in chat.tool('sequence.get', {'effects': True})['clips'] if x['track'].startswith('A')}


def chats_cards(chat, kind):
    return [m['id'] for m in chat.cards(kind)]


def main():
    inst = make_instance('fix-versions')
    shots = os.path.join(inst.home, 'shots')
    os.makedirs(shots, exist_ok=True)
    try:
        inst.stop()
    except Exception:  # noqa: BLE001
        pass
    for d in (inst.library_root, inst.chat_store):
        shutil.rmtree(d, ignore_errors=True)
        os.makedirs(d, exist_ok=True)
    inst.start()
    try:
        chat = Chat(inst)
        chat.clear()
        library.synthetic(inst)
        aid = chat.open_panel('audio')
        chat.wait_complete(aid, timeout=30)
        v1 = sorted([c for c in chat.tool('sequence.get', {'effects': False})['clips'] if c['track'] == 'V1'], key=lambda c: c['position'])
        tid = chat.open_panel('trim', clipId=v1[1]['id'])
        chat.wait_complete(tid, timeout=40)
        cid = chat.open_panel('color', clipId=v1[2]['id'])
        chat.wait_complete(cid, timeout=40)
        time.sleep(1.5)
        place = {x['id']: (x['name'], x['track'], x['position']) for x in chat.tool('sequence.get', {'effects': False})['clips']}
        trim_ids = [int(x) for x in chat.card_eval(tid, 'JSON.stringify(card.targetClipIds)').strip('[]').split(',') if x]
        color_ids = [int(x) for x in chat.card_eval(cid, 'JSON.stringify(card.targetClipIds)').strip('[]').split(',') if x]
        trim_want = sorted(place[i] for i in trim_ids)
        color_want = sorted(place[i] for i in color_ids)
        print('trim targets', trim_want, 'colour targets', color_want)
        chat.tool('project.save', {})
        time.sleep(1.5)
        before = {x['id']: (x['name'], x['track']) for x in chat.tool('sequence.get', {'effects': False})['clips']}
        inst.stop()
        time.sleep(1.0)
        inst.start()
        chat = Chat(inst)
        wait_for(lambda: chat.tool('sequence.get', {'effects': False})['clips'], 60, 0.5)
        after = {x['id']: (x['name'], x['track']) for x in chat.tool('sequence.get', {'effects': False})['clips']}
        print('clip ids before', sorted(before), 'after', sorted(after))
        aid = chat.cards('audio')[-1]['id']

        def remapped():
            clips = chat.message(aid)['payload'].get('clips') or []
            return clips if clips and all(after.get(int(c.get('clipId', c.get('id')))) == (c['name'], c['track']) for c in clips) else None
        clips = wait_for(remapped, 30, 0.5)
        check('J-3: the restored card names this session\'s ids of its own clips', bool(clips),
              [(c.get('clipId'), c.get('name')) for c in (chat.message(aid)['payload'].get('clips') or [])])
        if not clips:
            return
        want = clips[min(2, len(clips) - 1)]
        chat.ensure_visible(aid)
        time.sleep(0.5)
        items = chat.card_items(aid)
        rows = [r for r in chat.controls(aid, type='AudioRow', items=items) if str(r.get('clipId')) == str(want['clipId'])]
        check('J-3: the row of %s is shown' % want['name'], bool(rows))
        if not rows:
            return
        g0 = audio_gains(chat)
        chat.drag_control(Chat.inside(items, rows[-1], type='Slider')[0], dx=-60)
        time.sleep(1.5)
        g1 = audio_gains(chat)
        changed = [k for k in g0 if g0[k] != g1.get(k)]
        check('J-3: a drag on the restored row changes that clip only', changed == [(want['name'], want['track'])], changed)
        chat.park_pointer()
        chat.shot_card(aid, os.path.join(shots, 'restored-audio.png'))
        place2 = {x['id']: (x['name'], x['track'], x['position']) for x in chat.tool('sequence.get', {'effects': False})['clips']}
        clips_now = lambda: {(x['name'], x['track'], x['position']): x for x in chat.tool('sequence.get', {'effects': False})['clips']}  # noqa: E731

        def ids_of(card_id):
            v = chat.card_eval(card_id, 'JSON.stringify(card.targetClipIds)')
            return [int(x) for x in (v or '[]').strip('[]').split(',') if x]
        # trim card
        tids = chats_cards(chat, 'trim')
        check('J-3 trim: the trim card is restored', bool(tids))
        if tids:
            t = tids[-1]
            ok = wait_for(lambda: sorted(place2.get(i, ('?',)) for i in ids_of(t)) == trim_want, 30, 0.5)
            check('J-3 trim: the restored card names this session\'s ids of its own cut', bool(ok), (ids_of(t), [place2.get(i) for i in ids_of(t)], trim_want))
            chat.ensure_visible(t)
            seg = chat.controls(t, type='Segmented')
            if seg:   # Ripple in (the synthetic clips have no media beyond their ends, so a roll has no room)
                chat.click(seg[0]['x'] + seg[0]['w'] * 5 / 6, seg[0].cy)
                time.sleep(0.4)
            plus = chat.controls(t, type='Button', text='+5')
            check('J-3 trim: the card offers +5', bool(plus))
            if plus:
                by_id = lambda: {x['id']: x for x in chat.tool('sequence.get', {'effects': False})['clips']}  # noqa: E731
                c0 = by_id()
                chat.click_control(plus[0])
                time.sleep(2.0)
                c1 = by_id()
                # the clips whose source in / out changed (a ripple moves the later clips, which is expected); a clip's
                # audio partner (same media and place on an A track) goes with it
                trimmed = sorted(place2[i] for i in c0 if i in c1 and (c0[i]['in'], c0[i]['out']) != (c1[i]['in'], c1[i]['out']))
                own = {(n, p) for n, _, p in trim_want}
                moved = [k for k in trimmed if k[1].startswith('V')]
                check('J-3 trim: +5 on the restored card changes its own cut only', bool(moved) and set(moved) <= set(trim_want)
                      and all((n, p) in own for n, _, p in trimmed),
                      (trimmed, trim_want, chat.card_eval(t, 'card.errorText')))
                chat.tool('ui.trigger', {'name': 'edit_undo'})
                time.sleep(1.0)
        # colour card
        cids = chats_cards(chat, 'color')
        check('J-3 colour: the colour card is restored', bool(cids))
        if cids:
            c = cids[-1]
            ok = wait_for(lambda: sorted(place2.get(i, ('?',)) for i in ids_of(c)) == color_want, 30, 0.5)
            check('J-3 colour: the restored card names this session\'s id of its own clip', bool(ok), (ids_of(c), [place2.get(i) for i in ids_of(c)], color_want))
            vids = [i for i, pl in place2.items() if pl[1].startswith('V')]
            g0 = {i: chat.tool('grade.get', {'clipId': i})['grades'][0].get('grade') for i in vids}
            chat.ensure_visible(c)
            sl = [x for x in chat.controls(c, type='Slider') if x.get('visible', True)]
            if sl:
                s0 = chat.ensure_visible(c, item=sl[0], margin=40)
                chat.drag(s0['x'] + s0['w'] * 0.5, s0['y'] + s0['h'] / 2, s0['x'] + s0['w'] * 0.5 + 40, s0['y'] + s0['h'] / 2, steps=8)
                time.sleep(2.0)
            g1 = {i: chat.tool('grade.get', {'clipId': i})['grades'][0].get('grade') for i in vids}
            changed = sorted(place2[i] for i in vids if g0[i] != g1[i])
            check('J-3 colour: a drag on the restored card grades its own clip only', bool(sl) and changed == color_want, (changed, color_want))
            chat.park_pointer()
            chat.shot_card(c, os.path.join(shots, 'restored-color.png'))
    finally:
        inst.stop()
    print('%d failure(s)%s' % (len(V.FAILS), (': ' + ', '.join(V.FAILS)) if V.FAILS else ''))
    return len(V.FAILS)


if __name__ == '__main__':
    sys.exit(main())
