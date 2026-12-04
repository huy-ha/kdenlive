#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""Build a rendered cut as a project inside the running editor, through the editor's own tools.

  build_project.py RENDER.json --grades GRADES.json --project OUT.kdenlive --cache CACHE [--socket PATH] [--name NAME]

RENDER.json is the report written by render.py (canvas, segments with clip, in / out, squeeze, grade id, audio gain);
GRADES.json holds the grade dicts. Steps, each a tool call that is one undo step in the application: project.create with
the canvas as frame format, library.import, library.set_clip (pixel aspect of anamorphic clips), sequence.create,
sequence.append (the cut), transform.fill (no bars), grade.set per shot (the grade dict is stored with the clip, so the
colour card can change it later), audio.set_gain per shot, project.save.

The project is saved once BEFORE the grades are set: the editor writes a grade's baked LUT next to a saved document
(<project dir>/luts/) and only falls back to the user's cache folder for a document that has never been saved. Projects
built in the other order pointed at files in ~/Library/Caches, which the system or the user may clear at any time.
"""
import argparse
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
import kdlctl  # noqa: E402

FPS = 24000 / 1001
NOT_ENGINE = ('evidence', 'flags', 'notes', 'note', 'solver', 'confidence', 'source', 'id')


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('render_json')
    ap.add_argument('--grades', required=True)
    ap.add_argument('--project', required=True)
    ap.add_argument('--cache', required=True, help='analysis cache with clips.json (source paths)')
    ap.add_argument('--socket', default=os.environ.get('KDENLIVE_AUTOMATION_SOCKET', '/tmp/kdl-dev.sock'))
    ap.add_argument('--name', default=None, help='sequence name (default: the title in the render report)')
    a = ap.parse_args()

    def tool(tool_name, **args):
        res = kdlctl.call(a.socket, 'call', {'tool': tool_name, 'args': args, 'ctx': {'actor': 'system'}}, timeout=600)
        if not res.get('ok'):
            sys.exit('%s failed: %s' % (tool_name, res.get('error')))
        return res['result']

    report = json.load(open(a.render_json))
    grades = json.load(open(a.grades))
    grades = grades.get('grades', grades)
    clips = {r['clip']: r for r in json.load(open(os.path.join(a.cache, 'clips.json')))}
    segs = report['segments']
    cw, ch = report.get('canvas', [3840, 2160])
    used = []
    for s in segs:
        if s['clip'] not in used:
            used.append(s['clip'])

    p = tool('project.create', width=cw, height=ch, fps='24000/1001', discard=True)
    print('project:', {k: p[k] for k in p if k in ('profile', 'width', 'height', 'fps', 'description')} or list(p)[:6])

    paths = [clips[c]['source_path'] for c in used]
    tool('library.import', paths=paths, timeoutMs=300000)
    listing = tool('library.list', limit=500)
    items = listing.get('clips') or listing.get('items') or []
    by_name = {it.get('name'): str(it.get('bin')) for it in items if it.get('type') != 'Timeline'}
    bin_id = {}
    for c in used:
        base = os.path.basename(clips[c]['source_path'])
        if base not in by_name:
            sys.exit('clip %s was not imported (library.list has %d items)' % (c, len(items)))
        bin_id[c] = by_name[base]
    print('imported %d clips' % len(used))

    squeezed = sorted({s['clip'] for s in segs if float(s.get('squeeze') or 1.0) > 1.01})
    by_factor = {}
    for c in squeezed:
        f = max(float(s.get('squeeze') or 1.0) for s in segs if s['clip'] == c)
        by_factor.setdefault(f, []).append(bin_id[c])
    for f, ids in by_factor.items():
        tool('library.set_clip', binIds=ids, pixelAspect=f)
        print('de-squeezed %d clips (pixel aspect %.2f)' % (len(ids), f))

    name = a.name or report.get('title') or 'Sequence'
    seq = tool('sequence.create', name=name, videoTracks=2, audioTracks=2)
    seq_id = seq.get('uuid') or seq.get('sequence') or name
    items = [{'binId': bin_id[s['clip']], 'in': int(round(s['in_s'] * FPS)), 'out': int(round(s['in_s'] * FPS)) + int(s['frames']) - 1} if s.get('frames')
             else {'binId': bin_id[s['clip']], 'in': int(round(s['in_s'] * FPS)), 'out': int(round(s['out_s'] * FPS)) - 1} for s in segs]
    tool('sequence.append', sequence=seq_id, items=items)
    got = tool('sequence.get', sequence=seq_id)
    vclips = [c for c in (got.get('clips') or []) if not c.get('audio') and str(c.get('track', '')).upper().startswith('V')]
    vclips.sort(key=lambda c: c.get('position', 0))
    if len(vclips) != len(segs):
        sys.exit('expected %d video clips on the timeline, found %d (keys: %s)' % (len(segs), len(vclips), sorted((got.get('clips') or [{}])[0])))
    print('timeline: %d shots, %d frames' % (len(vclips), got.get('duration', 0)))

    tool('transform.fill', sequence=seq_id, all=True)
    os.makedirs(os.path.dirname(os.path.abspath(a.project)), exist_ok=True)
    tool('project.save', path=os.path.abspath(a.project))   # from here on LUTs are written next to the project
    for s, c in zip(segs, vclips):
        gid = s.get('grade') or s['clip']
        if gid not in grades:
            sys.exit('no grade %s for segment %s' % (gid, s['n']))
        g = {k: v for k, v in grades[gid].items() if k not in NOT_ENGINE}
        tool('grade.set', sequence=seq_id, clipId=c['id'], grade=g, size=65)
        gain = s.get('audio_gain_db')
        tool('audio.set_gain', sequence=seq_id, clipId=c['id'], db=(-60.0 if gain is None else float(gain)))
        print('shot %2d %s (timeline clip %s): grade %s, audio %s dB' % (s['n'], s['clip'], c['id'], gid, 'muted' if gain is None else '%+.1f' % gain))

    print('saved:', tool('project.save', path=os.path.abspath(a.project)))


if __name__ == '__main__':
    main()
