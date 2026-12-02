# 校园网快速登录

[![Release](https://img.shields.io/github/v/release/OnodyeX/campus-login)](https://github.com/OnodyeX/campus-login/releases/latest)
[![License](https://img.shields.io/github/license/OnodyeX/campus-login)](LICENSE)

不用再打开浏览器输账号密码：双击一下，右下角弹个提示就登录好了。
顺手还能改网卡 MAC（比设备管理器里点来点去快得多）。

> 📱 手机版：[campus-login-android](https://github.com/OnodyeX/campus-login-android)（Android 7.0+，APK 直装）

## 下载

不想装 Python 的话，直接下打包好的单文件版：

**[CampusLogin-v1.1.0.exe](https://github.com/OnodyeX/campus-login/releases/latest)**（Windows 10/11 64 位，免安装，12 MB）

> exe 没有代码签名，Windows 可能提示“已保护你的电脑”，点“更多信息 → 仍要运行”即可。
> 第一次启动会解压到临时目录，慢 1~2 秒属正常。

![窗口预览](预览.png)

> 截图里的账号是示例，用本地假认证服务器拍的，不含任何真实账号信息。

## 文件

| 文件 | 作用 |
| --- | --- |
| **一键登录.vbs** | 平时双击这个：静默登录 + 右下角提示，不弹浏览器、不弹黑框 |
| **打开登录窗口.vbs** | 第一次用 / 要改账号密码时双击这个 |
| 一键注销.vbs | 想主动下线时双击（之后 3 分钟内不会自动重连） |
| 打包成exe.bat | 一键打包成 `校园网登录.exe`（不装 Python 也能用） |
| campus_login.pyw | 全部源码，一个文件（协议 + 加密存储 + 界面 + 后台重连） |
| LICENSE | MIT 许可证 |
| README.md | 本说明 |

## 第一次使用

1. 双击 `打开登录窗口.vbs`，弹出小窗口。
2. 填**账号**（手机号 / 学号）、**密码**；**后缀**一般留空（校园用户）。
   如果提示“账号或密码不正确”，再按学校要求试 `@dx`（电信）、`@lt`（联通）、`@yd`（移动）。
3. 点 **登录**。成功后状态栏会显示在线账号、本次流量、在线时长。
4. 以后直接双击 `一键登录.vbs` 就行。

### 放到桌面

右键 `一键登录.vbs` → **发送到** → **桌面快捷方式**，把快捷方式改名叫「校园网」即可。

### 开机自动登录

在登录窗口里勾选 **「开机自动登录，断线后自动重连」**，程序会在
`%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup` 放一个启动项
（`校园网自动登录.vbs`），登录 Windows 后在后台静默运行，断网 / 睡眠唤醒后自动重连。
取消勾选就会删掉这个启动项。

## 窗口里有什么

一页两栏，左边登录、右边改 MAC，下面日志：

- **状态**：● 在线 / ○ 未登录，以及当前账号、本次流量、在线时长（每 20 秒自动刷新）
- **登录**：已在线且是同一个账号 → 直接提示“已经在线”；在线的是别的账号 → 询问是否切换
- **注销**：注销当前账号（后台自动重连暂停 3 分钟，免得刚注销又被登回去）
- **刷新**：立刻查一次状态
- **自动刷新**：可调间隔（0 / 5 / 10 / 20 / 30 / 60 秒，也能直接填数字；0 = 关闭），默认 20 秒，设置会记住
- **改 MAC**（右栏）：选网卡、随机/手填 MAC、应用并重启网卡，见下文
- **日志**：所有动作都记在窗口下方，同时写进 `%APPDATA%\CampusLogin\log.txt`

## 改 MAC

右栏直接就能改，不用另开窗口：

- 选网卡 → 点「随机」或手填 → 「应用并重启网卡」，全程 3~5 秒；
- 「恢复出厂」= 删掉覆盖值，回到网卡原本的 MAC；
- 「刷新列表」重新枚举网卡。

改 MAC 要写注册表 + 重启网卡，**必须管理员权限**。没提权时会问你一句，点「是」后
程序会以管理员身份重新打开（走 UAC），并**直接应用这次修改**，不用再点第二遍。

实现方式和 MacManager 那类工具一样：写网卡驱动的 `NetworkAddress`，
再用 `netsh` 把网卡禁用/启用一次让新 MAC 生效（`netsh` 比 PowerShell 的
`Set-NetAdapter` 快不少，这也是“Windows 自带方式慢”的原因）。

两个注意点：

- 网卡会短暂断开，如果你改的正是当前上网用的那块，网络会断 3~5 秒；
- MAC 变了以后，之前那次校园网登录会失效，回左边点「登录」重新认证即可。

## 原理

学校用的是 Dr.COM（哆点）ePortal 认证。门户页面 `a79.htm` 的 JS 会向网关自己的接口
发 JSONP 请求，本工具直接照抄这些请求（字段名、顺序都一致）：

| 接口 | 作用 |
| --- | --- |
| `GET http://10.200.251.3/drcom/chkstatus` | 查本机是否在线、流量、时长 |
| `GET http://10.200.251.3/drcom/login?DDDDD=账号&upass=密码&…` | 登录 |
| `GET http://10.200.251.3/drcom/logout` | 注销 |

一个坑：网关对**参数顺序**很敏感，`callback` 必须排第一，业务字段按 `DDDDD、upass、0MKKey…`
的顺序，否则会返回 404 / 203。源码里已经按这个顺序拼参数了。

## 常见提示

| 提示 | 含义 / 处理 |
| --- | --- |
| 本机 IP 已在线（可能正用其它账号） | 这个 IP 已被别的账号登录，先「注销」再登录，或点登录后确认切换 |
| 账号或密码不正确 | 密码错，或运营商后缀不对（换 @dx / @lt / @yd 再试） |
| 该账号正在使用中 | 同一账号在别的设备上登录着，先在那边下线 |
| 无法连接认证服务器 | 不是校园网环境，或认证服务器地址变了（见下） |
| 登录失败：系统繁忙 | 网关忙，等半分钟再点一次 |

## 配置与日志

- 配置：`%APPDATA%\CampusLogin\config.json`
  密码用 Windows 自带的 DPAPI 加密（只有本机、本用户能解开），拷到别的电脑上也用不了。
- 日志：`%APPDATA%\CampusLogin\log.txt`
- 认证服务器地址默认 `10.200.251.3`，学校换了就改 `config.json` 里的 `portal_ip`。

## 源码

`campus_login.pyw` 一个文件，按顺序分了八段，从上往下读即可：

```python
# 1. 路径与常量          AppData 目录、启动项路径、超时/间隔
# 2. 配置与密码          load_config / save_config / protect / unprotect（DPAPI）
# 3. 认证协议            Portal.status / login / logout，参数顺序的处理
# 4. 开机自启 / 暂停     install_autostart、pause_autoreconnect
# 5. 网卡 MAC            list_adapters、write_mac、restart_adapter、提权
# 6. 界面                LoginWindow（一页两栏）、MacPanel（改 MAC 那一栏）
# 7. 提示条              Toast / show_toast
# 8. 运行模式            run_gui / run_quick / run_logout / run_watch / main
```

运行环境：Windows + Python 3（`pythonw.exe` 在 PATH 里就行，安装 Python 时勾选
"Add Python to PATH" 即可）。**不需要任何第三方库**，只用标准库
`urllib` / `tkinter` / `ctypes`，所以不需要虚拟环境，拷到别的电脑也能直接跑。

命令行用法：

```bat
pythonw campus_login.pyw           :: 打开窗口
pythonw campus_login.pyw --quick   :: 静默登录一次（一键登录.vbs 用这个）
pythonw campus_login.pyw --watch   :: 后台常驻自动重连（开机自启用这个）
pythonw campus_login.pyw --logout  :: 静默注销
```

## 打包成 exe（可选）

不想装 Python 的电脑也能用的话，双击 **`打包成exe.bat`** 就行，脚本会：

1. 检查 Python 和 PyInstaller（第一次会自动 `pip install pyinstaller`）；
2. 打包成单文件 exe，输出到 **桌面**：`校园网登录.exe`（约 12 MB）。

想手动来一遍，等价于在 `campus_login` 目录执行：

```bat
python -m PyInstaller --onefile --noconsole --name "校园网登录" campus_login.pyw
```

几个要点：

- **exe 别放在权限受限的目录里运行**（比如被安全软件/沙箱打了“低完整性”标记的文件夹），
  否则单文件 exe 解压临时文件时会被拦，弹出“无法创建临时文件”。
  桌面、`D:\CampusLogin`、U 盘这些普通目录都没问题。
- 单文件 exe 每次启动会先解压到临时目录，所以第一下会慢 1~2 秒；
  想要启动更快、也少被杀软误报，可以把 `--onefile` 换成 `--onedir`，
  会生成一个文件夹，双击里面的 `校园网登录.exe` 即可。
- 打包版勾选“开机自动登录”后，启动项指向的是 **exe 自己**，
  所以之后别删它、也别随便挪位置，挪了要在窗口里取消再重新勾选。
- 想换图标加 `--icon 你的图标.ico`。
- 打包只是把 Python 解释器 + 脚本捆在一起，**不会**改程序逻辑，配置还是存在
  `%APPDATA%\CampusLogin`，账号密码照样是 DPAPI 加密的。

## 许可证

本项目使用 [MIT License](LICENSE)：可以自由使用、修改、分发，也可以商用，
只要保留版权声明即可。想改成 GPL-3.0 之类的也只需要换掉 `LICENSE` 文件。

> 打包工具 PyInstaller 本身是 GPL + 例外条款（允许打包闭源程序），
> 只用于生成 exe，不影响本项目的 MIT 许可。

## 免责声明

- 本项目只是把校园网门户本来就在用的认证接口（Dr.COM ePortal）封装成桌面程序，
  与 Dr.COM、学校网络中心无任何关系，也未获其授权；
- 仅供**在本人设备上**连接校园网使用，请遵守学校的网络管理规定；
- 修改 MAC 地址仅用于更换网卡、隐私等正常用途，不要用来绕过计费或限制；
- 使用本程序造成的任何后果由使用者自行承担。

