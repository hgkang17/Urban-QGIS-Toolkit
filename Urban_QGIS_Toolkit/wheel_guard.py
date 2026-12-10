
from qgis.PyQt import QtCore, QtWidgets


class WheelToScroll(QtCore.QObject):

    def eventFilter(self, watched, event):
        if event.type() == QtCore.QEvent.Type.Wheel:
            parent = watched.parentWidget()
            while parent is not None and not isinstance(parent, QtWidgets.QAbstractScrollArea):
                parent = parent.parentWidget()
            if parent is not None:
                QtCore.QCoreApplication.sendEvent(parent.verticalScrollBar(), event)
            return True
        return False


def block_wheel(owner, widgets):
    guard = WheelToScroll(owner)
    for widget in widgets:
        if isinstance(widget, QtWidgets.QComboBox):
            widget.setFocusPolicy(QtCore.Qt.FocusPolicy.StrongFocus)
        widget.installEventFilter(guard)
    return guard


def block_combo_wheel(root):
    return block_wheel(root, root.findChildren(QtWidgets.QComboBox))


def use_styled_combo_items(root):
    for combo in root.findChildren(QtWidgets.QComboBox):
        combo.setItemDelegate(QtWidgets.QStyledItemDelegate(combo))
