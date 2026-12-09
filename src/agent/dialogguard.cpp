/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/

#include "dialogguard.h"
#include "chatcontroller.h"
#include "chatdock.h"
#include "keepsafe.h"
#include "toolregistry.h"
#include "tracerecorder.h"

#include "core.h"
#include "kdenlivesettings.h"
#include "mainwindow.h"
#include "monitor/monitor.h"

#include <KConfigGroup>
#include <KMessageBox>
#include <KSharedConfig>

#include <QAbstractButton>
#include <QApplication>
#include <QDialog>
#include <QDialogButtonBox>
#include <QFileDialog>
#include <QJsonDocument>
#include <QKeyEvent>
#include <QLabel>
#include <QListWidget>
#include <QMouseEvent>
#include <QProgressDialog>
#include <QRegularExpression>
#include <QTextBrowser>
#include <QTimer>

namespace {
DialogGuard *s_self = nullptr;

QString modeName(DialogGuard::Mode m)
{
    switch (m) {
    case DialogGuard::Mode::Answer:
        return QStringLiteral("answer");
    case DialogGuard::Mode::Drop:
        return QStringLiteral("drop");
    case DialogGuard::Mode::Tell:
        return QStringLiteral("tell");
    case DialogGuard::Mode::Ask:
        return QStringLiteral("ask");
    }
    return QString();
}

QString answerName(DialogGuard::Answer a)
{
    switch (a) {
    case DialogGuard::Answer::Primary:
        return QStringLiteral("primary");
    case DialogGuard::Answer::Secondary:
        return QStringLiteral("secondary");
    case DialogGuard::Answer::Cancel:
        return QStringLiteral("cancel");
    case DialogGuard::Answer::Ok:
        return QStringLiteral("ok");
    }
    return QString();
}

QString normalise(QString text)
{
    static const QRegularExpression br(QStringLiteral("<br\\s*/?>"), QRegularExpression::CaseInsensitiveOption);
    static const QRegularExpression tags(QStringLiteral("<[^>]+>"));
    static const QRegularExpression space(QStringLiteral("\\s+"));
    text.replace(br, QStringLiteral(" "));
    text.remove(tags);
    text.replace(QStringLiteral("&nbsp;"), QStringLiteral(" "));
    text.replace(QStringLiteral("&quot;"), QStringLiteral("\""));
    text.replace(QStringLiteral("&amp;"), QStringLiteral("&"));
    text.replace(QStringLiteral("&lt;"), QStringLiteral("<"));
    text.replace(QStringLiteral("&gt;"), QStringLiteral(">"));
    return text.replace(space, QStringLiteral(" ")).trimmed();
}
/** what holds the editor, in film words (VOCABULARY.md) */
QString waitWords(const QString &tool)
{
    if (tool.startsWith(QLatin1String("library.import")) || tool.startsWith(QLatin1String("library.ingest"))) {
        return QStringLiteral("your footage to finish arriving");
    }
    if (tool == QLatin1String("sequence.append") || tool == QLatin1String("sequence.insert")) {
        return QStringLiteral("the shots to go into the cut");
    }
    if (tool == QLatin1String("project.open") || tool == QLatin1String("library.open_document") || tool == QLatin1String("project.create")) {
        return QStringLiteral("the scene to open");
    }
    if (tool.startsWith(QLatin1String("proposal."))) {
        return QStringLiteral("the version to be ready");
    }
    if (tool.startsWith(QLatin1String("grade."))) {
        return QStringLiteral("the look to be ready");
    }
    if (tool.startsWith(QLatin1String("audio."))) {
        return QStringLiteral("the levels to be set");
    }
    if (tool.startsWith(QLatin1String("film."))) {
        return QStringLiteral("the film to be kept safe");
    }
    return QStringLiteral("the editor's last step");
}

/** what the artist asked for, in film words */
QString doWords(const QString &tool)
{
    if (tool.startsWith(QLatin1String("grade."))) {
        return QStringLiteral("your change to the look");
    }
    if (tool.startsWith(QLatin1String("audio."))) {
        return QStringLiteral("your change to the levels");
    }
    if (tool.startsWith(QLatin1String("sequence.")) || tool.startsWith(QLatin1String("trim."))) {
        return QStringLiteral("your change to the cut");
    }
    if (tool.startsWith(QLatin1String("monitor."))) {
        return QStringLiteral("the picture you asked for");
    }
    if (tool.startsWith(QLatin1String("proposal."))) {
        return QStringLiteral("your choice of version");
    }
    return QStringLiteral("what you asked for");
}
} // namespace

DialogGuard *DialogGuard::self()
{
    if (!s_self) {
        s_self = new DialogGuard(qApp);
    }
    return s_self;
}

DialogGuard::DialogGuard(QObject *parent)
    : QObject(parent)
{
    m_clock.start();
    buildPolicies();
}

// ---- the policy table ----------------------------------------------------------------------------------------------
// One row per reachable dialog of the sweep (_notes/flow/dialogs.md, 4a to 4f). The pattern matches the English source
// string with tags stripped; a row whose pattern starts with "class:" matches the dialog's class instead. The answer is
// the branch the sweep calls always safe; "why" says why. Tell rows say one line afterwards; Ask rows take the safe
// branch at once and ask at a pause whether to take the other.
void DialogGuard::buildPolicies()
{
    auto row = [this](const QString &id, const QString &source, const QString &pattern, Mode mode, Answer answer, const QString &why,
                      const QString &line = QString()) -> Policy & {
        Policy p;
        p.id = id;
        p.source = source;
        p.pattern = pattern;
        p.mode = mode;
        p.answer = answer;
        p.why = why;
        p.line = line;
        m_policies.append(p);
        return m_policies.last();
    };
    auto sample = [](Policy &p, const QString &kind, const QString &text, const QString &primary = QString(), const QString &secondary = QString(),
                     const QString &title = QString()) {
        p.sampleKind = kind;
        p.sampleText = text;
        p.samplePrimary = primary;
        p.sampleSecondary = secondary;
        p.sampleTitle = title;
    };
    using M = Mode;
    using A = Answer;

    // 4a start-up and crash
    sample(row(QStringLiteral("gpu-after-crash"), QStringLiteral("core.cpp:182"), QStringLiteral("crashed on last startup\\..*disable experimental GPU processing"),
               M::Drop, A::Primary, QStringLiteral("GPU processing is not used on this Mac; turning it off changes nothing in the film")),
           QStringLiteral("question"), QStringLiteral("Kdenlive crashed on last startup.\nDo you want to disable experimental GPU processing (Movit) ?"),
           QStringLiteral("Disable GPU processing"), QStringLiteral("Continue"));
    {
        Policy &p = row(QStringLiteral("autosave-recover"), QStringLiteral("projectmanager.cpp:817"),
                        QStringLiteral("Auto-saved file exists\\. Do you want to recover now"), M::Tell, A::Primary,
                        QStringLiteral("recovering opens the newest state of the work; the film on disk is untouched until it is kept again"),
                        QStringLiteral("The editor closed unexpectedly last time. I brought back your latest work."));
        sample(p, QStringLiteral("question"), QStringLiteral("Auto-saved file exists. Do you want to recover now?"), QStringLiteral("Recover"),
               QStringLiteral("Do not recover"), QStringLiteral("File Recovery"));
    }
    sample(row(QStringLiteral("open-elsewhere"), QStringLiteral("projectmanager.cpp:2701"),
               QStringLiteral("seems to be already opened in another Kdenlive session"), M::Tell, A::Cancel,
               QStringLiteral("never open a film twice: \"Open Anyway\" can lose work; Cancel leaves both untouched"),
               QStringLiteral("This film is open in another window of the editor, so I left it there. Nothing changed.")),
           QStringLiteral("warningContinue"),
           QStringLiteral("The project <b>\"film.kdenlive\"</b> seems to be already opened in another Kdenlive session.<br><br>Opening it in two sessions can cause data loss."),
           QStringLiteral("Open Anyway"), QString(), QStringLiteral("Project Already Opened"));
    sample(row(QStringLiteral("default-profile-invalid"), QStringLiteral("core.cpp:462"),
               QStringLiteral("default profile of Kdenlive is not set or invalid|The given profile is invalid"), M::Drop, A::Ok,
               QStringLiteral("information only; the assistant sets every film's frame shape itself")),
           QStringLiteral("information"), QStringLiteral("The default profile of Kdenlive is not set or invalid, press OK to set it to a correct value."));

    // 4b opening and switching
    {
        Policy &p = row(QStringLiteral("save-changes"), QStringLiteral("projectmanager.cpp:446, :1944"),
                        QStringLiteral("^Save changes to document\\?|has been changed\\.? ?Do you want to save your changes"), M::Drop, A::Primary,
                        QStringLiteral("saving keeps the artist's work; a snapshot of the previous state is kept first, so nothing is lost either way"));
        p.snapshotFirst = true;
        sample(p, QStringLiteral("warningCancel"), QStringLiteral("The project <b>\"film.kdenlive\"</b> has been changed.\nDo you want to save your changes?"),
               QStringLiteral("Save"), QStringLiteral("Don't Save"));
    }
    sample(row(QStringLiteral("file-missing"), QStringLiteral("projectmanager.cpp:857"), QStringLiteral("^File .* does not exist$"), M::Tell, A::Ok,
               QStringLiteral("information only"), QStringLiteral("I can't find that film any more. Nothing else changed.")),
           QStringLiteral("sorry"), QStringLiteral("File /nowhere/film.kdenlive does not exist"));
    {
        Policy &p = row(QStringLiteral("film-damaged"), QStringLiteral("projectmanager.cpp:962"),
                        QStringLiteral("Cannot open the project file\\. Error:.*open a backup file"), M::Ask, A::Secondary,
                        QStringLiteral("\"Recover\" repairs the film in place and loses nothing; going back to an older copy is the artist's call"),
                        QStringLiteral("The film was damaged and I repaired it. Go back to the last copy I kept safe instead?"));
        p.choices = QJsonArray{QJsonObject{{QStringLiteral("label"), QStringLiteral("Keep the repaired film")}},
                               QJsonObject{{QStringLiteral("label"), QStringLiteral("Go back to the last kept copy")},
                                           {QStringLiteral("tool"), QStringLiteral("film.go_back")},
                                           {QStringLiteral("args"), QJsonObject{{QStringLiteral("which"), QStringLiteral("latest")}}}}};
        sample(p, QStringLiteral("warningCancel"), QStringLiteral("Cannot open the project file. Error:\nunexpected end of file\nDo you want to open a backup file?"),
               QStringLiteral("Open Backup"), QStringLiteral("Recover"), QStringLiteral("Error opening file"));
    }
    sample(row(QStringLiteral("film-unrepairable"), QStringLiteral("projectmanager.cpp:977"), QStringLiteral("^Could not recover corrupted file"), M::Tell, A::Ok,
               QStringLiteral("information only"), QStringLiteral("I couldn't repair the film. The copies I kept safe are untouched.")),
           QStringLiteral("error"), QStringLiteral("Could not recover corrupted file."));
    sample(row(QStringLiteral("backup-unopenable"), QStringLiteral("projectmanager.cpp:982"), QStringLiteral("^Could not open the backup project file"), M::Tell,
               A::Ok, QStringLiteral("information only"), QStringLiteral("That older copy of the film could not be opened. Your film is unchanged.")),
           QStringLiteral("error"), QStringLiteral("Could not open the backup project file."));
    {
        Policy &p = row(QStringLiteral("missing-footage"), QStringLiteral("documentchecker.cpp:140"), QStringLiteral("class:DCResolveDialog"), M::Tell, A::Ok,
                        QStringLiteral("accepting keeps every missing shot as a placeholder; nothing is removed and the shot comes back when its drive does"),
                        QStringLiteral("Some shots are on a drive that isn't connected. They show as grey frames for now; nothing was removed."));
        p.scriptable = false;
    }
    sample(row(QStringLiteral("temp-folder"), QStringLiteral("documentchecker.cpp:254, :261, :282"),
               QStringLiteral("temporary folder was missing and now recreated|^Could not access folder"), M::Drop, A::Ok, QStringLiteral("housekeeping only")),
           QStringLiteral("information"), QStringLiteral("Project's temporary folder was missing and now recreated at:\n/tmp/cache"));
    sample(row(QStringLiteral("folder-not-writable"), QStringLiteral("kdenlivedoc.cpp:298, :301"),
               QStringLiteral("project directory .* is not writable|Document project folder: .* is invalid"), M::Drop, A::Ok, QStringLiteral("housekeeping only")),
           QStringLiteral("information"), QStringLiteral("The project directory /tmp/x, is not writable. Using default /tmp/y."));
    // [firstrun] opening an older or changed film file makes a backup copy and says so in a window (seen on a start
    // from a stock profile that reopened its last project; prevented at the source in seedSettings, answered here)
    sample(row(QStringLiteral("backup-made"), QStringLiteral("kdenlivedoc.cpp:776, :781; bin.cpp:2671, :3479"),
               QStringLiteral("(was modified by Kdenlive|was upgraded to the latest Kdenlive document version)\\..*a backup copy called .* was created"), M::Drop, A::Ok,
               QStringLiteral("information only; the original is kept as the backup and the keeping takes its own snapshot")),
           QStringLiteral("information"),
           QStringLiteral("Your project file was modified by Kdenlive.\nTo make sure you do not lose data, a backup copy called /tmp/x_backup0.kdenlive was created."));
    sample(row(QStringLiteral("upgrade-no-backup"), QStringLiteral("kdenlivedoc.cpp:786"),
               QStringLiteral("upgraded to the latest Kdenlive document version, but it was not possible to create the backup copy"), M::Drop, A::Ok,
               QStringLiteral("information only; the keeping takes its own snapshot")),
           QStringLiteral("information"),
           QStringLiteral("Your project file was upgraded to the latest Kdenlive document version, but it was not possible to create the backup copy /tmp/x."));
    sample(row(QStringLiteral("proxy-profile"), QStringLiteral("kdenlivedoc.cpp:1983"),
               QStringLiteral("contains an unknown proxy profile|suspicious proxy parameters"), M::Drop, A::Primary,
               QStringLiteral("Continue discards the foreign proxy settings (the safe branch); only new smooth-playback copies are affected")),
           QStringLiteral("warningContinue"), QStringLiteral("Project file film.kdenlive contains an unknown proxy profile, it will be discarded and replaced by default."),
           QStringLiteral("Continue"));
    sample(row(QStringLiteral("odd-framerate"), QStringLiteral("kdenlivedoc.cpp:2103, :2116"),
               QStringLiteral("uses a non standard framerate|video profile is corrupted"), M::Drop, A::Ok,
               QStringLiteral("information only; the assistant sets the frame rate from the camera")),
           QStringLiteral("information"), QStringLiteral("The project uses a non standard framerate (23.97), and the result may be off."));
    sample(row(QStringLiteral("version-unreadable"), QStringLiteral("documentvalidator.cpp:126"),
               QStringLiteral("^Version of the project file cannot be read"), M::Drop, A::Ok, QStringLiteral("information; the editor opens it nonetheless")),
           QStringLiteral("error"), QStringLiteral("Version of the project file cannot be read.\nAttempting to open nonetheless."));
    sample(row(QStringLiteral("version-unsupported"), QStringLiteral("documentvalidator.cpp:222, :233"),
               QStringLiteral("^This project (is|type is) unsupported"), M::Tell, A::Ok, QStringLiteral("information only"),
               QStringLiteral("That film was made with a newer or much older editor, so I couldn't open it. Nothing changed.")),
           QStringLiteral("error"), QStringLiteral("This project type is unsupported (version 0.7) and cannot be loaded."));
    sample(row(QStringLiteral("text-points"), QStringLiteral("documentvalidator.cpp:800"),
               QStringLiteral("text clips were saved with size in points"), M::Drop, A::Primary,
               QStringLiteral("converting keeps titles looking the same on this display")),
           QStringLiteral("warningTwo"),
           QStringLiteral("Some of your text clips were saved with size in points, which means different sizes on different displays. Do you want to convert them to pixel size?"),
           QStringLiteral("Convert"), QStringLiteral("Cancel"));
    {
        Policy &p = row(QStringLiteral("gpu-effects"), QStringLiteral("documentvalidator.cpp:2586"), QStringLiteral("project file uses some GPU effects"), M::Tell,
                        A::Secondary, QStringLiteral("Cancel opens nothing and loses nothing; converting may drop effects, which is the artist's call"),
                        // [review] a notice, not a question with no "yes": converting can lose effects and is never done for the artist
                        QStringLiteral("That film uses effects this Mac can't play, so I left it closed. Nothing in it changed."));
        sample(p, QStringLiteral("question"),
               QStringLiteral("The project file uses some GPU effects. GPU acceleration is not currently enabled.\nDo you want to convert the project to a non-GPU version?\nThis might result in data loss."),
               QStringLiteral("Convert"), QStringLiteral("Cancel"), QStringLiteral("GPU Effects"));
    }
    sample(row(QStringLiteral("effects-imported"), QStringLiteral("kdenlivedoc.cpp:1416"), QStringLiteral("following effects were imported from the project"), M::Drop,
               A::Ok, QStringLiteral("information only")),
           QStringLiteral("information"), QStringLiteral("The following effects were imported from the project:"));
    sample(row(QStringLiteral("subtitle-overwrite"), QStringLiteral("subtitlemodel.cpp:1262, documentvalidator.cpp:1355"),
               QStringLiteral("^File .*\\.(srt|ass) already exists\\. Do you want to overwrite it"), M::Drop, A::Secondary,
               QStringLiteral("never overwrite: keeping both loses nothing")),
           QStringLiteral("question"), QStringLiteral("File /tmp/film.srt already exists.\nDo you want to overwrite it?"), QStringLiteral("Overwrite"),
           QStringLiteral("Cancel"));

    // 4c saving
    sample(row(QStringLiteral("backup-copy"), QStringLiteral("kdenlivedoc.cpp:1507, :1524"), QStringLiteral("^Cannot create backup copy"), M::Drop, A::Ok,
               QStringLiteral("prevented at the source (folder created, unique names); a failed housekeeping copy is a trace warning")),
           QStringLiteral("information"), QStringLiteral("Cannot create backup copy:\n/tmp/.backup/film-1-2026-12-05-10-00.kdenlive"));
    sample(row(QStringLiteral("cannot-write"), QStringLiteral("kdenlivedoc.cpp:620, :757, :798"), QStringLiteral("^Cannot write to file"), M::Tell, A::Ok,
               QStringLiteral("the work stays in the editor; keeping tries again"),
               QStringLiteral("I couldn't keep the film safe just now. Your work is still here while the editor is open, and I'll try again.")),
           QStringLiteral("error"), QStringLiteral("Cannot write to file /tmp/film.kdenlive, scene list is corrupted."));
    sample(row(QStringLiteral("save-as-location"), QStringLiteral("projectmanager.cpp:631"), QStringLiteral("location of the project file changed"), M::Drop,
               A::Primary, QStringLiteral("moving the preview copies along with the film keeps playback smooth")),
           QStringLiteral("warningContinue"), QStringLiteral("The location of the project file changed. You selected to use the location of the project file to save temporary files."),
           QStringLiteral("Continue"));
    sample(row(QStringLiteral("invalid-document-id"), QStringLiteral("projectmanager.cpp:640, :652"),
               QStringLiteral("invalid document id|target directory already exists"), M::Drop, A::Ok, QStringLiteral("housekeeping only")),
           QStringLiteral("sorry"), QStringLiteral("Cannot perform operation, invalid document id: 0"));

    // 4d footage
    sample(row(QStringLiteral("removable-device"), QStringLiteral("clipcreator.cpp:598"), QStringLiteral("is on a removable device"), M::Drop, A::Primary,
               QStringLiteral("the footage is added; it stays where it is and is never moved (the filmmaker's default)")),
           QStringLiteral("warningContinue"), QStringLiteral("Clip <b>/Volumes/CARD/C0001.MP4</b><br /> is on a removable device. Would you like to add it anyways?"),
           QStringLiteral("Continue"));
    sample(row(QStringLiteral("duplicate-import"), QStringLiteral("clipcreator.cpp:450"), QStringLiteral("already inserted in the project\\. Do you want to duplicate"),
               M::Drop, A::Secondary, QStringLiteral("the shots are already in the film; adding them twice helps nothing (Cancel is the second action here)")),
           QStringLiteral("warningTwo"), QStringLiteral("The following clips are already inserted in the project. Do you want to duplicate them?"),
           QStringLiteral("Duplicate"), QStringLiteral("Cancel"));
    sample(row(QStringLiteral("film-in-itself"), QStringLiteral("clipcreator.cpp:280"), QStringLiteral("cannot add a project inside itself"), M::Drop, A::Ok,
               QStringLiteral("the drop is ignored")),
           QStringLiteral("sorry"), QStringLiteral("You cannot add a project inside itself."));
    sample(row(QStringLiteral("default-profile-change"), QStringLiteral("kdenlivedoc.cpp:2256"), QStringLiteral("Do you want to change default profile for future projects"),
               M::Drop, A::Cancel, QStringLiteral("\"Ask me later\" changes nothing; the assistant sets each film's frame shape from the camera")),
           QStringLiteral("questionCancel"),
           QStringLiteral("Your default project profile is HD 1080p 25 fps, but your clip's profile (C0001) is UHD 2160p 23.98 fps.\nDo you want to change default profile for future projects?"),
           QStringLiteral("Change default"), QStringLiteral("Keep current default"), QStringLiteral("Change default project profile"));
    sample(row(QStringLiteral("no-profile"), QStringLiteral("kdenlivedoc.cpp:2294"), QStringLiteral("^No profile found for your clip"), M::Drop, A::Cancel,
               QStringLiteral("Cancel changes nothing; the assistant sets the frame shape with its own tool")),
           QStringLiteral("warningContinue"), QStringLiteral("No profile found for your clip C0001.\nCreate and switch to new profile (3840x1606, 23.98fps)?"),
           QStringLiteral("Continue"));
    {
        Policy &p = row(QStringLiteral("transcode-seek"), QStringLiteral("bin.cpp:6945"), QStringLiteral("class:TranscodeSeek"), M::Tell, A::Ok,
                        QStringLiteral("an edit-friendly copy is made beside the original in the background; the original is untouched"),
                        QStringLiteral("One shot was hard to play smoothly, so I'm making an easier copy of it. The original stays as it is."));
        p.scriptable = false;
    }
    sample(row(QStringLiteral("tiny-image"), QStringLiteral("projectclip.cpp:631"), QStringLiteral("^Image dimension smaller than 8 pixels"), M::Drop, A::Ok,
               QStringLiteral("the stray file is skipped")),
           QStringLiteral("sorry"), QStringLiteral("Image dimension smaller than 8 pixels.\nThis is not correctly supported by our video framework."));
    sample(row(QStringLiteral("proxy-alpha"), QStringLiteral("kdenlivedoc.cpp:1686"), QStringLiteral("alpha channel\\. ?Proxy clips are not intended"), M::Drop,
               A::Secondary, QStringLiteral("smooth-playback copies only for shots without transparency: what the warning recommends")),
           QStringLiteral("warningCancel"), QStringLiteral("You have 2 clips with an alpha channel. Proxy clips are not intended for compositing or color grading."),
           QStringLiteral("Proxy all clips"), QStringLiteral("Proxy clips without alpha only"));

    // 4e editing
    {
        // a creative choice: the timing of the other cuts that use this scene. After the artist's own trim it is theirs to
        // answer; after the assistant's, the other cuts keep their length and one line says so
        Policy &p = row(QStringLiteral("sequence-shortened"), QStringLiteral("timelinetabs.cpp:193"),
                        QStringLiteral("was shortened\\. ?Resize all instances in other timelines"),
                        // [review] rule 1: changing the timing of OTHER cuts is never done for the artist; they keep their length
                        M::Tell, A::Secondary, QStringLiteral("not resizing changes no other cut; the editor keeps their current length"),
                        QStringLiteral("The scene got shorter. The other cuts that use it keep their length for now."));
        p.artistChoice = true;
        sample(p,
           QStringLiteral("question"),
               QStringLiteral("The timeline sequence <b>Scene</b> was shortened.<br/>Resize all instances in other timelines ?<br>Not resizing will temporarily keep the current duration in all other sequences."),
               QStringLiteral("Resize"), QStringLiteral("Don't Resize"));
    }
    {
        // a creative choice: which shots of the cut are replaced (the artist's own replace shows it to them)
        Policy &p = row(QStringLiteral("replace-clip"), QStringLiteral("timelinecontroller.cpp:4770"), QStringLiteral("^Replace .* clips? with .*\\?$"), M::Drop,
                        A::Primary, QStringLiteral("replacing is undoable, and the artist or the assistant asked for it"));
        p.artistChoice = true;
        sample(p,
               QStringLiteral("question"), QStringLiteral("Replace <b>2</b> clips with <b>Shot</b>?"), QStringLiteral("Replace Clip"), QStringLiteral("Cancel"),
               QStringLiteral("Replace Clip"));
    }
    sample(row(QStringLiteral("subtitle-filter"), QStringLiteral("timelinecontroller.cpp:5974-6018"), QStringLiteral("avfilter\\.subtitles filter is required"), M::Drop,
               A::Ok, QStringLiteral("information only")),
           QStringLiteral("error"), QStringLiteral("The avfilter.subtitles filter is required, but was not found."));
    sample(row(QStringLiteral("revert"), QStringLiteral("projectmanager.cpp:1312"), QStringLiteral("delete all changes made since you last saved"), M::Drop,
               A::Cancel, QStringLiteral("never throw work away; versions and kept copies replace revert")),
           QStringLiteral("warningContinue"), QStringLiteral("This will delete all changes made since you last saved your project. Are you sure you want to continue?"),
           QStringLiteral("Revert"));
    sample(row(QStringLiteral("open-browser"), QStringLiteral("core.cpp:2433, :2446"), QStringLiteral("This will open a browser"), M::Drop, A::Cancel,
               QStringLiteral("nothing leaves the editor on its own")),
           QStringLiteral("warningContinue"), QStringLiteral("This will open a browser to display the online documentation."), QStringLiteral("Continue"));

    // 4f export and quit
    sample(row(QStringLiteral("quit-rendering"), QStringLiteral("mainwindow.cpp:879"), QStringLiteral("rendering jobs? (running|waiting in the queue)"), M::Drop,
               A::Primary, QStringLiteral("never lose an export: keep it going in the background")),
           QStringLiteral("warningCancel"), QStringLiteral("You have 1 rendering job running.\nWhat do you want to do with this job?"),
           QStringLiteral("Continue rendering in the background"), QStringLiteral("Abort rendering"));
    sample(row(QStringLiteral("output-exists"), QStringLiteral("projectmanager.cpp:2113, renderrequest.cpp:383"),
               QStringLiteral("^(Output file|File) .* already exists\\. Do you want to overwrite it"), M::Tell, A::Secondary,
               QStringLiteral("never overwrite a finished copy"), QStringLiteral("A copy with that name already exists, so I left it untouched.")),
           QStringLiteral("warningTwo"), QStringLiteral("Output file /tmp/film.mp4 already exists.\nDo you want to overwrite it?"), QStringLiteral("Overwrite"),
           QStringLiteral("Cancel"));
    sample(row(QStringLiteral("render-missing"), QStringLiteral("renderwidget.cpp:2627"), QStringLiteral("missing clips used in the project"), M::Tell, A::Cancel,
               QStringLiteral("a copy with grey frames is never made silently"),
               QStringLiteral("Some shots are on a drive that isn't connected, so I didn't make the copy. Nothing changed.")),
           QStringLiteral("warningContinue"), QStringLiteral("There are missing clips used in the project. Rendering will show them as placeholders."),
           QStringLiteral("Continue"));
}

QJsonArray DialogGuard::policyTable() const
{
    QJsonArray out;
    for (const Policy &p : m_policies) {
        out.append(QJsonObject{{QStringLiteral("id"), p.id},
                               {QStringLiteral("source"), p.source},
                               {QStringLiteral("pattern"), p.pattern},
                               {QStringLiteral("mode"), modeName(p.mode)},
                               {QStringLiteral("answer"), answerName(p.answer)},
                               {QStringLiteral("why"), p.why},
                               {QStringLiteral("line"), p.line},
                               {QStringLiteral("snapshotFirst"), p.snapshotFirst},
                               {QStringLiteral("artistChoice"), p.artistChoice},
                               {QStringLiteral("choices"), p.choices},
                               {QStringLiteral("scriptable"), p.scriptable && !p.sampleKind.isEmpty()}});
    }
    return out;
}

QJsonArray DialogGuard::recent(int n) const
{
    QJsonArray out;
    for (int i = qMax(0, int(m_log.size()) - n); i < m_log.size(); ++i) {
        out.append(m_log.at(i));
    }
    return out;
}

// ---- prevention ----------------------------------------------------------------------------------------------------
void DialogGuard::seedSettings()
{
    // "do not ask again" keys of the reachable questions (KMessageBox reads them from this group): answered once, here,
    // with the branch the policy table gives, so these questions never even open
    KConfigGroup group(KSharedConfig::openConfig(), QStringLiteral("Notification Messages"));
    const QList<QPair<QString, QString>> keys{
        {QStringLiteral("confirm_removable_device"), QStringLiteral("false")}, // warningContinueCancel: false = do not show, continue
        {QStringLiteral("showReplaceConfirmation"), QStringLiteral("yes")},    // questionTwoActions: yes = primary (replace)
        {QStringLiteral("warnOnRenderExit"), QStringLiteral("yes")}};          // primary: continue rendering in the background
    bool changed = false;
    for (const auto &k : keys) {
        if (!group.hasKey(k.first)) {
            group.writeEntry(k.first, k.second);
            changed = true;
        }
    }
    if (changed) {
        group.sync();
    }
    // [firstrun] the chat-only app reopens its own film (IngestManager / KeepSafe); a stock profile's "open the last
    // project" would load an old project file at start, and its upgrade notice was a window over the chat
    if (KdenliveSettings::openlastproject()) {
        KdenliveSettings::setOpenlastproject(false);
    }
    // GPU processing is not used on this Mac: the "crashed, disable GPU?" question has nothing to offer
    if (KdenliveSettings::gpu_accel()) {
        KdenliveSettings::setGpu_accel(false);
    }
    TraceRecorder::self()->record(QStringLiteral("dialog.prevent"), QJsonObject{{QStringLiteral("seeded"), changed}}, QStringLiteral("system"));
}

void DialogGuard::install()
{
    if (m_installed) {
        return;
    }
    m_installed = true;
    seedSettings();
    // [firstrun] the start: until the editor has set up its window and opened (or made) the film, and a moment more;
    // at most a minute
    connect(pCore.get(), &Core::GUISetupDone, this, [this]() { QTimer::singleShot(3000, this, [this]() { m_startDone = true; }); });
    QTimer::singleShot(60000, this, [this]() { m_startDone = true; });
    qApp->installEventFilter(this);
    // no silent waits: an artist's action that waits for more than a few seconds says what it waits for, in film words,
    // and the line goes away when it has run
    connect(ToolRegistry::self(), &ToolRegistry::slowCall, this, [this](const QString &callId, const QString &tool, const QString &holder, bool dialog) {
        ChatController *chat = ChatController::self();
        if (!chat) {
            return;
        }
        const QString what = dialog ? QStringLiteral("a question in the editor's own window") : holder.isEmpty() ? QStringLiteral("the editor") : waitWords(holder);
        const QString id = chat->postMessage(QStringLiteral("status"), QStringLiteral("Waiting for %1, then %2.").arg(what, doWords(tool)),
                                             {{QStringLiteral("details"), QStringLiteral("%1 waits for %2").arg(tool, holder.isEmpty() ? QStringLiteral("-") : holder)}});
        m_slowLines.insert(callId, id);
        TraceRecorder::self()->record(QStringLiteral("tool.slow"), QJsonObject{{QStringLiteral("tool"), tool}, {QStringLiteral("holder"), holder}, {QStringLiteral("dialog"), dialog}},
                                      QStringLiteral("system"));
    });
    connect(ToolRegistry::self(), &ToolRegistry::slowCallEnded, this, [this](const QString &callId, bool) {
        const QString id = m_slowLines.take(callId);
        if (!id.isEmpty() && ChatController::self()) {
            ChatController::self()->remove(id);
        }
    });
    auto *pump = new QTimer(this);
    pump->setInterval(500);
    connect(pump, &QTimer::timeout, this, &DialogGuard::pumpQuestions);
    pump->start();
    connect(ToolRegistry::self(), &ToolRegistry::callFinished, this, [this](const QString &, const QString &tool, bool) {
        if (tool == QLatin1String("guard.status") || tool == QLatin1String("app.ping") || tool == QLatin1String("ping")) {
            return;
        }
        m_lastTool = m_clock.elapsed();
        const ToolSpec *spec = ToolRegistry::self()->find(tool);
        if (spec && spec->effect == ToolSpec::Edit) {
            m_lastEdit = m_lastTool; // a gesture driven by tools (a drag of edits) is not a pause
        }
    });
}

qint64 DialogGuard::msSinceTool() const
{
    return m_clock.elapsed() - m_lastTool;
}

qint64 DialogGuard::msSinceEdit() const
{
    return m_clock.elapsed() - m_lastEdit;
}

bool DialogGuard::active() const
{
    if (qEnvironmentVariableIsSet("KDL_GUARD_OFF")) {
        return false;
    }
    // [firstrun] the start (until the chat window is in front, and its first minute) is never the artist's own dialog
    if (AgentFrontend::chatInFront() || !m_startDone) {
        return true;
    }
    if (ToolRegistry::self()->busy()) {
        return true;
    }
    return ChatController::self() && ChatController::self()->busy();
}

bool DialogGuard::handling() const
{
    return m_pendingAnswers > 0;
}

// ---- the artist's pauses -------------------------------------------------------------------------------------------
qint64 DialogGuard::msSinceInput() const
{
    return m_clock.elapsed() - m_lastInput;
}

bool DialogGuard::playing() const
{
    if (!pCore) {
        return false;
    }
    for (auto id : {Kdenlive::ProjectMonitor, Kdenlive::ClipMonitor}) {
        if (Monitor *m = pCore->getMonitor(id); m && m->isPlaying()) {
            return true;
        }
    }
    return false;
}

bool DialogGuard::artistAtPause(int idleMs) const
{
    return m_buttons == Qt::NoButton && msSinceInput() >= idleMs && !playing() && !QApplication::activeModalWidget();
}

QJsonObject DialogGuard::pauseState() const
{
    return QJsonObject{{QStringLiteral("msSinceInput"), msSinceInput()},
                       {QStringLiteral("pointerDown"), m_buttons != Qt::NoButton},
                       {QStringLiteral("playing"), playing()},
                       {QStringLiteral("atPause"), artistAtPause()},
                       {QStringLiteral("questionsWaiting"), int(m_questions.size())},
                       {QStringLiteral("active"), active()}};
}

// ---- the filter ----------------------------------------------------------------------------------------------------
bool DialogGuard::eventFilter(QObject *watched, QEvent *event)
{
    switch (event->type()) {
    case QEvent::MouseButtonPress:
    case QEvent::MouseButtonRelease:
    case QEvent::MouseButtonDblClick:
        m_buttons = static_cast<QMouseEvent *>(event)->buttons();
        m_lastInput = m_clock.elapsed();
        break;
    case QEvent::KeyPress:
    case QEvent::Wheel:
        m_lastInput = m_clock.elapsed();
        break;
    case QEvent::MouseMove:
        if (static_cast<QMouseEvent *>(event)->buttons() != Qt::NoButton) {
            m_lastInput = m_clock.elapsed();
        }
        break;
    case QEvent::Show:
        if (watched->isWidgetType()) {
            auto *dialog = qobject_cast<QDialog *>(watched);
            if (dialog && dialog->isWindow() && !m_seen.contains(dialog)) {
                handleShown(dialog);
            }
        }
        break;
    default:
        break;
    }
    return QObject::eventFilter(watched, event);
}

QString DialogGuard::dialogText(QDialog *dialog)
{
    QStringList parts;
    const auto labels = dialog->findChildren<QLabel *>();
    for (QLabel *l : labels) {
        if (!l->text().isEmpty() && l->pixmap().isNull()) {
            parts << l->text();
        }
    }
    return normalise(parts.join(QLatin1Char(' ')));
}

QStringList DialogGuard::buttonTexts(QDialog *dialog)
{
    QStringList out;
    if (auto *box = dialog->findChild<QDialogButtonBox *>()) {
        for (QAbstractButton *b : box->buttons()) {
            out << b->text().remove(QLatin1Char('&'));
        }
    }
    return out;
}

void DialogGuard::handleShown(QDialog *dialog)
{
    // dialogs that close by themselves or that the artist opened to pick a file are not interruptions
    if (qobject_cast<QProgressDialog *>(dialog) || qobject_cast<QFileDialog *>(dialog) || !dialog->isModal()) {
        return;
    }
    if (!active()) {
        return;
    }
    // [flow] what the dialog IS decides: a creative choice the artist asked for (artistChoice in the table) is shown as it is
    // when their own action raised it (no tool or assistant at work, no call just ended, the artist's own input a moment
    // ago); every housekeeping question is answered by the table whoever caused it (Command-Q right after an edit never
    // shows "Save changes?"). The corpus forces the artist's side with debug.dialog {artist:true}.
    const bool artistOpened = m_forceArtist
        || (!ToolRegistry::self()->busy() && !(ChatController::self() && ChatController::self()->busy()) && msSinceTool() > 1500 && msSinceInput() < 3000);
    m_forceArtist = false;
    m_seen.insert(dialog, true);
    connect(dialog, &QObject::destroyed, this, [this, dialog]() { m_seen.remove(dialog); });
    connect(dialog, &QDialog::finished, this, [this, dialog]() { m_seen.remove(dialog); });
    const QString text = dialogText(dialog);
    const QString className = QString::fromLatin1(dialog->metaObject()->className());
    for (const Policy &p : std::as_const(m_policies)) {
        bool match = false;
        if (p.pattern.startsWith(QLatin1String("class:"))) {
            match = className == p.pattern.mid(6);
        } else {
            match = QRegularExpression(p.pattern, QRegularExpression::CaseInsensitiveOption | QRegularExpression::DotMatchesEverythingOption).match(text).hasMatch();
        }
        if (match && artistOpened && p.artistChoice) {
            QJsonObject record{{QStringLiteral("id"), p.id}, {QStringLiteral("shownToArtist"), true}, {QStringLiteral("at"), QDateTime::currentDateTime().toString(Qt::ISODate)}};
            m_log.append(record);
            TraceRecorder::self()->record(QStringLiteral("dialog.shown_to_artist"), QJsonObject{{QStringLiteral("dialog"), p.id}}, QStringLiteral("user"));
            return;
        }
        if (match) {
            // out of sight from the first frame: the answer comes on the next turn of the dialog's own event loop
            dialog->setWindowOpacity(0.0);
            ++m_pendingAnswers;
            const qint64 shownAt = m_clock.elapsed();
            QPointer<QDialog> guarded(dialog);
            QTimer::singleShot(0, this, [this, guarded, p, text, shownAt]() { answer(guarded, p, text, shownAt); });
            return;
        }
    }
    // [firstrun] an unknown information-only window (one OK / Close button) at start is answered at once and traced:
    // there is nothing to choose, and no window may stand over the chat at start
    const QStringList buttons = buttonTexts(dialog);
    if (!m_startDone && buttons.size() <= 1 && dialog->findChild<QDialogButtonBox *>()) {
        Policy p;
        p.id = QStringLiteral("unknown-information-at-start");
        p.mode = Mode::Drop;
        p.answer = Answer::Ok;
        p.why = QStringLiteral("information only, at start");
        dialog->setWindowOpacity(0.0);
        ++m_pendingAnswers;
        const qint64 shownAt = m_clock.elapsed();
        QPointer<QDialog> guarded(dialog);
        QTimer::singleShot(0, this, [this, guarded, p, text, shownAt]() { answer(guarded, p, text, shownAt); });
        return;
    }
    noteUnknown(dialog, text);
}

void DialogGuard::answer(QPointer<QDialog> dialog, const Policy &p, const QString &text, qint64 shownAt)
{
    --m_pendingAnswers;
    if (!dialog) {
        return;
    }
    if (p.snapshotFirst) {
        KeepSafe::self()->snapshotOnDisk(QStringLiteral("before the film was kept again"));
    }
    QAbstractButton *button = nullptr;
    QString pressed;
    if (auto *box = dialog->findChild<QDialogButtonBox *>()) {
        auto pick = [box](std::initializer_list<QDialogButtonBox::StandardButton> order) -> QAbstractButton * {
            for (auto s : order) {
                if (QAbstractButton *b = box->button(s)) {
                    return b;
                }
            }
            return nullptr;
        };
        switch (p.answer) {
        case Answer::Primary:
            button = pick({QDialogButtonBox::Yes, QDialogButtonBox::Ok, QDialogButtonBox::Save, QDialogButtonBox::Apply});
            break;
        case Answer::Secondary:
            button = pick({QDialogButtonBox::No, QDialogButtonBox::Discard});
            break;
        case Answer::Cancel:
            button = pick({QDialogButtonBox::Cancel, QDialogButtonBox::No, QDialogButtonBox::Close});
            break;
        case Answer::Ok:
            button = pick({QDialogButtonBox::Ok, QDialogButtonBox::Yes, QDialogButtonBox::Close});
            break;
        }
        if (!button) {
            // a button box without the standard buttons: take the first of the matching role
            const auto role = p.answer == Answer::Cancel ? QDialogButtonBox::RejectRole
                              : p.answer == Answer::Secondary ? QDialogButtonBox::NoRole
                                                              : QDialogButtonBox::AcceptRole;
            for (QAbstractButton *b : box->buttons()) {
                if (box->buttonRole(b) == role) {
                    button = b;
                    break;
                }
            }
        }
    }
    if (button) {
        pressed = button->text().remove(QLatin1Char('&'));
        button->click();
    } else if (p.answer == Answer::Cancel) {
        pressed = QStringLiteral("(reject)");
        dialog->reject();
    } else {
        pressed = QStringLiteral("(accept)");
        dialog->accept();
    }
    const ToolContext *ctx = nullptr;
    Q_UNUSED(ctx)
    QJsonObject record{{QStringLiteral("id"), p.id},
                       {QStringLiteral("source"), p.source},
                       {QStringLiteral("mode"), modeName(p.mode)},
                       {QStringLiteral("answer"), answerName(p.answer)},
                       {QStringLiteral("pressed"), pressed},
                       {QStringLiteral("why"), p.why},
                       {QStringLiteral("text"), text.left(300)},
                       {QStringLiteral("ms"), m_clock.elapsed() - shownAt},
                       {QStringLiteral("toolBusy"), ToolRegistry::self()->busy()},
                       {QStringLiteral("time"), QDateTime::currentDateTime().toString(Qt::ISODateWithMs)}};
    m_log.append(record);
    while (m_log.size() > 200) {
        m_log.removeFirst();
    }
    TraceRecorder::self()->record(QStringLiteral("dialog.answered"), QJsonObject{{QStringLiteral("dialog"), TraceRecorder::sanitize(record)}},
                                  QStringLiteral("system"));
    Q_EMIT answered(record);
    if (ChatController *chat = ChatController::self()) {
        if (p.mode == Mode::Tell && !p.line.isEmpty()) {
            chat->postMessage(QStringLiteral("agent"), p.line, {{QStringLiteral("details"), QStringLiteral("%1\n(%2)").arg(text.left(400), p.source)}});
        } else if (p.mode == Mode::Ask) {
            askAtPause(p.id, p.line, p.choices);
        }
    }
}

void DialogGuard::noteUnknown(QDialog *dialog, const QString &text)
{
    // fail open: an unknown dialog is shown as it is; the chat says so, and the trace keeps its text for the table
    const bool messageLike = dialog->findChild<QDialogButtonBox *>() && dialog->findChildren<QLabel *>().size() <= 4;
    QJsonObject record{{QStringLiteral("id"), QStringLiteral("unknown")},
                       {QStringLiteral("class"), QString::fromLatin1(dialog->metaObject()->className())},
                       {QStringLiteral("title"), dialog->windowTitle()},
                       {QStringLiteral("text"), text.left(300)},
                       {QStringLiteral("buttons"), QJsonArray::fromStringList(buttonTexts(dialog))},
                       {QStringLiteral("mode"), QStringLiteral("shown")},
                       {QStringLiteral("toolBusy"), ToolRegistry::self()->busy()},
                       {QStringLiteral("time"), QDateTime::currentDateTime().toString(Qt::ISODateWithMs)}};
    m_log.append(record);
    TraceRecorder::self()->record(QStringLiteral("dialog.unknown"), QJsonObject{{QStringLiteral("dialog"), TraceRecorder::sanitize(record)}},
                                  QStringLiteral("system"));
    // a dialog the artist opened from a menu while nothing works for them is theirs: only note what interrupts
    const bool working = ToolRegistry::self()->busy() || (ChatController::self() && ChatController::self()->busy());
    if ((messageLike || working) && ChatController::self()) {
        ChatController::self()->postMessage(QStringLiteral("agent"),
                                            QStringLiteral("The editor is asking you something in its own window that I don't handle yet. Your work is unchanged."),
                                            {{QStringLiteral("details"), QStringLiteral("%1: %2").arg(dialog->windowTitle(), text.left(400))}});
    }
}

// ---- questions at a pause ------------------------------------------------------------------------------------------
void DialogGuard::askAtPause(const QString &id, const QString &question, const QJsonArray &choices)
{
    for (const Question &q : std::as_const(m_questions)) {
        if (q.id == id) {
            return; // one question per kind of thing at a time
        }
    }
    m_questions.append(Question{id, question, choices, m_clock.elapsed()});
    TraceRecorder::self()->record(QStringLiteral("dialog.question_queued"), QJsonObject{{QStringLiteral("id"), id}}, QStringLiteral("system"));
}

void DialogGuard::pumpQuestions()
{
    if (m_questions.isEmpty() || !artistAtPause(4000) || !ChatController::self()) {
        return;
    }
    const Question q = m_questions.takeFirst();
    QJsonArray options;
    int i = 0;
    for (const QJsonValue &v : q.choices) {
        if (i >= 3) {
            break;
        }
        const QJsonObject c = v.toObject();
        QJsonObject o{{QStringLiteral("id"), QString::number(i)}, {QStringLiteral("label"), c.value(QLatin1String("label")).toString()}};
        if (c.contains(QLatin1String("tool"))) {
            o.insert(QStringLiteral("action"), QJsonObject{{QStringLiteral("tool"), c.value(QLatin1String("tool"))}, {QStringLiteral("args"), c.value(QLatin1String("args"))}});
        }
        options.append(o);
        ++i;
    }
    const QVariantMap payload{{QStringLiteral("title"), QStringLiteral("A question")},
                              {QStringLiteral("question"), q.text},
                              {QStringLiteral("options"), options.toVariantList()},
                              {QStringLiteral("allowOther"), false},
                              {QStringLiteral("default"), QStringLiteral("0")}};
    const QString card = ChatController::self()->postCard(QStringLiteral("choice"), payload);
    TraceRecorder::self()->record(QStringLiteral("dialog.question_asked"),
                                  QJsonObject{{QStringLiteral("id"), q.id}, {QStringLiteral("card"), card}, {QStringLiteral("waitedMs"), m_clock.elapsed() - q.queuedAt}},
                                  QStringLiteral("system"));
}

// ---- the scripted corpus -------------------------------------------------------------------------------------------
QString DialogGuard::closeModal()
{
    auto *d = qobject_cast<QDialog *>(QApplication::activeModalWidget());
    if (!d) {
        return QStringLiteral("no dialog is open");
    }
    QPointer<QDialog> guarded(d);
    QTimer::singleShot(0, this, [guarded]() {
        if (guarded) {
            guarded->reject();
        }
    });
    return QString();
}

QString DialogGuard::openSample(const QString &id, const QString &textOverride, bool artist)
{
    const Policy *found = nullptr;
    for (const Policy &p : std::as_const(m_policies)) {
        if (p.id == id) {
            found = &p;
        }
    }
    if (!found) {
        return QStringLiteral("no such dialog: %1").arg(id);
    }
    if (!found->scriptable || found->sampleKind.isEmpty()) {
        return QStringLiteral("dialog %1 cannot be opened on its own (it needs a real condition)").arg(id);
    }
    const Policy p = *found;
    m_forceArtist = artist;
    const QString text = textOverride.isEmpty() ? p.sampleText : textOverride;
    QTimer::singleShot(0, qApp, [p, text]() {
        QWidget *parent = pCore && pCore->window() ? static_cast<QWidget *>(pCore->window()) : nullptr;
        const KGuiItem primary(p.samplePrimary.isEmpty() ? QStringLiteral("Continue") : p.samplePrimary);
        const KGuiItem secondary(p.sampleSecondary.isEmpty() ? QStringLiteral("No") : p.sampleSecondary);
        int code = -1;
        if (p.sampleKind == QLatin1String("information")) {
            KMessageBox::information(parent, text, p.sampleTitle);
            code = KMessageBox::Ok;
        } else if (p.sampleKind == QLatin1String("sorry")) {
            KMessageBox::error(parent, text, p.sampleTitle);
            code = KMessageBox::Ok;
        } else if (p.sampleKind == QLatin1String("error")) {
            KMessageBox::error(parent, text, p.sampleTitle);
            code = KMessageBox::Ok;
        } else if (p.sampleKind == QLatin1String("question")) {
            code = KMessageBox::questionTwoActions(parent, text, p.sampleTitle, primary, secondary);
        } else if (p.sampleKind == QLatin1String("questionCancel")) {
            code = KMessageBox::questionTwoActionsCancel(parent, text, p.sampleTitle, primary, secondary, KGuiItem(QStringLiteral("Ask me later")));
        } else if (p.sampleKind == QLatin1String("warningTwo")) {
            code = KMessageBox::warningTwoActions(parent, text, p.sampleTitle, primary, secondary);
        } else if (p.sampleKind == QLatin1String("warningCancel")) {
            code = KMessageBox::warningTwoActionsCancel(parent, text, p.sampleTitle, primary, secondary);
        } else if (p.sampleKind == QLatin1String("warningContinue")) {
            code = KMessageBox::warningContinueCancel(parent, text, p.sampleTitle, primary);
        }
        QString branch;
        switch (code) {
        case KMessageBox::Ok:
            branch = QStringLiteral("ok");
            break;
        case KMessageBox::PrimaryAction:
            branch = QStringLiteral("primary");
            break;
        case KMessageBox::SecondaryAction:
            branch = QStringLiteral("secondary");
            break;
        case KMessageBox::Cancel:
            branch = QStringLiteral("cancel");
            break;
        case KMessageBox::Continue:
            branch = QStringLiteral("primary"); // Continue is the primary branch of a continue / cancel question
            break;
        default:
            branch = QString::number(code);
        }
        TraceRecorder::self()->record(QStringLiteral("dialog.sample_result"), QJsonObject{{QStringLiteral("id"), p.id}, {QStringLiteral("branch"), branch}},
                                      QStringLiteral("system"));
        QJsonObject r{{QStringLiteral("id"), p.id}, {QStringLiteral("sampleBranch"), branch}};
        DialogGuard::self()->m_log.append(r);
    });
    return QString();
}
