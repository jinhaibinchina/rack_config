"""机器人程序编辑器 CodeEditor（从 ``robot_teach_pendant.py`` 抽出的独立模块）。

这里只包含编辑器自身：语法高亮 / 行号 / 代码补全 / 在线监视占位。
不引入示教器的 3D、WebEngine、编译器与 Modbus 依赖，供 App_Demo2
的“程序监控”widget 图元直接复用。原示教器从本模块导入 ``CodeEditor``，
两边共用同一份实现。
"""

from __future__ import annotations

import re
from typing import Dict, List, Optional, Tuple

from PySide6.QtCore import QEvent, QRect, QSize, Qt, QStringListModel, Signal
from PySide6.QtGui import (
    QColor, QFont, QFontMetrics, QKeyEvent, QPainter, QSyntaxHighlighter,
    QTextCharFormat, QTextCursor, QTextFormat,
)
from PySide6.QtWidgets import (
    QCompleter, QInputDialog, QLabel, QLineEdit, QMessageBox, QPlainTextEdit,
    QTextEdit, QToolTip, QWidget,
)


class RobotHighlighter(QSyntaxHighlighter):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._rules = []
        keyword_fmt = QTextCharFormat()
        keyword_fmt.setForeground(QColor("#0033B3"))
        keyword_fmt.setFontWeight(QFont.Weight.Bold)
        for kw in ["VAR","CONST","TRUE","FALSE","INT","REAL","BOOL","MAP",
                   "SUB","END_SUB","ENDSUB","CALL","RET",
                   "MOVJ","MOVL","MOVC","MOVJ_DO","MOVL_DO","MOVC_DO","SET_ACCE",
                   "DELAY","SET_DO","RESET_DO","WAIT_DI","WAIT_MOTION_DONE","GET_DI",
                   "IF","ELSE","ELSIF","ENDIF","WHILE","ENDWHILE","FOR","ENDFOR","END_FOR","JUMP","STOP","THEN","DO","TO","STEP","END_IF","END_WHILE","AND","OR","NOT","BREAK","CONTINUE",
                   "PR","CURPOS","SERVO ON","SERVO OFF","STOPON","GET_DO","ISIGNAL_DI","DISTANCE_TO","IS_MOVING","SET_OVERALL","GET_OVERALL"]:
            self._rules.append((re.compile(r"\b" + kw + r"\b", re.IGNORECASE), keyword_fmt))
        trans_fmt = QTextCharFormat()
        trans_fmt.setForeground(QColor("#067D17"))
        self._rules.append((re.compile(r"\b(C0|C25|C50|C60|C70|C80|C85|C90|C95|C100|FINE)\b", re.IGNORECASE), trans_fmt))
        vel_fmt = QTextCharFormat()
        vel_fmt.setForeground(QColor("#1750EB"))
        self._rules.append((re.compile(r"\bV(10|20|30|40|50|60|70|80|90|100)\b", re.IGNORECASE), vel_fmt))
        point_fmt = QTextCharFormat()
        point_fmt.setForeground(QColor("#7A3E9D"))
        self._rules.append((re.compile(r"\bP\[(\d+|[^\W\d]\w*)\]", re.IGNORECASE), point_fmt))
        

        di_fmt = QTextCharFormat()
        di_fmt.setForeground(QColor("#7A3E9D"))
        self._rules.append((re.compile(r"\bDI\[(\d+|[^\W\d]\w*)\]", re.IGNORECASE), di_fmt))

        do_fmt = QTextCharFormat()
        do_fmt.setForeground(QColor("#7A3E9D"))
        self._rules.append((re.compile(r"\bDO\[(\d+|[^\W\d]\w*)\]", re.IGNORECASE), do_fmt)) 

        var_fmt = QTextCharFormat()
        var_fmt.setForeground(QColor("#9C3BB3"))
        self._rules.append((re.compile(r"\bV\[(\d+|[^\W\d]\w*)\]", re.IGNORECASE), var_fmt))
        pr_fmt = QTextCharFormat()        
        pr_fmt.setForeground(QColor("#B26A00"))
        self._rules.append((re.compile(r"\bPR\[(\d+|[^\W\d]\w*)\]", re.IGNORECASE), pr_fmt))
        # 方括号内为标识符(CONST 常量名)时，标识符本身保持默认变量颜色，只高亮 "DI[" 和 "]"
        ident_default_fmt = QTextCharFormat()
        ident_default_fmt.setForeground(QColor("#2B2B2B"))
        self._rules.append((re.compile(r"(?<=\[)[^\W\d]\w*(?=\])"), ident_default_fmt))
        num_fmt = QTextCharFormat()
        num_fmt.setForeground(QColor("#1750EB"))
        self._rules.append((re.compile(r"\b\d+(\.\d+)?\b"), num_fmt))
        comment_fmt = QTextCharFormat()
        comment_fmt.setForeground(QColor("#949494"))
        self._rules.append((re.compile(r"//.*"), comment_fmt))
        self._rules.append((re.compile(r"#.*"), comment_fmt))

    def highlightBlock(self, text: str):
        for pattern, fmt in self._rules:
            for m in pattern.finditer(text):
                self.setFormat(m.start(), m.end() - m.start(), fmt)


class LineNumberArea(QWidget):
    def __init__(self, editor):
        super().__init__(editor)
        self.editor = editor
    def sizeHint(self):
        return QSize(self.editor.line_number_area_width(), 0)
    def paintEvent(self, event):
        self.editor.line_number_area_paint_event(event)


class CodeEditor(QPlainTextEdit):
    errorLineChanged = Signal(int)

    # ══════════════════════════════════════════════════════════
    # CodeSys 风格代码提示数据
    # ══════════════════════════════════════════════════════════
    # 补全项: (插入键, 弹窗显示文本)
    # 弹窗显示"关键字 + 中文说明/签名"；选中后按插入键查 SNIPPETS 插入代码片段
    COMPLETION_ITEMS = [
        ("MOVJ",       "MOVJ  关节运动  (P[n],Vxx,Cxx/FINE[,acc,dec])"),
        ("MOVL",       "MOVL  直线运动  (P[n],Vxx,Cxx/FINE[,acc,dec])"),
        ("MOVC",       "MOVC  圆弧运动  (P[end],P[mid],Vxx,Cxx/FINE)"),
        ("MOVJ_DO",    "MOVJ_DO  关节运动+DO输出"),
        ("MOVL_DO",    "MOVL_DO  直线运动+DO输出"),
        ("MOVC_DO",    "MOVC_DO  圆弧运动+DO输出"),
        ("DELAY",      "DELAY  延时(ms)"),
        ("SET_DO",     "SET_DO  置位数字输出"),
        ("RESET_DO",   "RESET_DO  复位数字输出"),
        ("WAIT_DI",    "WAIT_DI  等待数字输入 (idx[,timeout])"),
        ("WAIT_MOTION_DONE", "WAIT_MOTION_DONE  等待运动完成"),
        ("GET_DI",     "GET_DI  读取数字输入"),
        ("GET_DO",     "GET_DO  读取数字输出"),
        ("ISIGNAL_DI", "ISIGNAL_DI  设置DI中断信号 (DI[idx],0/1)"),
        ("STOPON",     "STOPON  DI[n]为1时中断当前运动"),
        ("SET_ACCE",   "SET_ACCE  设置全局加/减速度 (acc,dec)"),
        ("SET_OVERALL","SET_OVERALL  全局速度倍率 0~100"),
        ("GET_OVERALL","GET_OVERALL  读取全局倍率到变量"),
        ("VAR",        "VAR  声明变量  name [:INT/REAL/BOOL] = 初值"),
        ("CONST",      "CONST  声明常量（编译期替换，不占寄存器）"),
        ("MAP",        "MAP  寄存器别名  name TO V[40~49]"),
        ("TRUE",       "TRUE  布尔常量 1"),
        ("FALSE",      "FALSE  布尔常量 0"),
        ("IF",         "IF  条件分支 ┐"),
        ("ELSIF",      "ELSIF  否则如果 │"),
        ("ELSE",       "ELSE  否则      │ 多行模板"),
        ("END_IF",     "END_IF  条件结束 ┘"),
        ("WHILE",      "WHILE  条件循环（多行模板）"),
        ("END_WHILE",  "END_WHILE  循环结束"),
        ("FOR",        "FOR  计数循环（多行模板）"),
        ("END_FOR",    "END_FOR  循环结束"),
        ("BREAK",      "BREAK  跳出最内层循环"),
        ("CONTINUE",   "CONTINUE  跳过本次迭代"),
        ("JUMP",       "JUMP  无条件跳转到绝对地址"),
        ("STOP",       "STOP  停止程序"),
        ("SUB",        "SUB  定义子程序（主程序之后，多行模板）"),
        ("END_SUB",    "END_SUB  子程序结束"),
        ("CALL",       "CALL  调用子程序  name"),
        ("RET",        "RET  子程序返回（可省略，END_SUB 自动补）"),
        ("SERVO_ON",   "SERVO ON  上伺服"),
        ("SERVO_OFF",  "SERVO OFF  断伺服"),
        ("CURPOS",     "CURPOS()  当前TCP位置（用于 PR[n]=CURPOS()）"),
        ("DISTANCE_TO","DISTANCE_TO(P[n])  TCP到点位距离"),
        ("IS_MOVING",  "IS_MOVING()  读取运动状态"),
        ("P[",         "P[n]  点位 [0..31]"),
        ("V[",         "V[n]  变量 [0..63]"),
        ("PR[",        "PR[n]  位置寄存器 [0..15]"),
        ("DI[",        "DI[n]  数字输入"),
        ("DO[",        "DO[n]  数字输出"),
        ("AND", "AND  逻辑与"), ("OR", "OR  逻辑或"), ("NOT", "NOT  逻辑非"),
        ("THEN", "THEN"), ("TO", "TO"), ("STEP", "STEP"), ("DO", "DO"),
        ("FINE", "FINE  精确到位"), ("C0", "C0"), ("C25", "C25"), ("C50", "C50"),
        ("C60", "C60"), ("C70", "C70"), ("C80", "C80"), ("C85", "C85"),
        ("C90", "C90"), ("C95", "C95"), ("C100", "C100"),
        ("V10", "V10"), ("V20", "V20"), ("V30", "V30"), ("V40", "V40"),
        ("V50", "V50"), ("V60", "V60"), ("V70", "V70"), ("V80", "V80"),
        ("V90", "V90"), ("V100", "V100"),
        ("X", "X 分量"), ("Y", "Y 分量"), ("Z", "Z 分量"),
        ("J1", "J1 分量"), ("J2", "J2 分量"), ("J3", "J3 分量"),
    ]
    COMPLETION_DISPLAY = [disp for _, disp in COMPLETION_ITEMS]

    # 赋值/比较右侧（= := == 之后）的取值函数推荐
    VALUE_ITEMS = [
        ("GET_DI",      "GET_DI(idx)  读取数字输入"),
        ("GET_DO",      "GET_DO(idx)  读取数字输出"),
        ("DISTANCE_TO", "DISTANCE_TO(P[n])  到点位距离"),
        ("IS_MOVING",   "IS_MOVING()  运动状态"),
        ("GET_OVERALL", "GET_OVERALL()  全局倍率"),
        ("V[",          "V[n]  变量"),
    ]
    VALUE_DISPLAY = [disp for _, disp in VALUE_ITEMS]

    # 代码片段: '|' = 光标落点, '{I}' = 当前行缩进
    SNIPPETS = {
        "VAR": "VAR | = 0;", "CONST": "CONST | = ;",
        "MAP": "MAP | TO V[40];",
        "MOVJ": "MOVJ(|);", "MOVL": "MOVL(|);", "MOVC": "MOVC(|);",
        "MOVJ_DO": "MOVJ_DO(|);", "MOVL_DO": "MOVL_DO(|);", "MOVC_DO": "MOVC_DO(|);",
        "DELAY": "DELAY(|);", "SET_DO": "SET_DO(|);", "RESET_DO": "RESET_DO(|);",
        "WAIT_DI": "WAIT_DI(|);", 
        "WAIT_MOTION_DONE": "WAIT_MOTION_DONE;",
        "SET_ACCE": "SET_ACCE(|);",
        "SET_OVERALL": "SET_OVERALL(|);", "ISIGNAL_DI": "ISIGNAL_DI(|);",
        "STOPON": "STOPON DI[|];",
        "GET_DI": "GET_DI(|)", "GET_DO": "GET_DO(|)", "DISTANCE_TO": "DISTANCE_TO(|)",
        "IS_MOVING": "IS_MOVING()", "GET_OVERALL": "GET_OVERALL()", "CURPOS": "CURPOS()",
        "IF":    "IF | THEN\n{I}    \n{I}END_IF;",
        "ELSIF": "ELSIF | THEN",
        "ELSE":  "ELSE",
        "WHILE": "WHILE | DO\n{I}    \n{I}END_WHILE;",
        "FOR":   "FOR V[0] = 0 TO | DO\n{I}    \n{I}END_FOR;",
        "SERVO_ON": "SERVO ON", "SERVO_OFF": "SERVO OFF",
        "SUB": "SUB |():\n{I}    \n{I}END_SUB", "END_SUB": "END_SUB",
        "CALL": "CALL |;", "RET": "RET;",
        "P[": "P[|]", "V[": "V[|]", "DI[": "DI[|]", "DO[": "DO[|]", "PR[": "PR[|]",
    }

    # 参数签名（calltip）: 指令名 -> (参数列表, 说明)
    SIGNATURES = {
        "MOVJ":   (["P[n] 目标点位", "V10~V100 速度", "Cxx/FINE 过渡带",
                    "acc 加速度(可选)", "dec 减速度(可选)"], "关节空间运动"),
        "MOVL":   (["P[n] 目标点位", "V10~V100 速度", "Cxx/FINE 过渡带",
                    "acc 加速度(可选)", "dec 减速度(可选)"], "直线运动"),
        "MOVC":   (["P[end] 终点", "P[mid] 过渡点", "V10~V100 速度",
                    "Cxx/FINE 过渡带"], "圆弧运动"),
        "MOVJ_DO": (["P[n] 目标点位", "Vxx 速度", "Cxx/FINE 过渡",
                     "do_distance(mm)|V[n]", "DO[idx]", "do_val 0/1"], "关节运动+DO输出"),
        "MOVL_DO": (["P[n] 目标点位", "Vxx 速度", "Cxx/FINE 过渡",
                     "do_distance(mm)|V[n]", "DO[idx]", "do_val 0/1"], "直线运动+DO输出"),
        "MOVC_DO": (["P[end] 终点", "P[mid] 过渡点", "Vxx 速度", "Cxx/FINE 过渡",
                     "do_distance(mm)|V[n]", "DO[idx]", "do_val 0/1"], "圆弧运动+DO输出"),
        "DELAY":  (["ms 毫秒"], "延时"),
        "SET_DO": (["idx 输出索引"], "置位数字输出"),
        "RESET_DO": (["idx 输出索引"], "复位数字输出"),
        "WAIT_DI": (["idx 输入索引", "timeout 超时ms(可选)"], "等待数字输入"),
        "GET_DI": (["idx 输入索引"], "读取数字输入（语句形式默认写入V[0]）"),
        "GET_DO": (["idx 输出索引"], "读取数字输出（语句形式默认写入V[0]）"),
        "ISIGNAL_DI": (["DI[idx] 输入", "val 0/1"], "设置DI中断信号"),
        "SET_ACCE": (["acc 加速度", "dec 减速度"], "设置全局加/减速度"),
        "SET_OVERALL": (["value 0~100 | V[n]"], "设置全局速度倍率"),
        "DISTANCE_TO": (["P[n] 点位"], "计算TCP到点位的欧氏距离"),
    }

    # 悬停文档（Quick Info）：由补全说明派生 + 逻辑/结构关键字补充
    HOVER_DOCS = {key: disp.split("  ", 1)[-1] if "  " in disp else disp
                  for key, disp in COMPLETION_ITEMS}
    HOVER_DOCS.update({
        "VAR": "声明变量：VAR name [:INT/REAL/BOOL] = 初值;\n"
               "只能放在程序开头；编译器从 V[0] 起自动分配寄存器；名字大小写不敏感",
        "CONST": "声明常量：CONST name = 常量表达式;\n"
                 "编译期直接替换为数值，不占 V 寄存器；可引用先声明的 CONST",
        "TRUE": "布尔常量 1（可用于 VAR b:BOOL=TRUE / IF 条件 / 赋值）",
        "FALSE": "布尔常量 0",
        "INT": "整数类型注解：VAR count : INT = 0;（初值必须为整数）",
        "REAL": "浮点类型注解：VAR ratio : REAL = 0.5;（V 寄存器即 LREAL）",
        "BOOL": "布尔类型注解：VAR done : BOOL = FALSE;（初值只能 0/1 或 TRUE/FALSE）",
        "AND": "逻辑与：IF V[0]==1 AND V[1]==2 THEN",
        "OR": "逻辑或：IF V[0]==1 OR V[1]==2 THEN",
        "NOT": "逻辑非：IF NOT V[0]==1 THEN",
        "THEN": "IF 条件 THEN ... END_IF;",
        "TO": "FOR V[n] = start TO end [STEP step] DO",
        "STEP": "FOR 循环步长（可为负）",
        "END_IF": "IF 分支结束", "END_WHILE": "WHILE 循环结束", "END_FOR": "FOR 循环结束",
        "SUB": "定义子程序：SUB name(形参, ...)： ... END_SUB\n"
               "必须放在主程序之后；名字允许中文；形参最多 5 个，值传递",
        "END_SUB": "子程序结束（自动补 RET，可不写 RETURN）",
        "CALL": "调用子程序：CALL name(实参, ...);\n"
                "实参可为任意表达式；形参按调用深度落在 V[50]~V[54] / V[55]~V[59]",
        "RET": "从子程序返回（只能用在 SUB 体内；END_SUB 会自动补，可省略）",
        "MAP": "寄存器别名：MAP name TO V[40~49];\n"
               "之后可用名字代替该 V 寄存器读写；VAR 自动分配会跳过专用区",
    })

    # PR[n]. / P[n]. 后的分量补全
    COMPLETION_COMPONENTS = ["X", "Y", "Z", "J1", "J2", "J3"]

    # VAR/CONST 声明 ':' 后的类型关键字补全
    COMPLETION_TYPES = ["INT", "REAL", "BOOL"]

    # 单词输入结束（敲了分隔符）时自动转大写的关键字集合；变量名不在其中，保持用户输入
    AUTO_UPPER_WORDS = frozenset([
        "MOVJ", "MOVL", "MOVC", "MOVJ_DO", "MOVL_DO", "MOVC_DO",
        "DELAY", "SET_DO", "RESET_DO", "WAIT_DI", "WAIT_MOTION_DONE", "GET_DI", "GET_DO",
        "ISIGNAL_DI", "STOPON", "SET_ACCE", "SET_OVERALL", "GET_OVERALL",
        "DISTANCE_TO", "IS_MOVING", "CURPOS", "SERVO", "ON", "OFF",
        "IF", "ELSIF", "ELSE", "END_IF", "ENDIF", "WHILE", "END_WHILE", "ENDWHILE",
        "FOR", "END_FOR", "ENDFOR", "TO", "STEP", "DO", "THEN",
        "BREAK", "CONTINUE", "JUMP", "STOP", "AND", "OR", "NOT",
        "VAR", "CONST", "TRUE", "FALSE", "INT", "REAL", "BOOL", "MAP",
        "SUB", "END_SUB", "ENDSUB", "CALL", "RET",
        "PR", "P", "V", "DI", "X", "Y", "Z", "J1", "J2", "J3",
        "FINE", "C0", "C25", "C50", "C60", "C70", "C80", "C85",
        "C90", "C95", "C100",
    ])

    # 扫描文档中的 VAR/CONST 声明（用于把已声明变量加入补全/悬停）
    # 标识符规则与编译器一致：字母/下划线/中文开头，可含字母数字下划线（Unicode）
    IDENT_PATTERN = r'[^\W\d]\w*'        # \w 在 Python3 默认匹配 Unicode（含中文）
    DECL_RE = re.compile(
        r'^\s*(VAR|CONST)\s+([^\W\d]\w*)'
        r'(?:\s*:\s*(INT|REAL|BOOL))?', re.IGNORECASE | re.MULTILINE)
    # 扫描文档中的 SUB 子程序定义（用于 CALL 补全/悬停/重命名）
    SUB_RE = re.compile(r'^\s*SUB\s+([^\W\d]\w*)', re.IGNORECASE | re.MULTILINE)
    # 扫描 MAP 别名声明：MAP name TO V[40];
    MAP_RE = re.compile(r'^\s*MAP\s+([^\W\d]\w*)\s+TO\s+V\[(\d+)\]',
                        re.IGNORECASE | re.MULTILINE)

    def __init__(self, parent=None):
        super().__init__(parent)
        # 在线监视占位状态（CodeSys 方式）：干净源码备份 + 占位表，
        # 更新时整文原子替换、退出时整体还原，不做增量坐标编辑（杜绝文本错乱）
        self._source_backup: Optional[str] = None                   # 干净源码备份
        self._padded_spans: Optional[List[Tuple[int, int]]] = None  # [(占位起点, 空格数)]（干净坐标）
        self._padding_sig: Optional[List[Tuple[int, int]]] = None
        self._in_padding_update = False
        self.line_number_area = LineNumberArea(self)
        self.blockCountChanged.connect(self.update_line_number_area_width)
        self.updateRequest.connect(self.update_line_number_area)
        self.cursorPositionChanged.connect(self.highlight_current_line)
        self.setFont(QFont("Consolas", 11))
        self.update_line_number_area_width(0)   # 需在 setFont 之后，宽度按实际字体计算
        self.highlighter = RobotHighlighter(self.document())
        self.setStyleSheet("QPlainTextEdit { background-color: #FFFFFF; color: #2B2B2B; }")
        self._error_line = -1
        self._exec_line = -1
        self._init_completer()
        self._init_calltip()
        self.setMouseTracking(False)   # 悬停文档走 ToolTip 事件，无需追踪移动
        # 光标移动 / 文本变化时刷新参数提示（CodeSys 签名帮助）
        self.cursorPositionChanged.connect(self._update_calltip)
        self.textChanged.connect(self._update_calltip)
        # 已声明变量缓存：供补全列表与悬停文档使用
        self._declared_vars = []          # [(name, kind, type_or_None)]
        self._declared_subs = []          # [子程序名]（保持定义时的大小写）
        self.textChanged.connect(self._refresh_declared_vars)
        self._refresh_declared_vars()
        # 在线监视：变量当前值（由主窗口轮询 PLC 后注入）
        self._var_values: Optional[Dict[int, float]] = None
        self._var_symbol_map: Dict[str, dict] = {}   # 名字(大写) -> {name,index,is_const,const_val}
        self._io_values: Optional[Dict[str, Dict[int, int]]] = None  # {"di":{idx:val},"do":{idx:val}}
        # 占位跟随文本/数值/字号变化自动重算
        self.textChanged.connect(self._update_monitor_padding)

    # ════════════════ 补全（IntelliSense 列表 + 代码片段） ════════════════
    def _init_completer(self):
        self.completer = QCompleter(self)
        self.completer.setWidget(self)
        self.completer.setCompletionMode(QCompleter.CompletionMode.PopupCompletion)
        self.completer.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        self.completer.setModel(QStringListModel(self.COMPLETION_DISPLAY, self.completer))
        self.completer.activated.connect(self._insert_completion)

    def _insert_completion(self, completion: str):
        """选中补全项：关键字直接插入；在 SNIPPETS 中的插入代码片段并定位光标"""
        tc = self.textCursor()
        prefix_len = len(self.completer.completionPrefix())
        if prefix_len > 0:
            tc.movePosition(QTextCursor.MoveOperation.Left,
                            QTextCursor.MoveMode.KeepAnchor, prefix_len)
            tc.removeSelectedText()
        # 显示文本 → 插入键（显示文本的第一个空白前 token 不一定是键，做反查）
        key = self._display_to_key(completion)
        snippet = self.SNIPPETS.get(key)
        if snippet is None:
            tc.insertText(key)
            self.setTextCursor(tc)
            return
        block_text = tc.block().text()
        indent = block_text[:len(block_text) - len(block_text.lstrip())]
        body = snippet.replace("{I}", indent)
        cursor_off = body.find("|")
        body = body.replace("|", "")
        start_pos = tc.position()
        tc.insertText(body)
        if cursor_off >= 0:
            tc.setPosition(start_pos + cursor_off)
            self.setTextCursor(tc)
        # 插入函数/指令片段后光标落在括号内 → 立即弹出参数提示
        self._update_calltip()

    def _display_to_key(self, display: str) -> str:
        for key, disp in self.COMPLETION_ITEMS + self.VALUE_ITEMS:
            if disp == display:
                return key
        if display in self.COMPLETION_COMPONENTS:
            return display
        return display.split(" ", 1)[0]

    def _identifier_at(self, pos=None) -> str:
        """取 pos 处的完整标识符（字母/数字/下划线/中文）。
        不能用 Qt 的 WordUnderCursor：它按 Unicode 断词规则把每个汉字拆成单独的词。"""
        doc = self.document().toPlainText()
        if pos is None:
            pos = self.textCursor().position()
        pos = min(pos, len(doc))
        s = pos
        while s > 0 and (doc[s - 1].isalnum() or doc[s - 1] == '_'):
            s -= 1
        e = pos
        while e < len(doc) and (doc[e].isalnum() or doc[e] == '_'):
            e += 1
        return doc[s:e]

    def _text_under_cursor(self) -> str:
        return self._identifier_at()

    def _cursor_prefix(self) -> str:
        """光标前的连续前缀（扫描 [ ] . 字母数字下划线）"""
        tc = self.textCursor()
        pos = tc.position()
        doc = self.document().toPlainText()
        start = pos
        while start > 0:
            c = doc[start - 1]
            if c.isalnum() or c in '[]_.':
                start -= 1
            else:
                break
        return doc[start:pos]

    def _line_upto_cursor(self) -> str:
        cursor = self.textCursor()
        return cursor.block().text()[:cursor.positionInBlock()]

    def _in_comment(self) -> bool:
        """光标处于行注释中时不提供补全（CodeSys 行为）"""
        line = self._line_upto_cursor()
        return "//" in line or "#" in line

    def _show_completer(self):
        self._trigger_auto_complete(force=True)

    def _popup_completer(self, words, prefix):
        self.completer.setModel(QStringListModel(words, self.completer))
        self.completer.setCompletionPrefix(prefix)
        if self.completer.completionCount() > 0:
            cr = self.cursorRect()
            cr.setWidth(self.completer.popup().sizeHintForColumn(0) + 20)
            self.completer.complete(cr)
        else:
            self.completer.popup().hide()

    def _refresh_declared_vars(self):
        """扫描文档中的 VAR/CONST 声明，缓存 (名字, 类别, 类型)，供补全与悬停使用"""
        decls = []
        text = self.document().toPlainText()
        for m in self.DECL_RE.finditer(text):
            decls.append((m.group(2), m.group(1).upper(),
                          m.group(3).upper() if m.group(3) else None))
        # MAP 别名：kind='MAP'，"类型"栏放目标寄存器，补全/悬停/重命名同样生效
        for m in self.MAP_RE.finditer(text):
            decls.append((m.group(1), 'MAP', f"V[{m.group(2)}]"))
        self._declared_vars = decls
        self._declared_subs = [m.group(1)
                               for m in self.SUB_RE.finditer(text)]

    def _declared_sub_displays(self) -> list:
        """已定义子程序的补全显示文本（保持定义时的大小写）"""
        return [f"{name}  SUB  已定义子程序" for name in self._declared_subs]

    def _declared_var_displays(self) -> list:
        """已声明变量的补全显示文本（保持声明时的大小写）"""
        out = []
        for name, kind, typ in self._declared_vars:
            if kind == 'MAP':
                out.append(f"{name}  MAP -> {typ}  寄存器别名")
            else:
                t = f" : {typ}" if typ else ""
                out.append(f"{name}  {kind}{t}  已声明变量")
        return out

    def _trigger_auto_complete(self, force=False):
        if self._in_comment():
            self.completer.popup().hide()
            return
        prefix = self._cursor_prefix()

        # 场景A: PR[n]. / P[n]. 后的分量补全
        m = re.match(r'(PR|P)\[\d+\]\.([A-Z0-9]*)$', prefix, re.IGNORECASE)
        if m:
            self._popup_completer(self.COMPLETION_COMPONENTS, m.group(2).upper())
            return

        # 场景A2: VAR/CONST 声明的 ':' 之后 → 类型关键字补全（变量名支持中文）
        m = re.match(r'^\s*(VAR|CONST)\s+[^\W\d]\w*\s*:\s*([A-Za-z]*)$',
                     self._line_upto_cursor(), re.IGNORECASE)
        if m:
            self._popup_completer(self.COMPLETION_TYPES, m.group(2).upper())
            return

        # 场景A3: CALL 之后 → 已定义子程序名补全（名字允许中文）
        m = re.match(r'^\s*CALL\s+(\w*)$', self._line_upto_cursor(), re.IGNORECASE)
        if m:
            self._popup_completer(self._declared_sub_displays(), m.group(1))
            return

        # 场景B: 赋值/比较右侧 → 推荐取值函数 + 已声明变量（CodeSys 的上下文感知）
        line_upto = self._line_upto_cursor()
        m_eq = re.search(r'(:=|==|=)\s*([A-Za-z0-9_]*)$', line_upto)
        if m_eq and not m_eq.group(2) and (force or line_upto.rstrip().endswith(('=', ':', '=='))):
            self._popup_completer(self._declared_var_displays() + self.VALUE_DISPLAY,
                                  m_eq.group(2))
            return

        # 场景C: 普通关键字补全（已声明变量排在关键字之前）
        word = self._text_under_cursor().upper()
        if not force and len(word) < 1:
            self.completer.popup().hide()
            return
        self._popup_completer(self._declared_var_displays() + self.COMPLETION_DISPLAY,
                              word)

    # ════════════════ 参数签名提示（Signature Help / Calltip） ════════════════
    def _init_calltip(self):
        self._calltip = QLabel(self.viewport())
        self._calltip.setStyleSheet(
            "QLabel { background-color: #F5F5F5; color: #2B2B2B;"
            " border: 1px solid #C0C0C0; border-radius: 4px; padding: 4px 8px; }")
        self._calltip.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self._calltip.hide()

    def _hide_calltip(self):
        if self._calltip.isVisible():
            self._calltip.hide()

    def _update_calltip(self):
        """光标位于 指令(...) 内时，显示签名并高亮当前参数"""
        if self._in_comment():
            self._hide_calltip()
            return
        doc = self.document().toPlainText()
        pos = self.textCursor().position()
        # 向左扫描未闭合的 '('（指令不跨行，遇换行即停）
        i = pos - 1
        depth = 0
        while i >= 0:
            c = doc[i]
            if c == '\n':
                self._hide_calltip()
                return
            if c == ')':
                depth += 1
            elif c == '(':
                if depth == 0:
                    break
                depth -= 1
            i -= 1
        if i < 0:
            self._hide_calltip()
            return
        open_idx = i
        # 提取 '(' 前的指令名
        j = open_idx - 1
        while j >= 0 and doc[j] in ' \t':
            j -= 1
        k = j
        while k >= 0 and (doc[k].isalnum() or doc[k] == '_'):
            k -= 1
        name = doc[k + 1:j + 1].upper()
        sig = self.SIGNATURES.get(name)
        if sig is None:
            # 动态签名：CALL 子程序名(...) → 显示该 SUB 的形参列表
            m = re.search(r'^\s*SUB\s+' + re.escape(name) + r'\s*\(([^)]*)\)',
                          doc, re.IGNORECASE | re.MULTILINE)
            if not m:
                self._hide_calltip()
                return
            params = [p.strip() for p in m.group(1).split(',') if p.strip()]
            sig = (params, "子程序形参（值传递，按调用深度分配 V[50]~V[59]）")
        # 统计光标前的顶层逗号数 → 当前参数序号
        arg_idx = 0
        d = 0
        for c in doc[open_idx + 1:pos]:
            if c == '(':
                d += 1
            elif c == ')':
                d -= 1
            elif c == ',' and d == 0:
                arg_idx += 1
        self._show_calltip(name, arg_idx, sig)

    def _show_calltip(self, name: str, arg_idx: int, sig=None):
        params, doc_text = sig if sig is not None else self.SIGNATURES[name]
        cur = min(arg_idx, len(params) - 1)
        parts = []
        for idx, p in enumerate(params):
            if idx == cur:
                parts.append(f'<b><span style="color:#1A6FD4">{p}</span></b>')
            else:
                parts.append(p)
        html = (f'<span style="color:#2B2B2B">{name}( ' +
                ", ".join(parts) +
                f' );</span><br><span style="color:#6E7781">{doc_text}</span>')
        self._calltip.setText(html)
        self._calltip.adjustSize()
        cr = self.cursorRect()
        # 默认显示在当前行上方（避免与补全弹窗重叠），上方放不下则放到下方
        y = cr.y() - self._calltip.height() - 6
        if y < 0:
            y = cr.y() + cr.height() + 4
        self._calltip.move(max(cr.x(), 0), y)
        self._calltip.show()

    # ════════════════ 悬停文档（Quick Info） ════════════════
    def event(self, e):
        if e.type() == QEvent.Type.ToolTip:
            tc = self.cursorForPosition(e.pos())
            # 用自实现标识符提取（兼容中文变量名；Qt WordUnderCursor 会拆散汉字）
            raw_word = self._identifier_at(tc.position())
            word = raw_word.upper()
            # 已声明变量优先：悬停显示声明类别/类型
            doc_text = None
            for name, kind, typ in self._declared_vars:
                if name.upper() == word:
                    if kind == 'MAP':
                        doc_text = f"MAP {name} -> {typ}（寄存器别名）"
                    else:
                        t = f" : {typ}" if typ else ""
                        doc_text = f"{kind} {name}{t}（已声明变量，编译器自动分配 V 寄存器）"
                    break
            if doc_text is None:
                for name in self._declared_subs:
                    if name.upper() == word:
                        doc_text = f"SUB {name}（已定义子程序，用 CALL {name}; 调用）"
                        break
            if doc_text is None:
                doc_text = self.HOVER_DOCS.get(word)
            if doc_text:
                sym = self._var_symbol_map.get(word)
                if sym is not None and self._var_values is not None \
                        and not sym["is_const"]:
                    val = self._var_values.get(sym["index"])
                    if val is not None:
                        doc_text += f"\n当前值: {val:g}"
                QToolTip.showText(e.globalPos(), doc_text, self)
            else:
                QToolTip.hideText()
            return True
        return super().event(e)

    def focusOutEvent(self, e):
        self._hide_calltip()
        super().focusOutEvent(e)

    # ════════════════ 行号 / 高亮（原有功能） ════════════════
    def set_error_line(self, line_no: int):
        self._error_line = line_no
        self.highlight_current_line()
        if line_no > 0:
            block = self.document().findBlockByNumber(line_no - 1)
            if block.isValid():
                self.setTextCursor(QTextCursor(block))

    def set_exec_line(self, line_no: int, scroll: bool = True):
        self._exec_line = line_no
        self.highlight_current_line()
        if scroll and line_no > 0:
            block = self.document().findBlockByNumber(line_no - 1)
            if block.isValid():
                self.setTextCursor(QTextCursor(block))

    # ════════════════ 在线监视：变量当前值内联显示 ════════════════
    def set_var_symbols(self, symbols):
        """主窗口注入编译后的符号表（含编译器分配的 V 寄存器索引）"""
        self._var_symbol_map = {}
        for s in symbols:
            self._var_symbol_map[s["name"].upper()] = s
        self._update_monitor_padding()
        self.viewport().update()

    def set_var_values(self, values):
        """注入 V[n] 当前值（dict: 索引->值）；传 None 清除内联显示"""
        
        self._var_values = values
        self._update_monitor_padding()
        self.viewport().update()

    def set_io_values(self, di=None, do=None):
        """注入 DI/DO 当前值；不带参数调用则清除"""
        if di is None and do is None:
            self._io_values = None
        else:
            self._io_values = {"di": di, "do": do}
        self._update_monitor_padding()
        self.viewport().update()

    # ════════════════ 在线监视：CodeSys 风格数值框（占位空格把右侧代码右移） ════════════════
    def _monitor_active(self) -> bool:
        return (bool(self._var_values) and bool(self._var_symbol_map)) \
            or bool(self._io_values)

    def _tag_font(self) -> QFont:
        """数值框字体跟随文档字体（滚轮缩放时随之缩放），比正文字号略小"""
        tag_font = QFont(self.document().defaultFont())
        if tag_font.pointSizeF() > 0:
            tag_font.setPointSizeF(max(8.0, tag_font.pointSizeF() - 1.5))
        return tag_font

    def _line_tags(self, text: str):
        """收集一行内所有数值框 (标识符结束位置, 显示文本, 边框色)，按出现顺序"""
        tags = []
        if self._var_values and self._var_symbol_map:
            for m in re.finditer(self.IDENT_PATTERN, text):
                sym = self._var_symbol_map.get(m.group(0).upper())
                if sym is None or sym["is_const"]:
                    continue
                val = self._var_values.get(sym["index"])
                if val is None:
                    continue
                if sym.get("type_name") == "BOOL":
                    val_text = "TRUE" if val != 0 else "FALSE"
                else:
                    val_text = f"{val:g}"
                tags.append((m.end(), val_text, "#B08030"))
        if self._io_values:
            for m in re.finditer(r"\b(DI|DO)\[([^\]]+)\]", text, re.IGNORECASE):
                kind = m.group(1).upper()
                inner = m.group(2).strip()
                if inner.isdigit():
                    idx = int(inner)
                else:
                    sym = self._var_symbol_map.get(inner.upper())
                    if sym is None or not sym["is_const"]:
                        continue
                    idx = int(sym["const_val"])
                vals = self._io_values.get(kind.lower())
                if not vals or idx not in vals:
                    continue
                val_text = "TRUE" if vals[idx] else "FALSE"
                border = "#5E8C3A" if kind == "DI" else "#3E7E8E"
                tags.append((m.end(), val_text, border))
        tags.sort(key=lambda t: t[0])
        return tags

    # ── 占位空格（CodeSys 方式）：把数值框宽度以空格形式插到变量名后面， ──
    # ── 把该行右侧代码临时右移，退出在线时整体还原。                    ──
    # ── 实现上采用「干净源码备份 + 整文原子替换」：                    ──
    # ──   * 绝不做单点增量编辑，坐标不可能漂移（上一版逐点插入曾把文本搅乱）； ──
    # ──   * toPlainText() 对外永远返回备份原文，保存/编译/下载不会被污染。   ──
    def _build_padded(self, clean: str):
        """由干净源码生成 (加占位后的全文, 占位表[(占位起点, 空格数)])，坐标均为干净文本坐标"""
        fm_text = QFontMetrics(self.document().defaultFont())
        space_w = max(1, fm_text.horizontalAdvance(" "))
        fm_tag = QFontMetrics(self._tag_font())
        pad_x, gap = 5, 4
        out_lines = []
        spans = []
        abs_off = 0
        for line in clean.split("\n"):
            tags = self._line_tags(line)
            if tags:
                pieces, last = [], 0
                for end_pos, val_text, _b in tags:
                    w = fm_tag.horizontalAdvance(val_text) + pad_x * 2 + gap
                    n = max(1, -(-w // space_w))        # 向上取整，至少 1 格
                    pieces.append(line[last:end_pos])
                    pieces.append(" " * n)
                    spans.append((abs_off + end_pos, n))
                    last = end_pos
                pieces.append(line[last:])
                out_lines.append("".join(pieces))
            else:
                out_lines.append(line)
            abs_off += len(line) + 1
        return "\n".join(out_lines), spans

    @staticmethod
    def _map_pos_with_spans(pos: int, spans, reverse: bool = False) -> int:
        """光标坐标映射：正向 干净→加占位；反向 加占位→干净。spans 按起点升序"""
        if not reverse:
            return pos + sum(n for p, n in spans if p < pos)
        for p, n in spans:
            if p < pos:
                pos -= n
            else:
                break
        return pos

    def _replace_document_text(self, text: str, new_spans):
        """整文原子替换（占位更新/还原共用），保留光标与滚动位置"""
        old_spans = self._padded_spans or []
        clean_pos = self._map_pos_with_spans(self.textCursor().position(),
                                             old_spans, reverse=True)
        h = self.horizontalScrollBar().value()
        v = self.verticalScrollBar().value()
        self._in_padding_update = True
        try:
            cur = self.textCursor()
            cur.beginEditBlock()
            cur.select(QTextCursor.SelectionType.Document)
            cur.insertText(text)
            cur.endEditBlock()
        finally:
            self._in_padding_update = False
        self._padded_spans = new_spans
        # 光标 / 滚动条复位（光标按新旧占位表换算回同一源码位置）
        new_pos = self._map_pos_with_spans(clean_pos, new_spans or [])
        cur = self.textCursor()
        cur.setPosition(min(new_pos, self.document().characterCount() - 1))
        self.setTextCursor(cur)
        self.horizontalScrollBar().setValue(h)
        self.verticalScrollBar().setValue(v)
        # 占位/撤占位不进撤销栈：防止退出在线后 Ctrl+Z 把空格弄回来
        self.document().clearUndoRedoStacks()

    def _apply_monitor_padding(self):
        if self._source_backup is None:
            # 首次进入在线：此刻文档尚无占位，备份干净源码
            self._source_backup = super().toPlainText()
        padded, spans = self._build_padded(self._source_backup)
        if spans == self._padding_sig:
            return                      # 占位布局未变（值显示宽度没变），不折腾文档
        self._padding_sig = spans
        self._replace_document_text(padded, spans)

    def _restore_source(self):
        if self._source_backup is None:
            return
        backup = self._source_backup
        self._padding_sig = None
        self._replace_document_text(backup, None)   # 整文还原，坐标自然归零
        self._source_backup = None

    def _update_monitor_padding(self):
        """在线监视布局入口：进入/数值刷新/字号缩放时更新占位，退出时还原"""
        if self._in_padding_update:
            return
        if self._monitor_active():
            self._apply_monitor_padding()
        else:
            self._restore_source()

    def toPlainText(self) -> str:
        """对外返回干净源码：在线监视期间文档内是带占位的副本，
        保存/编译/下载一律取备份原文，不会被占位空格污染"""
        if self._source_backup is not None:
            return self._source_backup
        return super().toPlainText()

    def setPlainText(self, text: str):
        # 外部整文替换（打开文件/新建）时丢弃备份与占位状态
        self._source_backup = None
        self._padded_spans = None
        self._padding_sig = None
        super().setPlainText(text)

    def paintEvent(self, event):
        super().paintEvent(event)
        if self._monitor_active():
            painter = QPainter(self.viewport())
            self._paint_inline_values(painter)

    def _paint_inline_values(self, painter: QPainter):
        """CodeSys 风格在线监视：变量名 / DI[n] / DO[n] 右侧小色块显示当前值，
        色块所占宽度已由占位空格腾出，不会遮挡后面的代码"""
        tag_font = self._tag_font()
        fm = QFontMetrics(tag_font)
        painter.setFont(tag_font)
        block = self.firstVisibleBlock()
        while block.isValid():
            br = self.blockBoundingGeometry(block).translated(self.contentOffset())
            if br.top() > self.viewport().height():
                break
            if block.isVisible() and br.bottom() >= 0:
                for end_pos, val_text, border in self._line_tags(block.text()):
                    cursor = QTextCursor(block)
                    cursor.setPosition(block.position() + end_pos)
                    rect = self.cursorRect(cursor)
                    pad_x, pad_y = 5, 1
                    w = fm.horizontalAdvance(val_text) + pad_x * 2
                    h = fm.height() + pad_y * 2
                    x = rect.right() + 2
                    y = rect.top() + (rect.height() - h) // 2
                    painter.setPen(QColor(border))
                    painter.setBrush(QColor(239, 199, 155, 190))
                    painter.drawRoundedRect(x, y, w, h, 3, 3)
                    painter.setPen(QColor("#4A3728"))
                    painter.drawText(x, y, w, h,
                                     int(Qt.AlignmentFlag.AlignCenter), val_text)
            block = block.next()

    def set_editor_font(self, font: QFont) -> None:
        """统一正文 / 文档 / 行号栏字体，避免三处口径漂移。

        ``LineNumberArea`` 是独立 QWidget，父控件 ``setFont`` 不会传给
        已经存在的子控件；行号栏的绘制与宽度计算又各用各的 fontMetrics，
        必须一起改，否则会出现“正文大、行号小、行号栏留白”的情况。
        """
        self.setFont(font)
        self.document().setDefaultFont(font)
        self.line_number_area.setFont(font)
        self.update_line_number_area_width(0)
        self._update_monitor_padding()   # 空格宽度变了 → 在线占位重算
        self.viewport().update()
        self.line_number_area.update()

    def line_number_area_width(self):
        digits = max(2, len(str(self.blockCount())))   # 至少 2 位，避免过窄
        return 10 + self.fontMetrics().horizontalAdvance("9") * digits

    def update_line_number_area_width(self, _):
        self.setViewportMargins(self.line_number_area_width(), 0, 0, 0)

    def update_line_number_area(self, rect, dy):
        if dy:
            self.line_number_area.scroll(0, dy)
        else:
            self.line_number_area.update(0, rect.y(), self.line_number_area.width(), rect.height())
        if rect.contains(self.viewport().rect()):
            self.update_line_number_area_width(0)

    def wheelEvent(self, event):
        """Ctrl + 鼠标滚轮缩放字号（CodeSys 风格），并同步行号栏宽度与数值框占位"""
        if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            delta = event.angleDelta().y()
            if delta:
                f = QFont(self.document().defaultFont())
                size = f.pointSizeF() if f.pointSizeF() > 0 else 11.0
                f.setPointSizeF(max(6.0, min(48.0, size + (1.0 if delta > 0 else -1.0))))
                self.set_editor_font(f)
                self.highlight_current_line()
            event.accept()
            return
        super().wheelEvent(event)
        # QGraphicsProxyWidget 会把未被接受的滚轮事件继续传给场景 / 视图，
        # 导致在编辑器里滚一下就缩放整张画布。编辑器内的滚轮只滚自己。
        event.accept()

    def reset_zoom(self):
        self.set_editor_font(QFont("Consolas", 11))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        cr = self.contentsRect()
        self.line_number_area.setGeometry(
            QRect(cr.left(), cr.top(), self.line_number_area_width(), cr.height()))

    def line_number_area_paint_event(self, event):
        painter = QPainter(self.line_number_area)
        painter.fillRect(event.rect(), QColor("#EFEFEF"))
        block = self.firstVisibleBlock()
        block_number = block.blockNumber()
        top = self.blockBoundingGeometry(block).translated(self.contentOffset()).top()
        bottom = top + self.blockBoundingRect(block).height()
        while block.isValid() and top <= event.rect().bottom():
            if block.isVisible() and bottom >= event.rect().top():
                number = str(block_number + 1)
                if block_number + 1 == self._error_line:
                    painter.setPen(QColor("#E03131"))
                elif block_number + 1 == getattr(self, '_exec_line', -1):
                    painter.setPen(QColor("#0CA678"))
                else:
                    painter.setPen(QColor("#8A8A8A"))
                painter.drawText(0, int(top), self.line_number_area.width() - 5,
                                 self.fontMetrics().height(),
                                 Qt.AlignmentFlag.AlignRight, number)
            block = block.next()
            top = bottom
            bottom = top + self.blockBoundingRect(block).height()
            block_number += 1

    def highlight_current_line(self):
        extra_selections = []
        extra_selections.extend(self._occurrence_selections())
        if not self.isReadOnly():
            selection = QTextEdit.ExtraSelection()
            selection.format.setBackground(QColor("#F0F0F0"))
            selection.format.setProperty(QTextFormat.Property.FullWidthSelection, True)
            selection.cursor = self.textCursor()
            selection.cursor.clearSelection()
            extra_selections.append(selection)
        if self._exec_line > 0:
            block = self.document().findBlockByNumber(self._exec_line - 1)
            if block.isValid():
                sel = QTextEdit.ExtraSelection()
                sel.format.setBackground(QColor("#D6F0D6"))
                sel.format.setProperty(QTextFormat.Property.FullWidthSelection, True)
                sel.cursor = QTextCursor(block)
                sel.cursor.clearSelection()
                extra_selections.append(sel)
        if self._error_line > 0:
            block = self.document().findBlockByNumber(self._error_line - 1)
            if block.isValid():
                sel = QTextEdit.ExtraSelection()
                sel.format.setBackground(QColor("#F6DADA"))
                sel.format.setProperty(QTextFormat.Property.FullWidthSelection, True)
                sel.cursor = QTextCursor(block)
                sel.cursor.clearSelection()
                extra_selections.append(sel)
        self.setExtraSelections(extra_selections)

    def _occurrence_selections(self) -> list:
        """光标落在标识符（变量名等）上时，全文同名单词灰色底高亮（大小写不敏感）"""
        sels = []
        if self.isReadOnly():
            return sels
        word = self._text_under_cursor()
        if not word or len(word) < 2 or not re.fullmatch(self.IDENT_PATTERN, word):
            return sels
        fmt = QTextCharFormat()
        fmt.setBackground(QColor("#D9E7F5"))   # 浅蓝底（VS Code 浅色引用高亮风格）
        pattern = re.compile(
            r'(?<!\w)' + re.escape(word) + r'(?!\w)',
            re.IGNORECASE)
        for m in pattern.finditer(self.document().toPlainText()):
            sel = QTextEdit.ExtraSelection()
            sel.format = fmt
            c = QTextCursor(self.document())
            c.setPosition(m.start())
            c.setPosition(m.end(), QTextCursor.MoveMode.KeepAnchor)
            sel.cursor = c
            sels.append(sel)
        return sels

    def _auto_upper_keyword(self):
        """单词结束（刚输入分隔符）时，若该单词是关键字则自动转大写；
        变量名不在关键字集合中，保持用户输入的大小写。注释内不处理。"""
        if self._in_comment():
            return
        pos = self.textCursor().position()
        doc = self.document().toPlainText()
        # 光标前一个是分隔符，再往前提取刚结束的单词
        i = pos - 2
        if i < 0:
            return
        end = i + 1
        while i >= 0 and (doc[i].isalnum() or doc[i] == '_'):
            i -= 1
        word = doc[i + 1:end]
        if not word or not word[0].isalpha():
            return
        upper = word.upper()
        if upper != word and upper in self.AUTO_UPPER_WORDS:
            c = QTextCursor(self.document())
            c.setPosition(i + 1)
            c.setPosition(end, QTextCursor.MoveMode.KeepAnchor)
            c.insertText(upper)          # 长度不变，光标位置不受影响
            tc = self.textCursor()
            tc.setPosition(pos)
            self.setTextCursor(tc)

    # ════════════════ 跳转定义（Ctrl + 鼠标左键，VS Code 行为） ════════════════
    def mousePressEvent(self, e):
        if (e.button() == Qt.MouseButton.LeftButton
                and e.modifiers() & Qt.KeyboardModifier.ControlModifier):
            word = self._identifier_at(self.cursorForPosition(e.pos()).position())
            if word and self.goto_definition(word):
                return   # 已跳转，不再走普通点击定位
        super().mousePressEvent(e)

    def goto_definition(self, word: str) -> bool:
        """Ctrl+点击名字：跳转到 SUB 子程序定义，或 VAR/CONST/MAP 声明处"""
        text = self.document().toPlainText()
        for pat in (
            re.compile(r'^\s*SUB\s+(' + re.escape(word) + r')(?!\w)',
                       re.IGNORECASE | re.MULTILINE),
            re.compile(r'^\s*(?:VAR|CONST|MAP)\s+(' + re.escape(word) + r')(?!\w)',
                       re.IGNORECASE | re.MULTILINE),
        ):
            m = pat.search(text)
            if m:
                tc = self.textCursor()
                tc.setPosition(m.start(1))   # 光标落在定义处的名字上
                self.setTextCursor(tc)
                self.centerCursor()
                return True
        return False

    # ════════════════ 变量重构（重命名，右键菜单 / F2） ════════════════
    def _rename_target(self):
        """光标下的单词若是已声明的 VAR/CONST 变量，返回 (声明名, 类别)，否则 None"""
        word = self._identifier_at()
        if not word or not re.fullmatch(self.IDENT_PATTERN, word):
            return None
        for name, kind, typ in self._declared_vars:
            if name.upper() == word.upper():
                return name, kind
        for name in self._declared_subs:
            if name.upper() == word.upper():
                return name, "SUB"
        return None

    def contextMenuEvent(self, e):
        # 右键时先把文本光标移到鼠标点击处（VS Code 行为），
        # 否则光标停留在原位置会导致取不到点击处的变量名
        self.setTextCursor(self.cursorForPosition(e.pos()))
        menu = self.createStandardContextMenu()
        menu.addSeparator()
        act_rename = menu.addAction("重命名变量...\tF2")
        act_rename.setEnabled(True)   # 始终可点：点错位置时给出提示而不是灰色无响应
        chosen = menu.exec(e.globalPos())
        if chosen == act_rename:
            self.rename_variable()

    def rename_variable(self):
        """重命名当前变量：全文（声明处 + 所有引用，大小写不敏感）同步替换"""
        target = self._rename_target()
        if target is None:
            QMessageBox.information(
                self, "重命名变量",
                "光标处不是已声明的变量或子程序。\n\n"
                "请先把光标（或右键点击）放在 VAR / CONST 声明过的变量名、"
                "或 SUB 定义过的子程序名上，再执行重命名。")
            return
        old, kind = target
        label = {"SUB": "子程序", "MAP": "MAP 别名"}.get(kind, f"{kind} 变量")
        new, ok = QInputDialog.getText(
            self, "重命名变量", f"将{label} '{old}' 重命名为：",
            QLineEdit.EchoMode.Normal, old)
        if not ok:
            return
        new = new.strip()
        if not new:
            return
        if new == old:
            QMessageBox.information(self, "重命名变量", "新名字与旧名字相同，未做修改。")
            return
        # ---- 合法性校验（与编译器词法规则一致，支持中文名） ----
        if not re.fullmatch(self.IDENT_PATTERN, new):
            QMessageBox.warning(self, "重命名变量",
                                f"'{new}' 不是合法标识符（字母/下划线/中文开头，"
                                f"仅含字母、数字、下划线、中文）。")
            return
        up = new.upper()
        if up in self.AUTO_UPPER_WORDS or re.fullmatch(r'V\d+', up):
            QMessageBox.warning(self, "重命名变量",
                                f"'{new}' 与关键字/速度值冲突，不能用作变量名。")
            return
        for name, kind2, _ in self._declared_vars:
            if name.upper() == up and name.upper() != old.upper():
                QMessageBox.warning(self, "重命名变量",
                                    f"'{new}' 与已声明的变量 '{name}' 冲突。")
                return
        for name in self._declared_subs:
            if name.upper() == up and name.upper() != old.upper():
                QMessageBox.warning(self, "重命名变量",
                                    f"'{new}' 与已定义的子程序 '{name}' 冲突。")
                return
        # ---- 全文整词替换（从后往前，避免位置偏移；一次撤销块整体撤销） ----
        # \w 含中文，保证中文变量名的整词边界正确
        pattern = re.compile(
            r'(?<!\w)' + re.escape(old) + r'(?!\w)',
            re.IGNORECASE)
        matches = list(pattern.finditer(self.document().toPlainText()))
        cursor = self.textCursor()
        cursor.beginEditBlock()
        for m in reversed(matches):
            c = QTextCursor(self.document())
            c.setPosition(m.start())
            c.setPosition(m.end(), QTextCursor.MoveMode.KeepAnchor)
            c.insertText(new)   # 统一替换为新名字的大小写
        cursor.endEditBlock()

    def keyPressEvent(self, event: QKeyEvent):
        if (event.modifiers() & Qt.KeyboardModifier.ControlModifier
                and event.key() == Qt.Key.Key_0):
            self.reset_zoom()
            return
        if event.key() == Qt.Key.Key_Escape and not self.completer.popup().isVisible():
            self._hide_calltip()
        if event.key() == Qt.Key.Key_F2:
            self.rename_variable()
            return
        if event.key() == Qt.Key.Key_Tab:
            cursor = self.textCursor()
            if cursor.hasSelection():
                self._indent_selection(4)
            else:
                cursor.insertText("    ")
            return
        if event.key() == Qt.Key.Key_Backtab or (
            event.key() == Qt.Key.Key_Tab
            and event.modifiers() == Qt.KeyboardModifier.ShiftModifier
        ):
            cursor = self.textCursor()
            if cursor.hasSelection():
                self._indent_selection(-4)
            else:
                self._unindent_current_line()
            return
        if event.key() == Qt.Key.Key_Slash and event.modifiers() == Qt.KeyboardModifier.ControlModifier:
            self._toggle_comment()
            return
        if event.key() == Qt.Key.Key_Space and event.modifiers() == Qt.KeyboardModifier.ControlModifier:
            self._show_completer()
            return
        if self.completer.popup().isVisible():
            if event.key() in (Qt.Key.Key_Enter, Qt.Key.Key_Return,
                               Qt.Key.Key_Escape, Qt.Key.Key_Tab,
                               Qt.Key.Key_Backtab):
                event.ignore()
                return

        # 关键字检测自动转大写：单词以分隔符结束（空格/分号/括号/回车等）时，
        # 若刚输入的单词是关键字（如 movj、if、then）则原地转为大写；
        # 变量名不在关键字集合中，保持用户输入的大小写（见 _auto_upper_keyword）。

        # ── 自动缩进: 当前行以 THEN/DO/ELSE 结尾时，回车自动缩进4空格 ──
        if event.key() in (Qt.Key.Key_Enter, Qt.Key.Key_Return):
            cursor = self.textCursor()
            block = cursor.block()
            line_text = block.text().strip().upper()
            if (line_text.endswith("THEN") or
                line_text.endswith("DO") or
                line_text == "ELSE" or
                (line_text.startswith("ELSIF ") and line_text.endswith("THEN"))):
                super().keyPressEvent(event)
                self._auto_upper_keyword()   # 行尾的 then/do/else 转大写
                raw_line = block.text()
                indent = len(raw_line) - len(raw_line.lstrip())
                self.textCursor().insertText(" " * (indent + 4))
                return

        super().keyPressEvent(event)

        # 输入分隔符（非字母数字/下划线）→ 检测刚结束的单词是否为关键字
        t = event.text()
        if t and len(t) == 1 and not (t.isalnum() or t in '._'):
            self._auto_upper_keyword()

        # 输入字母数字 / '.' / '=' 时触发补全（'=' 触发取值函数推荐）；
        # '(' ')' ',' 不触发补全，参数提示由 cursorPositionChanged 自动刷新
        if t.isalnum() or t in '.=':
            self._trigger_auto_complete()
        elif t not in '(),':
            self.completer.popup().hide()

    def _toggle_comment(self):
        cursor = self.textCursor()
        doc = self.document()
        start = cursor.selectionStart()
        end = cursor.selectionEnd()
        block_start = doc.findBlock(start)
        block_end = doc.findBlock(end)

        cursor.beginEditBlock()
        all_commented = True
        block = block_start
        while block.isValid() and block.blockNumber() <= block_end.blockNumber():
            text = block.text()
            stripped = text.lstrip()
            if stripped and not stripped.startswith("//"):
                all_commented = False
                break
            block = block.next()

        block = block_start
        while block.isValid() and block.blockNumber() <= block_end.blockNumber():
            c = QTextCursor(block)
            c.movePosition(QTextCursor.MoveOperation.StartOfBlock)
            text = block.text()
            if not text.strip():
                block = block.next()
                continue
            if all_commented:
                pos = text.find("//")
                if pos >= 0:
                    c.movePosition(QTextCursor.MoveOperation.Right,
                                   QTextCursor.MoveMode.KeepAnchor, pos)
                    c.movePosition(QTextCursor.MoveOperation.Right,
                                   QTextCursor.MoveMode.KeepAnchor, 2)
                    c.removeSelectedText()
            else:
                c.movePosition(QTextCursor.MoveOperation.StartOfBlock)
                c.insertText("//")
            block = block.next()
        cursor.endEditBlock()

    def _indent_selection(self, spaces: int):
        cursor = self.textCursor()
        start = cursor.selectionStart()
        end = cursor.selectionEnd()
        doc = self.document()
        block_start = doc.findBlock(start)
        block_end = doc.findBlock(end)
        cursor.beginEditBlock()
        block = block_start
        while block.isValid() and block.blockNumber() <= block_end.blockNumber():
            c = QTextCursor(block)
            c.movePosition(QTextCursor.MoveOperation.StartOfBlock)
            if spaces > 0:
                c.insertText(" " * spaces)
            elif spaces < 0:
                text = block.text()
                remove = min(-spaces, len(text) - len(text.lstrip()))
                if remove > 0:
                    c.movePosition(QTextCursor.MoveOperation.Right,
                                   QTextCursor.MoveMode.KeepAnchor, remove)
                    c.removeSelectedText()
            block = block.next()
        cursor.endEditBlock()

    def _unindent_current_line(self):
        cursor = self.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.StartOfBlock)
        block = cursor.block()
        text = block.text()
        remove = min(4, len(text) - len(text.lstrip()))
        if remove > 0:
            cursor.movePosition(QTextCursor.MoveOperation.Right,
                                QTextCursor.MoveMode.KeepAnchor, remove)
            cursor.removeSelectedText()

    def get_lines(self, max_lines: int = 200) -> List[str]:
        """
        将代码区内容整理为字符串列表，按行划分。
        - 自动去除尾部空行
        - 每行去除尾部空白（保留缩进）
        - 最多返回 max_lines 行
        """
        text = self.toPlainText()
        lines = text.splitlines()
        # 去除尾部纯空行，但保留中间空行（它们可能是逻辑分隔）
        while lines and not lines[-1].strip():
            lines.pop()
        # 行尾去空白，保留缩进
        lines = [line.rstrip() for line in lines]
        if len(lines) > max_lines:
            lines = lines[:max_lines]
        return lines


