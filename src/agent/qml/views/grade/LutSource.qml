/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
import QtQuick

// One 3D LUT for GradedFrame (texture provider with a `size` property), from whichever source exists:
//   1. the application's GradeService (module org.kde.kdenlive.grade): a GradeLut item per gradeId, fed with the grade
//      dict through GradeService.setGrade on every change (it bakes drafts while values move, then refines);
//   2. otherwise (standalone preview, or no grade dict) a LUT image: PNG of width size*size and height size, texel
//      (r + b*size, g) = output for grid point (r, g, b), the layout of shaders/lut3d.frag.
// `lutItem` is the item to hand to GradedFrame.lut; `ready` is true once it holds a table.
// A zero-size invisible-to-layout item: keep it in the scene (the GradeLut texture is uploaded in the scene graph sync).
Item {
    id: src
    width: 0
    height: 0
    property string gradeId: ""
    property var grade: null           // grade dict (colorsci v2); used with the GradeService
    property url image                 // LUT image fallback
    property int size: 33              // grid size of the LUT image
    property bool preferImage: false   // tests: force the image path even when the service exists
    property Item lutItem: null
    readonly property bool ready: lutItem !== null && lutItem.size > 1
    readonly property bool live: _service
    property bool _service: false
    // when the table this source waits for was asked for (ms since the epoch; 0 = it is ready or nothing was asked):
    // a card says in words when previews do not come (GO-5, G6-11)
    property double waitingSince: 0
    readonly property bool serviceFailed: _service && lutItem !== null && lutItem.serviceFailed === true
    onReadyChanged: if (ready) waitingSince = 0

    function _push() {
        if (_service && lutItem && grade && gradeId.length) {
            lutItem.push(grade)
            if (!ready && !waitingSince) waitingSince = Date.now()
        }
    }
    function retry() { waitingSince = 0; _push() }
    onGradeChanged: _push()
    onGradeIdChanged: if (_service && lutItem) { lutItem.gradeId = gradeId; _push() }

    Component.onCompleted: {
        if (!preferImage && grade && gradeId.length) {
            // compiled once per engine (cached by URL); Error where the grade module is missing (preview harness)
            var comp = Qt.createComponent("GradeLutItem.qml")
            if (comp.status === Component.Ready) {
                lutItem = comp.createObject(src, { gradeId: gradeId })
                if (lutItem) {
                    _service = true
                    _push()
                }
            }
        }
        if (!lutItem)
            lutItem = imageLut.createObject(src)
    }

    Component {
        id: imageLut
        Image {
            // texelFetch in the shader: no filtering, no scaling, no mipmaps; decoded once and shared via the cache
            visible: false
            source: src.image
            asynchronous: true
            cache: true
            smooth: false
            mipmap: false
            readonly property int size: status === Image.Ready && implicitHeight === src.size ? src.size
                                      : status === Image.Ready ? implicitHeight : 0
        }
    }
}
