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

    function _push() {
        if (_service && lutItem && grade && gradeId.length)
            lutItem.push(grade)
    }
    onGradeChanged: _push()
    onGradeIdChanged: if (_service && lutItem) { lutItem.gradeId = gradeId; _push() }

    Component.onCompleted: {
        if (!preferImage && grade && gradeId.length) {
            try {
                lutItem = Qt.createQmlObject(
                    'import QtQuick\nimport org.kde.kdenlive.grade\n'
                    + 'GradeLut { width: 0; height: 0; function push(g) { return GradeService.setGrade(gradeId, g) } }',
                    src, "LutSource.GradeLut")
                lutItem.gradeId = gradeId
                _service = true
                _push()
            } catch (e) {
                lutItem = null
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
