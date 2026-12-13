
from qgis.PyQt import QtCore, QtWidgets

MAIN_TAB_BUTTONS = (
    ("btn_tab_utility", "tab"),
    ("btn_tab_vworld", "tab_2"),
    ("btn_tab_theme", "tab_continuous_theme"),
    ("btn_tab_jibun", "tab_spatial_tools"),
    ("btn_tab_building", "tab_building"),
    ("btn_tab_topo_map", "tab_topo_map"),
    ("btn_tab_mountain_farmland", "tab_mountain_farmland"),
    ("btn_tab_elevation", "tab_elevation"),
    ("btn_tab_ecology", "tab_ecology"),
    ("btn_tab_ecvam", "tab_ecvam"),
    ("btn_tab_river", "tab_river"),
    ("btn_tab_road", "tab_road"),
    ("btn_tab_section", "tab_section"),
    ("btn_tab_zone_report", "tab_zone_report"),
    ("btn_tab_settings", "tab_settings"),
)


def setup_main_tab_buttons(dock):
    tab_widget = dock.tabWidget
    button_for_page = {}
    for button_name, page_name in MAIN_TAB_BUTTONS:
        button = getattr(dock, button_name)
        page = getattr(dock, page_name)
        button_for_page[page] = button
        button.clicked.connect(lambda _checked=False, page=page: tab_widget.setCurrentWidget(page))

    def sync_button(_index=None):
        button = button_for_page.get(tab_widget.currentWidget())
        if button is not None:
            button.setChecked(True)

    tab_widget.currentChanged.connect(sync_button)
    sync_button()
    tab_widget.tabBar().hide()
    return button_for_page


class PageHeightFitter(QtCore.QObject):

    def __init__(self, dock):
        super().__init__(dock)
        self.dock = dock
        self.tab_widget = dock.tabWidget
        self.scroll_pages = []
        for index in range(self.tab_widget.count()):
            page = self.tab_widget.widget(index)
            layout = page.layout()
            if layout is None:
                continue
            for item_index in range(layout.count()):
                widget = layout.itemAt(item_index).widget()
                if isinstance(widget, QtWidgets.QScrollArea) and widget.widget() is not None:
                    widget.setVerticalScrollBarPolicy(QtCore.Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
                    widget.widget().installEventFilter(self)
                    self.scroll_pages.append((page, widget))
                    break
        self.sub_tabs = [tabs for tabs in dock.findChildren(QtWidgets.QTabWidget) if tabs is not self.tab_widget]
        for tabs in self.sub_tabs:
            policy = tabs.sizePolicy()
            policy.setVerticalPolicy(QtWidgets.QSizePolicy.Policy.Maximum)
            tabs.setSizePolicy(policy)
            tabs.currentChanged.connect(lambda _index, tabs=tabs: self.fit_sub_tabs(tabs))
            tabs.installEventFilter(self)
            for index in range(tabs.count()):
                tabs.widget(index).installEventFilter(self)
            self.fit_sub_tabs(tabs)
        self._pending = False
        self.tab_widget.currentChanged.connect(self.schedule_fit)
        parent = self.tab_widget.parentWidget()
        while parent is not None:
            if isinstance(parent, QtWidgets.QScrollArea):
                parent.setVerticalScrollBarPolicy(QtCore.Qt.ScrollBarPolicy.ScrollBarAlwaysOn)
                break
            parent = parent.parentWidget()
        self.fit_pages()

    @staticmethod
    def fit_sub_tabs(tabs):
        current = tabs.currentWidget()
        for index in range(tabs.count()):
            page = tabs.widget(index)
            wanted = QtWidgets.QSizePolicy.Policy.Preferred if page is current else QtWidgets.QSizePolicy.Policy.Ignored
            if page.sizePolicy().verticalPolicy() != wanted:
                policy = page.sizePolicy()
                policy.setVerticalPolicy(wanted)
                page.setSizePolicy(policy)
        if current is not None:
            width = max(1, tabs.width() - 4)
            page_height = current.sizeHint().height()
            if current.hasHeightForWidth():
                page_height = max(page_height, current.heightForWidth(width))
            tab_bar = tabs.tabBar().sizeHint().height() if tabs.tabBar().isVisible() else 0
            if tabs.maximumHeight() != page_height + tab_bar + 6:
                tabs.setMaximumHeight(page_height + tab_bar + 6)
                tabs.updateGeometry()

    def page_height(self, page, scroll):
        contents = scroll.widget()
        height = max(contents.sizeHint().height(), contents.minimumSizeHint().height())
        width = scroll.viewport().width() or contents.width()
        if width > 0 and contents.hasHeightForWidth():
            height = max(height, contents.heightForWidth(width))
        margins = page.layout().contentsMargins()
        return height + margins.top() + margins.bottom() + 2 * scroll.frameWidth()

    def fit_pages(self):
        self._pending = False
        current = self.tab_widget.currentWidget()
        for page, scroll in self.scroll_pages:
            height = self.page_height(page, scroll) if page is current else 0
            if page.minimumHeight() != height:
                page.setMinimumHeight(height)
        self.fit_top_tabs(current)

    def fit_top_tabs(self, current):
        scroll_pages = {page for page, _scroll in self.scroll_pages}
        for index in range(self.tab_widget.count()):
            page = self.tab_widget.widget(index)
            if page in scroll_pages:
                continue
            wanted = QtWidgets.QSizePolicy.Policy.Preferred if page is current else QtWidgets.QSizePolicy.Policy.Ignored
            if page.sizePolicy().verticalPolicy() != wanted:
                policy = page.sizePolicy()
                policy.setVerticalPolicy(wanted)
                page.setSizePolicy(policy)
        expand_flag = QtWidgets.QSizePolicy.PolicyFlag.ExpandFlag
        stretchy = current is not None and current not in scroll_pages and any(
            view.isVisibleTo(current) and view.maximumHeight() > 10000
            and bool(view.sizePolicy().verticalPolicy().value & expand_flag.value
                     if hasattr(expand_flag, "value") else int(view.sizePolicy().verticalPolicy()) & int(expand_flag))
            for view in current.findChildren(QtWidgets.QAbstractItemView)
            if not isinstance(view.parent(), QtWidgets.QComboBox) and view.window() is self.dock.window())
        wanted = QtWidgets.QSizePolicy.Policy.Expanding if stretchy else QtWidgets.QSizePolicy.Policy.Maximum
        if self.tab_widget.sizePolicy().verticalPolicy() != wanted:
            policy = self.tab_widget.sizePolicy()
            policy.setVerticalPolicy(wanted)
            self.tab_widget.setSizePolicy(policy)
        limit = 16777215
        if current is not None and not stretchy:
            if current in scroll_pages:
                scroll = next(area for page, area in self.scroll_pages if page is current)
                height = self.page_height(current, scroll)
            else:
                width = max(1, self.tab_widget.width() - 4)
                height = max(current.sizeHint().height(), current.minimumSizeHint().height())
                if current.hasHeightForWidth():
                    height = max(height, current.heightForWidth(width))
            bar = self.tab_widget.tabBar()
            limit = height + (bar.sizeHint().height() if bar.isVisible() else 0) + 6
        if self.tab_widget.maximumHeight() != limit:
            self.tab_widget.setMaximumHeight(limit)
        self.tab_widget.updateGeometry()

    def _sub_tabs_of_page(self, widget):
        for tabs in self.sub_tabs:
            if tabs.indexOf(widget) >= 0:
                return tabs
        return None

    def schedule_fit(self, *_args):
        if not self._pending:
            self._pending = True
            QtCore.QTimer.singleShot(0, self.fit_pages)

    def eventFilter(self, watched, event):
        if event.type() == QtCore.QEvent.Type.LayoutRequest:
            tabs = self._sub_tabs_of_page(watched)
            if tabs is not None:
                if tabs.currentWidget() is watched:
                    QtCore.QTimer.singleShot(0, lambda tabs=tabs: self.fit_sub_tabs(tabs))
            else:
                self.schedule_fit()
        elif event.type() == QtCore.QEvent.Type.Resize and watched in self.sub_tabs:
            if event.size().width() != event.oldSize().width():
                self.fit_sub_tabs(watched)
        return super().eventFilter(watched, event)


def fit_tab_heights(dock):
    return PageHeightFitter(dock)
