# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""(fix-trim2: copied from the card testers' gap4 slice; runs THIS tree's build, instance fix-trim2.)
Shared set-up of the gap4 tests (transitions at a cut). On a fresh clone of the integration library, first string-out
of the 16:9 document, it builds (all SET-UP calls, as automation, through the timeline controller the classic GUI uses):

  * MIX   : a same-track dissolve (Kdenlive "Add mix", luma, 24 frames, video AND its audio partner) at cut 143|144 (V1)
  * XFADE : an audio-only crossfade (24 frames) at A1 135|136, under the plain video cut 147|148 (audio of 148 ungrouped
            first, which is how an editor gets an audio-only crossfade in Kdenlive)
  * V2    : two clips on V2 butted together (cut on V2) above clip 149 on V1
  * FX    : a Gaussian blur and a 1.5x transform (qtblend) on clip 150, in addition to its grade

The integration library the first version cloned is gone, so the library is now SYNTHETIC (synth.py: eight 16:9
test-pattern clips with tones, ingested through the real pipeline; one string-out). Clip roles are found by order:
V1 clips c0..c7; MIX = c2|c3, XV/XFADE = c4|c5 (video / audio partners), V2 above c6, FX = c7.
"""
import json, os, sys, time
HERE = os.path.dirname(os.path.abspath(__file__))
TREE = os.path.abspath(os.path.join(HERE, '..', '..', '..', '..'))
KIT = os.environ.get('CARDTESTS_KIT', os.path.join(os.path.dirname(TREE), 'mac-perf', 'agentic', 'dev', 'cardtests'))
os.environ.setdefault('KDL_BUILD', os.path.join(os.path.dirname(TREE), '_build', os.path.basename(TREE)))
sys.path.insert(0, KIT)
from common.instance import Instance, ToolError, scratch_dir   # noqa: E402,F401
import common.instance as kit_instance  # noqa: E402
kit_instance.RUN_DEV = os.path.join(TREE, 'agentic', 'run-dev.sh')     # this tree's launcher and colour engine (not the kit's tree)
from common.cards import Chat                                   # noqa: E402
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import chatwin  # noqa: E402,F401  (card queries bring the card into view first)
from common import library, compare                              # noqa: E402,F401

KEY = 'fix-trim2'
RESULTS = []


def check(ok, what, detail=''):
    RESULTS.append((bool(ok), what, detail))
    print(('PASS ' if ok else 'FAIL ') + what + ('  [' + str(detail)[:400] + ']' if detail != '' else ''), flush=True)
    return ok


def finish():
    bad = [r for r in RESULTS if not r[0]]
    print('\n%d passed, %d failed' % (len(RESULTS) - len(bad), len(bad)))
    for r in bad:
        print('  FAILED: ' + r[1])
    return 1 if bad else 0


def out_dir(*sub):
    return scratch_dir(KEY, *sub)


def boot(fresh=True):
    import synth
    # one home and one settings file per build (as foundation.py): a run from another work tree must not share them
    build = os.path.basename(os.environ['KDL_BUILD'].rstrip('/'))
    inst = Instance(KEY, scratch=os.path.join(os.path.dirname(scratch_dir(KEY)), '%s-%s' % (KEY, build), 'inst'))
    # this tree's build, instance "fix-trim2" (not the kit's "ct-" instances of the frozen build)
    inst.instance = KEY
    inst.name = '%s-%s' % (os.path.basename(inst.build.rstrip('/')), KEY)
    inst.socket = '/tmp/kdl-%s.sock' % inst.name
    inst.rundir = '/tmp/kdl-%s' % inst.name
    inst.config = 'kdenlive-fork-%s-%src' % (build, KEY)
    inst.settings_path = os.path.expanduser('~/Library/Preferences/' + inst.config)
    inst.hang_timeout = 60
    if fresh or not inst.running():
        inst.stop()
        import shutil
        shutil.rmtree(inst.library_root, ignore_errors=True); os.makedirs(inst.library_root, exist_ok=True)
        inst.start()
        synth.ingest(inst)
    return inst, Chat(inst)


def tl(inst, expr):
    """evaluate in the timeline QML (context property `timeline` = TimelineController): set-up only"""
    return inst.call('debug.qml', {'target': 'timeline', 'expr': expr})


def seq(chat):
    return {c['id']: c for c in chat.sequence()['clips']}


def setup(inst, chat):
    """returns R: role -> clip id (video ids; audio partners as *a)"""
    s = seq(chat)
    v1 = sorted([c for c in s.values() if c['track'] == 'V1'], key=lambda c: c['position'])
    assert len(v1) == 8 and not [c for c in s.values() if c['track'] == 'V2'], [c['name'] for c in v1]
    c = [x['id'] for x in v1]
    R = {'PRE': c[1], 'MA': c[2], 'MB': c[3], 'POST': c[4], 'XA': c[4], 'XB': c[5], 'UNDER': c[6], 'FX': c[7]}
    R.update({k + 'a': s[R[k]]['partner'] for k in ('PRE', 'MA', 'MB', 'XA', 'XB', 'FX')})
    for a, b in ((R['MA'], R['MB']), (R['XA'], R['XB'])):
        chat.tool('sequence.trim', {'clipId': a, 'edge': 'out', 'by': -48, 'mode': 'ripple'})
        chat.tool('sequence.trim', {'clipId': b, 'edge': 'in', 'by': 48, 'mode': 'ripple'})
    tl(inst, 'timeline.mixClip(%d, -1)' % R['MB'])          # dissolve MA|MB (video + audio partner)
    tl(inst, 'timeline.unGroupSelection(%d)' % R['XBa'])     # XB | its audio apart
    tl(inst, 'timeline.mixClip(%d, -1)' % R['XBa'])          # audio-only crossfade XAa|XBa
    s = seq(chat)
    p = s[R['UNDER']]['position']
    a = chat.tool('sequence.insert_clip', {'binId': s[c[0]]['bin'], 'track': 'V2', 'position': p + 120, 'in': 24, 'out': 119})
    b = chat.tool('sequence.insert_clip', {'binId': s[c[1]]['bin'], 'track': 'V2', 'position': p + 216, 'in': 24, 'out': 119})
    R['V2A'], R['V2B'] = a['id'], b['id']
    chat.tool('sequence.add_effect', {'clipId': R['FX'], 'effect': 'avfilter.gblur', 'params': {'av.sigma': 8}})
    chat.tool('sequence.add_effect', {'clipId': R['FX'], 'effect': 'qtblend', 'params': {'rect': '-960 -540 5760 3240 1'}})
    s = seq(chat)
    assert s[R['MA']].get('mixOut') and s[R['XAa']].get('mixOut') and not s[R['XA']].get('mixOut')
    assert overlap(s, R['MA'], R['MB']) == 24 and overlap(s, R['XAa'], R['XBa']) == 24
    print('roles', R, flush=True)
    return R


def overlap(s, a, b):
    return s[a]['position'] + s[a]['duration'] - s[b]['position']


def button(chat, cid, text, items=None):
    b = chat.controls(cid, type='Button', text=text, items=items)
    return b[0] if b else None


def seg_click(chat, cid, idx):
    seg = chat.controls(cid, type='Segmented')[0]
    chat.click(seg['x'] + seg['w'] * (2 * idx + 1) / 6.0, seg.cy)
    time.sleep(0.3)


def card_text(chat, cid):
    return ' | '.join(t for t in chat.texts(chat.card_items(cid)) if t and t.strip())


def trim_calls(chat, s0):
    return chat.trace(type='tool.call', since_seq=s0, where=lambda e: e.get('tool') == 'sequence.trim_cut')


def wait_idle_trim(chat, cid, t=8):
    end = time.time() + t
    while time.time() < end:
        st = chat.card_eval(cid, 'JSON.stringify({l: card.live, q: card.trimQueue.length, f: card.trimInFlight})')
        try:
            d = json.loads(st) if isinstance(st, str) else st
        except Exception:
            d = None
        if d and d['l'] == 0 and d['q'] == 0 and not d['f']:
            return True
        time.sleep(0.15)
    return False


def open_card(chat, panel, wait=40, **args):
    """ui.open_panel (set-up); returns (card id, seconds to complete or None, payload)"""
    t0 = time.time()
    cid = chat.open_panel(panel, **args)
    try:
        secs = chat.wait_complete(cid, timeout=wait)
    except Exception:
        secs = None
    return cid, secs, chat.message(cid)['payload'], time.time() - t0
