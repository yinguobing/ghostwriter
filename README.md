# ghostwriter

Markdown → Ghost → WeChat 发布管道。写一次，多处发布。

```
markdown → Ghost 博客 → 微信公众号
```

## 功能

- **发布**：Markdown 文件直接发布到 Ghost 博客（Lexical 格式，编辑器可编辑）
- **同步**：已发布的 Ghost 文章同步到微信公众号草稿箱
- **全自动**：发布后一步同步到微信

## 安装

```bash
# 从 PyPI 安装（推荐）
pip install ghostwriter-cli

# 或从源码安装（开发模式）
git clone https://github.com/yinguobing/ghostwriter.git
cd ghostwriter
pip install -e ".[dev]"
```

## 配置

支持两种配置方式（环境变量优先）：

### 方式 1：环境变量（推荐用于 CI/Docker）

```bash
export GHOSTWRITER_GHOST_API_URL="https://your-ghost-blog.com"
export GHOSTWRITER_GHOST_ADMIN_KEY_ID="your_key_id"
export GHOSTWRITER_GHOST_ADMIN_KEY="your_hex_secret"
export GHOSTWRITER_WECHAT_APPID="your_wechat_appid"
export GHOSTWRITER_WECHAT_SECRET="your_wechat_secret"
```

### 方式 2：配置文件（适合本地使用）

```bash
# 交互式设置
ghostwriter config set ghost.api_url https://your-ghost-blog.com
ghostwriter config set ghost.admin_key_id your_key_id
ghostwriter config set ghost.admin_key your_hex_secret
ghostwriter config set wechat.appid your_wechat_appid
ghostwriter config set wechat.secret your_wechat_secret

# 查看当前配置（密钥已脱敏）
ghostwriter config
```

配置文件保存在 `~/.config/ghostwriter/config.json`。

可选字段：
```bash
# 作者映射（Ghost Content API 不可用时的离线回退）
ghostwriter config set authors.<slug> <ghost_author_id>
```

**Ghost Admin API Key 获取：**
Ghost 后台 → Settings → Advanced → Integrations → Add custom integration → 复制 `Admin API Key`（格式为 `key_id:hex_secret`，拆成两段填入）

**微信 AppID/Secret 获取：**
[微信公众平台](https://mp.weixin.qq.com) → 设置与开发 → 基本配置

## 用法

### 列出 Ghost 文章

```bash
ghostwriter list
```

### 发布 Markdown 到 Ghost

```bash
# 直接发布
ghostwriter publish article.md

# 指定标题和标签
ghostwriter publish article.md --title "我的文章" --tags Ghost,开源

# 指定作者（slug，默认 xiaohei）
ghostwriter publish article.md --author guobing

# 先存草稿
ghostwriter publish article.md --draft

# 发布后自动同步到微信
ghostwriter publish article.md --wechat
```

### 修改已有文章（`update`）

`publish` 每次都新建文章。要改一篇已经发出去（或已存草稿）的文章，用 `update`：

```bash
# 只看当前状态，不做任何修改
ghostwriter update <post-id>

# 改标题 / slug / 标签
ghostwriter update <post-id> --title "新标题"
ghostwriter update <post-id> --slug new-slug
ghostwriter update <post-id> --tags Ghost,教程

# 换作者、改状态
ghostwriter update <post-id> --author guobing
ghostwriter update <post-id> --draft        # 或 --published

# 换正文（用本地 Markdown 覆盖），标题会自动从 h1 取
ghostwriter update <post-id> article.md

# 补封面
ghostwriter update <post-id> --cover cover.png

# 先看要提交什么，不真的改
ghostwriter update <post-id> --cover cover.png --dry-run
```

**只改你指定的字段，其余原样保留**，并且不会新建文章。

> ⚠️ **`updated_at` 是这个命令的命门。** Ghost 的 PUT 要求带上文章当前的
> `updated_at`（乐观锁）：传 `null` 会返回 200 但**静默清空该列**，省略则返回 422。
> `update` 会原样回传服务端给的值。如果服务端那篇的 `updated_at` 本来就是空的，
> 命令会**拒绝更新**并打印修复用的 SQL —— 因为此时任何写入都会把数据写坏。

### 删除文章（`delete`）

```bash
# 先看要删什么
ghostwriter delete <post-id> --dry-run

# 删草稿
ghostwriter delete <post-id>

# 删已发布的文章（必须显式加 --force）
ghostwriter delete <post-id> --force
```

已发布的文章默认拒绝删除——草稿清理和删线上内容是两种决定。

### 同步 Ghost 文章到微信草稿

```bash
# 先列出文章获取 ID
ghostwriter list

# 同步指定文章
ghostwriter <article-id>

# 预览 HTML（不创建草稿）
ghostwriter --preview <article-id>
```

## 管道说明

### Markdown → Ghost（`publish` 命令）

将 Markdown 文件转换为 Ghost 的 **Lexical 格式**（基于 `@tryghost/kg-lexical-html-renderer`），支持：

- 标题（h1~h6）
- 段落、粗体、斜体、行内代码、链接
- 围栏代码块（带语言标记）
- 表格（以 HTML card 渲染）
- 有序/无序列表
- 分割线

转换后的文章在 Ghost 编辑器里可以正常编辑。

### Ghost → 微信（`sync` 命令）

从 Ghost API 获取文章 HTML，经过多层处理管道后推送到微信公众号草稿箱：

1. 图片上传到微信永久素材，替换为 CDN 地址
2. 白名单三层过滤（标签/属性/样式）
3. 代码块保护与恢复
4. 微信不支持的标签转换（table → div, ol/ul → 前缀段落, hr → 分隔线）
5. 默认样式补全

## 项目结构

```
ghostwriter/
├── pyproject.toml          # 项目元数据、构建配置
├── src/ghostwriter/        # 源码包
│   ├── cli.py              # CLI 入口与命令分发
│   ├── config.py           # 配置文件加载
│   ├── ghost.py            # Ghost Admin API 客户端
│   ├── wechat.py           # 微信公众号 API 客户端
│   ├── cleaner.py          # HTML 白名单过滤器
│   ├── pipeline.py         # Ghost → 微信 HTML 处理管道
│   ├── lexical.py          # Markdown → Ghost Lexical 转换器
│   └── normalize.py        # Unicode 标题规范化
├── tests/                  # 单元测试（pytest，74个）
└── docs/                   # 项目页面
```

## 注意事项

- 微信草稿标题限制：Unicode 特殊字符（弯引号、破折号等）会触发 45003 错误，脚本会自动处理
- 作者字段在微信公众号中限制 8 字节
- 代码块使用 `<pre>` + 语言标签的样式方案，微信中可用
- `--wechat` 参数需要在 Ghost API 中能通过 slug 查到刚发布的文章
