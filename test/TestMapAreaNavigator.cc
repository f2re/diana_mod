/*
  Diana - A Free Meteorological Visualisation Tool

  Copyright (C) 2020-2022 met.no

  Contact information:
  Norwegian Meteorological Institute
  Box 43 Blindern
  0313 OSLO
  NORWAY
  email: diana@met.no

  This file is part of Diana

  Diana is free software; you can redistribute it and/or modify
  it under the terms of the GNU General Public License as published by
  the Free Software Foundation; either version 2 of the License, or
  (at your option) any later version.

  Diana is distributed in the hope that it will be useful,
  but WITHOUT ANY WARRANTY; without even the implied warranty of
  MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the
  GNU General Public License for more details.

  You should have received a copy of the GNU General Public License
  along with Diana; if not, write to the Free Software
  Foundation, Inc., 51 Franklin St, Fifth Floor, Boston, MA  02110-1301  USA
*/

#include <diController.h>
#include <diEventResult.h>
#include <diMapAreaNavigator.h>
#include <diMainPaintable.h>
#include <qtMainUiEventHandler.h>
#include <diPlotModule.h>

#include <QApplication>
#include <QFocusEvent>
#include <QKeyEvent>
#include <QWidget>
#include <QMouseEvent>

#include <gtest/gtest.h>

#include <limits>

namespace {

Area polarArea()
{
  return Area(Projection("+proj=stere +lat_0=90 +lat_ts=60 +lon_0=10 +R=6371000 +units=m +no_defs"),
              Rectangle(-1000000, -3800000, 1000000, -2300000));
}

void expectCenteredAt(const Area& area, float longitude, float latitude)
{
  float x = (area.R().x1 + area.R().x2) / 2;
  float y = (area.R().y1 + area.R().y2) / 2;
  ASSERT_TRUE(area.P().convertToGeographic(1, &x, &y));
  EXPECT_NEAR(longitude, x, 1e-4);
  EXPECT_NEAR(latitude, y, 1e-4);
}

class MapAreaNavigation : public ::testing::Test
{
protected:
  void SetUp() override
  {
    plot = PlotModule::instance();
    plot->setMapArea(polarArea());
    plot->setPhysSize(800, 600);
  }

  EventResult key(QEvent::Type type, int code, bool autorepeat = false)
  {
    QKeyEvent event(type, code, Qt::NoModifier, QString(), autorepeat);
    EventResult result;
    controller.sendKeyboardEvent(&event, result);
    return result;
  }

  EventResult mouse(QEvent::Type type, int x, int y, Qt::MouseButton button, Qt::MouseButtons buttons,
                    Qt::KeyboardModifiers modifiers = Qt::NoModifier)
  {
    QMouseEvent event(type, QPoint(x, y), button, buttons, modifiers);
    EventResult result;
    controller.sendMouseEvent(&event, result);
    return result;
  }

  Controller controller;
  PlotModule* plot;
};

} // namespace

TEST(MapAreaRotation, SignedFractionalLongitudeAndScale)
{
  const Area original = polarArea();
  Area rotated;
  ASSERT_TRUE(MapAreaNavigator::rotatedArea(original, -73.625f, 64.5f, rotated));
  EXPECT_NE(std::string::npos, rotated.P().getProj4Definition().find("+lon_0=-73.625"));
  EXPECT_FLOAT_EQ(original.R().width(), rotated.R().width());
  EXPECT_FLOAT_EQ(original.R().height(), rotated.R().height());
  expectCenteredAt(rotated, -73.625f, 64.5f);

  // Repeated rotation must replace a negative fractional parameter as well.
  Area twice;
  ASSERT_TRUE(MapAreaNavigator::rotatedArea(rotated, 20.375f, 60.25f, twice));
  EXPECT_NE(std::string::npos, twice.P().getProj4Definition().find("+lon_0=20.375"));
  expectCenteredAt(twice, 20.375f, 60.25f);
}

TEST(MapAreaRotation, GreenwichIsNotOffset)
{
  Area rotated;
  ASSERT_TRUE(MapAreaNavigator::rotatedArea(polarArea(), 0, 60, rotated));
  expectCenteredAt(rotated, 0, 60);
}

TEST(MapAreaRotation, DefaultCentralMeridian)
{
  const Area original(Projection("+proj=merc +datum=WGS84 +units=m +no_defs"), Rectangle(-1000, -1000, 1000, 1000));
  Area rotated;
  ASSERT_TRUE(MapAreaNavigator::rotatedArea(original, 190.25f, 50, rotated));
  EXPECT_NE(std::string::npos, rotated.P().getProj4Definition().find("+lon_0=-169.75"));
  expectCenteredAt(rotated, -169.75f, 50);
}

TEST(MapAreaRotation, InvalidInputLeavesOutputUnchanged)
{
  Area result = polarArea();
  const Area original = result;
  const Area utm(Projection("+proj=utm +zone=33 +datum=WGS84 +units=m +no_defs"), original.R());
  EXPECT_FALSE(MapAreaNavigator::rotatedArea(utm, 5, 60, result));
  EXPECT_EQ(original, result);
  const Area geographic(Projection("+proj=longlat +datum=WGS84"), Rectangle(-20, 30, 20, 70));
  EXPECT_FALSE(MapAreaNavigator::rotatedArea(geographic, 5, 60, result));
  EXPECT_EQ(original, result);
  EXPECT_FALSE(MapAreaNavigator::rotatedArea(original, std::numeric_limits<float>::quiet_NaN(), 60, result));
  EXPECT_FALSE(MapAreaNavigator::rotatedArea(original, 5, 95, result));
  EXPECT_FALSE(MapAreaNavigator::rotatedArea(Area(original.P(), Rectangle(0, 0, 0, 100)), 5, 60, result));
  EXPECT_EQ(original, result);
}

TEST_F(MapAreaNavigation, SpacePanStartsImmediatelyAndPreservesHistory)
{
  const Area original = plot->getMapArea();
  key(QEvent::KeyPress, Qt::Key_Space);
  mouse(QEvent::MouseButtonPress, 400, 300, Qt::LeftButton, Qt::LeftButton);
  ASSERT_TRUE(plot->isPanning());
  EXPECT_FALSE(plot->isRubberband());
  mouse(QEvent::MouseMove, 450, 330, Qt::NoButton, Qt::LeftButton);
  EXPECT_NE(original, plot->getMapArea());
  EXPECT_FLOAT_EQ(original.R().width(), plot->getMapArea().R().width());

  // Releasing Space before the mouse must still finish a pan, not zoom/click.
  key(QEvent::KeyRelease, Qt::Key_Space);
  const EventResult release = mouse(QEvent::MouseButtonRelease, 450, 330, Qt::LeftButton, Qt::NoButton);
  EXPECT_FALSE(plot->isPanning());
  EXPECT_NE(pointclick, release.action);
  key(QEvent::KeyPress, Qt::Key_F3);
  EXPECT_EQ(original, plot->getMapArea());
}

TEST_F(MapAreaNavigation, AutoRepeatDoesNotReleaseSpace)
{
  key(QEvent::KeyPress, Qt::Key_Space);
  key(QEvent::KeyRelease, Qt::Key_Space, true);
  mouse(QEvent::MouseButtonPress, 400, 300, Qt::LeftButton, Qt::LeftButton);
  EXPECT_TRUE(plot->isPanning());
  mouse(QEvent::MouseButtonRelease, 400, 300, Qt::LeftButton, Qt::NoButton);
  key(QEvent::KeyRelease, Qt::Key_Space);
  mouse(QEvent::MouseButtonPress, 400, 300, Qt::LeftButton, Qt::LeftButton);
  EXPECT_FALSE(plot->isPanning());
  EXPECT_TRUE(plot->isRubberband());
  mouse(QEvent::MouseButtonRelease, 400, 300, Qt::LeftButton, Qt::NoButton);
}

TEST_F(MapAreaNavigation, RightClickRotatesAndCanBeUndone)
{
  const Area original = plot->getMapArea();
  const Rectangle visible = plot->getPlotSize();
  float latitude, longitude;
  ASSERT_TRUE(plot->PhysToGeo(600, 350, latitude, longitude));
  EXPECT_EQ(no_action, mouse(QEvent::MouseButtonPress, 600, 350, Qt::RightButton, Qt::RightButton).action);
  const EventResult release = mouse(QEvent::MouseButtonRelease, 600, 350, Qt::RightButton, Qt::NoButton);
  EXPECT_TRUE(release.repaint);
  expectCenteredAt(plot->getMapArea(), longitude, latitude);
  EXPECT_NEAR(visible.width(), plot->getPlotSize().width(), 1);
  EXPECT_NEAR(visible.height(), plot->getPlotSize().height(), 1);
  key(QEvent::KeyPress, Qt::Key_F3);
  EXPECT_EQ(original, plot->getMapArea());
}

TEST_F(MapAreaNavigation, UnsupportedProjectionDoesNotRotateOrZoom)
{
  const Area original(Projection("+proj=utm +zone=33 +datum=WGS84 +units=m +no_defs"), Rectangle(400000, 6600000, 600000, 6750000));
  plot->setMapArea(original);
  EXPECT_EQ(no_action, mouse(QEvent::MouseButtonPress, 400, 300, Qt::RightButton, Qt::RightButton).action);
  const EventResult release = mouse(QEvent::MouseButtonRelease, 400, 300, Qt::RightButton, Qt::NoButton);
  EXPECT_EQ(no_action, release.action);
  EXPECT_FALSE(release.repaint);
  EXPECT_EQ(original, plot->getMapArea());
}

TEST_F(MapAreaNavigation, ShiftRightClickKeepsUpstreamZoomAction)
{
  const Area original = plot->getMapArea();
  EXPECT_EQ(rightclick, mouse(QEvent::MouseButtonPress, 400, 300, Qt::RightButton, Qt::RightButton, Qt::ShiftModifier).action);
  mouse(QEvent::MouseButtonRelease, 400, 300, Qt::RightButton, Qt::NoButton, Qt::ShiftModifier);
  EXPECT_EQ(original, plot->getMapArea());
}

TEST_F(MapAreaNavigation, EscapeCancelsRotation)
{
  const Area original = plot->getMapArea();
  mouse(QEvent::MouseButtonPress, 600, 350, Qt::RightButton, Qt::RightButton);
  key(QEvent::KeyPress, Qt::Key_Escape);
  mouse(QEvent::MouseButtonRelease, 600, 350, Qt::RightButton, Qt::NoButton);
  EXPECT_EQ(original, plot->getMapArea());
}

TEST_F(MapAreaNavigation, CanvasReservesSpaceAndClearsStateOnFocusLoss)
{
  MainPaintable paintable(&controller);
  MainUiEventHandler handler(&paintable);
  QWidget canvas;
  canvas.installEventFilter(&handler);

  QKeyEvent shortcut(QEvent::ShortcutOverride, Qt::Key_Space, Qt::NoModifier);
  shortcut.ignore();
  QApplication::sendEvent(&canvas, &shortcut);
  EXPECT_TRUE(shortcut.isAccepted());

  key(QEvent::KeyPress, Qt::Key_Space);
  mouse(QEvent::MouseButtonPress, 400, 300, Qt::LeftButton, Qt::LeftButton);
  ASSERT_TRUE(plot->isPanning());
  QFocusEvent focusOut(QEvent::FocusOut);
  QApplication::sendEvent(&canvas, &focusOut);
  EXPECT_FALSE(plot->isPanning());
  mouse(QEvent::MouseButtonPress, 400, 300, Qt::LeftButton, Qt::LeftButton);
  EXPECT_FALSE(plot->isPanning());
  EXPECT_TRUE(plot->isRubberband());
  mouse(QEvent::MouseButtonRelease, 400, 300, Qt::LeftButton, Qt::NoButton);
}
