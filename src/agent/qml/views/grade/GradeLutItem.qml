/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
import QtQuick
import org.kde.kdenlive.grade

// The service-backed LUT of LutSource, as a file so the engine compiles it once (Qt.createComponent caches it by URL);
// a string given to Qt.createQmlObject is compiled again for every LUT, 36 times per grade-options card.
GradeLut {
    width: 0
    height: 0
    function push(g) { return GradeService.setGrade(gradeId, g) }
    // the service could not be started (GO-5): previews will not come until it is started again
    readonly property bool serviceFailed: GradeService.failed
    readonly property string serviceError: GradeService.lastError
    function restartService() { GradeService.restart() }
}
