
import os

from qgis.core import (
    QgsCoordinateReferenceSystem,
    QgsField,
    QgsProject,
    QgsVectorFileWriter,
    QgsVectorLayer,
)
from qgis.PyQt import QtCore, QtWidgets, sip
from qgis.PyQt.QtCore import QMetaType

FOLDER_NAME = "●새레이어"
DEFAULT_NAME = "새 폴리곤"


def unique_path(folder, name):
    path = os.path.join(folder, f"{name}.gpkg")
    number = 2
    while os.path.exists(path):
        path = os.path.join(folder, f"{name}_{number}.gpkg")
        number += 1
    return path


def safe_file_name(name):
    for char in '\\/:*?"<>|':
        name = name.replace(char, "_")
    return name.strip() or DEFAULT_NAME


class EscBackToTool(QtCore.QObject):

    _current = None

    def __init__(self, iface, previous_tool):
        super().__init__(iface.mapCanvas())
        self.iface = iface
        self.canvas = iface.mapCanvas()
        self.previous_tool = previous_tool
        self.drawing_tool = self.canvas.mapTool()
        self.canvas.installEventFilter(self)
        self.canvas.mapToolSet.connect(self._on_tool_changed)

    @classmethod
    def watch(cls, iface, previous_tool):
        if cls._current is not None:
            cls._current.stop()
        cls._current = cls(iface, previous_tool)

    def stop(self):
        try:
            self.canvas.removeEventFilter(self)
            self.canvas.mapToolSet.disconnect(self._on_tool_changed)
        except (TypeError, RuntimeError):
            pass
        if EscBackToTool._current is self:
            EscBackToTool._current = None

    def _on_tool_changed(self, new_tool, *_args):
        if new_tool is not self.drawing_tool:
            self.stop()

    def _points_in_progress(self):
        size = getattr(self.drawing_tool, "size", None)
        try:
            return bool(size and size())
        except RuntimeError:
            return False

    def eventFilter(self, watched, event):
        if (event.type() == QtCore.QEvent.Type.KeyPress and event.key() == QtCore.Qt.Key.Key_Escape
                and self.canvas.mapTool() is self.drawing_tool and not self._points_in_progress()):
            self.stop()
            tool = self.previous_tool
            if tool is not None and not sip.isdeleted(tool) and tool is not self.drawing_tool:
                self.canvas.setMapTool(tool)
            else:
                self.iface.actionPan().trigger()
            return True
        return False


def create_blank_polygon_layer(iface, parent=None, name=None, folder=None, start_drawing=True):
    if name is None:
        name, ok = QtWidgets.QInputDialog.getText(parent, "폴리곤 생성", "레이어 이름:", text=DEFAULT_NAME)
        if not ok:
            return None
    name = safe_file_name(name)
    if folder is None:
        from .elevation_analysis_file import default_data_root

        folder = os.path.join(default_data_root(), FOLDER_NAME)
    os.makedirs(folder, exist_ok=True)

    project = QgsProject.instance()
    crs = project.crs() if project.crs().isValid() else QgsCoordinateReferenceSystem("EPSG:5186")

    template = QgsVectorLayer(f"MultiPolygon?crs={crs.authid()}", name, "memory")
    template.dataProvider().addAttributes([QgsField("이름", QMetaType.Type.QString)])
    template.updateFields()
    path = unique_path(folder, name)
    options = QgsVectorFileWriter.SaveVectorOptions()
    options.driverName = "GPKG"
    options.layerName = name
    options.fileEncoding = "UTF-8"
    result = QgsVectorFileWriter.writeAsVectorFormatV3(template, path, project.transformContext(), options)
    if result[0] != QgsVectorFileWriter.WriterError.NoError:
        QtWidgets.QMessageBox.warning(parent, "폴리곤 생성 실패", f"파일을 만들지 못했습니다.\n{path}\n{result[1]}")
        return None

    layer_name = os.path.splitext(os.path.basename(path))[0]
    layer = QgsVectorLayer(f"{path}|layername={name}", layer_name, "ogr")
    if not layer.isValid():
        QtWidgets.QMessageBox.warning(parent, "폴리곤 생성 실패", f"만든 파일을 열지 못했습니다.\n{path}")
        return None
    project.addMapLayer(layer)

    if iface is not None:
        iface.setActiveLayer(layer)
        if start_drawing:
            canvas = iface.mapCanvas()
            previous_tool = canvas.mapTool()
            layer.startEditing()
            iface.actionAddFeature().trigger()
            EscBackToTool.watch(iface, previous_tool)
            canvas.setFocus()
        iface.messageBar().pushSuccess(
            "폴리곤 생성", f"'{layer_name}' 을(를) 만들었습니다. 지도에 그린 뒤 편집 저장하세요. ({path})"
        )
    return layer
