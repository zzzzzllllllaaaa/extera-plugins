# 猪网插件集

自用的 [exteraGram](https://github.com/exteraSquad/exteraGram) 插件仓库。
仓库遵循官方 Git 插件仓库规范：根目录一份 `extera-plugins.json` 索引，插件源码就是仓库里的 `.plugin` 文件本身，客户端按索引拉取并校验 sha256。

特点：

- **中文描述**，插件设置页里的说明都是给中文用户写的；
- **零第三方依赖**，只用 exteraGram 自带的 BasePlugin SDK（`__sdk_version__ = ">=1.4.4.3"`，要求 app 12.5.1+）；
- **索引不手写**，`sha256` / `size` 全部由 `build_index.py` 从磁盘字节现算，改完插件跑一次脚本即可。

## 插件一览

| 插件 | 作用 | 分类 |
| --- | --- | --- |
| `no_typing`（隐身输入） | 打字时不再向对方显示「正在输入」，还能让账号保持离线显示；消息照常发送。 | 隐私 |
| `auto_replace`（发送前自动替换） | 发送前按规则替换文字，规则一行一条 `原文=>替换为`，用来纠正习惯性错字、展开缩写。 | 聊天 / 工具 |
| `keyword_ping`（关键词提醒） | 后台盯着所有会话，消息里出现你设置的关键词时弹一条底部提醒，适合盯项目名、自己名字、紧急词。 | 聊天 / 工具 |
| `video_feed`（竖滑视频流） | 把各会话里的视频汇成一条纵向信息流，上下滑切换、自动播放、可单条循环；只用本机缓存或能下载到的文件，不发送任何消息。 | 媒体 / 聊天 |

## 在 exteraGram 里安装

**方式一：添加整个 Git 仓库（推荐，能收到后续更新）**

1. exteraGram 设置 → 插件（Plugins） → 右上角菜单 → **添加插件仓库 / Add repository**；
2. 类型选 **Git 仓库**，填入本仓库的地址：
   ```
   https://github.com/<你的用户名>/extera-plugins
   ```
   分支留空（默认 `main`），索引路径填：
   ```
   extera-plugins.json
   ```
3. 保存后仓库里的插件会出现在列表里，逐个启用即可。

**方式二：只装单个插件**

把 `plugins/<id>/<id>.plugin` 下载到手机上，在插件页选择「从文件安装」。

> 仓库是纯本地 git 仓库时（还没推送到 GitHub），客户端读不到远端地址，
> 就只能走方式二，或者先把仓库推到自己的 GitHub（推送这一步不由脚本代做）。

## 目录结构

```
extera-plugins/
├── extera-plugins.json      # 索引（由 build_index.py 生成，不要手改）
├── build_index.py           # 扫描插件 → 生成索引
├── check_repo.py            # 自检：AST / 索引条数 / sha256·size / 代理类 lint / 导入冒烟
├── lint_proxy.py            # 硬 lint：禁止「继承代理类」（那种写法插件导入期必崩）
├── smoke_import.py          # 导入期冒烟：假模块里 exec 每个 .plugin，抓 TypeError 等导入期异常
├── .gitattributes            # 强制 LF（行尾一变 sha256 就废）
├── .gitignore
├── README.md
└── plugins/
    ├── auto_replace/auto_replace.plugin
    ├── keyword_ping/keyword_ping.plugin
    ├── no_typing/no_typing.plugin
    └── video_feed/video_feed.plugin
```

每个插件一个目录，文件名与目录同名，扩展名 `.plugin`（本质是 UTF-8 的 Python 源码）。

## 新增一个插件

1. 建目录 `plugins/<插件id>/`，把源码存成 `plugins/<插件id>/<插件id>.plugin`；
2. 文件顶部写好顶层常量（**必须是可静态求值的字面量**，脚本用 `ast` 读，不执行插件代码）：

   ```python
   __id__ = "my_plugin"                  # 必需，仓库内唯一
   __name__ = "我的插件"                  # 必需，显示名
   __version__ = "1.0.0"                 # 必需
   __description__ = "一句话中文说明"      # 索引里会带上
   __author__ = "@piganet"
   __icon__ = "exteraPlugins/1"
   __app_version__ = ">=12.5.1"
   __sdk_version__ = ">=1.4.4.3"
   __requirements__ = []
   __category__ = ["tools"]
   ```

3. 生成索引并自检：

   ```bash
   python build_index.py     # 重算 sha256/size，重写 extera-plugins.json
   python check_repo.py      # 退出码 0 才算过关（内含下面两个脚本）
   python lint_proxy.py      # 单独跑：代理类硬 lint
   python smoke_import.py    # 单独跑：导入期冒烟
   ```

   **写 Java 接口实现时的唯一正确写法**：直接代理接口，不要继承 SDK 里现成的那层。

   ```python
   from java import dynamic_proxy
   from org.telegram.messenger import NotificationCenter

   # ✅ 对：bases[0] 是 dynamic_proxy 造出来的 _chaquopy_proxy 基类
   class Collector(dynamic_proxy(NotificationCenter.NotificationCenterDelegate)):
       def didReceivedNotification(self, id, account, args): ...

   # ❌ 错：client_utils.NotificationCenterDelegate 本身就是代理类，再继承它会在导入期抛
   #    TypeError: dynamic_proxy must be used first in class bases
   # class Collector(NotificationCenterDelegate): ...
   ```

   原因在 Chaquopy（`product/runtime/src/main/python/java/proxy.pxi:9-13`）：`ProxyClass.__new__`
   只接受 `bases[0].__name__ == "_chaquopy_proxy"`。`lint_proxy.py` 会把这种写法连同
   「代理基类不在 bases[0]」「继承本文件里自己造的代理类」一起挡在提交前。

4. 提交：`git add -A && git commit -m "新增插件：<名字>"`。

改动了已有插件的任何一行（包括注释）都会让 sha256 变，**必须重跑 `build_index.py`**，否则客户端按旧哈希校验会失败。

## 索引格式

```json
{
  "schema": 1,
  "name": "猪网插件集",
  "description": "自用 exteraGram 插件集：中文说明、无第三方依赖、源码直读。",
  "plugins": [
    {
      "id": "no_typing",
      "name": "隐身输入",
      "version": "1.0.0",
      "file": "plugins/no_typing/no_typing.plugin",
      "sha256": "6bb3838aaa83…",
      "size": 2893,
      "description": "打字时不再向对方显示「正在输入」…",
      "author": "@piganet",
      "category": ["privacy"]
    }
  ]
}
```

- 顶层：`schema`（固定 1）、`name`、`description`、`plugins[]`；
- 每项必需：`id` / `name` / `version` / `file` / `sha256` / `size`；
- 可选：`description` / `author` / `category`（都取自插件文件里的同名常量）；
- 文件 ≤ 1 MiB，UTF-8（脚本会检查）。

## 免责

插件都在客户端本地改行为（拦请求、改消息参数、弹提醒），不向任何第三方服务器发送数据，也不包含任何联网密钥。
