/*
    SPDX-FileCopyrightText: 2026 Kdenlive contributors
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/

#include "wheelnormalizer.h"

#include <QWheelEvent>
#include <cmath>

WheelNormalizer::WheelNormalizer(QObject *parent)
    : QObject(parent)
{
}

bool WheelNormalizer::isNull(const QPoint &angleDelta, const QPointF &pixelDelta)
{
    return angleDelta.isNull() && pixelDelta.isNull();
}

void WheelNormalizer::reset()
{
    m_accumulated = 0.;
}

int WheelNormalizer::steps(const QPoint &angleDelta, const QPointF &pixelDelta, int phase, qreal pixelsPerStep)
{
    if (phase == Qt::ScrollBegin) {
        reset();
    }
    if (isNull(angleDelta, pixelDelta)) {
        if (phase == Qt::ScrollEnd || phase == Qt::NoScrollPhase) {
            reset();
        }
        return 0;
    }
    qreal stepDelta;
    if (!pixelDelta.isNull() && pixelsPerStep > 0.) {
        const qreal d = std::abs(pixelDelta.x()) > std::abs(pixelDelta.y()) ? pixelDelta.x() : pixelDelta.y();
        stepDelta = d / pixelsPerStep;
    } else {
        const int d = std::abs(angleDelta.x()) > std::abs(angleDelta.y()) ? angleDelta.x() : angleDelta.y();
        stepDelta = qreal(d) / QWheelEvent::DefaultDeltasPerStep;
    }
    // A reversal starts a new count instead of first paying back the leftover
    if ((stepDelta > 0) != (m_accumulated > 0) && m_accumulated != 0.) {
        m_accumulated = 0.;
    }
    m_accumulated += stepDelta;
    const int whole = int(std::trunc(m_accumulated));
    m_accumulated -= whole;
    return whole;
}
