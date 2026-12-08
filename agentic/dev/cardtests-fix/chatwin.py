# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""The app's window for the card checks, in chat-only mode (the default, README 23) and in classic mode.

The read-only card test kit predates the chat window: it finds and sizes `MainWindow`, which in chat-only mode is the
engine's window, kept off screen. These helpers override that in this tree:

    from chatwin import app_window, size_window, classic
    size_window(inst, 1512, 945)    # the chat window (or the old window under KDL_CLASSIC_WINDOW=1)
"""
import os
import time


def classic(inst=None):
    """True when the instance runs the old window (KDL_CLASSIC_WINDOW=1 in its environment or ours)."""
    env = getattr(inst, 'extra_env', None) or {}
    return os.environ.get('KDL_CLASSIC_WINDOW') == '1' or env.get('KDL_CLASSIC_WINDOW') == '1'


def app_window(inst):
    """The window the artist sees: the ChatWindow when there is one, else the old MainWindow."""
    ws = inst.call('windows', {})['windows']
    for cls in ('ChatWindow', 'MainWindow'):
        w = [x for x in ws if x.get('class') == cls]
        if w:
            return w[0]
    return None


def size_window(inst, w, h, settle=1.5):
    """Resize the window the artist sees (the chat window through ui.chat_window, which keeps its layout logic)."""
    win = app_window(inst)
    if win is None:
        return None
    if win.get('class') == 'ChatWindow':
        inst.call('ui.chat_window', {'size': [w, h]})
    else:
        inst.call('setprop', {'target': win['id'], 'name': 'size', 'value': [w, h]})
    time.sleep(settle)
    return win


def band_height(chat):
    """Height of the "Latest" band over the list's foot when it shows (0 otherwise). The kit's ensure_visible un-sticks
    the list, which shows the band; a control under that opaque band is not clickable (as for the artist)."""
    js = ('(function(self){var f=function(it){if(it.objectName==="jumpBand")return it;var c=it.children||[];'
          'for(var k=0;k<c.length;++k){var r=f(c[k]);if(r)return r}return null};var b=f(self);'
          'return b && b.visible ? b.height : 0})(this)')
    try:
        return int(chat.qml(js) or 0)
    except Exception:  # noqa: BLE001
        return 0


def _wait(fn, timeout=6.0, poll=0.2):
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


def click_clear(chat, cid, ctl, settle=0.15, tries=8):
    """The one card-test click: a real click on a card control, clear of the list's edges and of the opaque "Latest"
    band over the foot of the conversation (it swallows clicks there, as for the artist). `ctl` is a control rect from
    chat.controls() or its objectName. The control itself (not only its card) is scrolled into the clear part of the
    list; when it is the newest card under the band, "Latest" is clicked as the artist would. Returns the rect clicked,
    or None when the named control never showed."""
    name = ctl if isinstance(ctl, str) else ctl.get('name') or ctl.get('objectName')

    def fresh():
        if not name:
            return None
        return next(iter([x for x in chat.controls(cid, name=name) if x.get('visible', True)]), None)

    chat.ensure_visible(cid)
    r = _wait(fresh) if isinstance(ctl, str) else ctl
    if not r:
        return None
    margin = 8 + max(band_height(chat), 40)
    try:
        r = chat.ensure_visible(cid, item=r, margin=margin) or r
    except (RuntimeError, TypeError):
        r = chat.ensure_visible(cid, r) or r
    for _ in range(tries):
        r = fresh() or r
        bands = [x for x in chat.find(name='jumpBand') if x.get('visible', True)]
        vp = chat.viewport()
        top = bands[0]['y'] if bands else vp['y'] + vp['h']
        if r['y'] + r['h'] + 4 <= top and r['y'] >= vp['y']:
            break
        pill = [x for x in chat.find(name='jumpToLatest') if x.get('visible', True)]
        if bands and pill and chat.messages()[-1]['id'] == cid:
            chat.click_control(pill[0])
        else:
            chat.wheel(vp['x'] + vp['w'] / 2, vp['y'] + vp['h'] / 2, dy=-1 if r['y'] + r['h'] > top else 1)
        time.sleep(0.5)
    else:
        raise AssertionError('%s stays under the "Latest" band at the foot of the conversation' % (name or r))
    time.sleep(settle)
    chat.click_control(r)
    return r


# ---------------------------------------------------------------------------------------------- cards not instantiated
# The conversation is a ListView: a card's delegate exists only while it is near the view (cacheBuffer). When a new
# message arrives or the list re-sticks to the latest while a test asks a card that has moved away (or, under load,
# before its delegate has been created), the kit's card_eval raises "card ... is not instantiated" and card_items
# returns []. Every card query here first brings the card into view and waits for its delegate, as the artist would
# scroll to it (the index taken from the whole conversation, see _all_messages). Patched once into the kit's Chat when this module is imported (all card tests import it).
INSTANTIATE_TIMEOUT = 12.0


def _all_messages(chat):
    """The whole conversation: the app's chat.messages answers only the last 20 by default, so an index taken from that
    answer is off by (count - 20) in a longer conversation and positionViewAtIndex scrolls to the wrong row."""
    return chat.inst.call('chat.messages', {'last': 1000000}).get('messages', [])


def _bring(chat, cid, orig_items):
    """Scroll the card `cid` into the list until its delegate exists (positionViewAtIndex, as the kit's ensure_visible)."""
    try:
        ids = [m['id'] for m in _all_messages(chat)]
    except Exception:  # noqa: BLE001
        return False
    if cid not in ids:
        return False
    try:
        lid = chat._list_id()
        chat.qml('(function(l){l.stick=false; l.positionViewAtIndex(%d, 3); return true})(this)' % ids.index(cid), item=lid)
    except Exception:  # noqa: BLE001
        return False
    return True


def _patch(Chat):
    if getattr(Chat, '_chatwin_patched', False):
        return
    orig_eval, orig_items = Chat.card_eval, Chat.card_items

    def card_items(self, cid, *a, **kw):
        res = orig_items(self, cid, *a, **kw)
        if res or cid is None:
            return res
        t0 = time.time()
        while time.time() - t0 < INSTANTIATE_TIMEOUT:
            if not _bring(self, cid, orig_items):
                return res
            time.sleep(0.25)
            res = orig_items(self, cid, *a, **kw)
            if res:
                return res
        return res

    def card_eval(self, cid, js):
        t0 = time.time()
        while True:
            try:
                return orig_eval(self, cid, js)
            except LookupError:
                if time.time() - t0 > INSTANTIATE_TIMEOUT or not _bring(self, cid, orig_items):
                    raise
                time.sleep(0.25)

    Chat.card_items, Chat.card_eval, Chat._chatwin_patched = card_items, card_eval, True
    Chat.messages = _all_messages   # also the kit's ensure_visible, cards() and message(): the whole conversation


try:
    from common.cards import Chat as _KitChat  # the kit is on sys.path in every card test before this import
    _patch(_KitChat)
except ImportError:  # pragma: no cover - imported outside a card test
    pass
