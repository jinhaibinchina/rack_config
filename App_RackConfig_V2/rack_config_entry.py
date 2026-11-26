

from __future__ import annotations

import argparse
import os
import sys
import traceback
from typing import Optional, Sequence, Tuple


from PySide6.QtWidgets import QApplication,QWidget, QListWidget, QMessageBox, QFrame, QDialog, QToolButton,QVBoxLayout,QHBoxLayout,QLabel,QListWidgetItem
from PySide6.QtGui import QIcon, QAction, QGuiApplication
from PySide6.QtCore import Qt, QObject, QEvent, Signal, QTimer, QRect



from common.com.snap7 import PLCManager
from App_RackConfig_V2.search_ip import scan_by_arp
from common.tool.load_ui import LoadMainWindow

from App_RackConfig_V2.tabbed_wigdet import TabbedPlcWidget
from res.app_rack_config_resource_manager import resource_manager as res_mng

from App_RackConfig_V2.login_window import LoginWindow
from App_RackConfig_V2.global_config import global_cfg

from App_RackConfig_V2.rcd_window import RcdWindow
from App_RackConfig_V2.rcd_fetch_dialog import RcdFetchDialog

from .add_ip import ip_setup_window


DEFAULT_PLC_IP = "192.168.1.100"
APP_TITLE = "料架PLC配置工具"
VERSION = "V6.3.1"
VERSION_INFO = f"版本:{VERSION}\n1,初版\n2,支持冷压1-50，模切1-50，预分切1-50,阴极冷压3+3 1-50\n3"


#  ____                _       ____                 __  _        
# |  _ \   __ _   ___ | | __  / ___|  ___   _ __   / _|(_)  __ _ 
# | |_) | / _` | / __|| |/ / | |     / _ \ | '_ \ | |_ | | / _` |
# |  _ < | (_| || (__ |   <  | |___ | (_) || | | ||  _|| || (_| |
# |_| \_\ \__,_| \___||_|\_\  \____| \___/ |_| |_||_|  |_| \__, |
#                                                          |___/ 



class Panel(QFrame):
    """基础导航面板，不包含新生成数据和脚本功能"""
    
    ask_open_tab = Signal(str,str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFrameShape(QFrame.Shape.Box)
        self.setContentsMargins(5, 5, 5, 5)

        self.ip_SerialNumber = {}
        main_layout =QVBoxLayout()
        
        main_layout.setContentsMargins(0, 0, 0, 0)
        main_layout.setSpacing(1)
        # 添加简单的标签说明
        h_layout =QHBoxLayout()
        label = QLabel("设备列表")
        # label.setAlignment(Qt.AlignCenter)
        self.add_ip_button =QToolButton()
        self.add_ip_button.setText("＋")
        self.add_ip_button.clicked.connect(self.open_add_ip_window)

        self.update_btn =QToolButton()
        self.update_btn.setArrowType(Qt.ArrowType.NoArrow)
        self.update_btn.clicked.connect(self.find_plc)

        self.update_btn.setIcon( QIcon(res_mng.get_icon_path("link.png")))
        h_layout.addWidget(label)
        h_layout.addWidget( self.add_ip_button)
        h_layout.addWidget(self.update_btn)
        h_layout.setStretch(0,5)
        h_layout.setStretch(1,1)
        h_layout.setStretch(2,1)
        self.listWidget = QListWidget()
        self.listWidget.itemDoubleClicked.connect(self.on_item_click)

        self.setMinimumHeight(200)

        main_layout.addLayout(h_layout)
        main_layout.addWidget( self.listWidget)

        
        self.ip_SerialNumber = {}

        self.setLayout(main_layout)

    def find_plc(self):
        arp_nodes = scan_by_arp()
        plc_ips = []
        serialNumbers = []
        self.ip_SerialNumber = {}
        plc_mgr = PLCManager(ip="0.0.0.0", rack=0, slot=1)
        for ip in arp_nodes:
            plc_mgr.change_ip(ip)
            if plc_mgr.connect():
                plc_ips.append(ip)
                serialNumbers.append(plc_mgr.client.get_cpu_info().SerialNumber)
                self.ip_SerialNumber =dict( zip(plc_ips,serialNumbers))
                # print(help(plc_mgr.client.get_cpu_info()))
                print( type(plc_mgr.client.get_cpu_info().SerialNumber))
                print(self.ip_SerialNumber )
                # print(plc_mgr.client.plc_cold_start())
                plc_mgr.disconnect()

        
        self.update_list_widget(plc_ips)

    def open_add_ip_window(self):

        top_window =ip_setup_window(add_ip_fun= self.listWidget.addItem)
        
        top_window.exec()

    def update_list_widget(self,ip_adresses:list):
        """更新列表控件显示脚本生成的新数据"""
        # 清空列表
        self.listWidget.clear()
        if ip_adresses:
            for ip in ip_adresses:
                self.listWidget.addItem(ip)
        
    def on_item_click(self,item:QListWidgetItem):
        if item.text():
            SerialNumber = self.ip_SerialNumber.get(item.text(),b'SerialNumber')
            self.ask_open_tab.emit(item.text(),SerialNumber.decode('utf-8'))

class RackConfigWindow(LoadMainWindow):
    
    def __init__(
        self,
        *,
        plc_ip: str = DEFAULT_PLC_IP,
        enable_plc: bool = True,
        parent=None
        ):
        self.plc_ip = plc_ip
        self.enable_plc = enable_plc
        self.log_context = ''
        ui_file_path = res_mng.get_ui_path('main.ui')
        qss_file     = res_mng.get_ui_path('rcd.qss')
        super().__init__(ui_file_path, qss_file)
        print(ui_file_path)
        # self.setWindowIcon(QIcon('ico/box_1.ico'))  # 设置图标
        self.setWindowTitle(f"{APP_TITLE} {VERSION}")
        self._fit_window_to_screen()
        # self.setFixedSize(900,800)

        global_cfg.set_version(VERSION)

        self._timer = QTimer(self)
        self._timer.timeout.connect(self.update_status_bar)
        self._timer.start(1000)

        left_area:QFrame = self.ui.leftFrame 
        lest_area_layout:QVBoxLayout = self.ui.leftLayout
        self.panel = Panel(left_area)
        lest_area_layout.insertWidget(0,self.panel)
        left_area.setMaximumWidth(200)

        tabbedPlc = TabbedPlcWidget()
        self.panel.ask_open_tab.connect(tabbedPlc.addTab)
        self._tabbedPlc = tabbedPlc

        self.setContentsMargins(0, 0, 0, 0)
        rightArea_layout :QVBoxLayout = self.ui.rightLayout
     
        rightArea_layout.addWidget(tabbedPlc)

        # global_cfg.status_bar = self.statusBar()
       
        #---------------------------------------------------------------------------------------------------------

        self._createMenu()

    def _fit_window_to_screen(self) -> None:
        """按当前屏幕的可用区域设置初始窗口尺寸并居中。

        原先写死 ``setGeometry(100, 100, 1800, 900)``：小屏（1366×768）
        会超出屏幕，大屏又偏小。这里保留设计时的 2:1 比例，在
        ``availableGeometry()``（已扣除任务栏）内取放得下的最大矩形，
        四周各留 20px。多屏且窗口建在副屏时，可把 ``primaryScreen()``
        换成 ``QGuiApplication.screenAt(QCursor.pos())``。
        """
        screen = QGuiApplication.primaryScreen()
        if screen is None:
            self.setGeometry(100, 100, 1800, 900)
            return
        avail = screen.availableGeometry()
        ratio = 1800 / 900
        max_w = min(1800, max(320, avail.width() - 40))
        max_h = min(900, max(240, avail.height() - 40))
        w = min(max_w, max_h * ratio)
        h = w / ratio
        self.setGeometry(QRect(
            avail.x() + (avail.width() - int(w)) // 2,
            avail.y() + (avail.height() - int(h)) // 2,
            int(w), int(h),
        ))

    def update_status_bar(self):

        status_bar = self.statusBar()
        if global_cfg.is_logged_in :
            status_bar.showMessage(f'用户:{global_cfg._user_name} 已登入')
        else:
            status_bar.showMessage(f'无用户登入')


    def _createMenu(self):
        """创建菜单"""
        menubar = self.menuBar()
        
        login_menu = menubar.addMenu("用户")
        login_action = QAction("登入", self)
        login_action.triggered.connect(self.slot_login)

        logout_action = QAction("登出", self)
        logout_action.triggered.connect(self.slot_logout)

        login_menu.addAction(login_action)
        login_menu.addAction(logout_action)

        RCD_menu = menubar.addMenu("PLC日志")
        rcd_action = QAction("打开日志文件", self)
        rcd_action.triggered.connect(self.solt_rcd)

        RCD_menu.addAction(rcd_action)

        fetch_action = QAction("从 PLC 拉取日志", self)
        fetch_action.setStatusTip("从 PLC 的 Web 服务器下载 RCD 日志到本地归档")
        fetch_action.triggered.connect(self.slot_fetch_rcd)
        RCD_menu.addAction(fetch_action)

        # 工具菜单：把独立 OPC UA 浏览器挂进来（非模态，可和本工具并用）
        tools_menu = menubar.addMenu("工具")
        opcua_action = QAction("OPC UA 节点浏览器", self)
        opcua_action.setStatusTip("浏览 PLC 地址空间、读取/订阅变量、导出节点映射")
        opcua_action.triggered.connect(self.slot_opcua_browser)
        tools_menu.addAction(opcua_action)

        # 帮助菜单
        help_menu = menubar.addMenu("帮助")
        about_action = QAction("关于", self)
        about_action.triggered.connect(RackConfigWindow.slot_version_btn)

        help_menu.addAction(about_action)
    
    
    
    def closeEvent(self, event):
        """
        程序退出事件
        :param event:
        :return:
        """

        # 退出前必须停掉状态栏定时器和所有标签页的后台线程：
        # 否则解释器退出时 QThread 仍在运行，会打印
        # "QThread: Destroyed while thread is still running" 并可能崩溃。
        timer = getattr(self, "_timer", None)
        if timer is not None:
            timer.stop()

        tabbed = getattr(self, "_tabbedPlc", None)
        if tabbed is not None:
            stop_all = getattr(tabbed, "_stop_all_tabs", None)
            if callable(stop_all):
                stop_all()

        # OPC UA 浏览器也带后台线程，主窗口退出前要让它自己 stop()，
        # 否则线程没收干净会拖住进程退出。
        opcua_win = getattr(self, "_opcua_window", None)
        if opcua_win is not None:
            try:
                opcua_win.close()
            except RuntimeError:
                pass

        # 日志拉取对话框：关闭时置取消标志，线程退出后不再往已销毁的界面发信号。
        fetch_dialog = getattr(self, "_rcd_fetch_dialog", None)
        if fetch_dialog is not None:
            try:
                fetch_dialog.close()
            except RuntimeError:
                pass

        event.accept()  # 接受事件

    def eventFilter(self, source, event):
        """
        事件过滤器
        :param source:
        :param event:
        :return:
        """
        if event.type() == QEvent.Wheel:
            # ctrl + 滑轮
            if event.modifiers() == Qt.ControlModifier:
                return True  # 返回True以告诉Qt已经处理该事件
        return super().eventFilter(source, event)

    
    

    @staticmethod
    def slot_version_btn():
        msg = QMessageBox()
        msg.setWindowTitle("版本说明")
        msg.setText(VERSION_INFO +'\n designer:jinhaibin')
        msg.exec()# 显示信息框

    # @staticmethod
    def slot_login(self):
        top_window =LoginWindow()
        top_window.login_change_signal.connect(self._tabbedPlc.handle_loggin_out)
        top_window.exec()

    def slot_logout(self):

        global_cfg.is_logged_in = False
        self._tabbedPlc.handle_loggin_out()

    def solt_rcd(self):

        top_window =RcdWindow()
     
        top_window.exec()

    def slot_fetch_rcd(self):
        """从 PLC Web 服务器拉取 RCD 日志（非模态，下载在线程池里跑）。"""
        win = getattr(self, "_rcd_fetch_dialog", None)
        if win is not None:
            try:
                win.show()
                win.raise_()
                win.activateWindow()
                return
            except RuntimeError:  # 底层 C++ 对象已销毁
                self._rcd_fetch_dialog = None

        self._rcd_fetch_dialog = RcdFetchDialog(self.plc_ip, parent=self)
        self._rcd_fetch_dialog.show()

    def slot_opcua_browser(self):
        """打开 OPC UA 节点浏览器；重复点击只把已有窗口提到前面。"""
        win = getattr(self, "_opcua_window", None)
        if win is not None:
            try:
                win.show()
                win.raise_()
                win.activateWindow()
                return
            except RuntimeError:  # 底层 C++ 对象已被销毁
                self._opcua_window = None

        try:
            # 延迟导入：启动主界面时不加载 asyncua，缺依赖也不影响本工具。
            from tools.opcua.opcua_browser_gui import NodeBrowser
        except ImportError as exc:
            QMessageBox.warning(
                self,
                "OPC UA 工具不可用",
                f"无法加载 OPC UA 浏览器：{exc}\n请确认已安装 asyncua。",
            )
            return

        self._opcua_window = NodeBrowser()
        self._opcua_window.show()


class App(QApplication):
    def notify(self, source: QObject, event: QEvent):
        """
        本次重写notify是为了截获应用的所有事件
        :param source: 事件接收对象
        :param event: 具体事件
        :return: True表示事件已经处理，False表示没有处理，需要继续往下传递
        """
        # if event.type() == QEvent.Wheel and event.modifiers() == Qt.ControlModifier:
        #     # print(f"App {source}")
        #     pass
            # return True
        # print(source, event)
        return super().notify(source, event)



def main(argv: Optional[Sequence[str]] = None) -> int:
    

    app = QApplication.instance()
    owns_app = app is None
    if app is None:
        app = QApplication(sys.argv[:1])
    app.setApplicationName("料架PLC配置工具")
    app.setOrganizationName("RackConfig")
    app.setApplicationDisplayName(APP_TITLE)
    app.setStyle('Fusion')
    # icon_path = res_manager.get_icon_path("app_icon.ico")
    # if os.path.isfile(icon_path):
    #     app.setWindowIcon(QIcon(icon_path))

    try:
        
        window = RackConfigWindow(
            
            plc_ip=DEFAULT_PLC_IP,
            enable_plc=True,
        )
    except Exception as exc:  # noqa: BLE001 - 启动失败要给出可读提示
        traceback.print_exc()
        print(f"[运行态] 启动失败: {type(exc).__name__}: {exc}", file=sys.stderr)
        if owns_app:
            QMessageBox.critical(
                None,
                "运行态启动失败",
                f"{type(exc).__name__}: {exc}\n\n请检查 --scene / --page 参数。",
            )
        return 2

    window.show()
   
    

    if owns_app:
        return app.exec()
    return 0








