/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/

#include "agentinstant.h"
#include "longtasks.h"
#include "notifier.h"
#include "agentruntime.h"
#include "agentroles.h"
#include "agenttargets.h"
#include "chatcontroller.h"
#include "toolregistry.h"
#include "tools_common.h"
#include "tracerecorder.h"

#include "core.h"
#include "monitor/monitor.h"
#include "monitor/monitormanager.h"
#include "timeline2/model/timelineitemmodel.hpp"

#include <KLocalizedString>
#include <QAction>
#include <QApplication>
#include <QDateTime>
#include <QFile>
#include <QJsonDocument>
#include <QMenu>
#include <QPointer>
#include <QRegularExpression>
#include <QSet>
#include <QTimer>
#include <QUndoStack>
#include <QUrl>
#include <atomic>
#include <thread>

using TR = ToolRegistry;

namespace Instant {

// =====================================================================================================================
// the view
// =====================================================================================================================

int View::under() const
{
    for (int i = 0; i < n(); ++i) {
        if (playhead >= starts.at(i) && playhead < starts.at(i) + lengths.at(i)) {
            return i + 1;
        }
    }
    return 0;
}

int View::cutFrame(int k) const
{
    return (k >= 1 && k < n()) ? starts.at(k - 1) + lengths.at(k - 1) : -1;
}

int View::nearestCut() const
{
    int best = 0, dist = INT_MAX;
    for (int k = 1; k < n(); ++k) {
        const int d = qAbs(cutFrame(k) - playhead);
        if (d < dist) {
            dist = d;
            best = k;
        }
    }
    return best;
}

int View::nextCut() const
{
    for (int k = 1; k < n(); ++k) {
        if (cutFrame(k) > playhead) {
            return k;
        }
    }
    return 0;
}

int View::previousCut() const
{
    for (int k = n() - 1; k >= 1; --k) {
        if (cutFrame(k) < playhead) {
            return k;
        }
    }
    return 0;
}

View View::fromEditor()
{
    View v;
    const QVariantMap lib = ChatController::self() ? ChatController::self()->library() : QVariantMap();
    v.hasLibrary = !lib.value(QStringLiteral("root")).toString().isEmpty();
    const QJsonObject tv = AgentRuntime::self() ? AgentRuntime::self()->taskView() : QJsonObject();
    v.runningId = tv.value(QLatin1String("id")).toString();
    v.runningWords = tv.value(QLatin1String("words")).toString();
    for (const QJsonValue &p : tv.value(QLatin1String("progress")).toArray()) {
        v.progress << p.toString();
    }
    v.runningSeconds = tv.value(QLatin1String("seconds")).toInt();
    v.taskRecently = tv.value(QLatin1String("recent")).toBool();
    v.chatPending = tv.value(QLatin1String("chatPending")).toBool();
    if (Layer::self() && Layer::self()->lastPlayMs() > 0 && QDateTime::currentMSecsSinceEpoch() - Layer::self()->lastPlayMs() < 2500) {
        v.playing = true; // the play was sent; the viewer may not have started yet
    }
    if (pCore && pCore->monitorManager()) {
        Monitor *pm = pCore->getMonitor(Kdenlive::ProjectMonitor);
        if (pm && pm->isPlaying()) {
            v.playing = true;
        }
    }
    if (ChatController *chat = ChatController::self()) {
        // [latency] the newest non-artist line: a looks / options card or a question keeps a bare direction ambiguous
        for (int row = chat->model()->rowCount() - 1, seen = 0; row >= 0 && seen < 3; --row) {
            const QJsonObject m = chat->model()->get(row);
            const QString kind = m.value(QLatin1String("kind")).toString();
            if (kind == QLatin1String("user")) {
                continue;
            }
            ++seen;
            if (seen == 1 && Layer::self() && !Layer::self()->lastStepReply().isEmpty() && m.value(QLatin1String("id")).toString() == Layer::self()->lastStepReply()) {
                v.lastStepClip = Layer::self()->lastStepClip();
            }
            const QString card = m.value(QLatin1String("card")).toString();
            if (kind == QLatin1String("card") && card == QLatin1String("task")) {
                continue;
            }
            static const QSet<QString> choices{QStringLiteral("grade-options"), QStringLiteral("look-compare"), QStringLiteral("looks"),
                                               QStringLiteral("choice"), QStringLiteral("recipe"), QStringLiteral("quality-choice")};
            v.choiceOpen = choices.contains(card) || (kind == QLatin1String("agent") && m.value(QLatin1String("text")).toString().trimmed().endsWith(QLatin1Char('?')));
            break;
        }
    }
    if (!pCore || !pCore->currentDoc()) {
        return v;
    }
    ToolContext ctx;
    ctx.actor = QStringLiteral("user");
    QString error;
    const auto t = AgentTools::resolveTimeline(QJsonObject(), ctx, &error);
    if (!t) {
        return v;
    }
    v.hasSequence = true;
    v.sequence = AgentTools::sequenceName(t->uuid());
    v.clips = AgentTargets::mainClips(t);
    for (int id : std::as_const(v.clips)) {
        v.starts << t->getClipPosition(id);
        v.lengths << t->getClipPlaytime(id);
        v.partners << t->getClipSplitPartner(id);
    }
    v.music = AgentTargets::musicClip(t);
    v.playhead = AgentTargets::playhead();
    QList<int> sel;
    for (int id : t->getCurrentSelection()) {
        if (!t->isClip(id)) {
            continue;
        }
        int vid = id;
        if (t->isAudioTrack(t->getClipTrackId(id)) && t->getClipSplitPartner(id) > -1) {
            vid = t->getClipSplitPartner(id);
        }
        const int n = int(v.clips.indexOf(vid)) + 1;
        if (n > 0) {
            if (!sel.contains(n)) {
                sel << n;
            }
        } else {
            v.selectionOther = true;
        }
    }
    std::sort(sel.begin(), sel.end());
    v.selected = sel;
    return v;
}

View View::fromJson(const QJsonObject &o)
{
    View v;
    v.hasSequence = o.contains(QLatin1String("clips"));
    v.sequence = o.value(QLatin1String("sequence")).toString(QStringLiteral("Sequence"));
    v.hasLibrary = o.value(QLatin1String("library")).toBool(true);
    for (const QJsonValue &c : o.value(QLatin1String("clips")).toArray()) {
        const QJsonObject x = c.toObject();
        v.clips << x.value(QLatin1String("id")).toInt();
        v.starts << x.value(QLatin1String("start")).toInt();
        v.lengths << x.value(QLatin1String("frames")).toInt();
        v.partners << x.value(QLatin1String("partner")).toInt(-1);
    }
    for (const QJsonValue &s : o.value(QLatin1String("selected")).toArray()) {
        int id = s.toInt();
        const int pi = int(v.partners.indexOf(id));
        if (pi >= 0) {
            id = v.clips.at(pi);
        }
        const int n = int(v.clips.indexOf(id)) + 1;
        if (n > 0) {
            v.selected << n;
        } else {
            v.selectionOther = true;
        }
    }
    std::sort(v.selected.begin(), v.selected.end());
    v.playhead = o.value(QLatin1String("playhead")).toInt();
    v.music = o.value(QLatin1String("music")).toInt(-1);
    const QJsonObject r = o.value(QLatin1String("running")).toObject();
    v.runningId = r.value(QLatin1String("id")).toString();
    v.runningWords = r.value(QLatin1String("words")).toString();
    for (const QJsonValue &p : r.value(QLatin1String("progress")).toArray()) {
        v.progress << p.toString();
    }
    v.runningSeconds = r.value(QLatin1String("seconds")).toInt();
    v.taskRecently = o.value(QLatin1String("taskRecently")).toBool() || v.busy();
    v.chatPending = o.value(QLatin1String("chatPending")).toBool();
    v.playing = o.value(QLatin1String("playing")).toBool();
    v.choiceOpen = o.value(QLatin1String("choiceOpen")).toBool();
    v.lastStepClip = o.value(QLatin1String("lastStepClip")).toInt(-1);
    return v;
}

QJsonObject Action::toJson() const
{
    QJsonObject o{{QStringLiteral("local"), local}};
    if (!intent.isEmpty()) {
        o.insert(QStringLiteral("intent"), intent);
    }
    if (!tool.isEmpty()) {
        o.insert(QStringLiteral("tool"), tool);
        o.insert(QStringLiteral("args"), args);
    }
    if (!target.isEmpty()) {
        o.insert(QStringLiteral("target"), target);
    }
    if (!what.isEmpty()) {
        o.insert(QStringLiteral("what"), what);
    }
    if (!reason.isEmpty()) {
        o.insert(QStringLiteral("reason"), reason);
    }
    if (!corrections.isEmpty()) {
        o.insert(QStringLiteral("corrections"), QJsonArray::fromStringList(corrections));
    }
    return o;
}

// =====================================================================================================================
// the grammar
// =====================================================================================================================
namespace {

Action defer(const QString &why)
{
    Action a;
    a.reason = why;
    return a;
}

QSet<QString> words(const char *list)
{
    QSet<QString> s;
    for (const QString &w : QString::fromLatin1(list).split(QLatin1Char(' '), Qt::SkipEmptyParts)) {
        s.insert(w);
    }
    return s;
}

// The closed vocabulary. A word outside it sends the message to the chat agent: content words ("baby", "dog"), shoot
// names, negations, judgement ("better", "look"), conjunctions other than "and" ("then", "also"), numbers with units.
const QSet<QString> &stopWords()
{
    static const QSet<QString> s = words("the a an for of on to at in with me my i i'm im you your is are be please can could would will want wanna "
                                         "need like i'd id i'll ill let lets let's lemme do up hey ok okay so now here thanks thank meanwhile "
                                         "meantime while runs run work working");
    return s;
}
const QSet<QString> &openers()
{
    static const QSet<QString> s = words("open show bring pull give get see display view");
    return s;
}
const QSet<QString> &manualWords()
{
    static const QSet<QString> s = words("myself manually hand own by");
    return s;
}
const QSet<QString> &verbs()
{
    // hands-on verbs: a card only with a first-person or by-hand marker (else the artist may be asking the agent to do it)
    static const QSet<QString> s = words("adjust tweak fine-tune nudge ride set fix dial change correct handle trim grade balance control level");
    return s;
}
const QSet<QString> &cardWords()
{
    static const QSet<QString> s = words("card panel controls control sliders slider tool tools wheels knobs module");
    return s;
}
const QList<QPair<QString, QSet<QString>>> &kindNouns()
{
    static const QList<QPair<QString, QSet<QString>>> k{
        {QStringLiteral("trim"), words("trim trimmer cut cuts edit-point in-point out-point")},
        {QStringLiteral("color"), words("colour wb white-balance exposure tint temperature temp grade grading scopes brightness contrast saturation "
                                        "correction colour-wheels")},
        {QStringLiteral("audio"), words("levels volume gain audio sound loudness mixer")},
        {QStringLiteral("looks"), words("looks grade-options")},
        {QStringLiteral("library"), words("library footage")},
    };
    return k;
}
// words only the fixed direct / busy patterns use, and target words
const QSet<QString> &otherWords()
{
    static const QSet<QString> s = words(
        "undo redo save project document everything play from start beginning top mute unmute select stop cancel abort halt never mind forget "
        "scrap kill status progress how far along going doing right what what's whats happening done finished yet still it that this whole "
        "sequence timeline "
        "clip clips shot shots between and after before end out tail head point edit under playhead current nearest next previous selected "
        "selection highlighted music song soundtrack last first second third fourth fifth sixth seventh eighth ninth tenth one two three four "
        "five six seven eight nine ten 1st 2nd 3rd made did thing step is task agent request pause playing playback");
    return s;
}

bool known(const QString &w)
{
    static const QRegularExpression num(QStringLiteral("^\\d{1,3}(st|nd|rd|th)?$"));
    if (num.match(w).hasMatch() || stopWords().contains(w) || openers().contains(w) || manualWords().contains(w) || verbs().contains(w)
        || cardWords().contains(w) || otherWords().contains(w)) {
        return true;
    }
    for (const auto &k : kindNouns()) {
        if (k.second.contains(w)) {
            return true;
        }
    }
    // the parts of the joined nouns ("white balance", "edit point", "grade options")
    static const QSet<QString> parts = words("white options wheels colour color colors colours fine tune");
    return parts.contains(w);
}

// ---- typos: corrected only toward a domain word, only when the word is not English, at most one per message ----------
std::atomic<const QSet<QString> *> s_english{nullptr};
void loadEnglish()
{
    static std::atomic<bool> started{false};
    if (started.exchange(true)) {
        return;
    }
    std::thread([]() {
        auto *set = new QSet<QString>();
        QFile f(QStringLiteral("/usr/share/dict/words")); // the system word list (macOS ships one)
        if (f.open(QIODevice::ReadOnly)) {
            const QList<QByteArray> lines = f.readAll().split('\n');
            set->reserve(lines.size());
            for (const QByteArray &l : lines) {
                if (!l.isEmpty()) {
                    set->insert(QString::fromLatin1(l).toLower());
                }
            }
        }
        s_english.store(set);
    }).detach();
}
bool english(const QString &w)
{
    const QSet<QString> *e = s_english.load();
    if (!e) {
        return true; // not loaded yet: never "correct" what may be a real word
    }
    if (e->contains(w)) {
        return true;
    }
    for (const char *suf : {"s", "es", "ed", "d", "ing", "ly"}) {
        const QString s = QLatin1String(suf);
        if (w.endsWith(s) && e->contains(w.chopped(s.size()))) {
            return true;
        }
    }
    return false;
}
// Damerau-Levenshtein distance <= 1
bool closeTo(const QString &a, const QString &b)
{
    if (a == b) {
        return true;
    }
    const int la = int(a.size()), lb = int(b.size());
    if (qAbs(la - lb) > 1) {
        return false;
    }
    if (la == lb) {
        int diff = 0, first = -1;
        for (int i = 0; i < la; ++i) {
            if (a.at(i) != b.at(i)) {
                if (diff++ == 0) {
                    first = i;
                }
            }
        }
        if (diff == 1) {
            return true;
        }
        return diff == 2 && first + 1 < la && a.at(first) == b.at(first + 1) && a.at(first + 1) == b.at(first) && a.mid(first + 2) == b.mid(first + 2);
    }
    const QString &s = la < lb ? a : b, &l = la < lb ? b : a;
    for (int i = 0; i < l.size(); ++i) {
        if (QString(l).remove(i, 1) == s) {
            return true;
        }
    }
    return false;
}
QString correct(const QString &w)
{
    static const QHash<QString, QString> fixed{{QStringLiteral("teh"), QStringLiteral("the")}};
    if (fixed.contains(w)) {
        return fixed.value(w);
    }
    if (w.size() < 3 || english(w)) {
        return QString();
    }
    static QStringList targets;
    if (targets.isEmpty()) {
        QSet<QString> all = openers() + verbs() + cardWords() + otherWords() + QSet<QString>{QStringLiteral("white"), QStringLiteral("balance")};
        for (const auto &k : kindNouns()) {
            all += k.second;
        }
        for (const QString &x : std::as_const(all)) {
            if (x.size() >= 4 && !x.contains(QLatin1Char('-')) && !x.at(0).isDigit()) {
                targets << x;
            }
        }
        targets.sort();
    }
    QString found;
    for (const QString &t : std::as_const(targets)) {
        if (closeTo(w, t)) {
            if (!found.isEmpty()) {
                return QString(); // two candidates: not sure
            }
            found = t;
        }
    }
    return found;
}

// ---- numbers -------------------------------------------------------------------------------------------------------
const QString NUM = QStringLiteral("(\\d{1,3}(?:st|nd|rd|th)?|first|second|third|fourth|fifth|sixth|seventh|eighth|ninth|tenth|last)");
const QString CARDINAL = QStringLiteral("(\\d{1,3}|one|two|three|four|five|six|seven|eight|nine|ten)");

int number(const QString &w, const View &v)
{
    static const QHash<QString, int> ord{{QStringLiteral("first"), 1}, {QStringLiteral("second"), 2},  {QStringLiteral("third"), 3},
                                         {QStringLiteral("fourth"), 4}, {QStringLiteral("fifth"), 5},  {QStringLiteral("sixth"), 6},
                                         {QStringLiteral("seventh"), 7}, {QStringLiteral("eighth"), 8}, {QStringLiteral("ninth"), 9},
                                         {QStringLiteral("tenth"), 10}, {QStringLiteral("one"), 1},    {QStringLiteral("two"), 2},
                                         {QStringLiteral("three"), 3},  {QStringLiteral("four"), 4},   {QStringLiteral("five"), 5},
                                         {QStringLiteral("six"), 6},    {QStringLiteral("seven"), 7},  {QStringLiteral("eight"), 8},
                                         {QStringLiteral("nine"), 9},   {QStringLiteral("ten"), 10}};
    if (w == QLatin1String("last")) {
        return v.n();
    }
    if (ord.contains(w)) {
        return ord.value(w);
    }
    QString d = w;
    d.remove(QRegularExpression(QStringLiteral("(st|nd|rd|th)$")));
    bool ok = false;
    const int n = d.toInt(&ok);
    return ok ? n : 0;
}

// ---- targets ---------------------------------------------------------------------------------------------------------
struct Target
{
    QString kind; // cut | in | out | next | prev | nearest | playhead | selection | clips | clip | music | sequence
    QList<int> n;
    bool cutLike() const
    {
        return kind == QLatin1String("cut") || kind == QLatin1String("in") || kind == QLatin1String("out") || kind == QLatin1String("next")
            || kind == QLatin1String("prev") || kind == QLatin1String("nearest");
    }
};

/** Finds the one target phrase of @p t and removes it. false: two different targets, or a malformed one. */
bool extractTarget(QString &t, const View &v, Target *out, QString *why)
{
    const QString CL = QStringLiteral("(?:clip|shot)");
    const QString NTH = QStringLiteral("(?:the )?(?:%1 %2|%3 %1)").arg(CL, CARDINAL, NUM); // "clip 4" | "the fourth clip"
    struct Rule
    {
        QString kind;
        QRegularExpression rx;
    };
    static QList<Rule> rules;
    if (rules.isEmpty()) {
        auto R = [](const QString &p) { return QRegularExpression(QStringLiteral("\\b") + p + QStringLiteral("\\b")); };
        rules = {
            {QStringLiteral("cut"), R(QStringLiteral("(?:the )?(?:(?:cut|edit|edit-point) )?between (?:the )?(?:clips? |shots? )?(?:%1|%2)(?: %3)? and (?:the )?(?:%3 )?(?:%1|%2)(?: %3s?)?")
                                          .arg(NUM, CARDINAL, CL))},
            {QStringLiteral("out"), R(QStringLiteral("(?:the )?(?:cut|edit|edit-point) (?:after|at the end of) %1").arg(NTH))},
            {QStringLiteral("in"), R(QStringLiteral("(?:the )?(?:cut|edit|edit-point) (?:before|at the start of) %1").arg(NTH))},
            {QStringLiteral("out"), R(QStringLiteral("(?:the )?(?:end|out-point|out|tail) of %1").arg(NTH))},
            {QStringLiteral("in"), R(QStringLiteral("(?:the )?(?:start|in-point|in|head|beginning) of %1").arg(NTH))},
            {QStringLiteral("next"), R(QStringLiteral("(?:the )?next (?:cut|edit|edit-point)"))},
            {QStringLiteral("prev"), R(QStringLiteral("(?:the )?previous (?:cut|edit|edit-point)"))},
            {QStringLiteral("nearest"), R(QStringLiteral("(?:this|the nearest|the current|nearest|current) (?:cut|edit|edit-point)"))},
            {QStringLiteral("playhead"), R(QStringLiteral("(?:(?:the )?(?:clip|shot) )?(?:under|at) the playhead|(?:the )?current (?:clip|shot)"))},
            {QStringLiteral("selection"), R(QStringLiteral("(?:this|the selected|selected|the highlighted) (?:clip|shot)|(?:the )?selection"))},
            {QStringLiteral("clips"), R(QStringLiteral("(?:the )?%1 and (?:the )?%1 (?:clip|shot)s?|(?:clip|shot)s (\\d{1,3}) and (\\d{1,3})").arg(NUM))},
            {QStringLiteral("clip"), R(NTH)},
            {QStringLiteral("music"), R(QStringLiteral("(?:the )?(?:music|song|soundtrack)"))},
            {QStringLiteral("sequence"), R(QStringLiteral("(?:the )?(?:whole )?(?:sequence|timeline)"))},
        };
    }
    bool found = false;
    for (const Rule &r : std::as_const(rules)) {
        QRegularExpressionMatch m = r.rx.match(t);
        if (!m.hasMatch()) {
            continue;
        }
        if (found) {
            *why = QStringLiteral("two targets");
            return false;
        }
        found = true;
        out->kind = r.kind;
        for (int g = 1; g <= m.lastCapturedIndex(); ++g) {
            if (!m.captured(g).isEmpty()) {
                const int n = number(m.captured(g), v);
                if (n <= 0) {
                    *why = QStringLiteral("a shot number it cannot read");
                    return false;
                }
                out->n << n;
            }
        }
        t.replace(m.capturedStart(), m.capturedLength(), QStringLiteral(" "));
        t = t.simplified();
        // a second phrase of the same kind ("clip 2 ... clip 5")
        if (r.rx.match(t).hasMatch()) {
            *why = QStringLiteral("two targets");
            return false;
        }
    }
    if (found && out->kind == QLatin1String("cut")) {
        if (out->n.size() != 2 || qAbs(out->n.at(0) - out->n.at(1)) != 1) {
            *why = QStringLiteral("a cut between shots that are not neighbours");
            return false;
        }
        out->n = {qMin(out->n.at(0), out->n.at(1))};
    }
    if (!found) {
        out->kind.clear();
    }
    return true;
}

QString clipWords(int n, const View &v)
{
    return n == v.n() && n > 1 ? QStringLiteral("the last shot (%1)").arg(n) : QStringLiteral("shot %1").arg(n);
}

bool inRange(const QList<int> &ns, const View &v)
{
    for (int n : ns) {
        if (n < 1 || n > v.n()) {
            return false;
        }
    }
    return !ns.isEmpty();
}

Action panel(const QString &panelName, const QString &target, const QString &what)
{
    Action a;
    a.local = true;
    a.intent = QStringLiteral("card.") + panelName;
    a.tool = QStringLiteral("ui.open_panel");
    a.args = QJsonObject{{QStringLiteral("panel"), panelName}};
    if (!target.isEmpty() && target != QLatin1String("sequence")) {
        a.args.insert(QStringLiteral("target"), target);
    }
    a.target = target.isEmpty() ? QStringLiteral("sequence") : target;
    a.what = what;
    return a;
}

// ---- the launchers' default targets (README 10.1) -------------------------------------------------------------------
Action trimDefault(const View &v)
{
    if (!v.hasSequence) {
        return defer(QStringLiteral("There's no cut open yet."));
    }
    if (v.n() < 2) {
        return defer(QStringLiteral("The cut has only one shot, so there's no cut to trim yet."));
    }
    if (!v.selected.isEmpty()) {
        // the selected clip's edge nearest the playhead (an edge with a clip on the other side)
        const int s = v.selected.first();
        const int in = v.starts.at(s - 1), out = in + v.lengths.at(s - 1);
        const bool hasIn = s > 1, hasOut = s < v.n();
        const bool useIn = hasIn && (!hasOut || qAbs(v.playhead - in) < qAbs(v.playhead - out));
        if (useIn) {
            return panel(QStringLiteral("trim"), QStringLiteral("clip_in:%1").arg(s), QStringLiteral("the cut between shot %1 and %2").arg(s - 1).arg(s));
        }
        return panel(QStringLiteral("trim"), QStringLiteral("cut:%1").arg(s), QStringLiteral("the cut between shot %1 and %2").arg(s).arg(s + 1));
    }
    const int k = v.nearestCut();
    return panel(QStringLiteral("trim"), QStringLiteral("cut:%1").arg(k), QStringLiteral("the cut between shot %1 and %2").arg(k).arg(k + 1));
}

Action colourDefault(const View &v)
{
    if (!v.hasSequence) {
        return defer(QStringLiteral("There's no cut open yet."));
    }
    if (v.n() == 0) {
        return defer(QStringLiteral("The cut has no shots yet."));
    }
    if (!v.selected.isEmpty()) {
        return panel(QStringLiteral("color"), QStringLiteral("selection"), QStringLiteral("the selected shot (%1)").arg(clipWords(v.selected.first(), v)));
    }
    if (v.under() > 0) {
        return panel(QStringLiteral("color"), QStringLiteral("playhead"), QStringLiteral("the shot under the playhead (%1)").arg(clipWords(v.under(), v)));
    }
    return defer(QStringLiteral("Select a shot, or put the playhead over one."));
}

Action levelsDefault(const View &v)
{
    if (!v.hasSequence) {
        return defer(QStringLiteral("There's no cut open yet."));
    }
    if (v.n() == 0 && v.music < 0) {
        return defer(QStringLiteral("The cut has no shots yet."));
    }
    if (!v.selected.isEmpty() || v.selectionOther) {
        return panel(QStringLiteral("audio"), QStringLiteral("selection"), QStringLiteral("the selected shots"));
    }
    return panel(QStringLiteral("audio"), QString(), QStringLiteral("the whole cut"));
}

Action looksDefault(const View &v)
{
    if (!v.hasLibrary) {
        return defer(QStringLiteral("Looks need your footage: drop it on the chat first."));
    }
    if (!v.hasSequence) {
        return defer(QStringLiteral("There's no cut open yet."));
    }
    if (v.n() == 0) {
        return defer(QStringLiteral("The cut has no shots yet."));
    }
    Action a;
    a.local = true;
    // [lookfix] the Looks launcher, /looks and "show me a few looks" open the compare view (README 16): the looks at the
    // same moments, full quality (grade.compare posts the grade options as a look-compare card)
    a.intent = QStringLiteral("card.compare");
    a.tool = QStringLiteral("grade.compare");
    a.target = QStringLiteral("sequence");
    a.what = QStringLiteral("looks for %1").arg(v.sequence.isEmpty() ? QStringLiteral("the cut") : QStringLiteral("\"%1\"").arg(AgentTools::cutLabel(v.sequence)));
    return a;
}

Action libraryDefault(const View &v)
{
    if (!v.hasLibrary) {
        return defer(QStringLiteral("There's no footage yet: drop it on the chat."));
    }
    Action a;
    a.local = true;
    a.intent = QStringLiteral("card.library");
    a.tool = QStringLiteral("ui.card");
    a.target = QStringLiteral("library");
    a.what = QStringLiteral("your footage");
    return a;
}

Action direct(const QString &intent, const QString &tool, const QJsonObject &args, const QString &what)
{
    Action a;
    a.local = true;
    a.intent = intent;
    a.tool = tool;
    a.args = args;
    a.what = what;
    return a;
}

Action playRange(const View &v, int from, int to, const QString &what)
{
    if (!v.hasSequence || v.n() == 0) {
        return defer(QStringLiteral("There's nothing to play yet: the cut is empty."));
    }
    return direct(QStringLiteral("direct.play"), QStringLiteral("monitor.play_range"), QJsonObject{{QStringLiteral("from"), from}, {QStringLiteral("to"), to}}, what);
}

int sequenceEnd(const View &v)
{
    int end = 0;
    for (int i = 0; i < v.n(); ++i) {
        end = qMax(end, v.starts.at(i) + v.lengths.at(i));
    }
    return qMax(0, end - 1);
}

/** [latency] "brighter", "a bit warmer", "make the second shot a little darker": one plain grade step on ONE shot, done at
 *  once with its picture (the colour card on that shot), the words after. Only the literal request: exposure +-0.3 stop,
 *  white balance +-6 (the same steps as grade.refine and the colour card's buttons); "a bit" halves, "much" doubles. No
 *  target named: the one selected shot, else the shot under the playhead. Anything else (two shots, the whole cut, "it",
 *  a running task or an earlier message still being answered, a typo) goes to the chat agent. */
Action gradeStep(const QString &t, const View &v)
{
    static const QRegularExpression rx(QStringLiteral("^(?:(?:make|go|turn|grade) )?(?:(a (?:little |tiny )?bit|a little|slightly|a touch|a tad|much|a lot|way|quite a bit) )?"
                                                      "(brighter|darker|warmer|cooler)$"));
    // "undo that" / "put it back" right after a direct step: that step (the editor's undo, one step)
    static const QRegularExpression undoThat(QStringLiteral("^(?:undo (?:that|it|this)|put it back|take (?:that|it) back|go back)$"));
    if (undoThat.match(t).hasMatch()) {
        const int n = int(v.clips.indexOf(v.lastStepClip)) + 1;
        if (v.lastStepClip < 0 || n < 1) {
            return defer(QStringLiteral("not a grade step"));
        }
        if (v.chatPending || v.busy()) {
            return defer(QStringLiteral("an earlier request is still being answered"));
        }
        Action a = direct(QStringLiteral("direct.undo"), QStringLiteral("project.undo_stack"), QJsonObject{{QStringLiteral("do"), QStringLiteral("undo")}},
                          QStringLiteral("the change to ") + clipWords(n, v));
        return a;
    }
    static const QRegularExpression dirWord(QStringLiteral("\\b(?:brighter|darker|warmer|cooler)$"));
    if (!dirWord.match(t).hasMatch()) {
        return defer(QStringLiteral("not a grade step"));
    }
    QString t2 = t;
    // a pronoun with exactly one referent: the shot of the direct step just answered (the newest line)
    static const QRegularExpression pron(QStringLiteral("^(?:make |go |turn )?(?:it|that|that one|this one|that shot) "));
    bool viaPronoun = false;
    if (pron.match(t2).hasMatch()) {
        const int n = int(v.clips.indexOf(v.lastStepClip)) + 1;
        if (v.lastStepClip < 0 || n < 1) {
            return defer(QStringLiteral("a word that refers to the conversation"));
        }
        t2.replace(pron, QStringLiteral("make shot %1 ").arg(n));
        viaPronoun = true;
    }
    Q_UNUSED(viaPronoun)
    QString rest = t2;
    Target tg;
    QString why;
    if (!extractTarget(rest, v, &tg, &why)) {
        return defer(why);
    }
    const QRegularExpressionMatch m = rx.match(rest.simplified());
    if (!m.hasMatch()) {
        return defer(QStringLiteral("not a grade step"));
    }
    if (v.chatPending || v.busy()) {
        return defer(QStringLiteral("an earlier request is still being answered: this change waits its turn"));
    }
    if (!v.hasSequence || v.n() == 0) {
        return defer(QStringLiteral("there's no cut open yet"));
    }
    if (tg.kind.isEmpty() && v.choiceOpen) {
        return defer(QStringLiteral("a choice or a question is open: the direction may be about it"));
    }
    int n = 0;
    if (tg.kind == QLatin1String("clip") && tg.n.size() == 1) {
        n = tg.n.first();
    } else if (tg.kind == QLatin1String("selection")) {
        n = v.selected.size() == 1 && !v.selectionOther ? v.selected.first() : 0;
    } else if (tg.kind == QLatin1String("playhead")) {
        n = v.under();
    } else if (tg.kind.isEmpty()) {
        n = v.selected.size() == 1 && !v.selectionOther ? v.selected.first() : (v.selected.isEmpty() && !v.selectionOther ? v.under() : 0);
    } else {
        return defer(QStringLiteral("a grade step on more than one shot"));
    }
    if (n < 1 || n > v.n()) {
        return defer(QStringLiteral("it isn't clear which shot"));
    }
    const QString amount = m.captured(1);
    const double k = amount.isEmpty() ? 1.0 : (amount == QLatin1String("much") || amount == QLatin1String("a lot") || amount == QLatin1String("way") ? 2.0 : 0.5);
    const QString dir = m.captured(2);
    QJsonObject offset;
    if (dir == QLatin1String("brighter") || dir == QLatin1String("darker")) {
        offset.insert(QStringLiteral("exposure"), (dir == QLatin1String("brighter") ? 0.3 : -0.3) * k);
    } else {
        offset.insert(QStringLiteral("temp"), (dir == QLatin1String("warmer") ? 6.0 : -6.0) * k);
    }
    const QString word = (amount.isEmpty() ? QString() : (k > 1 ? QStringLiteral("much ") : QStringLiteral("a bit "))) + dir;
    Action a = direct(QStringLiteral("direct.grade"), QStringLiteral("grade.set"),
                      QJsonObject{{QStringLiteral("clipIds"), QJsonArray{v.clips.at(n - 1)}}, {QStringLiteral("offset"), offset},
                                  {QStringLiteral("label"), QString(QString(word.at(0).toUpper()) + word.mid(1))}},
                      clipWords(n, v));
    a.target = QStringLiteral("clip:%1").arg(n);
    a.reason = word; // what was done, in the artist's own words (the reply)
    return a;
}

/** a card for @p kind on target @p tg; defer when the target does not suit the card */
Action cardFor(const QString &kind, const Target &tg, const View &v)
{
    if (!v.hasSequence && kind != QLatin1String("library")) {
        return defer(QStringLiteral("there's no cut open yet"));
    }
    if (kind == QLatin1String("library")) {
        return tg.kind.isEmpty() ? libraryDefault(v) : defer(QStringLiteral("your footage has no parts to open"));
    }
    if (kind == QLatin1String("looks")) {
        return (tg.kind.isEmpty() || tg.kind == QLatin1String("sequence")) ? looksDefault(v) : defer(QStringLiteral("looks are for the whole cut"));
    }
    if (kind == QLatin1String("trim")) {
        const QString &k = tg.kind;
        auto cut = [&](int c) {
            if (c < 1 || c >= v.n()) {
                return defer(QStringLiteral("no such cut"));
            }
            return panel(QStringLiteral("trim"), QStringLiteral("cut:%1").arg(c), QStringLiteral("the cut between shot %1 and %2").arg(c).arg(c + 1));
        };
        if (k.isEmpty()) {
            return trimDefault(v);
        }
        if (k == QLatin1String("cut") || k == QLatin1String("out") || (k == QLatin1String("clip") && tg.n.size() == 1)) {
            return inRange(tg.n, v) ? cut(tg.n.first()) : defer(QStringLiteral("there's no shot with that number"));
        }
        if (k == QLatin1String("in")) {
            if (!inRange(tg.n, v) || tg.n.first() < 2) {
                return defer(QStringLiteral("there's no cut before that shot"));
            }
            const int c = tg.n.first();
            return panel(QStringLiteral("trim"), QStringLiteral("clip_in:%1").arg(c), QStringLiteral("the cut between shot %1 and %2").arg(c - 1).arg(c));
        }
        if (k == QLatin1String("next")) {
            return v.nextCut() > 0 ? cut(v.nextCut()) : defer(QStringLiteral("no cut after the playhead"));
        }
        if (k == QLatin1String("prev")) {
            return v.previousCut() > 0 ? cut(v.previousCut()) : defer(QStringLiteral("no cut before the playhead"));
        }
        if (k == QLatin1String("nearest")) {
            return v.nearestCut() > 0 ? cut(v.nearestCut()) : defer(QStringLiteral("no cut"));
        }
        if (k == QLatin1String("selection")) {
            return v.selected.size() == 1 ? trimDefault(v) : defer(QStringLiteral("select one shot first"));
        }
        return defer(QStringLiteral("a trim target it cannot place"));
    }
    if (kind == QLatin1String("color")) {
        if (tg.kind.isEmpty()) {
            return colourDefault(v);
        }
        if (tg.kind == QLatin1String("clip") && tg.n.size() == 1) {
            return inRange(tg.n, v) ? panel(QStringLiteral("color"), QStringLiteral("clip:%1").arg(tg.n.first()), clipWords(tg.n.first(), v))
                                    : defer(QStringLiteral("there's no shot with that number"));
        }
        if (tg.kind == QLatin1String("selection")) {
            return v.selected.size() == 1 && !v.selectionOther
                ? panel(QStringLiteral("color"), QStringLiteral("selection"), QStringLiteral("the selected shot (%1)").arg(clipWords(v.selected.first(), v)))
                : defer(QStringLiteral("select one shot first"));
        }
        if (tg.kind == QLatin1String("playhead")) {
            return v.under() > 0 ? panel(QStringLiteral("color"), QStringLiteral("playhead"),
                                         QStringLiteral("the shot under the playhead (%1)").arg(clipWords(v.under(), v)))
                                 : defer(QStringLiteral("there's no shot under the playhead"));
        }
        return defer(QStringLiteral("a colour target it cannot place"));
    }
    // audio
    if (tg.kind.isEmpty() || tg.kind == QLatin1String("sequence")) {
        return panel(QStringLiteral("audio"), QString(), QStringLiteral("the whole cut"));
    }
    if (tg.kind == QLatin1String("music")) {
        return v.music >= 0 ? panel(QStringLiteral("audio"), QStringLiteral("music"), QStringLiteral("the music")) : defer(QStringLiteral("there's no music in this cut"));
    }
    if ((tg.kind == QLatin1String("clip") || tg.kind == QLatin1String("clips")) && inRange(tg.n, v)) {
        QStringList parts, names;
        for (int n : tg.n) {
            parts << QStringLiteral("clip:%1").arg(n);
            names << QString::number(n);
        }
        return panel(QStringLiteral("audio"), parts.join(QLatin1Char(',')),
                     (names.size() == 1 ? QStringLiteral("shot ") : QStringLiteral("shots ")) + names.join(QStringLiteral(" and ")));
    }
    if (tg.kind == QLatin1String("selection")) {
        return v.selected.isEmpty() ? defer(QStringLiteral("nothing selected")) : panel(QStringLiteral("audio"), QStringLiteral("selection"), QStringLiteral("the selected shots"));
    }
    if (tg.kind == QLatin1String("playhead")) {
        return v.under() > 0 ? panel(QStringLiteral("audio"), QStringLiteral("clip:%1").arg(v.under()), clipWords(v.under(), v)) : defer(QStringLiteral("there's no shot under the playhead"));
    }
    return defer(QStringLiteral("a levels target it cannot place"));
}

/** audio clip ids of a mute / unmute target; empty with @p why when not clear */
QJsonArray soundIds(const Target &tg, const View &v, QString *what, QString *why)
{
    QJsonArray ids;
    auto addClip = [&](int n) {
        const int p = v.partners.value(n - 1, -1);
        if (p < 0) {
            *why = QStringLiteral("shot %1 has no sound of its own").arg(n);
            return false;
        }
        ids.append(p);
        return true;
    };
    if (tg.kind == QLatin1String("music")) {
        if (v.music < 0) {
            *why = QStringLiteral("there's no music in this cut");
            return {};
        }
        *what = QStringLiteral("the music");
        return QJsonArray{v.music};
    }
    if ((tg.kind == QLatin1String("clip") || tg.kind == QLatin1String("clips")) && inRange(tg.n, v)) {
        QStringList names;
        for (int n : tg.n) {
            if (!addClip(n)) {
                return {};
            }
            names << QString::number(n);
        }
        *what = (names.size() == 1 ? QStringLiteral("shot ") : QStringLiteral("shots ")) + names.join(QStringLiteral(" and "));
        return ids;
    }
    if (tg.kind == QLatin1String("selection") && !v.selected.isEmpty() && !v.selectionOther) {
        for (int n : v.selected) {
            if (!addClip(n)) {
                return {};
            }
        }
        *what = v.selected.size() == 1 ? QStringLiteral("the selected shot (%1)").arg(clipWords(v.selected.first(), v)) : QStringLiteral("the selected shots");
        return ids;
    }
    *why = QStringLiteral("it isn't clear which shot to mute");
    return {};
}

QString statusSentence(const View &v)
{
    QString words = v.runningWords.simplified();
    if (words.size() > 70) {
        words = words.left(69) + QChar(0x2026);
    }
    QString last = v.progress.isEmpty() ? QStringLiteral("starting") : v.progress.constLast();
    if (!last.isEmpty()) {
        last[0] = last.at(0).toLower();
    }
    while (last.endsWith(QLatin1Char('.')) || last.endsWith(QChar(0x2026))) {
        last.chop(1);
    }
    return QStringLiteral("Still working on \"%1\": %2.").arg(words, last);
}

} // namespace

// =====================================================================================================================
// commands (launchers and slash commands)
// =====================================================================================================================

Action command(const QString &nameIn, const QString &argIn, const View &v)
{
    const QString name = nameIn.trimmed().toLower();
    const QString arg = argIn.trimmed().toLower();
    auto withNumber = [&](const QString &kind) -> Action {
        // "/trim 3" = the cut after clip 3; "/colour last"; "/levels music"
        Target tg;
        if (arg == QLatin1String("music") && kind == QLatin1String("audio")) {
            tg.kind = QStringLiteral("music");
        } else if (arg == QLatin1String("all") || arg == QLatin1String("sequence")) {
            tg.kind = QStringLiteral("sequence");
        } else if (arg == QLatin1String("selection") || arg == QLatin1String("selected") || arg == QLatin1String("this")) {
            tg.kind = QStringLiteral("selection");
        } else if (arg == QLatin1String("playhead") || arg == QLatin1String("here")) {
            tg.kind = kind == QLatin1String("trim") ? QStringLiteral("nearest") : QStringLiteral("playhead");
        } else if (arg == QLatin1String("next")) {
            tg.kind = QStringLiteral("next");
        } else if (arg == QLatin1String("previous") || arg == QLatin1String("prev")) {
            tg.kind = QStringLiteral("prev");
        } else {
            const int n = number(arg, v);
            if (n <= 0) {
                return defer(QStringLiteral("\"%1\" is not a shot number (try 1 to %2, first or last).").arg(argIn.trimmed()).arg(v.n()));
            }
            tg.kind = QStringLiteral("clip");
            tg.n = {n};
            if (kind == QLatin1String("trim") && (n < 1 || n >= v.n())) {
                return defer(v.n() < 2 ? QStringLiteral("The cut has only one shot, so there's no cut to trim yet.")
                                       : QStringLiteral("There is no cut after shot %1: cuts are after shots 1 to %2.").arg(n).arg(v.n() - 1));
            }
            if (n > v.n()) {
                return defer(QStringLiteral("There is no shot %1: the cut has %2.").arg(n).arg(v.n()));
            }
        }
        Action a = cardFor(kind, tg, v);
        if (!a.local && a.reason.size() && a.reason.at(0).isLower()) {
            a.reason = QStringLiteral("Cannot open that: %1.").arg(a.reason);
        }
        return a;
    };
    if (name == QLatin1String("trim")) {
        return arg.isEmpty() ? trimDefault(v) : withNumber(QStringLiteral("trim"));
    }
    if (name == QLatin1String("colour") || name == QLatin1String("color") || name == QLatin1String("wb") || name == QLatin1String("grade")) {
        return arg.isEmpty() ? colourDefault(v) : withNumber(QStringLiteral("color"));
    }
    if (name == QLatin1String("levels") || name == QLatin1String("audio") || name == QLatin1String("level")) {
        return arg.isEmpty() ? levelsDefault(v) : withNumber(QStringLiteral("audio"));
    }
    if (name == QLatin1String("looks") || name == QLatin1String("options")) {
        return looksDefault(v);
    }
    // [compare] the looks at the same moments of the open cut, full quality (README 16)
    if (name == QLatin1String("compare")) {
        return looksDefault(v);
    }
    if (name == QLatin1String("footage") || name == QLatin1String("library")) { // "library": a silent old spelling
        return libraryDefault(v);
    }
    if (name == QLatin1String("share") || name == QLatin1String("export")) { // [export] the same card as the toolbar's Share
        if (!v.hasSequence || v.n() == 0) {
            return defer(QStringLiteral("There's no cut to share yet."));
        }
        Action a;
        a.local = true;
        a.intent = QStringLiteral("card.share");
        a.tool = QStringLiteral("export.share");
        a.target = QStringLiteral("sequence");
        a.what = v.sequence.isEmpty() ? QStringLiteral("the cut") : QStringLiteral("\"%1\"").arg(AgentTools::cutLabel(v.sequence));
        return a;
    }
    // [review r1] /undo and /redo share the document's undo stack with a running task and with requests still being answered
    if ((name == QLatin1String("undo") || name == QLatin1String("redo")) && v.busy()) {
        return defer(QStringLiteral("I'm still working on your request; undo that from its line, or stop it first."));
    }
    if ((name == QLatin1String("undo") || name == QLatin1String("redo")) && v.chatPending) {
        return defer(QStringLiteral("An earlier request is still being answered; %1 when it has landed.").arg(name));
    }
    if (name == QLatin1String("undo")) {
        return direct(QStringLiteral("direct.undo"), QStringLiteral("project.undo_stack"), QJsonObject{{QStringLiteral("do"), QStringLiteral("undo")}}, QStringLiteral("undo"));
    }
    if (name == QLatin1String("redo")) {
        return direct(QStringLiteral("direct.redo"), QStringLiteral("project.undo_stack"), QJsonObject{{QStringLiteral("do"), QStringLiteral("redo")}}, QStringLiteral("redo"));
    }
    if (name == QLatin1String("save")) {
        if (!v.hasSequence) {
            return defer(QStringLiteral("There's nothing to keep yet."));
        }
        // work is kept by itself: /save is no longer offered, but still understood (and still saves) [flow-words]
        return direct(QStringLiteral("direct.save"), QStringLiteral("project.save"), QJsonObject(), QStringLiteral("save"));
    }
    if (name == QLatin1String("play")) {
        if (arg.isEmpty()) {
            return playRange(v, v.playhead, sequenceEnd(v), QStringLiteral("from the playhead"));
        }
        if (arg == QLatin1String("start") || arg == QLatin1String("beginning") || arg == QLatin1String("all")) {
            return playRange(v, 0, sequenceEnd(v), QStringLiteral("from the start"));
        }
        const int n = number(arg, v);
        if (n < 1 || n > v.n()) {
            return defer(QStringLiteral("There is no shot %1 to play.").arg(argIn.trimmed()));
        }
        return playRange(v, v.starts.at(n - 1), v.starts.at(n - 1) + v.lengths.at(n - 1) - 1, clipWords(n, v));
    }
    if (name == QLatin1String("stop")) {
        if (!v.busy()) {
            return defer(QStringLiteral("Nothing is running."));
        }
        return direct(QStringLiteral("busy.stop"), QStringLiteral("task.cancel"), QJsonObject{{QStringLiteral("id"), v.runningId}}, QStringLiteral("the running task"));
    }
    return defer(QStringLiteral("There is no command /%1.").arg(name));
}

QJsonArray commands(const View &v)
{
    // name, label, hint for the slash menu, accessible description, launcher (shown as a button), shortcut
    struct C
    {
        const char *name, *label, *hint, *description;
        bool launcher;
        const char *shortcut;
    };
    static const C list[] = {
        {"trim", "Trim", "/trim [n]", "Trim the cut nearest the playhead, or the selected shot's nearest edge; n: the cut after shot n", true, "⌥⌘1"},
        {"colour", "Colour", "/colour [n|first|last]", "Colour of the selected shot, or of the shot under the playhead", true, "⌥⌘2"},
        {"levels", "Levels", "/levels [n|music]", "Levels of the selected shots, or of the whole cut", true, "⌥⌘3"},
        {"looks", "Looks", "/looks", "Looks for the cut: you choose", true, "⌥⌘4"},
        {"footage", "Footage", "/footage", "Show your footage", true, "⌥⌘5"},
        {"compare", "Compare looks", "/compare", "A few looks at the same moments, full quality: you choose", false, ""},
        // room for Stabilise: {"stabilise", "Stabilise", "/stabilise [n]", "...", true, "⌥⌘6"},
        {"undo", "Undo", "/undo", "Undo your last step", false, "⌘Z"},
        {"redo", "Redo", "/redo", "Redo", false, "⇧⌘Z"},
        {"play", "Play", "/play [start|n]", "Play from the playhead, from the start, or shot n", false, ""},
        {"stop", "Stop", "/stop", "Stop the work in progress", false, "⌘."},
        {"share", "Share", "/share", "Share the cut: for keeping, for sending or a master", false, ""},
    };
    QJsonArray out;
    for (const C &c : list) {
        const Action a = command(QLatin1String(c.name), QString(), v);
        out.append(QJsonObject{{QStringLiteral("name"), QLatin1String(c.name)},
                               {QStringLiteral("label"), QString::fromUtf8(c.label)},
                               {QStringLiteral("hint"), QString::fromUtf8(c.hint)},
                               {QStringLiteral("description"), QString::fromUtf8(c.description)},
                               {QStringLiteral("launcher"), c.launcher},
                               {QStringLiteral("shortcut"), QString::fromUtf8(c.shortcut)},
                               {QStringLiteral("enabled"), a.local},
                               {QStringLiteral("why"), a.local ? QString() : a.reason},
                               {QStringLiteral("what"), a.what}});
    }
    return out;
}

// =====================================================================================================================
// the recogniser
// =====================================================================================================================

Action recognise(const QString &textIn, const View &v)
{
    loadEnglish();
    QString t = textIn.trimmed();
    if (t.startsWith(QLatin1Char('/'))) {
        static const QRegularExpression slash(QStringLiteral("^/([A-Za-z]+)\\s*(.*)$"));
        const QRegularExpressionMatch m = slash.match(t);
        if (!m.hasMatch()) {
            return defer(QStringLiteral("not a command"));
        }
        Action a = command(m.captured(1), m.captured(2), v);
        if (!a.local && a.reason.startsWith(QLatin1String("There is no command"))) {
            return defer(a.reason); // an unknown "/word": the chat agent reads it as text
        }
        if (!a.local) {
            a.intent = QStringLiteral("refused");
        }
        return a;
    }
    if (t.isEmpty() || t.size() > 120 || t.contains(QLatin1Char('\n'))) {
        return defer(QStringLiteral("long or empty"));
    }
    t = t.toLower();
    t.replace(QChar(0x2019), QLatin1Char('\'')).replace(QChar(0x2018), QLatin1Char('\'')).replace(QChar(0x201C), QLatin1Char('"'));
    t.replace(QChar(0x201D), QLatin1Char('"')).replace(QChar(0x2013), QLatin1Char('-')).replace(QChar(0x2014), QLatin1Char('-'));
    static const QRegularExpression punct(QStringLiteral("[\"!?.;:()]+"));
    t.replace(punct, QStringLiteral(" "));
    static const QList<QPair<QRegularExpression, QString>> joins{
        {QRegularExpression(QStringLiteral("\\bw/b\\b")), QStringLiteral("wb")},
        {QRegularExpression(QStringLiteral("\\bcolou?rs?\\b")), QStringLiteral("colour")},
        {QRegularExpression(QStringLiteral("\\bfine[- ]?tune\\b")), QStringLiteral("fine-tune")},
        {QRegularExpression(QStringLiteral("\\bwhite balance\\b")), QStringLiteral("white-balance")},
        {QRegularExpression(QStringLiteral("\\bedit points?\\b")), QStringLiteral("edit-point")},
        {QRegularExpression(QStringLiteral("\\bin points?\\b")), QStringLiteral("in-point")},
        {QRegularExpression(QStringLiteral("\\bout points?\\b")), QStringLiteral("out-point")},
        {QRegularExpression(QStringLiteral("\\bgrade options\\b")), QStringLiteral("grade-options")},
        {QRegularExpression(QStringLiteral("\\bcolour wheels\\b")), QStringLiteral("colour-wheels")},
        {QRegularExpression(QStringLiteral("\\bby hand\\b")), QStringLiteral("by-hand")},
        {QRegularExpression(QStringLiteral("\\bmy own\\b")), QStringLiteral("by-hand")},
    };
    // one comma: only a courtesy or a by-hand marker on either side ("wb this shot, by hand", "ok, undo")
    QStringList parts = t.split(QLatin1Char(','), Qt::SkipEmptyParts);
    for (QString &p : parts) {
        p = p.simplified();
    }
    parts.removeAll(QString());
    if (parts.size() > 2) {
        return defer(QStringLiteral("a list"));
    }
    if (parts.size() == 2) {
        static const QSet<QString> tails = words("by_hand myself manually please now thanks");
        static const QSet<QString> heads = words("ok okay please hey so");
        QString tail = parts.at(1);
        tail.replace(QLatin1Char(' '), QLatin1Char('_'));
        if (tails.contains(tail)) {
            t = parts.at(0) + QLatin1Char(' ') + parts.at(1);
        } else if (heads.contains(parts.at(0))) {
            t = parts.at(1);
        } else if (parts.at(0) == QLatin1String("never mind") && parts.at(1) == QLatin1String("forget it")) {
            t = QStringLiteral("never mind forget it");
        } else {
            return defer(QStringLiteral("two clauses"));
        }
    } else {
        t = parts.value(0);
    }
    // [lookfix] the plain ways of asking to compare looks ("compare looks", "show me a few looks"): the look-compare card;
    // before the word check, so only these phrasings are taken (a lone "compare" or "few" still goes to the chat agent)
    static const QList<QPair<QRegularExpression, QString>> lookPhrases{
        {QRegularExpression(QStringLiteral("\\b(?:a few|a couple of|couple of|some|several) looks\\b")), QStringLiteral("looks")},
        {QRegularExpression(QStringLiteral("\\bcompar(?:e|ing) (?:the |some |a few |a couple of )?looks\\b")), QStringLiteral("show looks")},
    };
    for (const auto &j : lookPhrases) {
        t.replace(j.first, j.second);
    }
    // [latency] a plain grade step ("a bit warmer", "make the second shot brighter"): before the word check, so only
    // these exact forms are taken (gradeStep's own pattern); a typo or any other word keeps the old path
    {
        static const QRegularExpression lead0(QStringLiteral("^(?:(?:ok|okay|hey|so|now|please)\\s+)+"));
        static const QRegularExpression trail0(QStringLiteral("(?:\\s+(?:please|now|thanks|thank you))+$"));
        QString g = t.simplified();
        g.replace(lead0, QString());
        g.replace(trail0, QString());
        const Action a = gradeStep(g.simplified(), v);
        if (a.local || a.reason != QLatin1String("not a grade step")) {
            return a;
        }
    }
    // typos (at most one, only toward a domain word, only when the word is not English)
    QStringList toks = t.split(QLatin1Char(' '), Qt::SkipEmptyParts);
    QStringList corrections;
    for (QString &w : toks) {
        if (known(w)) {
            continue;
        }
        const QString c = correct(w);
        if (c.isEmpty()) {
            return defer(QStringLiteral("unknown word \"%1\"").arg(w));
        }
        corrections << w + QStringLiteral(">") + c;
        w = c;
    }
    if (corrections.size() > 1) {
        return defer(QStringLiteral("more than one typo"));
    }
    t = toks.join(QLatin1Char(' '));
    for (const auto &j : joins) {
        t.replace(j.first, j.second);
    }
    // courtesy at either end
    static const QRegularExpression lead(QStringLiteral("^(?:(?:ok|okay|hey|so|now|please|meanwhile|in the meantime|while that runs|while you work|while you're working)\\s+)+"));
    static const QRegularExpression trail(QStringLiteral("(?:\\s+(?:please|now|thanks|thank you))+$"));
    t.replace(lead, QString());
    t.replace(trail, QString());
    t = t.simplified();
    if (t.isEmpty()) {
        return defer(QStringLiteral("only courtesy"));
    }
    auto done = [&corrections](Action a) {
        a.corrections = corrections;
        return a;
    };
    auto full = [&t](const char *rx) { return QRegularExpression(QStringLiteral("^(?:") + QLatin1String(rx) + QStringLiteral(")$")).match(t).hasMatch(); };

    // ---- while a task runs: stop it, or say how far it is ------------------------------------------------------------
    // [review r1] while the viewer plays, a bare "stop" means playback (never the task)
    if (v.playing && corrections.isEmpty() && full("stop|pause|stop (?:it|playing|playback|the playback)|pause (?:it|playback|the playback)|halt")) {
        return direct(QStringLiteral("direct.pause"), QStringLiteral("monitor.pause"), QJsonObject(), QStringLiteral("playback"));
    }
    if (v.busy() && corrections.isEmpty()) {
        // explicit forms always mean the task; bare ones only while nothing plays (else they are ambiguous: defer)
        if (full("stop (?:the task|working|the agent)|cancel (?:the task|the request)|stop the request|kill the task|abort the task")) {
            return direct(QStringLiteral("busy.stop"), QStringLiteral("task.cancel"), QJsonObject{{QStringLiteral("id"), v.runningId}}, QStringLiteral("the running task"));
        }
        if (full("stop|cancel|abort|halt|stop (?:it|that|this)|cancel (?:it|that|this)|never mind|never mind forget it|"
                 "forget (?:it|that)|scrap (?:it|that)|kill it")) {
            if (v.playing) {
                return defer(QStringLiteral("\"stop\" while the viewer plays: playback or the task"));
            }
            return direct(QStringLiteral("busy.stop"), QStringLiteral("task.cancel"), QJsonObject{{QStringLiteral("id"), v.runningId}}, QStringLiteral("the running task"));
        }
        if (full("status|progress|what are you doing(?: right now)?|what(?:'s| is) happening|how far along(?: are you| is (?:it|that|the task))?|"
                 "how far are you|how(?:'s| is) it going|are you (?:done|finished)(?: yet)?|are you still working|still working")) {
            Action a = direct(QStringLiteral("busy.status"), QStringLiteral("task.status"), QJsonObject{{QStringLiteral("id"), v.runningId}}, statusSentence(v));
            return a;
        }
    }
    // ---- undo / redo / save (exact forms only; never with a corrected word) --------------------------------------------
    if (corrections.isEmpty()) {
        if (full("undo|undo my last (?:change|edit|step|thing)|undo the last (?:thing|change|edit|step) i (?:did|made)|undo what i (?:just )?did")) {
            if (v.taskRecently) {
                return defer(QStringLiteral("a task ran just now: \"undo\" could mean its work"));
            }
            if (v.chatPending) {
                return defer(QStringLiteral("an earlier message is still being answered: undo must wait its turn"));
            }
            return direct(QStringLiteral("direct.undo"), QStringLiteral("project.undo_stack"), QJsonObject{{QStringLiteral("do"), QStringLiteral("undo")}}, QStringLiteral("your last step"));
        }
        if (full("redo|redo my last (?:change|edit|step)")) {
            if (v.taskRecently) {
                return defer(QStringLiteral("a task ran just now"));
            }
            if (v.chatPending) {
                return defer(QStringLiteral("an earlier message is still being answered"));
            }
            return direct(QStringLiteral("direct.redo"), QStringLiteral("project.undo_stack"), QJsonObject{{QStringLiteral("do"), QStringLiteral("redo")}}, QStringLiteral("your last undone step"));
        }
        if (full("save|save (?:it|this|the project|the document|my work|everything)")) {
            return v.hasSequence ? direct(QStringLiteral("direct.save"), QStringLiteral("project.save"), QJsonObject(), QStringLiteral("the film"))
                                 : defer(QStringLiteral("there's nothing to keep yet"));
        }
        // ---- play ---------------------------------------------------------------------------------------------------
        if (full("play(?: it| this| the sequence| the timeline| everything| the whole (?:thing|sequence))?")) {
            return playRange(v, v.playhead, sequenceEnd(v), QStringLiteral("from the playhead"));
        }
        if (full("play(?: it| the sequence| the timeline| everything| the whole (?:thing|sequence))? from the (?:start|beginning|top)")) {
            return playRange(v, 0, sequenceEnd(v), QStringLiteral("from the start"));
        }
    }
    // [review r1] a direction ("exposure up", "music down") asks for a change, not for a card; "up" only after an opener
    {
        static const QRegularExpression dir(QStringLiteral("\\b(?:up|down|higher|lower|louder|quieter|brighter|darker|warmer|cooler|more|less)\\b"));
        static const QRegularExpression openUp(QStringLiteral("\\b(?:open|show|bring|pull|call|put) up\\b"));
        QString probe = t;
        probe.remove(openUp);
        if (dir.match(probe).hasMatch()) {
            return defer(QStringLiteral("a direction means a change"));
        }
        // "cut" as a verb ("cut here", "cut clip 3", "cut at the playhead") means split: only "the / this / next ... cut" is a card
        static const QRegularExpression cutNoun(QStringLiteral("\\b(?:the|this|that|next|previous|nearest|current|each|first|last|a) cuts?\\b"));
        static const QRegularExpression cutWord(QStringLiteral("\\bcuts?\\b"));
        QString c = t;
        c.remove(cutNoun);
        c.remove(QRegularExpression(QStringLiteral("\\b(?:trim|cut) (?:card|panel|tool|controls)\\b")));
        if (cutWord.match(c).hasMatch()) {
            return defer(QStringLiteral("\"cut\" as a verb (split) or without its article"));
        }
    }
    // everything below takes a target phrase; pronouns that need the conversation send it to the chat agent
    static const QRegularExpression pronoun(QStringLiteral("\\b(?:it|that|them|those|these|other|same|again|too|one|ones)\\b"));
    {
        QString probe = t;
        probe.remove(QRegularExpression(QStringLiteral("\\b(?:clip|shot) one\\b")));
        if (pronoun.match(probe).hasMatch()) {
            return defer(QStringLiteral("a word that refers to the conversation"));
        }
    }
    Target tg;
    QString why;
    QString rest = t;
    if (!extractTarget(rest, v, &tg, &why)) {
        return defer(why);
    }
    if (QRegularExpression(QStringLiteral("\\band\\b")).match(rest).hasMatch()) {
        return defer(QStringLiteral("two requests joined"));
    }
    const QStringList restWords = rest.split(QLatin1Char(' '), Qt::SkipEmptyParts);

    // ---- play a clip, mute / unmute, select ------------------------------------------------------------------------------
    if (corrections.isEmpty() && !restWords.isEmpty()) {
        const QString verb = restWords.first();
        if (v.chatPending && (verb == QLatin1String("mute") || verb == QLatin1String("unmute") || verb == QLatin1String("select"))) {
            return defer(QStringLiteral("an earlier message is still being answered: this edit waits its turn"));
        }
        const bool only = restWords.size() == 1;
        if (verb == QLatin1String("play") && only && tg.kind == QLatin1String("clip") && tg.n.size() == 1) {
            const int n = tg.n.first();
            if (n < 1 || n > v.n()) {
                return defer(QStringLiteral("there's no shot with that number"));
            }
            return playRange(v, v.starts.at(n - 1), v.starts.at(n - 1) + v.lengths.at(n - 1) - 1, clipWords(n, v));
        }
        if ((verb == QLatin1String("mute") || verb == QLatin1String("unmute")) && only) {
            QString what;
            const QJsonArray ids = soundIds(tg, v, &what, &why);
            if (ids.isEmpty()) {
                return defer(why);
            }
            const bool mute = verb == QLatin1String("mute");
            Action a = direct(mute ? QStringLiteral("direct.mute") : QStringLiteral("direct.unmute"), QStringLiteral("audio.mute"),
                              QJsonObject{{QStringLiteral("clipIds"), ids}, {QStringLiteral("mute"), mute}}, what);
            a.target = tg.kind;
            return a;
        }
        if (verb == QLatin1String("select") && only) {
            QJsonArray ids;
            QString what;
            if ((tg.kind == QLatin1String("clip") || tg.kind == QLatin1String("clips")) && inRange(tg.n, v)) {
                QStringList names;
                for (int n : tg.n) {
                    ids.append(v.clips.at(n - 1));
                    names << QString::number(n);
                }
                what = (names.size() == 1 ? QStringLiteral("shot ") : QStringLiteral("shots ")) + names.join(QStringLiteral(" and "));
            } else if (tg.kind == QLatin1String("music") && v.music >= 0) {
                ids.append(v.music);
                what = QStringLiteral("the music");
            } else {
                return defer(QStringLiteral("it isn't clear which shot to select"));
            }
            Action a = direct(QStringLiteral("direct.select"), QStringLiteral("ui.select"), QJsonObject{{QStringLiteral("clipIds"), ids}}, what);
            a.target = tg.kind;
            return a;
        }
    }

    // ---- hands-on cards --------------------------------------------------------------------------------------------------
    bool opener = false, manual = false, verb = false, terseOk = true;
    QSet<QString> kinds;
    static const QRegularExpression firstPerson(QStringLiteral("\\b(?:let me|lemme|let's|can i|could i|i'll|i will|i want to|i wanna|i'd like to|"
                                                               "i need to|i'm going to)\\b"));
    if (firstPerson.match(rest).hasMatch()) {
        manual = true;
    }
    for (int i = 0; i < restWords.size(); ++i) {
        const QString &w = restWords.at(i);
        if (w == QLatin1String("by-hand") || w == QLatin1String("myself") || w == QLatin1String("manually")) {
            manual = true;
            continue;
        }
        bool noun = false;
        for (const auto &k : kindNouns()) {
            if (k.second.contains(w)) {
                kinds.insert(k.first);
                noun = true;
            }
        }
        if (w == QLatin1String("grade") && i == 0 && restWords.size() > 1) {
            noun = false; // "grade the last clip": a verb
            kinds.remove(QStringLiteral("color"));
            kinds.insert(QStringLiteral("color"));
            verb = true;
            continue;
        }
        if (w == QLatin1String("trim") && i == 0 && restWords.size() > 1 && !cardWords().contains(restWords.value(1))) {
            verb = true; // "trim the end of clip 2" (a request to trim) unless "trim tool"
            kinds.insert(QStringLiteral("trim"));
            continue;
        }
        if (noun) {
            continue;
        }
        if (w == QLatin1String("level") && !t.startsWith(QLatin1String("level "))) {
            kinds.insert(QStringLiteral("audio")); // "music level" (a noun after the first word; "level the audio" is a request)
            continue;
        }
        if (openers().contains(w)) {
            opener = true;
            continue;
        }
        if (verbs().contains(w)) {
            verb = true;
            continue;
        }
        if (cardWords().contains(w) || stopWords().contains(w) || w == QLatin1String("do") || w == QLatin1String("by")) {
            continue;
        }
        if (w == QLatin1String("white") || w == QLatin1String("balance") || w == QLatin1String("options") || w == QLatin1String("wheels")) {
            continue;
        }
        return defer(QStringLiteral("\"%1\" is not part of a card request").arg(w));
    }
    Q_UNUSED(terseOk)
    if (tg.cutLike()) {
        if (kinds.isEmpty() && !opener && !manual) {
            return defer(QStringLiteral("a cut without a card word (\"next cut\" may mean: go there)"));
        }
        if (!kinds.isEmpty() && !kinds.contains(QStringLiteral("trim"))) {
            return defer(QStringLiteral("a cut with another card"));
        }
        kinds.insert(QStringLiteral("trim"));
    }
    if (kinds.isEmpty() && tg.kind == QLatin1String("music") && manual && verb) {
        kinds.insert(QStringLiteral("audio")); // "let me ride the music myself"
    }
    if (kinds.isEmpty()) {
        return defer(QStringLiteral("not a command it knows"));
    }
    if (kinds.size() > 1) {
        return defer(QStringLiteral("two kinds of card"));
    }
    if (verb && !manual && !opener) {
        return defer(QStringLiteral("a change the artist may want done for them"));
    }
    const QString kind = *kinds.constBegin();
    Action a = cardFor(kind, tg, v);
    if (!a.local) {
        return defer(a.reason.isEmpty() ? QStringLiteral("no target") : a.reason);
    }
    return done(a);
}

QJsonObject resolveOn(const Action &a, const View &v)
{
    QJsonObject r;
    if (!a.local) {
        return r;
    }
    const QString t = a.args.value(QLatin1String("target")).toString();
    const QString panelName = a.args.value(QLatin1String("panel")).toString();
    auto clipN = [&](int n) { return v.clips.value(n - 1, -1); };
    static const QRegularExpression numbered(QStringLiteral("^(cut|clip|clip_in|clip_out):(\\d+)$"));
    QJsonArray ids;
    for (const QString &part : t.split(QLatin1Char(','), Qt::SkipEmptyParts)) {
        const QRegularExpressionMatch m = numbered.match(part);
        int n = 0;
        QString edge = QStringLiteral("out");
        if (m.hasMatch()) {
            n = m.captured(2).toInt();
            edge = m.captured(1) == QLatin1String("clip_in") ? QStringLiteral("in") : QStringLiteral("out");
        } else if (part == QLatin1String("selection")) {
            if (panelName == QLatin1String("audio")) {
                for (int s : v.selected) {
                    ids.append(v.partners.value(s - 1, -1) > -1 ? v.partners.value(s - 1) : clipN(s));
                }
                continue;
            }
            n = v.selected.value(0);
        } else if (part == QLatin1String("playhead")) {
            n = v.under();
        } else if (part == QLatin1String("music")) {
            r.insert(QStringLiteral("clipId"), v.music);
            ids.append(v.music);
            continue;
        }
        if (n > 0) {
            if (panelName == QLatin1String("audio")) {
                ids.append(v.partners.value(n - 1, -1) > -1 ? v.partners.value(n - 1) : clipN(n));
            } else {
                r.insert(QStringLiteral("clipId"), clipN(n));
                if (panelName == QLatin1String("trim")) {
                    r.insert(QStringLiteral("edge"), edge);
                }
            }
        }
    }
    if (!ids.isEmpty()) {
        r.insert(QStringLiteral("clipIds"), ids);
    }
    for (const QString &k : {QStringLiteral("clipIds"), QStringLiteral("from"), QStringLiteral("to"), QStringLiteral("mute"), QStringLiteral("do")}) {
        if (a.args.contains(k)) {
            r.insert(k, a.args.value(k));
        }
    }
    return r;
}

// =====================================================================================================================
// the layer: running actions as the artist
// =====================================================================================================================

Layer *Layer::self()
{
    static QPointer<Layer> s;
    if (!s) {
        s = new Layer(qApp);
    }
    return s;
}

Layer::Layer(QObject *parent)
    : QObject(parent)
{
}

void Layer::init()
{
    loadEnglish();
    Layer *l = self();
    l->registerTools();
    // the card a run opened: its time from the key press is part of the trace
    QObject::connect(ChatController::self()->model(), &QAbstractItemModel::rowsInserted, l, [l](const QModelIndex &, int first, int last) {
        if (l->m_awaitingCard.isEmpty() || !l->m_runs.contains(l->m_awaitingCard)) {
            return;
        }
        for (int row = first; row <= last; ++row) {
            const QJsonObject m = ChatController::self()->model()->get(row);
            if (m.value(QLatin1String("kind")).toString() != QLatin1String("card") || m.value(QLatin1String("card")).toString() == QLatin1String("task")) {
                continue;
            }
            const QString key = l->m_awaitingCard;
            Run &r = l->m_runs[key];
            r.cardMs = r.clock.elapsed();
            r.cardId = m.value(QLatin1String("id")).toString();
            l->m_awaitingCard.clear();
            if (r.toolDone) {
                l->traceRun(key);
            }
            break;
        }
    });
}

bool Layer::handleTyped(const QString &messageId, const QString &text, const QVariantList &attachments, QString *deferReason, qint64 *elapsedUs)
{
    QElapsedTimer timer;
    timer.start();
    for (const QVariant &v : attachments) {
        if (v.toMap().value(QStringLiteral("kind")).toString() != QLatin1String("context")) {
            if (deferReason) {
                *deferReason = QStringLiteral("attachments");
            }
            return false; // files go to the chat agent with the message
        }
    }
    {
        // [longtasks] questions about long tasks and notifications are answered from their state, without a model (README 9.10)
        QString intent;
        {
            // [integration] a plain "stop" is about playback while the viewer plays and about the editor's task while it runs
            const View sv = View::fromEditor();
            LongTasks::self()->setStopAllowed(!sv.playing && !sv.busy());
        }
        QString reply = LongTasks::self()->answer(text, &intent);
        LongTasks::self()->setStopAllowed(true);
        if (reply.isEmpty()) {
            reply = Notifier::self()->answer(text, &intent);
        }
        if (!reply.isEmpty()) {
            const qint64 lus = timer.nsecsElapsed() / 1000;
            if (elapsedUs) {
                *elapsedUs = lus;
            }
            AgentRuntime *rt = AgentRuntime::self();
            if (rt) {
                rt->instantBegin(messageId, text, intent, double(lus) / 1000.);
            }
            if (ChatController *chat = ChatController::self()) {
                chat->postMessage(QStringLiteral("agent"), reply);
            }
            if (rt) {
                rt->instantMetric(messageId, QStringLiteral("first_text"));
                rt->instantMetric(messageId, QStringLiteral("landed"));
                rt->instantMetric(messageId, QStringLiteral("reply_text"), reply);
                rt->instantMetric(messageId, QStringLiteral("reply_complete"));
            }
            TraceRecorder::self()->record(QStringLiteral("instant.action"),
                                          QJsonObject{{QStringLiteral("origin"), QStringLiteral("typed")}, {QStringLiteral("typed"), text},
                                                      {QStringLiteral("intent"), intent}, {QStringLiteral("ok"), true},
                                                      {QStringLiteral("recognise_us"), double(lus)}, {QStringLiteral("message"), messageId}},
                                          QStringLiteral("user"));
            return true;
        }
    }
    const View view = View::fromEditor();
    const Action a = recognise(text, view);
    const qint64 us = timer.nsecsElapsed() / 1000;
    if (elapsedUs) {
        *elapsedUs = us;
    }
    if (!a.local && a.intent != QLatin1String("refused")) {
        if (deferReason) {
            *deferReason = a.reason;
        }
        return false;
    }
    execute(a, text.trimmed().startsWith(QLatin1Char('/')) ? QStringLiteral("slash") : QStringLiteral("typed"), text, messageId, us);
    return true;
}

void Layer::traceRun(const QString &key)
{
    if (!m_runs.contains(key)) {
        return;
    }
    Run &r = m_runs[key];
    if (r.traced) {
        return;
    }
    r.traced = true;
    QJsonObject e{{QStringLiteral("origin"), r.origin},
                  {QStringLiteral("typed"), r.typed},
                  {QStringLiteral("intent"), r.action.intent},
                  {QStringLiteral("tool"), r.action.tool},
                  {QStringLiteral("args"), r.action.args},
                  {QStringLiteral("target"), r.action.target},
                  {QStringLiteral("resolved"), r.action.what},
                  {QStringLiteral("ok"), r.ok},
                  {QStringLiteral("recognise_us"), double(r.recogniseUs)},
                  {QStringLiteral("tool_ms"), double(r.toolMs)},
                  {QStringLiteral("card_ms"), double(r.cardMs)},
                  {QStringLiteral("total_ms"), double(r.clock.elapsed())}};
    if (!r.error.isEmpty()) {
        e.insert(QStringLiteral("error"), r.error);
    }
    if (!r.messageId.isEmpty()) {
        e.insert(QStringLiteral("message"), r.messageId);
    }
    if (!r.action.corrections.isEmpty()) {
        e.insert(QStringLiteral("corrections"), QJsonArray::fromStringList(r.action.corrections));
    }
    if (!r.cardId.isEmpty()) {
        e.insert(QStringLiteral("card"), r.cardId);
    }
    TraceRecorder::self()->record(QStringLiteral("instant.action"), e, QStringLiteral("user"));
    const QString k = key;
    QTimer::singleShot(30000, this, [this, k]() { m_runs.remove(k); });
}

void Layer::execute(const Action &a, const QString &origin, const QString &typed, const QString &messageId, qint64 recogniseUs)
{
    const QString key = QStringLiteral("i%1").arg(++m_counter);
    Run r;
    r.action = a;
    r.origin = origin;
    r.typed = typed;
    r.messageId = messageId;
    r.recogniseUs = recogniseUs;
    r.clock.start();
    r.expectCard = a.intent.startsWith(QLatin1String("card."));
    m_runs.insert(key, r);
    AgentRuntime *rt = AgentRuntime::self();
    if (!messageId.isEmpty() && rt) {
        rt->instantBegin(messageId, typed, a.intent, double(recogniseUs) / 1000.);
    }
    if (!a.local) {
        // a command that cannot run (a disabled launcher's shortcut, "/trim 12" on 8 clips): one sentence, no model
        finish(key, false, a.reason, QString());
        return;
    }
    if (r.expectCard) {
        m_awaitingCard = key;
    }
    if (a.intent == QLatin1String("direct.play")) {
        m_lastPlayMs = QDateTime::currentMSecsSinceEpoch(); // a "stop" typed right after means playback, even before it starts
    }
    // run from the event loop, never inside the caller's tool handler: the registry's lanes then apply as for a card
    QTimer::singleShot(0, this, [this, key]() {
        if (!m_runs.contains(key)) {
            return;
        }
        const Run &run = m_runs.value(key);
        ToolContext ctx;
        ctx.actor = QStringLiteral("user");
        ctx.origin = QStringLiteral("instant:") + run.origin;
        QJsonObject args = run.action.args;
        QString tool = run.action.tool;
        if (run.action.intent == QLatin1String("card.library")) {
            // the whole library as a card (its clips in shooting order, as the ingest wrote them)
            const QString root = ChatController::self()->library().value(QStringLiteral("root")).toString();
            QFile f(root + QStringLiteral("/library.json"));
            QJsonArray ids;
            if (f.open(QIODevice::ReadOnly)) {
                for (const QJsonValue &c : QJsonDocument::fromJson(f.readAll()).object().value(QLatin1String("clips")).toArray()) {
                    ids.append(c.toObject().value(QLatin1String("id")));
                }
            }
            const QString name = ChatController::self()->library().value(QStringLiteral("title")).toString();
            args = QJsonObject{{QStringLiteral("op"), QStringLiteral("post")},
                               {QStringLiteral("card"), QStringLiteral("library")},
                               {QStringLiteral("payload"), QJsonObject{{QStringLiteral("title"), (name.isEmpty() || name == QLatin1String("Untitled film")) ? QStringLiteral("Your footage") : name},
                                                                       {QStringLiteral("subtitle"), ids.size() == 1 ? QStringLiteral("1 shot") : QStringLiteral("%1 shots").arg(ids.size())},
                                                                       {QStringLiteral("clips"), ids}}}};
        }
        // tests: a failure injected for the chat agent's tools (agent.reset failTools) applies here too, so the failure
        // sentence is exercised whichever layer answers
        const QString injected = AgentRoles::check(QStringLiteral("chat"), tool, args);
        if (injected.contains(QLatin1String("injected by a test"))) {
            finish(key, false, injected, QString());
            return;
        }
        ToolRegistry::self()->call(tool, args, ctx, [this, key, tool, args](bool ok, const QJsonObject &result, const QString &error) {
            if (!m_runs.contains(key)) {
                return;
            }
            Run &run = m_runs[key];
            run.toolMs = run.clock.elapsed();
            AgentRuntime *rt = AgentRuntime::self();
            if (!run.messageId.isEmpty() && rt) {
                rt->instantTool(run.messageId, tool, args, ok, QString::fromUtf8(QJsonDocument(result).toJson(QJsonDocument::Compact)).left(300));
            }
            QString reply;
            if (ok) {
                const QString in = run.action.intent;
                const QJsonObject res = result.value(QLatin1String("resolved")).toObject();
                if (in == QLatin1String("card.trim")) {
                    const int n = res.value(QLatin1String("n")).toInt();
                    const bool atIn = res.value(QLatin1String("edge")).toString() == QLatin1String("in");
                    reply = n > 0 ? QStringLiteral("Here is the cut between shot %1 and %2.").arg(atIn ? n - 1 : n).arg(atIn ? n : n + 1)
                                  : QStringLiteral("Here is %1.").arg(run.action.what);
                } else if (in == QLatin1String("card.color")) {
                    reply = QStringLiteral("Colour controls for %1.").arg(run.action.what);
                } else if (in == QLatin1String("card.audio")) {
                    reply = QStringLiteral("Levels for %1.").arg(run.action.what);
                } else if (in == QLatin1String("card.compare")) {
                    reply = QStringLiteral("Here are the %1; you choose.").arg(run.action.what);
                } else if (in == QLatin1String("card.looks")) {
                    reply = QStringLiteral("Here are the %1; you choose.").arg(run.action.what);
                } else if (in == QLatin1String("card.library")) {
                    reply = QStringLiteral("Here's your footage.");
                } else if (in == QLatin1String("card.share")) {
                    reply = QStringLiteral("Here's how %1 will be shared; press Export when it suits you.").arg(run.action.what);
                } else if (in == QLatin1String("direct.grade")) {
                    // [latency] the picture first: the colour card on that shot shows the new grade; the words follow
                    reply = QStringLiteral("%1 is %2 now. The colour controls are open if you want to take it further.")
                                .arg(QString(QString(run.action.what.at(0).toUpper()) + run.action.what.mid(1)), run.action.reason);
                    m_awaitingCard = key;
                    run.expectCard = true;
                    ToolContext cctx;
                    cctx.actor = QStringLiteral("user");
                    cctx.origin = QStringLiteral("instant:") + run.origin;
                    const QJsonObject panelArgs{{QStringLiteral("panel"), QStringLiteral("color")}, {QStringLiteral("target"), run.action.target}};
                    ToolRegistry::self()->call(QStringLiteral("ui.open_panel"), panelArgs, cctx, [this, key, reply](bool pok, const QJsonObject &, const QString &perr) {
                        finish(key, true, QString(), pok ? reply : reply.section(QLatin1Char('.'), 0, 0) + QLatin1Char('.'));
                        Q_UNUSED(perr)
                    });
                    return;
                } else if (in == QLatin1String("direct.undo")) {
                    reply = run.action.what.startsWith(QLatin1String("the change to ")) ? QStringLiteral("Put back %1.").arg(run.action.what) : QStringLiteral("Undone.");
                } else if (in == QLatin1String("direct.redo")) {
                    reply = QStringLiteral("Redone.");
                } else if (in == QLatin1String("direct.save")) {
                    reply = QStringLiteral("Kept.");
                } else if (in == QLatin1String("direct.play")) {
                    reply = QStringLiteral("Playing %1.").arg(run.action.what);
                    m_lastPlayMs = QDateTime::currentMSecsSinceEpoch();
                } else if (in == QLatin1String("direct.pause")) {
                    reply = QStringLiteral("Stopped playback.");
                    m_lastPlayMs = 0;
                } else if (in == QLatin1String("direct.mute")) {
                    reply = QStringLiteral("Muted %1.").arg(run.action.what);
                } else if (in == QLatin1String("direct.unmute")) {
                    reply = QStringLiteral("Unmuted %1.").arg(run.action.what);
                } else if (in == QLatin1String("direct.select")) {
                    reply = QStringLiteral("Selected %1.").arg(run.action.what);
                } else if (in == QLatin1String("busy.stop")) {
                    reply = QStringLiteral("Stopped; your cut is as it was.");
                } else if (in == QLatin1String("busy.status")) {
                    reply = run.action.what;
                }
            }
            finish(key, ok, error, reply);
        });
    });
}

void Layer::finish(const QString &key, bool ok, const QString &errorIn, const QString &reply)
{
    if (!m_runs.contains(key)) {
        return;
    }
    Run &r = m_runs[key];
    r.toolDone = true;
    r.ok = ok;
    r.error = errorIn;
    if (r.toolMs < 0) {
        r.toolMs = r.clock.elapsed();
    }
    ChatController *chat = ChatController::self();
    if (!chat) {
        return; // quitting: the chat is gone
    }
    AgentRuntime *rt = AgentRuntime::self();
    QString sentence = reply;
    if (!ok) {
        QString why = errorIn.simplified();
        if (why.size() > 160) {
            why = why.left(159) + QChar(0x2026);
        }
        if (!why.isEmpty() && why.at(0).isLower()) {
            why[0] = why.at(0).toUpper();
        }
        if (!why.endsWith(QLatin1Char('.'))) {
            why += QLatin1Char('.');
        }
        // a refusal that already speaks film is said as it is; anything else becomes a plain sentence (raw in the trace)
        const bool safe = AgentTools::artistSafe(why);
        sentence = r.action.intent.startsWith(QLatin1String("card.")) ? (safe ? QStringLiteral("That didn't open: %1").arg(why) : QStringLiteral("That didn't open; nothing changed. Try again."))
            : r.action.local                                         ? (safe ? QStringLiteral("That didn't happen: %1").arg(why) : QStringLiteral("That didn't happen; nothing changed. Try again."))
                                                                     : (safe ? why : QStringLiteral("That didn't happen; nothing changed. Try again."));
        if (r.expectCard && m_awaitingCard == key) {
            m_awaitingCard.clear();
        }
    }
    const bool typed = !r.messageId.isEmpty();
    if (typed) {
        // the reply to the artist's message: after the tool succeeded, or the failure in a sentence
        if (!sentence.isEmpty()) {
            const QString rid = chat->postMessage(QStringLiteral("agent"), sentence);
            if (ok && r.action.intent == QLatin1String("direct.grade")) {
                m_lastStepReply = rid;
                m_lastStepClip = r.action.args.value(QLatin1String("clipIds")).toArray().at(0).toInt(-1);
            }
        }
        if (rt) {
            rt->instantMetric(r.messageId, QStringLiteral("first_text"));
            rt->instantMetric(r.messageId, QStringLiteral("landed"));
            rt->instantMetric(r.messageId, QStringLiteral("reply_text"), sentence);
            rt->instantMetric(r.messageId, QStringLiteral("reply_complete"));
        }
    } else if (!ok || r.action.intent.startsWith(QLatin1String("direct.")) || r.action.intent.startsWith(QLatin1String("busy."))) {
        // a launcher, the menu or a slash command: a quiet status line for what has no card of its own
        if (!(ok && r.action.intent == QLatin1String("direct.play")) && !sentence.isEmpty()) {
            chat->postMessage(QStringLiteral("status"), sentence);
        }
    }
    // the chat agent's next state block says what happened here, so "do that for the next one" has its context
    if (rt) {
        const QString how = r.origin == QLatin1String("typed") ? QStringLiteral("typed \"%1\"").arg(r.typed.simplified().left(80))
            : r.origin == QLatin1String("slash")              ? QStringLiteral("ran %1").arg(r.typed.simplified().left(40))
            : r.origin == QLatin1String("menu")               ? QStringLiteral("chose %1 in the Chat menu").arg(r.action.intent)
                                                              : QStringLiteral("pressed the %1 button").arg(r.typed);
        QString line = QStringLiteral("The artist %1; the editor itself ").arg(how);
        if (ok) {
            line += r.action.intent.startsWith(QLatin1String("card.")) ? QStringLiteral("opened the %1 card on %2").arg(r.action.intent.mid(5), r.action.what)
                                                                       : QStringLiteral("did %1 (%2)").arg(r.action.intent, r.action.what);
            if (!r.action.target.isEmpty()) {
                line += QStringLiteral(" [target %1]").arg(r.action.target);
            }
            if (r.action.tool == QLatin1String("audio.mute") || r.action.tool == QLatin1String("ui.select")) {
                line += QStringLiteral(" [ids %1]").arg(QString::fromUtf8(QJsonDocument(r.action.args.value(QLatin1String("clipIds")).toArray()).toJson(QJsonDocument::Compact)));
            }
            line += QLatin1Char('.');
        } else {
            line += QStringLiteral("could not do it: %1").arg(sentence);
        }
        rt->noteLocal(line);
    }
    if (!r.expectCard || !ok || r.cardMs >= 0) {
        traceRun(key);
    } else {
        // the card arrives after the tool (the trim card waits for sequence.cut_info): trace when it is there, at most 5 s
        QTimer::singleShot(5000, this, [this, key]() { traceRun(key); });
    }
}

void Layer::registerTools()
{
    TR *reg = TR::self();
    // [review r1] "stop" while the viewer plays
    ToolSpec pause;
    pause.name = QStringLiteral("monitor.pause");
    pause.description = QStringLiteral("Stop playback in the viewers.");
    pause.schema = TR::obj();
    pause.effect = ToolSpec::View;
    pause.agent = false;
    pause.run = [](const QJsonObject &, const ToolContext &) -> QJsonObject {
        if (pCore && pCore->monitorManager()) {
            pCore->monitorManager()->slotPause();
        }
        return QJsonObject{{QStringLiteral("playing"), false}};
    };
    reg->add(pause);
    ToolSpec run;
    run.name = QStringLiteral("instant.run");
    run.description = QStringLiteral("Run a launcher or slash command as the artist (composer buttons, the Chat menu, \"/trim 3\"): command trim | colour | "
                                     "levels | looks | library | undo | redo | play | save | stop, arg (a clip number, first, last, music, start), "
                                     "origin launcher | slash | menu. Answers at once; the card or the step follows.");
    run.schema = TR::obj({{QStringLiteral("command"), TR::str()},
                          {QStringLiteral("arg"), TR::str()},
                          {QStringLiteral("text"), TR::str(QStringLiteral("a slash command as typed, e.g. \"/trim 3\" (instead of command and arg)"))},
                          {QStringLiteral("origin"), TR::str()}});
    run.effect = ToolSpec::View;
    run.agent = false;
    run.run = [this](const QJsonObject &args, const ToolContext &) -> QJsonObject {
        QElapsedTimer timer;
        timer.start();
        const View v = View::fromEditor();
        QString origin = args.value(QLatin1String("origin")).toString(QStringLiteral("launcher"));
        Action a;
        QString typed;
        const QString text = args.value(QLatin1String("text")).toString().trimmed();
        if (!text.isEmpty()) {
            a = recognise(text.startsWith(QLatin1Char('/')) ? text : QLatin1Char('/') + text, v);
            typed = text;
            if (!a.local && a.intent != QLatin1String("refused")) {
                a.intent = QStringLiteral("refused");
            }
        } else {
            const QString cmd = args.value(QLatin1String("command")).toString();
            a = command(cmd, args.value(QLatin1String("arg")).toString(), v);
            typed = origin == QLatin1String("slash") ? QStringLiteral("/%1 %2").arg(cmd, args.value(QLatin1String("arg")).toString()).trimmed() : cmd;
            if (!a.local) {
                a.intent = QStringLiteral("refused");
            }
        }
        const qint64 us = timer.nsecsElapsed() / 1000;
        execute(a, origin, typed, QString(), us);
        QJsonObject r = a.toJson();
        r.insert(QStringLiteral("recogniseUs"), double(us));
        return r;
    };
    reg->add(run);

    ToolSpec cmds;
    cmds.name = QStringLiteral("instant.commands");
    cmds.description = QStringLiteral("The launcher and slash commands with their state: enabled, or why not (for the composer).");
    cmds.schema = TR::obj();
    cmds.effect = ToolSpec::Read;
    cmds.agent = false;
    cmds.run = [](const QJsonObject &, const ToolContext &) -> QJsonObject {
        return QJsonObject{{QStringLiteral("commands"), commands(View::fromEditor())}};
    };
    reg->add(cmds);

    ToolSpec rec;
    rec.name = QStringLiteral("instant.recognise");
    rec.description = QStringLiteral("Tests: what the local recogniser would do with a typed message (nothing is run). view: a synthetic editor state "
                                     "{clips:[{id,start,frames,partner}], selected, playhead, music, library, running:{id,words,progress,seconds}, "
                                     "taskRecently}; default the editor's own.");
    rec.schema = TR::obj({{QStringLiteral("text"), TR::str()}, {QStringLiteral("view"), TR::obj()}}, {QStringLiteral("text")});
    rec.effect = ToolSpec::Read;
    rec.agent = false;
    rec.run = [](const QJsonObject &args, const ToolContext &) -> QJsonObject {
        const View v = args.contains(QLatin1String("view")) ? View::fromJson(args.value(QLatin1String("view")).toObject()) : View::fromEditor();
        QElapsedTimer timer;
        timer.start();
        const Action a = recognise(args.value(QLatin1String("text")).toString(), v);
        QJsonObject r = a.toJson();
        r.insert(QStringLiteral("us"), double(timer.nsecsElapsed() / 1000));
        r.insert(QStringLiteral("resolved"), resolveOn(a, v));
        return r;
    };
    reg->add(rec);
}

void addMenuActions(QMenu *menu, QObject *owner, const std::function<QAction *(const QString &, const QString &, const QKeySequence &)> &make)
{
    // [instant] the launchers in the Chat menu, ⌥⌘1..5 (free in Kdenlive's default and alternative shortcut schemes)
    struct M
    {
        const char *name, *command;
        QString text;
        int key;
    };
    const QList<M> list{{"chat_open_trim", "trim", i18n("Trim the Nearest Cut"), Qt::Key_1},
                        {"chat_open_colour", "colour", i18n("Colour of the Selected Shot"), Qt::Key_2},
                        {"chat_open_levels", "levels", i18n("Levels"), Qt::Key_3},
                        {"chat_open_looks", "looks", i18n("Looks for the Cut"), Qt::Key_4},
                        {"chat_open_library", "footage", i18n("Your Footage"), Qt::Key_5}};
    menu->addSeparator();
    for (const M &m : list) {
        QAction *a = make(QLatin1String(m.name), m.text, QKeySequence(Qt::CTRL | Qt::ALT | m.key));
        const QString cmd = QLatin1String(m.command);
        QObject::connect(a, &QAction::triggered, owner, [cmd]() {
            ToolContext ctx;
            ctx.actor = QStringLiteral("user");
            ctx.origin = QStringLiteral("qml:menu");
            TR::self()->call(QStringLiteral("instant.run"), QJsonObject{{QStringLiteral("command"), cmd}, {QStringLiteral("origin"), QStringLiteral("menu")}}, ctx, nullptr);
        });
    }
    // the tooltip says now whether each can act (the shortcut always works and says why when it cannot)
    QObject::connect(menu, &QMenu::aboutToShow, owner, [menu]() {
        const QJsonArray cmds = commands(View::fromEditor());
        for (QAction *a : menu->actions()) {
            const QString n = a->objectName();
            if (!n.startsWith(QLatin1String("chat_open_"))) {
                continue;
            }
            const QString c = n.mid(10);
            for (const QJsonValue &x : cmds) {
                const QJsonObject o = x.toObject();
                if (o.value(QLatin1String("name")).toString() == c) {
                    a->setStatusTip(o.value(QLatin1String("enabled")).toBool() ? o.value(QLatin1String("description")).toString()
                                                                                : o.value(QLatin1String("why")).toString());
                    a->setToolTip(a->statusTip());
                }
            }
        }
    });
}

} // namespace Instant
