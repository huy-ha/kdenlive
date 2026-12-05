/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/

#include "agenttargets.h"
#include "tools_common.h"

#include "core.h"
#include "timeline2/model/timelineitemmodel.hpp"

#include <QRegularExpression>

namespace {
QList<int> sortedClips(const std::shared_ptr<TimelineItemModel> &t, int trackId)
{
    const std::unordered_set<int> items = t->getItemsInRange(trackId, 0, -1, false);
    QList<int> out;
    for (int id : items) {
        if (t->isClip(id)) {
            out << id;
        }
    }
    std::sort(out.begin(), out.end(), [&](int a, int b) { return t->getClipPosition(a) < t->getClipPosition(b); });
    return out;
}

QString label(const std::shared_ptr<TimelineItemModel> &t, int clipId)
{
    const QJsonObject f = AgentTools::clipFacts(t, clipId, false);
    return f.value(QLatin1String("name")).toString();
}
} // namespace

QList<int> AgentTargets::mainClips(const std::shared_ptr<TimelineItemModel> &t)
{
    QList<int> best;
    if (!t) {
        return best;
    }
    // the video track with the most clips; on a tie the lower one (V1 before V2)
    for (int i = 0; i < t->getTracksCount(); ++i) {
        const int id = t->getTrackIndexFromPosition(i);
        if (t->isAudioTrack(id)) {
            continue;
        }
        const QList<int> c = sortedClips(t, id);
        if (c.size() > best.size()) {
            best = c;
        }
    }
    return best;
}

int AgentTargets::musicClip(const std::shared_ptr<TimelineItemModel> &t)
{
    int best = -1, bestLen = 0;
    if (!t) {
        return -1;
    }
    for (int i = 0; i < t->getTracksCount(); ++i) {
        const int id = t->getTrackIndexFromPosition(i);
        if (!t->isAudioTrack(id)) {
            continue;
        }
        for (int c : sortedClips(t, id)) {
            if (t->getClipSplitPartner(c) > -1) {
                continue;
            }
            if (t->getClipPlaytime(c) > bestLen) {
                bestLen = t->getClipPlaytime(c);
                best = c;
            }
        }
    }
    return best;
}

int AgentTargets::playhead()
{
    return pCore ? pCore->getMonitorPosition(Kdenlive::ProjectMonitor) : 0;
}

QJsonObject AgentTargets::resolve(const std::shared_ptr<TimelineItemModel> &t, const QString &targetIn, const QString &panel, QString *error)
{
    const QString target = targetIn.trimmed().toLower();
    if (target.contains(QLatin1Char(','))) {
        // several targets (audio: "clip:2,clip:3"): the union of their clips
        QJsonArray ids;
        QStringList labels;
        for (const QString &part : target.split(QLatin1Char(','), Qt::SkipEmptyParts)) {
            const QJsonObject one = resolve(t, part, panel, error);
            if (one.isEmpty()) {
                return one;
            }
            for (const QJsonValue &v : one.value(QLatin1String("clipIds")).toArray()) {
                if (!ids.contains(v)) {
                    ids.append(v);
                }
            }
            if (ids.isEmpty() && one.contains(QLatin1String("clipId"))) {
                ids.append(one.value(QLatin1String("clipId")));
            }
            labels << one.value(QLatin1String("label")).toString();
        }
        QJsonObject out{{QStringLiteral("target"), targetIn}, {QStringLiteral("clipIds"), ids}, {QStringLiteral("label"), labels.join(QStringLiteral(", "))}};
        if (panel != QLatin1String("audio") && !ids.isEmpty()) {
            out.insert(QStringLiteral("clipId"), ids.first());
        }
        return out;
    }
    const QList<int> clips = mainClips(t);
    auto nOf = [&clips](int id) { return clips.indexOf(id) + 1; };
    auto video = [&t](int id) {
        // a picture clip for trim / colour: the partner of an audio clip
        if (id > -1 && t->isAudioTrack(t->getClipTrackId(id)) && t->getClipSplitPartner(id) > -1) {
            return t->getClipSplitPartner(id);
        }
        return id;
    };
    QJsonObject out{{QStringLiteral("target"), targetIn}};
    auto clipResult = [&](int id, const QString &edge) {
        out.insert(QStringLiteral("clipId"), id);
        if (!edge.isEmpty()) {
            out.insert(QStringLiteral("edge"), edge);
        }
        if (nOf(id) > 0) {
            out.insert(QStringLiteral("n"), nOf(id));
        }
        out.insert(QStringLiteral("label"), label(t, id));
        if (panel == QLatin1String("audio")) {
            const int partner = t->isAudioTrack(t->getClipTrackId(id)) ? id : t->getClipSplitPartner(id);
            out.insert(QStringLiteral("clipIds"), QJsonArray{partner > -1 ? partner : id});
        }
        return out;
    };
    auto fail = [error](const QString &why) {
        if (error) {
            *error = why;
        }
        return QJsonObject();
    };
    const QString defaultEdge = panel == QLatin1String("trim") ? QStringLiteral("out") : QString();
    static const QRegularExpression numbered(QStringLiteral("^(cut|clip|clip_in|clip_out)[:\\s]*(\\d+)$"));
    const QRegularExpressionMatch m = numbered.match(target);
    if (m.hasMatch()) {
        const QString kind = m.captured(1);
        const int n = m.captured(2).toInt();
        if (n < 1 || n > clips.size()) {
            return fail(QStringLiteral("there is no clip %1: the sequence has %2 clips").arg(n).arg(clips.size()));
        }
        if (kind == QLatin1String("cut") && n >= clips.size()) {
            return fail(QStringLiteral("there is no cut after the last clip (%1)").arg(n));
        }
        const QString edge = kind == QLatin1String("clip_in") ? QStringLiteral("in") : kind == QLatin1String("clip") ? defaultEdge : QStringLiteral("out");
        return clipResult(clips.at(n - 1), panel == QLatin1String("trim") ? edge : QString());
    }
    if (target == QLatin1String("first_clip") || target == QLatin1String("last_clip")) {
        if (clips.isEmpty()) {
            return fail(QStringLiteral("the sequence has no clips"));
        }
        return clipResult(target == QLatin1String("first_clip") ? clips.first() : clips.last(), defaultEdge);
    }
    if (target == QLatin1String("selection")) {
        QList<int> sel;
        for (int id : t->getCurrentSelection()) {
            if (t->isClip(id)) {
                sel << id;
            }
        }
        if (sel.isEmpty()) {
            return fail(QStringLiteral("nothing is selected"));
        }
        std::sort(sel.begin(), sel.end(), [&](int a, int b) { return t->getClipPosition(a) < t->getClipPosition(b); });
        if (panel == QLatin1String("audio")) {
            QJsonArray ids;
            for (int id : std::as_const(sel)) {
                const int a = t->isAudioTrack(t->getClipTrackId(id)) ? id : t->getClipSplitPartner(id);
                if (a > -1 && !ids.contains(a)) {
                    ids.append(a);
                }
            }
            out.insert(QStringLiteral("clipIds"), ids);
            out.insert(QStringLiteral("label"), QStringLiteral("the selected clips"));
            return out;
        }
        return clipResult(video(sel.first()), defaultEdge);
    }
    if (target == QLatin1String("playhead") || target == QLatin1String("nearest_cut")) {
        const int pos = playhead();
        int under = -1;
        for (int i = 0; i < clips.size(); ++i) {
            const int s = t->getClipPosition(clips.at(i));
            if (pos >= s && pos < s + t->getClipPlaytime(clips.at(i))) {
                under = i;
            }
        }
        if (target == QLatin1String("playhead")) {
            if (under < 0) {
                return fail(QStringLiteral("no clip is under the playhead (frame %1)").arg(pos));
            }
            return clipResult(clips.at(under), defaultEdge);
        }
        // the cut nearest the playhead: between clip k and k+1 (k = 1..n-1)
        int best = -1, dist = INT_MAX;
        for (int i = 0; i + 1 < clips.size(); ++i) {
            const int cut = t->getClipPosition(clips.at(i)) + t->getClipPlaytime(clips.at(i));
            if (qAbs(cut - pos) < dist) {
                dist = qAbs(cut - pos);
                best = i;
            }
        }
        if (best < 0) {
            return fail(QStringLiteral("the sequence has no cut"));
        }
        return clipResult(clips.at(best), QStringLiteral("out"));
    }
    if (target == QLatin1String("music")) {
        const int music = musicClip(t);
        if (music < 0) {
            return fail(QStringLiteral("this sequence has no music clip (no audio clip without picture)"));
        }
        out.insert(QStringLiteral("clipId"), music);
        out.insert(QStringLiteral("clipIds"), QJsonArray{music});
        out.insert(QStringLiteral("label"), label(t, music));
        return out;
    }
    if (target == QLatin1String("sequence") || target.isEmpty()) {
        out.insert(QStringLiteral("label"), QStringLiteral("the whole sequence"));
        return out;
    }
    bool isNumber = false;
    const int id = target.toInt(&isNumber);
    if (isNumber && t->isClip(id)) {
        return clipResult(id, defaultEdge);
    }
    return fail(QStringLiteral("unknown target '%1'; use selection, playhead, nearest_cut, cut:<n>, clip:<n>, first_clip, last_clip, clip_in:<n>, "
                               "clip_out:<n>, music or sequence")
                    .arg(targetIn));
}
