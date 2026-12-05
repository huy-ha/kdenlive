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
// the merged copy in the same step, in place (TimelineModel::requestClipSwitchBin, the bin's "replace clip" mechanism:
// each instance keeps its id, effects, speed, group and audio partner); an instance that cannot be swapped safely is left
// alone and reported. Other open proposals of the same original then start from the merged version. All of it is one undo step, so merging
// is reversible twice over: undo, or reopen the archived version.
//
// Discard archives the copy in "Versions/Discarded" instead of deleting it: deleting a sequence clears the
// application's undo history (it cannot be undone), archiving is one ordinary undo step.

#include "tools_common.h"
#include "tracerecorder.h"
#include "agent/agentruntime.h"
#include "agent/chatcontroller.h"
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
#include "timeline2/view/timelinewidget.h"

#include <QCryptographicHash>
#include <cmath>
#include <QDateTime>
#include <QFileInfo>
#include <QTimer>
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

/** the "Versions" folder at the root of the bin, or empty (never created here) */
bool inVersions(const QString &binId)
{
    auto model = pCore->projectItemModel();
    const QString root = model->getRootFolder()->clipId();
    QString cur = parentOf(binId);
    while (!cur.isEmpty() && cur != root) {
        auto f = model->getFolderByBinId(cur);
        if (!f) {
            return false;
        }
        const QString up = parentOf(cur);
        if (f->name() == QLatin1String("Versions") && up == root) {
            return true;
        }
        if (up == cur) {
            return false;
        }
        cur = up;
    }
    return false;
}

/** a proposal whose original was already replaced by the merge of another proposal (records made before merges moved
    their open siblings onto the merged version): merging it would file it among the archived versions */
QString replacedBy(const Proposal &p)
{
    if (!inVersions(p.originalBin)) {
        return QString();
    }
    for (const Proposal &q : proposals()) {
        if (q.id != p.id && q.state == QLatin1String("merged") && q.originalBin == p.originalBin) {
            return q.id;
        }
    }
    return QString();
}

QJsonObject proposalJson(const Proposal &p)
{
    QJsonObject o = p.toJson();
    o.insert(QStringLiteral("name"), sequenceName(p.copy));
    o.insert(QStringLiteral("originalName"), sequenceName(p.original));
    return o;
}

/** AC-1: a proposal card belongs to the open document (cards from before this stage name none) */
bool sameDocument(const QVariantMap &payload)
{
    const QString doc = payload.value(QStringLiteral("document")).toString();
    if (doc.isEmpty() || doc == currentDocumentKey()) {
        return true;
    }
    return doc.startsWith(QLatin1String("unsaved:")) && pCore && pCore->currentDoc() && doc.mid(8) == pCore->currentDoc()->uuid().toString();
}

// every proposal card of this id shows the state the proposal really has, whatever path changed it
// (the card's own buttons, the agent, history.undo_task, Edit > Undo / Redo)
void syncProposalCards(const QString &id, const QString &state)
{
    ChatController *chat = ChatController::self();
    if (!chat) {
        return;
    }
    QStringList cards;
    for (const ChatMessage &m : chat->model()->messages()) {
        if (m.kind == QLatin1String("card") && m.card == QLatin1String("proposal") && m.payload.value(QStringLiteral("proposalId")).toString() == id &&
            m.payload.value(QStringLiteral("status"), QStringLiteral("open")).toString() != state && sameDocument(m.payload)) {
            cards << m.id;
        }
    }
    const qint64 now = QDateTime::currentMSecsSinceEpoch();
    // AC-8 / J-5: an open version (after Undo merge or Edit > Undo) is "previewing" exactly when its copy is in front
    Proposal rec;
    const bool previewing = state == QLatin1String("open") && findProposal(id, &rec) && pCore && pCore->currentTimelineId() == rec.copy;
    for (const QString &card : std::as_const(cards)) {
        QVariantMap patch{{QStringLiteral("status"), state}, {QStringLiteral("previewing"), previewing}, {QStringLiteral("revising"), false}};
        if (state == QLatin1String("discarded")) {
            patch.insert(QStringLiteral("discardedAt"), now);
        } else if (state == QLatin1String("merged")) {
            patch.insert(QStringLiteral("mergedAt"), now);
        } else {
            patch.insert(QStringLiteral("mergedAt"), QVariant());
            patch.insert(QStringLiteral("discardedAt"), QVariant());
            patch.insert(QStringLiteral("mergeNote"), QVariant());
        }
        chat->updateCard(card, patch, state == QLatin1String("open") ? QStringLiteral("live") : QStringLiteral("done"));
        if (state == QLatin1String("merged")) {
            // AC-9 / J-6: a merged card stays open, so "Undo merge" is in reach (a finished card folds by default)
            chat->setCardUi(card, {{QStringLiteral("expanded"), true}});
        }
    }
}

void patchProposalCards(const QString &id, const QVariantMap &patch)
{
    ChatController *chat = ChatController::self();
    if (!chat) {
        return;
    }
    QStringList cards;
    for (const ChatMessage &m : chat->model()->messages()) {
        if (m.kind == QLatin1String("card") && m.card == QLatin1String("proposal") && m.payload.value(QStringLiteral("proposalId")).toString() == id
            && sameDocument(m.payload)) {
            cards << m.id;
        }
    }
    for (const QString &card : std::as_const(cards)) {
        chat->updateCard(card, patch, QString());
    }
}

void setState(const QString &id, const QString &state, Fun &undo, Fun &redo, const QList<Proposal> *newList = nullptr)
{
    QList<Proposal> list = newList ? *newList : proposals();
    QString before;
    for (const Proposal &p : proposals()) {
        if (p.id == id) {
            before = p.state;
        }
    }
    for (Proposal &p : list) {
        if (p.id == id) {
            p.state = state;
        }
    }
    storeProposals(list, undo, redo);
    syncProposalCards(id, state);
    Fun syncRedo = [id, state]() {
        syncProposalCards(id, state);
        return true;
    };
    Fun syncUndo = [id, before]() {
        syncProposalCards(id, before.isEmpty() ? QStringLiteral("open") : before);
        return true;
    };
    PUSH_LAMBDA(syncRedo, redo);
    PUSH_FRONT_LAMBDA(syncUndo, undo);
}

} // namespace

namespace {
QString proposalArg(const QJsonObject &args)
{
    const QString id = args.value(QLatin1String("id")).toString();
    return id.isEmpty() ? args.value(QLatin1String("proposalId")).toString() : id;
}

// AC-1: proposal ids are numbered per document, so a card from another document of the library names its document; a
// call for a version that lives in a document that is not open is refused (and never reaches a proposal that only
// shares the id)
QString otherDocument(const QJsonObject &args)
{
    const QString want = args.value(QLatin1String("document")).toString();
    if (want.isEmpty() || !pCore || !pCore->currentDoc()) {
        return QString();
    }
    if (want == currentDocumentKey() || (want.startsWith(QLatin1String("unsaved:")) && want.mid(8) == pCore->currentDoc()->uuid().toString())) {
        return QString();
    }
    if (want.startsWith(QLatin1String("unsaved:"))) {
        return QStringLiteral("This version was made in a document that is not open any more.");
    }
    return QStringLiteral("This version is in the document ‘%1’, which is not open. Open it to preview, merge or discard this version.")
        .arg(QFileInfo(want).completeBaseName());
}

// G6-01: while an agent task works on a version (a revision from its card, or a task that continues it), it is neither
// merged nor discarded: the agent's next edit would land in the current version without review, or in an archived copy
QString heldByTask(const QString &id, const ToolContext &ctx)
{
    const QString holder = AgentRuntime::proposalHolder(id);
    // only the holding task itself, calling as the agent, passes; the artist (any card) never merges a version in work
    if (holder.isEmpty() || (ctx.actor != QLatin1String("user") && holder == ctx.taskId)) {
        return QString();
    }
    return QStringLiteral("The assistant is still working on this version. Wait until it has finished (or stop it on its task card), then merge or discard it.");
}

// ---- proposal lifecycle in the trace (proposal.lifecycle events) -------------------------------------------------
QHash<QString, int> &previewCounts()
{
    static QHash<QString, int> s;
    return s;
}

void traceProposal(const QString &event, const Proposal &p, const QJsonObject &extra = QJsonObject(), const QJsonObject &actor = QJsonObject())
{
    QJsonObject f{{QStringLiteral("event"), event},
                  {QStringLiteral("proposal"), p.id},
                  {QStringLiteral("request"), p.request},
                  {QStringLiteral("original"), p.original.toString(QUuid::WithoutBraces)},
                  {QStringLiteral("copy"), p.copy.toString(QUuid::WithoutBraces)},
                  {QStringLiteral("task"), p.taskId}};
    const QDateTime created = QDateTime::fromString(p.created, Qt::ISODate);
    if (created.isValid()) {
        f.insert(QStringLiteral("msSinceBegin"), double(created.msecsTo(QDateTime::currentDateTimeUtc())));
    }
    f.insert(QStringLiteral("previews"), previewCounts().value(p.id));
    for (auto it = extra.constBegin(); it != extra.constEnd(); ++it) {
        f.insert(it.key(), it.value());
    }
    QJsonObject e = TraceRecorder::sanitize(f).toObject();
    e.insert(QStringLiteral("sequence"), p.copy.toString(QUuid::WithoutBraces));
    if (!actor.isEmpty()) {
        TraceRecorder::self()->recordAs(QStringLiteral("proposal.lifecycle"), e, actor);
    } else {
        TraceRecorder::self()->record(QStringLiteral("proposal.lifecycle"), e);
    }
}

/** what the proposal changes, compact, for the trace */
QJsonObject diffForTrace(const Proposal &p)
{
    QString error;
    auto a = pCore->currentDoc()->getTimeline(p.original, true);
    auto b = pCore->currentDoc()->getTimeline(p.copy, true);
    if (!a || !b) {
        return QJsonObject{{QStringLiteral("unavailable"), true}};
    }
    const QJsonObject d = diff(a, b);
    QJsonObject out;
    for (auto it = d.constBegin(); it != d.constEnd(); ++it) {
        if (it.key() == QLatin1String("text")) {
            out.insert(QStringLiteral("lines"), QJsonArray::fromStringList(it.value().toString().split(QLatin1Char('\n')).mid(0, 40)));
        } else if (!it.value().isArray() && !it.value().isObject()) {
            out.insert(it.key(), it.value());
        }
    }
    return out;
}
QString layoutOf(const QList<Item> &list)
{
    QStringList parts;
    for (const Item &it : list) {
        parts << QStringLiteral("%1:%2:%3:%4:%5").arg(it.track).arg(it.pos).arg(it.in).arg(it.out).arg(it.bin);
    }
    parts.sort();
    return parts.join(QLatin1Char(';'));
}

QString hashOf(const QString &value)
{
    return QString::fromLatin1(QCryptographicHash::hash(value.toUtf8(), QCryptographicHash::Sha1).toHex().left(16));
}
QString keyOf(const Item &it)
{
    return QStringLiteral("%1:%2:%3:%4").arg(it.track).arg(it.pos).arg(it.bin).arg(it.audio ? 1 : 0);
}
/** the state of a clip the lost-work check compares: hash of the gain (audio) or of the grade (video) */
QString stateOf(const std::shared_ptr<TimelineItemModel> &t, const Item &it)
{
    return hashOf(it.audio ? gainOf(t, it.id) : gradeOf(t, it.id));
}

/** the original's state, saved with the proposal record at begin (Proposal::base) */
QJsonObject baseOf(const std::shared_ptr<TimelineItemModel> &original)
{
    const QList<Item> list = items(original);
    QJsonArray clips;
    for (const Item &x : list) {
        clips.append(QJsonObject{{QStringLiteral("k"), keyOf(x)}, {QStringLiteral("v"), stateOf(original, x)}});
    }
    return QJsonObject{{QStringLiteral("layout"), layoutOf(list)}, {QStringLiteral("clips"), clips}};
}

/** map the original's clip ids to the copy's (same track, position, bin) and take the original's begin state: from the
    saved base (clips the original still has in place), or, for a record without one, from the original now */
ProposalMemo makeMemo(const Proposal &p, const std::shared_ptr<TimelineItemModel> &a, const std::shared_ptr<TimelineItemModel> &b)
{
    ProposalMemo memo;
    const QList<Item> ia = items(a), ib = items(b);
    QHash<QString, int> copyByKey;
    for (const Item &y : ib) {
        copyByKey.insert(keyOf(y), y.id);
    }
    QHash<QString, QString> base;
    const bool haveBase = p.base.contains(QLatin1String("layout"));
    for (const QJsonValue &v : p.base.value(QLatin1String("clips")).toArray()) {
        base.insert(v.toObject().value(QLatin1String("k")).toString(), v.toObject().value(QLatin1String("v")).toString());
    }
    for (const Item &x : ia) {
        const QString k = keyOf(x);
        if (haveBase && !base.contains(k)) {
            continue; // not where it was at begin: the layout check reports it
        }
        const int y = copyByKey.value(k, -1);
        if (y > -1) {
            memo.idMap.insert(x.id, y);
        }
        (x.audio ? memo.gain : memo.grade).insert(x.id, haveBase ? base.value(k) : stateOf(a, x));
    }
    memo.layout = haveBase ? p.base.value(QLatin1String("layout")).toString() : layoutOf(ia);
    memo.unverified = !haveBase;
    memo.originalModel = a;
    memo.copyModel = b;
    return memo;
}
} // namespace

const ProposalMemo *proposalMemo(const Proposal &p)
{
    if (!pCore || !pCore->currentDoc()) {
        return nullptr;
    }
    auto a = pCore->currentDoc()->getTimeline(p.original, true);
    auto b = pCore->currentDoc()->getTimeline(p.copy, true);
    if (!a || !b) {
        return nullptr;
    }
    auto it = proposalMemos().find(p.id);
    if (it == proposalMemos().end() || it->originalModel.lock() != a || it->copyModel.lock() != b) {
        // first use, a reloaded document or tab (new clip ids), a memo of another document's proposal of the same id,
        // or an original that changed (merge of a sibling): from the saved base
        it = proposalMemos().insert(p.id, makeMemo(p, a, b));
    }
    return &it.value();
}

namespace {

/** what changed in the original since the proposal began; technical changes the proposal did not touch itself are
    carried into the copy (rebased) inside the merge's undo step. Returns false (and a plain question in @p error) when
    something cannot be carried over and @p force is not set. */
bool rebaseIntoCopy(const Proposal &p, bool force, Fun &undo, Fun &redo, QJsonArray *carried, QStringList *dropped, QString *error)
{
    auto a = pCore->currentDoc()->getTimeline(p.original, true);
    auto b = pCore->currentDoc()->getTimeline(p.copy, true);
    const ProposalMemo *memoPtr = proposalMemo(p);
    if (!memoPtr || !a || !b) {
        // never merge silently unchecked
        dropped->append(QStringLiteral("the original could not be checked against this version (a sequence could not be opened)"));
    } else if (memoPtr->unverified) {
        dropped->append(QStringLiteral("the original could not be checked against its state when this version was made (this version was made "
                                       "before the editor kept that state with it)"));
    }
    const ProposalMemo memo = memoPtr ? *memoPtr : ProposalMemo();
    const QList<Item> now = memoPtr ? items(a) : QList<Item>();
    if (memoPtr && layoutOf(now) != memo.layout) {
        dropped->append(QStringLiteral("clips were moved, trimmed, added or removed in the original after this version was made"));
    }
    for (const Item &x : now) {
        if (!(x.audio ? memo.gain : memo.grade).contains(x.id)) {
            continue; // not in the original at begin: the layout check said so
        }
        const int y = memo.idMap.value(x.id, -1);
        if (y < 0 || !b->isClip(y)) {
            if (stateOf(a, x) != (x.audio ? memo.gain : memo.grade).value(x.id)) {
                dropped->append(QStringLiteral("%1 was changed in the original but is not in this version").arg(x.name));
            }
            continue;
        }
        if (x.audio) {
            const QString was = memo.gain.value(x.id), orig = gainOf(a, x.id), mine = gainOf(b, y);
            if (hashOf(orig) == was) {
                continue;
            }
            if (hashOf(mine) == was) {
                // a technical change made to the original only: carry it over
                if (!upsertEffect(b->getClipEffectStackModel(y), QStringLiteral("volume"), QStringLiteral("gain"),
                                  {{QStringLiteral("level"), QStringLiteral("0=%1").arg(orig.toDouble(), 0, 'f', 2)}}, undo, redo, error)) {
                    return false;
                }
                carried->append(QJsonObject{{QStringLiteral("clip"), x.name}, {QStringLiteral("gain"), orig.toDouble()}});
            } else {
                dropped->append(QStringLiteral("the gain of %1 was changed both in the original (%2 dB) and in this version (%3 dB)")
                                    .arg(x.name)
                                    .arg(orig.toDouble(), 0, 'f', 1)
                                    .arg(mine.toDouble(), 0, 'f', 1));
            }
        } else {
            const QString was = memo.grade.value(x.id), orig = hashOf(gradeOf(a, x.id)), mine = hashOf(gradeOf(b, y));
            if (orig != was) {
                dropped->append(mine == was ? QStringLiteral("%1 was regraded in the original after this version was made").arg(x.name)
                                            : QStringLiteral("%1 was regraded both in the original and in this version").arg(x.name));
            }
        }
    }
    if (!dropped->isEmpty() && !force) {
        *error = QStringLiteral("The original changed after this version was made, and merging would lose that: %1. Merge anyway (force: true), or "
                                "discard this version and ask again.")
                     .arg(dropped->join(QStringLiteral("; ")));
        return false;
    }
    return true;
}
} // namespace

void registerProposalTools()
{
    add(QStringLiteral("proposal.undo_merge"), ToolSpec::Edit,
        QStringLiteral("Undo the merge of a proposal, if it is the last change (otherwise use Edit > Undo)."),
        TR::obj({{QStringLiteral("id"), TR::str()}, {QStringLiteral("proposalId"), TR::str()}, {QStringLiteral("document"), TR::str(QStringLiteral("the document the version was made in (cards pass it)"))}}), [](const QJsonObject &args, const ToolContext &) -> QJsonObject {
            const QString elsewhere = otherDocument(args);
            if (!elsewhere.isEmpty()) {
                return fail(elsewhere);
            }
            QUndoStack *st = pCore ? pCore->undoStack().get() : nullptr;
            if (!st || !st->canUndo() || !st->undoText().startsWith(QLatin1String("Merge proposal"))) {
                return fail(QStringLiteral("the merge is not the last change any more; use Edit > Undo"));
            }
            st->undo();
            TraceRecorder::self()->record(QStringLiteral("proposal.lifecycle"), QJsonObject{{QStringLiteral("event"), QStringLiteral("undo_merge")}});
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
                         if (!ctx.taskId.isEmpty()) {
                             // an edit aimed at a version under review continues that version (no stale duplicate of it)
                             ToolRegistry::adoptProposal(ctx.taskId, p.id);
                             QJsonObject o = proposalJson(p);
                             o.insert(QStringLiteral("proposalId"), p.id);
                             o.insert(QStringLiteral("adopted"), true);
                             o.insert(QStringLiteral("sequence"), sequenceSummary(p.copy));
                             reply.ok(o);
                             return;
                         }
                         reply.fail(QStringLiteral("sequence '%1' is itself proposal %2; begin from the original").arg(sequenceName(original), p.id));
                         return;
                     }
                 }
                 QString request = str(args, "request").simplified();
                 const QString shortRequest = request.length() > 24 ? request.left(23) + QChar(0x2026) : request;
                 int n = 1;
                 int sameCut = 1;
                 for (const Proposal &p : proposals()) {
                     n = qMax(n, p.id.mid(1).toInt() + 1);
                     sameCut += p.original == original ? 1 : 0;
                 }
                 // "<cut> · version N": the request is kept on the version (Details), not in its name (VOCABULARY.md)
                 const QString name = versionCutName(sequenceName(original), sameCut + 1);
                 const QString id = QStringLiteral("p%1").arg(n);
                 const QString originalBin = pCore->projectItemModel()->getSequenceId(original);
                 const QString taskId = ctx.taskId;
                 QJsonObject base;
                 if (auto a = pCore->currentDoc()->getTimeline(original, true)) {
                     base = baseOf(a);
                 }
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
                         if (auto c = binClip(newBin)) {
                             p.copy = c->getSequenceUuid(); // AC-2: the stable reference, saved with the record
                         }
                         p.taskId = taskId;
                         p.created = QDateTime::currentDateTimeUtc().toString(Qt::ISODate);
                         p.base = base;
                         list.append(p);
                         storeProposals(list, undo, redo);
                     },
                     [reply, id, ctx](const QString &binId, const QString &err) {
                         if (binId.isEmpty()) {
                             reply.fail(err);
                             return;
                         }
                         Proposal p;
                         findProposal(id, &p);
                         QJsonObject o = proposalJson(p);
                         QJsonObject actor{{QStringLiteral("kind"), ctx.actor}, {QStringLiteral("call"), ctx.callId}, {QStringLiteral("proposal"), id}};
                         if (!ctx.taskId.isEmpty()) {
                             actor.insert(QStringLiteral("task"), ctx.taskId);
                         }
                         traceProposal(QStringLiteral("begin"), p, QJsonObject(), actor);
                         proposalMemo(p);
                         o.insert(QStringLiteral("proposalId"), id);
                         o.insert(QStringLiteral("sequence"), sequenceSummary(p.copy));
                         reply.ok(o);
                     });
             });

    add(QStringLiteral("proposal.revise"), ToolSpec::View,
        QStringLiteral("Continue editing an open proposal (a version waiting for review) in this task, instead of starting a new one: call it "
                       "first when the artist asks for a change to that version; your later edits go into it. Returns the proposal. (From a "
                       "proposal card, with request: asks the assistant for that change in this proposal.)"),
        TR::obj({{QStringLiteral("id"), TR::str()}, {QStringLiteral("proposalId"), TR::str()}, {QStringLiteral("request"), TR::str()}}),
        [](const QJsonObject &args, const ToolContext &ctx) -> QJsonObject {
            Proposal p;
            QString error;
            if (!openProposal(proposalArg(args), &p, &error)) {
                return fail(error);
            }
            if (ctx.taskId.isEmpty()) {
                // the artist asked from the card: the next agent task continues this proposal
                const QString request = str(args, "request").simplified();
                if (request.isEmpty() || !ChatController::self()) {
                    return fail(QStringLiteral("proposal.revise needs a running agent task, or a request from the card"));
                }
                ToolRegistry::setPendingRevision(p.id);
                ChatController::self()->send(QStringLiteral("Change the version under review \u2018%1\u2019: %2").arg(sequenceName(p.copy), request));
                return QJsonObject{{QStringLiteral("proposalId"), p.id}, {QStringLiteral("asked"), true}};
            }
            ToolRegistry::adoptProposal(ctx.taskId, p.id);
            proposalMemo(p); // ids of the original map to the copy from here on
            traceProposal(QStringLiteral("revise"), p, QJsonObject{{QStringLiteral("byTask"), ctx.taskId}});
            QJsonObject o = proposalJson(p);
            o.insert(QStringLiteral("sequence"), sequenceSummary(p.copy));
            return o;
        });

    add(QStringLiteral("history.undo_task"), ToolSpec::Edit,
        QStringLiteral("Undo what the assistant just did ('undo that'): discards the last task's proposal if it made one, or undoes that task's own "
                       "steps in one go if nothing else changed since. Never hand-reverse values instead."),
        TR::obj(), [](const QJsonObject &, const ToolContext &ctx) -> QJsonObject {
            ToolRegistry::TaskEdits e;
            if (!ToolRegistry::lastTaskEdits(&e)) {
                return fail(QStringLiteral("nothing to undo: my last task changed nothing"));
            }
            QJsonObject out{{QStringLiteral("task"), e.task}, {QStringLiteral("request"), e.request}};
            if (!e.proposal.isEmpty() && e.createdProposal) {
                // the task made this version: undoing the task is discarding it
                Proposal p;
                if (findProposal(e.proposal, &p) && p.state == QLatin1String("open")) {
                    bool ok = false;
                    QString err;
                    ToolContext c = ctx;
                    c.proposalId.clear();
                    ToolRegistry::self()->call(QStringLiteral("proposal.discard"), QJsonObject{{QStringLiteral("id"), p.id}}, c,
                                               [&](bool k, const QJsonObject &, const QString &er) {
                                                   ok = k;
                                                   err = er;
                                               });
                    if (!ok) {
                        return fail(err.isEmpty() ? QStringLiteral("could not discard the proposal") : err);
                    }
                    out.insert(QStringLiteral("discardedProposal"), p.id);
                } else if (findProposal(e.proposal, &p) && p.state == QLatin1String("merged")) {
                    return fail(QStringLiteral("that version was already merged; undo the merge from its card or with Edit > Undo"));
                }
            } else if (e.after > -1) {
                // the task continued an existing version or changed things directly: undo only its own steps
                // only steps proven to be the task's own: the very commands it pushed, on top of the stack, and nothing undone
                // since (an undone command can be deleted and its address reused by the artist's next edit)
                QUndoStack *st = pCore ? pCore->undoStack().get() : nullptr;
                if (!st || e.tainted || !commandsOnTop(st, e.commands)) {
                    ToolRegistry::clearLastTaskEdits();
                    return fail(QStringLiteral("other changes were made or undone since my last task, so I cannot tell its steps from yours; "
                                               "use Edit > Undo step by step"));
                }
                int n = 0;
                for (int i = 0; i < e.commands.size() && st->canUndo(); ++i) {
                    st->undo();
                    ++n;
                }
                out.insert(QStringLiteral("undoneSteps"), n);
            }
            ToolRegistry::clearLastTaskEdits();
            return out;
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
            return QJsonObject{{QStringLiteral("proposals"), out}, {QStringLiteral("document"), currentDocumentKey()}};
        });

    add(QStringLiteral("proposal.diff"), ToolSpec::Read,
        QStringLiteral("What a proposal changes against its original: clips added, removed, moved, trimmed (in/out before and after), regraded "
                       "(grade dicts), audio gain changes and other effect changes, and the length; as compact text (one line per change, for the "
                       "proposal card's summary) and as data (clip ids of the proposal, positions for before/after frames)."),
        TR::obj({{QStringLiteral("id"), TR::str(QStringLiteral("proposal id"))}, {QStringLiteral("proposalId"), TR::str()}, {QStringLiteral("document"), TR::str(QStringLiteral("the document the version was made in (cards pass it)"))}}), [](const QJsonObject &args, const ToolContext &) -> QJsonObject {
            const QString elsewhere = otherDocument(args);
            if (!elsewhere.isEmpty()) {
                return fail(elsewhere);
            }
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
                 {QStringLiteral("side"), enumOf({QStringLiteral("proposal"), QStringLiteral("original")})}, {QStringLiteral("document"), TR::str(QStringLiteral("the document the version was made in (cards pass it)"))}}),
        [](const QJsonObject &args, const ToolContext &) -> QJsonObject {
            const QString elsewhere = otherDocument(args);
            if (!elsewhere.isEmpty()) {
                return fail(elsewhere);
            }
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
            showSequenceInViewer(uuid.toString(), ToolContext());
            previewCounts()[p.id] += 1;
            traceProposal(QStringLiteral("preview"), p, QJsonObject{{QStringLiteral("side"), original ? QStringLiteral("original") : QStringLiteral("proposal")}});
            return sequenceSummary(uuid);
        });

    add(QStringLiteral("proposal.merge"), ToolSpec::Edit,
        QStringLiteral("Accept a proposal: it becomes the current version of the sequence (takes the original's name and bin folder, becomes "
                       "active; sequences that embed the original are re-pointed to it) and the previous version is archived as '<name> v<N>' in "
                       "the 'Versions' bin folder. Technical changes made to the original after the proposal began (audio gains) are carried "
                       "into it; if something would be lost (edits or regrades in the original), the merge stops and says what, unless force "
                       "is true. One undo step (undo restores everything); the archived version can be reopened at any time."),
        TR::obj({{QStringLiteral("id"), TR::str()}, {QStringLiteral("proposalId"), TR::str()}, {QStringLiteral("document"), TR::str(QStringLiteral("the document the version was made in (cards pass it)"))}, {QStringLiteral("force"), TR::boolean()}}),
        [](const QJsonObject &args, const ToolContext &ctx) -> QJsonObject {
            const QString gate = editGate();
            if (!gate.isEmpty()) {
                return fail(gate);
            }
            const QString elsewhere = otherDocument(args);
            if (!elsewhere.isEmpty()) {
                return fail(elsewhere);
            }
            Proposal p;
            QString error;
            if (!openProposal(proposalArg(args), &p, &error)) {
                return fail(error);
            }
            const QString held = heldByTask(p.id, ctx);
            if (!held.isEmpty()) {
                return fail(held);
            }
            const QString replacer = replacedBy(p);
            if (!replacer.isEmpty()) {
                return fail(QStringLiteral("The sequence this version was made from ('%1') was already replaced by proposal %2 and archived in Versions; "
                                           "merging would file this version among the archived ones. Discard it and ask again on the current version.")
                                .arg(sequenceName(p.original), replacer));
            }
            const QString name = sequenceName(p.original);
            const QJsonObject changes = diffForTrace(p);
            Fun undo = []() { return true; };
            Fun redo = []() { return true; };
            QJsonArray carried;
            QStringList dropped;
            if (!rebaseIntoCopy(p, args.value(QLatin1String("force")).toBool(false), undo, redo, &carried, &dropped, &error)) {
                undo();
                return fail(error);
            }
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
            // nested uses of the original in other loaded sequences: point each instance at the merged copy in place (same id,
            // range, effects, speed, group and audio partner); an instance that cannot be swapped safely is left alone and reported
            QJsonArray repointed, notRepointed;
            QStringList unchecked;
            KdenliveDoc *doc = pCore->currentDoc();
            auto originalModel = doc->getTimeline(p.original, true);
            auto copyModel = doc->getTimeline(p.copy, true);
            const int copyLength = copyModel ? copyModel->duration() : 0;
            const bool copyCoversOriginal = copyModel && originalModel && copyLength >= originalModel->duration();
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
                        continue;
                    }
                    QString why;
                    const int trackId = t->getClipTrackId(id);
                    // the source frames the instance plays (its range is in timeline frames: at speed s it reads (out + 1) * s);
                    // a time-remapped instance can read anywhere, so it needs a merged version at least as long as the original
                    const bool remap = t->data(t->makeClipIndexFromID(id), TimelineModel::TimeRemapRole).toBool();
                    const double speed = std::abs(t->getClipSpeed(id));
                    const int needed = int(std::ceil((c.value(QLatin1String("out")).toInt() + 1) * (speed > 0 ? speed : 1.) - 1e-6));
                    if (t->trackIsLocked(trackId)) {
                        why = QStringLiteral("its track is locked");
                    } else if (remap ? !copyCoversOriginal : needed > copyLength) {
                        why = QStringLiteral("the merged version is shorter than the part it uses");
                    } else {
                        Fun u = []() { return true; }, r = []() { return true; };
                        if (t->requestClipSwitchBin(id, p.copyBin, u, r)) {
                            UPDATE_UNDO_REDO_NOLOCK(r, u, undo, redo);
                            repointed.append(QJsonObject{{QStringLiteral("sequence"), sequenceName(uuid)}, {QStringLiteral("clipId"), id},
                                                        {QStringLiteral("track"), c.value(QLatin1String("track"))}});
                            continue;
                        }
                        u();
                        why = QStringLiteral("the clip could not be switched");
                    }
                    notRepointed.append(QJsonObject{{QStringLiteral("sequence"), sequenceName(uuid)}, {QStringLiteral("clipId"), id},
                                                    {QStringLiteral("track"), c.value(QLatin1String("track"))}, {QStringLiteral("reason"), why}});
                }
            }
            const QMap<QUuid, QString> all = pCore->projectItemModel()->getAllSequenceClips();
            for (auto it = all.constBegin(); it != all.constEnd(); ++it) {
                if (!doc->getTimeline(it.key(), true) && it.key() != p.original && it.key() != p.copy) {
                    unchecked << sequenceName(it.key());
                }
            }
            // the merged proposal's state, and its open siblings (same original) now start from the merged version: their
            // merge archives this one and checks against it (undo restores both)
            QStringList rebased;
            const QList<Proposal> after = listAfterMerge(proposals(), p.id, &rebased);
            setState(p.id, QStringLiteral("merged"), undo, redo, &after);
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
            traceProposal(QStringLiteral("merge"), p, QJsonObject{{QStringLiteral("diff"), changes}, {QStringLiteral("archivedAs"), archived}});
            QJsonObject o{{QStringLiteral("merged"), p.id},
                          {QStringLiteral("archivedAs"), archived},
                          {QStringLiteral("current"), sequenceSummary(p.copy)},
                          {QStringLiteral("archived"), QJsonObject{{QStringLiteral("name"), archived}, {QStringLiteral("uuid"), p.original.toString()}, {QStringLiteral("bin"), p.originalBin}}}};
            if (!repointed.isEmpty()) {
                o.insert(QStringLiteral("repointed"), repointed);
            }
            if (!carried.isEmpty()) {
                o.insert(QStringLiteral("carriedFromOriginal"), carried);
            }
            if (!dropped.isEmpty()) {
                o.insert(QStringLiteral("lostFromOriginal"), QJsonArray::fromStringList(dropped));
            }
            // the memo stays: undoing the merge and merging again must check the original again
            QStringList notes;
            if (!rebased.isEmpty()) {
                o.insert(QStringLiteral("rebasedProposals"), QJsonArray::fromStringList(rebased));
            }
            if (!notRepointed.isEmpty()) {
                o.insert(QStringLiteral("notRepointed"), notRepointed);
                QStringList where;
                for (const QJsonValue &v : std::as_const(notRepointed)) {
                    const QString w = QStringLiteral("%1 (%2)").arg(v.toObject().value(QLatin1String("sequence")).toString(), v.toObject().value(QLatin1String("reason")).toString());
                    if (!where.contains(w)) {
                        where << w; // a clip and its audio part: once
                    }
                }
                notes << QStringLiteral("%1 still show%2 the previous version: %3.")
                             .arg(notRepointed.size() == 1 ? QStringLiteral("One use inside another sequence") : QStringLiteral("%1 uses inside other sequences").arg(notRepointed.size()),
                                  notRepointed.size() == 1 ? QStringLiteral("s") : QString(), where.join(QStringLiteral("; ")));
            }
            if (!unchecked.isEmpty()) {
                o.insert(QStringLiteral("notChecked"), QJsonArray::fromStringList(unchecked));
                notes << QStringLiteral("Sequences not open in a tab were not checked for uses of the previous version: %1.").arg(unchecked.join(QStringLiteral(", ")));
            }
            if (!notes.isEmpty()) {
                o.insert(QStringLiteral("note"), notes.join(QLatin1Char(' ')));
                patchProposalCards(p.id, QVariantMap{{QStringLiteral("mergeNote"), notes.join(QLatin1Char(' '))}});
            }
            return o;
        });

    add(QStringLiteral("proposal.discard"), ToolSpec::Edit,
        QStringLiteral("Reject a proposal: its sequence is archived as '<name> · let go' in 'Versions/Discarded' (deleting a sequence cannot be "
                       "undone in this application; archiving can), and the original is shown again. One undo step."),
        TR::obj({{QStringLiteral("id"), TR::str()}, {QStringLiteral("proposalId"), TR::str()}, {QStringLiteral("document"), TR::str(QStringLiteral("the document the version was made in (cards pass it)"))}}), [](const QJsonObject &args, const ToolContext &ctx) -> QJsonObject {
            const QString gate = editGate();
            if (!gate.isEmpty()) {
                return fail(gate);
            }
            const QString elsewhere = otherDocument(args);
            if (!elsewhere.isEmpty()) {
                return fail(elsewhere);
            }
            Proposal p;
            QString error;
            if (!openProposal(proposalArg(args), &p, &error)) {
                return fail(error);
            }
            const QString held = heldByTask(p.id, ctx);
            if (!held.isEmpty()) {
                return fail(held);
            }
            traceProposal(QStringLiteral("discard"), p, QJsonObject{{QStringLiteral("diff"), diffForTrace(p)}});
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
            rename(p.copyBin, sequenceName(p.copy) + QStringLiteral(" \u00b7 let go"), parent);
            QMap<QString, std::pair<QString, QString>> moves;
            moves.insert(p.copyBin, {discarded, parentOf(p.copyBin)});
            new MoveBinClipCommand(pCore->bin(), moves, parent, false);
            pCore->pushUndo(parent);
            // the tab in front can differ from the current timeline id (opening a sequence in the background restores the
            // id but not always the tab): look at both
            TimelineWidget *front = pCore->window() ? pCore->window()->getCurrentTimeline() : nullptr;
            if (pCore->currentTimelineId() == p.copy || (front && front->getUuid() == p.copy)) {
                // never leave the artist on the archived copy: the next request would target a discarded version
                QString openError;
                if (loadTimeline(p.original, &openError)) {
                    if (!pCore->window()->raiseTimeline(p.original) || pCore->currentTimelineId() != p.original) {
                        pCore->projectManager()->setActiveTimeline(p.original);
                    }
                }
                if (ChatController::self()) {
                    ChatController::self()->refreshContext();
                }
            }
            // AC-7: the archived copy's tab closes (the sequence stays in Versions/Discarded and reopens from the bin, or
            // from the card after an undo); later, so it never closes under the call that is running
            if (pCore->window()) {
                const QUuid copy = p.copy;
                QTimer::singleShot(0, pCore->window(), [copy]() {
                    if (!pCore->window() || pCore->currentTimelineId() == copy) {
                        return;
                    }
                    for (const Proposal &x : proposals()) {
                        if (x.copy == copy && x.state != QLatin1String("discarded")) {
                            return; // undone in between
                        }
                    }
                    pCore->window()->closeTimelineTab(copy, false);
                });
            }
            return QJsonObject{{QStringLiteral("discarded"), p.id}, {QStringLiteral("archivedAs"), sequenceName(p.copy)}, {QStringLiteral("active"), sequenceName(pCore->currentTimelineId())}};
        });
}

} // namespace AgentTools
