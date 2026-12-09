/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/

// [filmmemory] The film's memory and the artist's preferences: storage, the memory.* tools, the digest (README 21).

#include "filmmemory.h"

#include "agent/chatcontroller.h"
#include "agent/taskboard.h"
#include "agent/tools_common.h"
#include "agent/toolregistry.h"
#include "core.h"
#include "doc/kdenlivedoc.h"

#include <QDateTime>
#include <QDir>
#include <QFile>
#include <QFileInfo>
#include <QHash>
#include <QJsonDocument>
#include <QRegularExpression>
#include <QSaveFile>
#include <QStandardPaths>
#include <QStorageInfo>

using TR = ToolRegistry;

namespace FilmMemory {

namespace {

const QString kFilmSchema = QStringLiteral("dailies.film-memory");
const QString kArtistSchema = QStringLiteral("dailies.artist-memory");
const int kVersion = 1;
int g_revision = 0;

const QStringList &filmKinds()
{
    static const QStringList k{QStringLiteral("shoot"), QStringLiteral("base"), QStringLiteral("look"), QStringLiteral("made"),
                               QStringLiteral("open"),  QStringLiteral("fact"), QStringLiteral("decision")};
    return k;
}

QString nowIso()
{
    return QDateTime::currentDateTime().toString(Qt::ISODate);
}

QString chatStore()
{
    QString dir = qEnvironmentVariable("KDENLIVE_CHAT_STORE");
    if (dir.isEmpty()) {
        dir = QStandardPaths::writableLocation(QStandardPaths::AppDataLocation) + QStringLiteral("/chat");
    }
    QDir().mkpath(dir);
    return dir;
}

QString safeId(const QString &id)
{
    QString s = id;
    for (QChar &c : s) {
        if (!c.isLetterOrNumber() && c != QLatin1Char('-') && c != QLatin1Char('_')) {
            c = QLatin1Char('_');
        }
    }
    return s.isEmpty() ? QStringLiteral("no-film") : s;
}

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
    QDir().mkpath(QFileInfo(path).absolutePath());
    QSaveFile f(path);
    if (!f.open(QIODevice::WriteOnly)) {
        return false;
    }
    f.write(QJsonDocument(o).toJson(QJsonDocument::Indented));
    return f.commit();
}

QJsonObject loadStore(const QString &path, const QString &schema)
{
    QJsonObject o = readJson(path);
    if (o.value(QLatin1String("schema")).toString() != schema) {
        o = QJsonObject{{QStringLiteral("schema"), schema}, {QStringLiteral("version"), kVersion}, {QStringLiteral("entries"), QJsonArray()}, {QStringLiteral("next"), 1}};
    }
    // later versions migrate here (version < kVersion); a newer file than this build is read as it is
    return o;
}

QString filmTitle(const QString &film)
{
    const QVariantMap lib = ChatController::self() ? ChatController::self()->library() : QVariantMap();
    if (film == lib.value(QStringLiteral("id")).toString()) {
        const QString t = lib.value(QStringLiteral("title")).toString();
        return t.isEmpty() ? AgentTools::datedFilmName(lib.value(QStringLiteral("root")).toString()) : t;
    }
    // never the library folder's name (it once carried a camera file's name): the stored title, else the dated name
    const QJsonObject l = readJson(chatStore() + QLatin1Char('/') + safeId(film) + QStringLiteral(".json")).value(QLatin1String("library")).toObject();
    const QString t = l.value(QLatin1String("title")).toString();
    return t.isEmpty() || t == QLatin1String("Untitled film") ? AgentTools::datedFilmName(l.value(QLatin1String("root")).toString()) : t;
}

void touched()
{
    ++g_revision;
    // a live memory card re-reads (README 2.9: a card always shows the truth)
    if (!ChatController::self()) {
        return;
    }
    const QList<ChatMessage> &all = ChatController::self()->model()->messages();
    QStringList ids;
    for (const ChatMessage &m : all) {
        if (m.kind == QLatin1String("card") && m.card == QLatin1String("memory") && m.state != QLatin1String("superseded")) {
            ids << m.id;
        }
    }
    for (const QString &id : std::as_const(ids)) {
        ChatController::self()->updateCard(id, {{QStringLiteral("rev"), g_revision}});
    }
}

QString humanBytes(qint64 b)
{
    if (b >= 1000LL * 1000 * 1000) {
        return QStringLiteral("%1 GB").arg(double(b) / 1e9, 0, 'f', 1);
    }
    if (b >= 1000LL * 1000) {
        return QStringLiteral("%1 MB").arg(qRound64(double(b) / 1e6));
    }
    if (b < 1000) {
        return QStringLiteral("almost nothing");
    }
    return QStringLiteral("%1 KB").arg(qRound64(double(b) / 1e3));
}

QString day(const QString &iso)
{
    return iso.left(10);
}

/** a made thing's file as it is now: {exists, bytes, same (still the one the editor made)} */
QJsonObject fileState(const QJsonObject &e)
{
    const QFileInfo fi(e.value(QLatin1String("path")).toString());
    const bool exists = fi.isFile();
    const bool same = exists && fi.size() == qint64(e.value(QLatin1String("bytes")).toDouble())
                      && fi.lastModified().toSecsSinceEpoch() == qint64(e.value(QLatin1String("mtime")).toDouble());
    return {{QStringLiteral("exists"), exists}, {QStringLiteral("bytes"), exists ? double(fi.size()) : 0.0}, {QStringLiteral("same"), same}};
}

/** is @p path one of the film's footage? (never removed, never recorded as made) */
bool isFootage(const QString &path)
{
    const QString canon = QFileInfo(path).canonicalFilePath();
    const QString root = ChatController::self() ? ChatController::self()->library().value(QStringLiteral("root")).toString() : QString();
    if (canon.isEmpty() || root.isEmpty()) {
        return false;
    }
    const QJsonObject lib = readJson(root + QStringLiteral("/library.json"));
    for (const QJsonValue &v : lib.value(QLatin1String("clips")).toArray()) {
        const QJsonObject c = v.toObject();
        for (const char *k : {"path", "source", "file"}) {
            const QString p = c.value(QLatin1String(k)).toString();
            if (!p.isEmpty() && QFileInfo(p).canonicalFilePath() == canon) {
                return true;
            }
        }
    }
    return false;
}

/** the film's own folder (where its memory and library live), canonical; empty when none */
QString filmRootDir()
{
    const QString root = ChatController::self() ? ChatController::self()->library().value(QStringLiteral("root")).toString() : QString();
    return root.isEmpty() ? QString() : QFileInfo(root).canonicalFilePath();
}

/** [filmmemory] why @p path may never be recorded or removed as something the editor made (empty: it may).
 *  Project files, the film's library and memory, the app's own stores, the open document and footage are never "made". */
QString protectedReason(const QString &path)
{
    const QFileInfo fi(path);
    const QString canon = fi.canonicalFilePath();
    const QString name = fi.fileName().toLower();
    const QString suf = fi.suffix().toLower();
    if (suf == QLatin1String("kdenlive") || suf == QLatin1String("mlt") || name.endsWith(QLatin1String(".kdenlive.backup")) || name.contains(QLatin1String(".kdenlive"))) {
        return QStringLiteral("that is a project, not something the editor made");
    }
    if (name == QLatin1String("library.json") || name == QLatin1String("film-memory.json") || name == QLatin1String("artist-memory.json")) {
        return QStringLiteral("that is the film's own record, not something the editor made");
    }
    if (!canon.isEmpty() && (canon == QFileInfo(artistPath()).canonicalFilePath() || canon.startsWith(QFileInfo(chatStore()).canonicalFilePath() + QLatin1Char('/')))) {
        return QStringLiteral("that is the editor's own record");
    }
    if (pCore && pCore->currentDoc() && !canon.isEmpty() && QFileInfo(pCore->currentDoc()->url().toLocalFile()).canonicalFilePath() == canon) {
        return QStringLiteral("that is the open project");
    }
    if (isFootage(path)) {
        return QStringLiteral("that is footage, not something the editor made");
    }
    return QString();
}

/** [filmmemory] the folder where things the editor makes for the film go: <film folder>/made (models may only record files in it) */
QString madeDir()
{
    const QString r = filmRootDir();
    return r.isEmpty() ? QString() : r + QStringLiteral("/made");
}

const QHash<QString, QString> &prefWords()
{
    // how a known preference reads in the digest and on the card when the note has no text
    static const QHash<QString, QString> w{{QStringLiteral("grain"), QStringLiteral("No added film grain")},
                                           {QStringLiteral("encode"), QStringLiteral("Fast encode is fine")},
                                           {QStringLiteral("export_scope"), QStringLiteral("Exports are whole shots")},
                                           {QStringLiteral("sound"), QStringLiteral("The camera's sound stays untouched")}};
    return w;
}

QJsonArray active(const QJsonArray &entries, const QString &kind = QString())
{
    QJsonArray out;
    for (const QJsonValue &v : entries) {
        const QJsonObject e = v.toObject();
        if ((kind.isEmpty() || e.value(QLatin1String("kind")).toString() == kind) && !e.contains(QLatin1String("replacedBy"))) {
            out.append(e);
        }
    }
    return out;
}

/** one line in film words for an entry (the card, the digest) */
QString lineOf(const QJsonObject &e)
{
    const QString kind = e.value(QLatin1String("kind")).toString();
    QString t = e.value(QLatin1String("text")).toString();
    if (kind == QLatin1String("preference") && t.isEmpty()) {
        t = prefWords().value(e.value(QLatin1String("key")).toString(), e.value(QLatin1String("key")).toString());
    }
    if (kind == QLatin1String("look")) {
        const QString verdict = e.value(QLatin1String("verdict")).toString();
        if (t.isEmpty()) {
            t = e.value(QLatin1String("look")).toString();
        }
        if (e.value(QLatin1String("inUse")).toBool()) {
            t += QStringLiteral(" (in use)");
        }
        if (!verdict.isEmpty()) {
            t += QStringLiteral(": “%1”").arg(verdict);
        }
    }
    if (kind == QLatin1String("made")) {
        const QJsonObject s = fileState(e);
        t += QStringLiteral(" · ") + (s.value(QLatin1String("exists")).toBool() ? humanBytes(qint64(s.value(QLatin1String("bytes")).toDouble())) : QStringLiteral("no longer there"));
        if (e.contains(QLatin1String("supersededBy"))) {
            t += QStringLiteral(" · replaced by a newer one");
        }
    }
    if (kind == QLatin1String("open")) {
        const QJsonArray opts = e.value(QLatin1String("options")).toArray();
        QStringList o;
        for (const QJsonValue &v : opts) {
            o << v.toString();
        }
        if (!o.isEmpty()) {
            t += QStringLiteral(" (%1)").arg(o.join(QStringLiteral(" / ")));
        }
    }
    if (kind == QLatin1String("decision") && !e.value(QLatin1String("why")).toString().isEmpty()) {
        t += QStringLiteral(", because ") + e.value(QLatin1String("why")).toString();
    }
    if (kind == QLatin1String("base") && !e.value(QLatin1String("why")).toString().isEmpty()) {
        t += QStringLiteral(" (") + e.value(QLatin1String("why")).toString() + QLatin1Char(')');
    }
    return t;
}

QString storePathFor(const QString &id, const QString &film, bool *artist)
{
    *artist = id.startsWith(QLatin1Char('p'));
    return *artist ? artistPath() : filmPath(film);
}

QJsonObject withLines(const QJsonArray &entries)
{
    QJsonArray out;
    for (const QJsonValue &v : entries) {
        QJsonObject e = v.toObject();
        e.insert(QStringLiteral("line"), lineOf(e));
        if (e.value(QLatin1String("kind")).toString() == QLatin1String("made")) {
            const QJsonObject s = fileState(e);
            for (auto it = s.begin(); it != s.end(); ++it) {
                e.insert(QStringLiteral("now_") + it.key(), it.value());
            }
        }
        out.append(e);
    }
    return {{QStringLiteral("entries"), out}};
}

QJsonObject readAll(const QString &film)
{
    const QJsonObject fs = loadStore(filmPath(film), kFilmSchema);
    const QJsonObject as = loadStore(artistPath(), kArtistSchema);
    QJsonObject out;
    out.insert(QStringLiteral("film"), QJsonObject{{QStringLiteral("id"), film}, {QStringLiteral("title"), filmTitle(film)}});
    const QJsonArray all = active(fs.value(QLatin1String("entries")).toArray());
    for (const QString &k : filmKinds()) {
        QJsonArray part;
        for (const QJsonValue &v : all) {
            if (v.toObject().value(QLatin1String("kind")).toString() == k) {
                part.append(v);
            }
        }
        out.insert(k, withLines(part).value(QLatin1String("entries")));
    }
    out.insert(QStringLiteral("preference"), withLines(active(as.value(QLatin1String("entries")).toArray(), QStringLiteral("preference"))).value(QLatin1String("entries")));
    return out;
}

QJsonObject correct(const QString &id, const QJsonObject &patch, const QString &film, QString *error)
{
    bool artist = false;
    const QString path = storePathFor(id, film, &artist);
    QJsonObject store = loadStore(path, artist ? kArtistSchema : kFilmSchema);
    QJsonArray entries = store.value(QLatin1String("entries")).toArray();
    for (int i = 0; i < entries.size(); ++i) {
        QJsonObject e = entries.at(i).toObject();
        if (e.value(QLatin1String("id")).toString() != id) {
            continue;
        }
        for (auto it = patch.begin(); it != patch.end(); ++it) {
            if (it.key() != QLatin1String("id") && it.key() != QLatin1String("kind") && it.key() != QLatin1String("at")) {
                e.insert(it.key(), it.value());
            }
        }
        e.insert(QStringLiteral("corrected"), nowIso());
        entries.replace(i, e);
        store.insert(QStringLiteral("entries"), entries);
        writeJson(path, store);
        touched();
        return e;
    }
    *error = QStringLiteral("nothing remembered with id %1").arg(id);
    return {};
}

bool forget(const QString &id, const QString &film, QJsonObject *removed)
{
    bool artist = false;
    const QString path = storePathFor(id, film, &artist);
    QJsonObject store = loadStore(path, artist ? kArtistSchema : kFilmSchema);
    QJsonArray entries = store.value(QLatin1String("entries")).toArray();
    for (int i = 0; i < entries.size(); ++i) {
        if (entries.at(i).toObject().value(QLatin1String("id")).toString() == id) {
            *removed = entries.at(i).toObject();
            entries.removeAt(i);
            store.insert(QStringLiteral("entries"), entries);
            writeJson(path, store);
            touched();
            return true;
        }
    }
    return false;
}

/** the made things a tidy request selects: ids, or what (export | sample | comparison | still | all) and superseded */
QJsonArray selectMade(const QJsonObject &args, const QString &film)
{
    const QJsonArray made = active(loadStore(filmPath(film), kFilmSchema).value(QLatin1String("entries")).toArray(), QStringLiteral("made"));
    QStringList ids;
    for (const QJsonValue &v : args.value(QLatin1String("ids")).toArray()) {
        ids << v.toString();
    }
    const QString what = args.value(QLatin1String("what")).toString(QStringLiteral("all"));
    const bool onlyOld = args.value(QLatin1String("superseded")).toBool();
    QJsonArray out;
    for (const QJsonValue &v : made) {
        const QJsonObject e = v.toObject();
        if (!ids.isEmpty()) {
            if (ids.contains(e.value(QLatin1String("id")).toString())) {
                out.append(e);
            }
            continue;
        }
        const QString w = e.value(QLatin1String("what")).toString();
        if ((what == QLatin1String("all") || w == what || w + QLatin1Char('s') == what) && (!onlyOld || e.contains(QLatin1String("supersededBy")))) {
            out.append(e);
        }
    }
    return out;
}

QString freeLine(qint64 need, const QString &film)
{
    const QString root = QFileInfo(filmPath(film)).absolutePath();
    const qint64 freeB = QStorageInfo(root).bytesAvailable();
    if (freeB < 0 || need <= 0 || need < freeB - 2LL * 1000 * 1000 * 1000) {
        return QString();
    }
    qint64 old = 0;
    for (const QJsonValue &v : selectMade(QJsonObject{{QStringLiteral("superseded"), true}}, film)) {
        old += qint64(fileState(v.toObject()).value(QLatin1String("bytes")).toDouble());
    }
    QString s = QStringLiteral("This needs about %1 and the disk has %2 free").arg(humanBytes(need), humanBytes(freeB));
    if (old > 0) {
        s += QStringLiteral("; removing the older versions of what I made frees %1").arg(humanBytes(old));
    }
    return s + QLatin1Char('.');
}

void registerTools()
{
    auto add = [](const QString &name, ToolSpec::Effect effect, bool agent, const QString &description, const QJsonObject &schema, std::function<QJsonObject(const QJsonObject &, const ToolContext &)> run) {
        ToolSpec t;
        t.name = name;
        t.effect = effect;
        t.agent = agent;
        t.description = description;
        t.schema = schema;
        t.run = std::move(run);
        ToolRegistry::self()->add(t);
    };
    const QJsonObject film = TR::str(QStringLiteral("the film's id (memory.films); default the open film"));
    const QJsonObject kindEnum{{QStringLiteral("type"), QStringLiteral("string")},
                               {QStringLiteral("enum"), QJsonArray{QStringLiteral("preference"), QStringLiteral("shoot"), QStringLiteral("base"), QStringLiteral("look"),
                                                                   QStringLiteral("made"), QStringLiteral("open"), QStringLiteral("fact"), QStringLiteral("decision")}}};

    add(QStringLiteral("memory.note"), ToolSpec::Read, true,
        QStringLiteral("Remember something about this film or about the artist, AS IT HAPPENS (never a summary). kind: preference (the artist's "
                       "lasting taste, global to every film: key grain|encode|export_scope|sound|other, value, words = their exact words; grain is "
                       "ALWAYS key=grain with value \"none\" (no added grain) or \"added\", never free text under another key; say "
                       "in one short line that you noted it, ask nothing) | shoot (shoot, text = the artist's own words for it, cameras, formats) | "
                       "base (a technical-base decision for a shoot: text, why) | look (look, shoot, version, inUse, verdict = the artist's words "
                       "about it) | made (what = export|sample|comparison|still, path, look, settings, subject, checks; a newer one of the same "
                       "subject replaces the older) | open (an undecided question: text, options) | fact (measured: topic speed|size|camera, text, "
                       "value, unit, look) | decision (text, why). Names of people only exactly as the artist typed them; never anything about "
                       "faces or personal attributes. Returns the entry with its id."),
        TR::obj({{QStringLiteral("kind"), kindEnum},
                 {QStringLiteral("text"), TR::str(QStringLiteral("one line in film words"))},
                 {QStringLiteral("words"), TR::str(QStringLiteral("the artist's exact words, when they said it"))},
                 {QStringLiteral("key"), TR::str(QStringLiteral("preference key"))},
                 {QStringLiteral("value"), TR::any(QStringLiteral("preference or fact value"))},
                 {QStringLiteral("shoot"), TR::str(QStringLiteral("the shoot it belongs to"))},
                 {QStringLiteral("look"), TR::str(QStringLiteral("look name"))},
                 {QStringLiteral("version"), TR::str(QStringLiteral("look version"))},
                 {QStringLiteral("inUse"), TR::boolean(QStringLiteral("the look in use for the shoot"))},
                 {QStringLiteral("verdict"), TR::str(QStringLiteral("the artist's verdict in their words"))},
                 {QStringLiteral("what"), TR::str(QStringLiteral("export | sample | comparison | still"))},
                 {QStringLiteral("path"), TR::str(QStringLiteral("where the made thing is"))},
                 {QStringLiteral("subject"), TR::str(QStringLiteral("what it shows (the shot or shoot); a newer made thing of the same what and subject replaces the older"))},
                 {QStringLiteral("settings"), TR::obj({}, {}, QStringLiteral("settings it was made with"))},
                 {QStringLiteral("checks"), TR::array(TR::str(), QStringLiteral("checks it passed"))},
                 {QStringLiteral("options"), TR::array(TR::str(), QStringLiteral("the options of an open question"))},
                 {QStringLiteral("why"), TR::str(QStringLiteral("the reason"))},
                 {QStringLiteral("topic"), TR::str(QStringLiteral("fact topic"))},
                 {QStringLiteral("unit"), TR::str(QStringLiteral("fact unit"))},
                 {QStringLiteral("cameras"), TR::array(TR::str(), QStringLiteral("cameras of a shoot"))},
                 {QStringLiteral("formats"), TR::array(TR::str(), QStringLiteral("formats of a shoot"))},
                 {QStringLiteral("film"), film}},
                {QStringLiteral("kind")}),
        [](const QJsonObject &args, const ToolContext &) -> QJsonObject {
            QJsonObject e = args;
            const QString f = e.take(QStringLiteral("film")).toString();
            if (e.value(QLatin1String("kind")).toString() == QLatin1String("preference") && e.value(QLatin1String("key")).toString().isEmpty()) {
                return TR::error(QStringLiteral("a preference needs a key (grain, encode, export_scope, sound or a short word)"));
            }
            if (e.value(QLatin1String("text")).toString().isEmpty() && e.value(QLatin1String("kind")).toString() != QLatin1String("preference") && e.value(QLatin1String("kind")).toString() != QLatin1String("made")
                && e.value(QLatin1String("look")).toString().isEmpty()) {
                return TR::error(QStringLiteral("give text: one line in film words"));
            }
            if (e.value(QLatin1String("kind")).toString() == QLatin1String("made")) {
                // [filmmemory] a model may record only what landed in the film's made folder; the app's own writers use FilmMemory::madeThing
                const QString dir = madeDir();
                const QString canon = QFileInfo(e.value(QLatin1String("path")).toString()).canonicalFilePath();
                if (dir.isEmpty() || canon.isEmpty() || !canon.startsWith(dir + QLatin1Char('/'))) {
                    return TR::error(QStringLiteral("only things in the film's made folder can be recorded here (%1)").arg(dir));
                }
            }
            const QJsonObject r = note(e, f);
            if (r.contains(QLatin1String("error"))) {
                return TR::error(r.value(QLatin1String("error")).toString());
            }
            return QJsonObject{{QStringLiteral("entry"), r}, {QStringLiteral("line"), QString(QStringLiteral("Noted: ") + lineOf(r))}};
        });

    add(QStringLiteral("memory.read"), ToolSpec::Read, true,
        QStringLiteral("What is remembered about a film (default the open one) and the artist's preferences, grouped by kind (shoot, base, look, made, "
                       "open, fact, decision, preference), each entry with its id and a line in film words. about narrows it to one kind. Use it to "
                       "answer \"what did we decide about ...\", \"which look did we choose for ...\", \"export it like last time\"."),
        TR::obj({{QStringLiteral("about"), TR::str(QStringLiteral("one kind, or empty for everything"))}, {QStringLiteral("film"), film}}),
        [](const QJsonObject &args, const ToolContext &) -> QJsonObject {
            const QString f = args.value(QLatin1String("film")).toString(currentFilm());
            QJsonObject all = readAll(f);
            const QString about = args.value(QLatin1String("about")).toString();
            if (!about.isEmpty() && all.contains(about)) {
                return QJsonObject{{QStringLiteral("film"), all.value(QLatin1String("film"))}, {about, all.value(about)}};
            }
            all.insert(QStringLiteral("exportDefaults"), exportDefaults());
            return all;
        });

    add(QStringLiteral("memory.correct"), ToolSpec::Read, true,
        QStringLiteral("Change something remembered (the artist corrects it: \"no, I said soft glow\"): id plus the fields to change (text, words, value, "
                       "verdict, inUse, options, why). Returns the corrected entry."),
        TR::obj({{QStringLiteral("id"), TR::str(QStringLiteral("entry id"))},
                 {QStringLiteral("text"), TR::str()},
                 {QStringLiteral("words"), TR::str()},
                 {QStringLiteral("value"), TR::any()},
                 {QStringLiteral("verdict"), TR::str()},
                 {QStringLiteral("inUse"), TR::boolean()},
                 {QStringLiteral("options"), TR::array(TR::str())},
                 {QStringLiteral("why"), TR::str()},
                 {QStringLiteral("film"), film}},
                {QStringLiteral("id")}),
        [](const QJsonObject &args, const ToolContext &) -> QJsonObject {
            QJsonObject patch = args;
            const QString id = patch.take(QStringLiteral("id")).toString();
            const QString f = patch.take(QStringLiteral("film")).toString(currentFilm());
            QString error;
            const QJsonObject e = correct(id, patch, f, &error);
            if (e.isEmpty()) {
                return TR::error(error);
            }
            return QJsonObject{{QStringLiteral("entry"), e}, {QStringLiteral("line"), QString(QStringLiteral("Changed: ") + lineOf(e))}};
        });

    add(QStringLiteral("memory.forget"), ToolSpec::Read, true,
        QStringLiteral("Forget one remembered thing (id). For something made this forgets the record only; memory.tidy removes the file itself."),
        TR::obj({{QStringLiteral("id"), TR::str(QStringLiteral("entry id"))}, {QStringLiteral("film"), film}}, {QStringLiteral("id")}),
        [](const QJsonObject &args, const ToolContext &) -> QJsonObject {
            QJsonObject removed;
            if (!forget(args.value(QLatin1String("id")).toString(), args.value(QLatin1String("film")).toString(currentFilm()), &removed)) {
                return TR::error(QStringLiteral("nothing remembered with id %1").arg(args.value(QLatin1String("id")).toString()));
            }
            return QJsonObject{{QStringLiteral("forgotten"), removed}, {QStringLiteral("line"), QString(QStringLiteral("Forgotten: ") + lineOf(removed))}};
        });

    add(QStringLiteral("memory.digest"), ToolSpec::Read, false,
        QStringLiteral("The compact digest of a film's memory and the artist's preferences, exactly as the agents receive it (bounded by maxChars)."),
        TR::obj({{QStringLiteral("film"), film}, {QStringLiteral("maxChars"), TR::integer(QStringLiteral("default 1600"))}}),
        [](const QJsonObject &args, const ToolContext &) -> QJsonObject {
            const QString d = digest(args.value(QLatin1String("maxChars")).toInt(1600), args.value(QLatin1String("film")).toString());
            return QJsonObject{{QStringLiteral("digest"), d}, {QStringLiteral("chars"), int(d.size())}, {QStringLiteral("revision"), g_revision},
                               {QStringLiteral("filmStore"), filmPath(args.value(QLatin1String("film")).toString())}, {QStringLiteral("artistStore"), artistPath()}};
        });

    add(QStringLiteral("memory.made"), ToolSpec::Read, true,
        QStringLiteral("Everything the editor made for this film (exports, samples, comparison pictures, stills): where, from which look and settings, "
                       "size now, checks passed, whether a newer one replaced it; totals. what narrows it (export | sample | comparison | still); "
                       "superseded:true lists only the replaced ones. Answers \"where is the export?\" and \"what can I delete?\"."),
        TR::obj({{QStringLiteral("what"), TR::str()}, {QStringLiteral("superseded"), TR::boolean()}, {QStringLiteral("film"), film}}),
        [](const QJsonObject &args, const ToolContext &) -> QJsonObject {
            const QString f = args.value(QLatin1String("film")).toString(currentFilm());
            const QJsonArray sel = selectMade(args, f);
            qint64 total = 0, old = 0;
            for (const QJsonValue &v : sel) {
                const qint64 b = qint64(fileState(v.toObject()).value(QLatin1String("bytes")).toDouble());
                total += b;
                old += v.toObject().contains(QLatin1String("supersededBy")) ? b : 0;
            }
            return QJsonObject{{QStringLiteral("made"), withLines(sel).value(QLatin1String("entries"))},
                               {QStringLiteral("bytes"), double(total)},
                               {QStringLiteral("supersededBytes"), double(old)},
                               {QStringLiteral("line"), QStringLiteral("%1 things made, %2 (%3 in replaced ones)").arg(sel.size()).arg(humanBytes(total), humanBytes(old))}};
        });

    // the chat agent offers it (role list); the editor agents never remove things
    add(QStringLiteral("memory.tidy"), ToolSpec::Read, false,
        QStringLiteral("Remove things the editor made, when the artist asks (\"delete the old exports\", \"remove the samples\"): ids, or what (export | "
                       "sample | comparison | still | all) with superseded:true for only the replaced ones. Removes only files the editor made itself "
                       "and that are unchanged since, never footage; moves them to the Trash (the artist can put them back) and says what it freed. "
                       "dryRun:true only lists."),
        TR::obj({{QStringLiteral("ids"), TR::array(TR::str())},
                 {QStringLiteral("what"), TR::str()},
                 {QStringLiteral("superseded"), TR::boolean()},
                 {QStringLiteral("dryRun"), TR::boolean()},
                 {QStringLiteral("film"), film}}),
        [](const QJsonObject &args, const ToolContext &) -> QJsonObject {
            const QString f = args.value(QLatin1String("film")).toString(currentFilm());
            if (args.value(QLatin1String("ids")).toArray().isEmpty() && !args.contains(QLatin1String("what")) && !args.value(QLatin1String("superseded")).toBool()) {
                return TR::error(QStringLiteral("say which: ids, what (export, sample, comparison, still, all) or superseded:true"));
            }
            const QJsonArray sel = selectMade(args, f);
            const bool dry = args.value(QLatin1String("dryRun")).toBool();
            QJsonArray removed, kept;
            qint64 freed = 0;
            QJsonObject store = loadStore(filmPath(f), kFilmSchema);
            QJsonArray entries = store.value(QLatin1String("entries")).toArray();
            for (const QJsonValue &v : sel) {
                const QJsonObject e = v.toObject();
                const QString path = e.value(QLatin1String("path")).toString();
                const QJsonObject s = fileState(e);
                QString why;
                if (!s.value(QLatin1String("exists")).toBool()) {
                    why = QStringLiteral("already gone");
                } else if (!s.value(QLatin1String("same")).toBool()) {
                    why = QStringLiteral("changed since it was made");
                } else if (const QString pr = protectedReason(path); !pr.isEmpty()) {
                    why = pr;
                }
                if (!why.isEmpty() && why != QLatin1String("already gone")) {
                    kept.append(QJsonObject{{QStringLiteral("id"), e.value(QLatin1String("id"))}, {QStringLiteral("line"), lineOf(e)}, {QStringLiteral("why"), why}});
                    continue;
                }
                const qint64 b = qint64(s.value(QLatin1String("bytes")).toDouble());
                const QString lineBefore = lineOf(e).section(QStringLiteral(" · "), 0, 0) + QStringLiteral(" · moved to the Trash");
                QString trashed;
                if (!dry && s.value(QLatin1String("exists")).toBool() && !QFile::moveToTrash(path, &trashed)) {
                    kept.append(QJsonObject{{QStringLiteral("id"), e.value(QLatin1String("id"))}, {QStringLiteral("line"), lineOf(e)}, {QStringLiteral("why"), QStringLiteral("could not be moved to the Trash")}});
                    continue;
                }
                freed += b;
                removed.append(QJsonObject{{QStringLiteral("id"), e.value(QLatin1String("id"))}, {QStringLiteral("line"), lineBefore}, {QStringLiteral("bytes"), double(b)}, {QStringLiteral("trash"), trashed}});
                if (!dry) {
                    for (int i = 0; i < entries.size(); ++i) {
                        if (entries.at(i).toObject().value(QLatin1String("id")) == e.value(QLatin1String("id"))) {
                            entries.removeAt(i);
                            break;
                        }
                    }
                }
            }
            if (!dry && !removed.isEmpty()) {
                store.insert(QStringLiteral("entries"), entries);
                writeJson(filmPath(f), store);
                touched();
            }
            QString line = removed.isEmpty() ? QStringLiteral("Nothing to remove")
                                             : QStringLiteral("%1 %2 to the Trash, %3 freed").arg(dry ? QStringLiteral("Would move") : QStringLiteral("Moved")).arg(removed.size()).arg(humanBytes(freed));
            if (!kept.isEmpty()) {
                line += QStringLiteral("; %1 left alone").arg(kept.size());
            }
            return QJsonObject{{QStringLiteral("removed"), removed}, {QStringLiteral("kept"), kept}, {QStringLiteral("freedBytes"), double(freed)}, {QStringLiteral("line"), QString(line + QLatin1Char('.'))}};
        });

    add(QStringLiteral("memory.space"), ToolSpec::Read, true,
        QStringLiteral("Before a task that writes a lot (an export, samples): bytes = about how much it will write. Returns the free space and, when it "
                       "would not fit comfortably, ONE line to say before starting (with what removing the replaced things would free)."),
        TR::obj({{QStringLiteral("bytes"), TR::num(QStringLiteral("about how many bytes the task writes"))}, {QStringLiteral("film"), film}}, {QStringLiteral("bytes")}),
        [](const QJsonObject &args, const ToolContext &) -> QJsonObject {
            const QString f = args.value(QLatin1String("film")).toString(currentFilm());
            const qint64 need = qint64(args.value(QLatin1String("bytes")).toDouble());
            const qint64 freeB = QStorageInfo(QFileInfo(filmPath(f)).absolutePath()).bytesAvailable();
            const QString warn = freeLine(need, f);
            return QJsonObject{{QStringLiteral("freeBytes"), double(freeB)}, {QStringLiteral("fits"), warn.isEmpty()}, {QStringLiteral("warning"), warn}};
        });

    add(QStringLiteral("memory.films"), ToolSpec::Read, true,
        QStringLiteral("Every film the artist works on: id, title, one-line state (waiting for you, under way, ready), what is new, and a line from its "
                       "memory (look in use, open questions, things made). For \"what needs me?\" and \"what finished?\" across films use task.board "
                       "film \"*\". A film's memory is never mixed into another's; memory.carry brings one thing over when the artist asks."),
        TR::obj(),
        [](const QJsonObject &, const ToolContext &) -> QJsonObject {
            QJsonArray out;
            QVariantList films = TaskBoard::self() ? TaskBoard::self()->films() : QVariantList();
            // the open film, even before its conversation was first kept on disk
            const QString open = currentFilm();
            bool listed = open.isEmpty();
            for (const QVariant &v : std::as_const(films)) {
                listed = listed || v.toMap().value(QStringLiteral("id")).toString() == open;
            }
            if (!listed) {
                films.append(QVariantMap{{QStringLiteral("id"), open}, {QStringLiteral("title"), filmTitle(open)}, {QStringLiteral("state"), QString()}, {QStringLiteral("open"), true}});
            }
            for (const QVariant &v : std::as_const(films)) {
                QVariantMap m = v.toMap();
                if (m.value(QStringLiteral("everything")).toBool()) {
                    continue;
                }
                const QString id = m.value(QStringLiteral("id")).toString();
                const QJsonArray entries = active(loadStore(filmPath(id), kFilmSchema).value(QLatin1String("entries")).toArray());
                QStringList inUse;
                int open = 0, made = 0;
                for (const QJsonValue &e : entries) {
                    const QJsonObject o = e.toObject();
                    const QString k = o.value(QLatin1String("kind")).toString();
                    if (k == QLatin1String("look") && o.value(QLatin1String("inUse")).toBool()) {
                        inUse << o.value(QLatin1String("look")).toString();
                    }
                    open += k == QLatin1String("open");
                    made += k == QLatin1String("made") && !o.contains(QLatin1String("supersededBy"));
                }
                QStringList mem;
                if (!inUse.isEmpty()) mem << QStringLiteral("look: ") + inUse.join(QStringLiteral(", "));
                if (open) mem << QStringLiteral("%1 open").arg(open);
                if (made) mem << QStringLiteral("%1 made").arg(made);
                QJsonObject f = QJsonObject::fromVariantMap(m);
                f.remove(QStringLiteral("shoots"));
                f.insert(QStringLiteral("memory"), mem.join(QStringLiteral(" · ")));
                out.append(f);
            }
            return QJsonObject{{QStringLiteral("films"), out}};
        });

    add(QStringLiteral("memory.carry"), ToolSpec::Read, true,
        QStringLiteral("Bring one remembered thing (a look and its verdict, a base decision, a fact) from another film into this one, ONLY when the "
                       "artist asks (\"use the look from the baby film here\"): from = that film's id (memory.films), id = the entry (memory.read "
                       "film=<from>). Preferences are global already."),
        TR::obj({{QStringLiteral("from"), TR::str(QStringLiteral("the other film's id"))}, {QStringLiteral("id"), TR::str(QStringLiteral("entry id there"))}},
                {QStringLiteral("from"), QStringLiteral("id")}),
        [](const QJsonObject &args, const ToolContext &) -> QJsonObject {
            const QString from = args.value(QLatin1String("from")).toString();
            const QString id = args.value(QLatin1String("id")).toString();
            for (const QJsonValue &v : loadStore(filmPath(from), kFilmSchema).value(QLatin1String("entries")).toArray()) {
                QJsonObject e = v.toObject();
                if (e.value(QLatin1String("id")).toString() != id) {
                    continue;
                }
                if (e.value(QLatin1String("kind")).toString() == QLatin1String("made")) {
                    return TR::error(QStringLiteral("things made stay with their film"));
                }
                e.remove(QStringLiteral("id"));
                e.insert(QStringLiteral("source"), QStringLiteral("carried"));
                e.insert(QStringLiteral("carriedFrom"), QJsonObject{{QStringLiteral("film"), from}, {QStringLiteral("title"), filmTitle(from)}, {QStringLiteral("id"), id}});
                const QJsonObject r = note(e);
                return QJsonObject{{QStringLiteral("entry"), r}, {QStringLiteral("line"), QString(QStringLiteral("Brought over: ") + lineOf(r))}};
            }
            return TR::error(QStringLiteral("film %1 remembers nothing with id %2").arg(from, id));
        });

    add(QStringLiteral("memory.honour"), ToolSpec::Read, true,
        QStringLiteral("A look as the artist's preferences allow it (no added grain when they said so): look = a look dict (looks.py). Returns the "
                       "look to use and what was taken out. Look authoring and exports call it before offering or rendering a look."),
        TR::obj({{QStringLiteral("look"), TR::obj({}, {}, QStringLiteral("look dict"))}}, {QStringLiteral("look")}),
        [](const QJsonObject &args, const ToolContext &) -> QJsonObject {
            QStringList changed;
            const QJsonObject l = honourLook(args.value(QLatin1String("look")).toObject(), &changed);
            return QJsonObject{{QStringLiteral("look"), l}, {QStringLiteral("changed"), QJsonArray::fromStringList(changed)}, {QStringLiteral("exportDefaults"), exportDefaults()}};
        });

    add(QStringLiteral("memory.show"), ToolSpec::View, true,
        QStringLiteral("Show the artist what is remembered about this film and their preferences, each line with Forget and Change (\"what do you "
                       "remember?\", \"what do you know about this film?\")."),
        TR::obj(),
        [](const QJsonObject &, const ToolContext &) -> QJsonObject {
            // the remembered lines travel with the card, so it opens at its final height (README 2.10)
            const QString id = ChatController::self()->postCard(QStringLiteral("memory"), {{QStringLiteral("title"), QStringLiteral("What I remember about this film")},
                                                                                           {QStringLiteral("film"), currentFilm()},
                                                                                           {QStringLiteral("data"), readAll(currentFilm()).toVariantMap()}});
            return QJsonObject{{QStringLiteral("cardId"), id}};
        });
}

} // namespace

QString currentFilm()
{
    return ChatController::self() ? ChatController::self()->library().value(QStringLiteral("id")).toString() : QString();
}

QString filmPath(const QString &filmArg)
{
    const QString film = filmArg.isEmpty() ? currentFilm() : filmArg;
    QString root;
    if (ChatController::self() && film == currentFilm()) {
        root = ChatController::self()->library().value(QStringLiteral("root")).toString();
    } else if (!film.isEmpty()) {
        root = readJson(chatStore() + QLatin1Char('/') + safeId(film) + QStringLiteral(".json")).value(QLatin1String("library")).toObject().value(QLatin1String("root")).toString();
    }
    if (!root.isEmpty() && QFileInfo(root).isDir()) {
        return root + QStringLiteral("/film-memory.json");
    }
    return chatStore() + QStringLiteral("/memory/") + safeId(film) + QStringLiteral(".json");
}

QString artistPath()
{
    const QString env = qEnvironmentVariable("KDL_ARTIST_MEMORY");
    if (!env.isEmpty()) {
        return env;
    }
    // [integration] ONE store for the artist's preferences: artistprefs.py (looks.prefer, the photo-edits yes) writes here too
    if (!qEnvironmentVariable("KDL_ARTIST_PREFS").isEmpty()) {
        return qEnvironmentVariable("KDL_ARTIST_PREFS");
    }
    if (!qEnvironmentVariable("KDENLIVE_CHAT_STORE").isEmpty()) {
        return QFileInfo(chatStore()).absolutePath() + QStringLiteral("/artist-memory.json");
    }
    return QStandardPaths::writableLocation(QStandardPaths::AppDataLocation) + QStringLiteral("/artist-memory.json");
}

int revision()
{
    return g_revision;
}

/** [integration] a preference as the tools read it, whatever words the chat agent chose for it: the grain preference
 *  (key grain, or any key / text / words about grain) is kept as key "grain" with value "none" (no added grain) or
 *  "added"; free text alone ("no film grain", key other) is recognised the same way, so the look loader honours it */
static QJsonObject normalisePreference(QJsonObject e)
{
    const QString key = e.value(QLatin1String("key")).toString().trimmed().toLower();
    QString about = (key + QLatin1Char(' ') + e.value(QLatin1String("text")).toString() + QLatin1Char(' ') + e.value(QLatin1String("words")).toString()
                     + QLatin1Char(' ') + (e.value(QLatin1String("value")).isString() ? e.value(QLatin1String("value")).toString() : QString()))
                        .toLower();
    const bool grainKey = key == QLatin1String("grain") || key == QLatin1String("film_grain") || key == QLatin1String("no_added_grain") || key == QLatin1String("added_grain");
    if (!grainKey && !((key.isEmpty() || key == QLatin1String("other")) && about.contains(QLatin1String("grain")))) {
        return e;
    }
    const QJsonValue v = e.value(QLatin1String("value"));
    bool none;
    if (key == QLatin1String("no_added_grain")) {
        none = v.isBool() ? v.toBool() : true;
    } else if (v.isBool()) {
        none = !v.toBool();
    } else if (v.isDouble()) {
        none = v.toDouble() == 0;
    } else {
        static const QRegularExpression no(QStringLiteral("\\b(no|none|off|without|remove|removed|drop|stop|never|don't|do not|false|0)\\b"));
        static const QRegularExpression yes(QStringLiteral("\\b(back|bring|add|more|some|keep|welcome|true|on)\\b"));
        const QString val = v.toString().toLower();
        none = no.match(val).hasMatch() || (val.isEmpty() && no.match(about).hasMatch() && !yes.match(about).hasMatch());
        if (!none && val.isEmpty() && !yes.match(about).hasMatch()) {
            none = true; // a note about grain with no value: the artist's grain preference is that there be none
        }
    }
    e.insert(QStringLiteral("key"), QStringLiteral("grain"));
    e.insert(QStringLiteral("value"), none ? QStringLiteral("none") : QStringLiteral("added"));
    if (e.value(QLatin1String("text")).toString().isEmpty()) {
        e.insert(QStringLiteral("text"), none ? QStringLiteral("No added film grain") : QStringLiteral("Film grain is welcome"));
    }
    return e;
}

QJsonObject note(const QJsonObject &entryArg, const QString &filmArg)
{
    QJsonObject e = entryArg;
    const QString kind = e.value(QLatin1String("kind")).toString();
    const bool artist = kind == QLatin1String("preference");
    if (!artist && !filmKinds().contains(kind)) {
        return {{QStringLiteral("error"), QStringLiteral("unknown kind %1").arg(kind)}};
    }
    if (artist) {
        e = normalisePreference(e);
    }
    const QString film = filmArg.isEmpty() ? currentFilm() : filmArg;
    const QString path = artist ? artistPath() : filmPath(film);
    QJsonObject store = loadStore(path, artist ? kArtistSchema : kFilmSchema);
    QJsonArray entries = store.value(QLatin1String("entries")).toArray();
    const int n = store.value(QLatin1String("next")).toInt(1);
    const QString id = (artist ? QStringLiteral("p") : QStringLiteral("f")) + QString::number(n);
    store.insert(QStringLiteral("next"), n + 1);
    e.insert(QStringLiteral("id"), id);
    e.insert(QStringLiteral("at"), nowIso());
    if (!e.contains(QLatin1String("source"))) {
        e.insert(QStringLiteral("source"), artist || e.contains(QLatin1String("words")) ? QStringLiteral("said")
                                           : kind == QLatin1String("made")             ? QStringLiteral("made")
                                           : kind == QLatin1String("fact")             ? QStringLiteral("measured")
                                                                                        : QStringLiteral("noted"));
    }
    if (kind == QLatin1String("made")) {
        const QString p = e.value(QLatin1String("path")).toString();
        const QFileInfo fi(p);
        if (p.isEmpty() || !fi.isFile()) {
            return {{QStringLiteral("error"), QStringLiteral("nothing made at %1").arg(p)}};
        }
        if (const QString pr = protectedReason(p); !pr.isEmpty()) {
            return {{QStringLiteral("error"), pr}};
        }
        e.insert(QStringLiteral("path"), fi.absoluteFilePath());
        e.insert(QStringLiteral("bytes"), double(fi.size()));
        e.insert(QStringLiteral("mtime"), double(fi.lastModified().toSecsSinceEpoch()));
        if (e.value(QLatin1String("text")).toString().isEmpty()) {
            e.insert(QStringLiteral("text"), QString(e.value(QLatin1String("what")).toString(QStringLiteral("made")) + QLatin1Char(' ') + e.value(QLatin1String("subject")).toString()));
        }
    }
    if (artist && e.value(QLatin1String("text")).toString().isEmpty()) {
        e.insert(QStringLiteral("text"), prefWords().value(e.value(QLatin1String("key")).toString()));
    }
    // what the new entry replaces
    for (int i = 0; i < entries.size(); ++i) {
        QJsonObject o = entries.at(i).toObject();
        if (o.value(QLatin1String("kind")).toString() != kind || o.contains(QLatin1String("replacedBy")) || o.contains(QLatin1String("supersededBy"))) {
            continue;
        }
        bool changed = false;
        if (artist && o.value(QLatin1String("key")) == e.value(QLatin1String("key")) && e.value(QLatin1String("key")).toString() != QLatin1String("other")) {
            o.insert(QStringLiteral("replacedBy"), id);
            changed = true;
        }
        if (kind == QLatin1String("look") && e.value(QLatin1String("inUse")).toBool() && o.value(QLatin1String("shoot")) == e.value(QLatin1String("shoot"))
            && o.value(QLatin1String("inUse")).toBool()) {
            o.insert(QStringLiteral("inUse"), false);
            changed = true;
        }
        if (kind == QLatin1String("look") && o.value(QLatin1String("look")) == e.value(QLatin1String("look")) && o.value(QLatin1String("shoot")) == e.value(QLatin1String("shoot"))
            && o.value(QLatin1String("version")) == e.value(QLatin1String("version"))) {
            // the same look again: one line, the newest verdict wins, an older verdict stays in the record
            if (e.value(QLatin1String("verdict")).toString().isEmpty() && !o.value(QLatin1String("verdict")).toString().isEmpty()) {
                e.insert(QStringLiteral("verdict"), o.value(QLatin1String("verdict")));
            }
            // [integration] trying a look again (a comparison) does not take it out of use
            if (!e.contains(QLatin1String("inUse")) && o.value(QLatin1String("inUse")).toBool()) {
                e.insert(QStringLiteral("inUse"), true);
            }
            o.insert(QStringLiteral("replacedBy"), id);
            changed = true;
        }
        if (kind == QLatin1String("made") && !e.value(QLatin1String("subject")).toString().isEmpty() && o.value(QLatin1String("what")) == e.value(QLatin1String("what"))
            && o.value(QLatin1String("subject")) == e.value(QLatin1String("subject")) && o.value(QLatin1String("path")) != e.value(QLatin1String("path"))) {
            o.insert(QStringLiteral("supersededBy"), id);
            changed = true;
        }
        if (changed) {
            entries.replace(i, o);
        }
    }
    entries.append(e);
    store.insert(QStringLiteral("entries"), entries);
    if (!artist) {
        store.insert(QStringLiteral("film"), QJsonObject{{QStringLiteral("id"), film}, {QStringLiteral("title"), filmTitle(film)}});
    }
    store.insert(QStringLiteral("updated"), nowIso());
    if (!writeJson(path, store)) {
        return {{QStringLiteral("error"), QStringLiteral("could not keep it")}};
    }
    touched();
    return e;
}

void lookUsed(const QString &look, const QString &shoot, const QString &words)
{
    if (look.isEmpty()) {
        return;
    }
    QJsonObject e{{QStringLiteral("kind"), QStringLiteral("look")}, {QStringLiteral("look"), look}, {QStringLiteral("inUse"), true}, {QStringLiteral("source"), QStringLiteral("used")}};
    if (!shoot.isEmpty()) {
        e.insert(QStringLiteral("shoot"), shoot);
    }
    if (!words.isEmpty()) {
        e.insert(QStringLiteral("words"), words);
    }
    // already the one in use: nothing new to remember
    for (const QJsonValue &v : active(loadStore(filmPath(), kFilmSchema).value(QLatin1String("entries")).toArray(), QStringLiteral("look"))) {
        const QJsonObject o = v.toObject();
        if (o.value(QLatin1String("look")).toString() == look && o.value(QLatin1String("shoot")).toString() == shoot && o.value(QLatin1String("inUse")).toBool()) {
            return;
        }
    }
    note(e);
}

void madeThing(const QString &what, const QString &path, const QJsonObject &details)
{
    QJsonObject e = details;
    e.insert(QStringLiteral("kind"), QStringLiteral("made"));
    e.insert(QStringLiteral("what"), what);
    e.insert(QStringLiteral("path"), path);
    note(e);
}

QJsonValue preference(const QString &key)
{
    for (const QJsonValue &v : active(loadStore(artistPath(), kArtistSchema).value(QLatin1String("entries")).toArray(), QStringLiteral("preference"))) {
        if (v.toObject().value(QLatin1String("key")).toString() == key) {
            return v.toObject().value(QLatin1String("value"));
        }
    }
    return QJsonValue(QJsonValue::Undefined);
}

QJsonObject honourLook(const QJsonObject &lookArg, QStringList *changed)
{
    QJsonObject look = lookArg;
    const QJsonValue grain = preference(QStringLiteral("grain"));
    const bool noGrain = !grain.isUndefined() && (grain.isBool() ? !grain.toBool() : (grain.toDouble(1) == 0 || grain.toString() == QLatin1String("none") || grain.toString() == QLatin1String("off")));
    if (noGrain) {
        QJsonObject sp = look.value(QLatin1String("spatial")).toObject();
        if (sp.contains(QLatin1String("grain"))) {
            sp.remove(QStringLiteral("grain"));
            if (sp.isEmpty()) {
                look.remove(QStringLiteral("spatial"));
            } else {
                look.insert(QStringLiteral("spatial"), sp);
            }
            if (changed) {
                *changed << QStringLiteral("grain");
            }
        }
    }
    return look;
}

QJsonObject exportDefaults()
{
    QJsonObject d;
    for (const char *k : {"encode", "export_scope", "sound"}) {
        const QJsonValue v = preference(QLatin1String(k));
        if (!v.isUndefined()) {
            d.insert(QLatin1String(k), v);
        }
    }
    return d;
}

QString digest(int maxChars, const QString &filmArg)
{
    const QString film = filmArg.isEmpty() ? currentFilm() : filmArg;
    const QJsonObject all = readAll(film);
    // newest first inside each part; parts in the order an agent needs them
    auto newest = [&](const QString &kind, int keep) {
        QJsonArray a = all.value(kind).toArray();
        QStringList out;
        for (int i = a.size() - 1; i >= 0 && out.size() < keep; --i) {
            const QJsonObject e = a.at(i).toObject();
            if (kind == QLatin1String("made") && e.contains(QLatin1String("supersededBy"))) {
                continue;
            }
            QString l = e.value(QLatin1String("line")).toString();
            if (kind == QLatin1String("preference") || kind == QLatin1String("decision") || kind == QLatin1String("look")) {
                const QString w = e.value(QLatin1String("words")).toString();
                if (!w.isEmpty() && kind != QLatin1String("look")) {
                    l += QStringLiteral(" (said %1: “%2”)").arg(day(e.value(QLatin1String("at")).toString()), w.left(80));
                } else {
                    l += QStringLiteral(" (%1)").arg(day(e.value(QLatin1String("at")).toString()));
                }
            }
            if (kind == QLatin1String("made")) {
                const QJsonObject s = e.value(QLatin1String("settings")).toObject();
                if (!e.value(QLatin1String("look")).toString().isEmpty()) {
                    l += QStringLiteral(" · look ") + e.value(QLatin1String("look")).toString();
                }
                if (!s.isEmpty()) {
                    l += QStringLiteral(" · settings ") + QString::fromUtf8(QJsonDocument(s).toJson(QJsonDocument::Compact)).left(120);
                }
                l += QStringLiteral(" · at ") + e.value(QLatin1String("path")).toString();
            }
            if (kind == QLatin1String("look") && !e.value(QLatin1String("shoot")).toString().isEmpty()) {
                l = e.value(QLatin1String("shoot")).toString() + QStringLiteral(": ") + l;
            }
            out << QStringLiteral("- [%1] ").arg(e.value(QLatin1String("id")).toString()) + l;
        }
        return out;
    };
    struct Part
    {
        QString head;
        QStringList lines;
    };
    const QStringList kinds{QStringLiteral("preference"), QStringLiteral("shoot"), QStringLiteral("look"), QStringLiteral("open"),
                            QStringLiteral("decision"), QStringLiteral("base"), QStringLiteral("made"), QStringLiteral("fact")};
    const QList<Part> parts{{QStringLiteral("The artist's preferences (honour them without asking):"), newest(QStringLiteral("preference"), 8)},
                            {QStringLiteral("Shoots:"), newest(QStringLiteral("shoot"), 6)},
                            {QStringLiteral("Looks (in use and tried, with the artist's verdicts):"), newest(QStringLiteral("look"), 8)},
                            {QStringLiteral("Still open:"), newest(QStringLiteral("open"), 4)},
                            {QStringLiteral("Decisions:"), newest(QStringLiteral("decision"), 6)},
                            {QStringLiteral("Technical base:"), newest(QStringLiteral("base"), 4)},
                            {QStringLiteral("Made (newest, not replaced):"), newest(QStringLiteral("made"), 4)},
                            {QStringLiteral("Measured:"), newest(QStringLiteral("fact"), 4)}};
    const QString title = all.value(QLatin1String("film")).toObject().value(QLatin1String("title")).toString();
    QString head = QStringLiteral("<film_memory film=\"%1\">").arg(title.isEmpty() ? QStringLiteral("this film") : title);
    const QString tail = QStringLiteral("</film_memory>");
    QStringList out{head};
    int used = head.size() + tail.size() + 2;
    int dropped = 0;
    // round-robin by priority: the first lines of every part come before the later lines of any part
    QList<int> taken(parts.size(), 0);
    QList<bool> headed(parts.size(), false);
    QList<QStringList> body(parts.size());
    for (int round = 0; round < 8; ++round) {
        for (int p = 0; p < parts.size(); ++p) {
            if (round >= parts.at(p).lines.size()) {
                continue;
            }
            QString l = parts.at(p).lines.at(round).left(260);
            const int cost = l.size() + 1 + (headed.at(p) ? 0 : parts.at(p).head.size() + 1);
            if (used + cost > maxChars - 40) {
                ++dropped;
                continue;
            }
            used += cost;
            headed[p] = true;
            body[p] << l;
            ++taken[p];
        }
    }
    bool any = false;
    for (int p = 0; p < parts.size(); ++p) {
        if (!body.at(p).isEmpty()) {
            out << parts.at(p).head << body.at(p);
            any = true;
        }
    }
    if (!any) {
        out << QStringLiteral("Nothing remembered yet.");
    }
    // everything remembered that the digest does not show (parts beyond their newest lines included)
    dropped = 0;
    for (int p = 0; p < parts.size(); ++p) {
        int total = 0;
        for (const QJsonValue &v : all.value(kinds.at(p)).toArray()) {
            total += !(kinds.at(p) == QLatin1String("made") && v.toObject().contains(QLatin1String("supersededBy")));
        }
        dropped += qMax(0, total - int(body.at(p).size()));
    }
    if (dropped) {
        out << QStringLiteral("(%1 more: memory.read)").arg(dropped);
    }
    out << tail;
    QString d = out.join(QLatin1Char('\n'));
    if (d.size() > maxChars) {
        d = d.left(maxChars - tail.size() - 1) + QLatin1Char('\n') + tail;
    }
    return d;
}

void init()
{
    static bool done = false;
    if (done) {
        return;
    }
    done = true;
    // the colour engine (agentic/autoedit/filmmemory.py) honours the same preferences
    qputenv("KDL_ARTIST_MEMORY", artistPath().toUtf8());
    registerTools();
}

} // namespace FilmMemory
