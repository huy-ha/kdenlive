/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
import QtQuick
import QtQuick.Layouts
import "."
import "controls"

// Multi-line message field. Return sends, Shift+Return inserts a new line. Attachments are chips above the field
// (attach() from a card, or drop with Option held); context chips show what a request applies to (chat.context).
Rectangle {
    id: composer
    property var attachments: []
    property alias text: field.text
    signal sent(string id)

    function attach(item) {
        var list = attachments.slice()
        list.push(item)
        attachments = list
    }
    function focusField() { field.forceActiveFocus() }
    function send() {
        var t = field.text.trim()
        if (t.length === 0 && attachments.length === 0)
            return
        var id = chat.send(t, attachments)
        field.text = ""
        attachments = []
        sent(id)
    }

    color: Theme.surface
    implicitHeight: col.implicitHeight + 2 * Theme.spacing

    Rectangle { anchors.top: parent.top; width: parent.width; height: Theme.borderWidth; color: Theme.separator }

    ColumnLayout {
        id: col
        anchors.fill: parent
        anchors.margins: Theme.spacing
        anchors.leftMargin: Theme.margin
        anchors.rightMargin: Theme.margin
        spacing: Theme.spacingSmall

        Flow {
            Layout.fillWidth: true
            spacing: Theme.spacingSmall
            visible: (chat.context || []).length > 0 || composer.attachments.length > 0
            Repeater {
                model: chat.context || []
                Chip {
                    text: modelData.label
                    icon: modelData.kind === "sequence" ? "▭" : modelData.kind === "selection" ? "◧" : "◷"
                    tint: Theme.accentSoft
                }
            }
            Repeater {
                model: composer.attachments
                Chip {
                    text: modelData.name || modelData.path || String(modelData)
                    icon: "▣"
                    removable: true
                    onRemoveClicked: {
                        var list = composer.attachments.slice()
                        list.splice(index, 1)
                        composer.attachments = list
                    }
                }
            }
        }

        RowLayout {
            Layout.fillWidth: true
            spacing: Theme.spacing
            Rectangle {
                Layout.fillWidth: true
                Layout.preferredHeight: Math.max(Theme.composerMinHeight, Math.min(Theme.composerMaxHeight, field.contentHeight + 2 * Theme.spacing + 2))
                radius: Theme.radius
                color: Theme.bg
                border.width: Theme.borderWidth
                border.color: field.activeFocus ? Theme.focusRing : Theme.border
                Behavior on border.color { ColorAnimation { duration: Theme.durationFast } }
                Flickable {
                    id: flick
                    anchors.fill: parent
                    anchors.margins: Theme.spacing
                    contentHeight: field.contentHeight
                    clip: true
                    boundsBehavior: Flickable.StopAtBounds
                    function ensureVisible(r) {
                        if (contentY >= r.y) contentY = r.y
                        else if (contentY + height <= r.y + r.height) contentY = r.y + r.height - height
                    }
                    TextEdit {
                        id: field
                        objectName: "composerField"
                        width: flick.width
                        wrapMode: TextEdit.Wrap
                        color: Theme.text
                        selectionColor: Theme.accent
                        selectedTextColor: Theme.textOnAccent
                        font.family: Theme.fontFamily
                        font.pixelSize: Theme.fontSize
                        persistentSelection: true
                        onCursorRectangleChanged: flick.ensureVisible(cursorRectangle)
                        Keys.onPressed: function (event) {
                            if ((event.key === Qt.Key_Return || event.key === Qt.Key_Enter) && !(event.modifiers & Qt.ShiftModifier)) {
                                composer.send()
                                event.accepted = true
                            }
                        }
                        Text {
                            visible: field.text.length === 0 && !field.preeditText
                            text: "Describe what you want to make, or drop footage here"
                            color: Theme.textTertiary
                            font: field.font
                        }
                    }
                }
            }
            Rectangle {
                id: sendButton
                Layout.alignment: Qt.AlignBottom
                Layout.bottomMargin: (Theme.composerMinHeight - height) / 2
                width: Theme.controlHeightLarge - 4
                height: width
                radius: width / 2
                readonly property bool canSend: field.text.trim().length > 0 || composer.attachments.length > 0
                color: canSend ? Theme.accent : Theme.cardRaised
                Behavior on color { ColorAnimation { duration: Theme.durationFast } }
                Text {
                    anchors.centerIn: parent
                    text: "↑"
                    color: sendButton.canSend ? Theme.textOnAccent : Theme.textTertiary
                    font.pixelSize: Theme.fontSizeLarge
                    font.weight: Theme.fontWeightBold
                }
                MouseArea { anchors.fill: parent; cursorShape: Qt.PointingHandCursor; onClicked: composer.send() }
            }
        }
    }
}
