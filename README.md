# DreamHorse Skills

DreamHorse 的插件和技能发布源。桌面端通过左侧菜单读取同一份目录，可在「插件」管理 Forma 等带运行时的扩展，在「技能」管理纯创作 Skill。两个页面都支持安装、更新和移除。

## 插件类型

- `skills-only` 提供 Skill 文档和参考资料。首批包含角色设计、互动故事设计、制片镜头、道具选择、剧本创作、分镜、视频提示词七项创作 Skill。
- `skills+runtime` 提供 Skill 和运行时清单。首个插件 Forma 提供 Forma-Pipe 建模指南，并在安装时从官方 npm 下载 `forma-3d@0.4.5`。桌面端校验运行包后才启用建模工具，之后可离线建模。

`skills/creative/` 下的目录默认各自生成一个纯 Skill 插件。每个目录包含 `SKILL.md`，可附带 `SKILL.en.md` 和 `references/*.md`。目录名与 `name` 一致，各语言入口共用 `metadata.version`。`plugins/forma.json` 引用 `skills/system/forma/`。其他系统 Skill 需要由插件清单显式引用才会进入目录。

在 `SKILL.md` 的 `metadata.localizations` 中填写展示用的名称和简介。启用本地化时，`en` 必须同时提供 `name` 和 `description`，`zh-CN` 可以按字段提供译文。显式插件清单可以用自己的 `localizations` 指定插件文案，例如 Forma 的安装说明。

## 发布

在本仓库提交插件源文件后，推送 `skills-vX.Y.Z` tag。GitHub Actions 会读取上次正式发布的索引、运行打包测试，并发布 `skills-index.json` 和各插件的 `.json.gz` 包。Release tag 标记整份目录的版本。修改插件包内容时提升插件版本，修改 Skill 元数据、正文或参考资料时同步提升其 `metadata.version`。

本地预演使用 Python 3.10 或以上版本。

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m unittest discover -s tests -v
.venv/bin/python build_release.py --repo OWNER/dreamhorse-skills --tag skills-v0.1.0
```

## 客户端读取

目录入口为 `https://github.com/OWNER/dreamhorse-skills/releases/latest/download/skills-index.json`。索引使用 `schemaVersion: 2`，`plugins` 中的条目包含插件类型、版本、Skill 清单、包的字节数和 SHA-256。`downloadUrl` 固定到生成该索引的 Release tag。

有译文的条目在索引和包内 `plugin.json` 中提供 `localizations`，索引的基础 `description` 使用英文。中文名称或简介缺失时，客户端逐项回退到英文。其他界面语言也使用英文。

`.json.gz` 解压后包含 `schemaVersion: 1` 和 `files`。`files` 以相对路径为键，值为 Base64 编码，文件包括 `plugin.json` 和 `skills/<id>/` 下的 Markdown。客户端核对安装包大小、SHA-256、包内清单和 Skill，再按运行时清单下载并校验 SHA-512。安装校验通过后才切换启用版本。

Forma 的运行包使用 GPL-3.0-or-later。对应源码见 [Forma v0.4.5](https://github.com/wrong-nebula/forma/tree/v0.4.5)。
