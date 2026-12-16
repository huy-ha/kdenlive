/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/

#include "launchsnapshot.h"

#include <QApplication>
#include <QCoreApplication>
#include <QRegularExpression>
#include <QDateTime>
#include <QDir>
#include <QFileInfo>
#include <QGuiApplication>
#include <QImage>
#include <QImageReader>
#include <QPainter>
#include <QPointer>
#include <QSaveFile>
#include <QScreen>
#include <QSettings>
#include <QStandardPaths>
#include <QTimer>
#include <QWidget>

namespace {

constexpr int kMaxWidth = 1600;            // the stored picture: at most 1600 px wide, JPEG: ~100-300 KB
constexpr qint64 kMaxAgeMs = 30LL * 24 * 3600 * 1000;
constexpr int kMaxFilms = 24;              // per-film copies kept (oldest out first)

qint64 s_shownAt = 0;

class StillWindow : public QWidget
{
public:
    explicit StillWindow(const QImage &img)
        : QWidget(nullptr, Qt::Window)
        , m_img(img)
    {
        setAttribute(Qt::WA_DeleteOnClose);
        setAttribute(Qt::WA_OpaquePaintEvent);
        setWindowTitle(QCoreApplication::applicationName());
        setFocusPolicy(Qt::NoFocus);
    }

protected:
    void paintEvent(QPaintEvent *) override
    {
        QPainter p(this);
        p.fillRect(rect(), QColor(0x1b, 0x1b, 0x1d));
        p.setRenderHint(QPainter::SmoothPixmapTransform);
        p.drawImage(rect(), m_img);
        // not live yet: dimmed, one plain line, nothing that looks pressable
        p.fillRect(rect(), QColor(0, 0, 0, 150));
        const QString line = QStringLiteral("Getting your film ready…");
        QFont f = font();
        f.setPointSizeF(f.pointSizeF() * 1.1);
        p.setFont(f);
        const QRect tr = p.fontMetrics().boundingRect(line).adjusted(-16, -8, 16, 8);
        const QRect box(width() / 2 - tr.width() / 2, height() - tr.height() - 40, tr.width(), tr.height());
        p.setPen(Qt::NoPen);
        p.setBrush(QColor(40, 40, 44, 230));
        p.drawRoundedRect(box, box.height() / 2.0, box.height() / 2.0);
        p.setPen(QColor(220, 220, 224));
        p.drawText(box, Qt::AlignCenter, line);
        if (s_shownAt == 0) {
            s_shownAt = QDateTime::currentMSecsSinceEpoch();
        }
    }

private:
    QImage m_img;
};

QPointer<QWidget> s_window;

QString dir()
{
    return QStandardPaths::writableLocation(QStandardPaths::AppDataLocation) + QStringLiteral("/screens");
}

} // namespace

namespace LaunchSnapshot {

QString path()
{
    return dir() + QStringLiteral("/last.jpg");
}

qint64 shownAt()
{
    return s_shownAt;
}

bool active()
{
    return !s_window.isNull();
}

bool showEarly()
{
    if (qEnvironmentVariableIntValue("KDL_NO_LAUNCH_SNAPSHOT") == 1) {
        return false;
    }
    const QFileInfo fi(path());
    if (!fi.exists() || fi.size() > 8 * 1024 * 1024 || fi.lastModified().msecsTo(QDateTime::currentDateTime()) > kMaxAgeMs) {
        return false;
    }
    QImageReader r(fi.absoluteFilePath());
    const QImage img = r.read();
    if (img.isNull()) {
        return false; // unreadable: as before
    }
    auto *w = new StillWindow(img);
    QSettings s;
    const QByteArray g = s.value(QStringLiteral("agentic/chatWindowGeometry")).toByteArray();
    if (g.isEmpty() || !w->restoreGeometry(g)) {
        const QRect avail = QGuiApplication::primaryScreen() ? QGuiApplication::primaryScreen()->availableGeometry() : QRect(0, 0, 1512, 945);
        w->setGeometry(avail);
    }
    if (qEnvironmentVariableIsSet("KDL_WINDOW_SIZE")) {
        // test instances size their chat window this way (run-dev.sh): the still window takes the same size
        const QStringList wh = qEnvironmentVariable("KDL_WINDOW_SIZE").split(QLatin1Char('x'));
        if (wh.size() == 2) {
            w->resize(wh.at(0).toInt(), wh.at(1).toInt());
        }
    }
    s_window = w;
    w->show();
    // draw it now: the engine's start-up that follows blocks the event loop for seconds
    for (int i = 0; i < 4 && s_shownAt == 0; ++i) {
        QCoreApplication::processEvents(QEventLoop::ExcludeUserInputEvents, 20);
        w->repaint();
    }
    // never left behind
    QTimer::singleShot(90000, qApp, []() { handOver(); });
    return true;
}

void handOver()
{
    if (s_window.isNull()) {
        return;
    }
    QPointer<QWidget> w = s_window;
    s_window.clear();
    // one beat after the live view: it is on screen at the same place before the still one goes
    QTimer::singleShot(120, qApp, [w]() {
        if (w) {
            w->close();
        }
    });
}

void save(const QString &filmId)
{
    QWidget *src = nullptr;
    for (QWidget *t : QApplication::topLevelWidgets()) {
        if (t->inherits("ChatWindow")) {
            src = t;
        }
    }
    if (!src || src == s_window || src->width() < 50) {
        return;
    }
    QImage img = src->grab().toImage();
    if (img.isNull()) {
        return;
    }
    if (img.width() > kMaxWidth) {
        img = img.scaledToWidth(kMaxWidth, Qt::SmoothTransformation);
    }
    QDir().mkpath(dir());
    auto write = [&img](const QString &p) {
        QSaveFile f(p);
        if (f.open(QIODevice::WriteOnly) && img.save(&f, "JPEG", 80)) {
            f.commit();
        }
    };
    write(path());
    if (!filmId.isEmpty()) {
        QString safe = filmId;
        safe.replace(QRegularExpression(QStringLiteral("[^A-Za-z0-9_-]")), QStringLiteral("_"));
        write(dir() + QStringLiteral("/film-") + safe.left(80) + QStringLiteral(".jpg"));
        QFileInfoList films = QDir(dir()).entryInfoList({QStringLiteral("film-*.jpg")}, QDir::Files, QDir::Time);
        while (films.size() > kMaxFilms) {
            QFile::remove(films.takeLast().absoluteFilePath());
        }
    }
}

} // namespace LaunchSnapshot
