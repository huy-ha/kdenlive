#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""J-3: a card restored after a restart acts on its own clips, although timeline clip ids are per session.

Synthetic media ingested in this session (its clip ids differ from those of the reopened file), an audio card, save,
quit, start again; then:
  - the restored card's clip ids are rewritten to this session's ids of the same clips (CardFrame's targetKeys);
  - a real drag on the gain of the third row changes the gain of the clip that row names, and of no other clip.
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
    finally:
        inst.stop()
    print('%d failure(s)%s' % (len(V.FAILS), (': ' + ', '.join(V.FAILS)) if V.FAILS else ''))
    return len(V.FAILS)


if __name__ == '__main__':
    sys.exit(main())
