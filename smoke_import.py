# -*- coding: utf-8 -*-
"""导入期冒烟测试：不装手机、不连 Telegram，直接在 CPython 里 exec 每个 .plugin，
只验证「模块能不能被导入」这一件事——这一层挂了，插件页就是红字，其余功能全都谈不上。

做法：用 sys.modules 注入一整套假模块（android.* / java / java.util /
org.telegram.messenger / base_plugin / client_utils / android_utils / ui.*），
然后 exec 插件源码，捕获导入期异常。

关键点：假 java 模块**按 Chaquopy 的真实语义**实现动态代理
（chaquopy `product/runtime/src/main/python/java/proxy.pxi:9-13`）：

    class ProxyClass(JavaClass):
        def __new__(metacls, cls_name, bases, cls_dict):
            if cls_name == PROXY_BASE_NAME:            # "_chaquopy_proxy"
                return type.__new__(metacls, cls_name, bases, cls_dict)
            if not (bases and bases[0].__name__ == PROXY_BASE_NAME):
                raise TypeError(f"{metacls.proxy_func} must be used first in class bases")

    并且假的 `client_utils.NotificationCenterDelegate` 也照 SDK 原样写成
    `class NotificationCenterDelegate(dynamic_proxy(NotificationCenter.NotificationCenterDelegate))`
    —— 于是「再继承 NotificationCenterDelegate」在假环境里会抛**和真机一模一样**的
    `TypeError: dynamic_proxy must be used first in class bases`。这就是本脚本的价值：
    它能复现那次真机崩溃，而不是把这类错误放过去。

边界（如实写清）：
  * 只验证模块级导入（顶层语句 + 类体 + 装饰器 + 注解求值），**不执行**菜单点击、设置页、
    网络、播放等运行时路径；
  * 假模块只提供插件用到的那部分符号，签名按官方源码抄，行为不保证与真机一致；
  * 因此「绿」= 不会再出现导入期崩溃，不等于功能在真机上正确。

用法：
    python smoke_import.py                 # 冒烟 plugins/**/*.plugin
    python smoke_import.py a.plugin        # 冒烟指定文件（用来复现红）
退出码：0 全部导入成功；1 有插件导入期异常；2 参数/IO 错。
"""

from __future__ import annotations

import sys
import traceback
import types
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any, Dict, List, Optional

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

REPO_ROOT = Path(__file__).resolve().parent
PLUGINS_DIR = REPO_ROOT / "plugins"

# ---------------------------------------------------------------- Chaquopy 代理语义
PROXY_BASE_NAME = "_chaquopy_proxy"


class ProxyClass(type):
    """复刻 chaquopy 的 ProxyClass（proxy.pxi:7-13）：代理基类必须出现在 bases[0]。"""

    proxy_func = "dynamic_proxy"

    def __new__(metacls, cls_name, bases, cls_dict, **kwargs):
        if cls_name == PROXY_BASE_NAME:
            return type.__new__(metacls, cls_name, bases, cls_dict)
        if not (bases and bases[0].__name__ == PROXY_BASE_NAME):
            raise TypeError(
                f"{getattr(metacls, 'proxy_func', 'dynamic_proxy')} must be used first in class bases"
            )
        return type.__new__(metacls, cls_name, bases, cls_dict)


class StaticProxyClass(ProxyClass):
    proxy_func = "static_proxy"


def _proxy_base(metacls: type, iface: Any) -> type:
    return metacls(PROXY_BASE_NAME, (), {"__iface__": iface})


# ------------------------------------------------------------------ 假 Java 世界
class _FakeRandom:
    def __init__(self, *_args, **_kwargs):
        pass

    def nextInt(self, *args):
        return 12345


class _FakeAudioManager:
    STREAM_MUSIC = 3

    def getStreamVolume(self, _stream):
        return 10

    def setStreamVolume(self, *_args):
        return None


class _FakeContext:
    AUDIO_SERVICE = "audio"


class _FakeLayoutParams:
    def __init__(self, width=-2, height=-2):
        self.width = width
        self.height = height
        self.gravity = 0

    def setMargins(self, *_args):
        return None


class _FakeView:
    class OnClickListener:
        pass

    class OnLongClickListener:
        pass

    class OnTouchListener:
        pass

    def __init__(self, *_args, **_kwargs):
        pass

    def setOnTouchListener(self, _listener):
        return None

    def setOnClickListener(self, _listener):
        return None

    def setLayoutParams(self, _params):
        return None

    def setVisibility(self, _v):
        return None


class _FakeTextView(_FakeView):
    def setText(self, _text):
        return None

    def setTextColor(self, _color):
        return None

    def setTextSize(self, _size):
        return None

    def setShadowLayer(self, *_args):
        return None


class _FakeFrameLayout(_FakeView):
    LayoutParams = _FakeLayoutParams

    def addView(self, *_args, **_kwargs):
        return None

    def removeAllViews(self):
        return None


class _FakeVideoView(_FakeView):
    def setVideoPath(self, _path):
        return None

    def start(self):
        return None

    def stopPlayback(self):
        return None

    def getDuration(self):
        return 0

    def getCurrentPosition(self):
        return 0

    def seekTo(self, _ms):
        return None


class _FakeNotificationCenter:
    mediaDidLoad = 1000

    @staticmethod
    def getInstance(account=0):
        return _FakeNCInstance(account)

    class NotificationCenterDelegate:
        pass


class _FakeNCInstance:
    def __init__(self, account):
        self.account = account

    def addObserver(self, *_args):
        return None

    def removeObserver(self, *_args):
        return None

    def postNotificationName(self, *_args):
        return None


class _FakeFileLoader:
    @staticmethod
    def getInstance(account=0):
        return _FakeFileLoader()

    def getPathToMessage(self, _message):
        return Path("/nonexistent/fake.mp4")

    def loadFile(self, *_args):
        return None


class _FakeDialogObject:
    @staticmethod
    def isChatDialog(_dialog_id):
        return True


class _FakeMessagesController:
    def getDialogs(self, _folder_id=0):
        return []


class _FakeMediaDataController:
    def loadMedia(self, *args):
        return None


# ---------------------------------------------------------------- 假 SDK 世界
class HookStrategy(Enum):
    DEFAULT = "default"
    MODIFY = "modify"
    CANCEL = "cancel"


class MenuItemType(Enum):
    MESSAGE_CONTEXT_MENU = 1
    DRAWER_MENU = 2
    MAIN_MENU = 3
    CHAT_ACTION_MENU = 4
    PROFILE_ACTION_MENU = 5


@dataclass
class HookResult:
    strategy: HookStrategy = HookStrategy.DEFAULT
    params: Dict[str, Any] = field(default_factory=dict)

    def __init__(self, strategy=None, **kwargs):
        self.strategy = strategy if strategy is not None else HookStrategy.DEFAULT
        self.params = dict(kwargs)


@dataclass
class MenuItemData:
    menu_type: MenuItemType
    text: str
    on_click: Any
    item_id: Optional[str] = None
    icon: Optional[str] = None
    subtext: Optional[str] = None
    condition: Optional[str] = None
    priority: int = 0
    on_long_click: Any = None


class _FakeLogger:
    def verbose(self, *_a, **_k):
        pass

    def debug(self, *_a, **_k):
        pass

    def info(self, *_a, **_k):
        pass

    def warning(self, *_a, **_k):
        pass

    def error(self, *_a, **_k):
        pass

    def exception(self, *_a, **_k):
        pass


class BasePlugin:
    def __init__(self):
        self._settings: Dict[str, Any] = {}
        self.logger = _FakeLogger()
        self.id = "fake"
        self.error_message = None

    def get_setting(self, key, default=None):
        return self._settings.get(key, default)

    def set_setting(self, key, value, reload_settings=False):
        self._settings[key] = value

    def add_menu_item(self, data):
        return getattr(data, "item_id", None) or "fake_item"

    def remove_menu_item(self, item_id):
        return True

    def create_settings(self) -> List[Any]:
        return []

    def on_plugin_load(self):
        pass

    def on_plugin_unload(self):
        pass


# ui.settings：字段表照抄 SDK（ui_settings.py），写错关键字同样会 TypeError
@dataclass
class Switch:
    key: str
    text: str
    default: bool
    subtext: str = None
    icon: str = None
    on_change: Any = None
    on_long_click: Any = None
    link_alias: str = None


@dataclass
class Selector:
    key: str
    text: str
    default: int
    items: List[str]
    icon: str = None
    on_change: Any = None
    on_long_click: Any = None
    link_alias: str = None


@dataclass
class Input:
    key: str
    text: str
    default: str = ""
    subtext: str = None
    icon: str = None
    on_change: Any = None
    on_long_click: Any = None
    link_alias: str = None


@dataclass
class Text:
    text: str
    subtext: str = None
    icon: str = None
    accent: bool = False
    red: bool = False
    on_click: Any = None
    create_sub_fragment: Any = None
    on_long_click: Any = None
    link_alias: str = None


@dataclass
class Header:
    text: str


@dataclass
class Divider:
    text: str = None


@dataclass
class EditText:
    key: str
    hint: str
    default: str = ""
    multiline: bool = False
    max_length: int = 256
    mask: str = None
    on_change: Any = None


class BulletinHelper:
    @classmethod
    def show_info(cls, *_a, **_k):
        pass

    @classmethod
    def show_error(cls, *_a, **_k):
        pass

    @classmethod
    def show_success(cls, *_a, **_k):
        pass


class AlertDialogBuilder:
    BUTTON_POSITIVE = -1
    BUTTON_NEGATIVE = -2
    BUTTON_NEUTRAL = -3

    def __init__(self, *_a, **_k):
        pass

    def _chain(self, *_a, **_k):
        return self

    set_title = set_message = set_view = _chain
    set_positive_button = set_negative_button = set_neutral_button = _chain
    set_on_dismiss_listener = set_on_cancel_listener = set_canceled_on_touch_outside = _chain
    set_cancelable = set_items = set_top_image = _chain
    create = show = _chain

    def dismiss(self):
        pass

    def get_dialog(self):
        return None


def _module(name: str, **attrs) -> types.ModuleType:
    mod = types.ModuleType(name)
    for key, value in attrs.items():
        setattr(mod, key, value)
    return mod


def install_fake_modules() -> None:
    """把假模块塞进 sys.modules（导入插件前调用一次）。"""
    java = _module(
        "java",
        dynamic_proxy=lambda iface: _proxy_base(ProxyClass, iface),
        static_proxy=lambda iface: _proxy_base(StaticProxyClass, iface),
        jarray=lambda _t: list,
    )
    java_util = _module("java.util", Random=_FakeRandom, ArrayList=list)

    android = _module("android")
    android.__path__ = []  # 让 android.* 成为包
    android_content = _module("android.content", Context=_FakeContext)
    android_media = _module("android.media", AudioManager=_FakeAudioManager)
    android_view = _module("android.view", View=_FakeView, Gravity=type("Gravity", (), {"TOP": 48, "LEFT": 3}))
    android_widget = _module(
        "android.widget",
        FrameLayout=_FakeFrameLayout,
        TextView=_FakeTextView,
        VideoView=_FakeVideoView,
    )

    org = _module("org")
    org.__path__ = []
    org_telegram = _module("org.telegram")
    org_telegram.__path__ = []
    org_telegram_messenger = _module(
        "org.telegram.messenger",
        NotificationCenter=_FakeNotificationCenter,
        FileLoader=_FakeFileLoader,
        DialogObject=_FakeDialogObject,
    )

    ui = _module("ui")
    ui.__path__ = []
    ui_alert = _module("ui.alert", AlertDialogBuilder=AlertDialogBuilder)
    ui_bulletin = _module("ui.bulletin", BulletinHelper=BulletinHelper)
    ui_settings = _module(
        "ui.settings",
        Switch=Switch,
        Selector=Selector,
        Input=Input,
        Text=Text,
        Header=Header,
        Divider=Divider,
        EditText=EditText,
    )

    android_utils = _module("android_utils", run_on_ui_thread=lambda fn, *a, **k: fn(*a, **k))

    base_plugin = _module(
        "base_plugin",
        BasePlugin=BasePlugin,
        MenuItemData=MenuItemData,
        MenuItemType=MenuItemType,
        HookResult=HookResult,
        HookStrategy=HookStrategy,
    )

    # 照 SDK 原样：NotificationCenterDelegate 是 dynamic_proxy 的子类（代理类），
    # 所以再继承它就会触发 ProxyClass 的 TypeError —— 这正是真机那次崩溃的机制。
    notification_center_delegate = type(
        "NotificationCenterDelegate",
        (java.dynamic_proxy(_FakeNotificationCenter.NotificationCenterDelegate),),
        {"didReceivedNotification": lambda self, *a: None},
    )

    client_utils = _module(
        "client_utils",
        NotificationCenterDelegate=notification_center_delegate,
        get_selected_account=lambda: 0,
        get_last_fragment=lambda: None,
        get_messages_controller=lambda account=0: _FakeMessagesController(),
        get_media_data_controller=lambda account=0: _FakeMediaDataController(),
    )

    plugins = {
        "java": java,
        "java.util": java_util,
        "android": android,
        "android.content": android_content,
        "android.media": android_media,
        "android.view": android_view,
        "android.widget": android_widget,
        "org": org,
        "org.telegram": org_telegram,
        "org.telegram.messenger": org_telegram_messenger,
        "ui": ui,
        "ui.alert": ui_alert,
        "ui.bulletin": ui_bulletin,
        "ui.settings": ui_settings,
        "android_utils": android_utils,
        "base_plugin": base_plugin,
        "client_utils": client_utils,
    }
    sys.modules.update(plugins)


def smoke_one(path: Path) -> None:
    """导入一个插件文件；失败就把 traceback 抛出去。"""
    name = "smoke_plugin_" + path.stem.replace("-", "_")
    module = types.ModuleType(name)
    module.__file__ = str(path)
    sys.modules[name] = module
    source = path.read_text(encoding="utf-8")
    code = compile(source, str(path), "exec")
    exec(code, module.__dict__)

    ids = [getattr(module, "__id__", None), getattr(module, "__version__", None)]
    if not ids[0] or not ids[1]:
        raise RuntimeError(f"导入成功但缺少元数据常量：__id__={ids[0]!r} __version__={ids[1]!r}")
    if not any(
        isinstance(obj, type) and issubclass(obj, BasePlugin)
        for obj in vars(module).values()
    ):
        raise RuntimeError("导入成功但没找到 BasePlugin 子类")


def main(argv: List[str]) -> int:
    if argv:
        paths = [Path(a) for a in argv]
    else:
        if not PLUGINS_DIR.is_dir():
            print(f"找不到插件目录：{PLUGINS_DIR}", file=sys.stderr)
            return 2
        paths = sorted(PLUGINS_DIR.rglob("*.plugin"))

    if not paths:
        print("没有可冒烟的文件", file=sys.stderr)
        return 2
    for path in paths:
        if not path.is_file():
            print(f"不是文件：{path}", file=sys.stderr)
            return 2

    install_fake_modules()

    failures = 0
    for path in paths:
        rel = path.name
        try:
            rel = path.relative_to(REPO_ROOT).as_posix()
        except ValueError:
            pass
        try:
            smoke_one(path)
        except Exception as exc:
            failures += 1
            print(f"✗ {rel} 导入期异常：{type(exc).__name__}: {exc}")
            print("".join(traceback.format_exception(type(exc), exc, exc.__traceback__)[-6:]).rstrip())
        else:
            print(f"✓ {rel} 导入成功")

    if failures:
        print(f"✗ smoke_import：{len(paths)} 个插件里 {failures} 个导入期失败（真机上就是插件页红字）")
        return 1

    print(f"✓ smoke_import 通过：{len(paths)} 个插件都能正常导入（假模块环境，非真机）")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
