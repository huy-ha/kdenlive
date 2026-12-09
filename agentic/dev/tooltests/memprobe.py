#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""Memory of the app through a film's life, measured per phase (realuse check and measuring tool).

    memprobe.py --out DIR [--clips 15] [--folder DIR] [--cycles 50] [--budget-settle MB] [--budget-peak MB]
                [--no-export] [--measure-only]

Without --folder, CLIPS synthetic 4K HEVC 10-bit 4:2:2 takes (2 s, with sound) are made on the fly in OUT (short, to
spare the disk). With --folder (e.g. real footage), the folder is read in place and nothing is copied.

Phases, each with the app's physical footprint (what Activity Monitor shows), its lifetime peak, the avformat
producers alive, open media files, helper processes and their footprint:
  start     the app up, no film
  arrival   footage dropped, the chat settled (peak during the arrival is the lifetime peak at this point)
  proxies   the scrub proxies ready ("Preparing takes for scrubbing" done)
  settled   30 s later, nothing happening
  cards     CYCLES x (shot card for the next shot: posted, shown, its take ready; then removed): growth must stay small
  export    one short shot exported
Budgets (checked unless --measure-only): settled under --budget-settle, peak under --budget-peak, card growth under 150 MB.
"""
import argparse
import ctypes
import json
import os
import shutil
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
TREE = os.path.abspath(os.path.join(HERE, '..', '..', '..'))
KIT = os.environ.get('CARDTESTS_KIT', os.path.join(os.path.dirname(TREE), 'mac-perf', 'agentic', 'dev', 'cardtests'))
os.environ.setdefault('KDL_BUILD', os.path.join(os.path.dirname(TREE), '_build', os.path.basename(TREE)))
sys.path.insert(0, KIT)
import common.instance as kit_instance  # noqa: E402
from common.instance import Instance  # noqa: E402
from common.cards import Chat  # noqa: E402

kit_instance.RUN_DEV = os.path.join(TREE, 'agentic', 'run-dev.sh')
FAILS = []
ROWS = []
CATEGORIES = os.environ.get('KDL_MEMPROBE_CATEGORIES') == '1'   # footprint -p per phase (it can hang on a busy app)
MB = 1024 * 1024


def check(ok, what, detail=''):
    print(('PASS ' if ok else 'FAIL ') + what + (('  -- ' + str(detail)[:700]) if detail and not ok else ''), flush=True)
    if not ok:
        FAILS.append(what)


_libc = ctypes.CDLL('/usr/lib/libproc.dylib')


def rusage(pid):
    """(phys_footprint, lifetime_max_phys_footprint) in MB, from proc_pid_rusage(RUSAGE_INFO_V4)."""
    buf = (ctypes.c_uint64 * 64)()
    if _libc.proc_pid_rusage(int(pid), 4, ctypes.byref(buf)) != 0:
        return None, None
    # rusage_info_v4: 16 bytes uuid (= 2 uint64), then phys_footprint is field 7, lifetime_max_phys_footprint field 28
    return buf[2 + 7] / MB, buf[2 + 28] / MB


def children(pid):
    out = subprocess.run(['ps', '-A', '-o', 'pid=,ppid=,comm='], capture_output=True, text=True).stdout.splitlines()
    kids, frontier = [], {int(pid)}
    rows = [(int(l.split()[0]), int(l.split()[1]), ' '.join(l.split()[2:])) for l in out if l.strip()]
    while frontier:
        nxt = set()
        for p, pp, c in rows:
            if pp in frontier:
                kids.append((p, os.path.basename(c)))
                nxt.add(p)
        frontier = nxt
    return kids


def open_media(pid):
    try:
        out = subprocess.run(['lsof', '-n', '-P', '-p', str(pid)], capture_output=True, text=True, timeout=20).stdout.splitlines()
    except subprocess.TimeoutExpired:
        return -1, -1
    files = [l for l in out if l.split()[-1:] and os.path.splitext(l.split()[-1])[1].lower() in ('.mov', '.mp4', '.mxf', '.wav', '.m4a')]
    return len(out), len(files)


def vm_categories(pid, top=8):
    """The biggest footprint categories (footprint -p)."""
    try:
        out = subprocess.run(['footprint', '-p', str(pid)], capture_output=True, text=True, timeout=60).stdout.splitlines()
    except subprocess.TimeoutExpired:
        return [(0, 'footprint timed out')]
    rows = []
    for l in out:
        p = l.split()
        if len(p) >= 7 and p[1] in ('KB', 'MB', 'GB', 'B') and p[-1] != 'TOTAL':
            v = float(p[0]) * {'B': 1 / 1024, 'KB': 1, 'MB': 1024, 'GB': 1024 * 1024}[p[1]] / 1024
            rows.append((round(v), ' '.join(p[7:]) if len(p) > 7 else p[-1]))
    return sorted(rows, reverse=True)[:top]


def measure(inst, chat, phase):
    pid = inst.pid()
    cur, peak = rusage(pid)
    dbg = {}
    try:
        dbg = chat.tool('debug.orphan_models', {})
    except Exception:  # noqa: BLE001
        pass
    kids = children(pid)
    kid_mb = sum((rusage(p)[0] or 0) for p, _ in kids)
    fds, media = open_media(pid)
    row = {'phase': phase, 'footprint_mb': round(cur or 0), 'peak_mb': round(peak or 0), 'avformat': dbg.get('avformatProducers'),
           'avcache': dbg.get('avformatCache'), 'fds': fds, 'media_files': media, 'helpers': len(kids),
           'helper_names': sorted(set(n for _, n in kids)), 'helpers_mb': round(kid_mb), 'top': vm_categories(pid) if CATEGORIES else []}
    ROWS.append(row)
    print('%-10s footprint %5d MB  peak %5d MB  avformat %s/%s  fds %s media %s  helpers %d (%d MB)  top %s' % (
        phase, row['footprint_mb'], row['peak_mb'], row['avformat'], row['avcache'], fds, media, len(kids), kid_mb,
        ', '.join('%s %d' % (n, v) for v, n in row['top'][:5])), flush=True)
    return row


def make_takes(d, n):
    os.makedirs(d, exist_ok=True)
    for i in range(n):
        p = os.path.join(d, 'T%02d.mov' % i)
        if os.path.exists(p):
            continue
        subprocess.run(['/opt/homebrew/bin/ffmpeg', '-y', '-v', 'error', '-f', 'lavfi', '-i',
                        'testsrc2=size=3840x2160:rate=25,hue=h=%d,noise=alls=8:allf=t' % (i * 8), '-f', 'lavfi', '-i',
                        'sine=frequency=%d:sample_rate=48000' % (300 + 10 * i), '-t', '2', '-c:v', 'libx265', '-preset', 'ultrafast',
                        '-pix_fmt', 'yuv422p10le', '-tag:v', 'hvc1', '-x265-params', 'log-level=error', '-c:a', 'pcm_s16le',
                        '-shortest', p], check=True)
    return d


def wait_for(fn, timeout, poll=0.5):
    t0 = time.time()
    while time.time() - t0 < timeout:
        try:
            v = fn()
        except Exception:  # noqa: BLE001
            v = None
        if v:
            return v
        time.sleep(poll)
    return None


def board(chat):
    out = []

    def walk(ts):
        for t in ts or []:
            if isinstance(t, dict):
                out.append(t)
                walk(t.get('children'))
    walk(chat.tool('task.board', {}).get('tasks'))
    return out


def settled(chat):
    v = chat.tool('chat.view', {})
    ing = [m for m in chat.messages() if m.get('card') == 'ingest']
    return not v.get('busy') and ing and (ing[-1].get('payload') or {}).get('phase') in ('done', 'stopped', 'failed')


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--out', required=True)
    ap.add_argument('--clips', type=int, default=15)
    ap.add_argument('--folder')
    ap.add_argument('--cycles', type=int, default=50)
    ap.add_argument('--budget-settle', type=float, default=2048)
    ap.add_argument('--budget-peak', type=float, default=4096)
    ap.add_argument('--budget-growth', type=float, default=150)
    ap.add_argument('--no-export', action='store_true')
    ap.add_argument('--measure-only', action='store_true')
    ap.add_argument('--keep', action='store_true')
    ap.add_argument('--stop-after', default='', help='stop after this phase (arrival, settled), keeping the app up')
    ap.add_argument('--malloc-log', action='store_true', help='MallocStackLogging=lite, for malloc_history')
    a = ap.parse_args()
    out = os.path.abspath(a.out)
    os.makedirs(out, exist_ok=True)
    folder = os.path.abspath(a.folder) if a.folder else make_takes(os.path.join(out, 'takes%d' % a.clips), a.clips)
    inst = Instance('memprobe', scratch=os.path.join(out, 'inst'))
    inst.sample = lambda *a, **k: 'not sampled'   # long measuring calls are expected here: no 'sample' of the app (it can hang on a busy app)
    try:
        inst.stop()
    except Exception:  # noqa: BLE001
        pass
    for d in (inst.library_root, inst.chat_store):
        shutil.rmtree(d, ignore_errors=True)
        os.makedirs(d, exist_ok=True)
    env = {'KDL_PROFILE_HOME': os.path.join(out, 'home'), 'KDL_TEST_ROOTS': os.path.join(out, 'roots'), 'KDL_SCRUB_AUDIO_SINK': 'null'}
    if a.malloc_log:
        env['MallocStackLogging'] = 'lite'
    shutil.rmtree(env['KDL_TEST_ROOTS'], ignore_errors=True)
    inst.start(env=env)
    chat = Chat(inst, 'memprobe')
    try:
        time.sleep(8)
        measure(inst, chat, 'start')
        t0 = time.time()
        chat.tool('chat.drop', {'paths': [folder]}, actor='user')
        ok = wait_for(lambda: settled(chat), 1800, 2)
        check(bool(ok), 'the footage arrives (%.0f s)' % (time.time() - t0))
        measure(inst, chat, 'arrival')
        ok = wait_for(lambda: not [x for x in board(chat) if x.get('title') == 'Preparing takes for scrubbing'
                                   and x.get('status') not in ('done', 'ready', 'stopped')], 1800, 2)
        measure(inst, chat, 'proxies')
        time.sleep(30)
        st = measure(inst, chat, 'settled')
        if a.stop_after == 'settled':
            return 0
        lib = chat.tool('library.list', {})
        shots = [c.get('name') or c.get('id') for c in (lib.get('clips') or []) if (c.get('type') or 'video') in ('video', 'av', 'AV')]
        shots = [s for s in shots if s] or [c.get('id') for c in lib.get('clips') or []]
        print('shots: %d' % len(shots), flush=True)
        before = None
        for k in range(a.cycles):
            s = shots[k % max(1, len(shots))]
            r = chat.tool('shot.show', {'shot': s}, actor='user', timeout=120)
            cid = r.get('cardId')
            if cid:
                try:
                    chat.ensure_visible(cid)
                    wait_for(lambda: chat.card_eval(cid, 'card.shPlayer.engine.ready && card.shPlayer.engine.frameCount > 0'), 30, 0.3)
                    chat.card_eval(cid, 'card.shPlayer.engine.seek ? (card.shPlayer.engine.seek(20), true) : true')
                    time.sleep(0.3)
                except Exception as e:  # noqa: BLE001
                    print('card %d: %r' % (k, e))
                chat.remove_card(cid)
            if k == 4:
                before = measure(inst, chat, 'cards5')
        time.sleep(10)
        after = measure(inst, chat, 'cards%d' % a.cycles)
        if not a.no_export and shots:
            ex = chat.tool('export.plan', {'what': 'clips', 'all': True}, actor='user', timeout=300)
            job = ex.get('jobId')
            print('export.plan: %s' % json.dumps(ex)[:300], flush=True)
            if job:
                chat.tool('export.start', {'jobId': job}, actor='user', timeout=120)
                fin, t0 = None, time.time()
                while time.time() - t0 < 600:
                    stx = chat.tool('export.status', {'jobId': job})
                    if stx.get('state') not in ('ready', 'running'):
                        fin = stx
                        break
                    time.sleep(3)
                print('export: %s' % json.dumps(fin)[:300], flush=True)
                check(bool(fin) and fin.get('state') in ('done', 'finished'), 'one shot exports', fin)
            measure(inst, chat, 'export')
        if not a.measure_only:
            check(st['footprint_mb'] <= a.budget_settle, 'settled footprint %d MB under %d MB' % (st['footprint_mb'], a.budget_settle))
            check(max(r['peak_mb'] for r in ROWS) <= a.budget_peak, 'peak %d MB under %d MB' % (max(r['peak_mb'] for r in ROWS), a.budget_peak))
            if before:
                g = after['footprint_mb'] - before['footprint_mb']
                check(g <= a.budget_growth, 'no growth over %d shot cards opened and closed (%+d MB)' % (a.cycles, g))
    finally:
        if not a.keep:
            inst.stop()
        json.dump(ROWS, open(os.path.join(out, 'memory.json'), 'w'), indent=1)
    print('\n%s' % ('ALL PASS' if not FAILS else '%d failed' % len(FAILS)))
    return 1 if FAILS else 0


if __name__ == '__main__':
    sys.exit(main())
