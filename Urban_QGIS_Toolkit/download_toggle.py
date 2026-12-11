
CANCEL_TOOLTIP = "누르면 받는 중인 다운로드를 멈춥니다(반쯤 받은 파일은 지움)."

ACTION_TEXTS = {
    "none": ("다운로드·불러오기", "VWorld 에서 받아 불러옵니다.\n받아 둔 자료의 새 기준일은 [갱신 확인]으로 받습니다."),
    "some": ("다운로드·불러오기", "폴더에 받아 둔 자료는 그대로 불러오고, 없는 자료만 VWorld 에서 받습니다."),
    "all": ("다운로드·불러오기", "폴더에 받아 둔 자료를 받지 않고 불러옵니다.\n새 기준일이 있는지는 [갱신 확인]으로 봅니다."),
}


def set_action_state(toggle, state):
    text, tooltip = ACTION_TEXTS.get(state, ACTION_TEXTS["none"])
    toggle.start_text = text
    toggle.start_tooltip = tooltip
    if not toggle.running:
        try:
            toggle.button.setText(text)
            toggle.button.setToolTip(tooltip)
        except RuntimeError:
            pass


def ask_download_updates(parent, count, what):
    from qgis.PyQt.QtWidgets import QMessageBox

    answer = QMessageBox.question(
        parent, "갱신 확인",
        f"{what}: VWorld 에 새 기준일 자료가 {count}개 있습니다.\n지금 받을까요?\n"
        "(예전 기준일 파일은 지우지 않고 같은 폴더에 쌓입니다)",
        QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        QMessageBox.StandardButton.Yes,
    )
    return answer == QMessageBox.StandardButton.Yes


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
