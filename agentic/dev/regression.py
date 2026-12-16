#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""The regression list (src/agent/README.md section 9.10a "The regression list"), run against THIS tree's build.

    KDL_BUILD=<build dir> python agentic/dev/regression.py --out DIR [--only a,b] [--skip a,b] [--jobs 3] [--list]
                                                            [--agent]   (also the agent suite's dev split: real
                                                                         claude-sonnet-5-5 chat + scripted editor, cents)

Every check runs in the chat window (the default, README 23) unless it is marked CLASSIC: those assert old-editor
widgets and run with KDL_CLASSIC_WINDOW=1 explicitly. A socket check gets a fresh hidden instance of its own
(KDL_INSTANCE=rg-<name>, its chat store emptied first), stopped afterwards. Load-sensitive benchmarks (marked ALONE)
run one at a time after the others, and once more alone when they fail. Synthetic media only.
Writes DIR/<name>.log and DIR/summary.json; the exit code is the number of failed checks.
"""
import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
TREE = os.path.abspath(os.path.join(HERE, '..', '..'))
RUN_DEV = os.path.join(TREE, 'agentic', 'run-dev.sh')
PY = os.environ.get('KDL_TEST_PYTHON') or os.path.join(os.path.dirname(TREE), '_venv', 'bin', 'python')
TT = os.path.join(HERE, 'tooltests')
CT = os.path.join(HERE, 'cardtests-fix')
MODELS = {'KDL_CHAT_MODEL': 'claude-sonnet-5-5', 'KDL_EDITOR_MODEL': 'claude-opus-5-5'}
STANDIN = os.path.join(HERE, 'agenttests', 'standin_editor.py')

# name: (kind, script and args, extra env, flags)
#   kind  sock   a fresh instance; the script gets --socket S --out D
#         self   the script manages its own instance / needs none; {out} is replaced
#   flags SERIAL (shares a kit instance with another check: after the parallel ones), CLASSIC (KDL_CLASSIC_WINDOW=1), ALONE (load sensitive: alone, after the others), STANDIN (scripted editor)
CHECKS = {
    # ---- tool checks against an instance
    'chatonly':       ('sock', [os.path.join(TT, 'chatonly.py'), '--no-restart'], {}, ()),
    'dialogguard':    ('sock', [os.path.join(TT, 'dialogguard.py')], {}, ()),
    'duettasks':      ('sock', [os.path.join(TT, 'duettasks.py')], {}, ()),
    'filmmemory':     ('sock', [os.path.join(TT, 'filmmemory.py')], {}, ('STANDIN',)),
    'filmswitch':     ('sock', [os.path.join(TT, 'filmswitch.py')], {}, ()),
    'footagearrival': ('sock', [os.path.join(TT, 'footagearrival.py')], {}, ()),
    'holdprobe':      ('sock', [os.path.join(TT, 'holdprobe.py')], {}, ()),
    'gradestep':      ('sock', [os.path.join(TT, 'gradestep.py')], {}, ()),     # [latency] a plain grade step without the model
    'integration':    ('sock', [os.path.join(TT, 'integration.py')], {}, ()),
    'keepcost':       ('sock', [os.path.join(TT, 'keepcost.py')], {'KDL_KEEP_INTERVAL_MS': '3000', 'KDL_KEEP_IDLE_MS': '1500'}, ()),
    'longtasks':      ('sock', [os.path.join(TT, 'longtasks.py'), '--sink', '{out}/notify-sink.jsonl'],
                       {'KDL_NOTIFY_SINK': '{out}/notify-sink.jsonl', 'KDL_NOTIFY_SHORT': '1'}, ()),
    'lookframes':     ('sock', [os.path.join(TT, 'lookframes.py')], {}, ()),
    'lutcache':       ('sock', [os.path.join(TT, 'lutcache.py')], {}, ()),
    'optioncolor':    ('sock', [os.path.join(TT, 'optioncolor.py')], {}, ()),
    'proposalsafety': ('sock', [os.path.join(TT, 'proposalsafety.py')], {}, ()),
    'scenario':       ('sock', [os.path.join(TT, 'scenario.py')], {}, ()),
    'steadycolour':   ('sock', [os.path.join(TT, 'steadycolour.py')], {}, ()),
    'nightrow':       ('sock', [os.path.join(TT, 'nightrow.py')], {}, ()),
    'words':          ('sock', [os.path.join(TT, 'words.py')], {}, ()),
    'scratchclean':   ('sock', [os.path.join(TT, 'scratchclean.py')],
                       {'KDL_EXPORT_JOBS': '{out}/jobs', 'KDL_EXPORT_ROOT': '{out}/movies', 'KDL_EXPORT_WORK': '{out}/work',
                        'KDL_PRERENDER': '{out}/pre', 'KDL_FILTER_CACHE': '{out}/fc', 'KDL_SCRATCH_BUDGET_GB': '0.15'}, ()),
    'crashkeep':      ('self', [os.path.join(TT, 'crashkeep.py'), '--instance', 'rg-crashkeep', '--out', '{out}'], {}, ()),
    # ---- tool checks without the application
    'duettheme':      ('self', [os.path.join(TT, 'duettheme.py'), '--out', '{out}'], {}, ()),
    'exportclips':    ('self', [os.path.join(TT, 'exportclips.py'), '--out', '{out}'], {}, ()),
    'recipe':         ('self', [os.path.join(TT, 'recipe.py'), '--out', '{out}'], {}, ()),
    'foldcorrect':    ('self', [os.path.join(TT, 'foldcorrect.py'), '--out', '{out}'], {}, ()),
    'nightpipe':      ('self', [os.path.join(TT, 'nightpipe.py'), '--out', '{out}'], {}, ()),
    'slowmo':         ('self', [os.path.join(TT, 'slowmo.py'), '--out', '{out}'], {}, ()),           # [slowmo] README 34
    'qualitychoice':  ('self', [os.path.join(TT, 'qualitychoice.py'), '--out', '{out}'], {}, ()),
    'photomatch':     ('self', [os.path.join(TT, 'photomatch.py'), '--out', '{out}'], {}, ()),
    'exportspeed':    ('self', [os.path.join(TT, 'exportspeed.py'), '--out', '{out}'], {}, ('ALONE',)),
    'filtertitles':   ('self', [os.path.join(TT, 'filtertitles.py'), '--out', '{out}'], {}, ()),
    'lutreuse':       ('self', [os.path.join(TT, 'lutreuse.py'), '--out', '{out}'], {}, ()),
    'launchstill':    ('self', [os.path.join(TT, 'launchstill.py'), '--out', '{out}'], {}, ()),   # [latency] last screen before the engine
    # [perf] stills / sheet of the grading preview (gradepreview) against the export path, held and plain takes
    'perfquick':      ('self', [os.path.join(HERE, '..', 'autoedit', 'perfbench.py'), '--quick', '--out', '{out}'], {}, ('ALONE',)),
    'testroots':      ('self', [os.path.join(TT, 'testroots.py'), '--out', '{out}'], {}, ()),
    'chatwincheck':   ('self', [os.path.join(CT, 'chatwin_check.py')], {}, ()),
    # ---- card checks (real input on synthetic media; each starts its own instance through the kit)
    'audiofix':       ('self', [os.path.join(CT, 'fix-audio', 'audiofix.py')], {}, ()),
    'checksfix':      ('self', [os.path.join(CT, 'fix-checks', 'checksfix.py')], {}, ()),
    'checkschat':     ('self', [os.path.join(CT, 'fix-checks', 'checkschat.py')], {}, ()),
    'colorfix':       ('self', [os.path.join(CT, 'fix-color', 'colorfix.py')], {}, ()),
    'compare':        ('self', [os.path.join(CT, 'fix-compare', 'compare.py')], {}, ()),
    'export':         ('self', [os.path.join(CT, 'fix-export', 'export.py')], {}, ()),
    'planfail':       ('self', [os.path.join(CT, 'fix-export', 'planfail.py')], {}, ()),
    'sharefix':       ('self', [os.path.join(CT, 'fix-export', 'sharefix.py')], {}, ()),
    'foundation':     ('self', [os.path.join(CT, 'fix-foundation', 'foundation.py')], {}, ()),
    'fixlayout':      ('self', [os.path.join(CT, 'fix-layout', 'fixlayout.py')], {}, ()),
    'lookwords':      ('self', [os.path.join(CT, 'fix-lookwords', 'lookwords.py')], {}, ()),
    'models':         ('self', [os.path.join(CT, 'fix-models', 'models.py')], {}, ()),
    'optionsfix':     ('self', [os.path.join(CT, 'fix-options', 'optionsfix.py')], {}, ()),
    'recipecard':     ('self', [os.path.join(CT, 'fix-recipe', 'recipecard.py')], {}, ()),
    'request':        ('self', [os.path.join(CT, 'fix-request', 'request.py')], {}, ()),
    'trimfix':        ('self', [os.path.join(CT, 'fix-trim', 'trimfix.py')], {}, ()),
    'trim2':          ('self', [os.path.join(CT, 'fix-trim2', 't_trim.py')], {}, ()),
    'versions':       ('self', [os.path.join(CT, 'fix-versions', 'versions.py')], {}, ()),
    'versions-discard-classic': ('self', [os.path.join(CT, 'fix-versions', 'versions.py'), '--only', 'discard'], {}, ('CLASSIC', 'SERIAL')),
    'restored_ids':   ('self', [os.path.join(CT, 'fix-versions', 'restored_ids.py')], {}, ('SERIAL',)),
}
# the agent suite's dev split (real chat agent, scripted editor): only with --agent
AGENT = ('sock', [os.path.join(HERE, 'agenttests', 'run.py'), '--split', 'dev'],
         # the deliver probes: a reference picture, exports to name, the background preparation, all in the check's folder
         {'KDL_PICTURES': '{out}/pictures', 'KDL_EXPORT_ROOT': '{out}/movies', 'KDL_PRERENDER': '{out}/pre',
          'KDL_TRASH_DIR': '{out}/trash', 'KDL_EXPORT_JOBS': '{out}/exportjobs'}, ('STANDIN',))


TEST_ROOTS = {'KDL_EXPORT_JOBS': 'exportjobs', 'KDL_EXPORT_ROOT': 'movies', 'KDL_EXPORT_WORK': 'exportwork',
              'KDL_TRASH_DIR': 'trash', 'KDL_PICTURES': 'pictures', 'KDL_PRERENDER': 'prerender',
              'KDL_FILTER_CACHE': 'filterfiles', 'KDL_SCRUB_CACHE': 'scrub', 'KDL_STEADY_CACHE': 'steady',
              'KDL_DOWNLOADS': 'downloads', 'KDL_EXPORT_NO_OPEN': 'opened.txt'}


def instance_env(name, extra, flags, out):
    env = dict(os.environ)
    env.update(MODELS)
    env['KDL_INSTANCE'] = 'rg-' + name
    if 'CLASSIC' in flags:
        env['KDL_CLASSIC_WINDOW'] = '1'
    else:
        env.pop('KDL_CLASSIC_WINDOW', None)
    if 'STANDIN' in flags:
        ctl = os.path.join(out, 'standin-control.txt')
        open(ctl, 'w').close()
        env.update({'KDL_DEEP_STANDIN': STANDIN, 'KDL_STANDIN_SECONDS': '20', 'KDL_STANDIN_CONTROL': ctl})
    # every test instance (socket checks, and the instances card checks start through run-dev.sh) keeps its exports,
    # jobs, trash, pictures, pre-renders and scratch in the check's own folder, never in the filmmaker's folders
    for k, v in TEST_ROOTS.items():
        env[k] = os.path.join(out, 'roots', v)
    env.pop('KDL_REAL_ROOTS', None)
    env['KDL_SCRUB_AUDIO_SINK'] = 'null'     # the scrub player's sound: pulled in real time, never heard from a check
    for k, v in extra.items():
        env[k] = v.replace('{out}', out)
    return env


def run_one(name, spec, root, timeout):
    kind, argv, extra, flags = spec
    out = os.path.join(root, name)
    shutil.rmtree(out, ignore_errors=True)
    os.makedirs(out, exist_ok=True)
    env = instance_env(name, extra, flags, out)
    argv = [a.replace('{out}', out) for a in argv]
    log = open(os.path.join(root, name + '.log'), 'w')
    t0 = time.time()
    sock = None
    try:
        if kind == 'sock':
            build = os.path.basename(os.path.normpath(env['KDL_BUILD']))
            run = '/tmp/kdl-%s-rg-%s' % (build, name)
            sock = run + '.sock'
            subprocess.run([RUN_DEV, 'stop'], env=env, capture_output=True)
            shutil.rmtree(os.path.join(run, 'chat'), ignore_errors=True)
            subprocess.run([RUN_DEV, 'start'], env=env, stdout=log, stderr=subprocess.STDOUT, timeout=120)
            for _ in range(240):
                if os.path.exists(sock):
                    break
                time.sleep(0.5)
            time.sleep(3)
            argv = argv + ['--socket', sock, '--out', out]
        cmd = [PY] + argv
        log.write('$ ' + ' '.join(cmd) + '\n')
        log.flush()
        try:
            rc = subprocess.run(cmd, env=env, stdout=log, stderr=subprocess.STDOUT, timeout=timeout, cwd=TREE).returncode
        except subprocess.TimeoutExpired:
            rc = 124
            log.write('\nTIMEOUT after %d s\n' % timeout)
    finally:
        if kind == 'sock':
            subprocess.run([RUN_DEV, 'stop'], env=env, capture_output=True)
        log.close()
    return {'name': name, 'rc': rc, 'seconds': round(time.time() - t0, 1), 'classic': 'CLASSIC' in flags}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--out', required=True)
    ap.add_argument('--only', default='')
    ap.add_argument('--skip', default='')
    ap.add_argument('--jobs', type=int, default=3)
    ap.add_argument('--timeout', type=int, default=2400)
    ap.add_argument('--agent', action='store_true')
    ap.add_argument('--list', action='store_true')
    ap.add_argument('--skip-long', action='store_true', help='leave out checks marked LONG (realuse soak / cycles)')
    ap.add_argument('--group', default='', help='realuse: only the real-condition checks')
    a = ap.parse_args()
    if not os.environ.get('KDL_BUILD'):
        os.environ['KDL_BUILD'] = os.path.join(os.path.dirname(TREE), '_build', os.path.basename(TREE))
    checks = dict(CHECKS)
    if a.agent:
        checks['agenttests'] = AGENT
    # checks that arrive with merged branches register themselves here when their scripts exist
    extra = {
        'soundtake':  ('self', [os.path.join(TT, 'soundtake.py'), '--out', '{out}'], {}, ()),
        'scrubsound': ('self', [os.path.join(TT, 'scrubsound.py'), '--out', '{out}'], {}, ()),
        'scrubspeed': ('self', [os.path.join(TT, 'scrubspeed.py'), '--out', '{out}'], {}, ('ALONE',)),
        'steadycrop': ('self', [os.path.join(TT, 'steadycrop.py'), '--out', '{out}'], {}, ()),
        'soundcard':  ('self', [os.path.join(CT, 'fix-sound', 'soundcard.py')], {}, ()),
        'cropcard':   ('self', [os.path.join(CT, 'fix-steady', 'cropcard.py')], {}, ()),
        'monitorframes': ('self', [os.path.join(CT, 'fix-shot', 'monitorframes.py')], {}, ()),
        'shotplayer': ('self', [os.path.join(CT, 'fix-shot', 'shotcard.py')], {}, ()),
        'deliver':    ('self', [os.path.join(TT, 'deliver.py'), '--out', '{out}'], {}, ('ALONE',)),
        'sizecard':   ('self', [os.path.join(CT, 'fix-deliver', 'sizecard.py')], {}, ()),
        'steadyrender': ('self', [os.path.join(TT, 'steadyrender.py'), '--out', '{out}', '--skip-speed'], {}, ('ALONE',)),
        'steadyapp':  ('self', [os.path.join(CT, 'fix-steady', 'steadyapp.py')], {}, ()),
        'cutexport':  ('self', [os.path.join(TT, 'cutexport.py'), '--out', '{out}'], {}, ('ALONE',)),
        'rollingsizes': ('self', [os.path.join(TT, 'rollingsizes.py'), '--out', '{out}'], {}, ()),
        'cuttime':    ('self', [os.path.join(TT, 'cuttime.py'), '--out', '{out}'], {}, ('ALONE',)),
        'sizewords':  ('self', [os.path.join(TT, 'sizewords.py'), '--out', '{out}'], {}, ()),
        'logtimes':   ('self', [os.path.join(TT, 'logtimes.py'), '--out', '{out}'], {}, ()),
        # ---- realuse: real conditions (an empty or stock profile, the filmmaker's stores, start / quit / kill, film
        #      switching with every periodic job on). LONG ones are skipped with --skip-long.
        'realstores': ('self', [os.path.join(TT, 'realstores.py'), '--out', '{out}'], {}, ('REALUSE', 'SERIAL')),
        'firstrun':   ('self', [os.path.join(TT, 'firstrun.py'), '--out', '{out}'], {}, ('REALUSE',)),
        'filmcycle':  ('self', [os.path.join(TT, 'filmcycle.py'), '--out', '{out}'], {}, ('REALUSE',)),
        'scrubroom':  ('self', [os.path.join(TT, 'scrubroom.py'), '--out', '{out}'], {}, ('REALUSE',)),
        'windows':    ('self', [os.path.join(TT, 'windows.py'), '--out', '{out}'], {}, ('REALUSE',)),
        'startquit':  ('self', [os.path.join(TT, 'startquit.py'), '--out', '{out}'], {}, ('REALUSE', 'LONG', 'ALONE')),
        # memory budgets on 4K HEVC 10-bit 4:2:2 synthetic takes made on the fly (README 33): ALONE, so that no other
        # instance's work changes the timings of the phases measured
        'memory15':   ('self', [os.path.join(TT, 'memprobe.py'), '--out', '{out}', '--clips', '15'], {}, ('REALUSE', 'ALONE')),
        'memory43':   ('self', [os.path.join(TT, 'memprobe.py'), '--out', '{out}', '--clips', '43', '--no-export', '--budget-settle', '3072'], {},
                       ('REALUSE', 'LONG', 'ALONE')),
        'realfilm':   ('self', [os.path.join(TT, 'realfilm.py'), '--out', '{out}'], {}, ('REALUSE',)),
        'filmwords':  ('self', [os.path.join(TT, 'filmwords.py'), '--out', '{out}'], {}, ('REALUSE',)),
        'soak':       ('self', [os.path.join(TT, 'soak.py'), '--out', '{out}', '--minutes', '30'], {}, ('REALUSE', 'LONG')),
    }
    for k, v in extra.items():
        if os.path.exists(v[1][0]):
            checks[k] = v
    if a.list:
        for k, v in checks.items():
            print('%-26s %s %s' % (k, v[0], ' '.join(v[3])))
        return 0
    names = [n for n in checks if (not a.only or n in a.only.split(',')) and n not in a.skip.split(',')
             and not (a.skip_long and 'LONG' in checks[n][3]) and (a.group != 'realuse' or 'REALUSE' in checks[n][3])]
    os.makedirs(a.out, exist_ok=True)
    # the filmmaker's own stores, before: no check may leave anything of its own in them (realstores.py)
    sys.path.insert(0, TT)
    import realstores
    strict = not realstores.real_app_running()
    real_before = realstores.snapshot()
    par = [n for n in names if 'ALONE' not in checks[n][3] and 'SERIAL' not in checks[n][3]]
    serial = [n for n in names if 'SERIAL' in checks[n][3]]
    alone = [n for n in names if 'ALONE' in checks[n][3]]
    results = []
    with ThreadPoolExecutor(max_workers=max(1, a.jobs)) as ex:
        for r in ex.map(lambda n: run_one(n, checks[n], a.out, a.timeout), par):
            print('%s %-26s %6.0f s' % ('PASS' if r['rc'] == 0 else 'FAIL', r['name'], r['seconds']), flush=True)
            results.append(r)
    for n in serial:
        r = run_one(n, checks[n], a.out, a.timeout)
        print('%s %-26s %6.0f s (serial)' % ('PASS' if r['rc'] == 0 else 'FAIL', r['name'], r['seconds']), flush=True)
        results.append(r)
    for n in alone:
        r = run_one(n, checks[n], a.out, a.timeout)
        if r['rc'] != 0:   # load sensitive: once more, alone
            r = run_one(n, checks[n], a.out, a.timeout)
            r['rerun'] = True
        print('%s %-26s %6.0f s (alone)' % ('PASS' if r['rc'] == 0 else 'FAIL', r['name'], r['seconds']), flush=True)
        results.append(r)
    leaked = realstores.diff(real_before, realstores.snapshot(), [os.path.abspath(a.out), '/tmp/kdl-', '/private/tmp/'], strict)
    results.append({'name': 'real-stores-untouched', 'rc': 1 if leaked else 0, 'seconds': 0, 'leaked': leaked[:50]})
    print('%s %-26s (%s)' % ('FAIL' if leaked else 'PASS', 'real-stores-untouched', '; '.join(leaked[:5]) or 'strict' if strict else 'by content'), flush=True)
    failed = [r['name'] for r in results if r['rc'] != 0]
    json.dump({'results': results, 'failed': failed}, open(os.path.join(a.out, 'summary.json'), 'w'), indent=1)
    print('%d checks, %d failed%s' % (len(results), len(failed), (': ' + ', '.join(failed)) if failed else ''))
    return len(failed)


if __name__ == '__main__':
    sys.exit(main())
