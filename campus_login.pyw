# -*- coding: utf-8 -*-
# SPDX-License-Identifier: MIT
"""校园网快速登录（Dr.COM / 哆点 ePortal）。

一个文件包含全部逻辑：认证协议、密码加密存储、图形界面、一键登录、后台重连。

    双击本文件          打开登录窗口
    --quick             静默登录一次（「一键登录.vbs」用这个）
    --watch             后台常驻，断线自动重连（开机自启用这个）
    --logout            静默注销（「一键注销.vbs」用这个）

只依赖 Python 标准库（urllib / tkinter / ctypes），不需要安装任何第三方包。
"""

from __future__ import annotations

import argparse
import base64
import csv
import ctypes
import ctypes.wintypes as wt
import json
import os
import queue
import random
import re
import subprocess
import sys
import threading
import time
import tkinter as tk
import urllib.parse
import urllib.request
import winreg
from tkinter import messagebox, ttk

# ============================================================ 路径与常量

SCRIPT = os.path.abspath(__file__)

APPDATA = os.environ.get("APPDATA") or os.path.expanduser("~")
DATA_DIR = os.path.join(APPDATA, "CampusLogin")
CONFIG_PATH = os.path.join(DATA_DIR, "config.json")
LOG_PATH = os.path.join(DATA_DIR, "log.txt")
PAUSE_PATH = os.path.join(DATA_DIR, "pause")

STARTUP_FILE = os.path.join(
    APPDATA, "Microsoft", "Windows", "Start Menu", "Programs", "Startup",
    "校园网自动登录.vbs",
)

DEFAULT_PORTAL = "10.200.251.3"
VERSION = "1.1.0"
WATCH_INTERVAL = 30     # 后台重连的检查间隔（秒）
DEFAULT_POLL = 20       # 界面自动刷新在线状态的默认间隔（秒）
POLL_CHOICES = ["0", "5", "10", "20", "30", "60"]
PAUSE_SECONDS = 180     # 手动注销后暂停自动重连的时长

COLOR_OK = "#1a7f37"
COLOR_BAD = "#c0392b"
COLOR_IDLE = "#888888"

DEFAULTS = {
    "account": "",
    "suffix": "",                    # 运营商后缀：@yd / @dx / @lt，留空为校园用户
    "portal_ip": DEFAULT_PORTAL,
    "remember": True,
    "poll_seconds": DEFAULT_POLL,    # 界面自动刷新间隔，0 = 关闭
    "password": "",                  # 只在内存里，落盘时加密
}


# ============================================================ 配置与密码

class _Blob(ctypes.Structure):
    _fields_ = [("cbData", wt.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]


_crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_BLOB_PTR = ctypes.POINTER(_Blob)

_crypt32.CryptProtectData.argtypes = [
    _BLOB_PTR, wt.LPCWSTR, _BLOB_PTR, ctypes.c_void_p, ctypes.c_void_p, wt.DWORD, _BLOB_PTR,
]
_crypt32.CryptProtectData.restype = wt.BOOL
_crypt32.CryptUnprotectData.argtypes = [
    _BLOB_PTR, ctypes.POINTER(wt.LPWSTR), _BLOB_PTR, ctypes.c_void_p, ctypes.c_void_p,
    wt.DWORD, _BLOB_PTR,
]
_crypt32.CryptUnprotectData.restype = wt.BOOL
_kernel32.LocalFree.argtypes = [ctypes.c_void_p]
_kernel32.LocalFree.restype = ctypes.c_void_p

CRYPTPROTECT_UI_FORBIDDEN = 1


def _blob(data):
    buffer = ctypes.create_string_buffer(data, len(data))
    return _Blob(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_char))), buffer


def protect(text):
    """明文 -> base64(DPAPI 密文)。只有本机本用户能解开。"""
    if not text:
        return ""
    blob_in, _keep = _blob(text.encode("utf-8"))
    blob_out = _Blob()
    if not _crypt32.CryptProtectData(
        ctypes.byref(blob_in), None, None, None, None,
        CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(blob_out),
    ):
        raise OSError(f"密码加密失败（Win32 {ctypes.get_last_error()}）")
    try:
        raw = ctypes.string_at(blob_out.pbData, blob_out.cbData)
        return base64.b64encode(raw).decode("ascii")
    finally:
        _kernel32.LocalFree(blob_out.pbData)


def unprotect(cipher):
    """base64(DPAPI 密文) -> 明文；解不开就返回空字符串。"""
    if not cipher:
        return ""
    try:
        raw = base64.b64decode(cipher)
    except ValueError:
        return ""
    blob_in, _keep = _blob(raw)
    blob_out = _Blob()
    if not _crypt32.CryptUnprotectData(
        ctypes.byref(blob_in), None, None, None, None,
        CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(blob_out),
    ):
        return ""
    try:
        return ctypes.string_at(blob_out.pbData, blob_out.cbData).decode("utf-8", "replace")
    finally:
        _kernel32.LocalFree(blob_out.pbData)


def load_config():
    config = dict(DEFAULTS)
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as handle:
            saved = json.load(handle)
    except (OSError, ValueError):
        saved = {}
    if isinstance(saved, dict):
        for key in DEFAULTS:
            if key in saved and key != "password":
                config[key] = saved[key]
        config["password"] = unprotect(saved.get("password_dpapi", ""))
    return config


def save_config(config):
    os.makedirs(DATA_DIR, exist_ok=True)
    remember = bool(config.get("remember", True))
    payload = {key: config.get(key, DEFAULTS[key]) for key in DEFAULTS if key != "password"}
    payload["remember"] = remember
    payload["password_dpapi"] = protect(config.get("password", "") if remember else "")

    temp = CONFIG_PATH + ".tmp"
    with open(temp, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2)
    os.replace(temp, CONFIG_PATH)


def account_with_suffix(config):
    """账号 + 运营商后缀，已经有 @ 就不再拼。"""
    account = str(config.get("account", "")).strip()
    if not account or "@" in account:
        return account
    suffix = str(config.get("suffix", "")).strip()
    if suffix and not suffix.startswith("@"):
        suffix = "@" + suffix
    return account + suffix


def write_log(text):
    """写一行日志文件；后台模式下没有窗口，靠它排查问题。"""
    try:
        os.makedirs(DATA_DIR, exist_ok=True)
        if os.path.exists(LOG_PATH) and os.path.getsize(LOG_PATH) > 256 * 1024:
            os.replace(LOG_PATH, LOG_PATH + ".old")
        with open(LOG_PATH, "a", encoding="utf-8") as handle:
            handle.write(time.strftime("[%Y-%m-%d %H:%M:%S] ") + text + "\n")
    except OSError:
        pass


# ============================================================ 认证协议

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)

# 登录返回的 msg 数字错误码（与门户 a43.js 的 default_login_err 一致）
LOGIN_ERRORS = {
    0: "账号或密码不正确",
    1: "账号或密码不正确",
    2: "该账号正在使用中（可能已在别的设备登录）",
    3: "认证系统繁忙，请稍后再试",
    5: "认证挑战失败（REQ_CHALLENGE），请联系网络中心",
    6: "认证挑战超时（REQ_CHALLENGE），请联系网络中心",
    7: "Radius 认证失败",
    8: "Radius 认证超时",
    9: "Radius 下线失败",
    10: "Radius 下线超时",
    11: "认证出现其他错误，请稍后再试",
}

# 登录返回的 msga 文本错误码
MSGA_ERRORS = {
    "clientip online": "本机 IP 已在线（可能正用其它账号），请先“注销”再登录",
    "error0": "本 IP 不允许 Web 方式登录",
    "error1": "本账号不允许 Web 方式登录",
    "error2": "本账号不允许修改密码",
}


class PortalError(Exception):
    """认证服务器不可达，或返回了认不出的内容。"""


def _jsonp(url, params, timeout, callback="dr1003"):
    """GET 一个 JSONP 接口，把 dr1003({...}) 解析成 dict。

    网关对参数顺序敏感：callback 必须排第一，业务字段按门户 JS 的顺序
    （DDDDD、upass、0MKKey…），否则会返回 404 / 203。所以这里用有序列表。
    """
    pairs = [("callback", callback)]
    pairs.extend(params.items())
    pairs.append(("jsVersion", "4.1.3"))
    pairs.append(("lang", "zh"))
    pairs.append(("v", str(random.randint(500, 9999))))

    request = urllib.request.Request(
        url + "?" + urllib.parse.urlencode(pairs),
        headers={"User-Agent": USER_AGENT, "Accept": "*/*"},
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read()
    except OSError as exc:  # 断网、超时、连接被拒
        raise PortalError(f"连接认证服务器失败：{exc}") from exc

    text = raw.decode("utf-8", "replace")
    match = re.search(r"\{.*\}", text, re.S)
    if not match:
        raise PortalError(f"认证服务器返回内容无法识别：{text[:120]}")
    try:
        return json.loads(match.group(0))
    except ValueError as exc:
        raise PortalError("认证服务器返回的 JSON 解析失败") from exc


class Portal:
    """Dr.COM ePortal 的本地认证接口（/drcom/chkstatus、login、logout）。"""

    def __init__(self, ip=DEFAULT_PORTAL, timeout=6.0):
        self.ip = (ip or DEFAULT_PORTAL).strip()
        self.timeout = timeout

    @property
    def base(self):
        return f"http://{self.ip}/drcom/"

    def status(self):
        return _jsonp(self.base + "chkstatus", {}, self.timeout)

    def login(self, account, password):
        return _jsonp(self.base + "login", {
            "DDDDD": account,
            "upass": password,
            "0MKKey": "123456",
            "R1": "",
            "R2": "",
            "R3": "",
            "R6": "0",          # 手机终端标记
            "para": "00",
            "v6ip": "",
            "terminal_type": "1",  # 1=PC，2=手机
        }, self.timeout)

    def logout(self):
        return _jsonp(self.base + "logout", {}, self.timeout)


def is_online(info):
    """chkstatus / login 的 result 为 1 或 "ok" 表示在线。"""
    try:
        return int(info.get("result")) == 1
    except (TypeError, ValueError):
        return str(info.get("result")).lower() == "ok"


def account_of(info):
    return str(info.get("uid") or info.get("AC") or "")


def login_message(response):
    """把登录返回值翻译成 (成功?, 中文提示)。"""
    if is_online(response):
        return True, "登录成功"

    msga = str(response.get("msga") or "").strip()
    if msga in MSGA_ERRORS:
        return False, MSGA_ERRORS[msga]

    try:
        code = int(response.get("msg"))
    except (TypeError, ValueError):
        code = None

    message = LOGIN_ERRORS.get(code, "登录失败")
    if msga and msga not in ("null", "0"):
        message = f"{message}（{msga}）"
    return False, message


def _duration(seconds):
    try:
        seconds = int(seconds)
    except (TypeError, ValueError):
        return "--"
    if seconds < 0:
        return "--"
    days, rest = divmod(seconds, 86400)
    hours, rest = divmod(rest, 3600)
    minutes = rest // 60
    if days:
        return f"{days}天{hours}小时"
    if hours:
        return f"{hours}小时{minutes}分"
    return f"{minutes}分钟"


def _flow(megabytes):
    try:
        value = float(megabytes)
    except (TypeError, ValueError):
        return "--"
    if value <= 0:
        return "0 MB"
    value /= 1024.0
    return f"{value / 1024.0:.2f} GB" if value >= 1024 else f"{value:.1f} MB"


def status_text(info):
    """把在线状态整理成两行文字：账号 / 流量与时长。"""
    if not is_online(info):
        return "未登录", False

    head = "在线"
    account = account_of(info)
    if account:
        head += " · " + account

    details = []
    if info.get("flow") not in (None, ""):
        details.append("本次流量 " + _flow(info.get("flow")))
    if info.get("oltime") not in (None, ""):
        details.append("在线 " + _duration(info.get("oltime")))
    return head + ("\n" + " · ".join(details) if details else ""), True


def login_once(portal, account, password, switch=False):
    """先查在线状态，必要时注销旧账号，再提交登录。返回 (成功?, 提示文字)。"""
    info = portal.status()
    if is_online(info):
        current = account_of(info)
        if account.split("@")[0] and account.split("@")[0] in current:
            return True, f"已经在线（{current}）"
        if not switch:
            return False, f"当前在线的是 {current or '其它账号'}，请先注销"
        portal.logout()
        time.sleep(1.0)

    ok, message = login_message(portal.login(account, password))
    if not ok:
        return False, message

    time.sleep(0.5)
    try:
        text, online = status_text(portal.status())
        if online:
            return True, text
    except PortalError:
        pass
    return True, "登录成功"


# ============================================================ 开机自启 / 暂停标记

def is_frozen():
    """是否在用 PyInstaller 打包出来的 exe 运行。"""
    return bool(getattr(sys, "frozen", False))


def pythonw_path():
    """启动项里写哪个 pythonw：当前解释器同目录的 pythonw.exe。"""
    exe = sys.executable
    if exe.lower().endswith("python.exe"):
        candidate = exe[:-len("python.exe")] + "pythonw.exe"
        if os.path.exists(candidate):
            return candidate
    return exe


def launch_command(*args):
    """开机的启动命令行：打包后指向 exe 自己，否则指向 pythonw + 脚本。"""
    if is_frozen():
        parts = [f'"{sys.executable}"']
    else:
        parts = [f'"{pythonw_path()}"', f'"{SCRIPT}"']
    parts.extend(args)
    return " ".join(parts)


def autostart_installed():
    return os.path.exists(STARTUP_FILE)


def install_autostart():
    os.makedirs(os.path.dirname(STARTUP_FILE), exist_ok=True)
    # VBScript 字符串里的双引号要写成两个
    run_line = 'sh.Run "' + launch_command("--watch").replace('"', '""') + '", 0, False'
    content = 'Set sh = CreateObject("WScript.Shell")\r\n' + run_line + "\r\n"
    # UTF-16 写：WScript 原生支持，路径带中文也不会乱码。
    # 往启动文件夹写脚本偶尔会被杀软短暂拦截，重试一次更稳。
    for attempt in (0, 1):
        try:
            with open(STARTUP_FILE, "w", encoding="utf-16", newline="") as handle:
                handle.write(content)
            return STARTUP_FILE
        except PermissionError:
            if attempt:
                raise
            time.sleep(0.5)
    return STARTUP_FILE


def remove_autostart():
    try:
        os.remove(STARTUP_FILE)
    except FileNotFoundError:
        pass
    except OSError:
        return False
    return True


def pause_autoreconnect(seconds=PAUSE_SECONDS):
    """手动注销后让后台重连歇一会儿，别刚注销就被登回去。"""
    try:
        os.makedirs(DATA_DIR, exist_ok=True)
        with open(PAUSE_PATH, "w", encoding="ascii") as handle:
            handle.write(str(int(time.time() + seconds)))
    except OSError:
        pass


def autoreconnect_paused():
    try:
        with open(PAUSE_PATH, "r", encoding="ascii") as handle:
            until = float(handle.read().strip() or 0)
    except (OSError, ValueError):
        return False
    return time.time() < until


# ============================================================ 网卡 MAC

NET_CLASS = "{4d36e972-e325-11ce-bfc1-08002be10318}"
CLASS_KEY = r"SYSTEM\CurrentControlSet\Control\Class\\" + NET_CLASS
CONN_KEY = r"SYSTEM\CurrentControlSet\Control\Network\\" + NET_CLASS

# 这些不是真正的物理网卡，改 MAC 没意义
SKIP_DESC = ("WAN Miniport", "Wi-Fi Direct", "Kernel Debug", "Pseudo",
             "6to4", "Teredo", "IP-HTTPS", "RAS")

CREATE_NO_WINDOW = 0x08000000


def is_admin():
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def _reg_value(path, name, default=None):
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, path) as key:
            return winreg.QueryValueEx(key, name)[0]
    except OSError:
        return default


def _decode_console(data):
    for encoding in ("utf-8", "oem", "mbcs"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", "replace")


def _getmac_map():
    """getmac 的输出 -> {连接名: 当前 MAC(12 位大写)}。"""
    try:
        raw = subprocess.run(
            ["getmac", "/v", "/fo", "csv", "/nh"],
            capture_output=True, timeout=10, creationflags=CREATE_NO_WINDOW,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return {}

    result = {}
    for row in csv.reader(_decode_console(raw).splitlines()):
        if len(row) >= 3:
            mac = re.sub(r"[^0-9A-Fa-f]", "", row[2]).upper()
            if len(mac) == 12:
                result[row[0]] = mac
    return result


def list_adapters():
    """列出可以改 MAC 的网卡：名称、驱动、GUID、当前 MAC。"""
    macs = _getmac_map()
    adapters = []
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, CLASS_KEY) as root:
            index = 0
            while True:
                try:
                    sub = winreg.EnumKey(root, index)
                except OSError:
                    break
                index += 1
                path = CLASS_KEY + "\\" + sub
                desc = str(_reg_value(path, "DriverDesc", "") or "")
                guid = str(_reg_value(path, "NetCfgInstanceId", "") or "")
                if not desc or not guid:
                    continue
                if any(word.lower() in desc.lower() for word in SKIP_DESC):
                    continue
                name = str(_reg_value(CONN_KEY + "\\" + guid + r"\Connection", "Name", "") or "")
                if not name or name.startswith("本地连接*"):
                    continue
                override = str(_reg_value(path, "NetworkAddress", "") or "")
                current = macs.get(name) or re.sub(r"[^0-9A-Fa-f]", "", override).upper()
                if not current:
                    # 没有 MAC 的（蓝牙 PAN、虚拟网卡）改了也没用，不列出来
                    continue
                adapters.append({
                    "key": sub,
                    "path": path,
                    "guid": guid,
                    "name": name,
                    "desc": desc,
                    "override": override,
                    "mac": current,
                })
    except OSError:
        pass
    return adapters


def normalize_mac(text):
    """校验并规整 MAC：接受 02-1A-.. / 02:1A:.. / 021A.. 三种写法。"""
    digits = re.sub(r"[^0-9A-Fa-f]", "", text or "")
    if len(digits) != 12:
        raise ValueError("MAC 要 12 位十六进制，比如 02-1A-2B-3C-4D-5E")
    if int(digits[:2], 16) & 0x01:
        raise ValueError("第一个字节不能是奇数（组播地址），换一个吧")
    return digits.upper()


def random_mac():
    """随机生成一个本地管理位的单播 MAC。"""
    first = (random.randint(0, 255) & 0xFC) | 0x02
    return "".join(f"{b:02X}" for b in [first] + [random.randint(0, 255) for _ in range(5)])


def write_mac(adapter, mac):
    """写网卡驱动的 NetworkAddress，重启网卡后生效（需要管理员）。"""
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, adapter["path"], 0, winreg.KEY_SET_VALUE) as key:
        winreg.SetValueEx(key, "NetworkAddress", 0, winreg.REG_SZ, mac)


def clear_mac(adapter):
    """删掉 NetworkAddress，恢复网卡出厂 MAC。"""
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, adapter["path"], 0, winreg.KEY_SET_VALUE) as key:
            winreg.DeleteValue(key, "NetworkAddress")
    except FileNotFoundError:
        pass


def _adapter_state(name, state):
    """用 netsh 启停网卡（比 PowerShell 快得多）。"""
    command = f'netsh interface set interface name="{name}" admin={state}'
    result = subprocess.run(command, capture_output=True, timeout=30, creationflags=CREATE_NO_WINDOW)
    if result.returncode != 0:
        text = _decode_console(result.stdout + result.stderr).strip()
        raise OSError(text or f"netsh 返回 {result.returncode}")


def restart_adapter(adapter, timeout=25):
    """重启网卡并等它拿回 MAC，返回读到的 MAC（读不到就是空串）。"""
    _adapter_state(adapter["name"], "disabled")
    time.sleep(1.0)

    # 重新启用失败就多试两次，别把网卡留在“禁用”状态
    last_error = None
    for _ in range(3):
        try:
            _adapter_state(adapter["name"], "enabled")
            last_error = None
            break
        except OSError as exc:
            last_error = exc
            time.sleep(0.8)
    if last_error:
        raise last_error

    deadline = time.time() + timeout
    while time.time() < deadline:
        time.sleep(0.7)
        mac = _getmac_map().get(adapter["name"], "")
        if mac:
            return mac
    return ""


def elevate(*args):
    """以管理员身份重新启动自己，成功返回 True（会弹 UAC）。"""
    exe = sys.executable if is_frozen() else pythonw_path()
    params = " ".join(args) if is_frozen() else f'"{SCRIPT}" ' + " ".join(args)
    try:
        shell32 = ctypes.windll.shell32
        shell32.ShellExecuteW.argtypes = [
            wt.HWND, wt.LPCWSTR, wt.LPCWSTR, wt.LPCWSTR, wt.LPCWSTR, ctypes.c_int,
        ]
        shell32.ShellExecuteW.restype = ctypes.c_void_p
        return int(shell32.ShellExecuteW(None, "runas", exe, params, None, 1) or 0) > 32
    except Exception:
        return False


# ============================================================ 界面

def enable_dpi():
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass


class MacPanel:
    """右半边：改网卡 MAC。"""

    def __init__(self, parent, app, config):
        self.frame = parent
        self.app = app
        self.config = config
        self.adapters = []
        self._busy = False
        self._queue = queue.Queue()

        self._build()
        self.frame.after(100, self._drain)
        self.reload()

    # ---- 布局
    def _build(self):
        body = tk.Frame(self.frame)
        body.pack(fill=tk.X, padx=10, pady=(10, 0))
        body.columnconfigure(1, weight=1)

        tk.Label(body, text="网卡").grid(row=0, column=0, sticky="w", pady=4)
        self.combo = ttk.Combobox(body, state="readonly", width=30)
        self.combo.grid(row=0, column=1, columnspan=2, sticky="we", padx=(6, 0), pady=4)
        self.combo.bind("<<ComboboxSelected>>", lambda _event: self._on_select())

        self.desc_var = tk.StringVar(value="")
        tk.Label(body, textvariable=self.desc_var, fg=COLOR_IDLE).grid(
            row=1, column=1, columnspan=2, sticky="w", padx=(6, 0), pady=(0, 6))

        tk.Label(body, text="当前 MAC").grid(row=2, column=0, sticky="w", pady=4)
        self.current_var = tk.StringVar(value="--")
        tk.Label(body, textvariable=self.current_var, font=("Consolas", 10)).grid(
            row=2, column=1, columnspan=2, sticky="w", padx=(6, 0), pady=4)

        tk.Label(body, text="新 MAC").grid(row=3, column=0, sticky="w", pady=4)
        self.var_mac = tk.StringVar()
        ttk.Entry(body, textvariable=self.var_mac, width=16,
                  font=("Consolas", 10)).grid(row=3, column=1, sticky="w", padx=(6, 0), pady=4)
        ttk.Button(body, text="随机", width=6, command=self.roll).grid(row=3, column=2, padx=(6, 0))

        buttons = tk.Frame(self.frame)
        buttons.pack(fill=tk.X, padx=10, pady=(10, 4))
        self.btn_apply = tk.Button(
            buttons, text="应用并重启网卡", command=self.on_apply,
            bg=COLOR_OK, fg="white", activebackground="#166b2e", activeforeground="white",
            relief="flat", cursor="hand2", font=("Microsoft YaHei UI", 9, "bold"),
            width=14, padx=8, pady=5,
        )
        self.btn_apply.pack(side=tk.LEFT)
        self.btn_reset = ttk.Button(buttons, text="恢复出厂", command=self.on_reset,
                                    width=10, padding=(8, 5))
        self.btn_reset.pack(side=tk.LEFT, padx=8)
        self.btn_reload = ttk.Button(buttons, text="刷新列表", command=self.reload,
                                     width=10, padding=(8, 5))
        self.btn_reload.pack(side=tk.LEFT)

        self.status_var = tk.StringVar(value="选网卡 → 点“随机” → 应用")
        self.status_label = tk.Label(
            self.frame, textvariable=self.status_var, anchor="w", justify="left",
            fg=COLOR_IDLE, wraplength=380,
        )
        self.status_label.pack(fill=tk.X, padx=10, pady=(4, 2))

        admin_hint = "需要管理员权限，点“应用”会自动弹 UAC。" if not is_admin() else "当前已是管理员，可直接修改。"
        tk.Label(
            self.frame, text=admin_hint + "\nMAC 变了以后，回左边重新登录。",
            fg=COLOR_IDLE, justify="left", anchor="w",
        ).pack(fill=tk.X, padx=10, pady=(0, 10))

    # ---- 数据
    @property
    def busy(self):
        return self._busy

    def reload(self):
        self.adapters = list_adapters()
        self.combo.config(values=[f'{a["name"]} — {a["desc"]}' for a in self.adapters])
        if not self.adapters:
            self.current_var.set("--")
            self.desc_var.set("没有找到可修改的网卡")
            return
        preferred = str(self.config.get("mac_adapter", ""))
        index = next((i for i, a in enumerate(self.adapters) if a["name"] == preferred), 0)
        self.combo.current(index)
        self._on_select()

    def _selected(self):
        index = self.combo.current()
        if 0 <= index < len(self.adapters):
            return self.adapters[index]
        return None

    def _on_select(self):
        adapter = self._selected()
        if not adapter:
            return
        self.desc_var.set(adapter["desc"])
        mac = adapter["mac"]
        self.current_var.set(
            ".".join(mac[i:i + 2] for i in range(0, 12, 2)) if len(mac) == 12 else "--")
        self.roll()

    def roll(self):
        self.var_mac.set(random_mac())

    def set_status(self, text, color=COLOR_IDLE):
        self.status_var.set(text)
        self.status_label.config(fg=color)

    # ---- 线程调度
    def _set_busy(self, busy):
        self._busy = busy
        state = tk.DISABLED if busy else tk.NORMAL
        for button in (self.btn_apply, self.btn_reset):
            button.config(state=state)
        self.frame.config(cursor="watch" if busy else "")

    def _run(self, func, done):
        self._set_busy(True)

        def worker():
            try:
                self._queue.put((done, True, func()))
            except Exception as exc:
                self._queue.put((done, False, exc))

        threading.Thread(target=worker, daemon=True).start()

    def _drain(self):
        while True:
            try:
                done, ok, payload = self._queue.get_nowait()
            except queue.Empty:
                break
            self._set_busy(False)
            done(ok, payload)
        self.frame.after(100, self._drain)

    # ---- 应用 / 恢复
    def on_apply(self):
        if self._busy:
            return
        adapter = self._selected()
        if not adapter:
            messagebox.showwarning("没有网卡", "先选一块网卡。", parent=self.frame)
            return
        try:
            mac = normalize_mac(self.var_mac.get())
        except ValueError as exc:
            messagebox.showerror("MAC 格式不对", str(exc), parent=self.frame)
            return

        if not is_admin():
            if not messagebox.askyesno(
                "需要管理员权限",
                "改 MAC 要管理员权限。\n\n点“是”会用管理员身份重新打开本程序，"
                f"并直接把「{adapter['name']}」改成\n{mac}\n\n继续吗？",
                parent=self.frame,
            ):
                return
            if elevate("--apply-mac", adapter["key"], mac):
                self.app.destroy()      # 交给提权后的窗口继续
            else:
                messagebox.showerror("提权失败", "没有拿到管理员权限，操作已取消。",
                                     parent=self.frame)
            return

        if not messagebox.askyesno(
            "确认修改",
            f'网卡：{adapter["name"]}\n新 MAC：{mac}\n\n网卡会重启一次，网络中断 3~5 秒。继续吗？',
            parent=self.frame,
        ):
            return
        self.apply(adapter, mac)

    def apply(self, adapter, mac):
        self.config["mac_adapter"] = adapter["name"]
        try:
            save_config(self.config)
        except OSError:
            pass
        self.set_status(f'正在改「{adapter["name"]}」，网卡重启中…')
        self._run(lambda: self._change(adapter, mac),
                  lambda ok, data: self._changed(ok, data, mac))

    def _change(self, adapter, mac):
        write_mac(adapter, mac)
        return restart_adapter(adapter)

    def _changed(self, ok, payload, expected):
        if not ok:
            self.set_status(f"修改失败：{payload}", COLOR_BAD)
            messagebox.showerror("修改失败", str(payload), parent=self.frame)
            return
        actual = payload or ""
        if actual == expected:
            self.set_status(f"已改好，当前 MAC：{actual}", COLOR_OK)
            self.app.log(f"MAC 已改为 {actual}")
        elif actual:
            self.set_status(f"网卡回报的 MAC 是 {actual}，驱动可能不接受这个值。", COLOR_BAD)
        else:
            self.set_status("没读到 MAC，点“刷新列表”看看。", COLOR_BAD)
        self.reload()

    def on_reset(self):
        if self._busy:
            return
        adapter = self._selected()
        if not adapter:
            return
        if not is_admin():
            messagebox.showwarning("需要管理员权限",
                                   "恢复出厂 MAC 也要管理员权限，重新打开程序时会请求。",
                                   parent=self.frame)
            return
        if not messagebox.askyesno(
            "恢复出厂 MAC",
            f'删掉「{adapter["name"]}」的 MAC 覆盖值，恢复网卡出厂 MAC？\n\n网卡会重启一次。',
            parent=self.frame,
        ):
            return
        self.set_status(f'正在恢复「{adapter["name"]}」的出厂 MAC…')
        self._run(lambda: self._reset(adapter), self._reset_done)

    def _reset(self, adapter):
        clear_mac(adapter)
        return restart_adapter(adapter)

    def _reset_done(self, ok, payload):
        if not ok:
            self.set_status(f"恢复失败：{payload}", COLOR_BAD)
            messagebox.showerror("恢复失败", str(payload), parent=self.frame)
            return
        self.set_status(f"已恢复出厂 MAC：{payload or '（刷新列表看看）'}", COLOR_OK)
        self.app.log("已恢复网卡出厂 MAC")
        self.reload()

    def apply_by_key(self, key, mac):
        """提权后的新进程用：按网卡 key 直接应用。"""
        adapter = next((a for a in list_adapters() if a["key"] == key), None)
        if not adapter:
            self.set_status("没找到要改的网卡，点“刷新列表”再试。", COLOR_BAD)
            return
        try:
            mac = normalize_mac(mac)
        except ValueError as exc:
            self.set_status(f"MAC 不合法：{exc}", COLOR_BAD)
            return
        self.reload()
        self.apply(adapter, mac)


class LoginWindow(tk.Tk):
    """主窗口：左边登录，右边改 MAC，下面日志。"""

    def __init__(self, config, pending=None):
        super().__init__()
        self.config_data = config
        self.portal = Portal(config.get("portal_ip", DEFAULT_PORTAL))
        self._results = queue.Queue()
        self._busy = False
        self.poll_seconds = self._clean_seconds(config.get("poll_seconds", DEFAULT_POLL))
        self._poll_job = None

        self._build()
        self.log("就绪。账号密码用 Windows 加密保存，下次双击「一键登录」即可。")
        self.after(120, self._drain)
        self.after(300, self.refresh)
        self._schedule_poll()
        if pending:
            self.after(700, lambda: self.mac_panel.apply_by_key(*pending))

    # ---- 布局
    def _build(self):
        self.title(f"校园网快速登录 v{VERSION}")
        self.geometry("980x640")
        self.minsize(900, 600)
        self.option_add("*Font", ("Microsoft YaHei UI", 9))
        try:
            ttk.Style(self).theme_use("vista")
        except tk.TclError:
            pass

        header = tk.Frame(self)
        header.pack(fill=tk.X, padx=16, pady=(12, 2))
        tk.Label(header, text="校园网快速登录",
                 font=("Microsoft YaHei UI", 14, "bold")).pack(side=tk.LEFT)
        tk.Label(header, text=f"Dr.COM · {self.portal.ip}",
                 fg=COLOR_IDLE).pack(side=tk.RIGHT, pady=(6, 0))

        self.status_var = tk.StringVar(value="● 正在检查网络状态…")
        self.status_label = tk.Label(
            self, textvariable=self.status_var, anchor="w", justify="left",
            fg=COLOR_IDLE, font=("Microsoft YaHei UI", 10),
        )
        self.status_label.pack(fill=tk.X, padx=18, pady=(0, 8))

        panes = tk.Frame(self)
        panes.pack(fill=tk.X, padx=14)
        panes.columnconfigure(0, weight=1, uniform="pane")
        panes.columnconfigure(1, weight=1, uniform="pane")

        left = ttk.LabelFrame(panes, text=" 校园网登录 ")
        left.grid(row=0, column=0, sticky="nsew", padx=(0, 8))
        right = ttk.LabelFrame(panes, text=" 网卡 MAC ")
        right.grid(row=0, column=1, sticky="nsew")

        self._build_login(left)
        self.mac_panel = MacPanel(right, self, self.config_data)

        log_frame = tk.Frame(self)
        log_frame.pack(fill=tk.BOTH, expand=True, padx=14, pady=(10, 12))
        self.log_text = tk.Text(log_frame, height=6, state=tk.DISABLED, relief="flat",
                                bg="#f6f6f6", fg="#333333", wrap="word")
        self.log_text.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        scroll = ttk.Scrollbar(log_frame, command=self.log_text.yview)
        scroll.pack(side=tk.RIGHT, fill=tk.Y)
        self.log_text.config(yscrollcommand=scroll.set)

        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.bind("<Return>", lambda _event: self.on_login())
        self._load()
        self._center()

    def _build_login(self, parent):
        form = tk.Frame(parent)
        form.pack(fill=tk.X, padx=10, pady=(10, 0))
        form.columnconfigure(1, weight=1)

        self.var_account = tk.StringVar()
        self.var_suffix = tk.StringVar()
        self.var_password = tk.StringVar()

        tk.Label(form, text="账号").grid(row=0, column=0, sticky="w", pady=4)
        self.entry_account = ttk.Entry(form, textvariable=self.var_account, width=15)
        self.entry_account.grid(row=0, column=1, sticky="we", padx=(6, 8), pady=4)
        tk.Label(form, text="后缀").grid(row=0, column=2, sticky="w", pady=4)
        ttk.Combobox(form, textvariable=self.var_suffix, width=6,
                     values=["", "@dx", "@lt", "@yd"]).grid(row=0, column=3, sticky="w",
                                                            padx=(4, 0), pady=4)

        tk.Label(form, text="密码").grid(row=1, column=0, sticky="w", pady=4)
        self.entry_password = ttk.Entry(form, textvariable=self.var_password, width=15, show="•")
        self.entry_password.grid(row=1, column=1, sticky="we", padx=(6, 8), pady=4)
        self.var_show = tk.BooleanVar(value=False)
        ttk.Checkbutton(form, text="显示", variable=self.var_show,
                        command=self._toggle_password).grid(row=1, column=2, columnspan=2,
                                                            sticky="w", pady=4)

        self.var_remember = tk.BooleanVar(value=bool(self.config_data.get("remember", True)))
        ttk.Checkbutton(parent, text="记住密码（Windows 加密保存）", variable=self.var_remember,
                        command=self._save).pack(fill=tk.X, padx=10, pady=(8, 4))

        buttons = tk.Frame(parent)
        buttons.pack(fill=tk.X, padx=10, pady=(4, 6))
        self.btn_login = tk.Button(
            buttons, text="登  录", command=self.on_login, bg=COLOR_OK, fg="white",
            activebackground="#166b2e", activeforeground="white", relief="flat",
            cursor="hand2", font=("Microsoft YaHei UI", 9, "bold"),
            width=8, padx=8, pady=5,
        )
        self.btn_login.pack(side=tk.LEFT)
        self.btn_logout = ttk.Button(buttons, text="注销", command=self.on_logout,
                                     width=8, padding=(8, 5))
        self.btn_logout.pack(side=tk.LEFT, padx=8)
        self.btn_refresh = ttk.Button(buttons, text="刷新", command=self.refresh,
                                      width=8, padding=(8, 5))
        self.btn_refresh.pack(side=tk.LEFT)

        poll_row = tk.Frame(parent)
        poll_row.pack(fill=tk.X, padx=10, pady=(0, 6))
        tk.Label(poll_row, text="自动刷新").pack(side=tk.LEFT)
        self.var_poll = tk.StringVar(value=str(self.poll_seconds))
        self.poll_box = ttk.Combobox(poll_row, textvariable=self.var_poll, width=5,
                                     values=POLL_CHOICES, justify="center")
        self.poll_box.pack(side=tk.LEFT, padx=(6, 0))
        self.poll_box.bind("<<ComboboxSelected>>", self._on_poll_changed)
        self.poll_box.bind("<Return>", self._on_poll_changed)
        self.poll_box.bind("<FocusOut>", self._on_poll_changed)
        tk.Label(poll_row, text="秒（0 = 关闭）", fg=COLOR_IDLE).pack(side=tk.LEFT, padx=(6, 0))

        self.var_autostart = tk.BooleanVar(value=autostart_installed())
        ttk.Checkbutton(parent, text="开机自动登录，断线重连", variable=self.var_autostart,
                        command=self._toggle_autostart).pack(fill=tk.X, padx=10, pady=(0, 10))

    def _center(self):
        self.update_idletasks()
        width, height = self.winfo_width(), self.winfo_height()
        x = max(0, (self.winfo_screenwidth() - width) // 2)
        y = max(0, (self.winfo_screenheight() - height) // 3)
        self.geometry(f"+{x}+{y}")

    # ---- 表单读写
    def _load(self):
        self.var_account.set(self.config_data.get("account", ""))
        self.var_suffix.set(self.config_data.get("suffix", ""))
        self.var_password.set(self.config_data.get("password", ""))
        target = self.entry_password if self.var_password.get() else self.entry_account
        target.focus_set()

    def _save(self):
        self.config_data.update(
            account=self.var_account.get().strip(),
            suffix=self.var_suffix.get().strip(),
            password=self.var_password.get(),
            remember=bool(self.var_remember.get()),
        )
        try:
            save_config(self.config_data)
        except OSError as exc:
            self.log(f"配置保存失败：{exc}")

    def _toggle_password(self):
        self.entry_password.config(show="" if self.var_show.get() else "•")

    def _toggle_autostart(self):
        try:
            if self.var_autostart.get():
                self.log("已开启开机自动登录：" + install_autostart())
            else:
                remove_autostart()
                self.log("已关闭开机自动登录。")
            self._save()
        except OSError as exc:
            self.var_autostart.set(not self.var_autostart.get())
            messagebox.showerror("设置失败", f"无法修改开机启动项：\n{exc}")

    # ---- 状态与日志
    def log(self, message):
        self.log_text.config(state=tk.NORMAL)
        self.log_text.insert(tk.END, time.strftime("%H:%M:%S") + "  " + message + "\n")
        lines = int(self.log_text.index("end-1c").split(".")[0])
        if lines > 300:
            self.log_text.delete("1.0", f"{lines - 300}.0")
        self.log_text.see(tk.END)
        self.log_text.config(state=tk.DISABLED)
        write_log(message)

    def set_status(self, text, color):
        self.status_var.set(text)
        self.status_label.config(fg=color)

    def _set_busy(self, busy):
        self._busy = busy
        state = tk.DISABLED if busy else tk.NORMAL
        for button in (self.btn_login, self.btn_logout, self.btn_refresh):
            button.config(state=state)
        self.config(cursor="watch" if busy else "")

    def _fail(self, title, detail):
        self.set_status("● " + title, COLOR_BAD)
        self.log(f"{title}：{detail}")
        messagebox.showerror(title, str(detail))

    # ---- 后台任务调度
    def _run(self, func, done):
        self._set_busy(True)

        def worker():
            try:
                result = func()
            except Exception as exc:
                self._results.put((done, False, exc))
            else:
                self._results.put((done, True, result))

        threading.Thread(target=worker, daemon=True).start()

    def _drain(self):
        while True:
            try:
                done, ok, payload = self._results.get_nowait()
            except queue.Empty:
                break
            self._set_busy(False)
            done(ok, payload)
        self.after(120, self._drain)

    # ---- 登录 / 注销
    def on_login(self):
        if self._busy:
            return
        self._save()
        account = account_with_suffix(self.config_data)
        password = self.var_password.get()
        if not account or not password:
            messagebox.showwarning("信息不完整", "请先填写账号和密码。")
            return
        self.log(f"正在登录 {account} …")

        def checked(ok, info):
            if not ok:
                self._fail("无法连接认证服务器", info)
                return
            current = account_of(info) if is_online(info) else ""
            if current and account.split("@")[0] in current:
                self.log(f"当前已经在线：{current}")
                self.refresh()
                return
            if current and not messagebox.askyesno(
                "切换账号",
                f"当前在线的账号是：\n{current}\n\n要先注销它，再用 {account} 登录吗？",
            ):
                return
            if current:
                self._run(lambda: self._switch_and_login(account, password), self._logged_in)
            else:
                self._run(lambda: login_message(self.portal.login(account, password)), self._logged_in)

        self._run(self.portal.status, checked)

    def _switch_and_login(self, account, password):
        self.portal.logout()
        time.sleep(1.0)
        return login_message(self.portal.login(account, password))

    def _logged_in(self, ok, payload):
        if not ok:
            self._fail("登录失败", payload)
            return
        succeeded, message = payload
        if succeeded:
            self.set_status("● " + message, COLOR_OK)
            self.log(message)
        else:
            self._fail("登录失败", message)
        self.refresh()

    def on_logout(self):
        if self._busy:
            return
        if not messagebox.askyesno("注销", "确定要注销当前账号吗？"):
            return
        pause_autoreconnect()

        def work():
            response = self.portal.logout()
            if str(response.get("result")).lower() in ("1", "ok"):
                return True, "已注销"
            return False, login_message(response)[1]

        self._run(work, self._logged_out)

    def _logged_out(self, ok, payload):
        if not ok:
            self._fail("注销失败", payload)
            return
        succeeded, message = payload
        self.log(message)
        if not succeeded:
            messagebox.showwarning("注销", message)
        self.refresh()

    def refresh(self):
        if self._busy:
            return
        self._run(self.portal.status, self._show_status)

    def _show_status(self, ok, info):
        if not ok:
            self.set_status("● 无法连接认证服务器", COLOR_BAD)
            self.log(f"状态查询失败：{info}")
            return
        text, online = status_text(info)
        self.set_status(("● " if online else "○ ") + text, COLOR_OK if online else COLOR_IDLE)

    @staticmethod
    def _clean_seconds(value):
        try:
            seconds = int(value)
        except (TypeError, ValueError):
            seconds = DEFAULT_POLL
        return max(0, min(seconds, 3600))

    def _on_poll_changed(self, _event=None):
        text = self.var_poll.get().strip()
        try:
            seconds = int(text)
        except ValueError:
            seconds = self.poll_seconds
        seconds = max(0, min(seconds, 3600))
        self.var_poll.set(str(seconds))
        if seconds == self.poll_seconds:
            return
        self.poll_seconds = seconds
        self.config_data["poll_seconds"] = seconds
        try:
            save_config(self.config_data)
        except OSError:
            pass
        self.log("自动刷新：" + ("关闭" if seconds == 0 else f"每 {seconds} 秒"))
        self._schedule_poll()

    def _schedule_poll(self):
        if self._poll_job:
            self.after_cancel(self._poll_job)
            self._poll_job = None
        if self.poll_seconds > 0:
            self._poll_job = self.after(self.poll_seconds * 1000, self._poll)

    def _poll(self):
        if not self._busy:
            self.refresh()
        self._schedule_poll()

    def _on_close(self):
        if self.mac_panel.busy:
            if not messagebox.askyesno("正在改 MAC",
                                       "网卡正在重启，现在关掉可能停在中途。仍要关闭吗？"):
                return
        self._save()
        self.destroy()


class Toast:
    """右下角提示条，一键登录 / 注销的结果都用它显示。"""

    def __init__(self):
        enable_dpi()
        self.root = tk.Tk()
        self.root.withdraw()
        self.window = tk.Toplevel(self.root)
        self.window.overrideredirect(True)
        self.window.attributes("-topmost", True)
        self.window.configure(bg="#202020")
        self.label = tk.Label(
            self.window, text="", fg="white", bg="#202020",
            font=("Microsoft YaHei UI", 10), padx=20, pady=16,
            wraplength=320, justify="left", anchor="w",
        )
        self.label.pack(fill=tk.BOTH, expand=True)

    def show(self, text, ok=True):
        self.label.config(text=("✔ " if ok else "✖ ") + text,
                          fg="#7ee787" if ok else "#ff7b72")
        self.window.update_idletasks()
        height = max(64, self.label.winfo_reqheight() + 8)
        x = self.root.winfo_screenwidth() - 360 - 30
        y = self.root.winfo_screenheight() - height - 90
        self.window.geometry(f"360x{height}+{x}+{y}")

    def run(self, close_after=None):
        if close_after:
            self.root.after(close_after, self.root.destroy)
        self.root.mainloop()

    def close(self):
        self.root.destroy()


def show_toast(message, ok=True, duration=2600):
    toast = Toast()
    toast.show(message, ok)
    toast.run(duration)


# ============================================================ 运行模式

def run_gui(config, pending=None):
    enable_dpi()
    LoginWindow(config, pending).mainloop()
    return 0


def run_quick(config):
    """静默登录一次，结果弹个提示条。没有保存账号时退回到主窗口。"""
    account = account_with_suffix(config)
    password = config.get("password", "")
    if not account or not password:
        return run_gui(config)

    toast = Toast()
    toast.show("正在登录校园网…")
    box = queue.Queue()

    def work():
        try:
            box.put(login_once(Portal(config.get("portal_ip", DEFAULT_PORTAL)), account, password))
        except PortalError as exc:
            box.put((False, str(exc)))

    threading.Thread(target=work, daemon=True).start()

    def poll():
        try:
            ok, message = box.get_nowait()
        except queue.Empty:
            toast.root.after(100, poll)
            return
        toast.show(message, ok)
        write_log(("一键登录：" if ok else "一键登录失败：") + message)
        toast.root.after(3000 if ok else 5000, toast.close)

    toast.root.after(100, poll)
    toast.run()
    return 0


def run_logout(config):
    """静默注销，同时暂停后台重连一会儿。"""
    pause_autoreconnect()
    try:
        response = Portal(config.get("portal_ip", DEFAULT_PORTAL)).logout()
    except PortalError as exc:
        write_log(f"注销失败：{exc}")
        show_toast(f"注销失败：{exc}", ok=False, duration=5000)
        return 1
    if str(response.get("result")).lower() in ("1", "ok"):
        write_log("注销成功")
        show_toast("已注销")
        return 0
    message = login_message(response)[1]
    write_log("注销失败：" + message)
    show_toast("注销失败（可能本来就不在线）", ok=False, duration=5000)
    return 1


def run_watch(config):
    """后台常驻：断线就自动登录，开机自启跑的就是这个。"""
    account = account_with_suffix(config)
    password = config.get("password", "")
    if not account or not password:
        write_log("未保存账号密码，自动重连未启动")
        return 1

    kernel32 = ctypes.windll.kernel32
    guard = kernel32.CreateMutexW(None, False, "Local\\CampusLoginWatcher")
    if guard and kernel32.GetLastError() == 183:  # ERROR_ALREADY_EXISTS
        kernel32.CloseHandle(guard)
        return 0

    portal = Portal(config.get("portal_ip", DEFAULT_PORTAL))
    write_log(f"自动重连已启动：{account}")
    stage = None
    while True:
        try:
            info = portal.status()
            if is_online(info):
                if stage != "online":
                    write_log("状态：" + status_text(info)[0])
                    stage = "online"
            elif autoreconnect_paused():
                if stage != "paused":
                    write_log("用户手动注销，自动重连暂停中")
                    stage = "paused"
            else:
                ok, message = login_once(portal, account, password)
                if ok:
                    write_log("自动登录成功：" + message)
                    stage = "online"
                elif message.startswith("当前在线的是"):
                    if stage != "other":
                        write_log("当前在线的是其它账号：" + message)
                        stage = "other"
                else:
                    write_log("自动登录失败：" + message)
                    stage = "offline"
        except Exception as exc:
            if stage != "error":
                write_log(f"自动重连异常：{exc}")
                stage = "error"
        time.sleep(WATCH_INTERVAL)


def main(argv=None):
    parser = argparse.ArgumentParser(description="校园网快速登录")
    parser.add_argument("--quick", action="store_true", help="用保存的账号密码静默登录")
    parser.add_argument("--watch", action="store_true", help="后台常驻，断线自动重连")
    parser.add_argument("--logout", action="store_true", help="静默注销")
    parser.add_argument("--apply-mac", nargs=2, metavar=("KEY", "MAC"),
                        help=argparse.SUPPRESS)
    args = parser.parse_args(argv)

    config = load_config()
    if args.quick:
        return run_quick(config)
    if args.watch:
        return run_watch(config)
    if args.logout:
        return run_logout(config)
    if args.apply_mac:
        return run_gui(config, pending=args.apply_mac)
    return run_gui(config)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
