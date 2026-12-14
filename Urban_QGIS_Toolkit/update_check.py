import os
import shutil
import tempfile
import xml.etree.ElementTree as ET
import zipfile

from qgis.core import Qgis, QgsMessageLog, QgsNetworkAccessManager
from qgis.PyQt.QtCore import QTimer, QUrl
from qgis.PyQt.QtNetwork import QNetworkReply, QNetworkRequest
from qgis.PyQt.QtWidgets import QMessageBox, QProgressDialog, QPushButton

PLUGIN_FOLDER = "Urban_QGIS_Toolkit"
REPOSITORY_XML = "https://raw.githubusercontent.com/hgkang17/Urban-QGIS-Toolkit/main/plugins.xml"
UPGRADEABLE_TAB = 3
LOG_TAG = "Urban QGIS Toolkit"

_declined_versions = set()
_state = {"busy": False}


def installed_version(plugin_dir):
    folder = os.path.basename(os.path.normpath(plugin_dir))
    if folder != PLUGIN_FOLDER:
        return f"개발본 ({folder})"
    import configparser
    parser = configparser.ConfigParser(interpolation=None)
    try:
        parser.read(os.path.join(plugin_dir, "metadata.txt"), encoding="utf-8")
        return parser.get("general", "version", fallback="?")
    except (configparser.Error, OSError):
        return "?"


def _inform(iface, text):
    QMessageBox.information(iface.mainWindow(), LOG_TAG, text)


def _version_tuple(text):
    parts = []
    for piece in str(text).strip().split("."):
        digits = "".join(ch for ch in piece if ch.isdigit())
        parts.append(int(digits) if digits else 0)
    return tuple(parts)


def _is_compatible(plugin_node):
    try:
        from pyplugin_installer.version_compare import isCompatible, pyQgisVersion
        return isCompatible(pyQgisVersion(),
                            plugin_node.findtext("qgis_minimum_version", "3.0"),
                            plugin_node.findtext("qgis_maximum_version", "3.99"))
    except Exception:
        return True


def _latest_info(xml_bytes):
    root = ET.fromstring(xml_bytes)
    for plugin_node in root.findall("pyqgis_plugin"):
        file_name = plugin_node.findtext("file_name", "")
        if file_name.partition(".")[0] != PLUGIN_FOLDER:
            continue
        if not _is_compatible(plugin_node):
            return None, None
        version = plugin_node.get("version") or plugin_node.findtext("version")
        return version, (plugin_node.findtext("download_url") or "").strip()
    return None, None


def _latest_version(xml_bytes):
    return _latest_info(xml_bytes)[0]


def zip_has_plugin(path):
    try:
        with zipfile.ZipFile(path) as archive:
            return f"{PLUGIN_FOLDER}/metadata.txt" in archive.namelist()
    except (OSError, zipfile.BadZipFile):
        return False


def _installer():
    import pyplugin_installer
    return pyplugin_installer.instance()


def _open_plugin_manager():
    _installer().showPluginManagerWhenReady(UPGRADEABLE_TAB)


def _show_failure(iface, reason):
    QgsMessageLog.logMessage(f"자동 업데이트 실패: {reason}", LOG_TAG, Qgis.MessageLevel.Warning)
    bar = iface.messageBar()
    widget = bar.createMessage(LOG_TAG, f"자동 업데이트 실패: {reason}")
    button = QPushButton("플러그인 관리자 열기", widget)

    def open_manager():
        bar.popWidget(widget)
        _open_plugin_manager()

    button.pressed.connect(open_manager)
    widget.layout().addWidget(button)
    bar.pushWidget(widget, Qgis.MessageLevel.Warning)
    return widget


def _install_zip(iface, zip_path, latest):
    try:
        success = _installer().installFromZipFile(zip_path)
    except Exception as error:
        success = False
        QgsMessageLog.logMessage(f"업데이트 설치 중 오류: {error}", LOG_TAG, Qgis.MessageLevel.Warning)
    finally:
        shutil.rmtree(os.path.dirname(zip_path), ignore_errors=True)
    if success:
        iface.messageBar().pushMessage(LOG_TAG, f"{latest} 으로 업데이트했습니다", Qgis.MessageLevel.Success, 10)
    else:
        _show_failure(iface, "받은 파일을 설치하지 못했습니다")
    return success


def _download_update(iface, url, latest):
    request = QNetworkRequest(QUrl(url))
    request.setAttribute(QNetworkRequest.Attribute.RedirectPolicyAttribute,
                         QNetworkRequest.RedirectPolicy.NoLessSafeRedirectPolicy)
    request.setAttribute(QNetworkRequest.Attribute.CacheLoadControlAttribute,
                         QNetworkRequest.CacheLoadControl.AlwaysNetwork)
    reply = QgsNetworkAccessManager.instance().get(request)
    _state["busy"] = True

    progress = QProgressDialog(f"{LOG_TAG} {latest} 받는 중…", "취소", 0, 0, iface.mainWindow())
    progress.setWindowTitle(LOG_TAG)
    progress.setMinimumDuration(0)
    progress.setAutoClose(False)
    progress.setAutoReset(False)

    def on_progress(received, total):
        if total > 0:
            progress.setMaximum(total)
            progress.setValue(received)

    def on_finished():
        _state["busy"] = False
        cancelled = progress.wasCanceled()
        progress.close()
        progress.deleteLater()
        try:
            if cancelled or reply.error() == QNetworkReply.NetworkError.OperationCanceledError:
                iface.messageBar().pushMessage(LOG_TAG, "업데이트를 취소했습니다", Qgis.MessageLevel.Info, 5)
                return
            if reply.error() != QNetworkReply.NetworkError.NoError:
                _show_failure(iface, f"받기 실패 ({reply.errorString()})")
                return
            folder = tempfile.mkdtemp(prefix="urban_qgis_update_")
            zip_path = os.path.join(folder, f"{PLUGIN_FOLDER}.zip")
            with open(zip_path, "wb") as handle:
                handle.write(bytes(reply.readAll()))
            if not zip_has_plugin(zip_path):
                shutil.rmtree(folder, ignore_errors=True)
                _show_failure(iface, "받은 파일이 플러그인 꾸러미가 아닙니다")
                return
            QTimer.singleShot(0, lambda: _install_zip(iface, zip_path, latest))
        except Exception as error:
            _show_failure(iface, str(error))
        finally:
            reply.deleteLater()

    reply.downloadProgress.connect(on_progress)
    reply.finished.connect(on_finished)
    progress.canceled.connect(reply.abort)
    progress.show()
    return reply


def _question_over(anchor, parent, title, text, buttons, default):
    try:
        visible = anchor is not None and anchor.isVisible()
    except RuntimeError:
        visible = False
    if not visible:
        return QMessageBox.question(parent, title, text, buttons, default)
    box = QMessageBox(QMessageBox.Icon.Question, title, text, buttons, parent)
    box.setDefaultButton(default)
    box.adjustSize()
    center = anchor.mapToGlobal(anchor.rect().center())
    top = anchor.mapToGlobal(anchor.rect().topLeft()).y()
    size = box.sizeHint()
    x = center.x() - size.width() // 2
    y = top + anchor.height() // 3 - size.height() // 2
    screen = anchor.screen().availableGeometry() if anchor.screen() else None
    if screen is not None:
        x = max(screen.left(), min(x, screen.right() - size.width()))
        y = max(screen.top(), min(y, screen.bottom() - size.height()))
    box.move(x, y)
    return box.exec()


def _ask_update(iface, installed, latest, url, anchor=None):
    answer = _question_over(
        anchor, iface.mainWindow(), LOG_TAG,
        f"{LOG_TAG} 새 버전 {latest} 이(가) 있습니다 (현재 {installed}).\n\n"
        "지금 업데이트할까요? (QGIS 를 다시 켤 필요 없습니다)",
        QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        QMessageBox.StandardButton.Yes,
    )
    if answer != QMessageBox.StandardButton.Yes:
        _declined_versions.add(latest)
        return None
    if not url:
        _open_plugin_manager()
        return None
    return _download_update(iface, url, latest)


def handle_repository_xml(iface, installed, xml_bytes, manual=False, anchor=None):
    latest, url = _latest_info(xml_bytes)
    if latest and _version_tuple(latest) > _version_tuple(installed):
        if manual or latest not in _declined_versions:
            return _ask_update(iface, installed, latest, url, anchor)
        return None
    if manual:
        _inform(iface, f"최신 버전입니다. (현재 {installed}, 최신 {latest or '확인 불가'})")
    return None


def check_for_update(iface, plugin_dir, manual=False, anchor=None):
    folder = os.path.basename(os.path.normpath(plugin_dir))
    if folder != PLUGIN_FOLDER:
        if manual:
            _inform(iface, "개발본(K_Auto)은 자동 업데이트하지 않습니다.\n배포본(Urban_QGIS_Toolkit)에서만 확인합니다.")
        return None
    if _state["busy"]:
        if manual:
            _inform(iface, "이미 업데이트를 확인하거나 받는 중입니다.")
        return None

    installed = installed_version(plugin_dir)
    request = QNetworkRequest(QUrl(REPOSITORY_XML))
    request.setAttribute(QNetworkRequest.Attribute.CacheLoadControlAttribute,
                         QNetworkRequest.CacheLoadControl.AlwaysNetwork)
    reply = QgsNetworkAccessManager.instance().get(request)
    _state["busy"] = True
    holder = {}

    def on_finished():
        _state["busy"] = False
        try:
            if reply.error() != QNetworkReply.NetworkError.NoError:
                QgsMessageLog.logMessage(f"업데이트 확인 실패: {reply.errorString()}", LOG_TAG, Qgis.MessageLevel.Info)
                if manual:
                    _inform(iface, f"업데이트 확인 실패: {reply.errorString()}")
                return
            xml_bytes = bytes(reply.readAll())
            QTimer.singleShot(0, lambda: holder.update(
                download=handle_repository_xml(iface, installed, xml_bytes, manual, anchor)))
        except Exception as error:
            QgsMessageLog.logMessage(f"업데이트 확인 중 오류: {error}", LOG_TAG, Qgis.MessageLevel.Warning)
        finally:
            reply.deleteLater()

    reply.finished.connect(on_finished)
    return reply
