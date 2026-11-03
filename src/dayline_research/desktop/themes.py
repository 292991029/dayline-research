"""Local light/dark palettes and system appearance detection. No network I/O."""
from __future__ import annotations

import sys
from string import Template
from pathlib import Path
from PySide6.QtCore import Qt
from PySide6.QtGui import QGuiApplication

LIGHT = {'background': '#f5f6f8',
 'surface': '#ffffff',
 'text': '#182230',
 'muted': '#667085',
 'border': '#e4e7ec',
 'grid': '#eef0f3',
 'accent': '#2563eb',
 'up': '#d92d45',
 'down': '#07836b',
 'ma20': '#b77910',
 'ma60': '#7360c4',
 'raised': '#f8fafc',
 'soft_border': '#eaecf0',
 'secondary': '#344054',
 'control_border': '#d0d5dd',
 'hover_border': '#98a2b3',
 'pressed': '#eef2f6',
 'disabled': '#f2f4f7',
 'selection': '#dbeafe',
 'accent_hover': '#1d4ed8',
 'selected': '#eff6ff',
 'secondary_text': '#475467',
 'scroll': '#cbd2db',
 'primary': '#2563eb',
 'primary_hover': '#1d4ed8',
 'on_primary': '#ffffff',
 'marker_text': '#ffffff',
 'support': '#597a96',
 'resistance': '#88769b',
 'stop': '#ad6b68',
 'target': '#588b80',
 'cost': '#475467',
 'crosshair': '#98a2b3'}

DARK = {'background': '#0b0d10',
 'surface': '#111418',
 'text': '#eef0f4',
 'muted': '#9ba5b3',
 'border': '#2a3038',
 'grid': '#232831',
 'accent': '#89b4ff',
 'up': '#ff6375',
 'down': '#30d5ab',
 'ma20': '#f3be5a',
 'ma60': '#b4a1ff',
 'raised': '#181c21',
 'soft_border': '#2a3038',
 'secondary': '#d0d6df',
 'control_border': '#343d48',
 'hover_border': '#647083',
 'pressed': '#252c36',
 'disabled': '#1c2129',
 'selection': '#263750',
 'accent_hover': '#aecbff',
 'selected': '#1c2b40',
 'secondary_text': '#bec6d2',
 'scroll': '#454e5c',
 'primary': '#2563eb',
 'primary_hover': '#1d4ed8',
 'on_primary': '#ffffff',
 'marker_text': '#0b0d10',
 'support': '#8eafce',
 'resistance': '#b9a3d0',
 'stop': '#dc9793',
 'target': '#8dc0af',
 'cost': '#c6ced9',
 'crosshair': '#8995a7'}

PALETTES = {'light': LIGHT, 'dark': DARK}

STYLE_TEMPLATE = Template('''
QMainWindow,QDialog {background:$background;color:$text;}
QWidget {color:$text;font-size:13px;}
QLabel#title {font-size:24px;font-weight:600;color:$text;}
QLabel#muted {color:$muted;font-size:12px;}
QLabel#section {color:$muted;font-size:12px;font-weight:600;padding:4px 0;}
QLabel#rating {font-size:19px;font-weight:600;color:$secondary;}
QFrame#metric {background:$raised;border:1px solid $soft_border;border-radius:8px;}
QLabel#metricValue {font-size:21px;font-weight:600;}
QLabel#card {background:$raised;border:1px solid $soft_border;border-radius:8px;padding:10px 12px;font-size:13px;}
QLabel#notice {background:$raised;border:1px solid $border;padding:9px 12px;color:$muted;border-radius:7px;font-size:12px;}
QWidget#sidebar {background:$surface;border:1px solid $border;border-radius:10px;}
QPushButton {background:$surface;color:$secondary;border:1px solid $control_border;border-radius:6px;padding:7px 12px;font-weight:500;}
QPushButton:hover {background:$raised;border-color:$hover_border;}
QPushButton:pressed {background:$pressed;}
QPushButton:disabled {background:$disabled;color:$hover_border;border-color:$border;}
QPushButton#primary {background:$primary;color:$on_primary;border-color:$primary;}
QPushButton#primary:hover {background:$primary_hover;border-color:$primary_hover;}
QPushButton#primary:disabled {background:$selection;border-color:$selection;color:$muted;}
QPushButton:focus,QLineEdit:focus,QComboBox:focus {border:1px solid $accent;}
QLineEdit,QComboBox,QDateEdit,QSpinBox,QDoubleSpinBox {background:$surface;border:1px solid $control_border;border-radius:6px;padding:7px;selection-background-color:$selection;selection-color:$text;}
QComboBox QAbstractItemView {background:$surface;color:$text;selection-background-color:$selected;selection-color:$accent_hover;}
QListWidget {background:$surface;border:0;outline:0;}
QListWidget::item {padding:16px 10px;margin:3px 0;border:1px solid transparent;border-radius:7px;color:$secondary_text;}
QListWidget::item:hover {background:$raised;}
QListWidget::item:selected {background:$selected;color:$accent_hover;border:1px solid $selection;}
QTabWidget::pane {border:1px solid $border;background:$surface;border-radius:8px;}
QTabBar::tab {background:transparent;padding:12px 18px;color:$muted;border-bottom:2px solid transparent;}
QTabBar::tab:hover {color:$secondary;}
QTabBar::tab:selected {color:$accent;border-bottom:2px solid $accent;}
QTextBrowser,QTableWidget {background:$surface;color:$secondary;border:0;padding:12px;gridline-color:$soft_border;selection-background-color:$selection;selection-color:$text;}
QHeaderView::section {background:$raised;border:0;border-bottom:1px solid $border;padding:10px;color:$muted;}
QScrollArea {border:0;background:$surface;}
QWidget#analysisSurface {background:$surface;}
QScrollBar:vertical {background:transparent;width:8px;margin:2px;}
QScrollBar::handle:vertical {background:$scroll;border-radius:4px;min-height:30px;}
QScrollBar::add-line:vertical,QScrollBar::sub-line:vertical {height:0;}
QScrollBar::add-page:vertical,QScrollBar::sub-page:vertical {background:transparent;}
QSplitter::handle {background:transparent;width:12px;}
QCheckBox {color:$muted;spacing:7px;}
QToolTip {background:$surface;color:$secondary;border:1px solid $control_border;padding:6px;}

QScrollBar:horizontal {background:transparent;height:8px;margin:2px;}
QScrollBar::handle:horizontal {background:$scroll;border-radius:4px;min-width:30px;}
QScrollBar::add-line:horizontal,QScrollBar::sub-line:horizontal {width:0;}
QScrollBar::add-page:horizontal,QScrollBar::sub-page:horizontal {background:transparent;}
QTableCornerButton::section {background:$raised;border:0;}
QCheckBox::indicator {width:14px;height:14px;border:1px solid $control_border;border-radius:3px;background:$raised;}
QCheckBox::indicator:checked {background:$primary;border-color:$primary;image:url("$check");}
QSpinBox,QDoubleSpinBox {padding-right:22px;}
QSpinBox::up-button,QDoubleSpinBox::up-button {subcontrol-origin:border;subcontrol-position:top right;width:18px;border-left:1px solid $control_border;background:$raised;border-top-right-radius:5px;}
QSpinBox::down-button,QDoubleSpinBox::down-button {subcontrol-origin:border;subcontrol-position:bottom right;width:18px;border-left:1px solid $control_border;background:$raised;border-bottom-right-radius:5px;}
QSpinBox::up-arrow,QDoubleSpinBox::up-arrow {image:url("$up_icon");width:12px;height:12px;}
QSpinBox::down-arrow,QDoubleSpinBox::down-arrow {image:url("$down_icon");width:12px;height:12px;}

''')

def stylesheet(colors):
    icons=Path(__file__).parent/'icons'
    assets={key:(icons/name).as_posix() for key,name in [('check','check.svg'),('up_icon','up.svg'),('down_icon','down.svg')]}
    return STYLE_TEMPLATE.substitute(colors,**assets)


def system_theme():
    scheme=QGuiApplication.styleHints().colorScheme()
    if scheme==Qt.ColorScheme.Dark:return 'dark'
    if scheme==Qt.ColorScheme.Light:return 'light'
    # Some Windows platform plugins report Unknown; read the app appearance
    # preference then. This is independent of the Windows taskbar color.
    if sys.platform=='win32':
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER,r'Software\Microsoft\Windows\CurrentVersion\Themes\Personalize') as key:
                value,_=winreg.QueryValueEx(key,'AppsUseLightTheme')
                return 'light' if value else 'dark'
        except OSError:pass
    return 'light'
