
import asyncio

from qgis.PyQt import QtWidgets

from . import ngii_api
from .vworld_login import _chrome_launch_options, _ensure_playwright_event_pump

STATUS_COLORS = {"busy": "green", "ok": "blue", "fail": "red"}


def set_ngii_status(dock_widget, text, kind="busy"):
    label = getattr(dock_widget, "label_ngii_status", None)
    if label is None:
        return
    try:
        label.setText(text)
        label.setStyleSheet(f"color: {STATUS_COLORS.get(kind, 'green')}; font-weight: bold;")
    except RuntimeError:
        pass


def credentials(dock_widget):
    user_id = dock_widget.input_ngii_id.text().strip() if hasattr(dock_widget, "input_ngii_id") else ""
    password = dock_widget.input_ngii_pw.text() if hasattr(dock_widget, "input_ngii_pw") else ""
    return user_id, password


async def _login_async(dock_widget, user_id, password):
    from playwright.async_api import async_playwright

    if not getattr(dock_widget, "_playwright_instance", None):
        dock_widget._playwright_instance = await async_playwright().start()
    browser = await dock_widget._playwright_instance.chromium.launch(**_chrome_launch_options(headless=True))
    messages = []

    async def on_dialog(dialog):
        messages.append(dialog.message)
        try:
            await dialog.accept()
        except Exception:
            pass

    try:
        context = await browser.new_context(viewport={"width": 1280, "height": 900})
        context.on("page", lambda page: page.on("dialog", on_dialog))
        page = await context.new_page()
        page.on("dialog", on_dialog)
        await page.goto(ngii_api.LOGIN_URL, wait_until="domcontentloaded", timeout=30000)
        id_button = page.locator('a[href="javascript:testFnLogin();"]')
        try:
            await id_button.wait_for(timeout=15000)
        except Exception:
            raise ngii_api.NgiiError(f"로그인 화면을 열지 못했습니다(현재 화면: {await page.title()}).")
        async with context.expect_page(timeout=15000) as popup_info:
            await id_button.click()
        popup = await popup_info.value
        await popup.wait_for_selector("#mem_id", timeout=15000)
        await popup.fill("#mem_id", user_id)
        await popup.fill("#mem_pw", password)
        await popup.press("#mem_pw", "Enter")

        for _attempt in range(40):
            await asyncio.sleep(0.5)
            try:
                response = await context.request.post(ngii_api.MAP_BASE + "/mn/loginCheck.do")
                if (await response.json()).get("isLogin"):
                    cookies = await context.cookies(ngii_api.MAP_BASE)
                    return "; ".join(f"{cookie['name']}={cookie['value']}" for cookie in cookies)
            except Exception:
                pass
            if messages:
                break
        reason = messages[-1].strip() if messages else "아이디·비밀번호를 확인해 주세요."
        raise ngii_api.NgiiError(f"국토정보플랫폼 로그인 실패: {reason}")
    finally:
        try:
            await browser.close()
        except Exception:
            pass


def ngii_login(dock_widget, callback=None, quiet=False):
    user_id, password = credentials(dock_widget)

    def finish(ok, reason=""):
        if callback is not None:
            callback(ok, reason)

    if not user_id or not password:
        reason = "설정 탭에 국토정보플랫폼 아이디·비밀번호를 입력해 주세요."
        set_ngii_status(dock_widget, "아이디·비밀번호 없음", "fail")
        if not quiet:
            QtWidgets.QMessageBox.warning(dock_widget, "국토정보플랫폼 로그인", reason)
        finish(False, reason)
        return
    try:
        import playwright
    except ImportError:
        reason = "Playwright 가 설치되어 있지 않습니다(브이월드 로그인과 같은 설치가 필요)."
        set_ngii_status(dock_widget, "Playwright 미설치", "fail")
        finish(False, reason)
        return
    if getattr(dock_widget, "_ngii_login_running", False):
        return
    dock_widget._ngii_login_running = True
    set_ngii_status(dock_widget, "로그인 중...", "busy")

    async def run():
        try:
            cookie = await _login_async(dock_widget, user_id, password)
        except Exception as error:
            dock_widget.ngii_cookie = ""
            dock_widget._ngii_login_running = False
            reason = str(error) if isinstance(error, ngii_api.NgiiError) else f"국토정보플랫폼 로그인 실패: {error}"
            print(f"[ERROR] {reason}")
            set_ngii_status(dock_widget, "로그인 실패", "fail")
            finish(False, reason)
            return
        dock_widget.ngii_cookie = cookie
        dock_widget._ngii_login_running = False
        print("[OK] 국토정보플랫폼 로그인 완료")
        set_ngii_status(dock_widget, "로그인 완료", "ok")
        finish(True, "")

    loop = asyncio.get_event_loop()
    loop.create_task(run())
    if not loop.is_running():
        _ensure_playwright_event_pump(dock_widget, loop)
