
from qgis.PyQt import QtCore, QtWidgets

from . import continuous_theme_file as theme

REGION_COMBO_PAIRS = (
    ("combo_theme_province", "combo_theme_district"),
    ("combo_farm_province", "combo_farm_district"),
    ("combo_eco_province", "combo_eco_district"),
    ("combo_river_province", "combo_river_district"),
    ("combo_road_province", "combo_road_district"),
    ("combo_jibun_province", "combo_jibun_district"),
    ("combo_elevation_province", "combo_elevation_district"),
    ("combo_topo_province", "combo_topo_district"),
)
SEARCH_LIMIT = 30


def province_entry(text):
    for entry in theme.PROVINCES:
        if text == entry[0] or text in entry[1]:
            return entry
    return None


def district_names(province_text):
    entry = province_entry(province_text)
    if entry is None:
        return []
    names = []
    for name in theme.province_cities(entry[4]) + theme.cadastral_district_names(entry[4]):
        if name and name not in names:
            names.append(name)
    return names


def search_entries():
    entries = {}
    for entry in theme.PROVINCES:
        province = entry[0]
        entries.setdefault(province, (province, None))
        for name in district_names(province):
            entries.setdefault(f"{province} {name}", (province, name))
    return entries


def search_keys(entries):
    keys = {}
    for label, (province, _name) in entries.items():
        entry = province_entry(province)
        aliases = (entry[1] + (entry[4],)) if entry is not None else ()
        keys[label] = " ".join((label,) + tuple(aliases))
    return keys


def find_regions(query, labels, limit=SEARCH_LIMIT, keys=None):
    words = query.split()
    if not words:
        return []
    keys = keys or {}
    found = [label for label in labels if all(word in keys.get(label, label) for word in words)]
    return found[:limit] if limit else found


def best_district_index(combo, name):
    index = combo.findText(name)
    if index >= 0:
        return index
    index = combo.findText(f"{name} 전체")
    if index >= 0:
        return index
    for row in range(combo.count()):
        item = combo.itemText(row)
        if item and name.startswith(item + " "):
            return row
    return -1


def province_index(combo, province):
    wanted = province_entry(province)
    for row in range(combo.count()):
        text = combo.itemText(row)
        if text == province or (wanted is not None and province_entry(text) is wanted):
            return row
    return -1


SEARCH_STYLE = (
    "QLineEdit { background-color: rgb(255, 255, 255); color: rgb(40, 40, 40);"
    " border: 1px solid rgb(190, 198, 210); border-radius: 3px; padding: 3px 5px; }"
    "QLineEdit:focus { border-color: rgb(42, 120, 214); }"
)
POPUP_STYLE = (
    "#region_search_popup { background-color: rgb(255, 255, 255); border: 1px solid rgb(150, 160, 175); }"
    "QListWidget { border: none; border-top: 1px solid rgb(225, 229, 235); }"
    "QListWidget::item { padding: 2px 4px; }"
    "QListWidget::item:selected { background-color: rgb(42, 120, 214); color: white; }"
)
VISIBLE_ROWS = 12


PLACEHOLDERS = {
    "district": "시군구 검색 (예: 장안구)",
    "province": "시도·시군구 검색 (예: 경북, 과천)",
}


class RegionSearchPopup(QtWidgets.QFrame):

    def __init__(self, owner, combo=None, kind="district"):
        combo = combo if combo is not None else owner.district_combo
        super().__init__(combo,
                         QtCore.Qt.WindowType.Tool | QtCore.Qt.WindowType.FramelessWindowHint)
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_InputMethodEnabled, True)
        self.owner = owner
        self.combo = combo
        self.setObjectName("region_search_popup")
        self.setStyleSheet(POPUP_STYLE)
        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.setSpacing(4)
        self.edit = QtWidgets.QLineEdit(self)
        self.edit.setObjectName("input_region_search")
        self.edit.setPlaceholderText(PLACEHOLDERS[kind])
        self.edit.setToolTip(
            "시도·시군구 이름 일부를 넣으면 전국에서 찾아 보여 줍니다. 고르면 시도·시군구 칸을 함께 맞춥니다."
            " (예: 경북, 과천, 장안구, 경기 광주)"
        )
        self.edit.setClearButtonEnabled(True)
        self.edit.setStyleSheet(SEARCH_STYLE)
        self.list = QtWidgets.QListWidget(self)
        self.list.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        layout.addWidget(self.edit)
        layout.addWidget(self.list)
        self.searching = False
        self.edit.textChanged.connect(self._refill)
        self.edit.returnPressed.connect(self._choose_current)
        self.list.itemClicked.connect(lambda _item: self._choose_current())
        self.edit.installEventFilter(self)
        QtWidgets.QApplication.instance().focusChanged.connect(self._on_focus_changed)

    def open(self):
        combo = self.combo
        self.edit.clear()
        self._refill("")
        row_height = max(self.list.sizeHintForRow(0), combo.fontMetrics().height() + 4)
        self.list.setFixedHeight(row_height * VISIBLE_ROWS + 4)
        width = max(combo.width(), 240)
        self.resize(width, self.sizeHint().height())
        point = combo.mapToGlobal(QtCore.QPoint(0, combo.height()))
        screen = combo.screen().availableGeometry() if combo.screen() else None
        if screen is not None and point.y() + self.height() > screen.bottom():
            point = combo.mapToGlobal(QtCore.QPoint(0, -self.height()))
        self.move(point)
        self.show()
        self.raise_()
        self.activateWindow()
        self.edit.setFocus()

    def _on_focus_changed(self, _old, new):
        if not self.isVisible():
            return
        if new is None:
            QtCore.QTimer.singleShot(0, self._hide_if_inactive)
            return
        if new is not self and not self.isAncestorOf(new):
            self.hide()

    def _hide_if_inactive(self):
        if self.isVisible() and not self.isActiveWindow():
            self.hide()

    def keyPressEvent(self, event):
        if event.key() == QtCore.Qt.Key.Key_Escape:
            self.hide()
            self.combo.setFocus()
            return
        super().keyPressEvent(event)

    def _refill(self, text):
        self.list.clear()
        found = find_regions(text, self.owner.entries, keys=self.owner.keys)
        self.searching = bool(text.split())
        if self.searching:
            self.list.addItems(found)
            if found:
                self.list.setCurrentRow(0)
            return
        combo = self.combo
        self.list.addItems([combo.itemText(row) for row in range(combo.count())])
        if combo.currentIndex() >= 0:
            self.list.setCurrentRow(combo.currentIndex())
            self.list.scrollToItem(self.list.currentItem(), QtWidgets.QAbstractItemView.ScrollHint.PositionAtCenter)

    def _choose_current(self):
        row = self.list.currentRow()
        if row < 0:
            return
        text = self.list.item(row).text()
        self.hide()
        if self.searching:
            self.owner.apply(text)
        else:
            self.combo.setCurrentIndex(row)

    def eventFilter(self, watched, event):
        if watched is self.edit and event.type() == QtCore.QEvent.Type.KeyPress:
            key = event.key()
            if key in (QtCore.Qt.Key.Key_Up, QtCore.Qt.Key.Key_Down,
                       QtCore.Qt.Key.Key_PageUp, QtCore.Qt.Key.Key_PageDown):
                QtWidgets.QApplication.sendEvent(self.list, event)
                return True
        return super().eventFilter(watched, event)


class RegionSearch(QtCore.QObject):

    def __init__(self, province_combo, district_combo, before_apply=None):
        super().__init__(district_combo)
        self.province_combo = province_combo
        self.district_combo = district_combo
        self.before_apply = before_apply
        self.entries = search_entries()
        self.keys = search_keys(self.entries)
        self.popup = RegionSearchPopup(self)
        self.province_popup = RegionSearchPopup(self, province_combo, "province")
        self.popups = {district_combo: self.popup, province_combo: self.province_popup}
        district_combo.installEventFilter(self)
        province_combo.installEventFilter(self)

    def eventFilter(self, watched, event):
        popup = self.popups.get(watched)
        if popup is not None and watched.isEnabled():
            kind = event.type()
            if kind == QtCore.QEvent.Type.MouseButtonPress and event.button() == QtCore.Qt.MouseButton.LeftButton:
                popup.open()
                return True
            if kind == QtCore.QEvent.Type.KeyPress:
                key = event.key()
                alt = bool(event.modifiers() & QtCore.Qt.KeyboardModifier.AltModifier)
                if key in (QtCore.Qt.Key.Key_F4, QtCore.Qt.Key.Key_Space) or (
                        alt and key in (QtCore.Qt.Key.Key_Down, QtCore.Qt.Key.Key_Up)):
                    popup.open()
                    return True
        return super().eventFilter(watched, event)

    def apply(self, label):
        found = self.entries.get(label)
        if found is None:
            return None
        province, name = found
        if self.before_apply is not None:
            self.before_apply()
        if not self.province_combo.isEnabled():
            return None
        row = province_index(self.province_combo, province)
        if row < 0:
            return None
        if self.province_combo.currentIndex() != row:
            self.province_combo.setCurrentIndex(row)
        if name and self.district_combo is not None and self.district_combo.isEnabled():
            index = best_district_index(self.district_combo, name)
            if index >= 0:
                self.district_combo.setCurrentIndex(index)
        return province, name


def _topo_district_mode(dock):
    def switch():
        controller = getattr(dock, "topo_map_controller", None)
        radio = getattr(controller, "rb_district", None)
        if radio is not None and radio.isEnabled() and not radio.isChecked():
            radio.setChecked(True)
    return switch


def install_region_search(dock):
    searches = {}
    for province_name, district_name in REGION_COMBO_PAIRS:
        province = getattr(dock, province_name, None)
        district = getattr(dock, district_name, None)
        if province is None or district is None:
            continue
        hook = _topo_district_mode(dock) if district_name == "combo_topo_district" else None
        searches[district_name] = RegionSearch(province, district, hook)
    return searches
