#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""One ingest session for the application (run by IngestManager, src/agent/ingestmanager.cpp).

  ingest_session.py --library DIR --socket SOCK [--ffmpeg P --ffprobe P] [--setup-only] -- PATHS...

1. Runs ingest.py on PATHS into DIR and folds its events into the ingest card's payload (at most 4 updates a second).
2. Executes the set-up plan (DIR/setup.json) inside the running editor through its tool registry (automation socket,
   actor "system"): one document per frame format saved in DIR, a bin folder per shoot, clips imported and tagged,
   anamorphic clips de-squeezed, a string-out sequence per shoot filled to the frame, the technical base grade and the
   audio gain on every clip. Every step is an undoable, traced tool call.
3. Writes DIR/documents.json (what library.documents returns) and posts the set-up card.

stdout: one JSON object per line for the application: {"type": "card" | "library" | "status" | "post" | "message" |
"timing", ...}. stderr: diagnostics.
"""
import argparse
import importlib.util
import json
import os
import signal
import socket
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
FIXTURES = os.path.normpath(os.path.join(HERE, '..', '..', 'src', 'agent', 'qml', 'dev', 'fixtures', 'ingest-setup', 'make_fixtures.py'))


def load_cards():
    sys.dont_write_bytecode = True   # no __pycache__ next to the committed fixtures
    """fold() and setup_payload() are the reference implementation next to the card fixtures."""
    spec = importlib.util.spec_from_file_location('ingest_cards', FIXTURES)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def out(obj):
    sys.stdout.write(json.dumps(obj) + '\n')
    sys.stdout.flush()


def log(*a):
    print(*a, file=sys.stderr, flush=True)


class Editor:
    def __init__(self, path):
        self.path = path
        self.calls = 0

    def call(self, tool, timeout=600, **args):
        # a project being loaded (for example the restore at start) shows a progress dialog: wait for it
        for attempt in range(120):
            try:
                return self._call(tool, timeout, **args)
            except RuntimeError as e:
                if 'Loading Project' not in str(e) or attempt == 119:
                    raise
                time.sleep(0.5)

    def _call(self, tool, timeout=600, **args):
        s = socket.socket(socket.AF_UNIX)
        s.settimeout(timeout)
        s.connect(self.path)
        req = {'id': 1, 'cmd': 'call', 'args': {'tool': tool, 'args': args,
                                                 'ctx': {'actor': 'system', 'origin': 'ingest-setup'}}}
        token = os.environ.get('KDL_SOCKET_TOKEN')
        if token:  # the editor's private socket requires its per-launch system token
            req['token'] = token
        s.sendall((json.dumps(req) + '\n').encode())
        buf = b''
        while not buf.endswith(b'\n'):
            d = s.recv(1 << 20)
            if not d:
                break
            buf += d
        s.close()
        self.calls += 1
        r = json.loads(buf)
        if not r.get('ok'):
            raise RuntimeError('%s: %s' % (tool, r.get('error')))
        return r.get('result') or {}


def run_ingest(args, cards, t0):
    cmd = [sys.executable, '-u', os.path.join(HERE, 'ingest.py')] + args.paths + ['--library', args.library]
    if args.ffmpeg:
        cmd += ['--ffmpeg', args.ffmpeg, '--ffprobe', args.ffprobe]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=sys.stderr, text=True, bufsize=1)

    def forward(signum, _frame):
        proc.send_signal(signum)
    signal.signal(signal.SIGTERM, forward)
    signal.signal(signal.SIGINT, forward)
    events, last, first_thumb = [], 0.0, None
    name = os.path.basename(args.library.rstrip('/'))
    terminal = None
    for line in proc.stdout:
        try:
            e = json.loads(line)
        except ValueError:
            continue
        events.append(e)
        ev = e.get('event')
        if ev == 'thumbnail' and first_thumb is None:
            first_thumb = time.time() - t0
            out({'type': 'timing', 'what': 'first_thumbnail_s', 'value': round(first_thumb, 2)})
        if ev in ('done', 'failed', 'cancelled'):
            terminal = ev
        if ev == 'groups':
            out({'type': 'library', 'library': {'id': name, 'name': name, 'root': args.library,
                                                'summary': {'clips': len([x for x in events if x.get('event') == 'probe']),
                                                            'shoots': len(e.get('shoots', []))}}})
        now = time.time()
        if terminal or now - last >= 0.25 or ev in ('groups', 'summary', 'plan'):
            last = now
            p = cards.fold(events, name=name)
            if terminal == 'done':
                p['phase'] = 'running'          # the set-up is still to come
                p['setup'] = 'running'
            out({'type': 'card', 'payload': p})
    proc.wait()
    return events, terminal, proc.returncode


def frames(seconds, fps):
    return int(round(seconds * fps))


class Stopped(Exception):
    """The artist pressed Stop during the set-up: what was applied stays (each step is one undoable call)."""


STOP = {'requested': False}


def _check_stop():
    if STOP['requested']:
        raise Stopped()


def _same_file(a, b):
    try:
        return bool(a) and bool(b) and os.path.realpath(a) == os.path.realpath(b)
    except OSError:
        return False


def _previous_documents(lib_dir):
    try:
        with open(os.path.join(lib_dir, 'documents.json')) as f:
            return {d['id']: d for d in json.load(f).get('documents', [])}
    except (OSError, ValueError, KeyError):
        return {}


def apply_setup(ed, lib_dir, setup, library, emit):
    """Execute the plan. Returns the documents (for documents.json), notes (what failed) and what was applied.

    The open film is worked on in place (IL-4): it is never reopened with its changes thrown away, so the artist's undo
    history and the ids of open cards survive. A shoot that already has its "everything in order" cut gets only its new
    shots appended (IL-3). The plan is checked against what the film really is (IL-2): a document keeps its real frame
    unless the new footage is larger at the same rate, and documents.json records the real frame."""
    clips = {c['id']: c for c in library.get('clips', [])}
    prev_docs = _previous_documents(lib_dir)
    docs_out, notes = [], []
    applied = {'lens': [], 'look': [], 'levels': [], 'cuts': [], 'left_out': 0, 'frames': [], 'steady': [], 'hold': [], 'offers': []}
    for di, d in enumerate(setup['documents']):
        _check_stop()
        pr = dict(d['profile'])
        path = os.path.join(lib_dir, d['file'])
        emit('Getting your footage ready')
        try:
            info = ed.call('project.info')
        except Exception:  # noqa: BLE001
            info = {}
        is_open = _same_file(info.get('url'), path)
        old_doc = prev_docs.get(d['id'])
        if not is_open and old_doc and os.path.exists(path):
            placed = {s.get('shoot'): set(s.get('clipIds') or []) for s in old_doc.get('sequences', [])}
            if all(s['shoot'] in placed and {i['clip'] for i in s['items']} <= placed[s['shoot']] for s in d['sequences']):
                # nothing new for this frame shape: it is not opened at all (opening it would close the artist's film)
                docs_out.append(old_doc)
                continue
        if not is_open:
            # the film that is open is kept safe first (a true save and a copy to go back to), never thrown away
            if info.get('url'):
                try:
                    ed.call('film.keep_now', reason='before getting new footage ready')
                except Exception as e:  # noqa: BLE001
                    log('keep_now:', e)
            if os.path.exists(path):
                ed.call('project.open', path=path, discard=True)
            else:
                ed.call('project.create', width=pr['width'], height=pr['height'], fps='%d/%d' % (pr['frame_rate_num'], pr['frame_rate_den']),
                        path=path, discard=True)
        # the frame the film really has (IL-2): larger footage at the same rate enlarges it; otherwise it stays
        try:
            real = (ed.call('project.info').get('profile') or {})
        except Exception:  # noqa: BLE001
            real = {}
        rw, rh = real.get('width'), real.get('height')
        if rw and rh and (rw, rh) != (pr['width'], pr['height']):
            same_rate = abs((real.get('fps') or 0) - pr['fps']) < 0.01
            if same_rate and rw * rh < pr['width'] * pr['height'] and abs(rw / rh - pr['width'] / pr['height']) < 0.02:
                try:
                    ed.call('project.set_profile', width=pr['width'], height=pr['height'],
                            fps='%d/%d' % (pr['frame_rate_num'], pr['frame_rate_den']))
                    applied['frames'].append({'document': d['id'], 'from': [rw, rh], 'to': [pr['width'], pr['height']]})
                except Exception as e:  # noqa: BLE001
                    notes.append('frame kept at %dx%d: %s' % (rw, rh, e))
                    pr['width'], pr['height'] = rw, rh
            else:
                pr['width'], pr['height'] = rw, rh
                pr['display_aspect'] = '%d:%d' % (rw, rh)
        _check_stop()
        existing = {}
        try:
            for c in ed.call('library.list', limit=10000).get('clips', []):
                if c.get('type') != 'Timeline':
                    # matched by the camera file, never by the display name: shots carry their caption as name
                    existing[c.get('file') or c.get('name')] = str(c.get('bin'))
        except Exception as e:  # noqa: BLE001
            log('library.list:', e)
        bin_of = {}
        for b in d['bins']:
            _check_stop()
            try:
                fr = ed.call('library.folders', op='create', name=b['name'])
                folder = str(fr.get('id') or fr.get('folderId') or b['name'])
            except Exception as e:  # noqa: BLE001
                log('folder', b['name'], e)
                folder = b['name']
            todo = [d['clips'][c]['source'] for c in b['clips'] if c in d['clips'] and os.path.basename(d['clips'][c]['source']) not in existing]
            if todo:
                r = ed.call('library.import', paths=todo, folder=folder, timeoutMs=600000)
                for it in r.get('clips', []) + r.get('existing', []):
                    existing[it.get('file') or it.get('name')] = str(it.get('bin'))
                for pid in r.get('pending', []):
                    notes.append('clip %s still loading' % pid)
            for c in b['clips']:
                if c in d['clips']:
                    bin_of[c] = existing.get(os.path.basename(d['clips'][c]['source']))
        _check_stop()
        # set up for the lens: the pixel aspect of every widescreen-lens shot (one call per factor)
        by_squeeze = {}
        for cid, c in d['clips'].items():
            b = bin_of.get(cid)
            if not b:
                notes.append('%s was not brought in' % cid)
                continue
            sq = c['placement'].get('desqueeze', 1.0)
            am = ((clips.get(cid) or {}).get('analysis') or {}).get('anamorphic') or {}
            if abs(sq - 1.0) <= 1e-3 and am.get('is_anamorphic') and abs((am.get('squeeze') or 1.0) - 1.0) > 1e-3:
                # IL-5: a widescreen-lens shot whose file already declares its pixel shape: the shape is set on the shot
                # explicitly too (the picture does not change: playback de-squeezes it either way), so that the set-up
                # says so and its line can undo it like any other lens set-up
                sq = round(float(am['squeeze']), 3)
            by_squeeze.setdefault(sq, []).append(b)
            tags = [t for t in (clips.get(cid, {}).get('tags', {}).get('auto') or []) if ':' not in t]
            if clips.get(cid, {}).get('flags'):
                tags.append('needs-attention')
            if tags and os.environ.get('KDL_INGEST_BIN_TAGS') == '1':
                try:
                    ed.call('library.set_clip', binId=b, addTags=tags)
                except Exception as e:  # noqa: BLE001
                    notes.append('tags on %s: %s' % (cid, e))
        for sq, ids in by_squeeze.items():
            if sq and abs(sq - 1.0) > 1e-3:
                ed.call('library.set_clip', binIds=ids, pixelAspect=sq)
                for b in ids:
                    applied['lens'].append({'document': d['id'], 'bin': b, 'squeeze': sq})
        # everything in order, per shoot: made once; later footage of that shoot is appended to it (IL-3)
        try:
            have = {q.get('uuid'): q for q in ed.call('sequence.list').get('sequences', [])}
        except Exception:  # noqa: BLE001
            have = {}
        before = {s.get('shoot'): s for s in (prev_docs.get(d['id']) or {}).get('sequences', [])}
        seqs = []
        for s in d['sequences']:
            _check_stop()
            emit('Putting %s in order' % s['name'].split(' \u00b7 ')[0])
            old = before.get(s['shoot'])
            placed = set((old or {}).get('clipIds') or [])
            if old and old.get('uuid') in have:
                seq = old['uuid']
                todo_items = [i for i in s['items'] if i['clip'] not in placed]
                made = False
            else:
                sr = ed.call('sequence.create', name=s['name'], activate=True)
                seq = sr.get('uuid') or sr.get('sequence', {}).get('uuid') or s['name']
                todo_items = list(s['items'])
                made = True
            items = [{'binId': bin_of[i['clip']], 'in': i['in_frame'], 'out': i['out_frame']} for i in todo_items if bin_of.get(i['clip'])]
            ids = []
            if items:
                ar = ed.call('sequence.append', sequence=seq, items=items)
                ids = [int(x) for x in ar.get('clipIds', [])]
            by_clip = {}
            for it, cid in zip([i for i in todo_items if bin_of.get(i['clip'])], ids):
                by_clip.setdefault(it['clip'], []).append(cid)
            fill = {}
            for cid, tl in by_clip.items():
                pl = d['clips'][cid]['placement']
                if pl.get('desqueeze', 1) != 1:
                    fill.setdefault(pl['desqueeze'], []).extend(tl)
            for sq, tl in fill.items():
                ed.call('transform.desqueeze', sequence=seq, clipIds=tl, squeeze=sq)
            # the natural look: one call per shot (identical grades are baked once)
            for cid, tl in by_clip.items():
                _check_stop()
                g = (clips.get(cid, {}).get('grade') or {}).get('params')
                if not g:
                    continue
                grade = {k: g[k] for k in ('exposure', 'neutral', 'black', 'flare', 'clip_code', 'contrast', 'saturation', 'shadows') if k in g}
                # [nightpipe] the exposure hold / light change of a take (grade.py, exposurehold.py): handed over with the
                # grade; the application's counterpart (keyframed, like wb_track) is described in the night-pipe PATCH.md
                for k in ('exposure_hold', 'light_change'):
                    if g.get(k):
                        grade[k] = g[k]
                # the steady white balance (wbsteady.py): applied in front of the base's table, timed in the shot
                if g.get('wb_track'):
                    grade['wb_track'] = g['wb_track']
                try:
                    ed.call('grade.set', sequence=seq, clipIds=tl, grade=grade)
                    applied['look'].append({'document': d['id'], 'clip': cid, 'n': len(tl)})
                    if g.get('wb_track'):
                        applied['steady'].append({'document': d['id'], 'clip': cid, 'n': len(tl),
                                                  'across': bool(g['wb_track'].get('group'))})
                    # [nightpipe] creative offers ("lift it" for low-key night footage): never applied here, the set-up
                    # card offers them for the artist to click
                    lift = ((clips.get(cid, {}).get('grade') or {}).get('offers') or {}).get('lift')
                    if lift and 'exposure' in lift and 'exposure' in grade:
                        applied['offers'].append({'document': d['id'], 'kind': 'lift', 'sequence': seq, 'clip': cid, 'clipIds': tl,
                                                  'bin': bin_of.get(cid),
                                                  'from': grade['exposure'], 'to': lift['exposure']})
                    if g.get('exposure_hold') or g.get('light_change'):
                        applied['hold'].append({'document': d['id'], 'clip': cid, 'n': len(tl),
                                                'changes': (g.get('exposure_hold') or {}).get('changes', []),
                                                'light_change': bool(g.get('light_change'))})
                except Exception as e:  # noqa: BLE001
                    notes.append('base grade on %s: %s' % (cid, e))
            # levels from the measured loudness
            for cid, tl in by_clip.items():
                gain = d['clips'][cid].get('audio_gain_db', 0.0)
                if abs(gain) > 0.05:
                    for t in tl:
                        try:
                            ed.call('audio.set_gain', sequence=seq, clipId=t, db=round(gain, 1))
                            applied['levels'].append({'document': d['id'], 'bin': bin_of.get(cid), 'db': round(gain, 1)})
                        except Exception as e:  # noqa: BLE001
                            notes.append('gain on %s: %s' % (cid, e))
                            break
            applied['left_out'] += len(s.get('excluded', []))
            done_ids = sorted(placed | {i['clip'] for i in todo_items if bin_of.get(i['clip'])})
            seqs.append({'name': s['name'], 'shoot': s['shoot'], 'uuid': seq, 'clips': len(done_ids), 'clipIds': done_ids})
            if made or items:
                applied['cuts'].append({'document': d['id'], 'shoot': s['shoot'], 'made': made, 'added': len(items)})
        _drop_default_sequence(ed, {q['uuid'] for q in seqs}, seqs[0]['uuid'] if seqs else None)
        ed.call('project.save')
        docs_out.append({'id': d['id'], 'path': path, 'file': d['file'], 'profile': pr, 'colour_pipeline': d.get('colour_pipeline'),
                         'sequences': seqs, 'bins': [b['name'] for b in d['bins']]})
    return docs_out, notes, applied


def _drop_default_sequence(ed, keep, first):
    """Remove the empty 'Sequence 1' that project.create made: it is not part of the plan."""
    if not first:
        return
    try:
        for q in ed.call('sequence.list').get('sequences', []):
            if q.get('uuid') not in keep and not q.get('clips') and q.get('bin') and (q.get('name', '').startswith('Sequence') or q.get('name', '').startswith('Cut ')):
                if q.get('active'):
                    ed.call('sequence.activate', sequence=first)
                ed.call('library.remove', binIds=[str(q['bin'])])
    except Exception as e:  # noqa: BLE001
        log('removing the default sequence:', e)


def _watch_parent():
    """Exit with the whole process group when the application dies (no orphan keeps the library lock)."""
    import threading
    parent = os.getppid()

    def loop():
        while True:
            time.sleep(1.0)
            if os.getppid() != parent:
                try:
                    os.killpg(0, signal.SIGTERM)
                finally:
                    os._exit(2)
    threading.Thread(target=loop, daemon=True).start()


def main():
    try:
        os.setpgrp()  # own group: our ffmpeg/analysis children die with us
    except OSError:
        pass
    _watch_parent()
    ap = argparse.ArgumentParser()
    ap.add_argument('--library', required=True)
    ap.add_argument('--socket', required=True)
    ap.add_argument('--ffmpeg')
    ap.add_argument('--ffprobe')
    ap.add_argument('--setup-only', action='store_true')
    ap.add_argument('paths', nargs='*')
    args = ap.parse_args()
    t0 = time.time()
    cards = load_cards()
    lib_dir = os.path.abspath(args.library)
    name = os.path.basename(lib_dir.rstrip('/'))
    out({'type': 'library', 'library': {'id': name, 'name': name, 'root': lib_dir}})
    events = []
    if not args.setup_only:
        events, terminal, code = run_ingest(args, cards, t0)
        if terminal != 'done':
            p = cards.fold(events, name=name)
            out({'type': 'card', 'payload': p})
            return 4 if terminal == 'cancelled' else 1
    with open(os.path.join(lib_dir, 'library.json')) as f:
        library = json.load(f)
    with open(os.path.join(lib_dir, 'setup.json')) as f:
        setup = json.load(f)
    t_analysed = time.time() - t0
    out({'type': 'busy', 'text': 'Getting your footage ready'})

    # Stop during the set-up: finish the step in hand, then stop (IL-9); the application ends us if a step hangs
    def stop(_signum, _frame):
        STOP['requested'] = True
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)

    def emit(text):
        if events:
            p = cards.fold(events, name=name)
            p['phase'] = 'running'
            p['setup'] = text
            out({'type': 'card', 'payload': p})
        out({'type': 'busy', 'text': text})
    ed = Editor(args.socket)
    # the film the artist has open is worked on last and in place: it is never closed and reopened (IL-4), so no
    # switch back is needed at the end; with nothing open, the main frame shape is the one left open
    try:
        open_url = ed.call('project.info').get('url') or ''
    except Exception:  # noqa: BLE001
        open_url = ''
    plan_order = [d['id'] for d in setup['documents']]
    keep = next((d['id'] for d in setup['documents'] if _same_file(open_url, os.path.join(lib_dir, d['file']))), None)
    keep = keep or (plan_order[0] if plan_order else None)
    ordered = dict(setup)
    ordered['documents'] = [d for d in setup['documents'] if d['id'] != keep] + [d for d in setup['documents'] if d['id'] == keep]
    try:
        docs, notes, applied = apply_setup(ed, lib_dir, ordered, library, emit)
    except Stopped:
        p = cards.fold(events, name=name) if events else {'title': 'Your footage'}
        p['phase'] = 'cancelled'
        p['stopping'] = False
        out({'type': 'card', 'payload': p})
        return 4
    except Exception as e:  # noqa: BLE001
        log('set-up failed:', e)
        if events:
            p = cards.fold(events, name=name)
            out({'type': 'card', 'payload': p})
        out({'type': 'post', 'card': 'notice', 'payload': {
            'level': 'error', 'title': 'Not ready yet',
            'text': "Your footage is in, but I couldn't finish getting it ready to cut. Nothing you made has changed. Try again",
            'details': str(e)[:600]}})
        return 1
    docs.sort(key=lambda d: plan_order.index(d['id']) if d['id'] in plan_order else 99)
    # the sequences of a shoot set up earlier stay known even when this run did not touch that document
    prev = _previous_documents(lib_dir)
    for did, d in prev.items():
        if did not in {x['id'] for x in docs}:
            docs.append(d)
    with open(os.path.join(lib_dir, 'documents.json'), 'w') as f:
        json.dump({'documents': docs}, f, indent=1)
    try:
        cur = next((d for d in docs if d['id'] == keep), None)
        if cur and cur['sequences']:
            ed.call('sequence.activate', sequence=cur['sequences'][0]['uuid'])
    except Exception as e:  # noqa: BLE001
        log('activate:', e)
    if events:
        p = cards.fold(events, name=name)
        out({'type': 'card', 'payload': p})
    # the header counts the shots that are in the film: probed, not damaged, not left out
    shoots = library.get('groups', {}).get('shoots', [])
    in_film = {c for s in shoots for c in (s.get('clips') or s.get('clip_ids') or [])}
    usable = [c for c in library.get('clips', []) if 'facts' in c and not c.get('missing') and not c.get('left_out')]
    used = [c for c in usable if not in_film or c.get('id') in in_film] if shoots else []
    damaged = [c for c in library.get('clips', []) if 'facts' not in c and not c.get('missing') and not c.get('left_out')]
    n_att = sum(1 for c in used if c.get('flags'))
    dur = sum((c.get('facts') or {}).get('duration_s', 0) for c in used)
    sp = cards.setup_payload(setup, library, docs=docs, applied=applied, notes=notes)
    out({'type': 'library', 'library': {'id': name, 'name': name, 'root': lib_dir, 'documents': docs,
                                        'summary': {'clips': len(used), 'shoots': len(shoots),
                                                    'duration': '%d:%02d' % (dur // 60, dur % 60), 'seconds': round(dur, 1),
                                                    'attention': n_att, 'damaged': len(damaged)},
                                        'ready': {'state': 'ready', 'line': sp.get('readyLine', ''), 'details': sp.get('detailsText', '')}}})
    if any(d.get('sequences') for d in docs):
        out({'type': 'post', 'card': 'setup', 'payload': sp, 'options': {'state': 'done'}})
    out({'type': 'library', 'library': {'currentDocument': keep}})
    # nothing arrived that could be set up: no set-up card (it would claim things that did not happen); the arrival
    # card already says what could not be brought in
    out({'type': 'timing', 'what': 'usable_project_s', 'value': round(time.time() - t0, 1), 'analysed_s': round(t_analysed, 1),
         'tool_calls': ed.calls})
    return 0


if __name__ == '__main__':
    sys.exit(main())
