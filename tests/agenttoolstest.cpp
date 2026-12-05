/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/

// agentic fork: the editor's tool families on the tool registry (src/agent/tools_*.cpp). Tool behaviour against a real
// document is tested at socket level by agentic/dev/tooltests/scenario.py; this covers the contract (every tool is
// described for an LLM and has an object schema), the pure helpers, and clean errors without a document.

#include "catch.hpp"
#include "test_utils.hpp"

#include "agent/tools_common.h"
#include "core.h"

#include <QCoreApplication>
#include <QDir>
#include <QFile>
#include <QFileInfo>
#include <QJsonArray>
#include <QTemporaryDir>
#include <QUndoCommand>
#include <QUndoStack>

using namespace AgentTools;

TEST_CASE("Agent tool families", "[AgentTools]")
{
    AgentTools::registerAll();
    ToolRegistry *r = ToolRegistry::self();

    SECTION("Every family is registered with a description and an object schema")
    {
        const QStringList expected{QStringLiteral("project.info"),       QStringLiteral("project.create"),    QStringLiteral("project.open"),
                                   QStringLiteral("project.save"),       QStringLiteral("project.set_profile"), QStringLiteral("library.import"),
                                   QStringLiteral("library.folders"),    QStringLiteral("library.list"),      QStringLiteral("library.clip"),
                                   QStringLiteral("library.set_clip"),   QStringLiteral("library.remove"),    QStringLiteral("sequence.list"),
                                   QStringLiteral("sequence.get"),       QStringLiteral("sequence.create"),   QStringLiteral("sequence.duplicate"),
                                   QStringLiteral("sequence.activate"),  QStringLiteral("sequence.insert"),   QStringLiteral("sequence.append"),
                                   QStringLiteral("sequence.remove"),    QStringLiteral("sequence.move"),     QStringLiteral("sequence.trim"),
                                   QStringLiteral("sequence.cut"),       QStringLiteral("sequence.set_ranges"), QStringLiteral("sequence.guides"),
                                   QStringLiteral("transform.fill"),     QStringLiteral("transform.fit"),     QStringLiteral("transform.desqueeze"),
                                   QStringLiteral("grade.get"),          QStringLiteral("grade.set"),         QStringLiteral("grade.remove"),
                                   QStringLiteral("audio.measure"),      QStringLiteral("audio.set_gain"),    QStringLiteral("audio.mute"),
                                   QStringLiteral("audio.normalize"),    QStringLiteral("proposal.begin"),    QStringLiteral("proposal.list"),
                                   QStringLiteral("proposal.diff"),      QStringLiteral("proposal.preview"),  QStringLiteral("proposal.merge"),
                                   QStringLiteral("proposal.discard"),   QStringLiteral("monitor.seek"),      QStringLiteral("monitor.frame"),
                                   QStringLiteral("monitor.contact_sheet"), QStringLiteral("ui.select"),      QStringLiteral("ui.open_panel")};
        for (const QString &name : expected) {
            const ToolSpec *t = r->find(name);
            INFO(name.toStdString());
            REQUIRE(t != nullptr);
            CHECK(t->description.length() > 60);
            CHECK(t->schema.value(QLatin1String("type")).toString() == QLatin1String("object"));
            CHECK(t->agent);
        }
        // old socket names still reach the new tools
        CHECK(r->find(QStringLiteral("timeline_insert"))->name == QLatin1String("sequence.insert"));
        CHECK(r->find(QStringLiteral("clip_property"))->name == QLatin1String("library.set_clip"));
        CHECK(r->find(QStringLiteral("newproject"))->name == QLatin1String("project.create"));
    }

    SECTION("Time values: frames, seconds, timecode")
    {
        int f = 0;
        QString error;
        REQUIRE(toFrames(QJsonValue(48), &f, &error));
        CHECK(f == 48);
        REQUIRE(toFrames(QJsonValue(QStringLiteral("2s")), &f, &error));
        CHECK(f == qRound(2 * pCore->getCurrentFps()));
        REQUIRE(toFrames(QJsonValue(QStringLiteral("00:00:01:05")), &f, &error));
        CHECK(f == qRound(pCore->getCurrentFps()) + 5);
        CHECK_FALSE(toFrames(QJsonValue(QStringLiteral("soon")), &f, &error));
        CHECK(error.contains(QStringLiteral("not a time value")));
    }

    SECTION("Fill and fit rectangles")
    {
        double factor = 0;
        // a 16:9 picture filling a 2.39:1 frame (3840x1608) is scaled by 2.388/1.778 about the centre
        QString rect = transformRect(3840, 1608, 16. / 9., QStringLiteral("fill"), 1., 0., 0., &factor);
        CHECK(factor == Approx((3840. / 1608.) / (16. / 9.)).epsilon(0.001));
        const QStringList v = rect.section(QLatin1Char('='), 1).split(QLatin1Char(' '));
        REQUIRE(v.size() == 5);
        // the picture keeps its aspect inside the frame-shaped rectangle: it fits its height (2160 = 1608 x factor), so
        // its width is exactly the frame's and the top and bottom are cropped
        CHECK(v.at(0).toInt() == -qRound((3840 * factor - 3840) / 2.));
        CHECK(v.at(2).toInt() == qRound(3840 * factor));
        CHECK(v.at(3).toInt() == qRound(1608 * factor));
        CHECK(qAbs(v.at(3).toInt() - 2160) <= 1);
        // a 1.6x anamorphic 16:9 recording (2.84:1 after de-squeeze) fills it by its width
        transformRect(3840, 1608, 1920. * 1.6 / 1080., QStringLiteral("fill"), 1., 0., 0., &factor);
        CHECK(factor == Approx((1920. * 1.6 / 1080.) / (3840. / 1608.)).epsilon(0.001));
        // fit is the identity
        rect = transformRect(1920, 1080, 2.39, QStringLiteral("fit"), 1., 0., 0., &factor);
        CHECK(factor == Approx(1.));
        CHECK(rect == QStringLiteral("0=0 0 1920 1080 1"));
    }

    SECTION("Animated values")
    {
        CHECK(animatedValue(QStringLiteral("0=-3.00")) == QStringLiteral("-3.00"));
        CHECK(animatedValue(QStringLiteral("00:00:00.000=-6;00:00:01.000=2.5")) == QStringLiteral("2.5"));
    }

    SECTION("Clear errors without a document, and schema errors before the handler")
    {
        bool done = false, ok = true;
        QString error;
        r->call(QStringLiteral("sequence.trim"), QJsonObject{{QStringLiteral("clipId"), QStringLiteral("x")}, {QStringLiteral("edge"), QStringLiteral("out")}}, ToolContext(),
                [&](bool o, const QJsonObject &, const QString &e) {
                    done = true;
                    ok = o;
                    error = e;
                });
        REQUIRE(done);
        CHECK_FALSE(ok);
        CHECK(error.contains(QStringLiteral("clipId")));
        done = false;
        r->call(QStringLiteral("sequence.trim"), QJsonObject{{QStringLiteral("clipId"), 3}}, ToolContext(), [&](bool o, const QJsonObject &, const QString &e) {
            done = true;
            ok = o;
            error = e;
        });
        REQUIRE(done);
        CHECK_FALSE(ok);
        CHECK(error.contains(QStringLiteral("edge")));
    }

    SECTION("Agent path policy: declared path arguments, fail closed")
    {
        // every argument whose name says it is a file is declared as one (TR::path), so the policy checks it strictly
        std::function<void(const QString &, const QJsonObject &, const QString &)> declared = [&](const QString &tool, const QJsonObject &schema,
                                                                                                 const QString &key) {
            if (key == QLatin1String("path") || key == QLatin1String("paths")) {
                const QJsonObject s = schema.value(QLatin1String("type")).toString() == QLatin1String("array") ? schema.value(QLatin1String("items")).toObject() : schema;
                INFO(tool.toStdString() + " " + key.toStdString());
                CHECK(s.value(QLatin1String("format")).toString() == QLatin1String("path"));
            }
            const QJsonObject props = schema.value(QLatin1String("properties")).toObject();
            for (auto it = props.constBegin(); it != props.constEnd(); ++it) {
                declared(tool, it.value().toObject(), it.key());
            }
        };
        for (const QJsonValue &t : r->describe()) {
            declared(t.toObject().value(QLatin1String("name")).toString(), t.toObject().value(QLatin1String("inputSchema")).toObject(), QString());
        }

        QTemporaryDir base;
        REQUIRE(base.isValid());
        const QString root = QString(base.path() + QStringLiteral("/lib"));
        const QString outside = QString(base.path() + QStringLiteral("/outside"));
        QDir().mkpath(root);
        QDir().mkpath(outside);
        QFile f(QString(root + QStringLiteral("/a.wav")));
        REQUIRE(f.open(QIODevice::WriteOnly));
        f.close();
        QFile g(QString(outside + QStringLiteral("/secret.wav")));
        REQUIRE(g.open(QIODevice::WriteOnly));
        g.close();
        REQUIRE(QFile::link(outside, QString(root + QStringLiteral("/escape"))));
        ToolRegistry::allowAgentRoot(root, false);
        const QString cwd = QDir::currentPath();
        QDir::setCurrent(base.path());
        auto policy = [](const QString &tool, QJsonObject args) { return ToolRegistry::agentPolicy(tool, args); };
        // inside the root: allowed
        CHECK(policy(QStringLiteral("audio.measure"), {{QStringLiteral("path"), QString(root + QStringLiteral("/a.wav"))}}).isEmpty());
        CHECK(policy(QStringLiteral("library.import"), {{QStringLiteral("paths"), QJsonArray{QString(root + QStringLiteral("/a.wav"))}}}).isEmpty());
        // a relative path (here it would resolve into the root and outside it from the working directory): refused
        CHECK_FALSE(policy(QStringLiteral("library.import"), {{QStringLiteral("paths"), QJsonArray{QStringLiteral("lib/a.wav")}}}).isEmpty());
        CHECK_FALSE(policy(QStringLiteral("library.import"), {{QStringLiteral("paths"), QJsonArray{QStringLiteral("outside")}}}).isEmpty());
        CHECK_FALSE(policy(QStringLiteral("library.import"), {{QStringLiteral("paths"), QJsonArray{QStringLiteral("Users")}}}).isEmpty());
        CHECK_FALSE(policy(QStringLiteral("audio.measure"), {{QStringLiteral("path"), QStringLiteral("outside/secret.wav")}}).isEmpty());
        // the alias reaches the same check
        CHECK_FALSE(policy(r->find(QStringLiteral("import"))->name, {{QStringLiteral("paths"), QJsonArray{QStringLiteral("outside")}}}).isEmpty());
        // a symlink inside the root that leads out of it; a ".." escape; a file URL; home-relative
        CHECK_FALSE(policy(QStringLiteral("audio.measure"), {{QStringLiteral("path"), QString(root + QStringLiteral("/escape/secret.wav"))}}).isEmpty());
        CHECK_FALSE(policy(QStringLiteral("audio.measure"), {{QStringLiteral("path"), QString(root + QStringLiteral("/../outside/secret.wav"))}}).isEmpty());
        CHECK_FALSE(policy(QStringLiteral("audio.measure"), {{QStringLiteral("path"), QString(QStringLiteral("file://") + outside + QStringLiteral("/secret.wav"))}}).isEmpty());
        CHECK_FALSE(policy(QStringLiteral("audio.measure"), {{QStringLiteral("path"), QStringLiteral("~/x.wav")}}).isEmpty());
        // a dangling symlink inside the root that points out: a write through it (project.save) would leave the root
        CHECK(QFile::link(QString(outside + QStringLiteral("/not-yet")), QString(root + QStringLiteral("/dangling"))));
        CHECK(policy(QStringLiteral("audio.measure"), {{QStringLiteral("path"), QString(root + QStringLiteral("/not-yet/new.wav"))}}).isEmpty());
        CHECK_FALSE(policy(QStringLiteral("audio.measure"), {{QStringLiteral("path"), QString(root + QStringLiteral("/dangling"))}}).isEmpty());
        CHECK_FALSE(policy(QStringLiteral("audio.measure"), {{QStringLiteral("path"), QString(root + QStringLiteral("/dangling/x.wav"))}}).isEmpty());
        // second net: undeclared strings anywhere, also deep inside; nesting too deep to walk is refused, not skipped
        CHECK_FALSE(policy(QStringLiteral("sequence.guides"), {{QStringLiteral("note"), QStringLiteral("outside/secret.wav")}}).isEmpty());
        QJsonValue deep = QJsonArray{QString(outside + QStringLiteral("/secret.wav"))};
        for (int i = 0; i < 9; ++i) {
            deep = QJsonObject{{QStringLiteral("k"), deep}};
        }
        CHECK_FALSE(policy(QStringLiteral("sequence.guides"), deep.toObject()).isEmpty());
        QJsonValue deeper = QJsonValue(QStringLiteral("harmless"));
        for (int i = 0; i < 20; ++i) {
            deeper = QJsonArray{deeper};
        }
        CHECK(policy(QStringLiteral("sequence.guides"), {{QStringLiteral("x"), deeper}}).contains(QStringLiteral("nested")));
        // granting roots: never a relative or missing path (and nothing is created), never the home folder
        ToolRegistry::allowAgentRoot(QStringLiteral("outside"), false);
        CHECK_FALSE(policy(QStringLiteral("audio.measure"), {{QStringLiteral("path"), QString(outside + QStringLiteral("/secret.wav"))}}).isEmpty());
        ToolRegistry::allowAgentRoot(QString(base.path() + QStringLiteral("/typo/never")), false);
        CHECK_FALSE(QFileInfo::exists(QString(base.path() + QStringLiteral("/typo"))));
        ToolRegistry::allowAgentRoot(QDir::homePath(), false);
        CHECK_FALSE(policy(QStringLiteral("audio.measure"), {{QStringLiteral("path"), QString(QDir::homePath() + QStringLiteral("/x.wav"))}}).isEmpty());
        QDir::setCurrent(cwd);
    }

    SECTION("While a chunked tool holds the registry: one rule for what may pass, and no overtaking")
    {
        ToolContext user;
        user.actor = QStringLiteral("user");
        ToolContext agent;
        agent.actor = QStringLiteral("agent");
        const int hold = r->beginHold();
        CHECK(r->mayRunNow(QStringLiteral("sequence.get"), {}, agent));
        // the held tool keeps one undo macro open: every edit waits, the artist's card edits of other clips too
        // (they would be folded into the held tool's undo step and traced as its actor)
        CHECK_FALSE(r->mayRunNow(QStringLiteral("grade.set"), {{QStringLiteral("clipId"), 5}}, user));
        CHECK_FALSE(r->mayRunNow(QStringLiteral("grade.set"), {{QStringLiteral("clipId"), 5}}, agent));
        CHECK_FALSE(r->mayRunNow(QStringLiteral("sequence.trim"), {{QStringLiteral("clipId"), 5}}, user));
        r->holdIds(hold, {QStringLiteral("5"), QStringLiteral("6")});
        // the artist's card edits wait, whichever clip they touch; reads pass
        CHECK_FALSE(r->mayRunNow(QStringLiteral("grade.set"), {{QStringLiteral("clipId"), 5}}, user));
        CHECK_FALSE(r->mayRunNow(QStringLiteral("audio.set_gain"), {{QStringLiteral("clipIds"), QJsonArray{9, 6}}, {QStringLiteral("db"), -3}}, user));
        CHECK_FALSE(r->mayRunNow(QStringLiteral("audio.mute"), {{QStringLiteral("all"), true}}, user));
        CHECK_FALSE(r->mayRunNow(QStringLiteral("grade.set"), {{QStringLiteral("clipId"), 9}}, user));
        CHECK(r->mayRunNow(QStringLiteral("monitor.seek"), {{QStringLiteral("frame"), 10}}, user));
        CHECK(r->mayRunNow(QStringLiteral("grade.measure"), {{QStringLiteral("clipId"), 5}}, user)); // reads pass
        // an edit that waits keeps the artist's later calls behind it, even those that could pass on their own
        QStringList order;
        r->call(QStringLiteral("audio.mute"), {{QStringLiteral("clipId"), 5}}, user, [&](bool, const QJsonObject &, const QString &) { order << QStringLiteral("a"); });
        r->call(QStringLiteral("audio.mute"), {{QStringLiteral("clipId"), 9}}, user, [&](bool, const QJsonObject &, const QString &) { order << QStringLiteral("b"); });
        CHECK(order.isEmpty());
        r->endHold(hold);
        CHECK(r->heldIds().isEmpty());
        for (int i = 0; i < 20 && order.size() < 2; ++i) {
            QCoreApplication::processEvents();
        }
        CHECK(order == QStringList{QStringLiteral("a"), QStringLiteral("b")});
    }

    SECTION("Merging a proposal moves its open siblings onto the merged version")
    {
        auto mk = [](const QString &id, const QString &state, const QString &orig, const QString &copy) {
            Proposal p;
            p.id = id;
            p.state = state;
            p.originalBin = orig;
            p.copyBin = copy;
            return p;
        };
        const QList<Proposal> list{mk(QStringLiteral("p1"), QStringLiteral("open"), QStringLiteral("10"), QStringLiteral("11")),
                                   mk(QStringLiteral("p2"), QStringLiteral("open"), QStringLiteral("10"), QStringLiteral("12")),
                                   mk(QStringLiteral("p3"), QStringLiteral("discarded"), QStringLiteral("10"), QStringLiteral("13")),
                                   mk(QStringLiteral("p4"), QStringLiteral("open"), QStringLiteral("20"), QStringLiteral("21"))};
        QStringList rebased;
        const QList<Proposal> after = listAfterMerge(list, QStringLiteral("p1"), &rebased);
        CHECK(after.at(0).state == QLatin1String("merged"));
        CHECK(after.at(0).originalBin == QLatin1String("10"));
        CHECK(after.at(1).originalBin == QLatin1String("11")); // starts from the merged version now
        CHECK(after.at(2).originalBin == QLatin1String("10")); // closed proposals keep their history
        CHECK(after.at(3).originalBin == QLatin1String("20")); // other sequences untouched
        CHECK(rebased == QStringList{QStringLiteral("p2")});
        // the other order: p2 merged first moves p1 onto p2's copy
        const QList<Proposal> other = listAfterMerge(list, QStringLiteral("p2"));
        CHECK(other.at(0).originalBin == QLatin1String("12"));
        CHECK(other.at(1).state == QLatin1String("merged"));
        // AC-2: records are matched and rebased by sequence uuid (bin ids are renumbered when a document is reopened)
        {
            const QUuid o = QUuid::createUuid(), c1 = QUuid::createUuid(), c2 = QUuid::createUuid();
            QList<Proposal> u{mk(QStringLiteral("p1"), QStringLiteral("open"), QStringLiteral("10"), QStringLiteral("11")),
                              mk(QStringLiteral("p2"), QStringLiteral("open"), QStringLiteral("99"), QStringLiteral("12"))};
            u[0].original = o;
            u[0].copy = c1;
            u[1].original = o; // same original, stale bin id
            u[1].copy = c2;
            const QList<Proposal> ua = listAfterMerge(u, QStringLiteral("p1"));
            CHECK(ua.at(1).original == c1);
            CHECK(ua.at(1).originalBin == QLatin1String("11"));
            CHECK(Proposal::fromJson(u.at(1).toJson()).copy == c2);
        }
        // a stored record keeps its base through the round trip
        Proposal b = list.at(0);
        b.base = QJsonObject{{QStringLiteral("layout"), QStringLiteral("0:0:0:9:10")}, {QStringLiteral("clips"), QJsonArray()}};
        CHECK(Proposal::fromJson(b.toJson()).base == b.base);
        CHECK(!Proposal::fromJson(list.at(0).toJson()).toJson().contains(QLatin1String("base")));
    }

    SECTION("history.undo_task proves the steps are the task's own commands")
    {
        struct Step : QUndoCommand
        {
            explicit Step(const QString &t) { setText(t); }
        };
        QUndoStack st;
        st.push(new Step(QStringLiteral("before")));
        const int before = st.index();
        st.push(new Step(QStringLiteral("task 1")));
        st.push(new Step(QStringLiteral("task 2")));
        const QList<const QUndoCommand *> task{st.command(before), st.command(before + 1)};
        CHECK(commandsOnTop(&st, task));
        // the reviewers' case: the artist undoes one step and makes an edit of their own; the index is back where it was
        st.undo();
        st.push(new Step(QStringLiteral("artist")));
        CHECK(st.index() == before + 2);
        CHECK(!commandsOnTop(&st, task));
        // an edit on top of the task's steps
        QUndoStack st2;
        st2.push(new Step(QStringLiteral("task")));
        const QList<const QUndoCommand *> t2{st2.command(0)};
        st2.push(new Step(QStringLiteral("artist")));
        CHECK(!commandsOnTop(&st2, t2));
        st2.undo();
        CHECK(commandsOnTop(&st2, t2));
        CHECK(!commandsOnTop(&st2, {}));
        CHECK(!commandsOnTop(nullptr, t2));
    }

    SECTION("Retitling a shoot replaces only the title at the end of a name")
    {
        const QString dash = QStringLiteral(" – ");
        CHECK(retitledName(QStringLiteral("String-out – A"), QStringLiteral("A"), QStringLiteral("Beach"), dash) == QStringLiteral("String-out – Beach"));
        CHECK(retitledName(QStringLiteral("Arcade A"), QStringLiteral("A"), QStringLiteral("Beach"), dash).isEmpty());
        CHECK(retitledName(QStringLiteral("Day 1"), QStringLiteral("Day 1"), QStringLiteral("Lake"), dash) == QStringLiteral("Lake"));
        CHECK(retitledName(QStringLiteral("String-out – Day 12"), QStringLiteral("Day 1"), QStringLiteral("Lake"), dash).isEmpty());
    }

    SECTION("Contact sheets stay bounded: at most 4096 px wide and 32 MP, cells never under 64 px")
    {
        // the defaults are left alone
        SheetLayout l = sheetLayout(12, 4, 320, 16. / 9.);
        CHECK(l.columns == 4);
        CHECK(l.rows == 3);
        CHECK(l.cellWidth == 320);
        CHECK(l.cellHeight == 180);
        CHECK(l.width == 4 * (320 + s_sheetGap) + s_sheetGap);
        // 12 columns of 1920 px (once 23,092 px wide) shrink to the width limit
        l = sheetLayout(64, 12, 1920, 16. / 9.);
        CHECK(l.width <= s_sheetMaxWidth);
        CHECK(qint64(l.width) * l.height <= s_sheetMaxPixels);
        CHECK(l.cellWidth >= 64);
        // 64 cells of 1920 px in 4 columns (once 7,700 x 17,636 = 136 MP) shrink to the pixel limit
        l = sheetLayout(64, 4, 1920, 16. / 9.);
        CHECK(qint64(l.width) * l.height <= s_sheetMaxPixels);
        CHECK(l.cellWidth < 1920);
        CHECK(l.cellHeight == int(qRound(l.cellWidth / (16. / 9.) / 2.)) * 2);
        // a 2.39:1 frame, one column, few cells: no wider than asked; columns never exceed the cells
        l = sheetLayout(2, 12, 1920, 2.39);
        CHECK(l.columns == 2);
        CHECK(l.width <= s_sheetMaxWidth);
        CHECK(sheetLayout(1, 1, 10, 1.0).cellWidth == 64);
        CHECK(sheetLayout(1, 1, 5000, 1.0).cellWidth <= 1920);
        for (int cells : {1, 7, 26, 64}) {
            for (int cols : {1, 4, 12}) {
                for (int w : {64, 320, 960, 1920}) {
                    const SheetLayout x = sheetLayout(cells, cols, w, 2.39);
                    CHECK(x.width <= s_sheetMaxWidth);
                    CHECK(qint64(x.width) * x.height <= s_sheetMaxPixels);
                    CHECK(x.columns * x.rows >= cells);
                }
            }
        }
    }
}
