"""Unified Design System for ExiDash Store POS (Linear / Square / Stripe inspired).
Supports Crisp Light (default) and Sleek Dark Graphite themes with guaranteed button contrast.
"""

LIGHT_TOKENS = {
    "bg": "#F5F7FA",
    "surface": "#FFFFFF",
    "surface_alt": "#EEF2F6",
    "border": "#E2E8F0",
    "border_strong": "#CBD5E1",
    "text": "#172B4D",
    "text_sub": "#475569",
    "text_muted": "#64748B",
    "sidebar": "#172B4D",
    "sidebar_border": "#0F1E38",
    "sidebar_hover": "#213A63",
    "sidebar_active": "#1E3A5F",
    "sidebar_text": "#CBD5E1",
    "sidebar_text_active": "#FFFFFF",
    "primary": "#172B4D",
    "primary_hover": "#0F1E38",
    "primary_soft": "#EBF1F8",
    "primary_soft_border": "#C4D4E9",
    "accent": "#16A34A",
    "success": "#15803D",
    "success_hover": "#166534",
    "success_soft": "#ECFDF5",
    "warning": "#D97706",
    "warning_soft": "#FFFBEB",
    "danger": "#DC2626",
    "danger_hover": "#B91C1C",
    "danger_soft": "#FEF2F2",
    "input_bg": "#FFFFFF",
    "table_alt": "#F8FAFC",
    "table_sel": "#EBF1F8",
    "table_header": "#F1F5F9",
}

DARK_TOKENS = {
    "bg": "#0F172A",
    "surface": "#1E293B",
    "surface_alt": "#273549",
    "border": "#334155",
    "border_strong": "#475569",
    "text": "#F8FAFC",
    "text_sub": "#CBD5E1",
    "text_muted": "#94A3B8",
    "sidebar": "#0B1220",
    "sidebar_border": "#1E293B",
    "sidebar_hover": "#1E293B",
    "sidebar_active": "#273549",
    "sidebar_text": "#94A3B8",
    "sidebar_text_active": "#F8FAFC",
    "primary": "#16A34A",
    "primary_hover": "#15803D",
    "primary_soft": "#0D2E20",
    "primary_soft_border": "#166534",
    "accent": "#16A34A",
    "success": "#16A34A",
    "success_hover": "#15803D",
    "success_soft": "#0D2E20",
    "warning": "#D97706",
    "warning_soft": "#33220A",
    "danger": "#DC2626",
    "danger_hover": "#B91C1C",
    "danger_soft": "#33141A",
    "input_bg": "#162033",
    "table_alt": "#1A2438",
    "table_sel": "#23334C",
    "table_header": "#162033",
}


def get_tokens(theme_name: str = "dark") -> dict:
    return DARK_TOKENS


def _ensure_ui_svgs(theme_name: str) -> dict[str, str]:
    """Write crisp SVG icons (checkmark, chevrons) into OS-standard app data dir (Windows & Linux safe)."""
    from .config import get_app_data_dir
    out: dict[str, str] = {}
    base = get_app_data_dir()
    fg = "#CBD5E1" if str(theme_name).lower() == "dark" else "#475569"
    assets = {
        "check": (
            "check_white.svg",
            '<svg xmlns="http://www.w3.org/2000/svg" width="14" height="14" viewBox="0 0 14 14">'
            '<path d="M2.8 7.3L5.6 10.1L11.2 4.2" fill="none" stroke="#FFFFFF" '
            'stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round"/></svg>',
        ),
        "up": (
            f"chev_up_{'dark' if str(theme_name).lower() == 'dark' else 'light'}.svg",
            f'<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10" viewBox="0 0 10 10">'
            f'<path d="M2.2 6.5L5 3.6L7.8 6.5" fill="none" stroke="{fg}" '
            f'stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"/></svg>',
        ),
        "down": (
            f"chev_down_{'dark' if str(theme_name).lower() == 'dark' else 'light'}.svg",
            f'<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10" viewBox="0 0 10 10">'
            f'<path d="M2.2 3.6L5 6.5L7.8 3.6" fill="none" stroke="{fg}" '
            f'stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"/></svg>',
        ),
    }
    try:
        base.mkdir(parents=True, exist_ok=True)
        for key, (fname, svg) in assets.items():
            p = base / fname
            if not p.exists():
                p.write_text(svg, encoding="utf-8")
            out[key] = p.as_posix()
    except Exception:
        pass
    return out


def build_qss(theme_name: str = "dark", touch_mode: bool | None = None) -> str:
    theme_name = "dark"
    if touch_mode is None:
        try:
            from .config import load_config
            touch_mode = bool(load_config().get("touch_mode", False))
        except Exception:
            touch_mode = False
    t = DARK_TOKENS
    svgs = _ensure_ui_svgs("dark")
    check_img = f'image: url("{svgs["check"]}");' if svgs.get("check") else ""
    up_img = f'image: url("{svgs["up"]}");' if svgs.get("up") else ""
    down_img = f'image: url("{svgs["down"]}");' if svgs.get("down") else ""
    base_qss = f"""
QWidget {{
    font-family: "Segoe UI", "Inter", "SF Pro Text", "Ubuntu", "Noto Sans", sans-serif;
    font-size: 13px;
    color: {t["text"]};
}}

QLabel {{
    background-color: transparent;
}}

QMainWindow, QDialog, QMdiSubWindow, QScrollArea > QWidget > QWidget {{
    background-color: {t["bg"]};
}}

QScrollArea > QWidget > QWidget#CardsHost {{
    background-color: transparent;
}}

QScrollArea {{
    background-color: transparent;
    border: none;
}}

QCheckBox {{
    spacing: 7px;
    color: {t["text"]};
}}
QCheckBox::indicator {{
    width: 16px;
    height: 16px;
    border-radius: 4px;
    border: 1.5px solid {t["border_strong"]};
    background-color: {t["input_bg"]};
}}
QCheckBox::indicator:hover {{
    border-color: {t["success"]};
}}
QCheckBox::indicator:checked {{
    background-color: {t["success"]};
    border: 1.5px solid {t["success_hover"]};
    {check_img}
}}

QMenuBar {{
    background-color: {t["surface"]};
    border-bottom: 1px solid {t["border"]};
    padding: 3px 8px;
    font-size: 12px;
    color: {t["text_sub"]};
}}
QMenuBar::item {{
    padding: 4px 10px;
    border-radius: 6px;
}}
QMenuBar::item:selected {{
    background-color: {t["surface_alt"]};
    color: {t["text"]};
}}
QMenu {{
    background-color: {t["surface"]};
    border: 1px solid {t["border_strong"]};
    border-radius: 8px;
    padding: 4px;
}}
QMenu::item {{
    padding: 6px 20px 6px 12px;
    border-radius: 6px;
    font-size: 12px;
    color: {t["text"]};
}}
QMenu::item:selected {{
    background-color: {t["primary_soft"]};
    color: {t["primary"]};
}}

/* Surfaces — quiet elevation via surface steps & 1px hairlines (no box soup!) */
QFrame#SurfaceCard {{
    background-color: {t["surface"]};
    border: 1px solid {t["border"]};
    border-radius: 12px;
}}
QFrame#FlatPane {{
    background-color: {t["bg"]};
    border: none;
    border-radius: 0px;
}}
QFrame#FlatPaneAlt {{
    background-color: #131E31;
    border: none;
    border-radius: 0px;
}}
QFrame#HairlineV {{
    background-color: {t["border"]};
    border: none;
    min-width: 1px;
    max-width: 1px;
}}
QFrame#HairlineH {{
    background-color: {t["border"]};
    border: none;
    min-height: 1px;
    max-height: 1px;
}}
QSplitter::handle {{
    background-color: {t["border"]};
}}
QSplitter::handle:horizontal {{
    width: 1px;
}}
QSplitter::handle:vertical {{
    height: 1px;
}}
QSplitter::handle:hover {{
    background-color: {t["border_strong"]};
}}
QFrame#SubtleCard {{
    background-color: {t["surface_alt"]};
    border: 1px solid {t["border"]};
    border-radius: 10px;
}}
QFrame#Sidebar {{
    background-color: {t["sidebar"]};
    border-right: 1px solid {t["sidebar_border"]};
}}
QFrame#TopToolbar {{
    background-color: {t["surface"]};
    border-bottom: 1px solid {t["border"]};
}}

/* Sidebar Navigation Buttons */
QPushButton#NavBtn {{
    background-color: transparent;
    color: {t["sidebar_text"]};
    border: none;
    border-radius: 8px;
    padding: 8px 12px;
    font-size: 12.5px;
    font-weight: 500;
    text-align: left;
}}
QPushButton#NavBtn:hover {{
    background-color: {t["sidebar_hover"]};
    color: {t["sidebar_text_active"]};
}}
QPushButton#NavBtn[active="true"] {{
    background-color: {t["sidebar_active"]};
    color: {t["sidebar_text_active"]};
    font-weight: 600;
    border-left: 2px solid {t["accent"]};
}}

/* Launcher Module Tiles */
QFrame#ModuleTile {{
    background-color: {t["surface"]};
    border: 1px solid {t["border"]};
    border-radius: 12px;
}}
QFrame#ModuleTile:hover {{
    border: 1px solid {t["primary"]};
    background-color: {t["surface_alt"]};
}}
QFrame#ModuleTilePrimary {{
    background-color: {t["primary_soft"]};
    border: 1px solid {t["primary_soft_border"]};
    border-radius: 12px;
}}
QFrame#ModuleTilePrimary:hover {{
    border: 1px solid {t["primary"]};
}}

/* Inputs (guaranteed min-height prevents squishing into dots on short screens) */
QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox, QDateEdit {{
    background-color: {t["input_bg"]};
    border: 1px solid {t["border_strong"]};
    border-radius: 8px;
    padding: 5px 10px;
    min-height: 22px;
    color: {t["text"]};
    selection-background-color: {t["primary"]};
    selection-color: #FFFFFF;
}}
QTextEdit, QPlainTextEdit {{
    background-color: {t["input_bg"]};
    border: 1px solid {t["border_strong"]};
    border-radius: 8px;
    padding: 7px 10px;
    min-height: 54px;
    color: {t["text"]};
    selection-background-color: {t["primary"]};
    selection-color: #FFFFFF;
}}
QLineEdit:focus, QTextEdit:focus, QPlainTextEdit:focus, QComboBox:focus, QSpinBox:focus, QDoubleSpinBox:focus, QDateEdit:focus {{
    border: 1.5px solid {t["primary"]};
}}
QComboBox QAbstractItemView {{
    background-color: {t["surface"]};
    color: {t["text"]};
    border: 1px solid {t["border_strong"]};
    selection-background-color: {t["primary_soft"]};
    selection-color: {t["primary"]};
}}
QComboBox::drop-down {{
    border: none;
    width: 24px;
}}
QSpinBox::up-button, QDoubleSpinBox::up-button {{
    subcontrol-origin: border;
    subcontrol-position: top right;
    width: 22px;
    border-left: 1px solid {t["border"]};
    border-bottom: 1px solid {t["border"]};
    border-top-right-radius: 7px;
    background-color: {t["surface_alt"]};
    margin: 1px 1px 0 0;
}}
QSpinBox::down-button, QDoubleSpinBox::down-button {{
    subcontrol-origin: border;
    subcontrol-position: bottom right;
    width: 22px;
    border-left: 1px solid {t["border"]};
    border-bottom-right-radius: 7px;
    background-color: {t["surface_alt"]};
    margin: 0 1px 1px 0;
}}
QSpinBox::up-button:hover, QDoubleSpinBox::up-button:hover,
QSpinBox::down-button:hover, QDoubleSpinBox::down-button:hover {{
    background-color: {t["border"]};
}}
QSpinBox::up-arrow, QDoubleSpinBox::up-arrow {{
    width: 10px;
    height: 10px;
    {up_img}
}}
QSpinBox::down-arrow, QDoubleSpinBox::down-arrow {{
    width: 10px;
    height: 10px;
    {down_img}
}}

/* Buttons — crisp hierarchy: 1 bright primary, quiet matte secondaries */
QPushButton {{
    background-color: {t["surface_alt"]};
    border: 1px solid {t["border_strong"]};
    border-radius: 8px;
    padding: 7px 14px;
    font-weight: 500;
    font-size: 12.5px;
    color: {t["text"]};
}}
QPushButton:hover {{
    background-color: #252D3B;
    border-color: #3D4759;
}}
QPushButton:disabled {{
    background-color: {t["surface"]};
    color: {t["text_muted"]};
    border-color: {t["border"]};
}}
QPushButton#PrimaryBtn, QPushButton#PrimaryBtn:focus, QPushButton#PrimaryBtn:default {{
    background-color: {t["primary"]};
    border: 1px solid {t["primary"]};
    color: #FFFFFF;
    font-weight: 600;
}}
QPushButton#PrimaryBtn:hover {{
    background-color: {t["primary_hover"]};
    border-color: {t["primary_hover"]};
    color: #FFFFFF;
}}
QPushButton#PrimaryBtn:disabled {{
    background-color: {t["surface_alt"]};
    border-color: {t["border"]};
    color: {t["text_muted"]};
}}
QPushButton#DarkBtn, QPushButton#DarkBtn:focus {{
    background-color: #222936;
    border: 1px solid {t["border_strong"]};
    color: {t["text"]};
    font-weight: 500;
}}
QPushButton#DarkBtn:hover {{
    background-color: #2B3344;
    color: #FFFFFF;
}}
QPushButton#SuccessBtn, QPushButton#SuccessBtn:focus {{
    background-color: {t["success"]};
    border: 1px solid {t["success_hover"]};
    color: #FFFFFF;
}}
QPushButton#SuccessBtn:hover {{
    background-color: {t["success_hover"]};
    color: #FFFFFF;
}}
QPushButton#SuccessBtn:disabled {{
    background-color: {t["surface_alt"]};
    border-color: {t["border"]};
    color: {t["text_muted"]};
}}
QPushButton#DangerBtn, QPushButton#DangerBtn:focus {{
    background-color: {t["danger"]};
    border: 1px solid {t["danger_hover"]};
    color: #FFFFFF;
}}
QPushButton#DangerBtn:hover {{
    background-color: {t["danger_hover"]};
    color: #FFFFFF;
}}
QPushButton#DangerBtn:disabled {{
    background-color: {t["surface_alt"]};
    border-color: {t["border"]};
    color: {t["text_muted"]};
}}
QPushButton#GhostBtn {{
    background-color: transparent;
    border: 1px solid transparent;
    color: {t["text_sub"]};
    padding: 5px 8px;
}}
QPushButton#GhostBtn:hover {{
    background-color: {t["surface_alt"]};
    color: {t["text"]};
}}
QPushButton#LinkBtn {{
    background-color: transparent;
    border: none;
    color: {t["primary"]};
    padding: 2px 4px;
    font-weight: 600;
    font-size: 12px;
}}

/* Tables — calm borderless hairline rows (Linear / Stripe data style) */
QTableWidget, QTableView {{
    background-color: transparent;
    border: none;
    border-top: 1px solid {t["border"]};
    gridline-color: transparent;
    selection-background-color: {t["table_sel"]};
    selection-color: {t["text"]};
    alternate-background-color: transparent;
    font-size: 12.5px;
    color: {t["text"]};
}}
QTableWidget::item, QTableView::item {{
    padding: 8px 12px;
    border-bottom: 1px solid #273549;
}}
QTableWidget::item:selected, QTableView::item:selected {{
    background-color: {t["table_sel"]};
    color: #FFFFFF;
}}
QHeaderView {{
    background-color: #162236;
    border: none;
}}
QHeaderView::section {{
    background-color: #162236;
    color: #E2E8F0;
    font-size: 12px;
    font-weight: 600;
    border: none;
    border-bottom: 1.5px solid {t["border"]};
    padding: 9px 12px;
}}
QHeaderView::section:hover {{
    background-color: #1E2E47;
    color: #FFFFFF;
}}
QTableCornerButton::section {{
    background-color: #162236;
    border: none;
    border-bottom: 1.5px solid {t["border"]};
}}

/* Tabs — modern underline bar, zero boxed pane! */
QTabWidget::pane {{
    border: none;
    border-top: 1px solid {t["border"]};
    background-color: transparent;
    top: -1px;
}}
QTabBar::tab {{
    background-color: transparent;
    color: {t["text_muted"]};
    padding: 10px 14px;
    margin-right: 6px;
    border: none;
    border-bottom: 2px solid transparent;
    font-weight: 500;
    font-size: 12.5px;
}}
QTabBar::tab:hover {{
    color: {t["text"]};
}}
QTabBar::tab:selected {{
    color: {t["text"]};
    font-weight: 600;
    border-bottom: 2px solid {t["accent"]};
}}

/* Group Boxes — calm borderless section headers (kills triple-nested box soup!) */
QGroupBox {{
    background-color: transparent;
    border: none;
    border-top: 1px solid {t["border"]};
    border-radius: 0px;
    margin-top: 18px;
    padding: 14px 4px 12px 4px;
    font-weight: 600;
    color: {t["text"]};
}}
QGroupBox::title {{
    subcontrol-origin: margin;
    subcontrol-position: top left;
    left: 0px;
    padding: 0 8px 0 0;
    background-color: {t["bg"]};
    font-size: 12.5px;
    font-weight: 600;
    color: {t["text"]};
}}

QLabel#PageTitle {{
    font-size: 20px;
    font-weight: 600;
    color: {t["text"]};
}}
QLabel#KpiTitle {{
    font-size: 11.5px;
    font-weight: 500;
    color: {t["text_muted"]};
}}
QLabel#KpiValue {{
    font-size: 22px;
    font-weight: 600;
    color: {t["text"]};
}}
QLabel#MutedLabel {{
    font-size: 12px;
    color: {t["text_muted"]};
}}
QLabel#KpiTitle {{
    font-size: 11.5px;
    font-weight: 600;
    color: {t["text_muted"]};
}}
QLabel#KpiValue {{
    font-size: 22px;
    font-weight: 700;
    color: {t["text"]};
}}
QLabel#ShortcutChip {{
    background-color: {t["surface_alt"]};
    border: 1px solid {t["border_strong"]};
    border-radius: 5px;
    padding: 2px 6px;
    font-size: 10px;
    color: {t["text_muted"]};
    font-weight: 600;
}}
QLabel#PriceTag {{
    font-size: 14px;
    font-weight: 800;
    color: {"#4ADE80" if str(theme_name).lower() == "dark" else "#172B4D"};
}}

QScrollBar:vertical {{
    width: 8px;
    background: transparent;
    margin: 2px;
}}
QScrollBar::handle:vertical {{
    background: {t["border_strong"]};
    border-radius: 4px;
    min-height: 24px;
}}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
QScrollBar:horizontal {{ height: 8px; background: transparent; }}
QScrollBar::handle:horizontal {{ background: {t["border_strong"]}; border-radius: 4px; }}
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {{ width: 0; }}
"""
    if touch_mode:
        base_qss += f"""
/* ── Full Touchscreen Ergonomics (Larger Finger Targets & Easy Scrollbars) ── */
QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox {{
    min-height: 36px;
    padding: 6px 10px;
    font-size: 13.5px;
}}
QPushButton {{
    min-height: 36px;
    padding: 7px 14px;
    font-size: 13px;
}}
QTabBar::tab {{
    min-height: 36px;
    padding: 8px 16px;
    font-size: 13px;
}}
QCheckBox::indicator {{
    width: 20px;
    height: 20px;
}}
QMenu::item {{
    padding: 10px 24px;
    font-size: 13.5px;
}}
QScrollBar:vertical {{ width: 14px; }}
QScrollBar::handle:vertical {{ border-radius: 7px; min-height: 38px; }}
QScrollBar:horizontal {{ height: 14px; }}
QScrollBar::handle:horizontal {{ border-radius: 7px; min-width: 38px; }}
"""
    return base_qss


# Backwards-compatible default constant
APP_QSS = build_qss("dark", touch_mode=False)
