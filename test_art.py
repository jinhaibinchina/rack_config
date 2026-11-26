# -*- coding: utf-8 -*-
"""ART 本地源码小示例：无需安装，双击或用 python 运行即可。"""
import os
import sys

# 让脚本从任意目录运行都能找到同目录下的 art 包
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from art import *  # noqa: E402


def main():
    print("=" * 40)
    print("1. 默认字体打印")
    tprint("Hi")

    print("2. 指定字体 + 返回字符串")
    banner = text2art("12345", font="standard")
    print(banner)

    print("3. 单行图案（可重复、可指定间距）")
    print(art("coffee", number=3, space=4))

    print("4. 装饰边框")
    left, right = decor("barcode1", both=True)
    print(left + text2art("ok", font="fancy5").strip() + right)

    print("5. 保存到文件")
    out = os.path.join(os.path.dirname(os.path.abspath(__file__)), "art_demo_output.txt")
    result = tsave("Hello ART", filename=out, font="standard",
                   overwrite=True, print_status=False)
    print(result)
    print("输出文件:", out)

    print("6. 可用素材数量")
    print("字体:", len(FONT_NAMES), "图案:", len(ART_NAMES),
          "装饰:", len(DECORATION_NAMES))
    print("随机图案:", randart())


if __name__ == "__main__":
    main()
