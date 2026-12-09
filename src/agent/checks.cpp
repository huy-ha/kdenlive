/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/

// The assistant's own checks of the footage (README 18). The measuring and the proposals live in
// agentic/autoedit/checks.py (a child process, never on the GUI thread); this file schedules passes, keeps the ledger of
// findings per film, shows them in one quiet card and applies a fix as ONE step of the artist's undo (or, for the kinds
// the artist said "always" to, by itself, detached from the artist's undo and listed with its own undo: rule 3).
//
// Tools: checks.run, checks.list, checks.set (the chat agent may use these three), checks.decide (cards), checks.state,
// checks.schedule (tests), checks.set_effect, checks.remove_effect (the effects a fix adds, tagged, so they can be found
// and taken away again).

#include "checks.h"
#include "project/projectmanager.h"
#include "taskboard.h"

#include "agent/agentruntime.h"
#include "agent/chatcontroller.h"
#include "agent/toolregistry.h"
#include "agent/tools_common.h"
#include "bin/abstractprojectitem.h"
#include "bin/projectclip.h"
#include "core.h"
#include "doc/kdenlivedoc.h"
#include "doc/docundostack.hpp"
#include "effects/effectstack/model/effectitemmodel.hpp"
#include "effects/effectstack/model/effectstackmodel.hpp"
#include "monitor/monitor.h"
#include "timeline2/model/timelineitemmodel.hpp"

#include <QApplication>
#include <QCryptographicHash>
#include <QDateTime>
#include <QDir>
#include <QFile>
#include <QJsonArray>
#include <QJsonDocument>
#include <QMouseEvent>
#include <QProcess>
#include <QStandardPaths>
#include <QThread>
#include <QTimer>

using namespace AgentTools;
using TR = ToolRegistry;

namespace {
constexpr int kTickMs = 1000;
constexpr int kQuietInputMs = 3000;   // no pointer, key or wheel input for this long = idle
constexpr int kSettleMs = 4000;       // a change of the cut waits this long before a pass (the artist may go on editing)
constexpr int kMaxFindingsShown = 12;

QJsonObject readJson(const QString &path)
{
    QFile f(path);
    if (!f.open(QIODevice::ReadOnly)) {
        return {};
    }
    return QJsonDocument::fromJson(f.readAll()).object();
}

bool writeJson(const QString &path, const QJsonObject &o)
{
    QFile f(path + QStringLiteral(".tmp"));
    if (!f.open(QIODevice::WriteOnly | QIODevice::Truncate)) {
        return false;
    }
    f.write(QJsonDocument(o).toJson(QJsonDocument::Compact));
    f.close();
    QFile::remove(path);
    return QFile::rename(path + QStringLiteral(".tmp"), path);
}

QString kindNoun(const QString &kind)
{
    static const QHash<QString, QString> n{{QStringLiteral("match"), QStringLiteral("matching shots within a scene")},
                                           {QStringLiteral("shake"), QStringLiteral("a little shake")},
                                           {QStringLiteral("levels"), QStringLiteral("sound levels")},
                                           {QStringLiteral("focus"), QStringLiteral("soft focus")},
                                           {QStringLiteral("clipping"), QStringLiteral("blown highlights and crushed shadows")},
                                           {QStringLiteral("noise"), QStringLiteral("noise in low light")}};
    return n.value(kind, kind);
}

QString capFirst(QString w)
{
    if (!w.isEmpty()) {
        w[0] = w.at(0).toUpper();
    }
    return w;
}

QString countWord(int n)
{
    static const char *w[] = {"no", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten"};
    return n >= 0 && n <= 10 ? QString::fromLatin1(w[n]) : QString::number(n);
}
} // namespace

FootageChecks *FootageChecks::self()
{
    static QPointer<FootageChecks> s;
    if (!s) {
        s = new FootageChecks(qApp);
    }
    return s;
}

FootageChecks::FootageChecks(QObject *parent)
    : QObject(parent)
{
    m_clock.start();
    m_lastInput.start();
    m_sigClock.start();
    // in developer mode (tests drive the editor through the socket) passes run only when asked, or when a test turns the
    // schedule on (checks.schedule): a card appearing in the middle of another test would change what it counts
    const bool developer = !qEnvironmentVariableIsEmpty("KDENLIVE_AUTOMATION_SOCKET");
    m_autoRun = !developer || qEnvironmentVariable("KDL_CHECKS_AUTO") == QLatin1String("1");
    if (qEnvironmentVariable("KDL_CHECKS_AUTO") == QLatin1String("0")) {
        m_autoRun = false;
    }
    qApp->installEventFilter(this);
    if (pCore) {   // a film being opened (its loading message is up) is never read
        connect(pCore.get(), &Core::loadingMessageNewStage, this, [this]() {
            m_opening = true;
            m_openingSince.restart();
        });
        connect(pCore.get(), &Core::loadingMessageHide, this, [this]() { m_opening = false; });
    }
    m_timer = new QTimer(this);
    m_timer->setInterval(kTickMs);
    connect(m_timer, &QTimer::timeout, this, &FootageChecks::tick);
    m_timer->start();
}

QStringList FootageChecks::kinds()
{
    return {QStringLiteral("match"), QStringLiteral("shake"), QStringLiteral("levels"), QStringLiteral("focus"), QStringLiteral("clipping"),
            QStringLiteral("noise")};
}

bool FootageChecks::eventFilter(QObject *watched, QEvent *event)
{
    switch (event->type()) {
    case QEvent::MouseButtonPress:
    case QEvent::TabletPress:
    case QEvent::TouchBegin:
        m_pressed = true;
        m_lastInput.restart();
        break;
    case QEvent::MouseButtonRelease:
    case QEvent::TabletRelease:
    case QEvent::TouchEnd:
        m_pressed = false;
        m_lastInput.restart();
        break;
    case QEvent::MouseMove:
        if (static_cast<QMouseEvent *>(event)->buttons() != Qt::NoButton) {
            m_lastInput.restart();
        }
        break;
    case QEvent::KeyPress:
    case QEvent::Wheel:
    case QEvent::DragMove:
    case QEvent::DragEnter:
        m_lastInput.restart();
        break;
    default:
        break;
    }
    return QObject::eventFilter(watched, event);
}

bool FootageChecks::inputInProgress() const
{
    if (m_pressed || m_lastInput.elapsed() < kQuietInputMs) {
        return true;
    }
    if (pCore) {
        for (auto id : {Kdenlive::ProjectMonitor, Kdenlive::ClipMonitor}) {
            if (Monitor *m = pCore->getMonitor(id)) {
                if (m->isPlaying()) {
                    return true;
                }
            }
        }
    }
    return ToolRegistry::self()->busy() || ToolRegistry::current() != nullptr;
}

QString FootageChecks::cutSignature() const
{
    if (!pCore || !pCore->currentDoc()) {
        return QString();
    }
    QString error;
    const QUuid uuid = pCore->currentTimelineId();
    auto t = uuid.isNull() ? nullptr : loadTimeline(uuid, &error);
    if (!t) {
        return QString();
    }
    QString sig = uuid.toString();
    for (const QJsonValue &v : listClips(t, false)) {   // ids, ranges, positions (no effects)
        const QJsonObject c = v.toObject();
        sig += QStringLiteral("|%1:%2:%3:%4:%5").arg(c.value(QLatin1String("id")).toInt()).arg(c.value(QLatin1String("bin")).toString())
                   .arg(c.value(QLatin1String("in")).toInt()).arg(c.value(QLatin1String("out")).toInt()).arg(c.value(QLatin1String("position")).toInt());
    }
    return QString::fromLatin1(QCryptographicHash::hash(sig.toUtf8(), QCryptographicHash::Sha1).toHex().left(16));
}

void FootageChecks::tick()
{
    // never while a tool runs or inside a nested event loop (a document opening pumps events under a progress dialog,
    // with the film half made): the film is read only from the top-level loop
    if (!m_autoRun && m_pendingAuto.isEmpty()) {
        return;   // passes only when asked (developer mode): nothing to watch
    }
    if (m_opening && m_openingSince.elapsed() > 120000) {
        m_opening = false; // a loading message that never went away does not stop the checks for good
    }
    const bool held = m_opening || ToolRegistry::self()->busy() || ToolRegistry::current() != nullptr || ToolRegistry::self()->inDeferredStep()
        || QThread::currentThread()->loopLevel() > 1 || !ProjectManager::filmReadable();
    if (held) {
        if (m_dueAtMs >= 0 && m_clock.elapsed() >= m_dueAtMs) {
            ++m_deferredForInput;   // due, but the editor is working (a drag, a tool, a film opening)
        }
        return;
    }
    QElapsedTimer cost;
    cost.start();
    const QString film = currentDocumentKey();
    if (film != m_filmKey) {
        m_filmKey = film;
        m_lastSig.clear();
        m_pendingAuto.clear();
        loadState();
    }
    // the cut is only re-read at idle, and only when something was done to the film (its undo index moved, another cut
    // became active) or every 10 s (changes made by the arrival leave no undo step): a long cut is not walked every
    // second, and a drag is never slowed by it
    const int undoAt = pCore && pCore->undoStack() ? pCore->undoStack()->index() : -1;
    const QString active = pCore && pCore->currentDoc() ? pCore->currentTimelineId().toString() : QString();
    if (!m_pendingAuto.isEmpty() && active != m_pendingCut) {
        m_pendingAuto.clear();   // fixes measured on another version of the cut are not applied to this one
    }
    const bool changed = undoAt != m_lastUndo || active != m_lastActive || m_lastSig.isEmpty() || m_sigClock.elapsed() > 10000;
    if (!film.isEmpty() && changed && !inputInProgress()) {
        m_lastUndo = undoAt;
        m_lastActive = active;
        m_sigClock.restart();
        const QString sig = cutSignature();
        if (!sig.isEmpty() && sig != m_lastSig) {
            m_lastSig = sig;
            m_dueAtMs = m_clock.elapsed() + kSettleMs;
        }
    }
    const bool due = m_dueAtMs >= 0 && m_clock.elapsed() >= m_dueAtMs;
    if (due && m_autoRun && !m_proc && !film.isEmpty()) {
        if (inputInProgress()) {
            ++m_deferredForInput;
        } else if (AgentTools::anExportRuns()) {
            ++m_deferredForExport;   // [integration] an export is making pictures in the background: no pass competes with it
        } else {
            m_dueAtMs = -1;
            QElapsedTimer launch;
            launch.start();
            runPass(QString(), QStringList(), QStringLiteral("idle"), nullptr);
            // starting a pass (reading the cut, writing its list, starting the process) is counted on its own
            m_launchMaxNs = qMax(m_launchMaxNs, launch.nsecsElapsed());
            cost.restart();
        }
    }
    if (!m_pendingAuto.isEmpty() && !inputInProgress()) {
        applyAutoFixes();
    }
    const qint64 ns = cost.nsecsElapsed();
    m_tickNs += ns;
    m_tickMaxNs = qMax(m_tickMaxNs, ns);
    ++m_ticks;
}

QString FootageChecks::stateDir() const
{
    // next to the chat's own store when an instance has one (tests, several instances), else the application's data
    const QString store = qEnvironmentVariable("KDENLIVE_CHAT_STORE");
    const QString root = store.isEmpty() ? QStandardPaths::writableLocation(QStandardPaths::AppDataLocation) + QStringLiteral("/agentic") : store;
    const QString d = root + QStringLiteral("/checks/")
        + QString::fromLatin1(QCryptographicHash::hash(m_filmKey.toUtf8(), QCryptographicHash::Sha1).toHex().left(16));
    QDir().mkpath(d);
    return d;
}

void FootageChecks::loadState()
{
    m_state = m_filmKey.isEmpty() ? QJsonObject() : readJson(stateDir() + QStringLiteral("/ledger.json"));
}

void FootageChecks::saveState() const
{
    if (!m_filmKey.isEmpty()) {
        writeJson(stateDir() + QStringLiteral("/ledger.json"), m_state);
    }
}

bool FootageChecks::kindOn(const QString &kind) const
{
    return m_state.value(QLatin1String("settings")).toObject().value(kind).toBool(true);
}

bool FootageChecks::kindAuto(const QString &kind) const
{
    // sound levels are sound hygiene: evened by themselves unless the artist turned that off; picture changes are
    // offered until the artist says "always"
    return m_state.value(QLatin1String("auto")).toObject().value(kind).toBool(kind == QLatin1String("levels"));
}

QJsonObject FootageChecks::buildFilm(const QString &scene, QString *error) const
{
    const QUuid uuid = pCore && pCore->currentDoc() ? pCore->currentTimelineId() : QUuid();
    auto t = uuid.isNull() ? nullptr : loadTimeline(uuid, error);
    if (!t) {
        if (error->isEmpty()) {
            *error = QStringLiteral("no cut is open");
        }
        return {};
    }
    const double fpsCut = fps();
    struct Row
    {
        int pos;
        QJsonObject o;
    };
    QList<Row> rows;
    for (const QJsonValue &v : listClips(t, false)) {
        const int id = v.toObject().value(QLatin1String("id")).toInt();
        if (t->isAudioTrack(t->getClipTrackId(id))) {
            continue;
        }
        auto clip = binClip(t->getClipBinId(id));
        if (!clip || (clip->clipType() != ClipType::AV && clip->clipType() != ClipType::Video) || clip->url().isEmpty()) {
            continue;
        }
        if (!qFuzzyCompare(t->getClipSpeed(id), 1.)) {
            continue;
        }
        const int in = t->getClipIn(id);
        const int dur = t->getClipPlaytime(id);
        QJsonObject o{{QStringLiteral("key"), QString::number(id)},
                      {QStringLiteral("clipId"), id},
                      {QStringLiteral("binId"), t->getClipBinId(id)},
                      {QStringLiteral("path"), clip->url()},
                      {QStringLiteral("in_s"), in / fpsCut},
                      {QStringLiteral("out_s"), (in + dur) / fpsCut},
                      {QStringLiteral("srcFps"), clip->getOriginalFps() > 0 ? clip->getOriginalFps() : fpsCut}};
        const QString caption = clip->getProducerProperty(QStringLiteral("kdenlive:agentic.caption"));
        o.insert(QStringLiteral("caption"), caption);
        if (auto folder = clip->getEnclosingFolder(true)) {
            o.insert(QStringLiteral("section"), folder->clipId());
            o.insert(QStringLiteral("sectionName"), folder->name());
        } else {
            o.insert(QStringLiteral("section"), QStringLiteral("cut"));
            o.insert(QStringLiteral("sectionName"), QString());
        }
        if (auto stack = t->getClipEffectStackModel(id)) {
            auto e = findEffect(stack, QStringLiteral("avfilter.lut3d"), QStringLiteral("grade"));
            const QString g = e && e->isAssetEnabled() ? filterProperty(e, QStringLiteral("kdenlive:agentic.grade")) : QString();
            QJsonObject grade = QJsonDocument::fromJson(g.toUtf8()).object();
            // [integration] the steady white balance (grade.steady) is measured as shown: off when its effect is off
            if (grade.contains(QLatin1String("wb_track"))) {
                auto st = findEffect(stack, QStringLiteral("avfilter.colorlevels"), QStringLiteral("steady"));
                if (!st || !st->isAssetEnabled()) {
                    QJsonObject w = grade.value(QLatin1String("wb_track")).toObject();
                    w.insert(QStringLiteral("on"), false);
                    grade.insert(QStringLiteral("wb_track"), w);
                }
            }
            if (grade.contains(QLatin1String("exposure_hold"))) {
                auto h = findEffect(stack, QStringLiteral("avfilter.colorlevels"), QStringLiteral("hold"));
                if (!h || !h->isAssetEnabled()) {
                    QJsonObject w = grade.value(QLatin1String("exposure_hold")).toObject();
                    w.insert(QStringLiteral("on"), false);
                    grade.insert(QStringLiteral("exposure_hold"), w);
                }
            }
            if (!grade.isEmpty()) {
                o.insert(QStringLiteral("grade"), grade);
            }
        }
        const int partner = t->getClipSplitPartner(id);
        if (partner > -1 && t->isAudioTrack(t->getClipTrackId(partner))) {
            o.insert(QStringLiteral("audioClipId"), partner);
            auto stack = t->getClipEffectStackModel(partner);
            auto e = stack ? findEffect(stack, QStringLiteral("volume"), QStringLiteral("gain")) : nullptr;
            o.insert(QStringLiteral("gainDb"), e && e->isAssetEnabled() ? animatedValue(filterProperty(e, QStringLiteral("level"))).toDouble() : 0.);
        }
        rows.append({t->getClipPosition(id), o});
    }
    std::sort(rows.begin(), rows.end(), [](const Row &a, const Row &b) { return a.pos < b.pos; });
    QJsonArray shots;
    int n = 0;
    // where a shot sits in its scene, for shots without a caption: "the third shot of the picnic"
    QHash<QString, int> inSection;
    QHash<QString, int> sectionSize;
    for (const Row &r : std::as_const(rows)) {
        sectionSize[r.o.value(QLatin1String("section")).toString()] += 1;
    }
    static const char *const ordinals[] = {"first", "second", "third", "fourth", "fifth", "sixth", "seventh", "eighth", "ninth", "tenth",
                                           "eleventh", "twelfth"};
    for (Row &r : rows) {
        ++n;
        const QString secKey = r.o.value(QLatin1String("section")).toString();
        const int k = ++inSection[secKey];
        const QString secName = r.o.value(QLatin1String("sectionName")).toString();
        QString of = secName.isEmpty() || !artistSafe(secName) ? QStringLiteral("the film") : secName.toLower();
        if (!of.startsWith(QLatin1String("the ")) && !of.startsWith(QLatin1String("your ")) && !of.startsWith(QLatin1String("my "))
            && !of.startsWith(QLatin1String("our ")) && of != QLatin1String("the film")) {
            of.prepend(QLatin1String("the "));   // "the picnic", but "your footage", not "the your footage"
        }
        QString where;
        if (k == sectionSize.value(secKey) && k > 1) {
            where = QStringLiteral("the last shot of %1").arg(of);
        } else if (k <= 12) {
            where = QStringLiteral("the %1 shot of %2").arg(QLatin1String(ordinals[k - 1]), of);
        } else {
            where = QStringLiteral("shot %1 of %2").arg(k).arg(of);
        }
        // the shot by what it shows (its caption), else by its number in the cut: never a camera file name
        const QString caption = r.o.value(QLatin1String("caption")).toString();
        // (a caption the arrival made from the shoot and a number, "Your footage · shot 4 · 0:04", says nothing the
        // number in the cut does not)
        const bool describes = !caption.isEmpty() && artistSafe(caption) && !caption.contains(QStringLiteral(" \u00b7 "));
        r.o.insert(QStringLiteral("label"), describes ? caption : where);
        r.o.insert(QStringLiteral("captioned"), describes);
        r.o.remove(QStringLiteral("caption"));
        r.o.insert(QStringLiteral("order"), n);
        if (!scene.isEmpty() && !r.o.value(QLatin1String("sectionName")).toString().contains(scene, Qt::CaseInsensitive)) {
            continue;
        }
        shots.append(r.o);
    }
    return QJsonObject{{QStringLiteral("fps"), fpsCut}, {QStringLiteral("shots"), shots}, {QStringLiteral("sequence"), uuid.toString()}};
}

void FootageChecks::runPass(const QString &scene, const QStringList &kindsAsked, const QString &reason,
                            std::function<void(bool, const QJsonObject &, const QString &)> done)
{
    if (m_proc) {
        if (done) {
            done(false, {}, QStringLiteral("a check is already running; ask again in a moment"));
        }
        return;
    }
    if (m_filmKey != currentDocumentKey()) {
        m_filmKey = currentDocumentKey();
        loadState();
    }
    QString error;
    QJsonObject film = buildFilm(scene, &error);
    if (film.isEmpty()) {
        if (done) {
            done(false, {}, error);
        }
        return;
    }
    QStringList kinds;
    for (const QString &k : (kindsAsked.isEmpty() ? FootageChecks::kinds() : kindsAsked)) {
        if (kindOn(k) || !kindsAsked.isEmpty()) {
            kinds << k;
        }
    }
    const QString dir = stateDir();
    const QString filmPath = dir + QStringLiteral("/film.json");
    const QString outPath = dir + QStringLiteral("/found.json");
    QFile::remove(outPath);
    writeJson(filmPath, film);
    const QString cache = QStandardPaths::writableLocation(QStandardPaths::CacheLocation) + QStringLiteral("/agentic/checks");
    QDir().mkpath(cache);
    auto *p = new QProcess(this);
    m_proc = p;
    QProcessEnvironment env = QProcessEnvironment::systemEnvironment();
    const QString ffmpeg = AgenticPaths::bundledTool(QStringLiteral("ffmpeg"));
    if (!ffmpeg.isEmpty()) {
        env.insert(QStringLiteral("KDL_FFMPEG"), ffmpeg);
    }
    p->setProcessEnvironment(env);
    p->setProgram(AgenticPaths::python());
    p->setArguments({AgenticPaths::autoeditDir() + QStringLiteral("/checks.py"), QStringLiteral("run"), QStringLiteral("--film"), filmPath, QStringLiteral("--cache"),
                     cache, QStringLiteral("--out"), outPath, QStringLiteral("--kinds"), kinds.join(QLatin1Char(','))});
    if (m_holdMs > 0) {
        p->setArguments(p->arguments() << QStringLiteral("--hold") << QString::number(m_holdMs / 1000.0));
    }
    QElapsedTimer *wall = new QElapsedTimer;
    wall->start();
    m_lastReason = reason;
    const int shotCount = film.value(QLatin1String("shots")).toArray().size();
    // the film and the cut this pass was started for: a pass that ends after another film opened or another cut
    // became active is dropped, so its findings and automatic fixes never land on the wrong film
    const QString passFilm = m_filmKey;
    const QString passCut = pCore && pCore->currentDoc() ? pCore->currentTimelineId().toString() : QString();
    connect(p, &QProcess::finished, this, [this, p, outPath, scene, kinds, done, wall, shotCount, reason, passFilm, passCut](int code, QProcess::ExitStatus st) {
        m_lastPassMs = wall->elapsed();
        delete wall;
        p->deleteLater();
        const QByteArray err = p->readAllStandardError();
        const QJsonObject res = readJson(outPath);
        if (st != QProcess::NormalExit || code != 0 || res.isEmpty()) {
            qWarning() << "checks pass failed" << code << err.right(600);
            if (done) {
                done(false, {}, QStringLiteral("the check did not finish; nothing changed"));
            }
            return;
        }
        const QString cutNow = pCore && pCore->currentDoc() ? pCore->currentTimelineId().toString() : QString();
        if (passFilm != currentDocumentKey() || passFilm != m_filmKey || passCut != cutNow) {
            ++m_stalePasses;
            m_dueAtMs = m_clock.elapsed() + kSettleMs;   // look again at the film that is open now
            if (done) {
                done(false, {}, QStringLiteral("another film or version was opened while checking; ask again"));
            }
            return;
        }
        ++m_passes;
        m_pendingCut = passCut;
        m_lastStats = res.value(QLatin1String("stats")).toObject();
        QJsonObject summary;
        merge(res.value(QLatin1String("findings")).toArray(), scene, kinds, &summary);
        summary.insert(QStringLiteral("shots"), shotCount);
        summary.insert(QStringLiteral("ms"), m_lastPassMs);
        summary.insert(QStringLiteral("reason"), reason);
        if (done) {
            done(true, summary, QString());
        }
        if (!m_pendingAuto.isEmpty() && !inputInProgress()) {
            applyAutoFixes();
        }
    });
    p->start();
}

QJsonObject FootageChecks::findingBrief(const QJsonObject &f) const
{
    const QJsonObject fix = f.value(QLatin1String("fix")).toObject();
    QJsonObject b{{QStringLiteral("id"), f.value(QLatin1String("id"))},
                  {QStringLiteral("kind"), f.value(QLatin1String("kind"))},
                  {QStringLiteral("sentence"), f.value(QLatin1String("sentence"))},
                  {QStringLiteral("where"), f.value(QLatin1String("where"))},
                  {QStringLiteral("status"), f.value(QLatin1String("status"))},
                  {QStringLiteral("confidence"), f.value(QLatin1String("confidence"))},
                  {QStringLiteral("evidence"), f.value(QLatin1String("evidence"))},
                  {QStringLiteral("numbers"), f.value(QLatin1String("numbers"))},
                  {QStringLiteral("shots"), f.value(QLatin1String("shots"))},
                  {QStringLiteral("fixLabel"), fix.value(QLatin1String("label"))},
                  {QStringLiteral("done"), f.value(QLatin1String("done"))},
                  {QStringLiteral("canFix"), !fix.value(QLatin1String("steps")).toArray().isEmpty()},
                  {QStringLiteral("canUndo"), !fix.value(QLatin1String("undo")).toArray().isEmpty()}};
    return b;
}

void FootageChecks::merge(const QJsonArray &found, const QString &scene, const QStringList &kinds, QJsonObject *summary)
{
    QJsonObject findings = m_state.value(QLatin1String("findings")).toObject();
    const QJsonObject declined = m_state.value(QLatin1String("declined")).toObject();
    QSet<QString> seen;
    QStringList fresh;
    int repeated = 0;
    int stillDeclined = 0;
    const QString now = QDateTime::currentDateTimeUtc().toString(Qt::ISODate);
    for (const QJsonValue &v : found) {
        QJsonObject f = v.toObject();
        const QString id = f.value(QLatin1String("id")).toString();
        const QString fp = f.value(QLatin1String("fingerprint")).toString();
        const QString kind = f.value(QLatin1String("kind")).toString();
        if (id.isEmpty() || !kindOn(kind)) {
            continue;
        }
        seen.insert(id);
        if (declined.contains(fp)) {   // "Not now": back only when the shots or the cut changed (a new fingerprint)
            ++stillDeclined;
            continue;
        }
        const QJsonObject old = findings.value(id).toObject();
        if (!old.isEmpty() && old.value(QLatin1String("fingerprint")).toString() == fp) {
            f.insert(QStringLiteral("status"), old.value(QLatin1String("status")));
            f.insert(QStringLiteral("found"), old.value(QLatin1String("found")));
            if (old.contains(QLatin1String("applied"))) {
                f.insert(QStringLiteral("applied"), old.value(QLatin1String("applied")));
            }
            ++repeated;
        } else {
            const bool hasFix = !f.value(QLatin1String("fix")).toObject().value(QLatin1String("steps")).toArray().isEmpty();
            bool autoOk = kindAuto(kind) && hasFix;
            if (autoOk && kind == QLatin1String("levels")) {
                // sound hygiene never overrides a level somebody chose: only shots whose gain nobody set are evened
                autoOk = qAbs(f.value(QLatin1String("numbers")).toObject().value(QLatin1String("gainBefore")).toDouble(1.)) < 0.05;
            }
            f.insert(QStringLiteral("status"), autoOk ? QStringLiteral("auto-pending") : QStringLiteral("ready"));
            f.insert(QStringLiteral("found"), now);
            if (autoOk) {
                m_pendingAuto.append(id);
            }
            fresh << id;
        }
        findings.insert(id, f);
    }
    // what was reported before in the part of the film this pass looked at, and is no longer found, was resolved (by
    // the artist's own edit, or the shot left the cut): it goes away quietly
    int resolved = 0;
    for (const QString &id : findings.keys()) {
        const QJsonObject f = findings.value(id).toObject();
        if (seen.contains(id) || !kinds.contains(f.value(QLatin1String("kind")).toString())) {
            continue;
        }
        if (!scene.isEmpty() && !f.value(QLatin1String("where")).toString().contains(scene, Qt::CaseInsensitive)) {
            continue;
        }
        const QString st = f.value(QLatin1String("status")).toString();
        // a declined one stays declined by its fingerprint; its row goes (a changed shot comes back as a new finding)
        if (st == QLatin1String("ready") || st == QLatin1String("auto-pending") || st == QLatin1String("declined")) {
            findings.remove(id);
            m_pendingAuto.removeAll(id);
            ++resolved;
        }
    }
    m_state.insert(QStringLiteral("findings"), findings);
    m_state.insert(QStringLiteral("lastPass"), now);
    saveState();
    summary->insert(QStringLiteral("new"), fresh.size());
    summary->insert(QStringLiteral("repeated"), repeated);
    summary->insert(QStringLiteral("declined"), stillDeclined);
    summary->insert(QStringLiteral("resolved"), resolved);
    int ready = 0;
    for (const QJsonValue &v : findings) {
        ready += v.toObject().value(QLatin1String("status")).toString() == QLatin1String("ready") ? 1 : 0;
    }
    summary->insert(QStringLiteral("ready"), ready);
    QJsonArray briefs;
    for (const QJsonValue &v : findings) {
        briefs.append(findingBrief(v.toObject()));
    }
    summary->insert(QStringLiteral("findings"), briefs);
    publish(fresh);
}

QJsonObject FootageChecks::cardPayload() const
{
    QJsonArray rows;
    QJsonArray took;
    const QJsonObject findings = m_state.value(QLatin1String("findings")).toObject();
    QList<QJsonObject> list;
    for (const QJsonValue &v : findings) {
        list << v.toObject();
    }
    std::sort(list.begin(), list.end(), [](const QJsonObject &a, const QJsonObject &b) {
        return a.value(QLatin1String("found")).toString() > b.value(QLatin1String("found")).toString();
    });
    for (const QJsonObject &f : std::as_const(list)) {
        const QString st = f.value(QLatin1String("status")).toString();
        if (st == QLatin1String("auto") || st == QLatin1String("auto-pending") || st == QLatin1String("auto-undone")) {
            took.append(findingBrief(f));
        } else if (rows.size() < kMaxFindingsShown) {
            rows.append(findingBrief(f));
        }
    }
    return QJsonObject{{QStringLiteral("findings"), rows}, {QStringLiteral("tookCareOf"), took}};
}

void FootageChecks::publish(const QStringList &newIds)
{
    ChatController *chat = ChatController::self();
    if (!chat) {
        return;
    }
    const QString oldCard = m_state.value(QLatin1String("cardId")).toString();
    if (newIds.isEmpty()) {
        refreshCard();
        return;
    }
    const QJsonObject findings = m_state.value(QLatin1String("findings")).toObject();
    QSet<QString> places;
    int offered = 0;
    int handled = 0;
    for (const QString &id : newIds) {
        const QJsonObject f = findings.value(id).toObject();
        places.insert(f.value(QLatin1String("where")).toString());
        (f.value(QLatin1String("status")).toString() == QLatin1String("auto-pending") ? handled : offered)++;
    }
    QString place = QStringLiteral("in the cut");
    if (places.size() == 1 && !places.values().first().isEmpty()) {
        const QString name = places.values().first();
        place = name == QLatin1String("Your footage") ? QStringLiteral("in your footage") : QStringLiteral("in %1").arg(name);
    }
    QString line;
    if (offered > 0) {
        line = offered == 1 ? QStringLiteral("I noticed one thing %1; it's here when you want it.").arg(place)
                            : QStringLiteral("I noticed %1 things %2; they're here when you want them.").arg(countWord(offered), place);
    }
    if (handled > 0) {
        const QString h = handled == 1 ? QStringLiteral("evened the sound of one shot") : QStringLiteral("evened the sound of %1 shots").arg(countWord(handled));
        line = line.isEmpty() ? QStringLiteral("I %1 %2; undo it below if you'd rather not.").arg(h, place) : line + QStringLiteral(" I also %1.").arg(h);
    }
    QJsonObject payload = cardPayload();
    payload.insert(QStringLiteral("line"), line);
    if (!oldCard.isEmpty()) {
        chat->updateCard(oldCard, QVariantMap(), QStringLiteral("superseded"));
    }
    const QString id = chat->postCard(QStringLiteral("checks"), payload.toVariantMap(), QVariantMap());
    m_state.insert(QStringLiteral("cardId"), id);
    // [integration] the batch is a task under "Ready for review" on the board, its card in the task's thread
    if (TaskBoard *b = TaskBoard::self()) {
        const QString tid = QStringLiteral("chk-") + id;
        b->post(QJsonObject{{QStringLiteral("id"), tid},
                            {QStringLiteral("title"), offered + handled == 1 ? QStringLiteral("One thing noticed %1").arg(place)
                                                                              : QStringLiteral("%1 things noticed %2").arg(capFirst(countWord(offered + handled)), place)},
                            {QStringLiteral("status"), QStringLiteral("ready")},
                            {QStringLiteral("detail"), line},
                            {QStringLiteral("cardId"), id}});
        b->say(tid, QStringLiteral("card"), QString(), id);
        if (!oldCard.isEmpty()) {
            b->post(QJsonObject{{QStringLiteral("id"), QString(QStringLiteral("chk-") + oldCard)}, {QStringLiteral("status"), QStringLiteral("done")},
                                {QStringLiteral("detail"), QStringLiteral("In the newer list")}}); // the older batch is folded into this one
        }
        m_state.insert(QStringLiteral("taskId"), tid);
    }
    QJsonArray lines = m_state.value(QLatin1String("lines")).toArray();
    lines.append(line);
    while (lines.size() > 20) {
        lines.removeFirst();
    }
    m_state.insert(QStringLiteral("lines"), lines);
    saveState();
}

void FootageChecks::refreshCard()
{
    ChatController *chat = ChatController::self();
    const QString id = m_state.value(QLatin1String("cardId")).toString();
    if (!chat || id.isEmpty()) {
        return;
    }
    const QJsonObject p = cardPayload();
    chat->updateCard(id, QVariantMap{{QStringLiteral("findings"), p.value(QLatin1String("findings")).toArray().toVariantList()},
                                     {QStringLiteral("tookCareOf"), p.value(QLatin1String("tookCareOf")).toArray().toVariantList()}});
}

void FootageChecks::applyAutoFixes()
{
    while (!m_pendingAuto.isEmpty()) {
        if (inputInProgress()) {
            return;
        }
        const QString id = m_pendingAuto.takeFirst();
        QJsonObject findings = m_state.value(QLatin1String("findings")).toObject();
        QJsonObject f = findings.value(id).toObject();
        if (f.value(QLatin1String("status")).toString() != QLatin1String("auto-pending")) {
            continue;
        }
        const QJsonObject fix = f.value(QLatin1String("fix")).toObject();
        ToolContext ctx;
        ctx.actor = QStringLiteral("system");   // rule 3: detached from the artist's undo; undone from its own line
        ctx.origin = QStringLiteral("checks");
        ToolRegistry::self()->call(QStringLiteral("setup.steps"),
                                   QJsonObject{{QStringLiteral("label"), fix.value(QLatin1String("label"))}, {QStringLiteral("steps"), fix.value(QLatin1String("steps"))}},
                                   ctx, [this, id](bool ok, const QJsonObject &r, const QString &) {
                                       QJsonObject findings = m_state.value(QLatin1String("findings")).toObject();
                                       QJsonObject f = findings.value(id).toObject();
                                       const bool done = ok && r.value(QLatin1String("failed")).toInt() == 0;
                                       f.insert(QStringLiteral("status"), done ? QStringLiteral("auto") : QStringLiteral("ready"));
                                       f.insert(QStringLiteral("applied"), QDateTime::currentDateTimeUtc().toString(Qt::ISODate));
                                       findings.insert(id, f);
                                       m_state.insert(QStringLiteral("findings"), findings);
                                       saveState();
                                       refreshCard();
                                   });
        return;   // one at a time: the next waits for the next idle tick
    }
}

void FootageChecks::registerTools()
{
    auto addA = [](const QString &name, ToolSpec::Effect effect, bool agent, const QString &d, const QJsonObject &schema, AsyncFn run) {
        ToolSpec t;
        t.name = name;
        t.description = d;
        t.schema = schema;
        t.effect = effect;
        t.agent = agent;
        t.runAsync = std::move(run);
        ToolRegistry::self()->add(t);
    };
    auto addS = [](const QString &name, ToolSpec::Effect effect, bool agent, const QString &d, const QJsonObject &schema, RunFn run) {
        ToolSpec t;
        t.name = name;
        t.description = d;
        t.schema = schema;
        t.effect = effect;
        t.agent = agent;
        t.run = std::move(run);
        ToolRegistry::self()->add(t);
    };
    const QJsonObject kindEnum{{QStringLiteral("type"), QStringLiteral("string")},
                               {QStringLiteral("enum"), QJsonArray{QStringLiteral("match"), QStringLiteral("shake"), QStringLiteral("levels"), QStringLiteral("focus"),
                                                                   QStringLiteral("clipping"), QStringLiteral("noise"), QStringLiteral("all")}}};

    addA(QStringLiteral("checks.run"), ToolSpec::Read, true,
         QStringLiteral("Check the footage of the open cut now (the assistant also does this by itself when the editor is idle): white balance and "
                        "exposure that sit apart within a scene (match), light hand-held shake (shake), sound levels apart from the rest, distorted "
                        "or near-silent sound, jumps at cuts (levels), soft focus (focus), blown highlights or crushed shadows the base look could "
                        "recover (clipping), a grainy low-light take (noise: offer \"clean up the noise: a little / medium / strong\" with export.plan noise; never applied by itself). scene: part of a scene's name to check only that scene; kinds: which checks. Changes nothing; findings "
                        "appear quietly in one card with their fix for the artist. Returns counts and the findings (sentence, where, status)."),
         TR::obj({{QStringLiteral("scene"), TR::str(QStringLiteral("part of the scene's name; empty = the whole cut"))},
                  {QStringLiteral("kinds"), TR::array(kindEnum)}}),
         [this](const QJsonObject &args, const ToolContext &, ToolReply reply) {
             QStringList kinds;
             for (const QJsonValue &v : args.value(QLatin1String("kinds")).toArray()) {
                 if (v.toString() != QLatin1String("all")) {
                     kinds << v.toString();
                 }
             }
             runPass(args.value(QLatin1String("scene")).toString(), kinds, QStringLiteral("asked"), [reply](bool ok, const QJsonObject &r, const QString &e) {
                 if (ok) {
                     reply.ok(r);
                 } else {
                     reply.fail(e);
                 }
             });
         });

    addS(QStringLiteral("checks.list"), ToolSpec::Read, true,
         QStringLiteral("What the assistant noticed in the footage (from its checks): each finding's sentence, where (the scene), kind and status "
                        "(ready: waiting for the artist; done: fixed by the artist; auto: taken care of by itself; declined: not now; undone). "
                        "Also which checks are on and which fix themselves. Use it to answer 'what did you notice?' or 'anything wrong with the footage?'."),
         TR::obj({{QStringLiteral("status"), TR::str(QStringLiteral("only findings with this status"))}}),
         [this](const QJsonObject &args, const ToolContext &) -> QJsonObject {
             if (m_filmKey != currentDocumentKey()) {
                 m_filmKey = currentDocumentKey();
                 loadState();
             }
             const QString want = args.value(QLatin1String("status")).toString();
             QJsonArray out;
             for (const QJsonValue &v : m_state.value(QLatin1String("findings")).toObject()) {
                 const QJsonObject f = v.toObject();
                 if (want.isEmpty() || f.value(QLatin1String("status")).toString() == want) {
                     QJsonObject b = findingBrief(f);
                     b.remove(QStringLiteral("evidence"));
                     out.append(b);
                 }
             }
             QJsonObject settings;
             for (const QString &k : kinds()) {
                 settings.insert(k, QJsonObject{{QStringLiteral("on"), kindOn(k)}, {QStringLiteral("always"), kindAuto(k)}, {QStringLiteral("what"), kindNoun(k)}});
             }
             return QJsonObject{{QStringLiteral("findings"), out}, {QStringLiteral("checks"), settings},
                                {QStringLiteral("lastPass"), m_state.value(QLatin1String("lastPass"))}};
         });

    addS(QStringLiteral("checks.set"), ToolSpec::View, true,
         QStringLiteral("Turn a kind of check on or off ('stop checking for shake': kind shake, on false), or say whether its fix is applied by "
                        "itself (always true / false; sound levels are evened by themselves unless turned off; picture fixes are only offered "
                        "until the artist says always). kind all = every check."),
         TR::obj({{QStringLiteral("kind"), kindEnum}, {QStringLiteral("on"), TR::boolean()}, {QStringLiteral("always"), TR::boolean()}}, {QStringLiteral("kind")}),
         [this](const QJsonObject &args, const ToolContext &ctx) -> QJsonObject {
             if (m_filmKey != currentDocumentKey()) {
                 m_filmKey = currentDocumentKey();
                 loadState();
             }
             const QString kind = args.value(QLatin1String("kind")).toString();
             const QStringList ks = kind == QLatin1String("all") ? kinds() : QStringList{kind};
             // picture fixes become automatic only by the artist's own word (a card, or the artist through the chat)
             if (args.contains(QLatin1String("always")) && args.value(QLatin1String("always")).toBool() && ctx.actor == QLatin1String("agent")) {
                 for (const QString &k : ks) {
                     if (k != QLatin1String("levels")) {
                         return TR::error(QStringLiteral("only the artist can make a picture fix automatic: offer it with its card"));
                     }
                 }
             }
             QJsonObject settings = m_state.value(QLatin1String("settings")).toObject();
             QJsonObject autos = m_state.value(QLatin1String("auto")).toObject();
             for (const QString &k : ks) {
                 if (args.contains(QLatin1String("on"))) {
                     settings.insert(k, args.value(QLatin1String("on")).toBool());
                 }
                 if (args.contains(QLatin1String("always"))) {
                     autos.insert(k, args.value(QLatin1String("always")).toBool());
                 }
             }
             m_state.insert(QStringLiteral("settings"), settings);
             m_state.insert(QStringLiteral("auto"), autos);
             saveState();
             QJsonObject out;
             for (const QString &k : kinds()) {
                 out.insert(k, QJsonObject{{QStringLiteral("on"), kindOn(k)}, {QStringLiteral("always"), kindAuto(k)}});
             }
             return QJsonObject{{QStringLiteral("checks"), out}};
         });

    addA(QStringLiteral("checks.decide"), ToolSpec::Edit, false,
         QStringLiteral("The artist's answer to a finding: do = fix (apply exactly the fix that was shown, one undo step), not_now (it does not "
                        "come back until its shots change), always (fix it and fix this kind by itself from now on), undo (take back a fix, "
                        "also one that was applied by itself)."),
         TR::obj({{QStringLiteral("id"), TR::str()},
                  {QStringLiteral("do"), QJsonObject{{QStringLiteral("type"), QStringLiteral("string")},
                                                     {QStringLiteral("enum"), QJsonArray{QStringLiteral("fix"), QStringLiteral("not_now"), QStringLiteral("always"), QStringLiteral("undo")}}}}},
                 {QStringLiteral("id"), QStringLiteral("do")}),
         [this](const QJsonObject &args, const ToolContext &ctx, ToolReply reply) {
             if (m_filmKey != currentDocumentKey()) {
                 m_filmKey = currentDocumentKey();
                 loadState();
             }
             const QString id = args.value(QLatin1String("id")).toString();
             const QString what = args.value(QLatin1String("do")).toString();
             QJsonObject findings = m_state.value(QLatin1String("findings")).toObject();
             QJsonObject f = findings.value(id).toObject();
             if (f.isEmpty()) {
                 reply.fail(QStringLiteral("that finding is no longer open"));
                 return;
             }
             const QJsonObject fix = f.value(QLatin1String("fix")).toObject();
             const QString status = f.value(QLatin1String("status")).toString();
             auto setStatus = [this, id](const QString &st, bool decline) {
                 QJsonObject findings = m_state.value(QLatin1String("findings")).toObject();
                 QJsonObject f = findings.value(id).toObject();
                 f.insert(QStringLiteral("status"), st);
                 findings.insert(id, f);
                 m_state.insert(QStringLiteral("findings"), findings);
                 if (decline) {
                     QJsonObject d = m_state.value(QLatin1String("declined")).toObject();
                     d.insert(f.value(QLatin1String("fingerprint")).toString(), QDateTime::currentDateTimeUtc().toString(Qt::ISODate));
                     m_state.insert(QStringLiteral("declined"), d);
                 }
                 m_pendingAuto.removeAll(id);
                 saveState();
                 refreshCard();
             };
             if (what == QLatin1String("not_now")) {
                 setStatus(QStringLiteral("declined"), true);
                 reply.ok(QJsonObject{{QStringLiteral("status"), QStringLiteral("declined")}});
                 return;
             }
             const bool undo = what == QLatin1String("undo");
             if (undo && status != QLatin1String("done") && status != QLatin1String("auto")) {
                 reply.fail(QStringLiteral("there is nothing to take back for that finding"));
                 return;
             }
             if (!undo && status != QLatin1String("ready") && status != QLatin1String("auto-pending")) {
                 reply.fail(QStringLiteral("that finding was already answered"));
                 return;
             }
             if (what == QLatin1String("always")) {
                 QJsonObject autos = m_state.value(QLatin1String("auto")).toObject();
                 autos.insert(f.value(QLatin1String("kind")).toString(), true);
                 m_state.insert(QStringLiteral("auto"), autos);
                 saveState();
             }
             const QJsonArray steps = fix.value(undo ? QLatin1String("undo") : QLatin1String("steps")).toArray();
             if (steps.isEmpty()) {
                 if (what == QLatin1String("always")) {
                     reply.ok(QJsonObject{{QStringLiteral("status"), status}, {QStringLiteral("always"), true}});
                 } else {
                     reply.fail(QStringLiteral("this one has no fix to apply; it is only a note"));
                 }
                 return;
             }
             ToolContext c = ctx;
             if (c.actor != QLatin1String("system")) {
                 c.actor = QStringLiteral("user");   // the artist's act: one step of the artist's undo
             }
             const QString label = undo ? QStringLiteral("Undo: %1").arg(fix.value(QLatin1String("label")).toString()) : fix.value(QLatin1String("label")).toString();
             const QString wasAuto = status;
             ToolRegistry::self()->call(QStringLiteral("setup.steps"), QJsonObject{{QStringLiteral("label"), label}, {QStringLiteral("steps"), steps}}, c,
                                        [reply, setStatus, undo, wasAuto](bool ok, const QJsonObject &r, const QString &e) {
                                            if (!ok || r.value(QLatin1String("failed")).toInt() > 0) {
                                                reply.fail(ok ? QStringLiteral("the fix did not apply; the shot is as it was") : e);
                                                return;
                                            }
                                            const QString st = undo ? (wasAuto == QLatin1String("auto") ? QStringLiteral("auto-undone") : QStringLiteral("undone"))
                                                                    : QStringLiteral("done");
                                            setStatus(st, undo);
                                            reply.ok(QJsonObject{{QStringLiteral("status"), st}, {QStringLiteral("steps"), r.value(QLatin1String("steps"))}});
                                        });
         });

    addS(QStringLiteral("checks.state"), ToolSpec::Read, false,
         QStringLiteral("The checks' scheduler (tests): due, running, passes, the cost of its idle ticks on the interface thread, passes deferred "
                        "because the artist was working, the last pass's measurements."),
         TR::obj({}), [this](const QJsonObject &, const ToolContext &) -> QJsonObject {
             return QJsonObject{{QStringLiteral("due"), m_dueAtMs >= 0},
                                {QStringLiteral("running"), !m_proc.isNull()},
                                {QStringLiteral("autoRun"), m_autoRun},
                                {QStringLiteral("passes"), m_passes},
                                {QStringLiteral("stalePasses"), m_stalePasses},
                                {QStringLiteral("ticks"), m_ticks},
                                {QStringLiteral("tickMeanUs"), m_ticks ? double(m_tickNs) / m_ticks / 1000. : 0.},
                                {QStringLiteral("tickMaxUs"), double(m_tickMaxNs) / 1000.},
                                {QStringLiteral("launchMaxUs"), double(m_launchMaxNs) / 1000.},
                                {QStringLiteral("deferredForInput"), m_deferredForInput},
                                {QStringLiteral("deferredForExport"), m_deferredForExport},
                                {QStringLiteral("inputInProgress"), inputInProgress()},
                                {QStringLiteral("pendingAuto"), int(m_pendingAuto.size())},
                                {QStringLiteral("lastPassMs"), m_lastPassMs},
                                {QStringLiteral("lastReason"), m_lastReason},
                                {QStringLiteral("lastStats"), m_lastStats},
                                {QStringLiteral("cardId"), m_state.value(QLatin1String("cardId"))}};
         });

    addS(QStringLiteral("checks.schedule"), ToolSpec::View, false,
         QStringLiteral("Turn the automatic checks at idle on or off (tests; on by default outside developer mode). reset:true also forgets the "
                        "open film's findings and answers; dueNow:true makes a pass due at once (as after a change of the cut); holdMs slows each pass down by that much."),
         TR::obj({{QStringLiteral("auto"), TR::boolean()}, {QStringLiteral("reset"), TR::boolean()}, {QStringLiteral("dueNow"), TR::boolean()},
                  {QStringLiteral("holdMs"), TR::integer()}}),
         [this](const QJsonObject &args, const ToolContext &) -> QJsonObject {
             if (args.contains(QLatin1String("auto"))) {
                 m_autoRun = args.value(QLatin1String("auto")).toBool();
             }
             if (args.value(QLatin1String("reset")).toBool()) {
                 m_filmKey = currentDocumentKey();
                 m_state = QJsonObject();
                 m_pendingAuto.clear();
                 saveState();
             }
             if (args.contains(QLatin1String("holdMs"))) {
                 m_holdMs = args.value(QLatin1String("holdMs")).toInt();
             }
             if (args.value(QLatin1String("dueNow")).toBool()) {
                 m_dueAtMs = m_clock.elapsed();
             }
             m_tickNs = m_tickMaxNs = m_ticks = m_deferredForInput = m_deferredForExport = m_launchMaxNs = 0;
             return QJsonObject{{QStringLiteral("auto"), m_autoRun}};
         });

    const QJsonObject effectSchema = TR::obj({{QStringLiteral("clipId"), TR::integer()},
                                              {QStringLiteral("effect"), TR::str()},
                                              {QStringLiteral("tag"), TR::str()},
                                              {QStringLiteral("params"), TR::obj()},
                                              {QStringLiteral("sequence"), sequenceArg()}},
                                             {QStringLiteral("clipId"), QStringLiteral("effect"), QStringLiteral("tag")});
    addS(QStringLiteral("checks.set_effect"), ToolSpec::Edit, false,
         QStringLiteral("Add (or update) the tagged effect the shake check's fix uses on a shot of the cut (vidstab tag check-steady). Colour "
                        "is never changed here: a colour fix goes through grade.set like every other colour change. One undo step."),
         effectSchema, [](const QJsonObject &args, const ToolContext &ctx) -> QJsonObject {
             QString error;
             auto t = resolveTimeline(args, ctx, &error);
             const int id = args.value(QLatin1String("clipId")).toInt();
             if (!t || !t->isClip(id)) {
                 return TR::error(t ? QStringLiteral("no shot %1 in this cut").arg(id) : error);
             }
             const QString tag = args.value(QLatin1String("tag")).toString();
             if (!tag.startsWith(QLatin1String("check-"))) {
                 return TR::error(QStringLiteral("tag must start with check-"));
             }
             // [integration] one mechanism for colour: grade.set / grade.steady (README 18.3); this tool only steadies
             if (args.value(QLatin1String("effect")).toString() != QLatin1String("vidstab")) {
                 return TR::error(QStringLiteral("checks.set_effect only adds the steadying (vidstab); colour goes through grade.set"));
             }
             QMap<QString, QString> params;
             const QJsonObject p = args.value(QLatin1String("params")).toObject();
             for (auto it = p.constBegin(); it != p.constEnd(); ++it) {
                 params.insert(it.key(), it.value().isString() ? it.value().toString() : QString::number(it.value().toDouble()));
             }
             Fun undo = []() { return true; };
             Fun redo = []() { return true; };
             if (!upsertEffect(t->getClipEffectStackModel(id), args.value(QLatin1String("effect")).toString(), tag, params, undo, redo, &error)) {
                 return TR::error(error);
             }
             push(undo, redo, QStringLiteral("Fix a shot"));
             if (Monitor *m = pCore->getMonitor(Kdenlive::ProjectMonitor)) {
                 m->refreshMonitor(true);
             }
             return QJsonObject{{QStringLiteral("clipId"), id}, {QStringLiteral("tag"), tag}};
         });
    addS(QStringLiteral("checks.remove_effect"), ToolSpec::Edit, false, QStringLiteral("Take away the tagged effect a check's fix added. One undo step."), effectSchema,
         [](const QJsonObject &args, const ToolContext &ctx) -> QJsonObject {
             QString error;
             auto t = resolveTimeline(args, ctx, &error);
             const int id = args.value(QLatin1String("clipId")).toInt();
             if (!t || !t->isClip(id)) {
                 return TR::error(t ? QStringLiteral("no shot %1 in this cut").arg(id) : error);
             }
             Fun undo = []() { return true; };
             Fun redo = []() { return true; };
             const bool removed = removeManagedEffect(t->getClipEffectStackModel(id), args.value(QLatin1String("effect")).toString(),
                                                      args.value(QLatin1String("tag")).toString(), undo, redo);
             if (removed) {
                 push(undo, redo, QStringLiteral("Undo a fix"));
                 if (Monitor *m = pCore->getMonitor(Kdenlive::ProjectMonitor)) {
                     m->refreshMonitor(true);
                 }
             }
             return QJsonObject{{QStringLiteral("removed"), removed}};
         });
}

namespace AgentTools {
void registerCheckTools()
{
    FootageChecks::self()->registerTools();
}
} // namespace AgentTools
