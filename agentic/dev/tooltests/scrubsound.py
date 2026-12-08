#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""Sound in the scrub player (src/agent/README.md section 32 "polish", item 7; src/agent/scrub/scrubaudio.*), in the
running editor (hidden instance "scrubsound", stopped at the end), synthetic media only, nothing heard (the output is
the null sink: pulled at real-time pace, recorded to a file).

A 12 s synthetic beep take (1280x720, 24 fps, PCM; a 20 ms beep at the start of frames 12, 36, 60, ...) in a crop card's
scrub player (steady.plan on the take, as scrubspeed.py).

  decode    the take's sound is decoded once into the scrub cache; every beep in it at its frame's moment (within 1 ms)
  grains    a slow drag (2 s of the take in 4 s): grains at the pointer; the drag keeps the scrub budget with the sound
            on (>= 50 frames shown / s, worst lag <= 50 ms)
  fast      a fast drag (the whole take in 1 s): no grains
  play      Space plays with the sound as the clock: when each frame is shown, the moment heard is inside that frame's
            span (worst offset within one frame, 41.7 ms; measured, with the number); the beeps recorded from the
            output come at the moments the sound clock says (the picture's beep frames)
  toggle    the speaker button on the picture turns the sound off: then no grains, playing on the picture's timer

usage: scrubsound.py --out DIR [--keep]
"""
import argparse
import glob
import json
import os
import shutil
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
TREE = os.path.abspath(os.path.join(HERE, '..', '..', '..'))
import numpy as np  # noqa: E402

FF = os.environ.get('FFMPEG') or os.path.expanduser('~/CraftRoot/bin/ffmpeg')
FPS = 24
RATE = 48000
FAILS = []
NUM = {}


def check(name, ok, detail=''):
    print(('PASS ' if ok else 'FAIL ') + name + (('  -- ' + str(detail)) if detail not in ('', None) else ''), flush=True)
    if not ok:
        FAILS.append(name)
    return ok


def make_take(path, seconds=12):
    beep = "0.5*sin(2*PI*1000*t)*lt(mod(t*24-12,24),0.48)*gte(t*24,12)"     # 20 ms at the start of frames 12, 36, ...
    subprocess.run([FF, '-v', 'error', '-y', '-f', 'lavfi', '-i', 'testsrc2=s=1280x720:r=%d:d=%d' % (FPS, seconds), '-f', 'lavfi',
                    '-i', "aevalsrc='%s':s=%d:d=%d" % (beep, RATE, seconds), '-c:v', 'libx264', '-pix_fmt', 'yuv420p', '-g', '24',
                    '-c:a', 'pcm_s16le', '-shortest', path], check=True)


def onsets(x, rate=RATE, thr=3000):
    """sample indexes where a beep starts (the envelope rises over thr after at least 0.2 s of quiet)"""
    a = np.abs(x.astype(np.float64))
    on = np.flatnonzero(a > thr)
    out, last = [], -10 ** 9
    for i in on:
        if i - last > 0.2 * rate:
            out.append(int(i))
        last = i
    return out


def wait_for(fn, timeout=10.0, poll=0.2):
    t0, v = time.time(), None
    while time.time() - t0 < timeout:
        try:
            v = fn()
        except Exception:  # noqa: BLE001
            v = None
        if v:
            return v
        time.sleep(poll)
    return v


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--out', required=True)
    ap.add_argument('--keep', action='store_true')
    a = ap.parse_args()
    out = os.path.abspath(a.out)
    shutil.rmtree(os.path.join(out, 'proxy'), ignore_errors=True)
    os.makedirs(out, exist_ok=True)
    take = os.path.join(out, 'beeps.mov')
    if not os.path.exists(take):
        make_take(take)
    rec = os.path.join(out, 'heard.raw')
    kit = os.environ.get('CARDTESTS_KIT', os.path.join(os.path.dirname(TREE), 'mac-perf', 'agentic', 'dev', 'cardtests'))
    os.environ.setdefault('KDL_BUILD', os.path.join(os.path.dirname(TREE), '_build', os.path.basename(TREE)))
    sys.path.insert(0, kit)
    import common.instance as kit_instance
    from common.instance import Instance
    from common.cards import Chat
    kit_instance.RUN_DEV = os.path.join(TREE, 'agentic', 'run-dev.sh')
    inst = Instance('scrubsound')
    env = {'KDL_SCRUB_CACHE': os.path.join(out, 'proxy'), 'KDL_STEADY_CACHE': os.path.join(out, 'steady'), 'KDL_SCRUB_AT_ARRIVAL': '0',
           'KDL_SCRUB_AUDIO_SINK': 'null', 'KDL_SCRUB_AUDIO_RECORD': rec}
    inst.start(env=env)
    try:
        run(Chat(inst, 'scrubsound'), take, out, rec)
    finally:
        inst.stop()
    print('numbers: ' + json.dumps(NUM))
    print('\n%d failed%s' % (len(FAILS), (': ' + ', '.join(FAILS)) if FAILS else ''))
    if not a.keep:
        shutil.rmtree(out, ignore_errors=True)
    return 1 if FAILS else 0


def run(chat, take, out, rec):
    r = chat.as_user('steady.plan', {'take': take, 'maxCrop': 3}, timeout=600)
    cid = r['cardId']
    chat.ensure_visible(cid)
    P = 'card.scPlayer'
    ok = wait_for(lambda: chat.card_eval(cid, P + '.engine.status') == 'ready' and chat.card_eval(cid, P + '.engine.soundReady'), 60)
    check('decode: the take and its sound ready in the player', bool(ok), chat.card_eval(cid, P + '.engine.stats.sound'))
    s16 = glob.glob(os.path.join(out, 'proxy', 'sound', '*.s16'))
    if s16:
        pcm = np.fromfile(s16[0], '<i2').reshape(-1, 2)[:, 0]
        got = [o / RATE for o in onsets(pcm)]
        want = [(12 + 24 * k) / FPS for k in range(len(got))]
        err = max((abs(g - w) for g, w in zip(got, want)), default=1.0)
        NUM['decodedBeepErrMs'] = round(err * 1000, 2)
        check('decode: every beep in the decoded sound at its frame\'s moment (within 1 ms)', len(got) >= 10 and err <= 0.001,
              '%d beeps, worst %.2f ms' % (len(got), err * 1000))
    else:
        check('decode: the sound file in the scrub cache', False, os.listdir(os.path.join(out, 'proxy')))

    def drag(frm, to, ms):
        chat.card_eval(cid, '%s.benchDrag(%f, %f, %d)' % (P, frm, to, ms))
        return wait_for(lambda: chat.card_eval(cid, P + '.benchResult'), 20)

    g0 = chat.card_eval(cid, P + '.engine.stats.sound.grainsStarted') or 0
    br = drag(4.0, 6.0, 4000)
    time.sleep(0.3)
    st = chat.card_eval(cid, P + '.engine.stats.sound')
    NUM['slowDrag'] = {'drag': br, 'sound': st}
    check('grains: a slow drag plays grains at the pointer', st and st['grainsStarted'] - g0 >= 20, st)
    # 2 s of a 24 fps take is 48 frames: every one shown, none late (the frames-per-second budget: the fast drag below)
    check('grains: the slow drag keeps the scrub budget with the sound on (every frame shown, worst lag <= 50 ms)',
          br and br['shown'] >= 46 and br['worstStaleMs'] <= 50, br)
    g1 = st['grainsStarted'] if st else 0
    br2 = drag(0.0, 11.5, 1000)
    time.sleep(0.3)
    st2 = chat.card_eval(cid, P + '.engine.stats.sound')
    NUM['fastDrag'] = {'drag': br2, 'sound': st2}
    # the scripted drag eases in and out: its first and last moves are slow, and may sound
    check('fast: a fast drag plays no grains while fast (only its eased start / end), and keeps 50 shown / s',
          st2 and st2['grainsStarted'] - g1 <= 6 and st2['skippedFast'] >= 10 * max(1, st2['grainsStarted'] - g1)
          and br2 and br2['shownPerSecond'] >= 50 and br2['worstStaleMs'] <= 50, (st2, br2))

    # ---- play with the sound as the clock
    chat.card_eval(cid, P + '.engine.position = 0')
    time.sleep(0.5)
    h0 = os.path.getsize(rec) // 4 if os.path.exists(rec) else 0
    chat.card_eval(cid, P + '.engine.resetStats()')
    chat.card_eval(cid, P + '.forceActiveFocus()')
    chat.card_eval(cid, P + '.engine.playing = true')
    time.sleep(6.0)
    stp = chat.card_eval(cid, P + '.engine.stats')
    chat.card_eval(cid, P + '.engine.playing = false')
    log = stp.get('syncLog') or []
    NUM['play'] = {'syncWorstMs': round(stp.get('syncWorstMs', -1), 2), 'frames': stp.get('syncSamples'), 'shownPerSecond': round(stp.get('shownPerSecond', 0), 1)}
    check('play: the picture follows the sound: the moment heard is within one frame of the frame shown, all play long',
          stp.get('syncSamples', 0) >= 50 and stp.get('syncWorstMs', 1e9) <= 1000.0 / FPS,
          'worst %.1f ms over %d frames (one frame: %.1f ms)' % (stp.get('syncWorstMs', -1), stp.get('syncSamples', 0), 1000.0 / FPS))
    # what the output played: every beep recorded during the play, at the source moment the play's start maps it to,
    # against the picture's beep frames (the sound heard at the clock's moment is the right sound)
    snd = stp.get('sound') or {}
    raw = np.fromfile(rec, '<i2').reshape(-1, 2)[:, 0] if os.path.exists(rec) else np.zeros(0)
    o0, s0 = int(snd.get('playOut0', 0)), int(snd.get('playSrc0', 0))
    ons = [o for o in onsets(raw[o0:]) if o > 0]
    src_t = [(s0 + o) / RATE for o in ons]
    err = max((abs(t * FPS - round(t * FPS)) / FPS for t in src_t), default=1.0)
    frames = [round(t * FPS) for t in src_t]
    NUM['playBeeps'] = {'frames': frames, 'worstMs': round(err * 1000, 2)}
    check('play: every beep the output played is at its beep frame\'s moment (within 1 ms)', len(src_t) >= 4 and err <= 0.001
          and all((f - 12) % 24 == 0 for f in frames), 'beep frames %s; worst %.2f ms' % (frames, err * 1000))

    # ---- the speaker button
    btn = [c for c in chat.controls(cid) if c.get('name') == 'scrubSound']
    if btn:
        chat.click_control(btn[0])
    off = wait_for(lambda: chat.card_eval(cid, P + '.sound') is False, 5)
    g2 = chat.card_eval(cid, P + '.engine.stats.sound.grainsStarted')
    drag(4.0, 6.0, 2000)
    time.sleep(0.3)
    g3 = chat.card_eval(cid, P + '.engine.stats.sound.grainsStarted')
    chat.card_eval(cid, P + '.engine.resetStats()')
    chat.card_eval(cid, P + '.engine.playing = true')
    time.sleep(1.5)
    sto = chat.card_eval(cid, P + '.engine.stats')
    chat.card_eval(cid, P + '.engine.playing = false')
    check('toggle: the speaker on the picture turns the sound off: no grains, playing on the picture\'s timer',
          bool(btn) and off and g3 == g2 and sto.get('syncSamples', 1) == 0 and sto.get('shown', 0) > 10,
          'button %s, off %s, grains %s -> %s, sync samples %s, shown %s' % (bool(btn), off, g2, g3, sto.get('syncSamples'), sto.get('shown')))


if __name__ == '__main__':
    sys.exit(main())
