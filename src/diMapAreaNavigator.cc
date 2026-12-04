/*
 Diana - A Free Meteorological Visualisation Tool

 Copyright (C) 2018-2019 met.no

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

#include "diana_config.h"

#include "diMapAreaNavigator.h"

#include "diEventResult.h"
#include "diMapAreaSetup.h"
#include "diPlotModule.h"

#include <mi_fieldcalc/math_util.h>

#include <puTools/miStringFunctions.h>

#include <QKeyEvent>
#include <QMouseEvent>

#include <cmath>
#include <iomanip>
#include <limits>
#include <locale>
#include <sstream>

#define MILOGGER_CATEGORY "diana.MapAreaNavigator"
#include <miLogger/miLogging.h>

namespace {

// minimum rubberband size for zooming (in pixels)
const float RUBBER_LIMIT = 16;

const float PAN_FRACTION = 1 / 8.0f;
const float ZOOM_FACTOR = 1.3f;

} // anonymous namespace

MapAreaNavigator::MapAreaNavigator(PlotModule* pm)
    : plotm(pm)
    , areaIndex(-1)
    , areaSaved(false)
    , arrowKeyDirection(1)
    , spacePressed(false)
    , panningWithLeftButton(false)
    , rotating(false)
{
}

MapAreaNavigator::~MapAreaNavigator()
{
}

void MapAreaNavigator::areaInsert(bool newArea)
{
  if (newArea && areaSaved) {
    areaSaved = false;
    return;
  }
  if (!newArea) {
    if (areaSaved)
      return;
    else
      areaSaved = true;
  }

  if (areaIndex > -1) {
    areaQ.erase(areaQ.begin() + areaIndex + 1, areaQ.end());
  }
  if (areaQ.size() > 20)
    areaQ.pop_front();
  else
    areaIndex++;

  areaQ.push_back(plotm->getMapArea());
}

void MapAreaNavigator::defineUserArea()
{
  myArea = plotm->getMapArea();
}

void MapAreaNavigator::recallUserArea()
{
  areaInsert(true);
  plotm->setMapArea(myArea);
}

bool MapAreaNavigator::recallPreviousArea()
{
  areaInsert(false);
  if (areaIndex < 1)
    return false;
  areaIndex--;
  plotm->setMapArea(areaQ[areaIndex]);
  return true;
}

bool MapAreaNavigator::recallNextArea()
{
  areaInsert(false);
  if (areaIndex + 2 > int(areaQ.size()))
    return false;
  areaIndex++;
  plotm->setMapArea(areaQ[areaIndex]);
  return true;
}

bool MapAreaNavigator::recallFkeyArea(const std::string& fkey)
{
  Area area;
  if (!MapAreaSetup::instance()->getMapAreaByFkey(fkey, area))
    return false;
  plotm->setMapArea(area);
  return true;
}

void MapAreaNavigator::areaHome()
{
  const bool kca = plotm->isKeepCurrentArea();
  plotm->setKeepCurrentArea(false);
  plotm->defineMapArea();
  plotm->setKeepCurrentArea(kca);
}

void MapAreaNavigator::togglePanStepDirection()
{
  arrowKeyDirection *= -1;
}

void MapAreaNavigator::panStep(int dx, int dy)
{
  if (dx == 0 && dy == 0)
    return;

  areaInsert(true);
  const diutil::PointI& ps = plotm->getPhysSize();
  dx *= arrowKeyDirection * PAN_FRACTION * ps.x();
  dy *= arrowKeyDirection * PAN_FRACTION * ps.y();
  Rectangle r = diutil::translatedRectangle(getPhysRectangle(), dx, dy);
  plotm->setMapAreaFromPhys(r);
}

void MapAreaNavigator::startRubberOrClick(int x, int y, EventResult& res)
{
  plotm->setRubberband(true);
  rubberband.x2 = rubberband.x1 = x;
  rubberband.y2 = rubberband.y1 = y;
  plotm->setRubberbandRectangle(rubberband);

  res.enable_background_buffer = true;
  res.update_background_buffer = false;
  res.repaint = true;
}

void MapAreaNavigator::moveRubberOrClick(int x, int y, EventResult& res)
{
  rubberband.x2 = x;
  rubberband.y2 = y;
  plotm->setRubberbandRectangle(rubberband);

  res.enable_background_buffer = true;
  res.update_background_buffer = false;
  res.action = quick_browsing;
  res.repaint = true;
}

void MapAreaNavigator::stopRubberOrClick(int x, int y, EventResult& res)
{
  float x1 = rubberband.x1, y1 = rubberband.y1, x2 = x, y2 = y;
  if (fabsf(x2 - x1) > RUBBER_LIMIT && fabsf(y2 - y1) > RUBBER_LIMIT) {
    if (plotm->isRubberband()) {
      // define new plotarea, first save the old one
      miutil::sort2(x1, x2);
      miutil::sort2(y1, y2);
      areaInsert(true);
      plotm->setMapAreaFromPhys(Rectangle(x1, y1, x2, y2));

      res.enable_background_buffer = false;
      res.update_background_buffer = true;
      res.repaint = true;
    }
  } else {
    res.enable_background_buffer = false;
    res.update_background_buffer = false;
    res.action = pointclick;
  }

  plotm->setRubberband(false);
}

void MapAreaNavigator::startPanning(int x, int y, EventResult& res)
{
  panPreviousX = x;
  panPreviousY = y;

  areaInsert(true);
  plotm->setPanning(true);
  res.newcursor = paint_move_cursor;
}

void MapAreaNavigator::movePanning(int x, int y, EventResult& res)
{
  const float dx = panPreviousX - x, dy = panPreviousY - y;
  plotm->setMapAreaFromPhys(diutil::translatedRectangle(getPhysRectangle(), dx, dy));
  panPreviousX = x;
  panPreviousY = y;

  res.enable_background_buffer = true;
  res.update_background_buffer = true;
  res.action = quick_browsing;
  res.repaint = true;
  res.newcursor = paint_move_cursor;
}

void MapAreaNavigator::stopPanning(int, int, EventResult& res)
{
  panningWithLeftButton = false;
  plotm->setPanning(false);
  res.newcursor = normal_cursor;
  res.enable_background_buffer = false;
  res.update_background_buffer = false;
  res.repaint = true;
}

bool MapAreaNavigator::rotatedArea(const Area& area, float longitude, float latitude, Area& rotated)
{
  if (!std::isfinite(longitude) || !std::isfinite(latitude) || latitude < -90 || latitude > 90)
    return false;

  const float width = area.R().width(), height = area.R().height();
  if (!std::isfinite(width) || !std::isfinite(height) || width <= 0 || height <= 0)
    return false;

  // Replace complete PROJ tokens, including signed and fractional longitudes.
  // EPSG, WKT, UTM, rotated geographic grids and pipelines must keep their CRS.
  std::istringstream input(area.P().getProj4Definition());
  input.imbue(std::locale::classic());
  std::vector<std::string> tokens;
  std::string token, projection;
  int meridians = 0, projections = 0;
  while (input >> token) {
    if (token.compare(0, 6, "+proj=") == 0) {
      projection = token.substr(6);
      ++projections;
    }
    if (token.compare(0, 6, "+init=") == 0)
      return false;
    if (token.compare(0, 7, "+lon_0=") == 0)
      ++meridians;
    tokens.push_back(token);
  }
  if (projections != 1 || meridians > 1 ||
      (projection != "stere" && projection != "sterea" && projection != "lcc" && projection != "merc" &&
       projection != "eqc" && projection != "aeqd" && projection != "laea" && projection != "ortho" && projection != "gnom"))
    return false;

  longitude = std::remainder(longitude, 360.0f);
  std::ostringstream meridian;
  meridian.imbue(std::locale::classic());
  meridian << "+lon_0=" << std::setprecision(std::numeric_limits<float>::max_digits10) << longitude;

  std::ostringstream definition;
  for (const std::string& t : tokens)
    definition << (t.compare(0, 7, "+lon_0=") == 0 ? meridian.str() : t) << ' ';
  if (!meridians)
    definition << meridian.str();

  Projection newProjection;
  if (!newProjection.setProj4Definition(definition.str()))
    return false;

  float centerX = longitude, centerY = latitude;
  if (!newProjection.convertPoints(Projection::geographic(), 1, &centerX, &centerY) || !std::isfinite(centerX) || !std::isfinite(centerY))
    return false;

  const Rectangle rectangle(centerX - width / 2, centerY - height / 2, centerX + width / 2, centerY + height / 2);
  if (!std::isfinite(rectangle.x1) || !std::isfinite(rectangle.x2) || !std::isfinite(rectangle.y1) || !std::isfinite(rectangle.y2) ||
      rectangle.width() <= 0 || rectangle.height() <= 0)
    return false;

  rotated = Area(newProjection, rectangle);
  return true;
}

bool MapAreaNavigator::rotateAt(int x, int y, EventResult& res)
{
  float longitude, latitude;
  if (!plotm->PhysToGeo(x, y, latitude, longitude))
    return false;

  Area rotated;
  // Use the visible rectangle so changing the central meridian does not zoom.
  if (!rotatedArea(Area(plotm->getMapArea().P(), plotm->getPlotSize()), longitude, latitude, rotated))
    return false;

  areaInsert(true);
  plotm->setMapArea(rotated);
  res.enable_background_buffer = false;
  res.update_background_buffer = true;
  res.repaint = true;
  return true;
}

// keyboard/mouse events
bool MapAreaNavigator::sendMouseEvent(QMouseEvent* me, EventResult& res)
{
  if (me->type() == QEvent::MouseButtonPress) {
    if (me->button() == Qt::LeftButton) {
      if (spacePressed) {
        panningWithLeftButton = true;
        startPanning(me->x(), me->y(), res);
      } else {
        startRubberOrClick(me->x(), me->y(), res);
      }
    } else if (me->button() == Qt::MidButton) {
      panningWithLeftButton = false;
      startPanning(me->x(), me->y(), res);
    } else if (me->button() == Qt::RightButton) {
      // Shift+right click keeps the upstream zoom-out action available.
      rotating = me->modifiers() == Qt::NoModifier;
      if (!rotating)
        res.action = rightclick;
    } else {
      return false;
    }
  } else if (me->type() == QEvent::MouseMove) {
    res.action = browsing;
    if (rotating) {
      res.action = quick_browsing;
    } else if (plotm->isRubberband()) {
      moveRubberOrClick(me->x(), me->y(), res);
    } else if (plotm->isPanning()) {
      movePanning(me->x(), me->y(), res);
    } else {
      return false;
    }
  } else if (me->type() == QEvent::MouseButtonRelease) {
    if (me->button() == Qt::LeftButton) {
      if (panningWithLeftButton)
        stopPanning(me->x(), me->y(), res);
      else if (plotm->isRubberband())
        stopRubberOrClick(me->x(), me->y(), res);
    } else if (me->button() == Qt::MidButton) {
      stopPanning(me->x(), me->y(), res);
    } else if (me->button() == Qt::RightButton) {
      if (rotating)
        rotateAt(me->x(), me->y(), res); // unsupported CRS: keep the view unchanged
      rotating = false;
    } else {
      return false;
    }
  } else if (me->type() == QEvent::MouseButtonDblClick) {
    res.action = doubleclick;
  }
  return true;
}

void MapAreaNavigator::cancelInteraction(EventResult& res)
{
  spacePressed = rotating = false;
  if (plotm->isPanning())
    stopPanning(0, 0, res);
  if (plotm->isRubberband()) {
    plotm->setRubberband(false);
    res.enable_background_buffer = false;
    res.repaint = true;
  }
  panningWithLeftButton = false;
}

bool MapAreaNavigator::sendKeyboardEvent(QKeyEvent* ke, EventResult& res)
{
  if (ke->key() == Qt::Key_Space) {
    // Some platforms generate auto-repeat release/press pairs while held.
    if (!ke->isAutoRepeat()) {
      if (ke->type() == QEvent::KeyRelease)
        spacePressed = false;
      else if (ke->type() == QEvent::KeyPress)
        spacePressed = (ke->modifiers() & ~Qt::ShiftModifier) == 0;
    }
    return true;
  }

  if (ke->type() == QEvent::KeyPress && ke->key() == Qt::Key_Escape && (rotating || panningWithLeftButton || spacePressed)) {
    rotating = spacePressed = false;
    if (panningWithLeftButton)
      stopPanning(0, 0, res);
    return true;
  }

  if (ke->type() != QEvent::KeyPress)
    return false;

  const int key = ke->key();
  if (key == Qt::Key_R && (ke->modifiers() & ~Qt::ShiftModifier) == 0) { // ignore Shift modifier
    togglePanStepDirection();
    // no repaint needed
    return true;
  }

  bool handled = false;
  if ((ke->modifiers() & Qt::AltModifier) == 0) {
    handled = true;
    if (key == Qt::Key_F2) {
      if (ke->modifiers() & Qt::ShiftModifier)
        defineUserArea();
      else
        recallUserArea();
    } else if (key == Qt::Key_F3) {
      recallPreviousArea();
    } else if (key == Qt::Key_F4) {
      recallNextArea();
    } else if (key == Qt::Key_F5) {
      recallFkeyArea("F5");
    } else if (key == Qt::Key_F6) {
      recallFkeyArea("F6");
    } else if (key == Qt::Key_F7) {
      recallFkeyArea("F7");
    } else if (key == Qt::Key_F8) {
      recallFkeyArea("F8");
    } else {
      // if (key == Qt::Key_F9)
      //    METLIBS_LOG_WARN("F9 - not defined");
      // if (key == Qt::Key_F10){
      //    METLIBS_LOG_WARN("Show previus plot (apply)");
      // if (key == Qt::Key_F11){
      //    METLIBS_LOG_WARN("Show next plot (apply)");
      handled = false;
    }
  }

  if (!handled && !(ke->modifiers() & Qt::ControlModifier) && !(ke->modifiers() & Qt::GroupSwitchModifier)) { // "Alt Gr" modifier
    handled = true;
    if (key == Qt::Key_Home)
      areaHome();
    else if (key == Qt::Key_Left)
      panStep(-1, 0);
    else if (key == Qt::Key_Right)
      panStep(+1, 0);
    else if (key == Qt::Key_Down)
      panStep(0, -1);
    else if (key == Qt::Key_Up)
      panStep(0, +1);
    else if (key == Qt::Key_X)
      zoomOut();
    else if (key == Qt::Key_Z)
      zoomIn();
    else
      handled = false;
  }

  if (handled) {
    res.repaint = true;
    res.update_background_buffer = true;
  }
  return handled;
}

void MapAreaNavigator::zoomAt(int steps, float frac_x, float frac_y)
{
  if (steps == 0)
    return;

  const float factor = std::pow(ZOOM_FACTOR, -steps); // factor < 1 => zoom in, > 1 => zoom out

  // get visible map rectangle in map projection coordinates
  const Rectangle& ps = plotm->getPlotSize();

  // convert these to coordinates in map projection
  float we_map_x = ps.x1 + frac_x * ps.width();
  float we_map_y = ps.y1 + frac_y * ps.height();

  // calculate new rectangle such that mouse stays in the same place on the map
  const float left = (we_map_x - ps.x1) * factor;
  const float right = (ps.x2 - we_map_x) * factor;
  const float down = (we_map_y - ps.y1) * factor;
  const float up = (ps.y2 - we_map_y) * factor;
  const Rectangle r(we_map_x - left, we_map_y - down, we_map_x + right, we_map_y + up);
  plotm->setMapAreaFromMap(r);
}

void MapAreaNavigator::zoomOut()
{
  areaInsert(true);
  zoomAt(-1, 0.5, 0.5);
}

void MapAreaNavigator::zoomIn()
{
  areaInsert(true);
  zoomAt(+1, 0.5, 0.5);
}

std::vector<std::string> MapAreaNavigator::writeLog()
{
  // put last area in areaQ
  areaInsert(true);

  std::vector<std::string> vstr;

  // Write self-defined area (F2)
  std::string aa = "name=F2 " + myArea.getAreaString();
  vstr.push_back(aa);

  // Write all araes in list (areaQ)
  for (size_t i = 0; i < areaQ.size(); i++) {
    aa = "name=" + miutil::from_number(int(i)) + " " + areaQ[i].getAreaString();
    vstr.push_back(aa);
  }

  return vstr;
}

void MapAreaNavigator::readLog(const std::vector<std::string>& vstr, const std::string&, const std::string&)
{
  areaQ.clear();
  Area area;
  for (const std::string& l : vstr) {
    if (!area.setAreaFromString(l)) {
      continue;
    }
    if (area.Name() == "F2") {
      myArea = area;
    } else {
      areaQ.push_back(area);
    }
  }

  areaIndex = areaQ.size() - 1;
}

Rectangle MapAreaNavigator::getPhysRectangle() const
{
  const diutil::PointI& ps = plotm->getPhysSize();
  return Rectangle(0, 0, ps.x(), ps.y());
}
