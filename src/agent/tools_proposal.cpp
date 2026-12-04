/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/

// proposal.*: reversible changes ("worktrees" for the edit). A proposal is a faithful copy of a sequence, named
// "<name> (proposal: <request>)"; every edit tool called with the proposal id in its context (ToolContext::proposalId,
// set by the agent runtime for the task) resolves to the copy (see resolveTimeline / resolveClip in tools_common.cpp).
//
// Merge swaps rather than copies content: the copy takes the original's name and bin folder and becomes the active
// sequence; the original is renamed "<name> v<N>" and moved to the "Versions" bin folder. Swapping keeps every clip id,
// effect and mix of the proposal exactly as reviewed and costs nothing, while copying content back would re-create clips
// (new ids, mixes and groups rebuilt). Sequences that embed the original as a clip (nested sequences) are re-pointed to
// the merged copy in the same step, so the parent edit shows the merged version. All of it is one undo step, so merging
// is reversible twice over: undo, or reopen the archived version.
//
// Discard archives the copy in "Versions/Discarded" instead of deleting it: deleting a sequence clears the
// application's undo history (it cannot be undone), archiving is one ordinary undo step.

#include "tools_common.h"
#include "core.h"
#include "mainwindow.h"
#include "doc/docundostack.hpp"

#include "bin/bin.h"
#include "bin/bincommands.h"
#include "bin/projectclip.h"
#include "bin/projectfolder.h"
#include "bin/projectitemmodel.h"
#include "core.h"
#include "doc/docundostack.hpp"
#include "doc/kdenlivedoc.h"
#include "effects/effectstack/model/effectitemmodel.hpp"
#include "macros.hpp"
#include "project/projectmanager.h"
#include "timeline2/model/timelineitemmodel.hpp"

#include <QDateTime>
#include <QJsonDocument>
#include <QUndoCommand>

namespace AgentTools {

namespace {

QString folderId(const QString &path, Fun &undo, Fun &redo)
{
    auto model = pCore->projectItemModel();
    QString parent = model->getRootFolder()->clipId();
    for (const QString &part : path.split(QLatin1Char('/'), Qt::SkipEmptyParts)) {
        QString found;
        auto f = model->getFolderByBinId(parent);
        for (int i = 0; f && i < f->childCount(); ++i) {
            auto child = std::static_pointer_cast<AbstractProjectItem>(f->child(i));
            if (child->itemType() == AbstractProjectItem::FolderItem && child->name() == part) {
                found = child->clipId();
            }
        }
        if (found.isEmpty() && !model->requestAddFolder(found, part, parent, undo, redo)) {
            return QString();
        }
        parent = found;
    }
    return parent;
}

QString parentOf(const QString &binId)
{
    auto item = pCore->projectItemModel()->getItemByBinId(binId);
    return item && item->parent() ? item->parent()->clipId() : pCore->projectItemModel()->getRootFolder()->clipId();
}

void rename(const QString &binId, const QString &name, QUndoCommand *parent)
{
    auto clip = binClip(binId);
    QMap<QString, QString> np{{QStringLiteral("kdenlive:clipname"), name}};
    new EditClipCommand(pCore->bin(), binId, clip->currentProperties(np), np, true, parent);
}

QString gradeOf(const std::shared_ptr<TimelineItemModel> &t, int clipId)
{
    auto e = findEffect(t->getClipEffectStackModel(clipId), QStringLiteral("avfilter.lut3d"), QStringLiteral("grade"));
    if (!e) {
        return QString();
    }
    const QString g = filterProperty(e, QStringLiteral("kdenlive:agentic.grade"));
    return g.isEmpty() ? filterProperty(e, QStringLiteral("av.file")) : g;
}

QString gainOf(const std::shared_ptr<TimelineItemModel> &t, int clipId)
{
    auto e = findEffect(t->getClipEffectStackModel(clipId), QStringLiteral("volume"), QStringLiteral("gain"));
    return e && e->isAssetEnabled() ? animatedValue(filterProperty(e, QStringLiteral("level"))) : QStringLiteral("0");
}

struct Item
{
    int id;
    int track; // track index
    QString trackTag;
    bool audio;
    int partner;
    QString bin;
    QString name;
    int pos, in, out;
    QString fx;
};

QList<Item> items(const std::shared_ptr<TimelineItemModel> &t)
{
    QList<Item> list;
    for (const QJsonValue &v : listClips(t, true)) {
        const QJsonObject o = v.toObject();
        const int id = o.value(QLatin1String("id")).toInt();
        list.append({id, t->getTrackPosition(t->getClipTrackId(id)), o.value(QLatin1String("track")).toString(), t->isAudioTrack(t->getClipTrackId(id)),
                     o.value(QLatin1String("partner")).toInt(-1), o.value(QLatin1String("bin")).toString(), o.value(QLatin1String("name")).toString(),
                     o.value(QLatin1String("position")).toInt(), o.value(QLatin1String("in")).toInt(), o.value(QLatin1String("out")).toInt(),
                     o.value(QLatin1String("effects")).toString()});
    }
    return list;
}

QString tc(int frames)
{
    // nominal timecode mm:ss:ff (for messages only)
    const int fr = qMax(1, int(qRound(fps())));
    const int secs = frames / fr;
    return QStringLiteral("%1:%2:%3").arg(secs / 60, 2, 10, QLatin1Char('0')).arg(secs % 60, 2, 10, QLatin1Char('0')).arg(frames % fr, 2, 10, QLatin1Char('0'));
}

/** @brief What differs between two sequences: matched by track and bin clip (exact range first, then overlapping source). */
QJsonObject diff(const std::shared_ptr<TimelineItemModel> &a, const std::shared_ptr<TimelineItemModel> &b)
{
    const QList<Item> before = items(a);
    const QList<Item> after = items(b);
    QSet<int> usedA, usedB;
    QList<QPair<int, int>> pairs; // indexes
    auto match = [&](bool exact) {
        for (int i = 0; i < before.size(); ++i) {
            if (usedA.contains(i)) {
                continue;
            }
            int best = -1, bestOverlap = 0;
            for (int j = 0; j < after.size(); ++j) {
                if (usedB.contains(j) || after[j].bin != before[i].bin || after[j].audio != before[i].audio) {
                    continue;
                }
                if (exact) {
                    if (after[j].track == before[i].track && after[j].pos == before[i].pos && after[j].in == before[i].in && after[j].out == before[i].out) {
                        best = j;
                        break;
                    }
                } else {
                    const int overlap = qMin(after[j].out, before[i].out) - qMax(after[j].in, before[i].in) + 1;
                    const int score = overlap + (after[j].track == before[i].track ? 1 : 0);
                    if (overlap > 0 && score > bestOverlap) {
                        best = j;
                        bestOverlap = score;
                    }
                }
            }
            if (best > -1) {
                usedA.insert(i);
                usedB.insert(best);
                pairs.append({i, best});
            }
        }
    };
    match(true);
    match(false);
    QJsonArray added, removed, moved, trimmed, graded, gains, effects;
    QStringList lines;
    // audio parts of AV clips follow their video part: only report them for gain changes
    auto isFollower = [](const Item &it) { return it.audio && it.partner > -1; };
    for (const auto &p : std::as_const(pairs)) {
        const Item &x = before[p.first];
        const Item &y = after[p.second];
        if (!isFollower(x)) {
            if (x.pos != y.pos || x.track != y.track) {
                moved.append(QJsonObject{{QStringLiteral("clipId"), y.id}, {QStringLiteral("originalId"), x.id}, {QStringLiteral("name"), y.name},
                                         {QStringLiteral("from"), x.pos}, {QStringLiteral("to"), y.pos}, {QStringLiteral("track"), y.trackTag}});
                lines << QStringLiteral("moved %1 from %2 to %3%4").arg(y.name, tc(x.pos), tc(y.pos), x.track != y.track ? QStringLiteral(" (%1 > %2)").arg(x.trackTag, y.trackTag) : QString());
            }
            if (x.in != y.in || x.out != y.out) {
                trimmed.append(QJsonObject{{QStringLiteral("clipId"), y.id}, {QStringLiteral("originalId"), x.id}, {QStringLiteral("name"), y.name},
                                           {QStringLiteral("in"), QJsonArray{x.in, y.in}}, {QStringLiteral("out"), QJsonArray{x.out, y.out}},
                                           {QStringLiteral("frames"), (y.out - y.in) - (x.out - x.in)}});
                lines << QStringLiteral("trimmed %1: in %2 > %3, out %4 > %5 (%6%7 frames)")
                             .arg(y.name)
                             .arg(x.in)
                             .arg(y.in)
                             .arg(x.out)
                             .arg(y.out)
                             .arg((y.out - y.in) - (x.out - x.in) >= 0 ? QStringLiteral("+") : QString())
                             .arg((y.out - y.in) - (x.out - x.in));
            }
            if (!x.audio) {
                const QString ga = gradeOf(a, x.id), gb = gradeOf(b, y.id);
                if (ga != gb) {
                    QJsonObject g{{QStringLiteral("clipId"), y.id}, {QStringLiteral("name"), y.name}};
                    g.insert(QStringLiteral("before"), ga.startsWith(QLatin1Char('{')) ? QJsonValue(QJsonDocument::fromJson(ga.toUtf8()).object()) : QJsonValue(ga));
                    g.insert(QStringLiteral("after"), gb.startsWith(QLatin1Char('{')) ? QJsonValue(QJsonDocument::fromJson(gb.toUtf8()).object()) : QJsonValue(gb));
                    graded.append(g);
                    lines << QStringLiteral("regraded %1").arg(y.name);
                }
            }
        }
        if (x.audio) {
            const QString ga = gainOf(a, x.id), gb = gainOf(b, y.id);
            if (qAbs(ga.toDouble() - gb.toDouble()) > 0.05) {
                gains.append(QJsonObject{{QStringLiteral("clipId"), y.id}, {QStringLiteral("name"), y.name}, {QStringLiteral("before"), ga.toDouble()}, {QStringLiteral("after"), gb.toDouble()}});
                lines << QStringLiteral("gain of %1: %2 > %3 dB").arg(y.name).arg(ga.toDouble(), 0, 'f', 1).arg(gb.toDouble(), 0, 'f', 1);
            }
        }
        // other effect changes (not grade or gain)
        auto strip = [](QString fx) {
            QStringList keep;
            for (const QString &part : fx.split(QStringLiteral(", "), Qt::SkipEmptyParts)) {
                if (!part.startsWith(QLatin1String("grade")) && !part.startsWith(QLatin1String("gain"))) {
                    keep << part;
                }
            }
            return keep.join(QStringLiteral(", "));
        };
        if (strip(x.fx) != strip(y.fx) && !isFollower(x)) {
            effects.append(QJsonObject{{QStringLiteral("clipId"), y.id}, {QStringLiteral("name"), y.name}, {QStringLiteral("before"), strip(x.fx)}, {QStringLiteral("after"), strip(y.fx)}});
            lines << QStringLiteral("effects of %1: [%2] > [%3]").arg(y.name, strip(x.fx), strip(y.fx));
        }
    }
    for (int i = 0; i < before.size(); ++i) {
        if (!usedA.contains(i) && !isFollower(before[i])) {
            removed.append(QJsonObject{{QStringLiteral("originalId"), before[i].id}, {QStringLiteral("name"), before[i].name}, {QStringLiteral("position"), before[i].pos},
                                       {QStringLiteral("track"), before[i].trackTag}, {QStringLiteral("frames"), before[i].out - before[i].in + 1}});
            lines << QStringLiteral("removed %1 at %2 (%3 frames)").arg(before[i].name, tc(before[i].pos)).arg(before[i].out - before[i].in + 1);
        }
    }
    for (int j = 0; j < after.size(); ++j) {
        if (!usedB.contains(j) && !isFollower(after[j])) {
            added.append(QJsonObject{{QStringLiteral("clipId"), after[j].id}, {QStringLiteral("name"), after[j].name}, {QStringLiteral("position"), after[j].pos},
                                     {QStringLiteral("track"), after[j].trackTag}, {QStringLiteral("frames"), after[j].out - after[j].in + 1}});
            lines << QStringLiteral("added %1 at %2 (%3 frames)").arg(after[j].name, tc(after[j].pos)).arg(after[j].out - after[j].in + 1);
        }
    }
    if (a->duration() != b->duration()) {
        lines << QStringLiteral("length %1 > %2 frames").arg(a->duration()).arg(b->duration());
    }
    const int changes = added.size() + removed.size() + moved.size() + trimmed.size() + graded.size() + gains.size() + effects.size();
    return QJsonObject{{QStringLiteral("changes"), changes},
                       {QStringLiteral("text"), changes == 0 ? QStringLiteral("no differences") : lines.join(QLatin1Char('\n'))},
                       {QStringLiteral("added"), added},
                       {QStringLiteral("removed"), removed},
                       {QStringLiteral("moved"), moved},
                       {QStringLiteral("trimmed"), trimmed},
                       {QStringLiteral("graded"), graded},
                       {QStringLiteral("gain"), gains},
                       {QStringLiteral("effects"), effects},
                       {QStringLiteral("duration"), QJsonArray{a->duration(), b->duration()}}};
}

bool openProposal(const QString &id, Proposal *p, QString *error)
{
    if (!findProposal(id, p)) {
        *error = QStringLiteral("unknown proposal '%1' (proposal.list)").arg(id);
        return false;
    }
    if (p->state != QLatin1String("open")) {
        *error = QStringLiteral("proposal %1 is already %2").arg(id, p->state);
        return false;
    }
    if (!binClip(p->copyBin) || !binClip(p->originalBin)) {
        *error = QStringLiteral("proposal %1 refers to a sequence that no longer exists").arg(id);
        return false;
    }
    return true;
}

QJsonObject proposalJson(const Proposal &p)
{
    QJsonObject o = p.toJson();
    o.insert(QStringLiteral("name"), sequenceName(p.copy));
    o.insert(QStringLiteral("originalName"), sequenceName(p.original));
    return o;
}

void setState(const QString &id, const QString &state, Fun &undo, Fun &redo)
{
    QList<Proposal> list = proposals();
    for (Proposal &p : list) {
        if (p.id == id) {
            p.state = state;
        }
    }
    storeProposals(list, undo, redo);
}

} // namespace

namespace {
QString proposalArg(const QJsonObject &args)
{
    const QString id = args.value(QLatin1String("id")).toString();
    return id.isEmpty() ? args.value(QLatin1String("proposalId")).toString() : id;
}
} // namespace

void registerProposalTools()
{
    add(QStringLiteral("proposal.undo_merge"), ToolSpec::Edit,
        QStringLiteral("Undo the merge of a proposal, if it is the last change (otherwise use Edit > Undo)."),
        TR::obj({{QStringLiteral("id"), TR::str()}, {QStringLiteral("proposalId"), TR::str()}}), [](const QJsonObject &, const ToolContext &) -> QJsonObject {
            QUndoStack *st = pCore ? pCore->undoStack().get() : nullptr;
            if (!st || !st->canUndo() || !st->undoText().startsWith(QLatin1String("Merge proposal"))) {
                return fail(QStringLiteral("the merge is not the last change any more; use Edit > Undo"));
            }
            st->undo();
            return QJsonObject{{QStringLiteral("undone"), true}};
        });

    addAsync(QStringLiteral("proposal.begin"), ToolSpec::Edit,
             QStringLiteral("Start a reversible change: duplicate a sequence (default the active one) as '<name> (proposal: <request>)' and return its "
                            "proposal id. Then call edit tools with that proposal id in the call context (the agent runtime sets it for the task; "
                            "on the socket pass ctx {proposalId}): they act on the copy, never on the original; clip ids of the original are "
                            "translated while the clip is unchanged, but prefer ids from sequence.get on the proposal. When done, proposal.diff, "
                            "then post a proposal card so the artist can Preview / Merge / Discard. One undo step."),
             TR::obj({{QStringLiteral("sequence"), sequenceArg()},
                      {QStringLiteral("request"), TR::str(QStringLiteral("the artist's request in a few words, used in the name"))}},
                     {QStringLiteral("request")}),
             [](const QJsonObject &args, const ToolContext &ctx, ToolReply reply) {
                 const QString gate = editGate();
                 if (!gate.isEmpty()) {
                     reply.fail(gate);
                     return;
                 }
                 QString error;
                 const QUuid original = sequenceUuid(args.value(QLatin1String("sequence")), &error);
                 if (original.isNull()) {
                     reply.fail(error);
                     return;
                 }
                 for (const Proposal &p : proposals()) {
                     if (p.copy == original && p.state == QLatin1String("open")) {
                         reply.fail(QStringLiteral("sequence '%1' is itself proposal %2; begin from the original").arg(sequenceName(original), p.id));
                         return;
                     }
                 }
                 QString request = str(args, "request").simplified();
                 const QString shortRequest = request.length() > 40 ? request.left(39) + QChar(0x2026) : request;
                 const QString name = QStringLiteral("%1 (proposal: %2)").arg(sequenceName(original), shortRequest);
                 int n = 1;
                 for (const Proposal &p : proposals()) {
                     n = qMax(n, p.id.mid(1).toInt() + 1);
                 }
                 const QString id = QStringLiteral("p%1").arg(n);
                 const QString originalBin = pCore->projectItemModel()->getSequenceId(original);
                 const QString taskId = ctx.taskId;
                 duplicateSequence(
                     original, name, QStringLiteral("Begin proposal: %1").arg(shortRequest),
                     [=](const QString &newBin, Fun &undo, Fun &redo) {
                         QList<Proposal> list = proposals();
                         Proposal p;
                         p.id = id;
                         p.request = request;
                         p.state = QStringLiteral("open");
                         p.original = original;
                         p.originalBin = originalBin;
                         p.copyBin = newBin;
                         p.taskId = taskId;
                         p.created = QDateTime::currentDateTimeUtc().toString(Qt::ISODate);
                         list.append(p);
                         storeProposals(list, undo, redo);
                     },
                     [reply, id](const QString &binId, const QString &err) {
                         if (binId.isEmpty()) {
                             reply.fail(err);
                             return;
                         }
                         Proposal p;
                         findProposal(id, &p);
                         QJsonObject o = proposalJson(p);
                         o.insert(QStringLiteral("proposalId"), id);
                         o.insert(QStringLiteral("sequence"), sequenceSummary(p.copy));
                         reply.ok(o);
                     });
             });

    add(QStringLiteral("proposal.list"), ToolSpec::Read, QStringLiteral("All proposals of the document: id, request, state (open, merged, discarded), original and copy sequence names and uuids."),
        TR::obj({{QStringLiteral("state"), TR::str(QStringLiteral("only this state"))}}), [](const QJsonObject &args, const ToolContext &) -> QJsonObject {
            if (!pCore || !pCore->currentDoc()) {
                return fail(QStringLiteral("no document"));
            }
            QJsonArray out;
            for (const Proposal &p : proposals()) {
                if (str(args, "state").isEmpty() || p.state == str(args, "state")) {
                    out.append(proposalJson(p));
                }
            }
            return QJsonObject{{QStringLiteral("proposals"), out}};
        });

    add(QStringLiteral("proposal.diff"), ToolSpec::Read,
        QStringLiteral("What a proposal changes against its original: clips added, removed, moved, trimmed (in/out before and after), regraded "
                       "(grade dicts), audio gain changes and other effect changes, and the length; as compact text (one line per change, for the "
                       "proposal card's summary) and as data (clip ids of the proposal, positions for before/after frames)."),
        TR::obj({{QStringLiteral("id"), TR::str(QStringLiteral("proposal id"))}, {QStringLiteral("proposalId"), TR::str()}}), [](const QJsonObject &args, const ToolContext &) -> QJsonObject {
            Proposal p;
            if (!findProposal(proposalArg(args), &p)) {
                return fail(QStringLiteral("unknown proposal '%1'").arg(proposalArg(args)));
            }
            QString error;
            auto a = loadTimeline(p.original, &error);
            auto b = a ? loadTimeline(p.copy, &error) : nullptr;
            if (!a || !b) {
                return fail(error);
            }
            QJsonObject o = diff(a, b);
            o.insert(QStringLiteral("proposal"), proposalJson(p));
            return o;
        });

    add(QStringLiteral("proposal.preview"), ToolSpec::View,
        QStringLiteral("Show the proposal's sequence (side proposal, default) or the original (side original) in the timeline and viewer, to compare."),
        TR::obj({{QStringLiteral("id"), TR::str()}, {QStringLiteral("proposalId"), TR::str()}, {QStringLiteral("show"), TR::boolean(QStringLiteral("false: show the original"))},
                 {QStringLiteral("side"), enumOf({QStringLiteral("proposal"), QStringLiteral("original")})}}),
        [](const QJsonObject &args, const ToolContext &) -> QJsonObject {
            Proposal p;
            if (!findProposal(proposalArg(args), &p)) {
                return fail(QStringLiteral("unknown proposal '%1'").arg(proposalArg(args)));
            }
            const bool original = str(args, "side") == QLatin1String("original")
                || (args.contains(QLatin1String("show")) && !args.value(QLatin1String("show")).toBool());
            const QUuid uuid = original ? p.original : p.copy;
            QString error;
            if (!loadTimeline(uuid, &error)) {
                return fail(error);
            }
            if (!pCore->window() || !pCore->window()->raiseTimeline(uuid)) {
                pCore->projectManager()->setActiveTimeline(uuid);
            }
            return sequenceSummary(uuid);
        });

    add(QStringLiteral("proposal.merge"), ToolSpec::Edit,
        QStringLiteral("Accept a proposal: it becomes the current version of the sequence (takes the original's name and bin folder, becomes "
                       "active; sequences that embed the original are re-pointed to it) and the previous version is archived as '<name> v<N>' in "
                       "the 'Versions' bin folder. One undo step (undo restores everything); the archived version can be reopened at any time."),
        TR::obj({{QStringLiteral("id"), TR::str()}, {QStringLiteral("proposalId"), TR::str()}}), [](const QJsonObject &args, const ToolContext &) -> QJsonObject {
            const QString gate = editGate();
            if (!gate.isEmpty()) {
                return fail(gate);
            }
            Proposal p;
            QString error;
            if (!openProposal(proposalArg(args), &p, &error)) {
                return fail(error);
            }
            const QString name = sequenceName(p.original);
            Fun undo = []() { return true; };
            Fun redo = []() { return true; };
            const QString versions = folderId(QStringLiteral("Versions"), undo, redo);
            if (versions.isEmpty()) {
                undo();
                return fail(QStringLiteral("could not create the Versions folder"));
            }
            // version number: 1 + archived versions of this name
            int version = 1;
            auto folder = pCore->projectItemModel()->getFolderByBinId(versions);
            for (int i = 0; folder && i < folder->childCount(); ++i) {
                auto child = std::static_pointer_cast<AbstractProjectItem>(folder->child(i));
                if (child->name().startsWith(name + QStringLiteral(" v"))) {
                    version = qMax(version, child->name().mid(name.length() + 2).toInt() + 1);
                }
            }
            const QString archived = QStringLiteral("%1 v%2").arg(name).arg(version);
            // nested uses of the original in other loaded sequences: replace them by the merged copy, same range and place
            QJsonArray repointed;
            QStringList unchecked;
            KdenliveDoc *doc = pCore->currentDoc();
            for (const QUuid &uuid : doc->getTimelinesUuids()) {
                if (uuid == p.original || uuid == p.copy) {
                    continue;
                }
                auto t = doc->getTimeline(uuid, true);
                if (!t) {
                    continue;
                }
                for (const QJsonValue &v : listClips(t, false)) {
                    const QJsonObject c = v.toObject();
                    if (c.value(QLatin1String("bin")).toString() != p.originalBin) {
                        continue;
                    }
                    const int id = c.value(QLatin1String("id")).toInt();
                    if (!t->isClip(id)) {
                        continue; // removed with its partner
                    }
                    const int trackId = t->getClipTrackId(id);
                    const int pos = c.value(QLatin1String("position")).toInt();
                    const int in = c.value(QLatin1String("in")).toInt();
                    const int out = c.value(QLatin1String("out")).toInt();
                    Fun u = []() { return true; }, r = []() { return true; };
                    int newId = -1;
                    if (!t->requestItemDeletion(id, u, r, true) ||
                        !t->requestClipInsertion(QStringLiteral("%1/%2/%3").arg(p.copyBin).arg(in).arg(out), trackId, pos, newId, true, true, false, u, r)) {
                        u();
                        undo();
                        return fail(QStringLiteral("could not re-point the nested use of %1 in %2").arg(name, sequenceName(uuid)));
                    }
                    UPDATE_UNDO_REDO_NOLOCK(r, u, undo, redo);
                    repointed.append(QJsonObject{{QStringLiteral("sequence"), sequenceName(uuid)}, {QStringLiteral("clipId"), newId}});
                }
            }
            const QMap<QUuid, QString> all = pCore->projectItemModel()->getAllSequenceClips();
            for (auto it = all.constBegin(); it != all.constEnd(); ++it) {
                if (!doc->getTimeline(it.key(), true) && it.key() != p.original && it.key() != p.copy) {
                    unchecked << sequenceName(it.key());
                }
            }
            setState(p.id, QStringLiteral("merged"), undo, redo);
            auto *parent = new QUndoCommand();
            parent->setText(QStringLiteral("Merge proposal: %1").arg(p.request.left(40)));
            new FunctionalUndoCommand(undo, redo, QString(), parent);
            const QString origParent = parentOf(p.originalBin);
            const QString copyParent = parentOf(p.copyBin);
            rename(p.originalBin, archived, parent);
            rename(p.copyBin, name, parent);
            QMap<QString, std::pair<QString, QString>> moves;
            moves.insert(p.originalBin, {versions, origParent});
            if (copyParent != origParent) {
                moves.insert(p.copyBin, {origParent, copyParent});
            }
            new MoveBinClipCommand(pCore->bin(), moves, parent, false);
            pCore->pushUndo(parent);
            pCore->projectManager()->setActiveTimeline(p.copy);
            QJsonObject o{{QStringLiteral("merged"), p.id},
                          {QStringLiteral("current"), sequenceSummary(p.copy)},
                          {QStringLiteral("archived"), QJsonObject{{QStringLiteral("name"), archived}, {QStringLiteral("uuid"), p.original.toString()}, {QStringLiteral("bin"), p.originalBin}}}};
            if (!repointed.isEmpty()) {
                o.insert(QStringLiteral("repointed"), repointed);
            }
            if (!unchecked.isEmpty()) {
                o.insert(QStringLiteral("notChecked"), QJsonArray::fromStringList(unchecked));
                o.insert(QStringLiteral("note"), QStringLiteral("sequences not open in a tab were not checked for nested uses of the original"));
            }
            return o;
        });

    add(QStringLiteral("proposal.discard"), ToolSpec::Edit,
        QStringLiteral("Reject a proposal: its sequence is archived as '<name> (discarded)' in 'Versions/Discarded' (deleting a sequence cannot be "
                       "undone in this application; archiving can), and the original is shown again. One undo step."),
        TR::obj({{QStringLiteral("id"), TR::str()}, {QStringLiteral("proposalId"), TR::str()}}), [](const QJsonObject &args, const ToolContext &) -> QJsonObject {
            const QString gate = editGate();
            if (!gate.isEmpty()) {
                return fail(gate);
            }
            Proposal p;
            QString error;
            if (!openProposal(proposalArg(args), &p, &error)) {
                return fail(error);
            }
            Fun undo = []() { return true; };
            Fun redo = []() { return true; };
            const QString discarded = folderId(QStringLiteral("Versions/Discarded"), undo, redo);
            if (discarded.isEmpty()) {
                undo();
                return fail(QStringLiteral("could not create the Versions/Discarded folder"));
            }
            setState(p.id, QStringLiteral("discarded"), undo, redo);
            auto *parent = new QUndoCommand();
            parent->setText(QStringLiteral("Discard proposal: %1").arg(p.request.left(40)));
            new FunctionalUndoCommand(undo, redo, QString(), parent);
            rename(p.copyBin, sequenceName(p.copy) + QStringLiteral(" (discarded)"), parent);
            QMap<QString, std::pair<QString, QString>> moves;
            moves.insert(p.copyBin, {discarded, parentOf(p.copyBin)});
            new MoveBinClipCommand(pCore->bin(), moves, parent, false);
            pCore->pushUndo(parent);
            if (pCore->currentTimelineId() == p.copy && pCore->currentDoc()->getTimeline(p.original, true)) {
                pCore->projectManager()->setActiveTimeline(p.original);
            }
            return QJsonObject{{QStringLiteral("discarded"), p.id}, {QStringLiteral("archivedAs"), sequenceName(p.copy)}, {QStringLiteral("active"), sequenceName(pCore->currentTimelineId())}};
        });
}

} // namespace AgentTools
