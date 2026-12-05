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

#include <functional>
#include <memory>

class TimelineItemModel;
class ProjectClip;
class EffectStackModel;
class EffectItemModel;
class QUndoCommand;
class QUndoStack;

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

/** @brief The layout of a contact sheet (monitor.contact_sheet): @p cells frames of display @p aspect in @p columns, asked
    at @p cellWidth. Bounded so that a sheet stays an image an agent can read and a worker can make quickly: at most 12
    columns, cells 64 to 1920 px wide, the sheet at most s_sheetMaxWidth wide and s_sheetMaxPixels in all (the cell
    width shrinks to fit, never below 64). */
struct SheetLayout
{
    int columns{1};
    int rows{1};
    int cellWidth{320};
    int cellHeight{180};
    int width{0};
    int height{0};
};
constexpr int s_sheetMaxCells = 64;
constexpr int s_sheetMaxWidth = 4096;
constexpr qint64 s_sheetMaxPixels = 32 * 1000 * 1000;
constexpr int s_sheetGap = 4;
constexpr int s_sheetLabel = 18;
SheetLayout sheetLayout(int cells, int columns, int cellWidth, double aspect);

// ---- gates and lookups --------------------------------------------------------------------------------------------
/** @brief Empty if the editor can take an edit now; otherwise the reason (no document, modal dialog, ...). */
QString editGate();
/** @brief The sequence a call applies to: args.sequence, else the proposal's copy when the call carries a proposal id,
    else the active sequence. The returned model is loaded (opened in a tab if needed). */
std::shared_ptr<TimelineItemModel> resolveTimeline(const QJsonObject &args, const ToolContext &ctx, QString *error);
/** @brief Resolve a sequence reference (uuid, bin id, name) to its uuid; empty value = active. */
QUuid sequenceUuid(const QJsonValue &ref, QString *error);
std::shared_ptr<TimelineItemModel> loadTimeline(const QUuid &uuid, QString *error);
/** Timeline models the tools have handed out that are still alive although their document is closed or no longer the
 *  current one (developer check: a tool must never keep the last reference to a model past its document). */
int orphanToolModels();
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
/** @brief Wrap both directions of an undo step that adds, removes, closes or reopens a sequence so that each runs with
    the project monitor parked (MonitorParker): its consumer never reads a graph the step closes or rebuilds. */
void parkMonitorAround(Fun &undo, Fun &redo);

// ---- workers that hold MLT objects --------------------------------------------------------------------------------
/** @brief Run @p work on the pool of workers that create or hold MLT objects (producers, frames). Such work must not
    outlive MLT: at quit shutdownMltWorkers() cancels and joins it before the factory and its caches are closed. Returns
    false (and does not run it) once the shutdown began. */
bool startMltWork(std::function<void()> work);
/** @brief True once the shutdown began: a running worker stops at its next step and releases its MLT objects. */
bool mltWorkCancelled();
/** @brief At quit, before Mlt::Factory::close(): refuse new work, cancel, and wait up to @p timeoutMs for running
    work. True when none is left (MLT may be closed); false when some is still inside MLT (it must then stay open). */
bool shutdownMltWorkers(int timeoutMs);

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
    /** the original's state when the proposal began, saved with the record so the merge's lost-work check survives a
        reload: {layout, clips: [{k: "track:position:bin:audio", v: hash of the grade or gain}]}. Empty in records made
        before it existed. */
    QJsonObject base;
    QJsonObject toJson() const;
    static Proposal fromJson(const QJsonObject &o);
};
QList<Proposal> proposals();
/** @brief What the editor remembers of a proposal for the loaded timelines: the clip ids of the original mapped to their
    copies (ids survive trims, moves and ripples; positions do not), and the original's state when the proposal began
    (layout, per-clip hash of gain and grade), so a merge can tell what changed in the original since. Valid only for
    the timeline models it was made for; rebuilt from Proposal::base when those were reloaded (proposalMemo()). */
struct ProposalMemo
{
    QHash<int, int> idMap;    // original clip id -> copy clip id
    QString layout;           // the original's clip layout (track, position, in, out, bin) at begin
    QHash<int, QString> gain; // original clip id -> hash of its gain (audio clips)
    QHash<int, QString> grade;
    std::weak_ptr<TimelineItemModel> originalModel, copyModel;
    bool unverified{false}; // made from the original's state now, not at begin (a record without base): the merge says so
};
QHash<QString, ProposalMemo> &proposalMemos();
/** @brief The memo of @p p for the timelines loaded now (made, or rebuilt from the saved base, when missing or stale);
    nullptr when a timeline cannot be loaded. */
const ProposalMemo *proposalMemo(const Proposal &p);
/** @brief Pure: the proposal list after merging @p mergedId: its state becomes merged, and every other open proposal of
    the same original now starts from the merged copy (the current version), so its own merge archives that version,
    lands in the right folder and checks against it for lost work. */
QList<Proposal> listAfterMerge(QList<Proposal> list, const QString &mergedId, QStringList *rebased = nullptr);
/** @brief Pure: true when the commands at the top of @p stack (just below its index) are exactly @p commands, oldest first:
    the proof that undoing that many steps undoes those commands and nothing else. */
bool commandsOnTop(const QUndoStack *stack, const QList<const QUndoCommand *> &commands);
/** @brief Pure: a shoot's sequence name with the shoot title replaced: only a trailing "<dash><old>" (or the whole name),
    never a substring elsewhere; empty when the name does not carry the old title. */
QString retitledName(const QString &name, const QString &oldTitle, const QString &title, const QString &dash);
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
