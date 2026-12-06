#!/usr/bin/env python3
"""duettheme: static check of the duet look (src/agent/DESIGN.md D1).

Fails unless: the Theme has two variants with dark as the default (the app never switches by itself); every text token
reaches 4.5:1 on every surface it is drawn on, in both variants; the picture's surround (well) is neutral grey; the
product's name lives in ONE setting (ChatController::productName) and is shown in the composer and the window title.
Usage: duettheme.py [--out DIR]  (exit 0 = pass)
"""
import argparse, json, os, re, sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..', '..'))
THEME = os.path.join(ROOT, 'src/agent/qml/Theme.qml')


def tokens(variant):
    src = open(THEME).read()
    out = {}
    for m in re.finditer(r'readonly property color (\w+):\s*([^\n/]+)', src):
        name, expr = m.group(1), m.group(2).strip()
        t = re.match(r'light \? "(#[0-9a-fA-F]{6})" : "(#[0-9a-fA-F]{6})"', expr)
        if t:
            out[name] = t.group(1) if variant == 'light' else t.group(2)
        elif re.match(r'"#[0-9a-fA-F]{6}"$', expr):
            out[name] = expr.strip('"')
        elif re.match(r'\w+$', expr):
            out[name] = ('ref', expr)
    for k, v in list(out.items()):
        while isinstance(v, tuple):
            v = out.get(v[1], None)
        out[k] = v
    return {k: v for k, v in out.items() if v}


def lum(h):
    c = [int(h[i:i + 2], 16) / 255 for i in (1, 3, 5)]
    c = [x / 12.92 if x <= 0.04045 else ((x + 0.055) / 1.055) ** 2.4 for x in c]
    return 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2]


def ratio(a, b):
    la, lb = sorted((lum(a), lum(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


PAIRS = [(t, s) for t in ('textPrimary', 'textAgent', 'text2', 'text3') for s in ('canvas', 'panel', 'bar', 'bubbleTheirs')]
PAIRS += [('bubbleMineText', 'bubbleMine'), ('primaryText', 'primaryFill'), ('textPrimary', 'control')]
PAIRS += [(s, b) for s in ('statusReady', 'statusNeedsYou', 'statusWorking') for b in ('canvas', 'panel')]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--out')
    a = ap.parse_args()
    fails, report = [], {}
    src = open(THEME).read()
    if 'chat.appearance === "light"' not in src or ': false' not in src.split('readonly property bool light')[1].split('\n')[0]:
        fails.append('Theme: no variant, or dark is not the default')
    cc = open(os.path.join(ROOT, 'src/agent/chatcontroller.cpp')).read()
    if 'QStringLiteral("dark")' not in cc or 'agentic/appearance' not in cc:
        fails.append('ChatController: appearance setting missing or not dark by default')
    for v in ('dark', 'light'):
        tk = tokens(v)
        report[v] = {}
        for t, s in PAIRS:
            if t not in tk or s not in tk:
                fails.append(f'{v}: token missing {t} or {s}')
                continue
            r = round(ratio(tk[t], tk[s]), 2)
            report[v][f'{t} on {s}'] = r
            if r < 4.5:
                fails.append(f'{v}: {t} {tk[t]} on {s} {tk[s]} is {r}:1 (< 4.5)')
        w = tk.get('well', '')
        if not (w and w[1:3] == w[3:5] == w[5:7]):
            fails.append(f'{v}: the picture surround is not neutral grey ({w})')
        report[v]['canvas luminance'] = round(lum(tk['canvas']), 4)
        report[v]['well luminance'] = round(lum(tk['well']), 4)
    # one name, one place
    hits = []
    for d, _, fs in os.walk(os.path.join(ROOT, 'src')):
        for f in fs:
            if f.endswith(('.qml', '.cpp', '.h', '.js')):
                p = os.path.join(d, f)
                if '"Dailies"' in open(p, errors='ignore').read():
                    hits.append(os.path.relpath(p, ROOT))
    if hits != ['src/agent/chatcontroller.cpp']:
        fails.append(f'the product name is hard-coded outside its one setting: {hits}')
    if '"Message " + Theme.productName' not in open(os.path.join(ROOT, 'src/agent/qml/Composer.qml')).read():
        fails.append('composer placeholder does not say "Message <name>"')
    if 'ChatController::productName()' not in open(os.path.join(ROOT, 'src/agent/chatdock.cpp')).read():
        fails.append('window title does not carry the product name')
    # [integration] the default window (README 22.6): on a 1512 x 982 display the Chat workspace's chat dock is wide enough
    # for the films sidebar and the conversation side by side, and for a thread beside them at their minimum widths
    try:
        lay = json.load(open(os.path.join(ROOT, 'data', 'layouts', 'chat.json')))
        top = lay['mainWindows'][0]['multiSplitterLayout']['layout']['children']
        frac = next(c['sizingInfo']['percentageWithinParent'] for c in top if c.get('guestId') and c['guestId'] in
                    lay['mainWindows'][0]['multiSplitterLayout']['frames'] and
                    lay['mainWindows'][0]['multiSplitterLayout']['frames'][c['guestId']]['objectName'] == 'chat')
        src = open(THEME).read()
        num = lambda n: int(re.search(r'property int %s: (\d+)' % n, src).group(1))
        chat_w = frac * (1512 - 4)
        need = num('sidebarMin') + num('conversationMin') + num('threadMin') + 2 * num('dividerWidth')
        report['defaultChatWidth'] = round(chat_w)
        if chat_w < max(num('foldWidth'), need):
            fails.append(f'the default chat is {chat_w:.0f} px on a 1512 px display: below the three panes ({need}) or the fold ({num("foldWidth")})')
    except (OSError, KeyError, StopIteration, AttributeError, ValueError) as e:
        fails.append(f'the default layout could not be read: {e}')
    report['fails'] = fails
    if a.out:
        os.makedirs(a.out, exist_ok=True)
        json.dump(report, open(os.path.join(a.out, 'duettheme.json'), 'w'), indent=1)
    print(json.dumps(report, indent=1))
    print('PASS' if not fails else 'FAIL')
    return 1 if fails else 0


if __name__ == '__main__':
    sys.exit(main())
