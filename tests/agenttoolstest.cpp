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

#include <QJsonArray>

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
}
