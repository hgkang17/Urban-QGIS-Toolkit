
import json
import os

from qgis.core import QgsSettings
from qgis.PyQt import QtCore, QtWidgets

SETTINGS_KEY = "khg_plugin/download_registry"
MAX_LOCATIONS = 10

LOAD = "load"
UPDATE = "update"
NEW = "new"
CITY = "city"

LAST_ROOT = "__최근 저장 폴더__"
ROOT_KINDS = ("연속주제도", "생태자연도", "연속지적도")
_root_listeners = []


def _norm(path):
    return os.path.normcase(os.path.abspath(path))


def _load():
    try:
        data = json.loads(QgsSettings().value(SETTINGS_KEY, "{}") or "{}")
        return data if isinstance(data, dict) else {}
    except (TypeError, ValueError):
        return {}


def _save(data):
    QgsSettings().setValue(SETTINGS_KEY, json.dumps(data, ensure_ascii=False))


def remember(kind, key, location):
    if not location:
        return
    location = os.path.normpath(os.path.abspath(location))
    data = _load()
    entries = data.setdefault(kind, {}).setdefault(key, [])
    entries[:] = [loc for loc in entries if _norm(loc) != _norm(location)]
    entries.insert(0, location)
    del entries[MAX_LOCATIONS:]
    changed = kind in ROOT_KINDS and data.get(LAST_ROOT) != location
    if kind in ROOT_KINDS:
        data[LAST_ROOT] = location
    _save(data)
    if changed:
        _notify_root_changed()


def last_root():
    data = _load()
    location = data.get(LAST_ROOT)
    if isinstance(location, str) and os.path.isdir(location):
        return location
    for kind in ROOT_KINDS:
        for locations in (data.get(kind) or {}).values():
            for location in locations if isinstance(locations, list) else ():
                if os.path.isdir(location):
                    return location
    return None


def add_root_listener(callback):
    _root_listeners.append(callback)


def _notify_root_changed():
    for callback in list(_root_listeners):
        try:
            callback()
        except RuntimeError:
            _root_listeners.remove(callback)


def forget(kind, key, location):
    data = _load()
    entries = data.get(kind, {}).get(key, [])
    remaining = [loc for loc in entries if _norm(loc) != _norm(location)]
    if len(remaining) != len(entries):
        data[kind][key] = remaining
        _save(data)


def other_locations(kind, key, current, is_valid, extra=()):
    current_key = _norm(current) if current else None
    found, seen = [], set()
    for location in list(_load().get(kind, {}).get(key, [])):
        if not is_valid(location):
            forget(kind, key, location)
            continue
        if _norm(location) not in seen and _norm(location) != current_key:
            seen.add(_norm(location))
            found.append(location)
    for location in extra:
        if location and _norm(location) not in seen and _norm(location) != current_key and is_valid(location):
            seen.add(_norm(location))
            found.append(location)
    return found


def ask_reuse(parent, title, message, candidates, allow_update=True, new_text="현재 폴더에 새로 받기",
              city_text=None, new_tip=None, show_load=True, compact=False, load_text="선택한 폴더에서 불러오기"):
    dialog = QtWidgets.QDialog(parent)
    dialog.setWindowTitle(title)
    layout = QtWidgets.QVBoxLayout(dialog)
    label = QtWidgets.QLabel(message)
    label.setWordWrap(True)
    layout.addWidget(label)

    folder_list = QtWidgets.QListWidget()
    for location, description in candidates:
        item = QtWidgets.QListWidgetItem(f"{location}\n    {description}")
        item.setData(QtCore.Qt.ItemDataRole.UserRole, location)
        item.setToolTip(location)
        folder_list.addItem(item)
    folder_list.setCurrentRow(0)
    folder_list.setMinimumWidth(460)
    folder_list.setMaximumHeight(36 * min(max(len(candidates), 1), 4) + 8)
    layout.addWidget(folder_list)
    if compact and len(candidates) == 1:
        folder_list.hide()
        dialog.setMinimumWidth(460)

    buttons = QtWidgets.QDialogButtonBox()
    new_button = None
    if compact and new_text:
        new_button = buttons.addButton(new_text, QtWidgets.QDialogButtonBox.ButtonRole.AcceptRole)
        if new_tip:
            new_button.setToolTip(new_tip)
    city_button = None
    if city_text:
        city_button = buttons.addButton(city_text, QtWidgets.QDialogButtonBox.ButtonRole.AcceptRole)
        city_button.setToolTip("선택한 폴더의 시도 파일에서 고른 시군만 잘라 지금 저장 폴더에 작은 파일로 만들고 불러옵니다.\n"
                               "다음부터는 지금 폴더의 시군 파일을 바로 씁니다(다시 묻지 않음).")
        city_button.setDefault(True)
    load_button = None
    if show_load:
        load_button = buttons.addButton(load_text, QtWidgets.QDialogButtonBox.ButtonRole.AcceptRole)
        load_button.setDefault(True)
        load_button.setToolTip("복사하지 않고 선택한 폴더의 자료를 그 자리에서 불러옵니다.\n"
                               "시군을 골랐으면 잘라 낸 시군 파일도 그 폴더 안에 만들어집니다.")
    update_button = None
    if allow_update:
        update_button = buttons.addButton("선택한 폴더에 최신본 받기", QtWidgets.QDialogButtonBox.ButtonRole.AcceptRole)
        update_button.setToolTip("VWorld 에 새 기준일 자료가 있으면 그 폴더에 받아서 불러옵니다(같으면 받지 않음).")
    if new_text and not compact:
        new_button = buttons.addButton(new_text, QtWidgets.QDialogButtonBox.ButtonRole.AcceptRole)
        if new_tip:
            new_button.setToolTip(new_tip)
    buttons.addButton("취소", QtWidgets.QDialogButtonBox.ButtonRole.RejectRole)
    layout.addWidget(buttons)

    chosen = {}

    def on_clicked(button):
        chosen["button"] = button
    buttons.clicked.connect(on_clicked)
    buttons.accepted.connect(dialog.accept)
    buttons.rejected.connect(dialog.reject)
    folder_list.itemDoubleClicked.connect(lambda _item: (chosen.update(button=city_button or load_button), dialog.accept()))

    if not dialog.exec():
        return None
    item = folder_list.currentItem()
    location = item.data(QtCore.Qt.ItemDataRole.UserRole) if item is not None else None
    button = chosen.get("button")
    if new_button is not None and button is new_button:
        return NEW, None
    if location is None:
        return None
    if update_button is not None and button is update_button:
        return UPDATE, location
    if city_button is not None and button is city_button:
        return CITY, location
    return LOAD, location
