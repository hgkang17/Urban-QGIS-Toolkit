from qgis.PyQt import QtCore

from . import vworld_login

INTERVAL_MS = 500


def format_size(size):
    size = float(size or 0)
    if size >= 1024 ** 3:
        return f"{size / 1024 ** 3:.2f}GB"
    if size >= 1024 ** 2:
        return f"{size / 1024 ** 2:.1f}MB"
    return f"{size / 1024:.0f}KB"


def format_pair(received, total):
    total = float(total or 0)
    received = float(received or 0)
    if total >= 1024 ** 3:
        return f"{received / 1024 ** 3:.2f} / {total / 1024 ** 3:.2f}GB"
    if total >= 1024 ** 2:
        return f"{received / 1024 ** 2:.1f} / {total / 1024 ** 2:.1f}MB"
    return f"{received / 1024:.0f} / {total / 1024:.0f}KB"


def format_seconds(seconds):
    seconds = int(max(seconds, 0))
    if seconds < 60:
        return f"{seconds}초"
    minutes, seconds = divmod(seconds, 60)
    if minutes < 60:
        return f"{minutes}분 {seconds}초" if seconds else f"{minutes}분"
    hours, minutes = divmod(minutes, 60)
    return f"{hours}시간 {minutes}분"


def progress_text(info):
    if info is None:
        return ""
    if info.get("phase") != "download":
        return f"VWorld 목록에서 파일 찾는 중 · {format_seconds(info.get('elapsed', 0))}째 (아직 받기 전 · 0MB)"
    received, total, speed = info.get("received", 0), info.get("total", 0), info.get("speed", 0)
    if total:
        text = f"{format_pair(received, total)} ({min(received * 100 // total, 100)}%)"
    else:
        text = f"{format_size(received)} / 전체 크기 모름"
    if speed > 0:
        text += f" · {format_size(speed)}/s"
        if total and received < total:
            text += f" · 약 {format_seconds((total - received) / speed)} 남음"
    elif info.get("elapsed", 0) >= 10 and not received:
        text += f" · {format_seconds(info['elapsed'])}째 응답 기다리는 중"
    if info.get("method"):
        text += f" · {info['method']}"
    return text


def progress_fraction(info):
    if not info or info.get("phase") != "download" or not info.get("total"):
        return 0.0
    return min(info.get("received", 0) / info["total"], 1.0)


class DownloadWatcher(QtCore.QObject):

    def __init__(self, parent, set_text, set_value=None):
        super().__init__(parent)
        self.set_text = set_text
        self.set_value = set_value
        self.task = None
        self.text = ""
        self.index = 1
        self.total = 1
        self.bar_range = (0, 100)
        self.timer = QtCore.QTimer(self)
        self.timer.setInterval(INTERVAL_MS)
        self.timer.timeout.connect(self.refresh)

    def watch(self, task, text, index=1, total=1, bar_range=(0, 100)):
        if not task:
            self.stop()
            return
        self.task = task
        self.text = text
        self.index = max(int(index), 1)
        self.total = max(int(total), 1)
        self.bar_range = bar_range
        self.timer.start()

    def stop(self):
        self.timer.stop()
        self.task = None

    def refresh(self):
        if self.task is None:
            self.stop()
            return
        done = getattr(self.task, "done", None)
        info = vworld_login.download_progress(self.task)
        if info is None or (callable(done) and done()):
            self.stop()
            return
        self.set_text(f"{self.text}\n{progress_text(info)}")
        if self.set_value is not None:
            low, high = self.bar_range
            ratio = (self.index - 1 + progress_fraction(info)) / self.total
            self.set_value(int(low + (high - low) * ratio))
