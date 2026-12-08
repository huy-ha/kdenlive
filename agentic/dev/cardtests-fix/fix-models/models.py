#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""Choosing the model from the chat (README 9.10): "use Fable for colour", "use the fastest model for chatting", "grade
this with Opus". No paid call: the editor is the scripted stand-in (it receives the command line the runtime builds), the
chat's command line is read with agent.debug (nextChatArgs, spareArgs), and claude-fable-5-2 never runs (it is only
stored and shown; every process started here gets another model).

Checks (PASS / FAIL lines; exit code = failures), on a fresh hidden instance:
  wiring    tools registered; the chat role offers them; the chat prompt routes model words to them
  card      app.models posts a models card drawn by ModelsCard (a name per role and model), with plain names only
  guard     the chat agent cannot change a model the artist's words do not name (refused, traced, nothing stored)
  standing  "use Fable for colour from now on" stores colourModel, refreshes the card, says the limit per request
  click     the artist's click on the card stores a choice (Haiku for colour, Sonnet for editing) and the card shows it;
            its height does not change when the result arrives or when the chat turns busy
  colour    a colour request runs with the colour model; an editing request with the editing model (stand-in's --model)
  once      "do this one with Opus" runs that task with Opus and the next one with the standing choice again
  argguard  task.start's model argument with words that name no model is ignored and traced
  chat      "use the fastest model for chatting" makes the next chat process Haiku (its command line), without restart
  details   the task card carries the choice for Details only (never in its title, status, summary or outcome)
  trace     agent.model_choice for standing and once choices
  env       KDL_EDITOR_MODEL in the environment wins over the stored choice, and the card says the row is set

  KDL_BUILD=<build dir> python models.py [--keep] [--shot PATH]
"""
import argparse
import json
import os
import re
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
TREE = os.path.abspath(os.path.join(HERE, '..', '..', '..', '..'))
KIT = os.environ.get('CARDTESTS_KIT', os.path.join(os.path.dirname(TREE), 'mac-perf', 'agentic', 'dev', 'cardtests'))
os.environ.setdefault('KDL_BUILD', os.path.join(os.path.dirname(TREE), '_build', os.path.basename(TREE)))
sys.path.insert(0, KIT)
from common.instance import Instance, scratch_dir, read_settings  # noqa: E402
import common.instance as kit_instance  # noqa: E402
kit_instance.RUN_DEV = os.path.join(TREE, 'agentic', 'run-dev.sh')     # this tree's launcher and colour engine (not the kit's tree)
from common.cards import Chat  # noqa: E402
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import chatwin  # noqa: E402,F401  (card queries bring the card into view first)

STANDIN = os.path.join(TREE, 'agentic', 'dev', 'agenttests', 'standin_editor.py')
FAILS = []
PASSES = []


def check(name, ok, detail=''):
    print(('PASS ' if ok else 'FAIL ') + name + (('  -- ' + str(detail)) if detail else ''), flush=True)
    (PASSES if ok else FAILS).append(name)


def wait_for(fn, timeout=8.0, poll=0.15):
    t0 = time.time()
    v = None
    while time.time() - t0 < timeout:
        try:
            v = fn()
        except Exception:  # noqa: BLE001
            v = None
        if v:
            return v
        time.sleep(poll)
    return v


def make_instance(name):
    build = os.path.basename(os.environ['KDL_BUILD'].rstrip('/'))
    inst = Instance(name, scratch=os.path.join(os.path.dirname(scratch_dir(name)), '%s-%s' % (name, build), 'inst'))
    inst.instance = name
    inst.name = '%s-%s' % (os.path.basename(inst.build.rstrip('/')), name)
    inst.socket = '/tmp/kdl-%s.sock' % inst.name
    inst.rundir = '/tmp/kdl-%s' % inst.name
    inst.config = 'kdenlive-fork-%s-%src' % (build, name)
    inst.settings_path = os.path.expanduser('~/Library/Preferences/' + inst.config)
    return inst


def evd(e):
    for k in ('data', 'payload', 'args'):
        if isinstance(e.get(k), dict):
            return e[k]
    return e


def model_arg(args):
    args = list(args or [])
    return args[args.index('--model') + 1] if '--model' in args else None


def stored(inst, key):
    return read_settings(inst.settings_path).get('agentic', {}).get(key)


def run_task(chat, words, mode='check', **extra):
    """task.start as the chat agent would (the artist's words given explicitly), then the editor's command line"""
    a = {'brief': words, 'mode': mode, 'words': words}
    a.update(extra)
    r = chat.tool('task.start', a)
    tid = r['id']
    args = wait_for(lambda: (lambda d: d.get('editorArgs') if d.get('running') == tid and d.get('editorArgs') else None)(chat.tool('agent.debug', {})), timeout=10)
    card = None
    for m in chat.messages():
        if m.get('card') == 'task' and m.get('taskId') == tid:
            card = m
    done = wait_for(lambda: (lambda t: t if t.get('state') in ('done', 'failed', 'cancelled') else None)(chat.tool('task.status', {'id': tid})), timeout=40)
    card = chat.message(card['id']) if card else None
    return tid, model_arg(args), card, done


def models_card(chat):
    cs = [m for m in chat.messages() if m.get('card') == 'models']
    return cs[-1] if cs else None


def role_of(card, role):
    for r in (card or {}).get('payload', {}).get('roles', []):
        if r.get('role') == role:
            return r
    return {}


def refused(chat, args, actor='agent'):
    try:
        chat.tool('app.choose_model', args, actor=actor)
        return False
    except Exception:  # noqa: BLE001
        return True


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--keep', action='store_true', help='leave the instance running')
    ap.add_argument('--shot', default='', help='save a picture of the card here')
    a = ap.parse_args()

    # ---- wiring (static)
    prompt = open(os.path.join(TREE, 'src', 'agent', 'prompts', 'chat_system.md')).read()
    check('wiring: the chat prompt routes model words', 'app_choose_model' in prompt and 'app_models' in prompt and 'model set to the model they named' in prompt)
    roles = open(os.path.join(TREE, 'src', 'agent', 'agentroles.cpp')).read().split('chatTools()')[1].split('return t;')[0]
    check('wiring: the chat role offers app.models and app.choose_model', '"app.models"' in roles and '"app.choose_model"' in roles)
    tc = open(os.path.join(TREE, 'src', 'agent', 'qml', 'cards', 'TaskCard.qml')).read()
    i = tc.find('l.push("chosen  " + card.p.modelChoice)')
    d = tc.rfind('Details {', 0, i)
    check('wiring: the task card shows the choice inside Details', i > 0 and d > 0 and tc.find('// footer', d) > i and tc.count('modelChoice') == 2)

    inst = make_instance('model-choice')
    ctl = os.path.join(os.path.dirname(inst.home), 'standin-control')
    open(ctl, 'w').close()
    try:
        inst.stop()
    except Exception:  # noqa: BLE001
        pass
    env = {'KDL_DEEP_STANDIN': STANDIN, 'KDL_STANDIN_SECONDS': '2', 'KDL_STANDIN_CONTROL': ctl, 'KDL_CHAT_MODEL': '', 'KDL_EDITOR_MODEL': '',
           'KDL_COLOUR_MODEL': ''}
    inst.start(env=env, fresh_settings=True, settings={'chatModel': 'claude-sonnet-5-5'})
    chat = Chat(inst, origin='models')
    pid0 = inst.pid()
    try:
        names = chat.tool('app.tools', {}).get('tools', [])
        check('wiring: both tools are registered', 'app.models' in names and 'app.choose_model' in names)

        # ---- card
        r = chat.tool('app.models', {}, actor='agent')
        cid = r['cardId']
        msg = wait_for(lambda: chat.message(cid))
        check('card: a models card is posted', bool(msg) and msg.get('card') == 'models')
        rs = {x['role']: x for x in msg['payload']['roles']}
        check('card: one row per role with plain names', set(rs) == {'chat', 'editing', 'colour'} and rs['chat']['name'] == 'Sonnet 5.5'
              and rs['editing']['name'] == 'Opus 5.5' and rs['colour']['follows'] is True, {k: v['name'] for k, v in rs.items()})
        chat.ensure_visible(cid)
        picks = wait_for(lambda: chat.controls(cid, name='pick-colour-fable'))
        check('card: drawn by ModelsCard (a name per role and model)', bool(picks) and bool(chat.controls(cid, name='pick-chat-haiku'))
              and bool(chat.controls(cid, name='pick-editing-sonnet')))
        shown = json.dumps([msg['payload'].get('title'), msg['payload'].get('budget')] + [m['name'] + m['line'] for m in msg['payload']['models']])
        check('card: no model ids in what the artist reads', not re.search(r'claude-|(haiku|sonnet|opus|fable)-\d', shown), shown)

        # ---- guard
        seq0 = chat.trace_seq()
        check('guard: words naming no model are refused', refused(chat, {'role': 'colour', 'model': 'Fable 5.2', 'words': 'make it warmer'}))
        check('guard: words naming another model are refused', refused(chat, {'role': 'colour', 'model': 'Fable 5.2', 'words': 'use Opus for colour'}))
        check('guard: nothing stored', stored(inst, 'colourModel') is None)
        ev = [e for e in chat.trace(type='policy.refusal', since_seq=seq0) if evd(e).get('rule') == 'model-is-the-artists']
        check('guard: the refusal is traced', len(ev) >= 2, len(ev))

        # ---- standing (words)
        r = chat.tool('app.choose_model', {'role': 'colour', 'model': 'Fable 5.2', 'words': 'use Fable for colour from now on'}, actor='agent')
        check('standing: stored for colour', stored(inst, 'colourModel') == 'claude-fable-5-2' and r.get('name') == 'Fable 5.2', r)
        msg = wait_for(lambda: (lambda m: m if role_of(m, 'colour').get('name') == 'Fable 5.2' else None)(chat.message(cid)))
        check('standing: the card shows it', bool(msg))
        budget = (msg or {}).get('payload', {}).get('budget', '')
        check('standing: the card says the limit per request holds', 'Fable 5.2 costs more' in budget and '$1.50' in budget, budget)
        chat.ensure_visible(cid)
        time.sleep(0.4)
        bl = chat.card_eval(cid, 'card.mcStatus.length ? "" : card.p.budget')
        check('standing: the budget line is on the card', bool(bl) and 'costs more' in bl, bl)
        if a.shot:
            chat.shot_card(cid, a.shot)

        # ---- click (the artist's own click on the card)
        h0 = chat.card_eval(cid, 'card.height')
        chat.click_control(chat.control(cid, name='pick-colour-haiku'))
        ok = wait_for(lambda: stored(inst, 'colourModel') == 'claude-haiku-5-5')
        check('click: Haiku for colour is stored by the artist\'s click', bool(ok), stored(inst, 'colourModel'))
        wait_for(lambda: role_of(chat.message(cid), 'colour').get('name') == 'Haiku 5.5')
        time.sleep(0.4)
        h1 = chat.card_eval(cid, 'card.height')
        check('click: the card keeps its height when the result arrives', h0 == h1, '%s -> %s' % (h0, h1))
        chat.ensure_visible(cid)
        chat.click_control(chat.control(cid, name='pick-editing-sonnet'))
        check('click: Sonnet for editing is stored', bool(wait_for(lambda: stored(inst, 'editorModel') == 'claude-sonnet-5-5')), stored(inst, 'editorModel'))
        chat.tool('chat.set_busy', {'busy': True})
        time.sleep(0.6)
        h2 = chat.card_eval(cid, 'card.height')
        chat.tool('chat.set_busy', {'busy': False})
        check('click: the card keeps its height when the chat turns busy', h2 == h1, '%s -> %s' % (h1, h2))
        evs = chat.trace(type='agent.model_choice', since_seq=seq0)
        check('trace: standing choices traced with the actor', any((e.get('actor') or {}).get('kind') == 'user' for e in evs) and any((e.get('actor') or {}).get('kind') == 'agent' for e in evs),
              [(e.get('actor') or {}).get('kind') for e in evs])

        # ---- colour and editing tasks (the stand-in gets the command line)
        t1, m1, card1, d1 = run_task(chat, 'give me some warmer grade options', mode='options', work='colour')
        check('colour: a colour request runs with the colour model', m1 == 'claude-haiku-5-5', m1)
        t2, m2, card2, d2 = run_task(chat, 'check the second shot for jump cuts')
        check('colour: an editing request runs with the editing model', m2 == 'claude-sonnet-5-5', m2)
        t3, m3, _c3, _d3 = run_task(chat, 'is the colour of shot 3 matching shot 2?')
        check('colour: colour words without work=colour are colour work too', m3 == 'claude-haiku-5-5', m3)

        # ---- once
        t4, m4, card4, d4 = run_task(chat, 'check the ending, do this one with Opus')
        check('once: this request runs with Opus', m4 == 'claude-opus-5-5', m4)
        t5, m5, _c5, _d5 = run_task(chat, 'check the opening')
        check('once: the next request is back on the standing choice', m5 == 'claude-sonnet-5-5', m5)
        check('once: nothing stored by a one-off', stored(inst, 'editorModel') == 'claude-sonnet-5-5')

        # ---- argguard: the chat agent's model argument counts only when the artist named it
        seq1 = chat.trace_seq()
        t6, m6, _c6, _d6 = run_task(chat, 'check the middle', model='Opus 5.5')
        check('argguard: a model the artist did not name is ignored', m6 == 'claude-sonnet-5-5', m6)
        ev = [e for e in chat.trace(type='policy.refusal', since_seq=seq1) if evd(e).get('rule') == 'model-is-the-artists']
        check('argguard: traced', len(ev) == 1, len(ev))

        # ---- negation: a model the artist rules out is never the one that runs; a mere mention is not a choice
        tn1, mn1, _cn1, _dn1 = run_task(chat, "don't use Fable, it costs too much. check the second shot")
        check('negation: "don\'t use Fable" runs the standing choice, not Fable', mn1 == 'claude-sonnet-5-5', mn1)
        tn2, mn2, _cn2, _dn2 = run_task(chat, 'check the cut, not with Haiku please')
        check('negation: "not with Haiku" runs the standing choice', mn2 == 'claude-sonnet-5-5', mn2)
        tn3, mn3, _cn3, _dn3 = run_task(chat, 'would Opus be better at this? check the end')
        check('negation: a mention without a choosing word is not a choice', mn3 == 'claude-sonnet-5-5', mn3)
        tn4, mn4, _cn4, _dn4 = run_task(chat, "check the end, don't use Haiku", model='Haiku 5.5')
        check('negation: the chat agent\'s argument for a ruled-out model is ignored', mn4 == 'claude-sonnet-5-5', mn4)
        check('negation: nothing stored', stored(inst, 'editorModel') == 'claude-sonnet-5-5' and stored(inst, 'colourModel') == 'claude-haiku-5-5')
        check('negation: choose_model refuses a ruled-out model', refused(chat, {'role': 'colour', 'model': 'Fable 5.2', 'words': "don't use Fable for colour, it costs too much"}))
        check('negation: still nothing stored', stored(inst, 'colourModel') == 'claude-haiku-5-5')

        # ---- mixed: a standing choice inside a work request runs this task with it and stores it
        tm, mm, _cm, _dm = run_task(chat, 'make it warmer, and from now on use Opus for colour', work='colour')
        check('mixed: the task runs with Opus', mm == 'claude-opus-5-5', mm)
        check('mixed: the choice is stored for colour', stored(inst, 'colourModel') == 'claude-opus-5-5', stored(inst, 'colourModel'))

        # ---- details
        p4 = (card4 or {}).get('payload', {})
        check('details: the task card carries the choice', p4.get('modelChoice') == 'Opus 5.5 (editing, for this request)', p4.get('modelChoice'))
        p1 = (card1 or {}).get('payload', {})
        check('details: colour work is named in it', (p1.get('modelChoice') or '').startswith('Haiku 5.5 (colour'), p1.get('modelChoice'))
        main_text = json.dumps([p4.get(k) for k in ('status', 'summary', 'outcome', 'subtitle', 'error')])  # title and request are the artist's own words
        check('details: never in the main text', not re.search(r'opus|sonnet|haiku|fable', main_text, re.I), main_text)
        check('details: the stand-in reported the model it ran (Details "model")', 'claude-opus-5-5' in json.dumps(p4.get('models', [])), p4.get('models'))
        evs = chat.trace(type='agent.model_choice', since_seq=seq0)
        check('trace: a once choice is traced with its task', any(evd(e).get('scope') == 'once' and evd(e).get('task') == t4 for e in evs))

        # ---- chat
        chat.tool('app.choose_model', {'role': 'chat', 'model': 'fastest', 'words': 'use the fastest model for chatting'}, actor='agent')
        nxt = model_arg(chat.tool('agent.debug', {}).get('nextChatArgs'))
        check('chat: the next chat process is Haiku', nxt == 'claude-haiku-5-5', nxt)
        sp = wait_for(lambda: model_arg(chat.tool('agent.debug', {}).get('spareArgs')), timeout=6)
        check('chat: the waiting spare was replaced with Haiku (or none waits)', sp in (None, 'claude-haiku-5-5'), sp)
        check('chat: no restart of the editor', inst.pid() == pid0)
        # ---- the chat's own limit when a costlier model chats
        chat.tool('app.choose_model', {'role': 'chat', 'model': 'Opus 5.5'}, actor='user')
        r = chat.tool('app.models', {}, actor='agent')
        msg = wait_for(lambda: chat.message(r['cardId']))
        bl = (msg or {}).get('payload', {}).get('budget', '')
        check('chat budget: the card states the chat limit, not the per-request one', 'the chat' in bl and '$3.00' in bl, bl)
        d = chat.tool('agent.debug', {})
        check('chat: no fable process anywhere', 'fable' not in json.dumps([d.get('chatArgs'), d.get('spareArgs'), d.get('editorArgs'), d.get('editorSpareArgs')]))
    finally:
        inst.stop()

    # ---- env wins (tests)
    if True:
        inst.start(env=dict(env, KDL_EDITOR_MODEL='claude-sonnet-5-5'), settings={'chatModel': 'claude-sonnet-5-5', 'colourModel': 'claude-opus-5-5'})
        chat = Chat(inst, origin='models')
        try:
            t7, m7, _c7, _d7 = run_task(chat, 'some warmer grade options', mode='options', work='colour')
            check('env: KDL_EDITOR_MODEL wins over the stored colour choice', m7 == 'claude-sonnet-5-5', m7)
            r = chat.tool('app.models', {}, actor='agent')
            msg = wait_for(lambda: chat.message(r['cardId']))
            check('env: the card says the row is set for this session', role_of(msg, 'colour').get('fixed') is True and role_of(msg, 'editing').get('fixed') is True)
        finally:
            if not a.keep:
                inst.stop()
    print('%d passed, %d failed' % (len(PASSES), len(FAILS)))
    return len(FAILS)


if __name__ == '__main__':
    sys.exit(main())
