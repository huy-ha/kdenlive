/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/

#pragma once

#include "agent/toolregistry.h"
#include "undohelper.hpp"

#include <QJsonArray>
#include <QJsonObject>
#include <QMap>
#include <QString>
#include <QUuid>

#include <memory>

class TimelineItemModel;
class ProjectClip;
class EffectStackModel;
class EffectItemModel;

/** @brief The editor's tool families (project, library, sequence, transform, grade, audio, proposal, monitor, ui) on the
    tool registry. See src/agent/README.md section 4.5 for the list and the conventions shared by every tool. */
namespace AgentTools {

using TR = ToolRegistry;
using RunFn = std::function<QJsonObject(const QJsonObject &args, const ToolContext &ctx)>;
using AsyncFn = std::function<void(const QJsonObject &args, const ToolContext &ctx, ToolReply reply)>;

/** @brief Register every tool family. Called once after the automation server registered its own tools, so that the
    richer tools here replace the older ones of the same name (their old socket names stay as aliases). */
void registerAll();

void registerProjectTools();
void registerLibraryTools();
void registerSequenceTools();
void registerGradeTools();
void registerProposalTools();
void registerMonitorTools();
void registerShootTools();
/** @brief Rename the open document's string-outs and shoot folders to the library's shoot titles (library.title_shoot). */
void applyShootTitlesToOpenDocument();
void registerGradeCardTools();
void registerSetupTools();
/** audio.normalize over every sequence of the open document, one undo step (tools_setup.cpp) */
void normalizeDocument(const QJsonObject &args, const ToolContext &ctx, const ToolReply &reply);

// ---- registration helpers -----------------------------------------------------------------------------------------
void add(const QString &name, ToolSpec::Effect effect, const QString &description, const QJsonObject &schema, const RunFn &run,
         const QStringList &aliases = {}, bool agent = true);
void addAsync(const QString &name, ToolSpec::Effect effect, const QString &description, const QJsonObject &schema, const AsyncFn &run,
              const QStringList &aliases = {}, bool agent = true);
QJsonObject enumOf(const QStringList &values, const QString &description = QString());
/** @brief Schema for a time value: integer frames, or a string "2.5s" (seconds) or "00:00:01:12" (timecode). */
QJsonObject timeArg(const QString &description);
/** @brief Schema for a sequence reference: uuid, bin id or exact name; default the active sequence (or the proposal's copy). */
QJsonObject sequenceArg();

// ---- argument helpers ---------------------------------------------------------------------------------------------
QString str(const QJsonObject &args, const char *key, const QString &def = QString());
int integer(const QJsonObject &args, const char *key, int def);
/** @brief Frames from a time value (see timeArg). */
bool toFrames(const QJsonValue &v, int *frames, QString *error);
double fps();

// ---- gates and lookups --------------------------------------------------------------------------------------------
/** @brief Empty if the editor can take an edit now; otherwise the reason (no document, modal dialog, ...). */
QString editGate();
/** @brief The sequence a call applies to: args.sequence, else the proposal's copy when the call carries a proposal id,
    else the active sequence. The returned model is loaded (opened in a tab if needed). */
std::shared_ptr<TimelineItemModel> resolveTimeline(const QJsonObject &args, const ToolContext &ctx, QString *error);
/** @brief Resolve a sequence reference (uuid, bin id, name) to its uuid; empty value = active. */
QUuid sequenceUuid(const QJsonValue &ref, QString *error);
std::shared_ptr<TimelineItemModel> loadTimeline(const QUuid &uuid, QString *error);
/** Make a sequence (or, in a proposal context with an empty name, the proposal's copy) the current timeline and
 *  bring the Project Monitor to the front, so the viewer follows what a card or tool just changed or showed. */
void showSequenceInViewer(const QString &sequence, const ToolContext &ctx);
std::shared_ptr<ProjectClip> sequenceBinClip(const QUuid &uuid);
/** @brief [two-tier] review: ProjectManager::syncTimeline with the sequence's tractor locked, so the monitor's consumer thread
 * never reads it while the sync rewrites the sequence clip's properties and producers (crash seen in MLT's avformat
 * producer while the timeline played and a card rendered frames). */
void syncTimelineLocked(const QUuid &uuid);
QString sequenceName(const QUuid &uuid);
/** @brief Track id from an id, a tag (V1, A2), or default: the first video (or audio) track. */
int resolveTrack(const std::shared_ptr<TimelineItemModel> &timeline, const QJsonValue &ref, bool audio, QString *error);
/** @brief A timeline clip id of @p timeline. In a proposal, an id of the original sequence is translated to the
    matching clip of the copy (same track index, position and bin clip). */
int resolveClip(const std::shared_ptr<TimelineItemModel> &timeline, const QJsonValue &ref, const ToolContext &ctx, QString *error);
/** @brief Track index (0 = lowest) and tag of a track. */
int trackIndex(const std::shared_ptr<TimelineItemModel> &timeline, int trackId);
/** @brief Compact facts of one timeline clip: id, bin, track, position, in, out, duration, speed, effects. */
QJsonObject clipFacts(const std::shared_ptr<TimelineItemModel> &timeline, int clipId, bool effects = true);
/** @brief All clips of a sequence in track/position order (video tracks first, top to bottom). */
QJsonArray listClips(const std::shared_ptr<TimelineItemModel> &timeline, bool effects = true);
QJsonObject sequenceSummary(const QUuid &uuid);
std::shared_ptr<ProjectClip> binClip(const QString &binId);
/** @brief True while the clip's load task runs. Changing clip properties then deadlocks the application (the load task
    waits for the GUI thread in setProducer while TaskManager::discardJobs waits for the task), so edits refuse it. */
bool clipLoading(const std::shared_ptr<ProjectClip> &clip);

// ---- effects ------------------------------------------------------------------------------------------------------
/** @brief The effect an agent tool manages on a stack: first one marked with kdenlive:agentic=@p tag, else the first
    effect with @p assetId (built-in ones included). */
std::shared_ptr<EffectItemModel> findEffect(const std::shared_ptr<EffectStackModel> &stack, const QString &assetId, const QString &tag);
/** @brief Create or update the managed effect and set parameters, accumulating undo/redo (one undo step for the caller). */
bool upsertEffect(const std::shared_ptr<EffectStackModel> &stack, const QString &assetId, const QString &tag, const QMap<QString, QString> &params,
                  Fun &undo, Fun &redo, QString *error, bool *created = nullptr);
/** @brief Undoable set of one MLT property on an effect's filter (not a declared parameter; e.g. the grade dict). */
void setFilterProperty(const std::shared_ptr<EffectItemModel> &effect, const QString &name, const QString &value, Fun &undo, Fun &redo);
bool removeManagedEffect(const std::shared_ptr<EffectStackModel> &stack, const QString &assetId, const QString &tag, Fun &undo, Fun &redo);
QString effectParam(const std::shared_ptr<EffectItemModel> &effect, const QString &name);
QString filterProperty(const std::shared_ptr<EffectItemModel> &effect, const QString &name);
/** @brief One-line summary of a clip's effects: "grade, gain -3.0 dB, fill x1.33, +lift_gamma_gain". */
QString effectsSummary(const std::shared_ptr<EffectStackModel> &stack);
/** @brief The last value of an animated parameter ("0=-3.00" -> "-3.00"). */
QString animatedValue(const QString &value);

// ---- undo ---------------------------------------------------------------------------------------------------------
/** @brief Push one undo entry; @p text is shown in the history ("Trim clip"). */
void push(const Fun &undo, const Fun &redo, const QString &text);
/** @brief Undo index (to report what a call did). */
int undoIndex();

// ---- proposals (stored in the document property agentic:proposals, see tools_proposal.cpp) --------------------------
struct Proposal
{
    QString id;
    QString request;
    QString state; // open, merged, discarded
    QUuid original;
    QUuid copy;
    QString originalBin;
    QString copyBin;
    QString taskId;
    QString created;
    QJsonObject toJson() const;
    static Proposal fromJson(const QJsonObject &o);
};
QList<Proposal> proposals();
/** @brief What the editor remembers of a proposal while the document is open (not saved): the clip ids of the original
    mapped to their copies when the proposal began (ids survive trims, moves and ripples; positions do not), and the
    original's state then (layout, per-clip gain and grade), so a merge can tell what changed in the original since. */
struct ProposalMemo
{
    QHash<int, int> idMap;    // original clip id -> copy clip id
    QString layout;           // the original's clip layout (track, position, in, out, bin) at begin
    QHash<int, QString> gain; // original clip id -> gain (audio clips)
    QHash<int, QString> grade;
};
QHash<QString, ProposalMemo> &proposalMemos();
bool findProposal(const QString &id, Proposal *out);
/** @brief Store the proposal list as part of an undoable step (the property is set now and restored by undo). */
void storeProposals(const QList<Proposal> &list, Fun &undo, Fun &redo);

/** @brief Duplicate a sequence the way the application does (MLT XML clone added as a new bin clip): one undo step named
    @p undoText; @p beforePush may add its own changes to that step (it gets the new bin id). @p done runs once the copy's
    timeline model exists (tab opened, the previously active sequence stays active). */
using BeforePush = std::function<void(const QString &newBinId, Fun &undo, Fun &redo)>;
void duplicateSequence(const QUuid &source, const QString &name, const QString &undoText, const BeforePush &beforePush,
                       const std::function<void(const QString &binId, const QString &error)> &done);
QString transformRect(int canvasW, int canvasH, double sourceAspect, const QString &mode, double scale, double panX, double panY, double *factor);

// ---- results ------------------------------------------------------------------------------------------------------
QJsonObject fail(const QString &message);

} // namespace AgentTools
