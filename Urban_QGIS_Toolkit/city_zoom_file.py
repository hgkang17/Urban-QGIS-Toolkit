
import json
import urllib.parse
import urllib.request

from qgis.core import (
    QgsCoordinateReferenceSystem,
    QgsCoordinateTransform,
    QgsFields,
    QgsFillSymbol,
    QgsJsonUtils,
    QgsProject,
    QgsRectangle,
    QgsVectorLayer,
)
from qgis.PyQt.QtCore import Qt, QTimer
from qgis.PyQt.QtWidgets import QApplication, QMenu
from qgis.PyQt.QtWidgets import QLineEdit, QVBoxLayout, QWidget, QWidgetAction
from qgis.PyQt.QtWidgets import QAbstractItemView, QFrame, QTreeWidget, QTreeWidgetItem

try:
    from qgis.PyQt.QtGui import QAction
except ImportError:
    from qgis.PyQt.QtWidgets import QAction

from .city_bbox_data import CITY_BBOX

API_URL = "https://api.vworld.kr/req/data?"
BOUNDARY_LAYER_NAME = "시군 경계"
BOUNDARY_PROPERTY = "k_auto/city_boundary"
WGS84 = "EPSG:4326"
MENU_STYLE = """
QMenu { background-color: rgb(255, 255, 255); color: rgb(40, 40, 40); border: 1px solid rgb(200, 200, 210); }
QMenu::item { padding: 4px 24px 4px 12px; background-color: transparent; }
QMenu::item:selected { background-color: rgb(42, 120, 214); color: rgb(255, 255, 255); }
"""


def build_menu_tree(bbox_table=None):
    bbox_table = bbox_table or CITY_BBOX
    tree = {}
    for code in sorted(bbox_table):
        sido, name = bbox_table[code][0], bbox_table[code][1]
        city, _, gu = name.partition(" ")
        tree.setdefault(sido, {}).setdefault(city, []).append((gu, code))

    result = []
    for sido, cities in tree.items():
        city_rows = []
        for city in sorted(cities):
            parts = sorted(cities[city])
            codes = [code for _, code in parts]
            if len(parts) == 1 and not parts[0][0]:
                city_rows.append((city, [(city, codes)]))
            else:
                entries = [(f"{city} 전체", codes)] + [(gu, [code]) for gu, code in parts]
                city_rows.append((city, entries))
        result.append((sido, city_rows))
    return result


def search_entries(tree=None):
    rows = []
    for sido, city_rows in (tree or build_menu_tree()):
        for city, entries in city_rows:
            if len(entries) == 1:
                rows.append((f"{sido} {city}", f"{sido} {city}", entries[0][1]))
                continue
            for label, codes in entries:
                if len(codes) > 1:
                    rows.append((f"{sido} {city}", f"{sido} {city} (전체)", codes))
                else:
                    rows.append((f"{sido} {city} {label}", f"{sido} {city} {label}", codes))
    return rows


def find_cities(query, entries=None, limit=None):
    words = [word for word in query.split() if word]
    if not words:
        return []
    entries = entries if entries is not None else search_entries()
    found = [row for row in entries if all(word in row[1] for word in words)]
    return found[:limit] if limit else found


SEARCH_LIMIT = 30
SEARCH_STYLE = (
    "QLineEdit { background-color: rgb(255, 255, 255); color: rgb(40, 40, 40);"
    " border: 1px solid rgb(173, 173, 173); border-radius: 2px; padding: 3px 4px; }"
    "QLineEdit:focus { border-color: rgb(42, 120, 214); }"
)


TREE_STYLE = (
    "#city_zoom_popup { background-color: rgb(255, 255, 255); border: 1px solid rgb(150, 160, 175); }"
    "QTreeWidget { border: none; border-top: 1px solid rgb(225, 229, 235); color: rgb(40, 40, 40); }"
    "QTreeWidget::item { padding: 2px 2px; }"
    "QTreeWidget::item:selected { background-color: rgb(42, 120, 214); color: white; }"
)
CODES_ROLE = Qt.ItemDataRole.UserRole


class CityZoomPopup(QFrame):

    def __init__(self, dock_widget, iface, button):
        super().__init__(button, Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint)
        self.dock_widget = dock_widget
        self.iface = iface
        self.button = button
        self.setObjectName("city_zoom_popup")
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        self.setStyleSheet(TREE_STYLE)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.setSpacing(4)
        self.search = QLineEdit(self)
        self.search.setObjectName("city_search")
        self.search.setPlaceholderText("시군구 검색 (예: 장안구)")
        self.search.setClearButtonEnabled(True)
        self.search.setStyleSheet(SEARCH_STYLE)
        self.tree = QTreeWidget(self)
        self.tree.setHeaderHidden(True)
        self.tree.setExpandsOnDoubleClick(False)
        self.tree.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.tree.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        layout.addWidget(self.search)
        layout.addWidget(self.tree)
        self.menu_tree = build_menu_tree()
        self.entries = search_entries(self.menu_tree)
        self.search.textChanged.connect(self._refill)
        self.search.returnPressed.connect(self._choose_current)
        self.tree.itemClicked.connect(self._on_clicked)
        self.search.installEventFilter(self)
        QApplication.instance().focusChanged.connect(self._on_focus_changed)
        self._refill("")

    def _refill(self, text):
        self.tree.clear()
        if not text.strip():
            self.tree.setRootIsDecorated(True)
            for sido, city_rows in self.menu_tree:
                sido_item = QTreeWidgetItem(self.tree, [sido])
                for city, entries in city_rows:
                    if len(entries) == 1:
                        label, codes = entries[0]
                        QTreeWidgetItem(sido_item, [label]).setData(0, CODES_ROLE, (f"{sido} {label}", codes))
                        continue
                    city_item = QTreeWidgetItem(sido_item, [city])
                    for label, codes in entries:
                        title = f"{sido} {city}" if len(codes) > 1 else f"{sido} {city} {label}"
                        QTreeWidgetItem(city_item, [label]).setData(0, CODES_ROLE, (title, codes))
            return
        self.tree.setRootIsDecorated(False)
        found = find_cities(text, self.entries)
        if not found:
            item = QTreeWidgetItem(self.tree, ["찾는 시군구가 없습니다"])
            item.setFlags(Qt.ItemFlag.NoItemFlags)
            return
        for title, label, codes in found[:SEARCH_LIMIT]:
            QTreeWidgetItem(self.tree, [label]).setData(0, CODES_ROLE, (title, codes))
        if len(found) > SEARCH_LIMIT:
            more = QTreeWidgetItem(self.tree, [f"… 외 {len(found) - SEARCH_LIMIT}곳 (검색어를 더 넣어 주세요)"])
            more.setFlags(Qt.ItemFlag.NoItemFlags)
        self.tree.setCurrentItem(self.tree.topLevelItem(0))

    def _on_clicked(self, item, _column=0):
        target = item.data(0, CODES_ROLE)
        if target is None:
            item.setExpanded(not item.isExpanded())
            return
        self._zoom(target)

    def _choose_current(self):
        item = self.tree.currentItem()
        if item is None or item.data(0, CODES_ROLE) is None:
            item = next((self.tree.topLevelItem(i) for i in range(self.tree.topLevelItemCount())
                         if self.tree.topLevelItem(i).data(0, CODES_ROLE) is not None), None)
        if item is not None:
            self._on_clicked(item)

    def _zoom(self, target):
        title, codes = target
        self.close()
        zoom_to_city(self.dock_widget, self.iface, codes, title)

    def open(self):
        self.resize(max(self.button.width(), 260), 380)
        self.move(self.button.mapToGlobal(self.button.rect().bottomLeft()))
        self.show()
        self.raise_()
        self.activateWindow()
        self.search.setFocus()

    def eventFilter(self, watched, event):
        if watched is self.search and event.type() == event.Type.KeyPress:
            if event.key() in (Qt.Key.Key_Up, Qt.Key.Key_Down, Qt.Key.Key_PageUp, Qt.Key.Key_PageDown):
                QApplication.sendEvent(self.tree, event)
                return True
        return super().eventFilter(watched, event)

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape:
            self.close()
            return
        super().keyPressEvent(event)

    def _on_focus_changed(self, _old, new):
        if not self.isVisible():
            return
        if new is None:
            QTimer.singleShot(0, self._close_if_inactive)
        elif new is not self and not self.isAncestorOf(new):
            self.close()

    def _close_if_inactive(self):
        if self.isVisible() and not self.isActiveWindow():
            self.close()

    def closeEvent(self, event):
        try:
            QApplication.instance().focusChanged.disconnect(self._on_focus_changed)
        except (TypeError, RuntimeError):
            pass
        super().closeEvent(event)


def show_city_menu(dock_widget, iface, button):
    previous = getattr(dock_widget, "_city_zoom_popup", None)
    try:
        if previous is not None and previous.isVisible():
            previous.close()
            return None
    except RuntimeError:
        pass
    popup = CityZoomPopup(dock_widget, iface, button)
    dock_widget._city_zoom_popup = popup
    popup.open()
    return popup


def show_city_menu_legacy(dock_widget, iface, button):
    menu = QMenu(button)
    menu.setStyleSheet(MENU_STYLE)

    holder = QWidget(menu)
    holder_layout = QVBoxLayout(holder)
    holder_layout.setContentsMargins(6, 4, 6, 4)
    search = QLineEdit(holder)
    search.setObjectName("city_search")
    search.setPlaceholderText("시군구 검색 (예: 장안구)")
    search.setClearButtonEnabled(True)
    search.setMinimumWidth(200)
    search.setStyleSheet(SEARCH_STYLE)
    holder_layout.addWidget(search)
    search_action = QWidgetAction(menu)
    search_action.setDefaultWidget(holder)
    menu.addAction(search_action)
    menu.addSeparator()

    tree = build_menu_tree()
    browse_actions = []
    for sido, city_rows in tree:
        sido_menu = menu.addMenu(sido)
        browse_actions.append(sido_menu.menuAction())
        for city, entries in city_rows:
            if len(entries) == 1:
                label, codes = entries[0]
                _add_action(sido_menu, label, dock_widget, iface, codes, f"{sido} {label}")
            else:
                city_menu = sido_menu.addMenu(city)
                for label, codes in entries:
                    title = f"{sido} {city}" if len(codes) > 1 else f"{sido} {city} {label}"
                    _add_action(city_menu, label, dock_widget, iface, codes, title)

    entries = search_entries(tree)
    result_actions = []

    def update_results(text):
        for action in result_actions:
            menu.removeAction(action)
            action.deleteLater()
        result_actions.clear()
        searching = bool(text.strip())
        for action in browse_actions:
            action.setVisible(not searching)
        if not searching:
            return
        found = find_cities(text, entries)
        if not found:
            empty = QAction("찾는 시군구가 없습니다", menu)
            empty.setEnabled(False)
            result_actions.append(empty)
        for title, label, codes in found[:SEARCH_LIMIT]:
            action = QAction(label, menu)
            action.triggered.connect(lambda _checked=False, c=codes, t=title: zoom_to_city(dock_widget, iface, c, t))
            result_actions.append(action)
        if len(found) > SEARCH_LIMIT:
            more = QAction(f"… 외 {len(found) - SEARCH_LIMIT}곳 (검색어를 더 넣어 주세요)", menu)
            more.setEnabled(False)
            result_actions.append(more)
        menu.insertActions(browse_actions[0] if browse_actions else None, result_actions)

    def run_first():
        if menu.activeAction() in result_actions:
            return
        targets = [action for action in result_actions if action.isEnabled()]
        if targets:
            menu.close()
            targets[0].trigger()

    search.textChanged.connect(update_results)
    search.returnPressed.connect(run_first)
    QTimer.singleShot(0, search.setFocus)
    menu.exec(button.mapToGlobal(button.rect().bottomLeft()))


def _add_action(menu, label, dock_widget, iface, codes, title):
    action = menu.addAction(label)
    action.triggered.connect(lambda _checked=False, c=codes, t=title: zoom_to_city(dock_widget, iface, c, t))


def zoom_to_city(dock_widget, iface, codes, title):
    api_key = ""
    if hasattr(dock_widget, "input_API") and dock_widget.input_API:
        api_key = dock_widget.input_API.text().strip()

    if api_key:
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            features = fetch_boundary_features(codes, api_key)
        except Exception as error:
            features = []
            print(f"[WARN] 시군 경계 API 실패, 저장된 범위로 이동합니다: {error}")
            iface.messageBar().pushWarning("시군 확대", f"경계를 받지 못해 저장된 범위로만 이동합니다. ({error})")
        finally:
            QApplication.restoreOverrideCursor()
        if features:
            layer = show_boundary_layer(features, title)
            _zoom_to_wgs84_rect(iface, layer.extent())
            print(f"[OK] {title} 경계로 이동했습니다.")
            return

    rect = saved_rect(codes)
    if rect is None:
        iface.messageBar().pushWarning("시군 확대", f"{title} 범위 자료가 없습니다.")
        return
    _zoom_to_wgs84_rect(iface, rect)
    if not api_key:
        print(f"[OK] {title} 저장 범위로 이동(경계 표시는 설정 탭 API 키 필요)")


def saved_rect(codes):
    rows = [CITY_BBOX[code] for code in codes if code in CITY_BBOX]
    if not rows:
        return None
    return QgsRectangle(min(r[2] for r in rows), min(r[3] for r in rows),
                        max(r[4] for r in rows), max(r[5] for r in rows))


def _zoom_to_wgs84_rect(iface, rect):
    canvas = iface.mapCanvas()
    transform = QgsCoordinateTransform(QgsCoordinateReferenceSystem(WGS84),
                                       canvas.mapSettings().destinationCrs(), QgsProject.instance())
    target = transform.transformBoundingBox(rect)
    target.scale(1.05)
    canvas.setExtent(target)
    canvas.refresh()


def fetch_boundary_features(codes, api_key, urlopen=None):
    urlopen = urlopen or urllib.request.urlopen
    features = []
    for code in codes:
        params = {
            "service": "data", "request": "GetFeature", "format": "json", "size": "10",
            "data": "LT_C_ADSIGG_INFO", "attrFilter": f"sig_cd:=:{code}",
            "crs": WGS84, "geometry": "true", "attribute": "true",
            "key": api_key, "domain": "localhost",
        }
        request = urllib.request.Request(API_URL + urllib.parse.urlencode(params),
                                         headers={"User-Agent": "Mozilla/5.0"})
        try:
            with urlopen(request, timeout=20) as response:
                data = json.loads(response.read().decode("utf-8"))
        except Exception as error:
            raise RuntimeError("VWorld 요청 실패") from error
        root = data.get("response", {})
        if root.get("status") == "NOT_FOUND":
            continue
        if root.get("status") != "OK":
            raise RuntimeError(root.get("error", {}).get("text", "VWorld 응답 오류"))
        features.extend(root.get("result", {}).get("featureCollection", {}).get("features", []))
    return features


def show_boundary_layer(features, title):
    layer = _find_boundary_layer()
    if layer is None:
        layer = QgsVectorLayer(f"MultiPolygon?crs={WGS84}", BOUNDARY_LAYER_NAME, "memory")
        layer.setCustomProperty(BOUNDARY_PROPERTY, True)
        symbol = QgsFillSymbol.createSimple({
            "style": "no",
            "outline_color": "255,0,0,255",
            "outline_width": "0.8",
            "outline_width_unit": "MM",
        })
        layer.renderer().setSymbol(symbol)
        QgsProject.instance().addMapLayer(layer, False)
        QgsProject.instance().layerTreeRoot().insertLayer(0, layer)

    provider = layer.dataProvider()
    provider.deleteFeatures([f.id() for f in layer.getFeatures()])
    geojson = json.dumps({"type": "FeatureCollection", "features": features})
    new_features = QgsJsonUtils.stringToFeatureList(geojson, QgsFields())
    provider.addFeatures(new_features)
    layer.updateExtents()
    layer.setName(f"{BOUNDARY_LAYER_NAME} ({title})")
    layer.triggerRepaint()
    return layer


def _find_boundary_layer():
    for layer in QgsProject.instance().mapLayers().values():
        if layer.customProperty(BOUNDARY_PROPERTY):
            return layer
    return None
