import os
import re
import logging
import asyncio
from qgis.PyQt import QtCore, QtWidgets

try:
    import winreg
except ImportError:
    winreg = None

logger = logging.getLogger("VWorldLogin")


def _ensure_playwright_event_pump(dock_widget, loop):
    current_timer = getattr(dock_widget, "_playwright_event_timer", None)
    if current_timer is not None and current_timer.isActive():
        return

    timer = QtCore.QTimer(dock_widget)
    timer.setInterval(25)

    def process_playwright_events():
        if loop.is_closed():
            timer.stop()
            return
        if loop.is_running():
            return

        try:
            loop.call_soon(loop.stop)
            loop.run_forever()
        except RuntimeError as error:
            logger.warning("Playwright 이벤트 처리 중지: %s", error)
            timer.stop()

    timer.timeout.connect(process_playwright_events)
    timer.start()
    dock_widget._playwright_event_timer = timer


def get_opposite_monitor_geometry(iface):
    app = QtWidgets.QApplication.instance()
    screens = app.screens()
    if not screens:
        return 0, 0, 1280, 800, False

    qgis_window = iface.mainWindow()
    qgis_screen = qgis_window.screen() if hasattr(qgis_window, "screen") else None
    if qgis_screen not in screens:
        qgis_screen = app.screenAt(qgis_window.frameGeometry().center())
    if qgis_screen not in screens:
        qgis_screen = screens[0]

    target_screen = qgis_screen
    if len(screens) > 1:
        target_screen = next(screen for screen in screens if screen is not qgis_screen)

    rect = target_screen.availableGeometry()
    return rect.x(), rect.y(), rect.width(), rect.height(), len(screens) > 1


def _find_chrome_executable():
    candidates = []

    if winreg is not None:
        registry_keys = (
            (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\chrome.exe"),
            (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\chrome.exe"),
            (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\App Paths\chrome.exe"),
        )
        for root_key, sub_key in registry_keys:
            try:
                with winreg.OpenKey(root_key, sub_key) as key:
                    chrome_path, _ = winreg.QueryValueEx(key, None)
                    candidates.append(chrome_path)
            except OSError:
                pass

    for env_name in ("LOCALAPPDATA", "PROGRAMFILES", "PROGRAMFILES(X86)"):
        base_path = os.environ.get(env_name)
        if base_path:
            candidates.append(os.path.join(base_path, "Google", "Chrome", "Application", "chrome.exe"))

    for path in candidates:
        if path and os.path.isfile(path):
            return os.path.normpath(path)

    return None


def _get_download_directory():
    download_path = None

    if winreg is not None:
        try:
            shell_folder_key = r"SOFTWARE\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders"
            downloads_guid = "{374DE290-123F-4565-9164-39C4925E467B}"
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, shell_folder_key) as key:
                download_path, _ = winreg.QueryValueEx(key, downloads_guid)
        except OSError:
            pass

    if download_path:
        download_path = os.path.expandvars(download_path)
    else:
        user_profile = os.environ.get("USERPROFILE", os.path.expanduser("~"))
        download_path = os.path.join(user_profile, "Downloads")

    download_path = os.path.abspath(download_path)
    os.makedirs(download_path, exist_ok=True)
    return download_path


def get_service_chrome_profile_directory(service_name):
    local_app_data = os.environ.get("LOCALAPPDATA")
    if not local_app_data:
        local_app_data = os.path.join(os.environ.get("USERPROFILE", os.path.expanduser("~")), "AppData", "Local")

    safe_service_name = "".join(
        character for character in str(service_name)
        if character.isalnum() or character in ("_", "-")
    ) or "Browser"
    profile_path = os.path.join(local_app_data, "Urban_QGIS_Toolkit", f"{safe_service_name}ChromeProfile")
    os.makedirs(profile_path, exist_ok=True)
    return profile_path


def _get_vworld_chrome_profile_directory():
    return get_service_chrome_profile_directory("VWorld")


def _chrome_launch_options(headless, downloads_path=None, args=None):
    options = {
        "headless": headless,
        "chromium_sandbox": True,
        "args": args or [],
    }
    chrome_path = _find_chrome_executable()
    if chrome_path:
        options["executable_path"] = chrome_path
        logger.info("설치된 Chrome 사용: %s", chrome_path)
    else:
        logger.warning("설치된 Chrome을 찾지 못해 Playwright Chromium을 사용합니다.")

    if downloads_path:
        options["downloads_path"] = downloads_path

    return options


async def get_or_create_service_browser(
    dock_widget,
    service_name,
    context_attr,
    browser_attr,
    page_attr,
    chrome_args,
    accept_downloads=False,
    downloads_path=None,
):
    context = getattr(dock_widget, context_attr, None)
    if context is not None:
        try:
            page = await context.new_page()
            setattr(dock_widget, page_attr, page)
            return context, page, True
        except Exception:
            setattr(dock_widget, context_attr, None)

    profile_path = get_service_chrome_profile_directory(service_name)
    launch_options = _chrome_launch_options(
        headless=False,
        downloads_path=downloads_path,
        args=chrome_args,
    )
    browser = None
    try:
        context = await dock_widget._playwright_instance.chromium.launch_persistent_context(
            user_data_dir=profile_path,
            no_viewport=True,
            accept_downloads=accept_downloads,
            **launch_options,
        )
        browser = context.browser
    except Exception as persistent_error:
        persistent_summary = str(persistent_error).splitlines()[0]
        print(
            "[WARN] Chrome 영구 프로필을 열지 못해 임시 자동화 창으로 전환합니다: "
            f"{persistent_summary}"
        )
        browser = await dock_widget._playwright_instance.chromium.launch(
            **launch_options,
        )
        context = await browser.new_context(
            no_viewport=True,
            accept_downloads=accept_downloads,
        )

    page = context.pages[0] if context.pages else await context.new_page()
    setattr(dock_widget, context_attr, context)
    setattr(dock_widget, browser_attr, browser)
    setattr(dock_widget, page_attr, page)
    return context, page, False


def _unique_download_path(download_directory, filename):
    safe_filename = os.path.basename(filename) or "download"
    target_path = os.path.join(download_directory, safe_filename)
    if not os.path.exists(target_path):
        return target_path

    name, extension = os.path.splitext(safe_filename)
    number = 1
    while True:
        target_path = os.path.join(download_directory, f"{name} ({number}){extension}")
        if not os.path.exists(target_path):
            return target_path
        number += 1


def _plain_text(html_text):
    text = re.sub(r"<br\s*/?>", " ", html_text or "", flags=re.IGNORECASE)
    return re.sub(r"<[^>]+>", "", text).strip()


def vworld_backend_login(dock_widget, callback=None, quiet=False):
    waiters = getattr(dock_widget, "_vworld_login_waiters", None)
    if waiters is not None:
        if callback is not None:
            waiters.append(callback)
        return
    dock_widget._vworld_login_waiters = [callback] if callback is not None else []

    def finish(ok, reason=""):
        waiting = getattr(dock_widget, "_vworld_login_waiters", None) or []
        dock_widget._vworld_login_waiters = None
        for waiter in waiting:
            waiter(ok, reason)

    user_id = ""
    user_pw = ""
    if hasattr(dock_widget, 'input_id'):
        user_id = dock_widget.input_id.text().strip()
    if hasattr(dock_widget, 'input_pw'):
        user_pw = dock_widget.input_pw.text().strip()

    if not user_id or not user_pw:
        if not quiet:
            QtWidgets.QMessageBox.warning(dock_widget, "경고", "플러그인 창에 아이디와 비밀번호를 입력해 주세요.")
        finish(False, "설정 탭에 브이월드 아이디와 비밀번호를 입력해 주세요.")
        return

    if hasattr(dock_widget, 'Vworld_status'):
        dock_widget.Vworld_status.setText("크롬 구동 중")
        dock_widget.Vworld_status.setStyleSheet("color: green;")
    QtWidgets.QApplication.processEvents()

    async def _run_login_only():
        try:
            from playwright.async_api import async_playwright
        except ImportError:
            if hasattr(dock_widget, 'Vworld_status'):
                dock_widget.Vworld_status.setText("Playwright 미설치")
            finish(False, "Playwright 가 설치되어 있지 않습니다.")
            return

        browser = None
        login_ok = False
        try:
            if not hasattr(dock_widget, '_playwright_instance') or not dock_widget._playwright_instance:
                dock_widget._playwright_instance = await async_playwright().start()

            old_login_browser = getattr(dock_widget, "vworld_login_browser", None)
            if old_login_browser is not None:
                try:
                    await old_login_browser.close()
                except Exception:
                    pass
            else:
                old_context = getattr(dock_widget, "vworld_context", None)
                if old_context is not None and old_context is not getattr(dock_widget, "vworld_visible_context", None):
                    try:
                        await dock_widget.vworld_browser.close()
                    except Exception:
                        pass
            dock_widget.vworld_context = None
            dock_widget.vworld_login_browser = None
            dock_widget.vworld_login_context = None
            dock_widget.vworld_login_page = None

            browser = await dock_widget._playwright_instance.chromium.launch(
                **_chrome_launch_options(
                    headless=True,
                    args=[]
                )
            )
            context = await browser.new_context(
                viewport={'width': 1920, 'height': 1080},
                accept_downloads=True,
            )
            page = await context.new_page()

            if hasattr(dock_widget, 'Vworld_status'):
                dock_widget.Vworld_status.setText("로그인 시도 중")
                dock_widget.Vworld_status.setStyleSheet("color: green")
            QtWidgets.QApplication.processEvents()

            await page.goto("https://www.vworld.kr/v4po_usrlogin_a001.do", wait_until="domcontentloaded")

            try:
                await page.wait_for_selector("#loginId", timeout=10000)
            except Exception:
                raise RuntimeError(f"로그인 입력칸을 찾지 못했습니다 (현재 페이지: {await page.title()} / {page.url})")
            await page.locator("#loginId").fill(user_id)
            await page.wait_for_timeout(100)

            await page.wait_for_selector("#loginPwd", timeout=5000)
            await page.locator("#loginPwd").fill(user_pw)
            await page.wait_for_timeout(100)

            login_result = {}

            async def capture_login_result(route):
                response = await route.fetch()
                try:
                    login_result.update((await response.json()).get("resultMap") or {})
                except Exception:
                    pass
                await route.fulfill(response=response)

            await page.route(lambda url: "v4po_usrlogin_a004.do" in url, capture_login_result)

            button_selector = "button.bt.max.bg.primary"
            async with page.expect_response(lambda r: "v4po_usrlogin_a004.do" in r.url, timeout=10000):
                await page.click(button_selector)
            result = login_result.get("result")
            message = _plain_text(login_result.get("msg"))

            if result == "success":
                await page.wait_for_timeout(1500)
                await page.wait_for_load_state("load")
                login_ok = True

                dock_widget.vworld_browser = browser
                dock_widget.vworld_context = context
                dock_widget.vworld_page = page
                dock_widget.vworld_login_browser = browser
                dock_widget.vworld_login_context = context
                dock_widget.vworld_login_page = page

                if hasattr(dock_widget, 'Vworld_status'):
                    dock_widget.Vworld_status.setText("로그인 완료")
                    dock_widget.Vworld_status.setStyleSheet("color: blue; font-weight: bold;")
            elif result == "error":
                print(f"[ERROR] 브이월드 로그인 실패: {message}")
                if hasattr(dock_widget, 'Vworld_status'):
                    dock_widget.Vworld_status.setText("로그인 실패: 아이디·비밀번호 확인")
                    dock_widget.Vworld_status.setStyleSheet("color: red; font-weight: bold;")
            elif not result:
                print("[ERROR] 브이월드 로그인 결과를 확인하지 못했습니다.")
                if hasattr(dock_widget, 'Vworld_status'):
                    dock_widget.Vworld_status.setText("로그인 실패")
                    dock_widget.Vworld_status.setStyleSheet("color: red;")
            else:
                print(f"[WARN] 브이월드 안내: {message}")
                print("[WARN] 브이월드 사이트(https://www.vworld.kr)에서 직접 로그인해 안내에 따라 처리한 뒤 다시 로그인하세요.")
                if hasattr(dock_widget, 'Vworld_status'):
                    dock_widget.Vworld_status.setText("비밀번호 변경 필요 (사이트)")
                    dock_widget.Vworld_status.setStyleSheet("color: red; font-weight: bold;")

        except Exception as err:
            print(f"[ERROR] 백그라운드 로그인 실패: {str(err).strip().splitlines()[0] if str(err).strip() else err}")
            if hasattr(dock_widget, 'Vworld_status'):
                dock_widget.Vworld_status.setText("로그인 실패")
                dock_widget.Vworld_status.setStyleSheet("color: red;")

        finally:
            if not login_ok and browser is not None:
                try:
                    await browser.close()
                except Exception:
                    pass
            status = dock_widget.Vworld_status.text() if hasattr(dock_widget, 'Vworld_status') else ""
            finish(login_ok, "" if login_ok else (status or "브이월드 로그인 실패"))

    try:
        loop = asyncio.get_event_loop()
        loop.create_task(_run_login_only())
        if not loop.is_running():
            _ensure_playwright_event_pump(dock_widget, loop)
    except Exception as e:
        print(f"[ERROR] 루프 예외: {e}")
        finish(False, f"로그인을 시작하지 못했습니다: {e}")


def ensure_vworld_login(dock_widget, timeout=120):
    import time

    if getattr(dock_widget, "vworld_context", None):
        return True, ""
    user_id = dock_widget.input_id.text().strip() if hasattr(dock_widget, "input_id") else ""
    user_pw = dock_widget.input_pw.text().strip() if hasattr(dock_widget, "input_pw") else ""
    if not user_id or not user_pw:
        return False, "설정 탭에 브이월드 아이디·비밀번호가 없습니다."
    state = {}
    print("[브이월드] 로그인이 필요해 저장된 아이디로 자동 로그인합니다...")
    QtWidgets.QApplication.setOverrideCursor(QtCore.Qt.CursorShape.WaitCursor)
    try:
        vworld_backend_login(dock_widget, callback=lambda ok, reason: state.update(ok=ok, reason=reason), quiet=True)
        deadline = time.monotonic() + timeout
        while "ok" not in state and time.monotonic() < deadline:
            QtWidgets.QApplication.processEvents()
            time.sleep(0.02)
    finally:
        QtWidgets.QApplication.restoreOverrideCursor()
    ok = bool(state.get("ok")) and bool(getattr(dock_widget, "vworld_context", None))
    if ok:
        print("[OK] 브이월드 자동 로그인 완료")
        return True, ""
    return False, state.get("reason") or "브이월드 자동 로그인이 시간 안에 끝나지 않았습니다."


def vworld_backend_search(
    dock_widget,
    search_query_override=None,
    after_search=None,
    download_directory_override=None,
):
    if not hasattr(dock_widget, 'vworld_context') or not dock_widget.vworld_context:
        QtWidgets.QMessageBox.warning(dock_widget, "경고", "먼저 로그인을 진행해 주세요.")
        return

    search_query = (search_query_override or "").strip()
    if not search_query and hasattr(dock_widget, 'input_search_vworld'):
        search_query = dock_widget.input_search_vworld.text().strip()

    if not search_query:
        QtWidgets.QMessageBox.warning(dock_widget, "경고", "검색어를 입력해 주세요.")
        return

    if hasattr(dock_widget, 'Vworld_status'):
        dock_widget.Vworld_status.setText(f"'{search_query}' 검색 창 띄우는 중...")
        dock_widget.Vworld_status.setStyleSheet("color: black;")
    QtWidgets.QApplication.processEvents()

    async def _run_search_process():
        try:
            cookies = await dock_widget.vworld_context.cookies()

            download_path = (
                os.path.abspath(download_directory_override)
                if download_directory_override
                else _get_download_directory()
            )
            os.makedirs(download_path, exist_ok=True)
            profile_path = _get_vworld_chrome_profile_directory()
            target_x, target_y, target_w, target_h, has_other_monitor = get_opposite_monitor_geometry(dock_widget.iface)
            chrome_args = [
                f"--window-position={target_x},{target_y}",
                f"--window-size={target_w},{target_h}",
            ]
            if has_other_monitor:
                chrome_args.append("--start-maximized")


            new_context, page, _ = await get_or_create_service_browser(
                dock_widget,
                "VWorld",
                "vworld_visible_context",
                "vworld_browser",
                "vworld_page",
                chrome_args,
                accept_downloads=True,
                downloads_path=download_path,
            )

            await new_context.add_cookies(cookies)

            async def save_download_permanently(download):
                try:
                    completed_filename = download.suggested_filename
                    if native_download_enabled:
                        download_error = await download.failure()
                        if download_error:
                            raise RuntimeError(download_error)
                    else:
                        target_path = _unique_download_path(
                            download_path,
                            download.suggested_filename
                        )
                        await download.save_as(target_path)
                        completed_filename = os.path.basename(target_path)

                    print(f"[OK] {completed_filename} 다운로드 완료")
                    if hasattr(dock_widget, 'Vworld_status'):
                        dock_widget.Vworld_status.setText("다운로드 완료")
                        dock_widget.Vworld_status.setStyleSheet("color: blue; font-weight: bold;")
                except Exception as download_error:
                    print(f"[ERROR] 다운로드 저장 실패: {download_error}")
                    if hasattr(dock_widget, 'Vworld_status'):
                        dock_widget.Vworld_status.setText("다운로드 저장 실패")
                        dock_widget.Vworld_status.setStyleSheet("color: red; font-weight: bold;")

            native_download_enabled = False
            try:
                cdp_session = await new_context.new_cdp_session(page)
                await cdp_session.send(
                    "Browser.setDownloadBehavior",
                    {
                        "behavior": "allow",
                        "downloadPath": download_path,
                        "eventsEnabled": True,
                    }
                )
                native_download_enabled = True
            except Exception as cdp_error:
                print(f"[WARN] Chrome 기본 다운로드 설정 실패: {cdp_error}")

            if after_search is None:
                page.on("download", save_download_permanently)

            dock_widget.vworld_browser = new_context.browser
            dock_widget.vworld_context = new_context
            dock_widget.vworld_visible_context = new_context
            dock_widget.vworld_page = page
            dock_widget.vworld_profile_path = profile_path

            await page.goto("https://www.vworld.kr/dtmk/dtmk_ntads_s001.do", wait_until="domcontentloaded")

            search_selector = "#searchKeyword"
            await page.wait_for_selector(search_selector, timeout=5000)
            await page.locator(search_selector).fill(search_query)
            await page.wait_for_timeout(200)

            await page.locator(search_selector).press("Enter")
            await page.wait_for_load_state("load")

            if hasattr(dock_widget, 'Vworld_status'):
                dock_widget.Vworld_status.setText("검색 완료 · 다운로드 대기 중")
                dock_widget.Vworld_status.setStyleSheet("color: blue; font-weight: bold;")

            if after_search is not None:
                await after_search(new_context, page)

        except Exception as err:
            print(f"[ERROR] 검색 처리 중 실패: {err}")
            if hasattr(dock_widget, 'Vworld_status'):
                dock_widget.Vworld_status.setText("검색 실패")
                dock_widget.Vworld_status.setStyleSheet("color: red;")
            if after_search is not None:
                status_label = getattr(dock_widget, "elevation_status", None)
                if status_label is not None:
                    status_label.setText(f"실패: {err}")
                    status_label.setStyleSheet("color: rgb(180, 45, 45);")
                run_button = getattr(dock_widget, "elevation_run_button", None)
                if run_button is not None:
                    run_button.setEnabled(True)

    try:
        loop = asyncio.get_event_loop()
        loop.create_task(_run_search_process())
        if not loop.is_running():
            _ensure_playwright_event_pump(dock_widget, loop)
    except Exception as e:
        print(f"[ERROR] 루프 예외: {e}")


_DOWNLOAD_PROGRESS = {}


def _new_progress():
    import time
    return {"phase": "list", "method": "", "filename": "", "received": 0, "total": 0,
            "started": time.time(), "download_started": None}


def _start_progress(progress, method, filename, total=0, watch_folder=None, files_before=None):
    import time
    progress.update(phase="download", method=method, filename=filename, received=0, total=int(total or 0),
                    download_started=time.time(), watch_folder=watch_folder, files_before=files_before or {})


def _folder_growth(folder, files_before):
    total = 0
    try:
        names = os.listdir(folder)
    except OSError:
        return 0
    for name in names:
        path = os.path.join(folder, name)
        try:
            stat = os.stat(path)
        except OSError:
            continue
        if not os.path.isfile(path):
            continue
        if files_before.get(name) != (stat.st_mtime_ns, stat.st_size):
            total += stat.st_size
    return total


def download_progress(task):
    import time
    state = _DOWNLOAD_PROGRESS.get(task)
    if not state or state.get("phase") == "done":
        return None
    info = dict(state)
    if info["phase"] == "download" and info.get("watch_folder"):
        info["received"] = _folder_growth(info["watch_folder"], info.get("files_before") or {})
    started = info.get("download_started")
    info["elapsed"] = time.time() - (started or info["started"])
    info["speed"] = info["received"] / info["elapsed"] if started and info["elapsed"] > 0.5 else 0
    return info


def _track_progress(task, progress):
    _DOWNLOAD_PROGRESS[task] = progress
    task.add_done_callback(lambda done_task: _DOWNLOAD_PROGRESS.pop(done_task, None))


def cancel_download_task(task):
    if isinstance(task, asyncio.Task) and not task.done():
        task.cancel()
        return True
    return False


def _stop_listening_downloads(page, handler):
    try:
        page.remove_listener("download", handler)
    except Exception:
        pass


async def _cancel_browser_downloads(downloads):
    for download in downloads:
        try:
            await download.cancel()
        except Exception as error:
            print(f"[WARN] 크롬 다운로드 취소 실패: {error}")


def vworld_download_named_file(
    dock_widget,
    filename,
    output_directory,
    completed_callback=None,
    failed_callback=None,
):
    logged_in, reason = ensure_vworld_login(dock_widget)
    if not logged_in:
        QtWidgets.QMessageBox.warning(
            dock_widget,
            "브이월드 로그인 필요",
            f"설정 탭에서 브이월드 로그인을 먼저 해 주세요.\n({reason})",
        )
        return False

    filename = os.path.basename(str(filename).strip())
    if not filename:
        QtWidgets.QMessageBox.warning(dock_widget, "입력 확인", "다운로드 파일명이 비어 있습니다.")
        return False

    output_directory = os.path.abspath(output_directory)
    os.makedirs(output_directory, exist_ok=True)

    started_downloads = []
    progress = _new_progress()

    def on_download(download):
        started_downloads.append(download)

    async def _download_in_background():
        page = None
        try:
            context = getattr(dock_widget, "vworld_login_context", None)
            page = getattr(dock_widget, "vworld_login_page", None)

            if context is not None:
                try:
                    await context.cookies()
                except Exception:
                    context = None
                    page = None

            if context is None:
                source_context = getattr(dock_widget, "vworld_context", None)
                if source_context is None:
                    raise RuntimeError("브이월드 로그인이 필요합니다.")

                storage_state = await source_context.storage_state()
                browser = await dock_widget._playwright_instance.chromium.launch(
                    **_chrome_launch_options(headless=True, args=[])
                )
                context = await browser.new_context(
                    storage_state=storage_state,
                    viewport={'width': 1920, 'height': 1080},
                    accept_downloads=True,
                )
                page = await context.new_page()
                dock_widget.vworld_login_browser = browser
                dock_widget.vworld_login_context = context
                dock_widget.vworld_login_page = page
            elif page is None or page.is_closed():
                page = await context.new_page()
                dock_widget.vworld_login_page = page

            try:
                cdp_session = await context.new_cdp_session(page)
                await cdp_session.send(
                    "Browser.setDownloadBehavior",
                    {
                        "behavior": "allow",
                        "downloadPath": output_directory,
                        "eventsEnabled": True,
                    },
                )
            except Exception as cdp_error:
                print(f"[WARN] 백그라운드 Chrome 다운로드 경로 설정 실패: {cdp_error}")

            if hasattr(dock_widget, "Vworld_status"):
                dock_widget.Vworld_status.setText("백그라운드에서 표고 자료 찾는 중")
                dock_widget.Vworld_status.setStyleSheet("color: black;")

            base_url = (
                "https://www.vworld.kr/dtmk/dtmk_ntads_s002.do"
                "?datIde=30205&dsId=30205&datPageSize=100"
                "&searchKeyword=%EC%88%98%EC%B9%98%EC%A7%80%ED%98%95%EB%8F%84"
                "&svcCde=MK&datPageIndex={}"
            )

            download_button = None
            target_item = None
            for page_number in range(1, 5):
                await page.goto(
                    base_url.format(page_number),
                    wait_until="domcontentloaded",
                )
                await page.wait_for_selector(
                    "article article ul > li",
                    state="attached",
                    timeout=15000,
                )
                item = page.locator("article article ul > li").filter(
                    has_text=filename
                ).first
                if await item.count():
                    target_item = item
                    download_button = item.get_by_role(
                        "button", name="다운로드", exact=True
                    )
                    break

            if target_item is None or download_button is None:
                raise RuntimeError(f"VWorld 파일 목록에서 찾지 못했습니다: {filename}")

            onclick_text = await download_button.get_attribute("onclick") or ""
            size_match = re.search(r"download\([^,]+,[^,]+,\s*['\"]?(\d+)", onclick_text)
            file_size_kb = int(size_match.group(1)) if size_match else 0

            files_before = {}
            for existing_name in os.listdir(output_directory):
                existing_path = os.path.join(output_directory, existing_name)
                if os.path.isfile(existing_path):
                    stat = os.stat(existing_path)
                    files_before[existing_name] = (stat.st_mtime_ns, stat.st_size)
            target_path = _unique_download_path(output_directory, filename)

            page.on("download", on_download)
            if file_size_kb > _HTTP_DOWNLOAD_MAX_KB:
                raise RuntimeError(big_file_message(file_size_kb))
            _start_progress(progress, "크롬", filename, file_size_kb * 1024, output_directory, files_before)
            async with page.expect_download(timeout=120000) as download_info:
                await download_button.click()

            download = await download_info.value
            download_error = await download.failure()
            if download_error:
                raise RuntimeError(download_error)

            native_candidates = []
            for current_name in os.listdir(output_directory):
                current_path = os.path.join(output_directory, current_name)
                if not os.path.isfile(current_path):
                    continue
                stat = os.stat(current_path)
                current_signature = (stat.st_mtime_ns, stat.st_size)
                if files_before.get(current_name) != current_signature:
                    native_candidates.append((stat.st_mtime_ns, current_path))

            if native_candidates:
                _, native_path = max(native_candidates)
                if os.path.normcase(native_path) != os.path.normcase(target_path):
                    os.replace(native_path, target_path)
            else:
                await download.save_as(target_path)
            reject_installer_zip(target_path)

            print(f"[OK] VWorld 자동 다운로드 완료: {target_path}")
            if hasattr(dock_widget, "Vworld_status"):
                dock_widget.Vworld_status.setText("표고 자료 다운로드 완료")
                dock_widget.Vworld_status.setStyleSheet(
                    "color: blue; font-weight: bold;"
                )
            if page is not None:
                _stop_listening_downloads(page, on_download)
            progress["phase"] = "done"
            if completed_callback is not None:
                completed_callback(target_path)

        except asyncio.CancelledError:
            await _cancel_browser_downloads(started_downloads)
            if page is not None:
                _stop_listening_downloads(page, on_download)
            print(f"[취소] VWorld 지정 파일 다운로드 취소: {filename}")
            status_label = getattr(dock_widget, "elevation_status", None)
            if status_label is not None:
                status_label.setText("다운로드를 취소했습니다.")
                status_label.setStyleSheet("color: rgb(180, 45, 45);")
            run_button = getattr(dock_widget, "elevation_run_button", None)
            if run_button is not None:
                run_button.setEnabled(True)
            if failed_callback is not None:
                failed_callback("취소", True)

        except Exception as error:
            if page is not None:
                _stop_listening_downloads(page, on_download)
            if failed_callback is not None:
                failed_callback(str(error), False)
            print(f"[ERROR] VWorld 지정 파일 다운로드 실패: {error}")
            if hasattr(dock_widget, "Vworld_status"):
                dock_widget.Vworld_status.setText("표고 자료 다운로드 실패")
                dock_widget.Vworld_status.setStyleSheet(
                    "color: red; font-weight: bold;"
                )
            status_label = getattr(dock_widget, "elevation_status", None)
            if status_label is not None:
                status_label.setText(f"실패: {error}")
                status_label.setStyleSheet("color: rgb(180, 45, 45);")
            run_button = getattr(dock_widget, "elevation_run_button", None)
            if run_button is not None:
                run_button.setEnabled(True)

    try:
        loop = asyncio.get_event_loop()
        task = loop.create_task(_download_in_background())
        _track_progress(task, progress)

        def _cancelled_before_start(done_task):
            if done_task.cancelled():
                print(f"[취소] VWorld 지정 파일 다운로드 취소(시작 전): {filename}")
                run_button = getattr(dock_widget, "elevation_run_button", None)
                if run_button is not None:
                    run_button.setEnabled(True)
                if failed_callback is not None:
                    failed_callback("취소", True)
        task.add_done_callback(_cancelled_before_start)
        if not loop.is_running():
            _ensure_playwright_event_pump(dock_widget, loop)
    except Exception as error:
        print(f"[ERROR] 백그라운드 다운로드 루프 예외: {error}")
        status_label = getattr(dock_widget, "elevation_status", None)
        if status_label is not None:
            status_label.setText(f"실패: {error}")
            status_label.setStyleSheet("color: rgb(180, 45, 45);")
        run_button = getattr(dock_widget, "elevation_run_button", None)
        if run_button is not None:
            run_button.setEnabled(True)
        if failed_callback is not None:
            failed_callback(str(error), False)
        return False
    return task


_LIST_CACHE = {}
_LIST_CACHE_SECONDS = 60
_LIST_ROW_REGEX = re.compile(r"<li\b[^>]*>(.*?)</li>", re.S)
_DOWNLOAD_ARGS_REGEX = re.compile(r"listFnc\.download\(\s*'([^']+)'\s*,\s*'([^']+)'\s*,\s*'(\d+)'")
_HTTP_DOWNLOAD_URL = "https://www.vworld.kr/dtmk/downloadResourceFile.do"
INSTALLER_ZIP_MESSAGE = (
    "VWorld 가 자료 대신 다운로드 프로그램 설치 파일(raonkSetup.exe)을 보냈습니다. "
    "500MB 가 넘는 파일은 VWorld 의 다운로드 프로그램(RAON K)으로만 받을 수 있어 자동 받기가 안 됩니다. "
    "VWorld 사이트에서 직접 받아 저장 폴더에 넣어 주세요."
)


def installer_only_zip(path):
    import zipfile

    try:
        with zipfile.ZipFile(path) as archive:
            names = [name for name in archive.namelist() if not name.endswith("/")]
    except (OSError, zipfile.BadZipFile):
        return False
    return bool(names) and all(name.lower().endswith((".exe", ".msi")) for name in names)


def reject_installer_zip(path):
    if path and os.path.isfile(path) and installer_only_zip(path):
        try:
            os.remove(path)
        except OSError:
            pass
        raise RuntimeError(INSTALLER_ZIP_MESSAGE)


_HTTP_DOWNLOAD_MAX_KB = 512000
BIG_FILE_MARK = "500MB 넘는 파일"


def big_file_message(size_kb):
    return (
        f"VWorld 는 {BIG_FILE_MARK}({int(size_kb) / 1024:,.0f}MB)을 자동으로 받지 못하게 막아 둡니다. "
        "VWorld 사이트에서 직접 받아(RAON K 다운로드 프로그램 필요) 저장 폴더에 넣어 주세요."
    )


def _fetch_list_page_html(url):
    import urllib.request

    request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(request, timeout=15) as response:
        return response.read().decode("utf-8", errors="replace")


def _http_list_items(url):
    import html as html_module
    import time

    cached = _LIST_CACHE.get(url)
    if cached and time.time() - cached[0] < _LIST_CACHE_SECONDS:
        return cached[1]
    source = _fetch_list_page_html(url)
    source = re.sub(r"<!--.*?-->", "", source, flags=re.S)
    items = []
    for inner in _LIST_ROW_REGEX.findall(source):
        if "chkDs" not in inner:
            continue
        text = html_module.unescape(re.sub(r"<[^>]+>", " ", inner))
        args_match = _DOWNLOAD_ARGS_REGEX.search(inner)
        args = (args_match.group(1), args_match.group(2), int(args_match.group(3))) if args_match else None
        items.append((re.sub(r"\s+", " ", text).strip(), args))
    _LIST_CACHE[url] = (time.time(), items)
    return items


def _http_list_rows(url):
    return [text for text, _args in _http_list_items(url)]


def _match_list_rows(texts, page_number, pattern, row_name, candidates, extras=None, infos=None):
    file_rows = 0
    for index, text in enumerate(texts):
        if row_name is not None:
            name = row_name(text)
            file_rows += 1
            if not name:
                continue
        else:
            name_match = re.search(r"([0-9A-Za-z_가-힣().\-]+\.zip)", text)
            if not name_match:
                continue
            file_rows += 1
            name = name_match.group(1)
        if not pattern.fullmatch(name):
            continue
        date_match = (re.search(r"갱신일\s*(\d{4}-\d{2}-\d{2})", text)
                      or re.search(r"기준일\s*(\d{4}-\d{2}(?:-\d{2})?)", text)
                      or re.search(r"갱신일\s*(\d{4}-\d{2})", text))
        base_date = date_match.group(1) if date_match else ""
        candidates.append((base_date, name, page_number))
        if extras is not None and infos is not None:
            infos[(base_date, name, page_number)] = extras[index]
    return file_rows


def _http_find_candidates(detail_url, max_pages, pattern, row_name):
    candidates = []
    infos = {}
    total_rows = 0
    for page_number in range(1, max_pages + 1):
        items = _http_list_items(detail_url.format(page_number))
        file_rows = _match_list_rows(
            [text for text, _args in items], page_number, pattern, row_name, candidates,
            extras=[args for _text, args in items], infos=infos,
        )
        total_rows += file_rows
        if file_rows < 100:
            break
    return (candidates, infos) if total_rows else None


class _HttpDownloadCancelled(Exception):
    pass

def _http_download_file(url, cookie_header, target_path, cancel_event, progress=None):
    import urllib.request
    import zipfile

    part_path = target_path + ".part"
    request = urllib.request.Request(url, headers={
        "User-Agent": "Mozilla/5.0",
        "Cookie": cookie_header,
        "Referer": "https://www.vworld.kr/dtmk/dtmk_ntads_s002.do",
    })
    try:
        with urllib.request.urlopen(request, timeout=60) as response, open(part_path, "wb") as output:
            length = response.headers.get("Content-Length")
            if progress is not None and length and length.isdigit():
                progress["total"] = int(length)
            while True:
                if cancel_event.is_set():
                    raise _HttpDownloadCancelled()
                chunk = response.read(1024 * 1024)
                if not chunk:
                    break
                output.write(chunk)
                if progress is not None:
                    progress["received"] += len(chunk)
        if not zipfile.is_zipfile(part_path):
            raise RuntimeError("zip 이 아닌 응답(로그인이 풀렸거나 받을 수 없는 파일)")
        reject_installer_zip(part_path)
        os.replace(part_path, target_path)
    finally:
        if os.path.exists(part_path):
            os.remove(part_path)


async def _vworld_cookie_header(dock_widget):
    for name in ("vworld_login_context", "vworld_context"):
        context = getattr(dock_widget, name, None)
        if context is None:
            continue
        try:
            cookies = await context.cookies("https://www.vworld.kr")
        except asyncio.CancelledError:
            raise
        except Exception:
            continue
        if cookies:
            return "; ".join(f"{cookie['name']}={cookie['value']}" for cookie in cookies)
    return ""


def legacy_dated_file(path):
    folder, name = os.path.split(path)
    match = re.search(r"\((\d{2})(\d{2})(\d{2})?\)(\.[^.()]*)?$", name)
    if not match:
        return None
    year, month, day, extension = match.group(1), match.group(2), match.group(3), match.group(4) or ""
    head = name[:match.start()]
    olds = ([f"{year}.{month}.{day}"] if day else []) + [f"{year}.{month}"]
    for old in olds:
        candidate = os.path.join(folder, f"{head}({old}){extension}")
        if os.path.isfile(candidate):
            return candidate
    return None


def rename_legacy_dated(old_path, new_path):
    try:
        os.replace(old_path, new_path)
    except OSError as error:
        print(f"[VWorld] 예전 이름 파일 이름 바꾸기 실패(그대로 씀): {old_path} · {error}")
        return old_path
    old_folder, new_folder = os.path.splitext(old_path)[0], os.path.splitext(new_path)[0]
    if os.path.isdir(old_folder) and not os.path.exists(new_folder):
        old_stem, new_stem = os.path.basename(old_folder), os.path.basename(new_folder)
        try:
            for current_root, _dirs, filenames in os.walk(old_folder):
                for filename in filenames:
                    if filename.startswith(old_stem):
                        os.replace(os.path.join(current_root, filename),
                                   os.path.join(current_root, new_stem + filename[len(old_stem):]))
            os.replace(old_folder, new_folder)
        except OSError as error:
            print(f"[VWorld] 풀어 둔 폴더 이름 바꾸기 실패(새 이름으로 다시 풂): {old_folder} · {error}")
    print(f"[VWorld] 파일명 날짜를 일까지로 바꿈: {os.path.basename(old_path)} → {os.path.basename(new_path)}")
    return new_path


def vworld_download_matching_file(
    dock_widget,
    dataset_id,
    filename_regex,
    output_directory,
    save_name_builder=None,
    result_callback=None,
    max_pages=5,
    skip_existing=True,
    check_only=False,
    detail_url=None,
    row_name=None,
):
    progress = _new_progress()

    def report(**result):
        progress["phase"] = "done"
        if result.get("error"):
            from .error_text import explain, humanize

            if explain(result["error"]):
                print(f"[브이월드] 받기 오류 원문: {result['error']}")
                result["error"] = humanize(result["error"], 400)
        if result_callback is not None:
            result_callback(result)

    if not ensure_vworld_login(dock_widget)[0]:
        report(status="failed", error="브이월드 로그인이 필요합니다.")
        return False

    pattern = re.compile(filename_regex)
    output_directory = os.path.abspath(output_directory)
    if not check_only:
        os.makedirs(output_directory, exist_ok=True)
    if detail_url is None:
        detail_url = (
            "https://www.vworld.kr/dtmk/dtmk_ntads_s002.do"
            f"?datIde={dataset_id}&dsId={dataset_id}&datPageSize=100"
            "&svcCde=MK&datPageIndex={}"
        )

    started_downloads = []

    def on_download(download):
        started_downloads.append(download)

    def _decide(candidates):
        if not candidates:
            report(status="not_found")
            return None
        base_date, filename, page_number = max(candidates)
        if check_only:
            report(status="available", filename=filename, base_date=base_date)
            return None
        save_name = save_name_builder(filename, base_date) if save_name_builder else filename
        target_path = os.path.join(output_directory, save_name)
        existing = target_path if os.path.isfile(target_path) else legacy_dated_file(target_path)
        if skip_existing and existing and existing != target_path:
            existing = rename_legacy_dated(existing, target_path)
        if skip_existing and existing:
            report(status="skipped", path=existing, filename=filename, base_date=base_date)
            return None
        return base_date, filename, page_number, target_path

    async def _download_matching():
        page = None
        try:
            loop = asyncio.get_event_loop()
            candidates = None
            try:
                found = await loop.run_in_executor(
                    None, _http_find_candidates, detail_url, max_pages, pattern, row_name
                )
            except asyncio.CancelledError:
                raise
            except Exception as http_error:
                found = None
                print(f"[WARN] VWorld 목록 빠른 조회 실패, 크롬으로 다시 봅니다: {http_error}")
            if found is not None:
                candidates, download_infos = found
                chosen = _decide(candidates)
                if chosen is None:
                    return

                base_date, filename, page_number, target_path = chosen
                download_args = download_infos.get((base_date, filename, page_number))
                if download_args and int(download_args[2]) > _HTTP_DOWNLOAD_MAX_KB:
                    report(status="failed", error=big_file_message(download_args[2]),
                           filename=filename, base_date=base_date)
                    return
                if download_args:
                    import threading

                    ds_id, file_no, size_kb = download_args
                    file_url = f"{_HTTP_DOWNLOAD_URL}?ds_id={ds_id}&fileNo={file_no}"
                    cancel_event = threading.Event()
                    http_done = False
                    try:
                        cookie_header = await _vworld_cookie_header(dock_widget)
                        if not cookie_header:
                            raise RuntimeError("로그인 쿠키 없음")
                        os.makedirs(output_directory, exist_ok=True)
                        _start_progress(progress, "HTTP", filename, int(size_kb) * 1024)
                        await loop.run_in_executor(
                            None, _http_download_file, file_url, cookie_header, target_path, cancel_event, progress
                        )
                        http_done = True
                    except asyncio.CancelledError:
                        cancel_event.set()
                        raise
                    except Exception as http_error:
                        print(f"[WARN] VWorld HTTP 다운로드 실패, 크롬으로 다시 받습니다: {http_error}")
                    if http_done:
                        print(f"[OK] VWorld 다운로드 완료(HTTP): {target_path}")
                        report(status="downloaded", path=target_path, filename=filename, base_date=base_date)
                        return

            context = getattr(dock_widget, "vworld_login_context", None)
            page = getattr(dock_widget, "vworld_login_page", None)
            if context is not None:
                try:
                    await context.cookies()
                except Exception:
                    context = None
                    page = None
            if context is None:
                source_context = getattr(dock_widget, "vworld_context", None)
                if source_context is None:
                    raise RuntimeError("브이월드 로그인이 필요합니다.")
                storage_state = await source_context.storage_state()
                browser = await dock_widget._playwright_instance.chromium.launch(
                    **_chrome_launch_options(headless=True, args=[])
                )
                context = await browser.new_context(
                    storage_state=storage_state,
                    viewport={'width': 1920, 'height': 1080},
                    accept_downloads=True,
                )
                page = await context.new_page()
                dock_widget.vworld_login_browser = browser
                dock_widget.vworld_login_context = context
                dock_widget.vworld_login_page = page
            elif page is None or page.is_closed():
                page = await context.new_page()
                dock_widget.vworld_login_page = page

            try:
                cdp_session = await context.new_cdp_session(page)
                await cdp_session.send(
                    "Browser.setDownloadBehavior",
                    {"behavior": "allow", "downloadPath": output_directory, "eventsEnabled": True},
                )
            except Exception as cdp_error:
                print(f"[WARN] 백그라운드 Chrome 다운로드 경로 설정 실패: {cdp_error}")

            if candidates is None:
                candidates = []
                for page_number in range(1, max_pages + 1):
                    await page.goto(detail_url.format(page_number), wait_until="domcontentloaded")
                    try:
                        await page.wait_for_selector(
                            "article article ul > li", state="attached", timeout=15000
                        )
                    except Exception:
                        break
                    texts = await page.locator("article article ul > li").evaluate_all(
                        "els => els.map(e => e.innerText)"
                    )
                    if _match_list_rows(texts, page_number, pattern, row_name, candidates) < 100:
                        break
                chosen = _decide(candidates)
                if chosen is None:
                    return
            base_date, filename, page_number, target_path = chosen

            await page.goto(detail_url.format(page_number), wait_until="domcontentloaded")
            await page.wait_for_selector("article article ul > li", state="attached", timeout=15000)
            target_item = page.locator("article article ul > li").filter(has_text=filename)
            if row_name is not None and base_date:
                target_item = target_item.filter(has_text=base_date)
            target_item = target_item.first
            if not await target_item.count():
                raise RuntimeError(f"다운로드 직전에 목록에서 파일이 사라졌습니다: {filename}")
            download_button = target_item.get_by_role("button", name="다운로드", exact=True)
            onclick_text = await download_button.get_attribute("onclick") or ""
            size_match = re.search(r"download\([^,]+,[^,]+,\s*['\"]?(\d+)", onclick_text)
            file_size_kb = int(size_match.group(1)) if size_match else 0

            files_before = {}
            for existing_name in os.listdir(output_directory):
                existing_path = os.path.join(output_directory, existing_name)
                if os.path.isfile(existing_path):
                    stat = os.stat(existing_path)
                    files_before[existing_name] = (stat.st_mtime_ns, stat.st_size)

            page.on("download", on_download)
            if file_size_kb > _HTTP_DOWNLOAD_MAX_KB:
                raise RuntimeError(big_file_message(file_size_kb))
            _start_progress(progress, "크롬", filename, file_size_kb * 1024, output_directory, files_before)
            async with page.expect_download(timeout=300000) as download_info:
                await download_button.click()
            download = await download_info.value
            download_error = await download.failure()
            if download_error:
                raise RuntimeError(download_error)

            native_candidates = []
            for current_name in os.listdir(output_directory):
                current_path = os.path.join(output_directory, current_name)
                if not os.path.isfile(current_path):
                    continue
                stat = os.stat(current_path)
                if files_before.get(current_name) != (stat.st_mtime_ns, stat.st_size):
                    native_candidates.append((stat.st_mtime_ns, current_path))
            if native_candidates:
                _, native_path = max(native_candidates)
                if os.path.normcase(native_path) != os.path.normcase(target_path):
                    os.replace(native_path, target_path)
            else:
                await download.save_as(target_path)
            reject_installer_zip(target_path)

            print(f"[OK] VWorld 다운로드 완료: {target_path}")
            report(status="downloaded", path=target_path, filename=filename, base_date=base_date)
        except asyncio.CancelledError:
            await _cancel_browser_downloads(started_downloads)
            print(f"[취소] VWorld 자료 다운로드 취소({dataset_id})")
            report(status="cancelled")
        except Exception as error:
            print(f"[ERROR] VWorld 자료 다운로드 실패({dataset_id}): {error}")
            report(status="failed", error=str(error))
        finally:
            if page is not None:
                _stop_listening_downloads(page, on_download)

    try:
        loop = asyncio.get_event_loop()
        task = loop.create_task(_download_matching())
        _track_progress(task, progress)
        task.add_done_callback(lambda done_task: report(status="cancelled") if done_task.cancelled() else None)
        if not loop.is_running():
            _ensure_playwright_event_pump(dock_widget, loop)
    except Exception as error:
        print(f"[ERROR] 백그라운드 다운로드 루프 예외: {error}")
        report(status="failed", error=str(error))
        return False
    return task
