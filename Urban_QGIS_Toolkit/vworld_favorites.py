
import json

from qgis.core import QgsApplication, QgsSettings
from qgis.PyQt.QtCore import QEvent, QObject, QSize, Qt
from qgis.PyQt.QtGui import QColor, QPainter, QPixmap, QStandardItem
from qgis.PyQt.QtWidgets import QApplication, QFrame, QGraphicsOpacityEffect, QLabel, QMenu

SETTINGS_KEY = "khg_plugin/vworld_favorites"
FAVORITES_ROOT_DATA = "vworld_favorites"
PATH_ROLE = Qt.ItemDataRole.UserRole + 1
SOURCE_LABELS = {"vworld_2d": "2D", "vworld_wfs": "WFS"}


def item_path(item):
    path = []
    while item is not None:
        path.insert(0, item.text())
        item = item.parent()
    return path


def top_ancestor(item):
    while item.parent() is not None:
        item = item.parent()
    return item


def find_item_by_path(model, path):
    parent = model.invisibleRootItem()
    item = None
    for name in path:
        item = None
        for row in range(parent.rowCount()):
            child = parent.child(row)
            if child.text() == name:
                item = child
                break
        if item is None:
            return None
        parent = item
    return item


class _FavoriteReorder(QObject):

    def __init__(self, favorites):
        super().__init__(favorites.tree)
        self.favorites = favorites
        self.source_row = None
        self.press_pos = None
        self.dragging = False
        viewport = favorites.tree.viewport()
        self.indicator = QFrame(viewport)
        self.indicator.setStyleSheet("background-color: rgb(42, 120, 214); border: none;")
        self.indicator.hide()
        self.ghost = QLabel(viewport)
        self.ghost.setStyleSheet(
            "background-color: rgba(42, 120, 214, 40); border: 1px solid rgb(42, 120, 214);"
            "border-radius: 4px; padding: 2px 6px; color: rgb(30, 30, 30);")
        self.ghost.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.ghost.hide()

    def _start_drag(self):
        item = self.favorites.root.child(self.source_row)
        icon = item.icon()
        size = self.favorites.tree.iconSize()
        if size.width() <= 0:
            size = QSize(16, 16)
        pixmap = icon.pixmap(size) if not icon.isNull() else None
        html = item.text()
        self.ghost.setText(html)
        if pixmap is not None and not pixmap.isNull():
            text_width = self.ghost.fontMetrics().horizontalAdvance(html)
            height = max(pixmap.height(), self.ghost.fontMetrics().height())
            canvas = QPixmap(pixmap.width() + 6 + text_width + 2, height)
            canvas.fill(Qt.GlobalColor.transparent)
            painter = QPainter(canvas)
            painter.drawPixmap(0, (height - pixmap.height()) // 2, pixmap)
            painter.setPen(QColor(30, 30, 30))
            painter.setFont(self.ghost.font())
            painter.drawText(pixmap.width() + 6, 0, text_width + 2, height,
                             int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft), html)
            painter.end()
            self.ghost.setPixmap(canvas)
        self.ghost.adjustSize()
        effect = QGraphicsOpacityEffect(self.ghost)
        effect.setOpacity(0.85)
        self.ghost.setGraphicsEffect(effect)
        self.ghost.show()
        self.ghost.raise_()

    def _show_motion(self, pos):
        favorites = self.favorites
        self.ghost.move(pos.x() + 14, pos.y() - self.ghost.height() // 2)
        target = favorites.item_at(pos)
        rect = None
        if favorites.is_favorite_item(target) and target.row() != self.source_row:
            rect = favorites.tree.visualRect(favorites.proxy.mapFromSource(target.index()))
            y = rect.bottom() if target.row() > self.source_row else rect.top()
        elif target is favorites.root and self.source_row != 0:
            first = favorites.root.child(0)
            rect = favorites.tree.visualRect(favorites.proxy.mapFromSource(first.index()))
            y = rect.top()
        if rect is None:
            self.indicator.hide()
            return
        self.indicator.setGeometry(rect.left(), y - 1, max(40, favorites.tree.viewport().width() - rect.left() - 4), 3)
        self.indicator.show()
        self.indicator.raise_()

    def _stop(self):
        if self.dragging:
            QApplication.restoreOverrideCursor()
        self.indicator.hide()
        self.ghost.hide()
        self.source_row, self.press_pos, self.dragging = None, None, False

    def eventFilter(self, watched, event):
        favorites = self.favorites
        kind = event.type()
        if kind == QEvent.Type.MouseButtonPress and event.button() == Qt.MouseButton.LeftButton:
            item = favorites.item_at(event.pos())
            if favorites.is_favorite_item(item):
                self.source_row, self.press_pos = item.row(), event.pos()
            return False
        if kind == QEvent.Type.MouseMove and self.source_row is not None:
            if not self.dragging:
                distance = (event.pos() - self.press_pos).manhattanLength()
                if distance < QApplication.startDragDistance():
                    return False
                self.dragging = True
                QApplication.setOverrideCursor(Qt.CursorShape.ClosedHandCursor)
                self._start_drag()
            self._show_motion(event.pos())
            return True
        if kind == QEvent.Type.MouseButtonRelease and self.source_row is not None:
            dragging, source_row = self.dragging, self.source_row
            self._stop()
            if not dragging:
                return False
            target = favorites.item_at(event.pos())
            if favorites.is_favorite_item(target):
                favorites.move(source_row, target.row())
            elif target is favorites.root:
                favorites.move(source_row, 0)
            return True
        return False


class VWorldFavorites:

    def __init__(self, dock):
        self.dock = dock
        self.model = dock.model
        self.proxy = dock.tree_filter_model
        self.tree = dock.treeView

        self.root = QStandardItem(QgsApplication.getThemeIcon("mIconFavorites.svg"), "즐겨찾기")
        self.root.setData(FAVORITES_ROOT_DATA, Qt.ItemDataRole.UserRole)
        self.root.setFlags(self.root.flags() & ~Qt.ItemFlag.ItemIsEditable)
        self.root.setToolTip("자주 쓰는 항목을 우클릭해서 '즐겨찾기에 추가'하세요.")
        self.model.insertRow(0, self.root)

        for path in self._load():
            self._append(path)

        self.tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self._show_menu)

        self._reorder = _FavoriteReorder(self)
        self.tree.viewport().installEventFilter(self._reorder)

    def _load(self):
        text = QgsSettings().value(SETTINGS_KEY, "", type=str)
        try:
            paths = json.loads(text) if text else []
        except ValueError:
            return []
        return [path for path in paths
                if isinstance(path, list) and find_item_by_path(self.model, path) is not None]

    def paths(self):
        return [self.root.child(row).data(PATH_ROLE) for row in range(self.root.rowCount())]

    def _save(self):
        QgsSettings().setValue(SETTINGS_KEY, json.dumps(self.paths(), ensure_ascii=False))

    def is_favorite_item(self, item):
        return item is not None and item.parent() is self.root

    def can_add(self, item):
        if item is None or item.parent() is None or top_ancestor(item) is self.root:
            return False
        return not item.hasChildren() or item.data(Qt.ItemDataRole.UserRole) is not None

    def original_item(self, item):
        if not self.is_favorite_item(item):
            return item
        return find_item_by_path(self.model, item.data(PATH_ROLE))

    def _append(self, path):
        original = find_item_by_path(self.model, path)
        source = SOURCE_LABELS.get(top_ancestor(original).data(Qt.ItemDataRole.UserRole), "")
        text = f"{original.text()} ({source})" if source else original.text()
        item = QStandardItem(original.icon(), text)
        item.setData(path, PATH_ROLE)
        item.setToolTip(" > ".join(path[1:]))
        item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
        self.root.appendRow(item)

    def add(self, item):
        path = item_path(item)
        if path in self.paths():
            return
        self._append(path)
        self._save()
        self.expand()

    def remove(self, path):
        for row in range(self.root.rowCount()):
            if self.root.child(row).data(PATH_ROLE) == path:
                self.root.removeRow(row)
                self._save()
                return

    def move(self, source_row, target_row):
        count = self.root.rowCount()
        if not (0 <= source_row < count) or source_row == target_row:
            return
        target_row = max(0, min(target_row, count - 1))
        items = self.root.takeRow(source_row)
        self.root.insertRow(target_row, items)
        self._save()
        self.tree.setCurrentIndex(self.proxy.mapFromSource(items[0].index()))

    def item_at(self, pos):
        proxy_index = self.tree.indexAt(pos)
        if not proxy_index.isValid():
            return None
        return self.model.itemFromIndex(self.proxy.mapToSource(proxy_index))

    def expand(self):
        self.tree.expand(self.proxy.mapFromSource(self.root.index()))

    def _show_menu(self, pos):
        proxy_index = self.tree.indexAt(pos)
        if not proxy_index.isValid():
            return
        item = self.model.itemFromIndex(self.proxy.mapToSource(proxy_index))
        menu = QMenu(self.tree)
        if self.is_favorite_item(item):
            path = item.data(PATH_ROLE)
            menu.addAction("즐겨찾기에서 빼기", lambda: self.remove(path))
        elif self.can_add(item):
            path = item_path(item)
            if path in self.paths():
                menu.addAction("즐겨찾기에서 빼기", lambda: self.remove(path))
            else:
                menu.addAction("즐겨찾기에 추가", lambda: self.add(item))
        if menu.isEmpty():
            return
        menu.exec(self.tree.viewport().mapToGlobal(pos))
