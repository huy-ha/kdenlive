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


def apply_setup(ed, lib_dir, setup, library, emit):
    """Execute the plan. Returns the documents (for documents.json) and notes (what failed)."""
    clips = {c['id']: c for c in library.get('clips', [])}
    docs_out, notes = [], []
    for di, d in enumerate(setup['documents']):
        pr = d['profile']
        fps = pr['frame_rate_num'] / pr['frame_rate_den']
        path = os.path.join(lib_dir, d['file'])
        emit('Setting up %s' % d['file'])
        if os.path.exists(path):
            # already set up by an earlier run: open it; string-outs that exist are kept as they are (the artist may
            # have worked in them), only missing ones are made
            ed.call('project.open', path=path, discard=True)
            have = {q.get('name'): q.get('uuid') for q in ed.call('sequence.list').get('sequences', [])}
            if all(s['name'] in have for s in d['sequences']):
                _drop_default_sequence(ed, {have[s['name']] for s in d['sequences']}, have[d['sequences'][0]['name']] if d['sequences'] else None)
                ed.call('project.save')
                docs_out.append({'id': d['id'], 'path': path, 'file': d['file'], 'profile': pr, 'colour_pipeline': d.get('colour_pipeline'),
                                 'sequences': [{'name': s['name'], 'shoot': s['shoot'], 'uuid': have[s['name']]} for s in d['sequences']],
                                 'bins': [b['name'] for b in d['bins']]})
                continue
        else:
            ed.call('project.create', width=pr['width'], height=pr['height'], fps='%d/%d' % (pr['frame_rate_num'], pr['frame_rate_den']),
                    path=path, discard=True)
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
            try:
                fr = ed.call('library.folders', op='create', name=b['name'])
                folder = str(fr.get('id') or fr.get('folderId') or b['name'])
            except Exception as e:  # noqa: BLE001
                log('folder', b['name'], e)
                folder = b['name']
            todo = [d['clips'][c]['source'] for c in b['clips'] if os.path.basename(d['clips'][c]['source']) not in existing]
            if todo:
                r = ed.call('library.import', paths=todo, folder=folder, timeoutMs=600000)
                for it in r.get('clips', []) + r.get('existing', []):
                    existing[it.get('file') or it.get('name')] = str(it.get('bin'))
                for pid in r.get('pending', []):
                    notes.append('clip %s still loading' % pid)
            for c in b['clips']:
                bin_of[c] = existing.get(os.path.basename(d['clips'][c]['source']))
        # facts the application can show and search: tags, rating for flagged clips, de-squeeze
        by_squeeze = {}
        for cid, c in d['clips'].items():
            b = bin_of.get(cid)
            if not b:
                notes.append('%s was not imported' % cid)
                continue
            sq = c['placement'].get('desqueeze', 1.0)
            by_squeeze.setdefault(sq, []).append(b)
            # The analysis tags stay in the library (the chat's browser, its collections and search), not as the
            # editor's colour tags: the timeline paints a tagged clip's body in its first tag's colour, so a long clip
            # tagged 'needs-attention' (red) showed a red block between its in and out thumbnails. Colour tags are the
            # artist's own marks. KDL_INGEST_BIN_TAGS=1 brings the old behaviour back.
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
        # string-outs
        seqs = []
        for s in d['sequences']:
            emit('Putting %s in order' % s['name'].split(' \u00b7 ')[0])
            sr = ed.call('sequence.create', name=s['name'], activate=True)
            seq = sr.get('uuid') or sr.get('sequence', {}).get('uuid') or s['name']
            items = [{'binId': bin_of[i['clip']], 'in': i['in_frame'], 'out': i['out_frame']} for i in s['items'] if bin_of.get(i['clip'])]
            ar = ed.call('sequence.append', sequence=seq, items=items)
            ids = [int(x) for x in ar.get('clipIds', [])]
            by_clip = {}
            for it, cid in zip([i for i in s['items'] if bin_of.get(i['clip'])], ids):
                by_clip.setdefault(it['clip'], []).append(cid)
            # fill the frame with de-squeezed pictures
            fill = {}
            for cid, tl in by_clip.items():
                pl = d['clips'][cid]['placement']
                if pl.get('desqueeze', 1) != 1:
                    fill.setdefault(pl['desqueeze'], []).extend(tl)
            for sq, tl in fill.items():
                ed.call('transform.desqueeze', sequence=seq, clipIds=tl, squeeze=sq)
            # base grade: one tool call per clip (identical grades are baked once)
            for cid, tl in by_clip.items():
                g = (clips.get(cid, {}).get('grade') or {}).get('params')
                if not g:
                    continue
                grade = {k: g[k] for k in ('exposure', 'neutral', 'black', 'contrast', 'saturation', 'shadows') if k in g}
                try:
                    ed.call('grade.set', sequence=seq, clipIds=tl, grade=grade)
                except Exception as e:  # noqa: BLE001
                    notes.append('base grade on %s: %s' % (cid, e))
            # audio gains from the measured loudness
            for cid, tl in by_clip.items():
                gain = d['clips'][cid].get('audio_gain_db', 0.0)
                if abs(gain) > 0.05:
                    for t in tl:
                        try:
                            ed.call('audio.set_gain', sequence=seq, clipId=t, db=round(gain, 1))
                        except Exception as e:  # noqa: BLE001
                            notes.append('gain on %s: %s' % (cid, e))
                            break
            seqs.append({'name': s['name'], 'shoot': s['shoot'], 'uuid': seq, 'clips': len(ids)})
        _drop_default_sequence(ed, {q['uuid'] for q in seqs}, seqs[0]['uuid'] if seqs else None)
        ed.call('project.save')
        docs_out.append({'id': d['id'], 'path': path, 'file': d['file'], 'profile': pr, 'colour_pipeline': d.get('colour_pipeline'),
                         'sequences': seqs, 'bins': [b['name'] for b in d['bins']]})
    return docs_out, notes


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
    out({'type': 'busy', 'text': 'Setting up the projects'})

    def emit(text):
        if events:
            p = cards.fold(events, name=name)
            p['phase'] = 'running'
            p['setup'] = text
            out({'type': 'card', 'payload': p})
        out({'type': 'busy', 'text': text})
    ed = Editor(args.socket)
    try:
        docs, notes = apply_setup(ed, lib_dir, setup, library, emit)
    except Exception as e:  # noqa: BLE001
        log('set-up failed:', e)
        if events:
            p = cards.fold(events, name=name)
            out({'type': 'card', 'payload': p})
        out({'type': 'post', 'card': 'notice', 'payload': {'level': 'error', 'title': 'Set-up stopped',
                                                            'text': 'The footage is analysed, but setting up the projects stopped: %s' % e}})
        return 1
    with open(os.path.join(lib_dir, 'documents.json'), 'w') as f:
        json.dump({'documents': docs}, f, indent=1)
    # the first document (the main frame format) is the one left open
    if len(docs) > 1:
        try:
            ed.call('project.open', path=docs[0]['path'], discard=True)
            if docs[0]['sequences']:
                ed.call('sequence.activate', sequence=docs[0]['sequences'][0]['uuid'])
        except Exception as e:  # noqa: BLE001
            log('reopen:', e)
    if events:
        p = cards.fold(events, name=name)
        out({'type': 'card', 'payload': p})
    pr = docs[0]['profile'] if docs else {}
    out({'type': 'status', 'status': {'format': '%d×%d' % (pr.get('width', 0), pr.get('height', 0)) if pr else None,
                                      'fps': ('%sp' % pr.get('fps')) if pr else None,
                                      'pipeline': docs[0].get('colour_pipeline') if docs else None}})
    # the header counts the shots that are in the film (in a shoot), not every file that was looked at
    shoots = library.get('groups', {}).get('shoots', [])
    in_film = {c for s in shoots for c in (s.get('clips') or s.get('clip_ids') or [])}
    used = [c for c in library.get('clips', []) if not in_film or c.get('id') in in_film] if shoots else []
    n_att = sum(1 for c in library.get('clips', []) if c.get('flags'))
    dur = sum((c.get('facts') or {}).get('duration_s', 0) for c in used)
    out({'type': 'library', 'library': {'id': name, 'name': name, 'root': lib_dir, 'documents': docs,
                                        'summary': {'clips': len(used),
                                                    'shoots': len(library.get('groups', {}).get('shoots', [])),
                                                    'duration': '%d:%02d' % (dur // 60, dur % 60), 'attention': n_att}}})
    sp = cards.setup_payload(setup, library)
    if notes:
        sp['notes'] = notes[:20]
    if any(d.get('sequences') for d in docs):
        out({'type': 'post', 'card': 'setup', 'payload': sp, 'options': {'state': 'done'}})
    # nothing arrived that could be set up: no set-up card (it would claim "set up 0 frame shapes"); the arrival card
    # already says what could not be brought in
    out({'type': 'timing', 'what': 'usable_project_s', 'value': round(time.time() - t0, 1), 'analysed_s': round(t_analysed, 1),
         'tool_calls': ed.calls})
    return 0


if __name__ == '__main__':
    sys.exit(main())
