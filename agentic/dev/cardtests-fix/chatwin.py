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


def click_clear(chat, cid, ctl, settle=0.15):
    """Scroll the control itself (not only its card) clear of the list's edges and of the "Latest" band, then click
    its centre where it is now. Returns the rect clicked."""
    margin = 8 + max(band_height(chat), 40)
    try:
        r = chat.ensure_visible(cid, item=ctl, margin=margin)
    except RuntimeError:
        r = chat.ensure_visible(cid, item=ctl)
    time.sleep(settle)
    chat.click_control(r)
    return r
