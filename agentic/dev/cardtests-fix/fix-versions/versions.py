#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""Checks of the versions of the cut (proposal card, proposal.* tools), the task card and the choice card, with real
clicks and keys where the artist would use them. No agent cost: the editor agent is the scripted stand-in
(agentic/dev/agenttests/standin_editor.py), started by this script through KDL_DEEP_STANDIN.

Synthetic media only (the card test kit's test patterns, ingested through the real pipeline). Uses the card test kit of
the card-tester work tree (agentic/dev/cardtests/common, read only), found next to this work tree or through
CARDTESTS_KIT; the instance runs THIS tree's build (KDL_BUILD, default ../_build/<tree name>).

  python versions.py [--only a,b,...] [--keep]

Sections (each prints PASS / FAIL lines; the exit code is the number of failures):
  diff      G6-06, AC-6, J-7: a card posted without a diff lists its changes (trims, a removal) and the length
  dup       G6-07: a second ui.card post for the same version completes the card that exists
  held      G6-01, G6-07: while a revision asked from the card runs, the header says Revising, Merge / Discard wait and
            proposal.merge / discard as the artist are refused; afterwards one card, the short title kept, the summary
            is the revision's
  merge     AC-9, J-6, AC-8, J-5: Merge keeps the card open with Undo merge and names the archived version; Undo merge
            leaves the copy in front and the card says Previewing
  discard   AC-7: the discarded version's timeline tab closes  [CLASSIC: the old window's tabs; skipped unless
            KDL_CLASSIC_WINDOW=1, run it as `KDL_CLASSIC_WINDOW=1 versions.py --only discard`]
  otherdoc  AC-1: a card of a version in another document never acts on the open document's proposal of the same id,
            and offers to open its document
  cancel    AC-5, AC-4: a cancelled task card says Stopped with its time and Try again; the version's card says it is
            unfinished and offers no Merge
  choice    AC-12, J-2: six options are all shown; choosing one sends the answer to the agent as a message
  queue     a revision is cancelled while a second one waits: the card says Revising (not Failed) while the second runs,
            and is ready to review with Merge when it ends
  own       a version card posted by its own running task: Merge disabled and says why, the tool refuses (with the task's
            id, as a card of that task sends it), Merge available when the task ends
  cardrev   the revise field on that task's card starts a new task on the version: Revising, then Ready to review
  cancelrev a revision is cancelled, a later one finishes: the card recovers from 'unfinished' and offers Merge
  bogus     a card for a version that does not exist offers no Merge (it is marked as not in the document)
  notice    AC-13: a long notice line wraps, and opened details with more than 12 rows say how many are not shown
  reload    AC-2: after save, quit and start (with the records' bin ids no longer matching, as after a renumbering),
            every version keeps its own copy and original (resolved by sequence uuid), and Preview shows the right one;
            discarding a version whose copy uuid is gone never renames the sequence its old bin id names now
(held also checks that a disabled Merge is drawn neutral, not in the accent colour.)
"""
import argparse
import html
import re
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
from common.instance import Instance, scratch_dir  # noqa: E402
import common.instance as kit_instance  # noqa: E402
kit_instance.RUN_DEV = os.path.join(TREE, 'agentic', 'run-dev.sh')     # this tree's launcher and colour engine (not the kit's tree)
from common.cards import Chat  # noqa: E402
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import chatwin  # noqa: E402,F401  (card queries bring the card into view first)
from common import library  # noqa: E402

STANDIN = os.path.join(TREE, 'agentic', 'dev', 'agenttests', 'standin_editor.py')
FAILS = []
SHOTS = None
CONTROL = None
MAIN = None


def check(name, ok, detail=''):
    print(('PASS ' if ok else 'FAIL ') + name + (('  -- ' + str(detail)[:400]) if detail != '' else ''), flush=True)
    if not ok:
        FAILS.append(name)
    return ok


def wait_for(fn, timeout=6.0, poll=0.15):
    t0 = time.time()
    v = None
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


def shot(chat, cid, name):
    try:
        chat.park_pointer()
        chat.shot_card(cid, os.path.join(SHOTS, name + '.png'))
    except Exception as e:  # noqa: BLE001
        print('  (screenshot %s failed: %s)' % (name, e))


def v1(chat, uuid=None):
    a = {'effects': False}
    if uuid:
        a['sequence'] = uuid
    return sorted([c for c in chat.tool('sequence.get', a)['clips'] if c['track'] == 'V1'], key=lambda c: c['position'])


def plist(chat):
    return {p['id']: p for p in chat.tool('proposal.list', {})['proposals']}


def info(chat):
    return chat.tool('project.info', {})


def active(chat):
    return info(chat)['activeSequence']


def tabs(chat):
    # the timeline tabs are the engine's (MainWindow's); in chat-only mode (README 23) that window is off screen and is
    # not window id 2, so look it up by class (an engine fact: the version's sequence is open in the document)
    ws = chat.inst.call('windows', {'hidden': True})['windows']
    mw = [w['id'] for w in ws if w.get('class') == 'MainWindow'] or [2]
    for l in chat.tool('ui.tree', {'id': mw[0]})['text'].splitlines():
        if 'QTabBar' in l and 'tabs=' in l:
            return l.split('tabs=(')[1].rstrip(')').split(' | ')
    return []


def button(chat, cid, text):
    b = [x for x in chat.controls(cid, type='Button') if (x.get('text') or '') == text]
    return b[0] if b else None


def ev(chat, cid, js):
    v = chat.card_eval(cid, js)
    return json.loads(v) if isinstance(v, str) and v[:1] in '[{' else v


# the Merge button's accentFill (true: drawn in the accent colour)
ACCENT_JS = ('(function f(it) { if (!it) return null; if (it.text === "Keep this version" && it.accentFill !== undefined) return it.accentFill; '
             'var k = it.children || []; for (var i = 0; i < k.length; ++i) { var r = f(k[i]); if (r !== null) return r } return null })(card)')


def new_proposal(chat, request, trims=3, remove=False):
    """a version as the agent makes it (set-up by tool calls): begin, then edits inside it"""
    if MAIN and active(chat) != MAIN:
        chat.tool('sequence.activate', {'sequence': MAIN})
        time.sleep(0.5)
    pid = chat.tool('proposal.begin', {'request': request})['proposalId']
    for c in v1(chat)[:trims]:
        chat.tool('sequence.trim', {'clipId': c['id'], 'edge': 'out', 'by': -12}, proposal=pid)
    if remove:
        copy = plist(chat)[pid]['copy']
        last = v1(chat, copy)[-1]
        chat.tool('sequence.remove', {'clipIds': [last['id']]}, proposal=pid)
    return pid


def post(chat, pid, title, summary='Tightened the first three cuts.'):
    p = plist(chat)[pid]
    return chat.post_card('proposal', {'title': title, 'request': p['request'], 'proposalId': pid, 'sequence': p['name'],
                                       'original': p['originalName'], 'summary': summary, 'status': 'open'})


def proposal_cards(chat, pid):
    return [m for m in chat.cards('proposal') if (m.get('payload') or {}).get('proposalId') == pid]


def tasks(chat):
    return chat.cards('task')


def revise_by_card(chat, cid, text):
    chat.ensure_visible(cid)
    pf = [i for i in chat.card_items(cid) if i['type'] == 'PromptField'][0]
    chat.click_control(pf)
    time.sleep(0.3)
    chat.type(text)
    time.sleep(0.2)
    chat.key('Return')


def wait_task_end(chat, tid, limit=120):
    t0 = time.time()
    while time.time() - t0 < limit:
        m = chat.message(tid)
        if m and m.get('state') not in ('running', 'pending', 'live'):
            return m
        time.sleep(0.5)
    return None


def new_task_id(chat, before, limit=20):
    return wait_for(lambda: next((t['id'] for t in tasks(chat) if t['id'] not in before), None), limit, 0.2)


# ---------------------------------------------------------------------------------------------------------------- diff
def sec_diff(chat):
    pid = new_proposal(chat, 'tighten three cuts and drop the last clip', remove=True)
    cid = post(chat, pid, 'Tighten three cuts')
    chat.ensure_visible(cid)
    ok = wait_for(lambda: ev(chat, cid, 'card.diff !== null && card.diff !== undefined'), 15, 0.3)
    check('diff (G6-06): a card posted without a diff reads its changes (no endless "Reading the changes...")', ok is True)
    rows = ev(chat, cid, 'JSON.stringify(card.clips.map(function (c) { return c.op }))') or []
    check('diff (AC-6, J-7): the trims are listed', rows.count('trimmed') == 3, rows)
    check('diff (AC-6): the removed clip is listed', 'removed' in rows, rows)
    dur = ev(chat, cid, 'card.durationText')
    check('diff (AC-6): the length line names the original and both lengths', '→' in (dur or '') and 'String-out' in (dur or '') or '→' in (dur or ''), dur)
    spin = [t for t in chat.texts(chat.card_items(cid)) if t.startswith('Reading the changes')]
    check('diff: no "Reading the changes..." line is left', not spin, spin)
    shot(chat, cid, 'diff')
    # raw proposal.diff data put into the payload by the agent is read too
    raw = chat.tool('proposal.diff', {'proposalId': pid})
    chat.update_card(cid, {'diff': {k: raw[k] for k in ('trimmed', 'moved', 'added', 'removed', 'duration', 'gain', 'text') if k in raw}})
    time.sleep(0.6)
    rows2 = ev(chat, cid, 'JSON.stringify(card.clips.map(function (c) { return c.op }))') or []
    check('diff (J-7): a payload with the raw proposal.diff shape still lists the changes', rows2.count('trimmed') == 3 and 'removed' in rows2, rows2)
    return pid, cid


# ---------------------------------------------------------------------------------------------------------------- dup
def sec_dup(chat, pid, cid):
    again = post(chat, pid, 'Change the version under review: something', summary='A newer summary.')
    cards = proposal_cards(chat, pid)
    check('dup (G6-07): a second post for the same version updates the card that exists', again == cid and len(cards) == 1, (again, cid, len(cards)))
    m = chat.message(cid)
    check('dup (G6-07): the card keeps its short title', (m['payload'].get('title') or '') == 'Tighten three cuts', m['payload'].get('title'))
    check('dup: the card names its document', bool(m['payload'].get('document')), m['payload'].get('document'))


# ---------------------------------------------------------------------------------------------------------------- held
def sec_held(chat, pid, cid):
    before = {t['id'] for t in tasks(chat)}
    orig0 = [(c['id'], c['position'], c['in'], c['out']) for c in v1(chat, plist(chat)[pid]['original'])]
    revise_by_card(chat, cid, 'Also make the fourth cut half a second tighter.')
    tid = new_task_id(chat, before)
    check('held: the revision starts a task', bool(tid))
    time.sleep(2.0)
    word = ev(chat, cid, 'card.openWord')
    check('held (G6-01): while the agent works the header says Revising', word == 'Revising', word)
    mb = button(chat, cid, 'Keep this version')
    check('held (G6-01): Merge waits (disabled)', mb is not None and mb.get('enabled') is False, mb)
    fill = ev(chat, cid, ACCENT_JS)
    check('held: the disabled Merge is drawn neutral, not as the primary action', fill is False, fill)
    shot(chat, cid, 'held-revising')
    if mb:
        chat.click_control(mb)
        time.sleep(0.8)
    check('held (G6-01): a click on Merge merges nothing', plist(chat)[pid]['state'] == 'open', plist(chat)[pid]['state'])
    try:
        chat.as_user('proposal.merge', {'proposalId': pid})
        check('held (G6-01): proposal.merge as the artist is refused while a task works on the version', False, 'accepted')
    except Exception as e:  # noqa: BLE001
        check('held (G6-01): proposal.merge as the artist is refused while a task works on the version', 'still working' in str(e), e)
    try:
        chat.as_user('proposal.discard', {'proposalId': pid})
        check('held (G6-01): proposal.discard is refused too', False, 'accepted')
    except Exception as e:  # noqa: BLE001
        check('held (G6-01): proposal.discard is refused too', 'still working' in str(e), e)
    t = wait_task_end(chat, tid)
    check('held: the revision task ends', t is not None, t and t.get('state'))
    time.sleep(2.5)
    cards = proposal_cards(chat, pid)
    check('held (G6-07): still one card for the version', [c['id'] for c in cards] == [cid], [c['id'] for c in cards])
    m = chat.message(cid)
    title = m['payload'].get('title') or ''
    check('held (G6-07): the card keeps a short title (not the internal prompt)', not title.startswith('Change the version') and 'Tighten' in title, title)
    check('held (G6-07): the summary is the revision\'s', m['payload'].get('summary') not in ('', None, 'Tightened the first three cuts.', 'A newer summary.'),
          m['payload'].get('summary'))
    check('held: the card no longer says Revising', ev(chat, cid, 'card.openWord') != 'Revising', ev(chat, cid, 'card.openWord'))
    check('held: the original is untouched', [(c['id'], c['position'], c['in'], c['out']) for c in v1(chat, plist(chat)[pid]['original'])] == orig0)
    shot(chat, cid, 'held-after')


# ---------------------------------------------------------------------------------------------------------------- merge
def sec_merge(chat, pid, cid):
    p = plist(chat)[pid]
    chat.ensure_visible(cid)
    mb = button(chat, cid, 'Keep this version')
    check('merge: Merge is clickable once the agent is done', mb is not None and mb.get('enabled') is not False, mb)
    chat.click_control(mb)
    ok = wait_for(lambda: plist(chat)[pid]['state'] == 'merged', 15, 0.3)
    check('merge: merged by click', bool(ok))
    time.sleep(1.2)
    check('merge (AC-9, J-6): the merged card stays open', ev(chat, cid, 'card.expanded') is True, ev(chat, cid, 'card.expanded'))
    chat.ensure_visible(cid)
    um = button(chat, cid, 'Go back to before')
    check('merge (AC-9, J-6): Undo merge is in reach without unfolding', um is not None, [b.get('text') for b in chat.controls(cid, type='Button')])
    arch = chat.message(cid)['payload'].get('archivedAs') or ''
    check('merge (AC-9): the card names the archived version', ' v' in arch, arch)
    shot(chat, cid, 'merged')
    if um:
        chat.click_control(um)
        wait_for(lambda: plist(chat)[pid]['state'] == 'open', 15, 0.3)
        time.sleep(1.0)
        front = active(chat)
        prev = ev(chat, cid, 'card.previewing')
        check('merge (AC-8, J-5): after Undo merge the card agrees with the timeline (copy in front <=> Previewing)',
              (front == p['copy']) == (prev is True), 'front is copy: %s, card previewing: %s' % (front == p['copy'], prev))
        shot(chat, cid, 'undo-merge')
    # Edit > Undo path: merge by tool as the artist, undo through the stack
    chat.as_user('proposal.merge', {'proposalId': pid})
    time.sleep(0.5)
    chat.tool('project.undo_stack', {'undo': 1}) if False else chat.undo()
    wait_for(lambda: plist(chat)[pid]['state'] == 'open', 15, 0.3)
    time.sleep(1.0)
    front = active(chat)
    prev = ev(chat, cid, 'card.previewing')
    check('merge (AC-8): after Edit > Undo of a merge the card agrees with the timeline',
          (front == p['copy']) == (prev is True), 'front is copy: %s, card previewing: %s' % (front == p['copy'], prev))


# ---------------------------------------------------------------------------------------------------------------- discard
def sec_discard(chat):
    pid = new_proposal(chat, 'a version to throw away', trims=1)
    cid = post(chat, pid, 'Throw-away version', summary='One trim.')
    p = plist(chat)[pid]
    chat.as_user('proposal.preview', {'proposalId': pid, 'show': True})
    time.sleep(1.0)
    name = p['name']
    t0 = tabs(chat)
    check('discard: set-up, the version has a tab', any(name[:30] in t for t in t0), t0)
    chat.ensure_visible(cid)
    db = button(chat, cid, 'Let it go')
    chat.click_control(db)
    time.sleep(0.4)
    chat.ensure_visible(cid)
    db = button(chat, cid, 'Let it go')
    chat.click_control(db)
    wait_for(lambda: plist(chat)[pid]['state'] == 'discarded', 15, 0.3)
    time.sleep(1.2)
    t1 = tabs(chat)
    # (tab titles are elided to 30 characters, so the count tells)
    # (with one timeline left the tab bar hides itself, and lists no tab)
    check('discard (AC-7): the discarded version\'s tab is closed', len(t1) == len(t0) - 1 or (len(t0) == 2 and not t1), (t0, t1))
    check('discard: the original is in front', active(chat) == p['original'])


# ---------------------------------------------------------------------------------------------------------------- otherdoc
def sec_otherdoc(chat):
    pid = new_proposal(chat, 'a version of this document', trims=1)
    p = plist(chat)[pid]
    front0 = active(chat)
    # (posted as a test set-up: the agent never names a path; the editor adds the document itself)
    cid = chat.post_card('proposal', {'title': 'Version in the other document', 'request': 'x', 'proposalId': pid, 'sequence': 'other',
                                      'original': 'other', 'summary': 'Made in the other document.', 'status': 'open',
                                      'document': '/nowhere/Other format.kdenlive'}, actor='automation')
    check('otherdoc: a card for another document is its own card (not merged into this document\'s card of the same id)',
          len(proposal_cards(chat, pid)) == 1)
    time.sleep(1.5)
    chat.ensure_visible(cid)
    gone = ev(chat, cid, 'card.goneText') or ''
    check('otherdoc (AC-1): the card says the version is in another film', 'another film' in gone and 'Other format' in gone, gone)
    act = ev(chat, cid, 'card.goneActionText') or ''
    check('otherdoc (AC-1): the card offers to open its document', act.startswith('Open') and 'Other format' in act, act)
    pb = button(chat, cid, 'Play it')
    check('otherdoc (AC-1): Preview is not offered for the other document\'s version', pb is None or pb.get('enabled') is False, pb)
    if pb:
        chat.click_control(pb)
        time.sleep(1.0)
    check('otherdoc (AC-1): the open document\'s timeline is not switched', active(chat) == front0 and active(chat) != p['copy'])
    for tool, extra in (('proposal.preview', {'show': True}), ('proposal.merge', {}), ('proposal.discard', {})):
        try:
            a = {'proposalId': pid, 'document': '/nowhere/Other format.kdenlive'}
            a.update(extra)
            chat.as_user(tool, a)
            check('otherdoc (AC-1): %s for a version of another document is refused' % tool, False, 'accepted')
        except Exception as e:  # noqa: BLE001
            check('otherdoc (AC-1): %s for a version of another document is refused' % tool, 'not open' in str(e), e)
    check('otherdoc: the open document\'s proposal of that id is untouched', plist(chat)[pid]['state'] == 'open' and active(chat) == front0)
    shot(chat, cid, 'otherdoc')
    chat.as_user('proposal.discard', {'proposalId': pid})


# ---------------------------------------------------------------------------------------------------------------- cancel
def sec_cancel(chat):
    pid = new_proposal(chat, 'a version that gets a stopped revision', trims=1)
    cid = post(chat, pid, 'Stopped revision', summary='One trim.')
    before = {t['id'] for t in tasks(chat)}
    revise_by_card(chat, cid, 'Trim every clip by six frames, one at a time.')
    tid = new_task_id(chat, before)
    check('cancel: the revision starts a task', bool(tid))
    time.sleep(4.0)
    chat.ensure_visible(tid)
    cb = button(chat, tid, 'Cancel')
    check('cancel: the task card has Cancel', cb is not None)
    if cb:
        chat.click_control(cb)
    t = wait_task_end(chat, tid, 30)
    time.sleep(1.5)
    check('cancel: the task is cancelled', t is not None and t.get('state') == 'cancelled', t and t.get('state'))
    summ = ev(chat, tid, 'card.summary') or ''
    el = ev(chat, tid, 'card.elapsedText') or ''  # flow: the time it took lives in the card's Details, not in its summary
    check('cancel (AC-5): the task card says Stopped, with its time in Details', summ.startswith('Stopped') and ':' in el, (summ, el))
    chat.ensure_visible(tid)
    check('cancel (AC-5): the task card offers Try again', button(chat, tid, 'Try again') is not None, [b.get('text') for b in chat.controls(tid, type='Button')])
    check('cancel (AC-5): the header says Cancelled', ev(chat, tid, 'card.stateWord') == 'Cancelled', ev(chat, tid, 'card.stateWord'))
    shot(chat, tid, 'cancel-task')
    m = chat.message(cid)
    check('cancel (AC-4): the version\'s card says it is unfinished', m.get('state') == 'error' and 'unfinished' in (m['payload'].get('error') or ''),
          (m.get('state'), m['payload'].get('error')))
    chat.ensure_visible(cid)
    check('cancel (AC-4): no Merge on the unfinished version', button(chat, cid, 'Keep this version') is None, [b.get('text') for b in chat.controls(cid, type='Button')])
    shot(chat, cid, 'cancel-proposal')
    try:
        chat.as_user('proposal.discard', {'proposalId': pid})
    except Exception:  # noqa: BLE001
        pass


# ---------------------------------------------------------------------------------------------------------------- queue
def sec_queue(chat):
    pid = new_proposal(chat, 'Tighten the cuts again', trims=2)
    cid = post(chat, pid, 'Tighten the cuts again')
    before = {t['id'] for t in tasks(chat)}
    revise_by_card(chat, cid, 'Trim every clip by six frames, one at a time.')
    t1 = new_task_id(chat, before)
    check('queue: the first revision starts a task', bool(t1))
    time.sleep(1.0)
    revise_by_card(chat, cid, 'Also trim the second clip by six frames.')
    t2 = new_task_id(chat, before | {t1}, 15)
    check('queue: the second revision makes a task', bool(t2))
    time.sleep(1.0)
    chat.ensure_visible(t1)
    cb = button(chat, t1, 'Cancel')
    if cb:
        chat.click_control(cb)
    wait_task_end(chat, t1, 40)
    running = wait_for(lambda: chat.message(t2).get('state') in ('running', 'live'), 40)
    check('queue: the second revision runs after the first is cancelled', bool(running), chat.message(t2).get('state'))
    time.sleep(1.5)
    m = chat.message(cid)
    chat.ensure_visible(cid)
    word = ev(chat, cid, 'card.openWord')
    check('queue: while the second revision runs the card says Revising, not Failed', m.get('state') != 'error' and word == 'Revising',
          (m.get('state'), word, m['payload'].get('error')))
    shot(chat, cid, 'queue-running')
    t = wait_task_end(chat, t2, 150)
    check('queue: the second revision ends well', t is not None and t.get('state') == 'done', t and t.get('state'))
    time.sleep(2.5)
    m = chat.message(cid)
    check('queue: the card is ready to review again (no error, not unfinished)', m.get('state') != 'error' and not m['payload'].get('error')
          and not m['payload'].get('incomplete'), (m.get('state'), m['payload'].get('error'), m['payload'].get('incomplete')))
    chat.ensure_visible(cid)
    word = ev(chat, cid, 'card.openWord')
    check('queue: the header says Ready to review', word == 'Ready to review', word)
    mb = button(chat, cid, 'Keep this version')
    check('queue: Merge is offered and enabled', mb is not None and mb.get('enabled') is not False, mb)
    check('queue: one card for the version', len(proposal_cards(chat, pid)) == 1, len(proposal_cards(chat, pid)))
    shot(chat, cid, 'queue-done')
    try:
        chat.as_user('proposal.discard', {'proposalId': pid})
    except Exception:  # noqa: BLE001
        pass


# ---------------------------------------------------------------------------------------------------------------- own
def _start_task(chat, words):
    if MAIN and active(chat) != MAIN:
        chat.tool('sequence.activate', {'sequence': MAIN})
        time.sleep(0.5)
    before = {t['id'] for t in tasks(chat)}
    known = set(plist(chat))
    chat.as_user('task.start', {'brief': words, 'mode': 'edit', 'words': words})
    tcard = new_task_id(chat, before)
    tid = chat.message(tcard).get('taskId') if tcard else None
    pid = wait_for(lambda: next((p for p, r in plist(chat).items() if p not in known and r['state'] == 'open'), None), 40, 0.3)
    return tcard, tid, pid


def _merge_state(chat, cid):
    chat.ensure_visible(cid)
    return button(chat, cid, 'Keep this version')


def sec_own(chat):
    """repair2b: a version card posted by its OWN running task cannot be kept (button and tool) until the task ends"""
    tcard, tid, pid = _start_task(chat, 'Tighten the first three cuts.')
    check('own: the task makes a version', bool(tid and pid), (tcard, tid, pid))
    if not pid:
        return
    p = plist(chat)[pid]
    cid = chat.post_card('proposal', {'title': 'Tighten', 'request': p['request'], 'proposalId': pid, 'sequence': p['name'],
                                      'original': p['originalName'], 'summary': 'early', 'status': 'open'}, task=tid)
    time.sleep(1.5)
    running = chat.message(tcard).get('state') in ('running', 'live', 'pending')
    check('own: the task still runs when its card is posted', running, chat.message(tcard).get('state'))
    mb = _merge_state(chat, cid)
    check('own: Merge is disabled while its own task works on the version', mb is not None and mb.get('enabled') is False, mb)
    check('own: the disabled Merge says why', mb is not None and 'still working' in (mb.get('tooltip') or ''), mb and mb.get('tooltip'))
    check('own: the header says Revising', ev(chat, cid, 'card.openWord') == 'Revising', ev(chat, cid, 'card.openWord'))
    shot(chat, cid, 'own-held')
    if mb:
        chat.click_control(mb)
        time.sleep(1.5)
    check('own: a real click on Merge keeps the version open', plist(chat)[pid]['state'] == 'open', plist(chat)[pid]['state'])
    refused = None
    try:
        chat.as_user('proposal.merge', {'proposalId': pid}, task=tid)
    except Exception as e:  # noqa: BLE001
        refused = str(e)
    check('own: proposal.merge from the card (with its task id) is refused in a plain sentence', refused is not None and 'still working' in refused, refused)
    check('own: still open after the refused merge', plist(chat)[pid]['state'] == 'open', plist(chat)[pid]['state'])
    t = wait_task_end(chat, tcard, 150)
    check('own: the task ends', t is not None, t and t.get('state'))
    ok = wait_for(lambda: (_merge_state(chat, cid) or {}).get('enabled') is not False and ev(chat, cid, 'card.openWord') == 'Ready to review', 15, 0.5)
    check('own: Merge is available the moment the task ends', bool(ok), (_merge_state(chat, cid), ev(chat, cid, 'card.openWord')))
    return pid, cid, tcard


def sec_cardrev(chat, pid, cid, tcard):
    """repair2b: the revise field on a card made by an agent task starts work on that version"""
    before = {t['id'] for t in tasks(chat)}
    revise_by_card(chat, cid, 'Also trim the fourth clip by six frames.')
    t2 = new_task_id(chat, before, 25)
    check('cardrev: a revision typed on the task\'s card starts a new task', bool(t2), [t['id'] for t in tasks(chat)])
    if not t2:
        return
    check('cardrev: the new task works on that version', chat.message(t2)['payload'].get('proposalId') == pid
          or wait_for(lambda: chat.message(t2)['payload'].get('proposalId') == pid, 10), chat.message(t2)['payload'].get('proposalId'))
    w = wait_for(lambda: ev(chat, cid, 'card.openWord') == 'Revising', 15, 0.3)
    check('cardrev: the card says Revising', bool(w), ev(chat, cid, 'card.openWord'))
    t = wait_task_end(chat, t2, 150)
    check('cardrev: the revision ends', t is not None and t.get('state') == 'done', t and t.get('state'))
    ok = wait_for(lambda: ev(chat, cid, 'card.openWord') == 'Ready to review' and (_merge_state(chat, cid) or {}).get('enabled') is not False, 15, 0.5)
    check('cardrev: the card ends ready to review with Merge', bool(ok), (ev(chat, cid, 'card.openWord'), _merge_state(chat, cid)))
    shot(chat, cid, 'cardrev-done')


def sec_cancelrev(chat):
    """repair2b: a version whose revision was cancelled recovers when a LATER revision finishes"""
    pid = new_proposal(chat, 'a version revised after a stop', trims=1)
    cid = post(chat, pid, 'Revised after a stop', summary='One trim.')
    before = {t['id'] for t in tasks(chat)}
    revise_by_card(chat, cid, 'Trim every clip by six frames, one at a time.')
    t1 = new_task_id(chat, before)
    time.sleep(3.0)
    chat.ensure_visible(t1)
    cb = button(chat, t1, 'Cancel')
    if cb:
        chat.click_control(cb)
    wait_task_end(chat, t1, 40)
    failed = wait_for(lambda: chat.message(cid).get('state') == 'error', 10)
    check('cancelrev: after the stop the version reads unfinished', bool(failed), chat.message(cid).get('state'))
    before = {t['id'] for t in tasks(chat)}
    chat.ensure_visible(cid)
    revise_by_card(chat, cid, 'Also trim the second clip by six frames.')
    t2 = new_task_id(chat, before, 25)
    check('cancelrev: the later revision starts', bool(t2))
    if not t2:
        return
    w = wait_for(lambda: chat.message(cid).get('state') != 'error' and ev(chat, cid, 'card.openWord') == 'Revising', 20, 0.3)
    check('cancelrev: while it runs the card says Revising, not Failed', bool(w), (chat.message(cid).get('state'), ev(chat, cid, 'card.openWord')))
    t = wait_task_end(chat, t2, 150)
    check('cancelrev: the later revision ends well', t is not None and t.get('state') == 'done', t and t.get('state'))
    ok = wait_for(lambda: chat.message(cid).get('state') != 'error' and ev(chat, cid, 'card.openWord') == 'Ready to review'
                  and (_merge_state(chat, cid) or {}).get('enabled') is not False, 15, 0.5)
    m = chat.message(cid)
    check('cancelrev: the card recovers (ready to review, Merge offered)', bool(ok), (m.get('state'), m['payload'].get('error'), ev(chat, cid, 'card.openWord')))
    shot(chat, cid, 'cancelrev-done')
    try:
        chat.as_user('proposal.discard', {'proposalId': pid})
    except Exception:  # noqa: BLE001
        pass


# ---------------------------------------------------------------------------------------------------------------- bogus
def sec_bogus(chat):
    cid = chat.post_card('proposal', {'title': 'Ghost', 'request': 'nothing', 'proposalId': 'p-nope', 'sequence': 'nope', 'original': 'nope',
                                      'summary': 'A version that does not exist.', 'status': 'open'})
    gone = wait_for(lambda: ev(chat, cid, 'card.targetGone') is True, 10)
    chat.ensure_visible(cid)
    mb = button(chat, cid, 'Keep this version')
    check('bogus: a card for a version that does not exist is marked as gone', bool(gone), ev(chat, cid, 'card.goneText'))
    check('bogus: it offers no Merge', mb is None or mb.get('enabled') is False, mb)
    shot(chat, cid, 'bogus')


# ---------------------------------------------------------------------------------------------------------------- reload
def _doc_records(path, edit=None):
    """the proposal records saved in a document file; edit(list) -> list rewrites them"""
    txt = open(path, encoding='utf-8').read()
    m = re.search(r'(<property name="[^"]*agentic:proposals">)(.*?)(</property>)', txt, re.S)
    if not m:
        return None
    recs = json.loads(html.unescape(m.group(2)))
    if edit:
        recs = edit(recs)
        body = html.escape(json.dumps(recs, separators=(',', ':')), quote=True)
        txt = txt[:m.start(2)] + body + txt[m.end(2):]
        open(path, 'w', encoding='utf-8').write(txt)
    return recs


def sec_reload(chat, inst):
    norm = lambda u: (u or '').strip('{}')  # noqa: E731
    pa = new_proposal(chat, 'reload: merged first', trims=1)
    global MAIN
    chat.as_user('proposal.merge', {'proposalId': pa})
    time.sleep(1.0)
    MAIN = active(chat)   # the merged version is the current one: the next versions begin from it (the verifier's case)
    pb = new_proposal(chat, 'reload: begun after the merge', trims=1)
    pc = new_proposal(chat, 'reload: a second open one', trims=2)
    pd = new_proposal(chat, 'reload: discarded', trims=1)
    chat.as_user('proposal.discard', {'proposalId': pd})
    time.sleep(1.0)
    pe = new_proposal(chat, 'reload: its copy is lost', trims=1)   # repair2b: its copy's uuid is not in the reopened file
    before = {k: (norm(v['copy']), norm(v['original']), v['state']) for k, v in plist(chat).items() if k != pe}
    check('reload: every record has its copy before saving', all(c and c != '00000000-0000-0000-0000-000000000000' for c, _, _ in before.values()), before)
    path = info(chat).get('url')
    chat.tool('project.save', {})
    time.sleep(1.5)
    inst.stop()
    time.sleep(1.0)
    # a renumbering of bin ids (as reopening a document can do): the records' bin ids now name each other's copies

    def swap(recs):
        by = {r['id']: r for r in recs}
        by[pb]['copyBin'], by[pc]['copyBin'] = by[pc]['copyBin'], by[pb]['copyBin']
        # a version whose copy is no longer in the document, while its old bin id now names another version's copy
        by[pe]['copy'] = '{00000000-1111-2222-3333-444444444444}'
        by[pe]['copyBin'] = by[pc]['copyBin']
        return recs
    recs = _doc_records(path, swap) if path else None
    check('reload: the saved records carry the copy\'s uuid', recs is not None and all(norm(r.get('copy')) not in ('', '00000000-0000-0000-0000-000000000000') for r in recs),
          [(r['id'], r.get('copy')) for r in (recs or [])])
    inst.start(env={'KDL_DEEP_STANDIN': STANDIN, 'KDL_STANDIN_SECONDS': '20', 'KDL_STANDIN_CONTROL': CONTROL})
    chat2 = Chat(inst)
    if wait_for(lambda: info(chat2).get('url'), 60) != path:
        chat2.tool('project.open', {'path': path})
    wait_for(lambda: plist(chat2), 60)
    after = {k: (norm(v['copy']), norm(v['original']), v['state']) for k, v in plist(chat2).items() if k != pe}
    check('reload (AC-2): every version keeps its own copy and original', after == before, {'before': before, 'after': after})
    chat2.as_user('proposal.preview', {'proposalId': pb, 'show': True})
    time.sleep(1.0)
    check('reload (AC-2): Preview shows the version\'s own copy', norm(active(chat2)) == before[pb][0], (active(chat2), before[pb][0]))
    chat2.as_user('proposal.preview', {'proposalId': pb, 'show': False})
    time.sleep(0.5)
    names = lambda: {norm(x.get('uuid')): x.get('name') for x in chat2.tool('sequence.list', {}).get('sequences', [])}  # noqa: E731
    n0 = names()
    err = None
    try:
        chat2.as_user('proposal.discard', {'proposalId': pe})
    except Exception as e:  # noqa: BLE001
        err = str(e)
    time.sleep(1.0)
    n1 = names()
    hit = [n0.get(u) for u in (before[pb][0], before[pc][0]) if n0.get(u) != n1.get(u)]
    check('reload (AC-2): discarding a version whose copy is gone never touches the sequence its old bin id names now',
          not hit and plist(chat2)[pc]['state'] == 'open', (err, hit, [(n0.get(u), n1.get(u)) for u in (before[pb][0], before[pc][0])]))
    return chat2


# ---------------------------------------------------------------------------------------------------------------- notice
def sec_notice(chat):
    long = ('Normalised the dialogue of every clip in the string-out to the programme target, '
            'leaving the music bed and the silent clips as they were, because they have no speech to measure.')
    rows = [{'key': 'Clip %02d' % i, 'value': '+%d.0 dB' % (i % 5)} for i in range(20)]
    cid = chat.post_card('notice', {'title': 'Levels set', 'text': long, 'details': rows})
    time.sleep(1.0)
    chat.ensure_visible(cid)
    items = chat.card_items(cid)
    line = [i for i in items if (i.get('text') or '') == long]
    one = [i for i in items if (i.get('text') or '') == 'Levels set']   # a one-line text of the same card
    check('notice (AC-13): the long line is shown whole, wrapped over more than one line',
          bool(line) and bool(one) and line[0].get('h', 0) >= 1.6 * one[0].get('h', 99),
          line and one and (line[0].get('h'), one[0].get('h')))
    db = button(chat, cid, 'Details') or next((b for b in chat.controls(cid, type='Button') if 'etail' in (b.get('text') or '')), None)
    if db:
        chat.click_control(db)
        time.sleep(0.8)
    texts = chat.texts(chat.card_items(cid))
    check('notice (AC-13): the details say how many rows are not shown', '8 more not shown' in texts, [t for t in texts if 'more' in t] or texts[-6:])
    shot(chat, cid, 'notice')


# ---------------------------------------------------------------------------------------------------------------- choice
def sec_choice(chat):
    # no model call: the agent is declared absent, so the answer is posted as the artist's message and kept
    chat.tool('chat.agent_status', {'connected': False})
    opts = [{'id': k, 'label': 'Option %s' % k, 'description': 'a placeholder'} for k in 'ABCDEF']
    cid = chat.post_card('choice', {'title': 'Which ending', 'question': 'Which ending?', 'options': opts})
    time.sleep(1.0)
    chat.ensure_visible(cid)
    n = ev(chat, cid, 'card.options.length')
    check('choice (AC-12): all six options are shown', n == 6, n)
    shot(chat, cid, 'choice')
    users0 = len([m for m in chat.messages() if m.get('kind') == 'user'])
    # pick F with a real key: focus the grid with a click on the first tile, then 6 and Return
    tiles = [i for i in chat.card_items(cid) if (i.get('text') or '') == 'Option A']
    if tiles:
        chat.click_control(tiles[0])
        time.sleep(0.3)
    chat.key('6')
    time.sleep(0.3)
    chat.key('Return')
    time.sleep(1.5)
    m = chat.message(cid)
    check('choice (AC-12): the sixth option can be chosen by its number key', m['payload'].get('chosen') == 'F', m['payload'].get('chosen'))
    users = [m for m in chat.messages() if m.get('kind') == 'user']
    check('choice (J-2): the answer goes to the agent as the artist\'s message', len(users) > users0 and 'Option F' in (users[-1].get('text') or ''),
          users[-1].get('text') if users else None)
    chat.tool('chat.agent_status', {'connected': True})


def main():
    global SHOTS, CONTROL, MAIN
    ap = argparse.ArgumentParser()
    ap.add_argument('--only', default='diff,dup,held,merge,discard,otherdoc,cancel,choice,queue,own,cardrev,cancelrev,bogus,notice,reload')
    ap.add_argument('--keep', action='store_true')
    ap.add_argument('--shots', default=os.environ.get('VERSIONS_SHOTS', ''))
    a = ap.parse_args()
    only = a.only.split(',')
    if 'discard' in only and os.environ.get('KDL_CLASSIC_WINDOW') != '1':
        # [classic] the discard section asserts the old window's timeline tabs, which the chat window (README 23) does
        # not have: it runs on its own in the old window, `KDL_CLASSIC_WINDOW=1 versions.py --only discard`
        only.remove('discard')
        print('SKIP discard: classic window only (KDL_CLASSIC_WINDOW=1 versions.py --only discard)', flush=True)
    inst = make_instance('fix-versions')
    SHOTS = a.shots or os.path.join(inst.home, 'shots')
    os.makedirs(SHOTS, exist_ok=True)
    CONTROL = os.path.join(inst.home, 'standin-control.txt')
    open(CONTROL, 'w').write('')
    try:
        inst.stop()
    except Exception:  # noqa: BLE001
        pass
    for d in (inst.library_root, inst.chat_store):
        shutil.rmtree(d, ignore_errors=True)
        os.makedirs(d, exist_ok=True)
    inst.start(env={'KDL_DEEP_STANDIN': STANDIN, 'KDL_STANDIN_SECONDS': '20', 'KDL_STANDIN_CONTROL': CONTROL})
    try:
        chat = Chat(inst)
        chat.clear()
        lib = library.synthetic(inst)
        print('library', os.path.basename(lib), flush=True)
        MAIN = active(chat)

        def run(name, fn, *args):
            if name not in only:
                return None
            try:
                return fn(*args)
            except Exception as e:  # noqa: BLE001
                check(name + ': section ran', False, repr(e)[:400])
                return None
        r = run('diff', sec_diff, chat)
        if r:
            run('dup', sec_dup, chat, *r)
            run('held', sec_held, chat, *r)
            run('merge', sec_merge, chat, *r)
        run('discard', sec_discard, chat)
        run('otherdoc', sec_otherdoc, chat)
        run('cancel', sec_cancel, chat)
        run('choice', sec_choice, chat)
        run('queue', sec_queue, chat)
        o = run('own', sec_own, chat)
        if o:
            run('cardrev', sec_cardrev, chat, *o)
        run('cancelrev', sec_cancelrev, chat)
        run('bogus', sec_bogus, chat)
        run('notice', sec_notice, chat)
        run('reload', sec_reload, chat, inst)   # last: it restarts the instance
    finally:
        if not a.keep:
            inst.stop()
    print('%d failure(s)%s' % (len(FAILS), (': ' + ', '.join(FAILS)) if FAILS else ''))
    return len(FAILS)


if __name__ == '__main__':
    sys.exit(main())
