/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
import QtQuick
import "../.."
import "../../controls"

// A short prompt inside a card ("Ask for a revision", "None of these, because ..."): a well field that grows from one
// line to maxLines, Return sends, Shift+Return adds a line, Esc clears and then gives focus back. The send button is
// an IconButton so the field also works without a keyboard. Not a generic control: it lives with the agent cards.
FocusScope {
    id: pf
    property alias text: input.text
    property string placeholder: ""
    property bool busy: false
    property int maxLines: 4
    property string sendTooltip: "Send"
    signal submitted(string text)

    function submit() {
        var t = input.text.trim()
        if (!t.length || busy || !enabled) return
        submitted(t)
    }
    function clear() { input.text = "" }

    implicitWidth: Theme.menuWidth
    implicitHeight: Math.max(Theme.controlHeight,
                             Math.min(input.contentHeight, maxLines * input.font.pixelSize * Theme.lineHeight) + 2 * Theme.space2)
    opacity: enabled ? 1 : Theme.disabledOpacity
    activeFocusOnTab: true

    Rectangle {
        anchors.fill: parent
        radius: Theme.radiusSmall
        color: Theme.field
        border.width: Theme.borderWidth
        border.color: input.activeFocus ? Theme.accent : hover.containsMouse ? Theme.hairlineStrong : Theme.hairline
        Behavior on border.color { ColorAnimation { duration: Theme.durationFast } }
    }
    MouseArea { id: hover; anchors.fill: parent; hoverEnabled: true; cursorShape: Qt.IBeamCursor; onClicked: input.forceActiveFocus() }
    Flickable {
        id: flick
        anchors { left: parent.left; leftMargin: Theme.space3; right: send.left; rightMargin: Theme.space2
                  top: parent.top; topMargin: Theme.space2; bottom: parent.bottom; bottomMargin: Theme.space2 }
        contentWidth: width
        contentHeight: input.contentHeight
        clip: true
        interactive: contentHeight > height
        boundsBehavior: Flickable.StopAtBounds
        function ensureVisible(r) {
            if (contentY >= r.y) contentY = r.y
            else if (contentY + height <= r.y + r.height) contentY = r.y + r.height - height
        }
        TextEdit {
            id: input
            width: flick.width
            focus: true
            wrapMode: TextEdit.Wrap
            color: Theme.textPrimary
            selectionColor: Theme.accent
            selectedTextColor: Theme.textOnAccent
            font.family: Theme.fontFamily
            font.pixelSize: Theme.fontSizeLabel
            readOnly: pf.busy
            selectByMouse: true
            persistentSelection: false
            onCursorRectangleChanged: flick.ensureVisible(cursorRectangle)
            Keys.onPressed: (e) => {
                if ((e.key === Qt.Key_Return || e.key === Qt.Key_Enter) && !(e.modifiers & Qt.ShiftModifier)) {
                    pf.submit(); e.accepted = true
                } else if (e.key === Qt.Key_Escape) {
                    if (text.length) text = ""; else input.focus = false
                    e.accepted = true
                }
            }
            UiText {
                visible: !input.text.length && !input.preeditText.length
                text: pf.placeholder
                color: Theme.text3
                width: parent.width
                elide: Text.ElideRight
            }
        }
    }
    IconButton {
        id: send
        anchors { right: parent.right; rightMargin: Theme.space1; bottom: parent.bottom; bottomMargin: (Theme.controlHeight - height) / 2 }
        small: true
        icon: "send"
        tooltip: pf.sendTooltip + "  (Return)"
        enabled: input.text.trim().length > 0 && pf.enabled
        busy: pf.busy
        activeFocusOnTab: false
        onClicked: pf.submit()
    }
}
