/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/

#pragma once

#include <QJsonArray>
#include <QJsonObject>
#include <QString>
#include <memory>

class TimelineItemModel;

/*
 * [two-tier] Targets the editor resolves at call time (README 9.5), so that a model never has to compute clip ids:
 *   selection, playhead (the clip under it), nearest_cut, cut:<n> (between clip n and n+1), clip:<n>, first_clip,
 *   last_clip, clip_in:<n>, clip_out:<n>, music, sequence.
 * "Clip n" counts the clips of the sequence's main picture track (the video track with the most clips), 1-based, in
 * timeline order. The compact editor state numbers clips the same way.
 */
namespace AgentTargets {
/** clip ids of the main picture track in timeline order */
QList<int> mainClips(const std::shared_ptr<TimelineItemModel> &t);
/** the audio clip that is not the partner of a picture clip (the longest one): the music bed; -1 if none */
int musicClip(const std::shared_ptr<TimelineItemModel> &t);
/** the playhead of the timeline viewer (frames) */
int playhead();
/** Resolves @p target for @p panel (trim, color, audio). Result: {target, clipId?, edge?, clipIds?, n?, label}; on
 *  failure an empty object and @p error. A plain integer string is taken as a clip id. */
QJsonObject resolve(const std::shared_ptr<TimelineItemModel> &t, const QString &target, const QString &panel, QString *error);
}
