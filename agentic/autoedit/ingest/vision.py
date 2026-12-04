# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""Optional: on-device Apple Vision (faces, animals) on a sample of the log frames.

Uses the helper ../vision/build/vision_scan (built by the colour team's skin.py) when it exists. It reports where faces
are, never who: the only facts kept here are 'fraction of sampled frames with a face / an animal' and the largest face
size, which become the tags has-faces / has-animals. Nothing leaves the machine.
"""
import json
import os

from . import proc

AUTOEDIT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CANDIDATES = [os.path.join(AUTOEDIT, 'vision', 'build', 'vision_scan')]


def helper():
    for p in CANDIDATES:
        if os.access(p, os.X_OK):
            return p
    return None


def scan(clips, root, out_jsonl, per_clip=8, jobs=4):
    """clips: records with frames. Returns {clip_id: {'faces_frac', 'animals_frac', 'max_face', 'frames'}} or None."""
    exe = helper()
    if not exe:
        return None
    os.makedirs(os.path.dirname(out_jsonl), exist_ok=True)
    lst = out_jsonl + '.list'
    with open(lst, 'w') as f:
        for c in clips:
            fr = c.get('frames') or {}
            n = fr.get('count', 0)
            if not n:
                continue
            d = os.path.join(root, fr['dir'])
            k = max(1, n // per_clip)
            for i in range(0, n, k)[:per_clip]:
                f.write(os.path.join(d, '%05d.jpg' % (i + 1)) + '\n')
    rc, _, err = proc.run([exe, '--list', lst, '--out', out_jsonl, '--requests', 'face,animals', '--max-width', '960', '--jobs', str(jobs)],
                          timeout=120 + 3.0 * len(clips) * per_clip)
    if rc != 0 or not os.path.exists(out_jsonl):
        raise RuntimeError('vision_scan: ' + err.strip()[-300:])
    # "clip" is the folder name = our frame directory name = clip id
    res = {}
    for line in open(out_jsonl):
        try:
            d = json.loads(line)
        except ValueError:
            continue
        cid = d.get('clip')
        e = res.setdefault(cid, {'frames': 0, 'faces': 0, 'animals': 0, 'max_face': 0.0})
        e['frames'] += 1
        faces = [x for x in d.get('faces', []) if x.get('conf', 1) >= 0.5]
        if faces:
            e['faces'] += 1
            e['max_face'] = max(e['max_face'], max(x['box'][2] * x['box'][3] for x in faces))
        if [x for x in d.get('animals', []) if x.get('conf', 1) >= 0.5]:
            e['animals'] += 1
    return {cid: {'frames': e['frames'], 'faces_frac': round(e['faces'] / e['frames'], 3),
                  'animals_frac': round(e['animals'] / e['frames'], 3), 'max_face_area': round(e['max_face'], 4),
                  'source': 'apple-vision on-device'} for cid, e in res.items() if e['frames']}
