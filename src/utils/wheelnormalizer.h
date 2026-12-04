/*
    SPDX-FileCopyrightText: 2026 Kdenlive contributors
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/

#pragma once

#include <QObject>
#include <QPoint>
#include <QPointF>
#include <QtQml/qqmlregistration.h>

/**
 * @class WheelNormalizer
 * @brief Turns wheel events from mice and trackpads into whole steps (macopt wheel-normalizer).
 *
 * - events with both deltas null (trackpad phase begin/end, compat events) never step;
 * - the accumulator is cleared on ScrollBegin / ScrollEnd and on a null event without phase;
 * - when pixelDelta is set (trackpad, Magic Mouse) one step is @p pixelsPerStep pixels,
 *   otherwise one step is one wheel notch (120 angle units), as before;
 * - the dominant axis is used, so a horizontal swipe steps both ways.
 * A positive result means the wheel / fingers moved "up" (or left), the sign of angleDelta.
 */
class WheelNormalizer : public QObject
{
    Q_OBJECT
    QML_ELEMENT

public:
    explicit WheelNormalizer(QObject *parent = nullptr);
    /** @brief Feed one event, return the whole steps it completes. */
    Q_INVOKABLE int steps(const QPoint &angleDelta, const QPointF &pixelDelta, int phase, qreal pixelsPerStep);
    Q_INVOKABLE void reset();
    /** @brief true if the event carries no delta at all (should be ignored). */
    Q_INVOKABLE static bool isNull(const QPoint &angleDelta, const QPointF &pixelDelta);

private:
    qreal m_accumulated{0.};
};
