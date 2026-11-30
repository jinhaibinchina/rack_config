"""App_Demo2 —— OPC UA 通信 + 场景变量绑定运行态示例。

运行（在项目根目录、用项目 .venv）：

    .venv/Scripts/python.exe -m App_Demo2                    # 本地仿真服务(4842)
    .venv/Scripts/python.exe -m App_Demo2 --mode device      # 连场景里写的 PLC
    .venv/Scripts/python.exe -m App_Demo2 --endpoint opc.tcp://127.0.0.1:4841

场景文件 ``demo_test.json`` 里的 ``variables`` 给出 162 个点位的 NodeId，
``items[].bindings`` 把其中两个点绑到运行态画面：

* ``GlobalVars.GVL_HMI.btn_start``   → 矩形_1.visible
* ``GlobalVars.GVL_HMI.current_task`` → 控件_2.widgetText
"""
