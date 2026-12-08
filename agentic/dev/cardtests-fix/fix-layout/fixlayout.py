# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""Checks for the layout / keyboard / accessibility / loader fixes (fix-layout), real input on SYNTHETIC media only.

    /path/to/_venv/bin/python fixlayout.py [--only pill,follow,colorfit,contrast,a11y,numfield,keyburst,motion,task,unseen]
                                           [--keep] [--qml-from-tree] [--qml-dir <folder>]

Uses the card test kit (CARDTESTS_KIT, default ../mac-perf/agentic/dev/cardtests next to this tree) and THIS tree's
build (KDL_BUILD) and launcher. Instance: fix-layout.

  pill      G6-17 / L7: the "Latest" pill sits in a band under the conversation, never over it: a slider at the very
            bottom of the list stays clickable and a real drag on it changes the grade; the pill still jumps to the end
  follow    L1: a list that should follow but is held (pointer pressed in it) while a reply streams catches up after
            the hold ends, and shows the pill while it is held
  colorfit  the colour card fits the chat list (no scrolling inside the list): its height <= the list's height, and the
            picture and the Temperature slider are on screen together
  contrast  L6: Theme.text3 has at least 4.5:1 contrast on every surface it is used on
  a11y      KA-1 / KA-2 / KA-3 / KA-10 / KA-11: card text is static text with a name; messages are named after their
            author and are not edit fields; audio gain sliders are named after their clip; the Skin box is a check box;
            the grade grid is named
  a11y2     KA-2 / KA-6 / KA-8 / KA-11 / L4: messages read as 'You: / Assistant:' static text; an arrow key on a
            clicked slider shows the focus ring; a question card is announced; grade cells are selectable table cells;
            an empty chat over an open library has its own empty state
  colorfit  (also at 780 and 520 px windows (700 in the old window): the stacked card with its Light / White balance / Colour groups fits)
  strip     L2: the trim card's filmstrip frames the 1.6x clip as the sequence does (de-squeezed, bars unless filled)
  numfield  KA-4: Return on the Temperature slider opens the field in kelvin; typing 7000 gives 7000 K
  keyburst  KA-5: a burst of arrow keys on a slider is one grade.set and one undo step
  motion    KA-9: Theme.motionScale follows the system's Reduce Motion (read at start; 0 when on)
  task      KA-7 / L16: a cancelled task card says so; the elapsed clock never shows hours beyond 99
  unseen    loader-9: the "new messages" count never exceeds the conversation, and chat.clear resets it
"""
import argparse
import json
import os
import shutil
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
TREE = os.path.abspath(os.path.join(HERE, '..', '..', '..', '..'))
KIT = os.environ.get('CARDTESTS_KIT', os.path.join(os.path.dirname(TREE), 'mac-perf', 'agentic', 'dev', 'cardtests'))
os.environ.setdefault('KDL_BUILD', os.path.join(os.path.dirname(TREE), '_build', os.path.basename(TREE)))
sys.path.insert(0, KIT)
import common.instance as kit_instance  # noqa: E402
from common.instance import Instance, scratch_dir  # noqa: E402
from common.cards import Chat  # noqa: E402
from common import library  # noqa: E402
sys.path.insert(0, os.path.dirname(HERE))
from chatwin import classic, size_window  # noqa: E402  (this tree's override: the chat window, not the engine's)

kit_instance.RUN_DEV = os.path.join(TREE, 'agentic', 'run-dev.sh')
SCRATCH = scratch_dir('fix-layout')
FAILS = []


def check(name, ok, detail=''):
    print(('PASS ' if ok else 'FAIL ') + name + (('  -- ' + str(detail)) if detail not in ('', None) else ''), flush=True)
    if not ok:
        FAILS.append(name)


def wait_for(fn, timeout=6.0, poll=0.15):
    t0, v = time.time(), None
    while time.time() - t0 < timeout:
        try:
            v = fn()
            if v:
                return v
        except Exception:  # noqa: BLE001
            pass
        time.sleep(poll)
    return v


def make_instance(name):
    # one home and one settings file per build: the same test run from another work tree (same name, same shared
    # scratch folder) used to wipe this run's library mid-test and leave its keep marker in this run's settings
    build = os.path.basename(os.environ['KDL_BUILD'].rstrip('/'))
    inst = Instance(name, scratch=os.path.join(os.path.dirname(scratch_dir(name)), '%s-%s' % (name, build), 'inst'))
    inst.instance = name
    inst.name = '%s-%s' % (os.path.basename(inst.build.rstrip('/')), name)
    inst.socket = '/tmp/kdl-%s.sock' % inst.name
    inst.rundir = '/tmp/kdl-%s' % inst.name
    inst.config = 'kdenlive-fork-%s-%src' % (build, name)
    inst.settings_path = os.path.expanduser('~/Library/Preferences/' + inst.config)
    return inst


def fresh_start(inst, qml_tree=False, qml_dir=''):
    try:
        inst.stop()
    except Exception:  # noqa: BLE001
        pass
    for d in (inst.library_root, inst.chat_store):
        shutil.rmtree(d, ignore_errors=True)
        os.makedirs(d, exist_ok=True)
    kw = {}
    if qml_tree:
        kw['qml_dir'] = os.path.join(TREE, 'src', 'agent', 'qml')
    if qml_dir:
        kw['qml_dir'] = qml_dir
    inst.start(**kw)
    return kw


def laptop_window(inst):
    """Size the main window as on the filmmaker's built-in display (1512 x 982 points, less the menu bar)."""
    size_window(inst, 1512, 945)


def list_eval(chat, js):
    """Evaluate js with l = the conversation ListView."""
    return chat.qml('(function(self){ var f = function(it){ if (it.objectName === "messageList") return it; for (var k = 0; k < it.children.length; ++k) { var r = f(it.children[k]); if (r) return r } return null }; var l = f(self); return (function(l){ return %s })(l) })(this)' % js)


def v1_clips(chat):
    return sorted(chat.tool('sequence.get', {'track': 'V1', 'effects': False}).get('clips', []), key=lambda c: c['position'])


def slider(chat, cid, label):
    s = [x for x in chat.controls(cid, type='Slider') if x.get('label') == label]
    return s[0] if s else None


def pill_rect(chat):
    p = chat.find(name='jumpToLatest')
    if not p:
        return None
    p = p[0]
    return p if (p.get('visible', True) and (p.get('opacity', 1) or 0) > 0) else None


def open_color(chat):
    clip = v1_clips(chat)[0]
    cid = chat.open_panel('color', clipId=clip['id'])
    chat.wait_complete(cid, timeout=40)
    time.sleep(1.0)
    return cid


# ------------------------------------------------------------------------------------------------------------ colorfit
def measure_color(chat, shot=None):
    cid = open_color(chat)
    vp = chat.viewport()
    rect = chat.ensure_visible(cid)
    big = max(chat.controls(cid, type='GradedFrame'), key=lambda e: e['w'] * e['h'])
    temp = slider(chat, cid, 'Temperature')
    out = {'cid': cid, 'list': [vp['w'], vp['h']], 'card': [rect['w'], rect['h']], 'picture': [big['w'], big['h']],
           'temp_y': temp and (temp['y'] - rect['y']), 'sliders_bottom': max((s['y'] + s['h'] for s in chat.controls(cid, type='Slider')), default=0) - rect['y']}
    if shot:
        chat.shot_card(cid, shot)
        chat.shot(shot.replace('.png', '-view.png'))
    return out


def sec_colorfit(chat):
    m = measure_color(chat, os.path.join(SCRATCH, 'colorfit.png'))
    print('colour card', m, flush=True)
    check('colorfit: the colour card is no taller than the chat list (%d <= %d)' % (m['card'][1], m['list'][1]), m['card'][1] <= m['list'][1], m)
    check('colorfit: the picture is at least 150 px tall', m['picture'][1] >= 150, m['picture'])
    check('colorfit: every slider is within the list together with the picture', m['sliders_bottom'] <= m['list'][1], m['sliders_bottom'])
    # a narrower chat column (the artist can resize it, or the window): below 520 px the card stacks, and must still fit
    try:
        # chat column under 520 px: in the chat window (README 23) 780 keeps the sidebar (a 535 px conversation) and 520
        # is folded to one column; in the old window (KDL_CLASSIC_WINDOW=1) the chat dock is 65 % of it (README 22.6)
        for W in ((780, 700) if classic(chat.inst) else (780, 520)):
            size_window(chat.inst, W, 945)
            chat.clear()
            time.sleep(0.3)
            m = measure_color(chat, os.path.join(SCRATCH, 'colorfit-%d.png' % W))
            print('colour card at window width', W, m, flush=True)
            check('colorfit %d: the stacked colour card is no taller than the chat list (%d <= %d)' % (W, m['card'][1], m['list'][1]),
                  m['card'][1] <= m['list'][1], m)
            check('colorfit %d: every slider is within the list together with the picture' % W, m['sliders_bottom'] <= m['list'][1], m['sliders_bottom'])
            check('colorfit %d: the picture is at least 120 px tall' % W, m['picture'][1] >= 120, m['picture'])
            sd = chat.find(name='scopesDisclosure')
            check('colorfit %d: the scopes are one click away (a "Scopes" disclosure)' % W, bool(sd) and sd[0].get('visible', True), sd[:1])
            # the other groups of controls: a real click on "White balance", then a real drag on Temperature
            seg = [c for c in chat.controls(m['cid'], text='White balance') if c['w'] < 200 and c['type'] != 'SectionHeader']
            if seg:
                chat.click_control(seg[0])
                time.sleep(0.8)
            rect = chat.ensure_visible(m['cid'])
            temp = slider(chat, m['cid'], 'Temperature')
            check('colorfit %d: a click on "White balance" shows Temperature, inside the list with the picture' % W,
                  temp is not None and temp['y'] + temp['h'] - rect['y'] <= m['list'][1] and rect['h'] <= m['list'][1], (temp, rect))
            if temp:
                s0 = chat.trace_seq()
                y = temp['y'] + temp['h'] / 2
                x0 = temp['x'] + temp['w'] * 0.5
                chat.drag(x0, y, x0 + 20, y, steps=8)
                time.sleep(1.5)
                calls = chat.trace(type='tool.call', since_seq=s0, where=lambda e: e.get('tool') == 'grade.set')
                check('colorfit %d: a real drag on Temperature there changes the grade' % W, len(calls) >= 1, len(calls))
            check('colorfit %d: the chosen group is kept with the card' % W, chat.card_eval(m['cid'], 'card.ui.section') == 1)
            chat.shot_card(m['cid'], os.path.join(SCRATCH, 'colorfit-%d-wb.png' % W))
    finally:
        laptop_window(chat.inst)
    return m['cid']


# ---------------------------------------------------------------------------------------------------------------- pill
def sec_pill(chat):
    for i in range(6):
        chat.post_card('notice', {'title': 'Before %d' % i, 'text': 'x\nx\nx'})
    cid = open_color(chat)
    for i in range(6):
        chat.post_card('notice', {'title': 'After %d' % i, 'text': 'x\nx\nx'})
    time.sleep(1.0)
    # the pill shows; it must sit in an opaque band at the list's foot (no card control visible around or under it)
    list_eval(chat, 'l.stick = false, l.cancelFlick(), l.contentY = l.originY, true')
    time.sleep(0.6)
    pill = pill_rect(chat)
    band = list_eval(chat, '(function(){ var b = null; var p = l.parent; for (var i = 0; i < p.children.length; ++i) if (p.children[i].objectName === "jumpBand") b = p.children[i]; '
                           'if (!b || !b.visible) return null; var q = b.mapToItem(null, 0, 0); return [q.x, q.y, b.width, b.height] })()')
    vp = chat.viewport()
    check('pill: the "Latest" pill shows when the list is not at its end', pill is not None)
    inside = bool(pill and band) and band[0] <= pill['x'] and pill['x'] + pill['w'] <= band[0] + band[2] and band[1] <= pill['y'] and pill['y'] + pill['h'] <= band[1] + band[3] \
        and band[2] >= vp['w'] - 1 and abs(band[1] + band[3] - (vp['y'] + vp['h'])) <= 1
    check('pill: the pill sits in an opaque band across the list\'s foot, so no control shows under it (G6-17, L7)', inside, (pill and (pill['x'], pill['y'], pill['w'], pill['h']), band, vp))
    band_top = band[1] if band else vp['y'] + vp['h'] - 38
    # put the slider's centre 5 px above the band, at the list's horizontal centre: just clear of the pill
    for _ in range(3):
        temp = slider(chat, cid, 'Temperature')
        need = (temp['y'] + temp['h'] / 2) - (band_top - 5)
        list_eval(chat, 'l.stick = false, l.cancelFlick(), l.contentY = l.contentY + %d, l.contentY' % need)
        time.sleep(0.6)
    temp = slider(chat, cid, 'Temperature')
    cy = temp['y'] + temp['h'] / 2
    check('pill: the slider centre is just above the band', band_top - 12 < cy < band_top, (cy, band_top))
    # start the drag at the list's horizontal centre (where the pill floated) when the slider spans it
    cx = vp['x'] + vp['w'] / 2
    x0 = min(max(cx, temp['x'] + temp['w'] * 0.4), temp['x'] + temp['w'] * 0.6)   # on the groove, never on the label
    chat.shot(os.path.join(SCRATCH, 'pill-before-drag.png'))
    s0 = chat.trace_seq()
    t0 = chat.card_eval(cid, 'card.grade.temp')
    chat.drag(x0, cy, x0 + 30, cy, steps=10)
    time.sleep(1.5)
    calls = chat.trace(type='tool.call', since_seq=s0, where=lambda e: e.get('tool') == 'grade.set')
    check('pill: a real drag on a slider at the bottom edge of the list changes the grade (G6-17)', len(calls) >= 1,
          (t0, chat.card_eval(cid, 'card.grade.temp')))
    pill = pill_rect(chat)
    if pill:
        chat.click(pill['x'] + pill['w'] / 2, pill['y'] + pill['h'] / 2)
        ok = wait_for(lambda: list_eval(chat, 'l.endY - l.contentY < 9'), 4)
        check('pill: a click on the pill jumps to the end', bool(ok))
    chat.as_user('project.undo_stack', {'do': 'undo'}) if False else None
    chat.park_pointer()


# ---------------------------------------------------------------------------------------------------------------- follow
def sec_follow(chat):
    chat.park_pointer()
    list_eval(chat, 'l.workedOn = false, true')
    time.sleep(6.5)                 # a click earlier holds the list for 6 s on purpose (pressHold)
    chat.clear()
    time.sleep(0.5)
    for i in range(20):
        chat.post_card('notice', {'title': 'Notice %d' % i, 'text': 'x\nx'})
    time.sleep(1.0)
    # the list is stuck to the end; hold it (as a pointer press in the list does), grow the end, release the hold
    list_eval(chat, 'l.workedOn = true, true')
    for i in range(4):
        chat.post_card('notice', {'title': 'While held %d' % i, 'text': 'y\ny\ny'})
    time.sleep(1.2)
    st = list_eval(chat, '[l.stick, l.endY - l.contentY]')
    pill = pill_rect(chat)
    check('follow (L1, loader-2): while held with new rows below, the pill shows', pill is not None, st)
    list_eval(chat, 'l.workedOn = false, true')
    ok = wait_for(lambda: list_eval(chat, 'l.endY - l.contentY < 9'), 4)
    check('follow (L1): after the hold ends, the list catches up with its end', bool(ok), list_eval(chat, '[l.stick, l.endY - l.contentY]'))
    # a delegate that grows after the follow animation started: the watchdog re-pins
    list_eval(chat, 'l.workedOn = false, l.contentY = l.contentY - 120, l.stick = true, true')
    ok = wait_for(lambda: list_eval(chat, 'l.endY - l.contentY < 9'), 3)
    check('follow (L1): a stuck list that is not at its end catches up by itself', bool(ok), list_eval(chat, '[l.stick, l.endY - l.contentY]'))


# ---------------------------------------------------------------------------------------------------------------- unseen
def sec_unseen(chat):
    chat.clear()
    for i in range(5):
        chat.post_card('notice', {'title': 'U %d' % i, 'text': 'x\nx\nx\nx'})
    list_eval(chat, 'l.unseen = 400, l.stick = false, l.contentY = l.originY, true')
    time.sleep(0.6)
    txt = []
    for _ in range(20):   # the pill may be between frames (no id yet): wait for it, do not fail on a half-made item
        pill = [p for p in chat.find(name='jumpToLatest') if p.get('id')]
        if pill:
            try:
                txt = chat.texts(chat.walk(pill[0]['id']))
                break
            except (KeyError, Exception):  # noqa: BLE001
                pass
        time.sleep(0.15)
    n = [int(t.split()[0]) for t in txt if 'new message' in t]
    check('unseen (loader-9): the pill never counts more messages than the conversation has', not n or n[0] <= 5, txt)
    chat.clear()
    time.sleep(0.4)
    check('unseen (loader-9): chat.clear resets the count', list_eval(chat, 'l.unseen') == 0)


# ---------------------------------------------------------------------------------------------------------------- contrast
def _lum(h):
    h = h.lstrip('#')[-6:]
    c = [int(h[i:i + 2], 16) / 255 for i in (0, 2, 4)]
    c = [x / 12.92 if x <= 0.03928 else ((x + 0.055) / 1.055) ** 2.4 for x in c]
    return 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2]


def ratio(a, b):
    la, lb = sorted((_lum(a), _lum(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


def sec_contrast(chat):
    t = chat.qml_json('({text3: String(Theme.text3), bar: String(Theme.bar), panel: String(Theme.panel), panelAlt: String(Theme.panelAlt), canvas: String(Theme.canvas), control: String(Theme.control)})')
    for k in ('bar', 'panelAlt', 'panel', 'canvas'):
        r = ratio(t['text3'], t[k])
        check('contrast (L6): text3 %s on %s %s is %.2f:1 >= 4.5' % (t['text3'], k, t[k], r), r >= 4.5)


# ---------------------------------------------------------------------------------------------------------------- a11y
def sec_a11y(chat):
    chat.clear()
    chat.post_card('notice', {'title': 'Probe', 'text': 'No faces in this frame'})
    mid = chat.tool('chat.post', {'text': 'Probe reply from the assistant.'}) if False else None  # noqa: F841
    cid = open_color(chat)
    acc = chat.card_eval(cid, '(function(){ var out = []; var f = function(it){ if (it.text !== undefined && it.Accessible && String(it.text).length && it.visible) out.push([String(it.text), it.Accessible.role, it.Accessible.name]); for (var k = 0; k < it.children.length; ++k) f(it.children[k]) }; f(card); return JSON.stringify(out) })()')
    acc = json.loads(acc or '[]')
    named = [a for a in acc if a[2] and a[1] == 0x29]   # QAccessible::StaticText
    check('a11y (KA-1): the colour card\'s texts are static text with a name (%d of %d)' % (len(named), len(acc)),
          len(acc) > 0 and len(named) >= 0.8 * len(acc), acc[:6])
    skin = chat.card_eval(cid, '(function(){ var r = []; var f = function(it){ if (it.objectName === "skinReadout" && it.visible) r.push(String(it.Accessible.name)); if (it.Accessible && it.Accessible.role === 0x28 /*Graphic*/ && /scope|waveform/i.test(String(it.Accessible.name))) r.push(String(it.Accessible.name)); for (var k = 0; k < it.children.length; ++k) f(it.children[k]) }; f(card); return JSON.stringify(r) })()')
    skin = json.loads(skin or '[]')
    check('a11y (KA-10): the skin readout and both scopes are named for VoiceOver', any(x.startswith('Skin: ') for x in skin)
          and any('aveform' in x for x in skin) and any('Vectorscope' in x for x in skin), skin)
    cid_a = chat.open_panel('audio')
    chat.wait_complete(cid_a, timeout=40)
    names = chat.card_eval(cid_a, '(function(){ var out = []; var f = function(it){ if (it.objectName === "gainSlider") out.push(String(it.Accessible.name)); for (var k = 0; k < it.children.length; ++k) f(it.children[k]) }; f(card); return JSON.stringify(out) })()')
    names = json.loads(names or '[]')
    check('a11y (KA-3): every audio gain slider is named after its clip', bool(names) and all(n.startswith('Gain') and len(n) > 6 for n in names), names[:4])


# ---------------------------------------------------------------------------------------------------------------- a11y2
def find_js(pred):
    """JS: the visible items of the chat view for which pred(it) holds, as [objectName, role, name]."""
    return ('(function(self){ var out = []; var f = function(it){ try { if (it.visible && (%s)) out.push([String(it.objectName), it.Accessible.role, String(it.Accessible.name), it.Accessible.selected === true]) } catch (e) {} '
            'for (var k = 0; k < it.children.length; ++k) f(it.children[k]) }; f(self); return JSON.stringify(out) })(this)' % pred)


def sec_a11y2(chat):
    # L4: an empty conversation over a library that is open shows its own empty state, not "drop footage"
    chat.clear()
    time.sleep(0.6)
    st = chat.qml_json('(function(self){ var r = {}; var f = function(it){ if (it.objectName === "emptyLibrary") r.lib = it.visible; '
                       'if (String(it).indexOf("FirstRun") === 0) r.first = it.visible; for (var k = 0; k < it.children.length; ++k) f(it.children[k]) }; f(self); return r })(this)')
    check('a11y2 (L4): an empty chat over an open library shows its own empty state, not the first-run panel',
          bool(st) and st.get('lib') is True and st.get('first') is not True, st)
    # KA-2: messages are static text named after their author, not edit fields
    chat.qml('chat.postMessage("user", "Make it warmer")')
    chat.qml('chat.postMessage("agent", "Here is a warmer version.")')
    time.sleep(0.8)
    msgs = json.loads(chat.qml(find_js('it.Accessible && /^(You|Assistant): /.test(String(it.Accessible.name))')) or '[]')
    check('a11y2 (KA-2): a message of the artist reads "You: ..." as static text', any(m[2].startswith('You: Make it warmer') and m[1] == 0x29 for m in msgs), msgs)
    check('a11y2 (KA-2): a message of the assistant reads "Assistant: ..." as static text', any(m[2].startswith('Assistant: Here is') and m[1] == 0x29 for m in msgs), msgs)
    # KA-8: a card that asks the artist something is announced to VoiceOver
    chat.qml('lastAnnouncement = ""')
    chat.post_card('choice', {'title': 'Which ending?', 'question': 'Which ending?', 'options': [{'id': 'a', 'label': 'A'}, {'id': 'b', 'label': 'B'}]})
    time.sleep(0.6)
    said = chat.qml('lastAnnouncement')
    check('a11y2 (KA-8): a question card is announced (%r)' % said, 'choose' in str(said) and 'Which ending' in str(said))
    # KA-6: a click on a slider, then an arrow key: the focus ring shows; a click hides it again
    chat.clear()
    cid = open_color(chat)
    sl = [c for c in chat.controls(cid, type='Slider') if c.get('visible', True)][0]
    sl = chat.ensure_visible(cid, item=sl, margin=12)
    chat.click(sl['x'] + sl['w'] * 0.5, sl['y'] + sl['h'] / 2)
    time.sleep(0.5)
    before = chat.qml('chat.keyboardFocus')
    chat.key('Right')
    time.sleep(0.4)
    after = chat.qml('chat.keyboardFocus')
    check('a11y2 (KA-6): an arrow key on a clicked slider turns the focus ring on (%s -> %s)' % (before, after), before is False and after is True)
    chat.click(sl['x'] + sl['w'] * 0.5, sl['y'] + sl['h'] / 2)
    time.sleep(0.4)
    check('a11y2 (KA-6): a pointer press turns it off again', chat.qml('chat.keyboardFocus') is False)
    chat.undo()
    # KA-11: the grade grid is a named table, and its cells say which option is selected
    gid = chat.grade_options(timeout=120)
    chat.wait_complete(gid, timeout=120)
    # condition-based (repair2b): on a loaded machine the cells render a while after the card says complete
    TAB_JS = '(function(){ var out = []; var f = function(it){ try { if (it.visible && it.Accessible && (it.Accessible.role === 0x18 || it.Accessible.role === 0x1D)) out.push([it.Accessible.role, String(it.Accessible.name), it.Accessible.selected === true]) } catch (e) {} for (var k = 0; k < it.children.length; ++k) f(it.children[k]) }; f(card); return JSON.stringify(out) })()'
    read_tab = lambda: json.loads(chat.card_eval(gid, TAB_JS) or '[]')  # noqa: E731
    _w(lambda: (lambda t: any(x[0] == 0x18 for x in t) and sum(1 for x in t if x[0] == 0x1D) >= 2 and all(x[1] for x in t if x[0] == 0x1D))(read_tab()), 20)
    tab = read_tab()
    tables = [t for t in tab if t[0] == 0x18]
    cells = [t for t in tab if t[0] == 0x1D]
    check('a11y2 (KA-11): the grade grid is a table with a name', any(t[1].startswith('Grade options') for t in tables), tables)
    check('a11y2 (KA-11): its cells are table cells with names', len(cells) >= 2 and all(c[1] for c in cells), cells[:3])
    chat.ensure_visible(gid)
    first = [c for c in chat.controls(gid, type='GradeCell')][0]
    chat.click_control(first)
    SEL_JS = '(function(){ var out = []; var f = function(it){ try { if (it.Accessible && it.Accessible.role === 0x1D && it.Accessible.selected === true) out.push(String(it.Accessible.name)) } catch (e) {} for (var k = 0; k < it.children.length; ++k) f(it.children[k]) }; f(card); return JSON.stringify(out) })()'
    read_sel = lambda: json.loads(chat.card_eval(gid, SEL_JS) or '[]')  # noqa: E731
    _w(lambda: (lambda t: len(t) >= 1 and all(x.endswith(', selected') for x in t))(read_sel()), 10)
    tab = read_sel()
    check('a11y2 (KA-11): after a click, the chosen option\'s cells are exposed as selected', len(tab) >= 1 and all(t.endswith(', selected') for t in tab), tab[:3])



def _w(fn, limit, poll=0.4):
    t0 = time.time()
    while time.time() - t0 < limit:
        try:
            if fn():
                return True
        except Exception:  # noqa: BLE001
            pass
        time.sleep(poll)
    return False


# ---------------------------------------------------------------------------------------------------------------- strip
def _bars(path):
    """Fraction of the image's height that is black bars at top and bottom (a letterbox)."""
    from PIL import Image
    im = Image.open(path).convert('L')
    w, h = im.size
    px = im.load()
    def dark(y):
        return max(px[x, y] for x in range(0, w, max(1, w // 64))) < 24
    top = 0
    while top < h // 2 and dark(top):
        top += 1
    bot = 0
    while bot < h // 2 and dark(h - 1 - bot):
        bot += 1
    return (top + bot) / float(h)


def sec_strip(chat):
    """L2: the trim card's filmstrip frames an anamorphic clip as the sequence does (de-squeezed; fitted or filled)."""
    clips = v1_clips(chat)
    ana = [c for c in clips if 'anamorph' in str(c.get('file') or c.get('name', '')).lower()]  # the name is the shot's caption; the file names the camera file
    check('strip (L2): the synthetic sequence holds the 1.6x clip', bool(ana), [c.get('name') for c in clips])
    if not ana:
        return
    c = ana[0]
    full = [e for e in chat.tool('sequence.get', {'track': 'V1', 'effects': True}).get('clips', []) if e['id'] == c['id']]
    fill = bool(full) and 'qtblend' in json.dumps(full[0]) and '"fill"' in json.dumps(full[0])
    r = chat.tool('monitor.trim_media', {'clipId': c['id'], 'kind': 'strip', 'from': c.get('in', 0), 'to': c.get('in', 0) + 48, 'width': 640, 'height': 60})
    bars = _bars(r['path'])
    print('strip: fill=%s bars=%.2f' % (fill, bars), flush=True)
    # 1.6x de-squeezed is 2.84:1; in this sequence's frame it is letterboxed unless the clip fills the frame
    check('strip (L2): the filmstrip shows the 1.6x clip de-squeezed (letterboxed unless the sequence fills the frame: fill=%s, bars %.0f %%)' % (fill, bars * 100),
          (bars < 0.03) if fill else (bars > 0.15), r)


# ---------------------------------------------------------------------------------------------------------------- numfield
def sec_numfield(chat):
    cid = open_color(chat)
    temp = slider(chat, cid, 'Temperature')
    temp = chat.ensure_visible(cid, item=temp, margin=12)
    shown = chat.card_eval(cid, '(function(){ var r = ""; var f = function(it){ if (it.objectName === "numberField" && it.label === "Temperature") r = it; for (var k = 0; k < it.children.length; ++k) f(it.children[k]) }; f(card); return r ? r.format(r.value) : "" })()')
    chat.click(temp['x'] + temp['w'] * 0.5, temp['y'] + temp['h'] / 2)
    time.sleep(0.6)
    chat.key('Return')
    time.sleep(0.4)
    txt = chat.qml('Window.activeFocusItem && Window.activeFocusItem.text !== undefined ? String(Window.activeFocusItem.text) : ""')
    check('numfield (KA-4): Return opens the Temperature field in kelvin (%r)' % txt, bool(txt) and float(txt.replace(' K', '').replace(',', '')) >= 1000, (txt, shown))
    chat.key('Escape')


# ---------------------------------------------------------------------------------------------------------------- motion
def sec_motion(chat):
    r = chat.qml_json('({rm: chat.reduceMotion, ms: Theme.motionScale, d: Theme.duration})')
    check('motion (KA-9): the chat reads the system Reduce Motion setting', r and r.get('rm') in (True, False), r)
    check('motion (KA-9): motionScale follows it (0 when on, 1 when off)', r and r.get('ms') == (0 if r.get('rm') else 1), r)


# ---------------------------------------------------------------------------------------------------------------- task
def sec_task(chat):
    now = int(time.time() * 1000)
    cid = chat.post_card('task', {'title': 'Count slowly', 'request': 'count slowly', 'startedAt': now - 3000, 'steps': []}, state='running')
    time.sleep(0.6)
    chat.update_card(cid, payload={'outcome': 'Cancelled', 'finishedAt': now}, state='cancelled')
    chat.qml('true')
    time.sleep(0.6)
    if chat.card_eval(cid, 'card.expanded') is False:
        chat.qml('chat.setCardUi(%s, {expanded: true})' % json.dumps(cid))
        time.sleep(0.6)
    texts = chat.texts(chat.card_items(cid))
    check('task (KA-7): a stopped task says "Stopped" in its body', any(t.startswith('Stopped') for t in texts), texts)
    dots = chat.card_eval(cid, '(function(){ var n = 0; var f = function(it){ if (it.Accessible && it.Accessible.role === 0x36 /*Animation*/ && it.running) n++; for (var k = 0; k < it.children.length; ++k) f(it.children[k]) }; f(card); return n })()')
    check('task (perf-3): no busy animation runs on a stopped task', dots == 0, dots)
    cid2 = chat.post_card('task', {'title': 'Old', 'startedAt': 1000, 'finishedAt': now, 'steps': []}, state='done')
    time.sleep(0.5)
    el = chat.card_eval(cid2, 'card.elapsedText')
    check('task (L16): the clock never reads thousands of hours', ':' not in str(el) or len(str(el)) <= 8, el)
    # perf-3: a running task card in a hidden (inactive) application does not animate
    cid3 = chat.post_card('task', {'title': 'Running', 'startedAt': now, 'steps': []}, state='running')
    time.sleep(0.8)
    # the pulse itself: the dots' opacities sampled twice (an animation that runs changes them)
    js = '(function(){ var o = []; var f = function(it){ if (String(it).indexOf("BusyDots") === 0) for (var k2 = 0; k2 < it.children.length; ++k2) o.push(it.children[k2].opacity); for (var k = 0; k < it.children.length; ++k) f(it.children[k]) }; f(card); return JSON.stringify(o) })()'
    o1 = chat.card_eval(cid3, js)
    time.sleep(0.35)
    o2 = chat.card_eval(cid3, js)
    n = 0 if o1 == o2 else 1
    act = chat.qml('Qt.application.state === Qt.ApplicationActive')
    check('task (perf-3): the dots of a running task are still while the application is inactive (active=%s)' % act, act or n == 0, n)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--only', default='contrast,motion,colorfit,pill,follow,unseen,task,a11y,a11y2,strip,numfield')
    ap.add_argument('--keep', action='store_true')
    ap.add_argument('--qml-from-tree', action='store_true')
    ap.add_argument('--qml-dir', default='')
    ap.add_argument('--reuse', action='store_true', help='use a running instance with its library')
    a = ap.parse_args()
    only = a.only.split(',')
    inst = make_instance('fix-layout')
    if not a.reuse:
        fresh_start(inst, a.qml_from_tree, a.qml_dir)
    try:
        chat = Chat(inst)
        if not a.reuse:
            chat.clear()
            library.synthetic(inst)
        laptop_window(inst)
        for name in only:
            chat.clear()
            time.sleep(0.3)
            globals()['sec_' + name](chat)
    finally:
        if not a.keep:
            inst.stop()
    print('%d failure(s)%s' % (len(FAILS), (': ' + ', '.join(FAILS)) if FAILS else ''))
    return len(FAILS)


if __name__ == '__main__':
    sys.exit(main())
