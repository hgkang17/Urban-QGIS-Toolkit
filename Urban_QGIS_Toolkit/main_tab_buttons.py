
MAIN_TAB_BUTTONS = (
    ("btn_tab_utility", "tab"),
    ("btn_tab_vworld", "tab_2"),
    ("btn_tab_jibun", "tab_spatial_tools"),
    ("btn_tab_elevation", "tab_elevation"),
    ("btn_tab_theme", "tab_continuous_theme"),
    ("btn_tab_mountain_farmland", "tab_mountain_farmland"),
    ("btn_tab_ecology", "tab_ecology"),
    ("btn_tab_settings", "tab_settings"),
)


def setup_main_tab_buttons(dock):
    tab_widget = dock.tabWidget
    button_for_page = {}
    for button_name, page_name in MAIN_TAB_BUTTONS:
        button = getattr(dock, button_name)
        page = getattr(dock, page_name)
        button_for_page[page] = button
        button.clicked.connect(lambda _checked=False, page=page: tab_widget.setCurrentWidget(page))

    def sync_button(_index=None):
        button = button_for_page.get(tab_widget.currentWidget())
        if button is not None:
            button.setChecked(True)

    tab_widget.currentChanged.connect(sync_button)
    sync_button()
    tab_widget.tabBar().hide()
    return button_for_page
