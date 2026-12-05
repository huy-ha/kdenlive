# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""Stage i: the set-up plan. Not executed here: the application executes it through its tools (project.*, library.*,
sequence.*, grade.*, audio.*), each step undoable and overridable from the set-up card.

All sequences of one Kdenlive document share one frame format, so the library gets one document per format:
  16:9   spherical shoots (and the occasional anamorphic clip inside them: de-squeezed and letterboxed, 'fit')
  2.39:1 shoots that are mostly anamorphic (anamorphic clips de-squeezed and cropped at the sides, 'fill'; spherical
         clips cropped top and bottom, 'fill')
A shoot goes to one document as a whole (majority of its clips); fps and size come from its clips.
Inside a document: one bin folder per shoot (sub-folders per scene when there is more than one), and one string-out
sequence per shoot: all usable clips in shooting order, an assembly, not an edit.
"""
import math

SCOPE = 2.39


def _even(x):
    return int(round(x / 2.0)) * 2


def fmt_key(c):
    v = c['facts']['video']
    am = (c.get('analysis', {}).get('anamorphic') or {})
    sq = am.get('squeeze', 1.0) if am.get('is_anamorphic') and am.get('needs_desqueeze') else 1.0
    aspect = v['width'] * (v.get('sar') or 1.0) * sq / v['height']
    return ('scope' if aspect > 2.2 else 'wide'), aspect


def profile(kind, clips):
    v = max((c['facts']['video'] for c in clips), key=lambda v: v['width'] * v['height'])
    w = v['width']
    if kind == 'scope':
        h = _even(w / SCOPE)
        dar = '%d:%d' % (w, h)
    else:
        h = v['height']
        g = math.gcd(w, h)
        dar = '%d:%d' % (w // g, h // g)
    rates = [c['facts']['video'].get('fps_rational') for c in clips]
    fr = max(set(rates), key=rates.count)
    num, den = (int(x) for x in fr.split('/'))
    return {'width': w, 'height': h, 'frame_rate_num': num, 'frame_rate_den': den, 'fps': round(num / den, 3),
            'display_aspect': dar, 'progressive': True, 'colorspace': 709,
            'name': '%s %dx%d %sp' % ('2.39:1' if kind == 'scope' else 'UHD 16:9' if (w, h) == (3840, 2160) else '16:9', w, h, ('%.3f' % (num / den)).rstrip('0').rstrip('.'))}


def placement(c, doc_kind, prof):
    """How the clip fills the document's frame: de-squeeze factor, fit or fill, and the resulting scale / crop."""
    kind, aspect = fmt_key(c)
    am = c.get('analysis', {}).get('anamorphic') or {}
    sq = am.get('squeeze', 1.0) if am.get('is_anamorphic') and am.get('needs_desqueeze') else 1.0
    frame_aspect = prof['width'] / float(prof['height'])
    if abs(aspect - frame_aspect) < 0.01:
        mode = 'fit'
    elif doc_kind == 'scope':
        mode = 'fill'          # crop: anamorphic at the sides, spherical top / bottom
    else:
        mode = 'fit'           # letterbox anamorphic inside a 16:9 document (overridable)
    return {'source_display_aspect': round(aspect, 4), 'desqueeze': sq, 'mode': mode,
            'crop': ('sides' if aspect > frame_aspect else 'top-bottom') if mode == 'fill' and abs(aspect - frame_aspect) >= 0.01 else None,
            'letterbox': mode == 'fit' and abs(aspect - frame_aspect) >= 0.01}


def build(lib, analyze_mod):
    clips = {c['id']: c for c in lib['clips'] if 'facts' in c and not c.get('missing')}
    shoots = lib['groups']['shoots']
    docs = {}
    for s in shoots:
        members = [clips[i] for i in s['clips'] if i in clips]
        if not members:
            continue
        kinds = [fmt_key(c)[0] for c in members]
        kind = 'scope' if kinds.count('scope') > len(kinds) / 2 else 'wide'
        fps = max(set(c['facts']['video'].get('fps_rational') for c in members),
                  key=lambda r: sum(1 for c in members if c['facts']['video'].get('fps_rational') == r))
        docs.setdefault((kind, fps), []).append(s)
    lib_name = lib['library'].get('name', 'Library')
    documents = []
    per_kind = {}
    for kind, _ in docs:
        per_kind[kind] = per_kind.get(kind, 0) + 1
    used = set()
    for (kind, fps), ss in sorted(docs.items(), key=lambda kv: kv[1][0]['id']):
        members = [clips[i] for s in ss for i in s['clips'] if i in clips]
        prof = profile(kind, members)
        # one file per document: the frame rate goes into the name when two documents share a frame shape
        stem = '%s - %s' % (lib_name, '2.39' if kind == 'scope' else '16x9')
        if per_kind[kind] > 1:
            stem += ' %sp' % ('%.3f' % prof['fps']).rstrip('0').rstrip('.')
        name, k = stem, 2
        while name.lower() in used:
            name, k = '%s (%d)' % (stem, k), k + 1
        used.add(name.lower())
        doc = {'id': 'doc-%s-%s' % (kind, fps.replace('/', '_')), 'file': name + '.kdenlive',
               'profile': prof, 'colour_pipeline': None, 'bins': [], 'sequences': [], 'clips': {}}
        logs = set(c['facts'].get('log', {}).get('gamma') for c in members)
        doc['colour_pipeline'] = ' / '.join(sorted(x for x in logs if x)) + ' > Rec.709'
        for s in ss:
            folder = {'name': s['title'], 'shoot': s['id'], 'clips': s['clips'],
                      'children': ([{'name': sc.get('title') or sc['id'].split('/')[-1], 'scene': sc['id'], 'clips': sc['clips']} for sc in s['scenes']]
                                   if len(s['scenes']) > 1 else [])}
            doc['bins'].append(folder)
            items, excluded = [], []
            num, den = prof['frame_rate_num'], prof['frame_rate_den']
            for cid in s['clips']:
                if cid not in clips:
                    continue
                c = clips[cid]
                hard = [f for f in c.get('flags', []) if f['severity'] == 'high']
                if hard:
                    excluded.append({'clip': cid, 'reason': hard[0]['detail']})
                    continue
                a, b = analyze_mod.usable_range(c)
                fa = int(math.floor(a * num / den + 1e-6))
                fb = max(fa + 1, int(math.floor(b * num / den + 1e-6)))
                items.append({'clip': cid, 'in_frame': fa, 'out_frame': fb - 1, 'in_s': a, 'out_s': b,
                              'trimmed': [t['what'] for t in analyze_mod.trims(c)]})
            doc['sequences'].append({'name': '%s \u00b7 everything in order' % s['title'], 'shoot': s['id'], 'kind': 'string-out',
                                     'tracks': {'video': 1, 'audio': 1}, 'items': items, 'excluded': excluded,
                                     'duration_frames': sum(i['out_frame'] - i['in_frame'] + 1 for i in items)})
        for c in members:
            g = c.get('grade') or {}
            au = c.get('analysis', {}).get('audio') or {}
            doc['clips'][c['id']] = {'source': c['source']['path'], 'placement': placement(c, kind, prof),
                                     'lut': g.get('lut'), 'lut_kind': 'base-grade' if g.get('lut') else None,
                                     'audio_gain_db': au.get('suggested_gain_db', 0.0)}
        documents.append(doc)
    steps = []
    for d in documents:
        steps.append({'tool': 'project.create', 'args': {'document': d['id'], 'file': d['file'], 'profile': d['profile']}})
        for b in d['bins']:
            steps.append({'tool': 'library.bin_create', 'args': {'document': d['id'], 'name': b['name'], 'clips': b['clips']}})
        steps.append({'tool': 'grade.apply_base', 'args': {'document': d['id'], 'clips': [k for k, v in d['clips'].items() if v['lut']]}})
        steps.append({'tool': 'audio.set_gain', 'args': {'document': d['id'], 'gains': {k: v['audio_gain_db'] for k, v in d['clips'].items()}}})
        for s in d['sequences']:
            steps.append({'tool': 'sequence.create_string_out', 'args': {'document': d['id'], 'name': s['name'], 'shoot': s['shoot']}})
    return {'version': 1, 'documents': documents, 'steps': steps,
            'notes': ['technical set-up only: applied directly by the application, announced in the set-up card, every row overridable',
                      'string-outs are assemblies in shooting order, not edits']}
