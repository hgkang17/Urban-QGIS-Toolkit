import os
import re
import urllib.request
import urllib.parse
import json
import random
from qgis.core import *
from qgis.gui import QgsRubberBand
from qgis.PyQt.QtGui import QColor
from qgis.PyQt import QtGui, QtWidgets
from qgis.PyQt.QtCore import QVariant
from .dict_DB import kcode_dict, STYLES_dict, STYLES_RANDOM, STYLES_codeX_dict, api_dict, tree_structure, kcode_dict_Reverse, api_field_cnd
from .symbol_style_utils import build_symbol_from_style
from qgis.core import (
    QgsField, QgsSymbol, QgsApplication,
    QgsCategorizedSymbolRenderer, QgsRendererCategory, QgsSettings
)
from qgis.PyQt.QtWidgets import QMessageBox
from qgis.PyQt.QtGui import QColor, QFont
from qgis.PyQt.QtCore import Qt, QSizeF
from qgis.core import (
    QgsPalLayerSettings, QgsTextFormat, QgsTextBufferSettings,
    QgsTextBackgroundSettings, QgsVectorLayerSimpleLabeling, QgsPalLayerSettings, QgsUnitTypes
)


VWORLD_2D_PAGE_SIZE = 1000
VWORLD_2D_MAX_FEATURES = 10000


def _as_positive_int(value, default):
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    return number if number > 0 else default


def _fetch_vworld_2d_pages(
    params,
    max_features=VWORLD_2D_MAX_FEATURES,
    urlopen=None,
    progress_callback=None,
):
    if urlopen is None:
        urlopen = urllib.request.urlopen

    try:
        requested_max = int(max_features)
    except (TypeError, ValueError):
        requested_max = VWORLD_2D_MAX_FEATURES
    requested_max = max(1, min(requested_max, VWORLD_2D_MAX_FEATURES))
    request_page_limit = (
        requested_max + VWORLD_2D_PAGE_SIZE - 1
    ) // VWORLD_2D_PAGE_SIZE

    merged_response = None
    merged_features = []
    response_page_total = request_page_limit
    total_records = 0
    loaded_page_count = 0

    for page_number in range(1, request_page_limit + 1):
        page_params = dict(params)
        page_params["size"] = str(VWORLD_2D_PAGE_SIZE)
        page_params["page"] = str(page_number)
        url = "https://api.vworld.kr/req/data?" + urllib.parse.urlencode(page_params)

        with urlopen(url, timeout=30) as response:
            page_data = json.loads(response.read().decode("utf-8"))

        response_root = page_data.get("response", {})
        status = response_root.get("status")

        if status != "OK":
            if page_number == 1:
                return page_data
            error_text = response_root.get("error", {}).get(
                "text", f"{page_number}페이지 응답 상태: {status or '알 수 없음'}"
            )
            raise RuntimeError(error_text)

        result = response_root.get("result", {})
        collection = result.get("featureCollection", {})
        page_features = collection.get("features", []) or []

        if merged_response is None:
            merged_response = page_data

        remaining = requested_max - len(merged_features)
        merged_features.extend(page_features[:remaining])
        loaded_page_count = page_number

        page_info = response_root.get("page", {}) or {}
        record_info = response_root.get("record", {}) or {}
        total_records = _as_positive_int(record_info.get("total"), total_records)
        if page_number == 1:
            response_page_total = _as_positive_int(
                page_info.get("total"),
                (
                    total_records + VWORLD_2D_PAGE_SIZE - 1
                ) // VWORLD_2D_PAGE_SIZE if total_records else request_page_limit,
            )

        if progress_callback:
            progress_callback(
                page_number,
                min(response_page_total, request_page_limit),
                len(merged_features),
                min(total_records or requested_max, requested_max),
            )

        if (
            len(merged_features) >= requested_max
            or page_number >= response_page_total
            or len(page_features) < VWORLD_2D_PAGE_SIZE
        ):
            break

    if merged_response is None:
        return None

    merged_root = merged_response["response"]
    merged_root["result"]["featureCollection"]["features"] = merged_features
    merged_root.setdefault("record", {})["current"] = len(merged_features)
    merged_root.setdefault("page", {})["current"] = loaded_page_count
    merged_root["page"]["size"] = VWORLD_2D_PAGE_SIZE
    merged_root["page"]["total"] = response_page_total
    return merged_response

def api_save_folder(folder_name):
    home_path = QgsProject.instance().homePath()
    if not home_path:
        from .utils import data_desktop_folder

        home_path = data_desktop_folder()
    folder = os.path.join(home_path, folder_name)
    os.makedirs(folder, exist_ok=True)
    return folder


def unique_shp_path(folder, name):
    safe_name = re.sub(r'[\\/:*?"<>|]', "_", str(name)).strip().strip(".") or "layer"
    path = os.path.join(folder, f"{safe_name}.shp")
    number = 2
    while os.path.exists(path):
        path = os.path.join(folder, f"{safe_name}_{number}.shp")
        number += 1
    return path


def _save_layer_as_shp(vlayer, layer_name, folder_name="shp_api", unique=False):
    shp_dir = api_save_folder(folder_name)

    if unique:
        shp_path = unique_shp_path(shp_dir, layer_name)
    else:
        safe_name = re.sub(r'[\\/:*?"<>|]', "_", str(layer_name)).strip().strip(".") or "layer"
        shp_path = os.path.join(shp_dir, f"{safe_name}.shp")

    result = QgsVectorFileWriter.writeAsVectorFormat(
        vlayer, shp_path, "UTF-8", vlayer.crs(), "ESRI Shapefile"
    )
    error_code = result[0] if isinstance(result, tuple) else result

    if error_code == QgsVectorFileWriter.NoError:
        print(f"[OK] \"{layer_name}\" 레이어를 {shp_path} 에 저장했습니다.")
        return shp_path
    else:
        print(f"[ERROR] \"{layer_name}\" shp 저장 실패: {result}")
        return None


API_LAYER_PROPERTY = "k_auto/vworld_2d_item"


def find_api_layer(target_value):
    project = QgsProject.instance()
    root = project.layerTreeRoot()
    for layer in project.mapLayers().values():
        if (layer.customProperty(API_LAYER_PROPERTY) == target_value
                and layer.isValid() and root.findLayer(layer.id()) is not None):
            return layer
    return None


def _feature_key(feature, id_index):
    if id_index >= 0:
        value = feature.attributes()[id_index]
        if value not in (None, ""):
            return str(value)
    point = feature.geometry().pointOnSurface().asPoint() if feature.hasGeometry() else None
    where = (round(point.x(), 1), round(point.y(), 1)) if point else None
    return (tuple(str(value) for value in feature.attributes()), where)


def merge_into_api_layer(existing, new_layer):
    existing_id = existing.fields().indexFromName("id")
    known = {_feature_key(feature, existing_id) for feature in existing.getFeatures()}

    transform = None
    if new_layer.crs() != existing.crs():
        transform = QgsCoordinateTransform(new_layer.crs(), existing.crs(), QgsProject.instance())

    target_fields = existing.fields()
    field_map = []
    for index, field in enumerate(new_layer.fields()):
        target = target_fields.indexFromName(field.name())
        if target < 0:
            target = target_fields.indexFromName(field.name()[:10])
        if target >= 0:
            field_map.append((index, target))

    new_id = new_layer.fields().indexFromName("id")
    to_add = []
    for feature in new_layer.getFeatures():
        geometry = feature.geometry()
        if transform is not None:
            geometry.transform(transform)
        copy = QgsFeature(target_fields)
        copy.setGeometry(geometry)
        values = feature.attributes()
        for source, target in field_map:
            copy.setAttribute(target, values[source])
        key = _feature_key(copy, existing_id) if new_id < 0 else _feature_key(feature, new_id)
        if key in known:
            continue
        known.add(key)
        to_add.append(copy)

    if to_add:
        existing.dataProvider().addFeatures(to_add)
        existing.updateExtents()
        _add_missing_categories(existing, new_layer)
        existing.triggerRepaint()
    return len(to_add)


def _add_missing_categories(existing, new_layer):
    old_renderer = existing.renderer()
    new_renderer = new_layer.renderer()
    if not (isinstance(old_renderer, QgsCategorizedSymbolRenderer)
            and isinstance(new_renderer, QgsCategorizedSymbolRenderer)):
        return
    have = {category.value() for category in old_renderer.categories()}
    for category in new_renderer.categories():
        if category.value() not in have:
            old_renderer.addCategory(QgsRendererCategory(category.value(), category.symbol().clone(), category.label()))


def show_map_Vworld_2Dapi(iface, target_value, ms,show_warning=True, add_to_API=True, save_folder=None):
    vworld_key = ""
    if hasattr(ms, 'input_API') and ms.input_API:
        vworld_key = ms.input_API.text().strip()

    if not vworld_key :
        QMessageBox.warning(ms, "경고", "브이월드 API 인증키를 입력해 주세요.")
        return
    if len(str(vworld_key)) != 36:
        QMessageBox.warning(ms, "경고", "브이월드 API 인증키 36개 글자수가 아닙니다. 인증키를 재확인해주세요.")
        return

    target_key = api_dict.get(target_value)


    category_found = next((cat for cat, items in api_field_cnd.items() if target_value in items), "없음")


    project = QgsProject.instance()
    prj_crs = project.crs()

    crs_4326 = QgsCoordinateReferenceSystem("EPSG:4326")
    transform_setting = QgsCoordinateTransform(prj_crs, crs_4326, QgsProject.instance())
    transform_prj_crs = QgsCoordinateTransform(crs_4326, prj_crs, QgsProject.instance())

    canvas = iface.mapCanvas()
    extent = canvas.extent()

    if prj_crs.authid() == crs_4326.authid():
        minx, miny = extent.xMinimum(), extent.yMinimum()
        maxx, maxy = extent.xMaximum(), extent.yMaximum()
    else:
        trans_min = transform_setting.transform(extent.xMinimum(), extent.yMinimum())
        trans_max = transform_setting.transform(extent.xMaximum(), extent.yMaximum())

        minx, miny = trans_min.x(), trans_min.y()
        maxx, maxy = trans_max.x(), trans_max.y()

    BOX = f"BOX({minx},{miny},{maxx},{maxy})"


    def Vworld_2Dapi():
        params = {
                "service": "data",
                "request": "GetFeature",
                "format": "json",
                "data": target_key,
                "geomFilter" : BOX,
                "crs": "epsg:4326",
                "key": vworld_key
            }

        max_features = VWORLD_2D_MAX_FEATURES

        def show_page_progress(page_number, page_total, loaded_count, target_count):
            print(
                f"[VWorld 2D API] {page_number}/{page_total}페이지 · "
                f"{loaded_count:,}/{target_count:,}건"
            )
            QtWidgets.QApplication.processEvents()

        try:
            return _fetch_vworld_2d_pages(
                params,
                max_features=max_features,
                progress_callback=show_page_progress,
            )
        except Exception as e:
            safe_error = str(e).replace(vworld_key, "***")
            print(f"[ERROR] VWorld 2D 데이터 요청 실패: {safe_error}")
            return None

    features = Vworld_2Dapi()

    if features is None:
        print("[ERROR] API 서버로부터 응답을 받을 수 없습니다.")
        return
    if "response" not in features:
        print("[ERROR] API 응답 구조에 'response'가 없습니다. 요청 파라메타를 확인하세요")
        return

    res = features["response"]

    if res.get("status") == "NOT_FOUND":
        print(f"해당 화면에 \"{target_value}\"이 없습니다. {res.get('status')}")
        if show_warning:
            QMessageBox.warning(
                ms,
                "알림",
                f"해당 화면에 \"{target_value}\"이 없습니다."
            )
        return

    if res.get("status") == "ERROR":
        print(f"[ERROR] 에러 메시지: {res.get('error', {}).get('text', '알 수 없는 에러, 요청 data명을 확인하세요')}")
        if res.get("error"):
            QMessageBox.warning(ms, "경고", res.get("error", {}).get("text"))
        return
    if not res["result"]["featureCollection"]["features"]:
        print("조회 결과가 없습니다.")
        return

    loaded_count = len(res["result"]["featureCollection"]["features"])
    total_count = _as_positive_int(res.get("record", {}).get("total"), loaded_count)
    if total_count > loaded_count:
        print(
            f"[안내] 전체 {total_count:,}건 중 설정한 최대 {loaded_count:,}건을 불러왔습니다."
        )
    else:
        print(f"[OK] VWorld 2D 데이터 {loaded_count:,}건을 불러왔습니다.")


    geojson_data = json.dumps(features["response"]["result"]["featureCollection"],ensure_ascii=False)
    geo_Source = QgsVectorLayer(geojson_data, "target_value", "ogr")

    geometry = QgsWkbTypes.displayString(geo_Source.wkbType())

    vlayer = QgsVectorLayer(
        f"{geometry}?crs={prj_crs.authid()}",
        f"{target_value}",
        "memory"
    )

    dp = vlayer.dataProvider()

    dp.addAttributes(geo_Source.fields())
    vlayer.updateFields()

    if prj_crs.authid() == crs_4326.authid():
        dp.addFeatures(geo_Source.getFeatures())
    else:
        features_to_add = []
        for feat in geo_Source.getFeatures():
            geom = feat.geometry()
            geom.transform(transform_prj_crs)
            feat.setGeometry(geom)
            features_to_add.append(feat)
        dp.addFeatures(features_to_add)


    if not vlayer.isValid():
                print("[ERROR] 레이어를 생성할 수 없습니다.")
                return None
    vlayer.setCustomProperty(API_LAYER_PROPERTY, target_value)


    dosi_field = "uname"
    code_field = "atrb_se"
    name_field = "codename"
    plus = "codeplus"

    updates = {}
    unique_values = set()

    if category_found == "uname_fd":

        vlayer.dataProvider().addAttributes([QgsField("atrb_se", QVariant.String), QgsField("codename", QVariant.String),QgsField("codeplus", QVariant.String)])
        vlayer.updateFields()
        code_idx = vlayer.fields().indexFromName(code_field)
        name_idx = vlayer.fields().indexFromName(name_field)
        plus_idx = vlayer.fields().indexFromName(plus)
        dosi_idx = vlayer.fields().indexFromName(dosi_field)


        for feature in vlayer.getFeatures():
            code_name = feature[dosi_idx]
            if code_name :
                code_name_Vlookup_code = kcode_dict_Reverse.get(code_name, "")
            else:
                code_name = ""
                code_name_Vlookup_code = ""

            code6_plus_value = (code_name_Vlookup_code + " " + code_name).strip()

            updates[feature.id()] = {
                code_idx: code_name_Vlookup_code,
                name_idx: code_name,
                plus_idx: code6_plus_value
            }

            if code6_plus_value:
                unique_values.add(code6_plus_value)

    elif category_found == "atrb_se_fd":

        vlayer.dataProvider().addAttributes([QgsField("codename", QVariant.String),QgsField("codeplus", QVariant.String)])

        vlayer.updateFields()

        code_idx = vlayer.fields().indexFromName(code_field)
        name_idx = vlayer.fields().indexFromName(name_field)
        plus_idx = vlayer.fields().indexFromName(plus)


        for feature in vlayer.getFeatures():
            code6 = feature[code_idx]

            if code6 and len(str(code6)) >= 6:
                code6_Vlookup_name = kcode_dict.get(code6, "")
            else:
                code6 = ""
                code6_Vlookup_name = ""

            code6_plus_value = (code6 + " " + code6_Vlookup_name).strip()

            updates[feature.id()] = {
                code_idx: code6,
                name_idx: code6_Vlookup_name,
                plus_idx: code6_plus_value
            }


            unique_values.add(code6_plus_value)

    else:
        unique_values.add("")
    vlayer.startEditing()
    vlayer.dataProvider().changeAttributeValues(updates)
    vlayer.commitChanges()


    boundary_style_keys = {
        "시도경계",
        "시군구경계",
        "읍면동경계",
        "리경계",
    }
    if category_found in boundary_style_keys:
        registry = QgsApplication.symbolLayerRegistry()
        symbol = QgsSymbol.defaultSymbol(vlayer.geometryType())
        symbol.deleteSymbolLayer(0)
        raw_style = STYLES_dict.get(
            category_found, STYLES_dict.get("기본값")
        ).copy()
        build_symbol_from_style(symbol, raw_style, registry)

        renderer = QgsSingleSymbolRenderer(symbol)
        vlayer.setRenderer(renderer)
        vlayer.triggerRepaint()
        iface.layerTreeView().refreshLayerSymbology(vlayer.id())
    elif category_found not in ("uname_fd", "atrb_se_fd"):
        random_color = QColor.fromHsv(
            random.randint(0, 359),
            random.randint(130, 190),
            random.randint(225, 250)
        )
        symbol = QgsSymbol.defaultSymbol(vlayer.geometryType())
        symbol.deleteSymbolLayer(0)
        from qgis.core import QgsSimpleFillSymbolLayer
        s_layer = QgsSimpleFillSymbolLayer()
        s_layer.setColor(random_color)
        s_layer.setStrokeWidth(0.15)
        symbol.appendSymbolLayer(s_layer)

        renderer = QgsSingleSymbolRenderer(symbol)
        vlayer.setRenderer(renderer)
        vlayer.triggerRepaint()
        iface.layerTreeView().refreshLayerSymbology(vlayer.id())
    else:
        registry = QgsApplication.symbolLayerRegistry()
        categories = []
        all_categories = sorted(list(unique_values), key=lambda x: (x == "", x))

        for val in all_categories:
            symbol = QgsSymbol.defaultSymbol(vlayer.geometryType())
            symbol.deleteSymbolLayer(0)


            code_prefix = str(val).strip()[:3] if val else ""

            if val == "" or code_prefix in STYLES_RANDOM:
                random_color = QColor.fromHsv(
                    random.randint(0, 359),
                    random.randint(130, 190),
                    random.randint(225, 250)
                )

                from qgis.core import QgsSimpleFillSymbolLayer
                s_layer = QgsSimpleFillSymbolLayer()
                s_layer.setColor(random_color)
                s_layer.setStrokeWidth(0.15)
                symbol.appendSymbolLayer(s_layer)

            else:
                raw_style = STYLES_dict.get(val, STYLES_dict.get('기본값')).copy()
                build_symbol_from_style(symbol, raw_style, registry)

            label = str(val) if val else "빈칸(분류값 없음)"
            category = QgsRendererCategory(val, symbol, label)
            categories.append(category)

        renderer = QgsCategorizedSymbolRenderer(plus, categories)
        vlayer.setRenderer(renderer)
        vlayer.triggerRepaint()
        iface.layerTreeView().refreshLayerSymbology(vlayer.id())


    def apply_full_labeling():
        if target_value == "도시계획시설_도로(광로~소로 등)" :
            if vlayer:
                labeling = vlayer.labeling()
                if labeling:
                    label_settings = labeling.settings()
                    text_format = label_settings.format()
                else:
                    label_settings = QgsPalLayerSettings()
                    label_settings.fieldName = '"grad_se" + \'(\' + left("pmi_nam", 1) + \')\' + \'\n\' + "road_ty" + \'-\' + "road_no"'
                    label_settings.isExpression = True

                    text_format = QgsTextFormat()

                    text_format.setFont(QFont("맑은 고딕", 10))
                    text_format.setColor(QColor(0, 0, 255))


                label_settings.multilineAlign = QgsPalLayerSettings.MultiCenter
                label_settings.placement = QgsPalLayerSettings.Horizontal


                bg_settings = QgsTextBackgroundSettings()
                bg_settings.setEnabled(True)
                bg_settings.setType(QgsTextBackgroundSettings.ShapeMarkerSymbol)

                bg_settings.setSizeType(QgsTextBackgroundSettings.SizeBuffer)
                bg_settings.setSize(QSizeF(1.5, 1.5))
                bg_settings.setSizeUnit(QgsUnitTypes.RenderMillimeters)

                marker_symbol = QgsMarkerSymbol()
                marker_symbol.deleteSymbolLayer(0)

                circle_layer = QgsSimpleMarkerSymbolLayer()
                circle_layer.setColor(QColor(255,255,255,0))
                circle_layer.setStrokeColor(QColor("blue"))
                marker_symbol.appendSymbolLayer(circle_layer)

                bar_layer = QgsSimpleMarkerSymbolLayer()
                bar_layer.setShape(QgsSimpleMarkerSymbolLayerBase.Line)
                bar_layer.setAngle(90)
                bar_layer.setColor(QColor("blue"))
                marker_symbol.appendSymbolLayer(bar_layer)

                bg_settings.setMarkerSymbol(marker_symbol)

                text_format.setBackground(bg_settings)
                label_settings.setFormat(text_format)

                vlayer.setLabeling(QgsVectorLayerSimpleLabeling(label_settings))
                vlayer.setLabelsEnabled(True)

                vlayer.triggerRepaint()
                iface.mapCanvas().refresh()
    apply_full_labeling()

    existing = find_api_layer(target_value)
    if existing is not None:
        added = merge_into_api_layer(existing, vlayer)
        iface.layerTreeView().refreshLayerSymbology(existing.id())
        if added:
            message = f"\"{target_value}\" 기존 레이어에 새 도형 {added:,}개를 합쳤습니다(겹친 {loaded_count - added:,}개는 건너뜀)."
        else:
            message = f"\"{target_value}\" 새로 추가된 도형이 없습니다(이미 불러온 범위)."
        print(f"[OK] {message}")
        if show_warning:
            iface.messageBar().pushInfo("Vworld API", message)
        return existing

    QgsProject.instance().addMapLayer(vlayer, add_to_API)
    print(f"[OK] \"{target_value}\" 레이어가 지도에 추가되었습니다.")

    if save_folder or (hasattr(ms, 'cb_Temporary_api') and ms.cb_Temporary_api.isChecked()):
        if save_folder:
            shp_path = _save_layer_as_shp(vlayer, target_value, save_folder, unique=True)
        else:
            shp_path = _save_layer_as_shp(vlayer, target_value)
        if shp_path:
            saved_layer = QgsVectorLayer(shp_path, target_value, "ogr")
            if saved_layer.isValid():
                saved_layer.setCustomProperty(API_LAYER_PROPERTY, target_value)
                saved_layer.setRenderer(vlayer.renderer().clone())
                if vlayer.labeling():
                    saved_layer.setLabeling(vlayer.labeling().clone())
                    saved_layer.setLabelsEnabled(vlayer.labelsEnabled())

                QgsProject.instance().removeMapLayer(vlayer.id())
                QgsProject.instance().addMapLayer(saved_layer, add_to_API)
                saved_layer.triggerRepaint()
                iface.layerTreeView().refreshLayerSymbology(saved_layer.id())
                vlayer = saved_layer
            else:
                print(f"[ERROR] 저장된 shp 파일을 레이어로 불러오지 못했습니다: {shp_path}")

    return vlayer


