#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""Read the editor's action trace (kdtrace JSON lines, see src/agent/README.md section 5) the way a future model would.

  summarize.py TRACE.jsonl [...]                 readable timeline of each session file
  summarize.py --traces ROOT --session ID        the same for one session under ROOT/events/YYYY/MM/
  summarize.py --traces ROOT --recent 8 --digest  a compact taste digest of the last 8 sessions
  summarize.py --traces ROOT --recent 8 --digest-out ROOT/taste-digest.md [--exclude-session ID]

The taste digest says what the artist changed after the agent's (or the set-up's) work: trim deltas by edge, grade
changes relative to the technical base grade, audio gain changes, which grade options they chose among those offered
(and how fast), which proposals they merged or discarded, and their recent requests in their own words. It is bounded
(--max-chars, default 3000) so that the editor can put it into the agent's system prompt.

Only the trace is read; it holds no pictures and no absolute paths. Standard library only.
"""
import argparse
import glob
import json
import os
import statistics
import sys
from collections import Counter, defaultdict

GRADE_KEYS = ('temp', 'tint', 'exposure', 'contrast', 'saturation', 'shadows', 'highlights', 'blacks', 'whites',
              'lift', 'gamma', 'gain', 'vibrance', 'skin')


# ---------------------------------------------------------------------------------------------------------------------
# loading

def load(path):
    events = []
    with open(path, encoding='utf-8') as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                events.append(json.loads(line))
            except json.JSONDecodeError:
                continue  # a line cut by a crash
    events.sort(key=lambda e: e.get('seq', 0))
    return events


def session_files(root):
    files = glob.glob(os.path.join(root, 'events', '*', '*', '*.jsonl'))
    files.sort(key=lambda p: os.path.basename(p))  # names start with the UTC start time
    return files


def session_id(path):
    base = os.path.basename(path)[:-len('.jsonl')]
    return base.split('_', 1)[1] if '_' in base else base


# ---------------------------------------------------------------------------------------------------------------------
# readable timeline

def actor_of(e):
    a = e.get('actor') or {}
    s = a.get('kind', '?')
    if a.get('task'):
        s += ':' + a['task']
    if a.get('proposal') or e.get('proposal'):
        s += '@' + (a.get('proposal') or e.get('proposal'))
    return s


def clip_name(op):
    c = op.get('clip') or {}
    return c.get('name') or ('#%s' % c.get('id')) if c else ''


def describe_op(op):
    k = op.get('op')
    name = clip_name(op)
    if k == 'trim':
        b, a = op.get('before', {}), op.get('after', {})
        if op.get('edge') == 'both':
            return 'trim %s in %+d out %+d' % (name, op.get('frames_in', 0), op.get('frames_out', 0))
        return 'trim %s%s %s %+df (%s..%s -> %s..%s)' % (name, track_of(op), op.get('edge'), op.get('frames', 0), b.get('in'), b.get('out'), a.get('in'), a.get('out'))
    if k == 'move':
        b, a = op.get('before', {}), op.get('after', {})
        return 'move %s %s@%s -> %s@%s' % (name, b.get('track'), b.get('position'), a.get('track'), a.get('position'))
    if k == 'shift':
        return 'shift %d clips %+df' % (len(op.get('clips', [])), op.get('frames', 0))
    if k == 'cut':
        return 'cut %s [%s] at %s (source frame %s)' % (name, op.get('track'), op.get('at'), op.get('source_frame'))
    if k in ('insert', 'delete'):
        r = op.get('after') or op.get('before') or {}
        return '%s %s %s@%s [%s..%s]' % (k, name, r.get('track'), r.get('position'), r.get('in'), r.get('out'))
    if k == 'slip':
        return 'slip %s %+df' % (name, op.get('frames', 0))
    if k == 'speed':
        return 'speed %s %s -> %s' % (name, op.get('speed_before'), op.get('speed_after'))
    if k == 'effect_param':
        parts = []
        for c in op.get('changes', []):
            if c.get('param') == 'av.file':
                continue
            if c.get('param') == 'kdenlive:agentic.grade':
                parts.append('grade ' + grade_change(c.get('before'), c.get('after')))
                continue
            parts.append('%s %s -> %s' % (c.get('param'), short(c.get('before')), short(c.get('after'))))
        return '%s on %s%s: %s' % (op.get('effect'), name, track_of(op), '; '.join(parts))
    if k in ('effect_add', 'effect_remove'):
        return '%s %s on %s' % (k.replace('effect_', ''), op.get('effect'), name)
    if k == 'sequence_rename':
        return 'sequence renamed "%s" -> "%s"' % (op.get('before'), op.get('after'))
    if k in ('group', 'ungroup'):
        return '%s %s' % (k, ','.join(op.get('members', [])))
    if k and k.startswith(('guide_', 'marker_', 'track_')):
        rest = {x: y for x, y in op.items() if x not in ('op', 'clip')}
        return '%s %s %s' % (k, name, json.dumps(rest, ensure_ascii=False)[:120])
    if k == 'clip_property':
        return 'clip %s: %s' % (name, '; '.join('%s %s -> %s' % (c.get('property'), short(c.get('before')), short(c.get('after')))
                                             for c in op.get('changes', [])))
    return json.dumps(op, ensure_ascii=False)[:160]


def track_of(op):
    r = op.get('after') or op.get('before') or {}
    return ' [%s]' % r['track'] if isinstance(r, dict) and r.get('track') else ''


def grade_change(before, after):
    """Only what changed in a grade dict: numbers as before -> after (delta), other values as before -> after."""
    b, a = grade_dict(before), grade_dict(after)
    if not b and not a:
        return '%s -> %s' % (short(before), short(after))
    parts = []
    for key in sorted(set(b) | set(a)):
        x, y = b.get(key), a.get(key)
        if x == y:
            continue
        if isinstance(x, (int, float)) and isinstance(y, (int, float)):
            parts.append('%s %.3g -> %.3g (%+.3g)' % (key, x, y, y - x))
        elif isinstance(y, (int, float)) and x is None:
            parts.append('%s set %.3g' % (key, y))
        else:
            parts.append('%s %s -> %s' % (key, short(json.dumps(x), 40), short(json.dumps(y), 40)))
    return ', '.join(parts) if parts else '(no change)'


def short(v, n=70):
    s = '' if v is None else str(v)
    return s if len(s) <= n else s[:n - 1] + '…'


def describe(e, t0):
    t = e.get('type')
    mono = (e.get('t') or {}).get('mono_ns', 0) / 1e9
    head = '%8.1fs %-14s' % (mono - t0, actor_of(e))
    if t == 'tool.call':
        args = json.dumps(e.get('args', {}), ensure_ascii=False)
        ok = 'ok' if e.get('ok') else 'FAILED %s' % short(e.get('error'), 80)
        return '%s call %s %s -> %s' % (head, e.get('tool'), short(args, 110), ok)
    if t == 'timeline.edit':
        cause = (e.get('cause') or [{}])[0]
        ops = e.get('ops', [])
        lines = ['%s edit "%s" [%s %s]' % (head, e.get('sequenceName'), cause.get('kind'), cause.get('text'))]
        for op in ops[:6]:
            lines.append(' ' * 24 + '- ' + describe_op(op))
        if len(ops) > 6:
            lines.append(' ' * 24 + '- ... %d more' % (len(ops) - 6))
        return '\n'.join(lines)
    if t == 'library.edit':
        return '\n'.join(['%s library edit' % head] + [' ' * 24 + '- ' + describe_op(op) for op in e.get('ops', [])[:6]])
    if t == 'chat.user_message':
        return '%s ARTIST: "%s"' % (head, short(e.get('text'), 300))
    if t == 'chat.agent_message':
        return '%s AGENT: "%s"' % (head, short(e.get('text'), 300))
    if t == 'grade.options':
        ev = e.get('event')
        if ev == 'shown':
            opts = ', '.join('%s %s' % (o.get('letter'), o.get('name')) for o in e.get('options', []))
            frames = ', '.join('%s@%ss' % (f.get('name'), f.get('time')) for f in e.get('frames', []))
            return '%s grade options shown: %s | frames: %s' % (head, opts, frames)
        if ev == 'chosen':
            c = e.get('chosen', {})
            return '%s grade option CHOSEN %s %s (offered %d, rejected %s, %.1fs to choose)' % (
                head, c.get('letter'), c.get('name'), len(e.get('offered', [])), ','.join(e.get('rejected', [])), (e.get('msToChoose') or 0) / 1000)
        if ev == 'refined':
            return '%s grade option refined from %s: "%s"' % (head, e.get('parent'), e.get('prompt'))
        return '%s grade options %s' % (head, ev)
    if t == 'proposal.lifecycle':
        extra = ''
        if e.get('diff'):
            extra = ' | ' + '; '.join((e['diff'].get('lines') or [])[:4])
        elif e.get('lines'):
            extra = ' | ' + '; '.join(e['lines'][:4])
        return '%s proposal %s %s "%s" (%.0fs since begin, %s previews)%s' % (
            head, e.get('proposal', ''), e.get('event'), short(e.get('request'), 60), (e.get('msSinceBegin') or 0) / 1000, e.get('previews', 0), extra)
    if t in ('undo.push',):
        return '%s undo step "%s"' % (head, e.get('text'))
    if t in ('undo.undo', 'undo.redo'):
        return '%s %s %s' % (head, t.split('.')[1].upper(), ', '.join(e.get('commands', [])[:3]))
    if t == 'ui.action':
        return '%s action %s' % (head, e.get('name'))
    if t in ('view.seek', 'view.scrub'):
        return '%s %s %s %s -> %s' % (head, t.split('.')[1], e.get('monitor'), e.get('from'), e.get('to'))
    if t == 'chat.card_event':
        return '%s card %s: %s %s' % (head, e.get('card'), e.get('name'), short(json.dumps(e.get('data', {}), ensure_ascii=False), 100))
    return '%s %s' % (head, t)


def attach_edits(events):
    """Structured edit events are recorded when the gesture ends (after a short quiet time), so they can come after the
    next call; put each right after the tool call it belongs to (same actor.call), keeping the rest in order."""
    calls = {}
    for i, e in enumerate(events):
        if e.get('type') == 'tool.call':
            calls.setdefault((e.get('actor') or {}).get('call'), i)
    placed = defaultdict(list)
    rest = []
    for i, e in enumerate(events):
        c = (e.get('actor') or {}).get('call')
        if e.get('type') in ('timeline.edit', 'library.edit') and c in calls and calls[c] < i:
            placed[calls[c]].append(e)
        else:
            rest.append((i, e))
    out = []
    for i, e in rest:
        out.append(e)
        out.extend(placed.get(i, []))
    return out


def timeline(events, verbose=False):
    if not events:
        return ''
    events = attach_edits(events)
    t0 = (events[0].get('t') or {}).get('mono_ns', 0) / 1e9
    quiet = {'tool.deferred', 'timeline.select', 'project.attach', 'view.play', 'view.pause'}
    out = []
    for e in events:
        t = e.get('type')
        if not verbose:
            if t in quiet or t in ('view.seek', 'view.scrub', 'undo.push'):
                continue
            if t == 'tool.call' and e.get('effect') in ('read', 'view'):
                continue
        out.append(describe(e, t0))
    return '\n'.join(out)


# ---------------------------------------------------------------------------------------------------------------------
# taste digest

def grade_dict(s):
    if not s:
        return {}
    try:
        d = json.loads(s)
        return d if isinstance(d, dict) else {}
    except (ValueError, TypeError):
        return {}


def level_db(v):
    # volume "level" is keyframed: "0=-3" or "-3"
    if v is None:
        return None
    s = str(v).split(';')[-1]
    s = s.split('=')[-1]
    try:
        return float(s)
    except ValueError:
        return None


def collect(sessions):
    st = {
        'trims': defaultdict(list),        # edge -> [frames] (artist)
        'trims_after_agent': defaultdict(list),
        'cuts': 0, 'moves': 0, 'deletes': 0, 'inserts': 0, 'speed': [],
        'grade': defaultdict(list),        # key -> [delta] (artist changes of the grade)
        'grade_abs': defaultdict(list),    # key -> [value] final values the artist set
        'gain': [],                        # artist gain changes in dB
        'chosen': [], 'offered': 0, 'choose_ms': [], 'refines': [],
        'proposals': Counter(), 'proposal_requests': [], 'proposal_ms': [],
        'requests': [], 'sessions': 0, 'edits_by_actor': Counter(), 'undo_of_agent': 0,
    }
    for events in sessions:
        st['sessions'] += 1
        agent_touched = set()  # clip uuids the agent / system edited
        calls = {}
        for e in events:
            if e.get('type') == 'tool.call':
                a = e.get('actor') or {}
                calls[a.get('call')] = (e.get('tool'), a.get('origin', ''))
        for e in events:
            t = e.get('type')
            kind = (e.get('actor') or {}).get('kind')
            if t == 'timeline.edit':
                causes = e.get('cause') or []
                ckind = causes[0].get('kind') if causes else ''
                ctext = causes[0].get('text', '') if causes else ''
                st['edits_by_actor'][kind] += 1
                if kind in ('agent', 'system'):
                    for op in e.get('ops', []):
                        u = (op.get('clip') or {}).get('uuid')
                        if u:
                            agent_touched.add(u)
                    continue
                if kind != 'user' or ckind in ('undo', 'redo'):
                    continue
                tool, origin = calls.get((e.get('actor') or {}).get('call'), ('', ''))
                # applying a grade option is a choice (counted from grade.options events), not a hand adjustment
                option_apply = 'GradeOptions' in origin or ' look ' in (' ' + ctext.lower() + ' ') and ctext.startswith('Apply look')
                seen = set()  # video and audio halves of one clip are one edit
                for op in e.get('ops', []):
                    k = op.get('op')
                    u = (op.get('clip') or {}).get('uuid') or (op.get('clip') or {}).get('id')
                    key = (k, u, op.get('edge'), op.get('frames'), op.get('effect'))
                    if key in seen:
                        continue
                    seen.add(key)
                    if k == 'trim':
                        if op.get('edge') in ('in', 'out'):
                            st['trims'][op['edge']].append(op.get('frames', 0))
                            if u in agent_touched:
                                st['trims_after_agent'][op['edge']].append(op.get('frames', 0))
                    elif k == 'cut':
                        st['cuts'] += 1
                    elif k in ('move', 'shift'):
                        st['moves'] += 1
                    elif k == 'delete':
                        st['deletes'] += 1
                    elif k == 'insert':
                        st['inserts'] += 1
                    elif k == 'speed':
                        st['speed'].append(op.get('speed_after'))
                    elif k == 'effect_param':
                        for c in op.get('changes', []):
                            p = c.get('param')
                            if p == 'kdenlive:agentic.grade':
                                if option_apply:
                                    continue
                                b, a = grade_dict(c.get('before')), grade_dict(c.get('after'))
                                for gk in set(b) & set(a):
                                    if gk == 'version':
                                        continue
                                    if isinstance(a[gk], (int, float)) and isinstance(b[gk], (int, float)):
                                        d = a[gk] - b[gk]
                                        if abs(d) > 1e-6:
                                            st['grade'][gk].append(d)
                                            st['grade_abs'][gk].append(a[gk])
                            elif op.get('effect') == 'volume' and p == 'level':
                                b, a = level_db(c.get('before')), level_db(c.get('after'))
                                if b is not None and a is not None and abs(a - b) > 1e-6:
                                    st['gain'].append(a - b)
            elif t == 'undo.undo' and kind == 'user':
                # the artist undid something the agent or set-up did (best effort: by command text)
                pass
            elif t == 'grade.options':
                ev = e.get('event')
                if ev == 'chosen' and kind == 'user':
                    c = e.get('chosen', {})
                    st['chosen'].append((c.get('kind'), (c.get('look') or {}).get('name') or c.get('name'), c.get('name')))
                    st['offered'] += len(e.get('offered', []))
                    if e.get('msToChoose'):
                        st['choose_ms'].append(e['msToChoose'])
                elif ev == 'refined':
                    # J-10: only the artist's own refinement prompts are the artist's taste (the agent refines too)
                    if e.get('prompt') and kind == 'user':
                        st['refines'].append(e['prompt'])
            elif t == 'proposal.lifecycle':
                ev = e.get('event')
                if ev in ('merge', 'discard'):
                    st['proposals'][ev] += 1
                    st['proposal_requests'].append((ev, e.get('request')))
                    if e.get('msSinceBegin'):
                        st['proposal_ms'].append(e['msSinceBegin'])
                elif ev == 'undo_merge':
                    st['proposals']['undo_merge'] += 1
            elif t == 'chat.user_message':
                txt = (e.get('text') or '').strip()
                if txt:
                    st['requests'].append(txt)
    return st


def stat_line(vals, unit='', fmt='%+.1f'):
    if not vals:
        return ''
    if len(vals) == 1:
        return (fmt + '%s (once)') % (vals[0], unit)
    med = statistics.median(vals)
    return ('median ' + fmt + '%s over %d (range ' + fmt + ' to ' + fmt + ')') % (med, unit, len(vals), min(vals), max(vals))


def digest(sessions, max_chars=3000):
    st = collect(sessions)
    L = ['Based on %d recent session(s).' % st['sessions']]
    # trims
    for edge, label in (('out', 'outgoing ends (out points)'), ('in', 'incoming starts (in points)')):
        v = st['trims'].get(edge) or []
        if v:
            longer = sum(1 for x in v if x > 0)
            L.append('- Trims of %s: %s frames; %d of %d made the clip longer.' % (label, stat_line(v, '', '%+.0f'), longer, len(v)))
        va = st['trims_after_agent'].get(edge) or []
        if va:
            L.append('  After the agent or set-up had touched the clip: %s frames.' % stat_line(va, '', '%+.0f'))
    ed = []
    for k, n in (('cuts', 'cuts'), ('moves', 'moves'), ('inserts', 'inserts'), ('deletes', 'deletions')):
        if st[k]:
            ed.append('%d %s' % (st[k], n))
    if ed:
        L.append('- Other manual edits: ' + ', '.join(ed) + '.')
    if st['speed']:
        L.append('- Speed changes to: %s.' % ', '.join(str(x) for x in st['speed'][-5:]))
    # grade
    if st['grade']:
        parts = []
        for key in sorted(st['grade'], key=lambda k: -len(st['grade'][k])):
            vals = st['grade'][key]
            parts.append('%s %s' % (key, stat_line(vals)))
        L.append('- Grade adjustments by hand (colour card; relative to the grade that was there, usually the technical base or the chosen option): '
                 + '; '.join(parts[:8]) + '.')
    # options
    if st['chosen']:
        looks = Counter(c[1] for c in st['chosen'])
        kinds = Counter(c[0] for c in st['chosen'])
        L.append('- Grade options: chose %d time(s) among %d offered in total; picks: %s (by kind: %s).' % (
            len(st['chosen']), st['offered'], ', '.join('%s x%d' % (k, n) for k, n in looks.most_common(5)),
            ', '.join('%s x%d' % (k, n) for k, n in kinds.most_common())))
        if st['choose_ms']:
            L.append('  Time to choose: median %.0f s.' % (statistics.median(st['choose_ms']) / 1000))
    if st['refines']:
        L.append('- Refinement prompts used: ' + '; '.join('"%s"' % short(r, 50) for r in st['refines'][-6:]) + '.')
    # audio
    if st['gain']:
        L.append('- Audio gain changes by hand: %s dB.' % stat_line(st['gain']))
    # proposals
    if st['proposals']:
        L.append('- Proposals: %d merged, %d discarded%s.' % (st['proposals']['merge'], st['proposals']['discard'],
                                                          (', %d merges undone' % st['proposals']['undo_merge']) if st['proposals']['undo_merge'] else ''))
        for ev, req in st['proposal_requests'][-4:]:
            L.append('  %s: "%s"' % ('merged' if ev == 'merge' else 'discarded', short(req, 80)))
    if st['requests']:
        L.append('- Recent requests in the artist\'s words: ' + ' | '.join('"%s"' % short(r, 90) for r in st['requests'][-5:]))
    if len(L) == 1:
        L.append('- No manual edits, choices or proposals recorded yet.')
    text = '\n'.join(L)
    if len(text) > max_chars:
        text = text[:max_chars - 1] + '…'
    return text


# ---------------------------------------------------------------------------------------------------------------------

def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('files', nargs='*', help='session trace files (.jsonl)')
    ap.add_argument('--traces', help='trace root (contains events/YYYY/MM/*.jsonl)')
    ap.add_argument('--session', help='one session id under --traces')
    ap.add_argument('--recent', type=int, default=0, help='the last N sessions under --traces')
    ap.add_argument('--exclude-session', default='', help='leave this session out (the one running now)')
    ap.add_argument('--timeline', action='store_true', help='print the readable timeline (default when no digest is asked for)')
    ap.add_argument('--verbose', action='store_true', help='timeline: also reads, seeks, undo pushes')
    ap.add_argument('--digest', action='store_true', help='print the taste digest')
    ap.add_argument('--digest-out', help='write the taste digest to this file (atomically)')
    ap.add_argument('--max-chars', type=int, default=3000)
    a = ap.parse_args()

    files = list(a.files)
    if a.traces:
        allf = session_files(a.traces)
        if a.session:
            files += [p for p in allf if session_id(p) == a.session]
        elif a.recent:
            files += [p for p in allf if session_id(p) != a.exclude_session][-a.recent:]
        elif not files:
            files = allf[-1:]
    if not files:
        if a.digest_out:
            # nothing recorded yet: no digest (an empty file would only cost prompt space)
            if os.path.exists(a.digest_out):
                os.remove(a.digest_out)
            return 0
        print('no trace files', file=sys.stderr)
        return 1
    sessions = [load(p) for p in files]
    want_digest = a.digest or a.digest_out
    if a.timeline or not want_digest:
        for p, ev in zip(files, sessions):
            print('=== session %s (%d events)' % (session_id(p), len(ev)))
            print(timeline(ev, a.verbose))
    if want_digest:
        d = digest(sessions, a.max_chars)
        if a.digest:
            print(d)
        if a.digest_out:
            tmp = a.digest_out + '.tmp'
            with open(tmp, 'w', encoding='utf-8') as f:
                f.write(d + '\n')
            os.chmod(tmp, 0o600)
            os.replace(tmp, a.digest_out)
    return 0


if __name__ == '__main__':
    sys.exit(main())
