
CANCEL_TOOLTIP = "누르면 받는 중인 다운로드를 멈춥니다(반쯤 받은 파일은 지움)."


def lock_widgets(widgets, locked, keep=None):
    from qgis.PyQt.QtCore import Qt
    from qgis.PyQt.QtWidgets import QApplication

    widgets = [widget for widget in widgets if widget is not None and widget is not keep]
    if locked and keep is not None:
        focus = QApplication.focusWidget()
        if focus is not None and any(widget is focus or widget.isAncestorOf(focus) for widget in widgets):
            keep.setFocus(Qt.FocusReason.OtherFocusReason)
    for widget in widgets:
        widget.setEnabled(not locked)


class DownloadToggle:
    def __init__(self, button, start, cancel, cancel_word="다운로드", partners=()):
        self.button = button
        self.partners = tuple(partners)
        self.start_text = button.text()
        self.start_tooltip = button.toolTip()
        self.cancel_text = f"{cancel_word}\n취소" if "\n" in self.start_text else f"{cancel_word} 취소"
        self._start = start
        self._cancel = cancel
        self.running = False
        button.clicked.connect(self._on_clicked)

    def _on_clicked(self):
        if self.running:
            self.button.clearFocus()
            self.button.setEnabled(False)
            self.button.setText("취소 중...")
            self._cancel()
        else:
            self._start()

    def set_running(self, running):
        self.running = running
        self.button.setText(self.cancel_text if running else self.start_text)
        self.button.setToolTip(CANCEL_TOOLTIP if running else self.start_tooltip)
        for partner in self.partners:
            partner.setEnabled(not running)
        self.button.setEnabled(True)
