"""
从西门子 S7-1500 的 Web 服务器拉取 RCD 日志到本地按日期归档。

从现场验证的接口协议实现（不依赖任何外部脚本）：
  - 列表页:  http://<ip>/Portal/Portal.mwsl?PriNav=UserFiles
  - 下载页:  http://<ip>/UserFiles?Name=RCD_xxx.txt&Action=DOWNLOAD
  - 页面里的 href 用 &amp; 转义，解析后必须 html.unescape 再请求
  - 页面右上角常驻登录框，不能用"有 password 输入框"判断成登录页；
    以"页面里含 RCD_*.txt 链接"为准
  - RCD 文件是 UTF-16LE（BOM FF FE），据此识别真文件 vs HTML 错误页
  - 按文件大小比对跳过未变文件，先下 .tmp 再原子替换

只用 Python 标准库（urllib/ssl），不新增第三方依赖。
后台执行沿用本项目的 QRunnable + QThreadPool 模式（见 add_ip.py）。
"""

from __future__ import annotations

import base64
import html as html_mod
import http.cookiejar
import os
import re
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable, List, Optional, Sequence, Tuple

from PySide6.QtCore import QObject, QRunnable, Signal, Slot

# 浏览器 UA —— 部分 TIA Web 服务器会拒绝非浏览器客户端
_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0 Safari/537.36"
)

# 列表页路径，按现场验证的顺序排列，逐个尝试直到拿到文件列表
_LIST_PATHS = (
    "/Portal/Portal.mwsl?PriNav=UserFiles",
    "/Portal/Portal.mwsl?PriNav={remote_dir}",
    "/Portal/Portal.aspx?Nav=UserFiles",
    "/Filebrowser/Storage%20Card%20PLC/{remote_dir}/",
    "/Filebrowser/{remote_dir}/",
    "/{remote_dir}/",
)

# 下载端点，第一项已在本项目现场 PLC 上验证通过
_DOWNLOAD_TEMPLATES = (
    "{base}/UserFiles?Name={name}&Action=DOWNLOAD",
    "{base}/UserFiles/?Name={name}&Action=DOWNLOAD",
    "{base}/UserFiles/Download?Name={name}&Path=/",
    "{base}/Download?FileName={name}",
    "{base}/Portal/Portal.aspx?Nav=UserFiles&Name={name}&Action=DOWNLOAD",
    "{base}/Filebrowser/Storage%20Card%20PLC/{remote_dir}/{name}",
)

# 匹配 <a href="...RCD_xxx.txt...">RCD_xxx.txt</a>
_ANCHOR_RE = re.compile(
    r"""(?is)<a\b[^>]*href\s*=\s*["']([^"']+)["'][^>]*>"""
    r"""([^<]*RCD_[^<]*\.txt[^<]*)</a>"""
)
_NAME_RE = re.compile(r"""(?i)(RCD_[^<>"'\s/\\]+?\.txt)""")


@dataclass
class FetchResult:
    """一次拉取的汇总结果。"""

    ok: bool
    message: str
    archive_dir: Optional[Path] = None
    found: int = 0
    downloaded: int = 0
    skipped: int = 0
    failed: int = 0


class FetchSignals(QObject):
    """QRunnable 不是 QObject，信号放在独立的承载对象里。"""

    progress = Signal(str)          # 进度日志行
    file_done = Signal(str, int, str)  # 文件名, 字节数, 状态(downloaded/skipped/failed)
    finished = Signal(object)       # FetchResult


class RcdFetchWorker(QRunnable):
    """在线程池里执行拉取，通过 signals 把进度发回主线程。"""

    def __init__(
        self,
        plc_ip: str,
        archive_root: str,
        signals: FetchSignals,
        *,
        remote_dir: str = "UserFiles",
        username: str = "",
        password: str = "",
        use_https: bool = False,
        skip_cert: bool = True,
        cancel_flag: Optional[Callable[[], bool]] = None,
    ) -> None:
        super().__init__()
        self.plc_ip = plc_ip.strip()
        self.archive_root = archive_root
        self.signals = signals
        self.remote_dir = remote_dir
        self.username = username
        self.password = password
        self.use_https = use_https
        self.skip_cert = skip_cert
        self.cancel_flag = cancel_flag or (lambda: False)
        # CookieJar 保持跨请求会话（本 PLC 实际不返回 Cookie，
        # 但保留它对其他固件版本无害）；列表页 URL 用作下载请求的 Referer。
        self._cookie_jar = http.cookiejar.CookieJar()
        self._list_url = ""  # 记录成功的列表页 URL，用作下载请求的 Referer

    def _emit(self, text: str) -> None:
        print(text)
        self.signals.progress.emit(text)

    def _cancelled(self) -> bool:
        return self.cancel_flag()

    @Slot()
    def run(self) -> None:
        """纯 Python urllib 拉取（不依赖 PowerShell）。"""
        try:
            result = self._fetch()
        except Exception as exc:  # noqa: BLE001 - 线程里必须兜住所有异常
            import traceback

            traceback.print_exc()
            result = FetchResult(ok=False, message=f"拉取异常: {exc}")
        self.signals.finished.emit(result)

    # ------------------------------------------------------------------
    # HTTP
    # ------------------------------------------------------------------
    def _headers(self, referer: str = "") -> dict:
        # 完整浏览器头：S7-1500 的 MiniWeb 服务器对精简请求头很敏感，
        # 用浏览器同款头（含 Referer）可避免被当作非法请求掐断连接。
        headers = {
            "User-Agent": _USER_AGENT,
            "Accept": "*/*",
            "Accept-Language": "en-US,en;q=0.9",
            "Accept-Encoding": "identity",
            # PowerShell Invoke-WebRequest 默认 Keep-Alive；S7-1500 传大文件时
            # 对 Connection: close 会异常断连，必须对齐成 keep-alive。
            "Connection": "keep-alive",
        }
        if referer:
            headers["Referer"] = referer
        if self.username:
            token = base64.b64encode(
                f"{self.username}:{self.password}".encode("ascii")
            ).decode("ascii")
            headers["Authorization"] = f"Basic {token}"
        return headers

    def _opener(self):
        # 关键：带 CookieJar，跨"列表页 -> 下载"保持会话。
        handlers = [urllib.request.HTTPCookieProcessor(self._cookie_jar)]
        if self.use_https and self.skip_cert:
            ctx = ssl._create_unverified_context()
            handlers.append(urllib.request.HTTPSHandler(context=ctx))
        return urllib.request.build_opener(*handlers)

    def _get(self, opener, url: str, timeout: float = 20, referer: str = "") -> bytes:
        req = urllib.request.Request(url, headers=self._headers(referer), method="GET")
        with opener.open(req, timeout=timeout) as resp:
            return resp.read()

    def _get_with_retry(
        self, opener, url: str, *, tries: int = 3, referer: str = ""
    ) -> bytes:
        """S7-1500 偶发 'Remote end closed connection'，重试通常能成功。"""
        last_exc: Optional[Exception] = None
        for attempt in range(1, tries + 1):
            try:
                return self._get(opener, url, referer=referer)
            except Exception as exc:  # noqa: BLE001
                last_exc = exc
                if attempt < tries and not self._cancelled():
                    time.sleep(0.4 * attempt)  # 0.4s / 0.8s 递增退避
        assert last_exc is not None
        raise last_exc

    # ------------------------------------------------------------------
    # 主流程
    # ------------------------------------------------------------------
    def _fetch(self) -> FetchResult:
        self._emit(f"===== 开始拉取 {self.plc_ip} =====")

        today = datetime.now().strftime("%Y-%m-%d")
        archive_dir = Path(self.archive_root) / today
        archive_dir.mkdir(parents=True, exist_ok=True)

        schemes = ("https", "http") if self.use_https else ("http", "https")
        opener = self._opener()

        # 1. 探测列表页：scheme × 路径，拿到含 RCD 链接的 HTML
        page_html = ""
        base_url = ""
        for scheme in schemes:
            candidate_base = f"{scheme}://{self.plc_ip}"
            for path_tpl in _LIST_PATHS:
                if self._cancelled():
                    return FetchResult(False, "已取消", archive_dir)
                path = path_tpl.format(remote_dir=self.remote_dir)
                url = candidate_base + path
                try:
                    raw = self._get(opener, url)
                except Exception as exc:  # noqa: BLE001
                    self._emit(f"[WARN] 列表页失败 {url}: {exc}")
                    continue
                text = raw.decode("utf-8", errors="replace")
                if not self._is_listing(text):
                    continue
                page_html = text
                base_url = candidate_base
                self._list_url = url  # 后面下载带 Referer 用
                self._emit(f"列表页获取成功: {url}")
                break
            if page_html:
                break

        if not page_html:
            return FetchResult(
                False,
                "无法访问文件列表，请检查：Web服务器是否启用 / IP是否正确 / 默认用户文件权限",
                archive_dir,
            )

        # 2. 解析 RCD 文件名 + 真实 href
        files: List[Tuple[str, str]] = []  # (name, absolute_url)
        for m in _ANCHOR_RE.finditer(page_html):
            href = html_mod.unescape(m.group(1))  # &amp; -> &
            name_m = _NAME_RE.search(m.group(2))
            if not name_m:
                continue
            name = name_m.group(1)
            link = self._resolve_href(base_url, href)
            files.append((name, link))

        if not files:
            for nm in _NAME_RE.finditer(page_html):
                files.append((nm.group(1), ""))

        # 去重（保序）
        seen = set()
        unique_files = []
        for name, link in files:
            if name in seen:
                continue
            seen.add(name)
            unique_files.append((name, link))

        found = len(unique_files)
        self._emit(f"找到 {found} 个 RCD 文件")
        if found == 0:
            return FetchResult(True, "页面里没有 RCD_*.txt", archive_dir, found=0)

        # 3. 下载前清空当天归档目录里的旧 txt（只清 RCD_*.txt 和残留 .tmp，
        #    不动其他文件）。放在这里而非开头：列表页探测失败时不误删已有日志。
        cleared = 0
        for old in archive_dir.glob("RCD_*.txt"):
            try:
                old.unlink()
                cleared += 1
            except OSError as exc:  # noqa: BLE001
                self._emit(f"[WARN] 无法删除旧文件 {old.name}: {exc}")
        for leftover in archive_dir.glob("RCD_*.txt.tmp"):
            try:
                leftover.unlink()
            except OSError:  # noqa: BLE001
                pass
        if cleared:
            self._emit(f"已清空归档目录里的 {cleared} 个旧 txt")

        # 4. 逐个下载（归档目录已清空，不做大小比对，全部重新下载）
        downloaded = skipped = failed = 0
        for name, link in unique_files:
            if self._cancelled():
                return FetchResult(
                    False, "已取消", archive_dir, found, downloaded, skipped, failed
                )

            dest = archive_dir / name
            tmp = archive_dir / (name + ".tmp")
            urls = self._candidate_urls(base_url, name, link)
            ok = False
            tmp_len = 0

            for url in urls:
                try:
                    if tmp.exists():
                        tmp.unlink()
                    data = self._get_with_retry(opener, url, referer=self._list_url)
                    if self._is_html_bytes(data):
                        self._emit(f"[WARN] 响应是 HTML 页面: {url}")
                        continue
                    tmp.write_bytes(data)
                    tmp_len = len(data)
                    ok = True
                    break
                except Exception as exc:  # noqa: BLE001
                    self._emit(f"[WARN] 下载失败 {url}: {exc}")

            if not ok:
                if tmp.exists():
                    tmp.unlink()
                failed += 1
                self._emit(f"[ERROR] 文件 {name} 所有下载方式均失败")
                self.signals.file_done.emit(name, 0, "failed")
                continue

            if dest.exists() and dest.stat().st_size == tmp_len:
                tmp.unlink()
                skipped += 1
                self._emit(f"{name} 大小未变({tmp_len} B)，跳过")
                self.signals.file_done.emit(name, tmp_len, "skipped")
                continue

            if dest.exists():
                dest.unlink()
            os.replace(tmp, dest)
            downloaded += 1
            self._emit(f"{name} 已更新 ({tmp_len} B)")
            self.signals.file_done.emit(name, tmp_len, "downloaded")

        msg = (
            f"完成：下载 {downloaded} / 跳过 {skipped} / 失败 {failed}，"
            f"归档目录 {archive_dir}"
        )
        self._emit(f"===== {msg} =====")
        return FetchResult(
            True, msg, archive_dir, found, downloaded, skipped, failed
        )

    # ------------------------------------------------------------------
    # 辅助
    # ------------------------------------------------------------------
    @staticmethod
    def _is_listing(text: str) -> bool:
        """页面里有 RCD 链接就是文件列表，不管有没有登录框。"""
        return bool(_NAME_RE.search(text)) or (
            "UserFiles" in text and ("用户文件" in text or "文件浏览器" in text)
        )

    @staticmethod
    def _is_html_bytes(data: bytes) -> bool:
        """识别下载到的是否为 HTML 错误页（而非真正的 RCD 文件）。"""
        if len(data) >= 2 and data[0] == 0xFF and data[1] == 0xFE:
            return False  # UTF-16LE BOM —— 真 RCD 文件
        head = data[:256].lstrip().decode("ascii", errors="replace").lower()
        return head.startswith("<!doctype") or head.startswith("<html")

    def _resolve_href(self, base_url: str, href: str) -> str:
        if re.match(r"(?i)^https?://", href):
            return href
        if href.startswith("/"):
            return base_url + href
        if re.match(r"(?i)^javascript:", href):
            return ""
        return base_url + "/" + href.lstrip("./")

    def _candidate_urls(
        self, base_url: str, name: str, real_href: str
    ) -> List[str]:
        urls: List[str] = []
        if real_href:
            urls.append(real_href)
        quoted = urllib.parse.quote(name, safe="")
        for tpl in _DOWNLOAD_TEMPLATES:
            urls.append(
                tpl.format(base=base_url, name=quoted, remote_dir=self.remote_dir)
            )
        # 去重保序
        return list(dict.fromkeys(urls))
