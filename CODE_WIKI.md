# 东华大学多媒体教室运维系统 · Code Wiki

> **文档基线**：v2.1.3（以根目录 `version.json`、`assets/version.json` 和当前源码为准）  
> **整理日期**：2026-11-28  
> **整理方式**：静态、只读分析；未启动服务、未连接或修改数据库、未执行构建与测试。  
> **文档目标**：帮助新开发者快速理解系统架构、模块职责、关键函数、数据流、依赖、运行及发布方式。

## 文档使用说明

本仓库同时保存源码、演示/运行数据、历史快照和多版本发布产物。理解“当前系统”时，建议按以下优先级判断：

1. 当前 Python、JavaScript、PowerShell 源码；
2. 根目录 `version.json` 与 `assets/version.json`；
3. 本 Code Wiki；
4. 其他历史文档仅作背景参考。

根目录 `README.md` 头部仍写 v1.5.4，`docs/api.md` 标注代码基线 v1.5.2，均落后于当前 v2.1.3；其中与当前源码冲突的描述不应直接视为现状。

---

## 目录

1. [项目概览](#1-项目概览)
2. [整体架构](#2-整体架构)
3. [仓库结构与文件职责](#3-仓库结构与文件职责)
4. [技术栈与依赖关系](#4-技术栈与依赖关系)
5. [前端架构与页面模块](#5-前端架构与页面模块)
6. [服务端架构与关键函数](#6-服务端架构与关键函数)
7. [HTTP API 总览](#7-http-api-总览)
8. [数据模型与持久化](#8-数据模型与持久化)
9. [核心业务流程与调用链](#9-核心业务流程与调用链)
10. [鉴权、权限、授权与审计](#10-鉴权权限授权与审计)
11. [项目运行方式](#11-项目运行方式)
12. [安装、构建、升级与回滚](#12-安装构建升级与回滚)
13. [测试与质量保障](#13-测试与质量保障)
14. [开发扩展指南](#14-开发扩展指南)
15. [架构边界、风险与维护注意事项](#15-架构边界风险与维护注意事项)
16. [源码速查](#16-源码速查)

---

## 1. 项目概览

### 1.1 项目定位

该系统面向东华大学松江校区多媒体教室运维管理，覆盖：

- 来电报修登记、工程师推荐与指派；
- 每日工作日志填报、补录、批量处理、查询与导出；
- 三时段巡视任务、逐项打卡、异常转报修；
- 教室档案、设备台账、健康分与保修预警；
- 统计报表、趋势、区间对比、巡视/设备分析及 PDF 报告；
- 排课 PDF 预览、导入、月历与单日教室占用查询；
- 故障知识库、CSV/XLSX 导入导出、数据库备份恢复；
- 用户、用户组、页面权限、审计日志与授权管理。

部署目标是 **Windows 单机或小型局域网**，不是多租户 SaaS。服务端与浏览器可运行在同一台机器，也可由局域网内其他电脑访问服务器页面。

### 1.2 当前交付形态

| 组件 | 文件/进程 | 作用 |
| --- | --- | --- |
| Web 服务端 | `server.py` → `dhu-ops-server.exe` | 托管前端、提供 API、访问 SQLite、解析 PDF、生成报表 |
| 单页前端 | `index.html`、`assets/*.js`、`assets/styles.css` | 浏览器内完成页面渲染与大部分业务交互 |
| 桌面启动器 | `launcher.py` → `DHU-Ops-Launcher.exe` | 检查/启动服务，以 Edge/Chrome 应用窗口打开系统，提供托盘菜单 |
| 图形安装器 | `installer_gui.py` → `DHU-Ops-Setup.exe` | 安装、识别已安装状态、启动、覆盖升级、卸载及创建快捷方式 |
| 升级/回滚工具 | `upgrade.ps1`、`rollback.ps1` | 替换服务端 EXE、健康检查、失败自动回滚、手工版本切换 |

### 1.3 架构关键词

**Flask 单体服务、原生 JavaScript SPA、SQLite 混合持久化、单行 JSON 业务状态、报表宽表、Bearer 会话、RSA 授权、Windows EXE 交付。**

---

## 2. 整体架构

### 2.1 逻辑架构图

```mermaid
flowchart LR
    subgraph Client[浏览器客户端]
        Views[Views 页面模块]
        App[App 路由与导航]
        UI[UI 通用组件]
        Store[Store 状态与业务逻辑]
        Vendor[本地 XLSX / jsPDF / html2canvas]
        Views --> Store
        Views --> UI
        App --> Views
        Views --> Vendor
    end

    subgraph Server[Flask 单体服务 server.py]
        Static[静态资源托管]
        Auth[鉴权与权限装饰器]
        Gate[授权与模块请求钩子]
        StateAPI[业务状态 API]
        ReportAPI[报表 API]
        ScheduleAPI[排课 API]
        AdminAPI[用户 / 审计 / 备份 API]
        ScheduleParser[schedule_parser.py]
        ReportPDF[report_pdf.py]
        License[license_key.py]
    end

    subgraph Storage[本地持久化]
        State[(state 单行 JSON)]
        Mart[(tickets / patrols / devices mart)]
        Accounts[(users / sessions / groups / audit)]
        Schedules[(schedule_days / schedule_rooms)]
        Files[授权、日志、原始 PDF、数据库备份]
    end

    Store -->|HTTP /api/* + Bearer Token| Gate
    Gate --> Auth
    Auth --> StateAPI
    Auth --> ReportAPI
    Auth --> ScheduleAPI
    Auth --> AdminAPI
    StateAPI --> State
    StateAPI --> Mart
    ReportAPI --> Mart
    ScheduleAPI --> ScheduleParser
    ScheduleAPI --> Schedules
    ScheduleAPI --> Files
    ReportAPI --> ReportPDF
    AdminAPI --> Accounts
    AdminAPI --> Files
    Gate --> License
    License --> Files
    Static --> Client
```

### 2.2 分层职责

| 层 | 核心实现 | 职责 |
| --- | --- | --- |
| 表现层 | `index.html`、`views-*.js`、`styles.css` | 页面 HTML 字符串渲染、事件绑定、桌面/移动布局 |
| 应用外壳 | `app.js` | Hash 路由、导航、页面权限守卫、登录/改密/授权锁屏 |
| 客户端领域与数据层 | `store.js` | 业务规则、状态变更、导入导出、巡视生成、统计兜底、API 封装 |
| UI 基础层 | `ui.js` | 图标、弹窗、抽屉、Toast、SVG 图表、日历、文件下载 |
| API/服务层 | `server.py` | Flask 路由、鉴权、授权、业务持久化、报表查询、备份恢复 |
| 领域工具 | `schedule_parser.py`、`report_pdf.py`、`license_key.py` | PDF 排课解析、PDF 报告生成、授权签名及有效期验证 |
| 数据层 | SQLite + 文件系统 | JSON 主状态、关系型账号权限、报表宽表、排课位图及配套文件 |
| 交付运维层 | `launcher.py`、`installer_gui.py`、PowerShell 脚本 | Windows 安装、启动、托盘、打包、升级和回滚 |

### 2.3 重要架构特征

1. **不是纯前端应用**：直接双击 `index.html` 无法完成登录和数据读写，必须先启动服务端。
2. **无前端框架和 npm 运行构建**：源码是 IIFE 风格的原生 JS，通过全局 `App`、`Store`、`UI`、`Views` 协作。
3. **业务主状态整体读写**：`settings/tickets/patrols/assets/kb` 主要经 `/api/state` 传输。
4. **主数据与查询模型分离**：业务状态存 JSON；日志、巡视、设备另同步到 mart 宽表供 SQL 报表查询。
5. **排课独立存储**：不进入 `/api/state`，使用独立表、位掩码和独立接口。
6. **前端承载较多领域规则**：服务端负责持久化、安全和查询，但大量业务校验、编号、巡视生成和导入转换在 `store.js`。

---

## 3. 仓库结构与文件职责

### 3.1 顶层目录

```text
dhu/
├── server.py                 # Flask 服务端主入口与绝大多数后端实现
├── index.html                # SPA HTML 容器及脚本加载清单
├── assets/                   # 自研前端源码、样式、种子教室、版本与静态手册
├── vendor/                   # 本地第三方浏览器库
├── schedule_parser.py        # 排课 PDF 版式解析
├── report_pdf.py             # ReportLab 运维统计 PDF
├── license_key.py            # 客户端授权验证、机器码、宽限期、防回拨
├── launcher.py               # 桌面启动器与托盘
├── installer_gui.py          # Tkinter 图形安装器及命令行自检
├── build_release.ps1         # 全量发布构建
├── build_update.ps1          # 服务端增量包构建
├── upgrade.ps1               # 现场增量升级与失败自动回滚
├── rollback.ps1              # 已安装版本手工回滚
├── dhu-ops-server.spec       # 简化版 PyInstaller 服务端 spec
├── requirements.txt          # 运行时 Python 依赖
├── requirements-dev.txt      # 构建、测试、文档依赖
├── version.json              # 当前发布版本、构建时间、说明
├── release_license.json      # 发布通用授权的单位/版本/用户数配置模板
├── tools/                    # 授权签发、资源压缩、签名、回归等工具
├── tests/                    # 回归、端到端、冒烟和诊断脚本
├── docs/                     # API 生成器、历史开发/使用文档和截图
├── data/                     # 本机数据库、WAL、授权状态、日志、备份、排课文件
├── releases/                 # 版本化全量包、增量包和 releases.json
├── build/                    # 压缩前端、版本资源、临时构建输出
├── dist/                     # PyInstaller EXE 输出
├── backups/                  # 历史人工源码快照，不是当前运行入口
├── codesign/                 # 本机代码签名材料；被 git 忽略，不应分发私钥
└── .build-venv/              # 本机构建虚拟环境
```

### 3.2 目录使用边界

- **修改业务代码**：主要看根目录 Python 与 `assets/`。
- **不要从 `build/assets` 改源码**：它是发布时生成的压缩副本，会被重建覆盖。
- **不要把 `backups/` 当作当前实现**：这是历史快照。
- **不要直接分发 `data/`**：其中可能含真实账号、业务数据、授权状态和日志。
- **不要提交 `codesign/` 私钥、数据库、EXE/ZIP 构建产物**：`.gitignore` 已将这些本机状态与产物排除。
- 当前仓库存在 `.git` 元数据；代码级历史优先使用 Git，已安装程序回滚仍使用 `versions/<版本>/`。

### 3.3 当前数据目录示例

仓库当前可见 `data/dhu_ops.db`、`data/devtest.db`、WAL/SHM、授权状态、日志和备份。它们都是本机运行/测试状态，不是应随源码复制的初始化模板。默认开发数据库为 `data/dhu_ops.db`；测试脚本通常通过 `DHU_OPS_DB` 指向临时目录。

---

## 4. 技术栈与依赖关系

### 4.1 运行时 Python 依赖

版本以 `requirements.txt` 为准：

| 依赖 | 固定版本 | 用途 |
| --- | --- | --- |
| Flask | 3.1.3 | HTTP 服务、路由、请求钩子、响应与静态文件 |
| Werkzeug | 3.1.9 | Flask 底层 WSGI 与开发服务器 |
| Jinja2 | 3.1.6 | Flask 依赖；当前入口 HTML 主要由字符串替换生成 |
| itsdangerous | 2.2.0 | Flask 依赖 |
| cryptography | 50.0.2 | RSA 公钥验证与授权签发工具 |
| pymupdf | 2.1 | 读取排课 PDF 的文字、坐标和页结构 |
| reportlab | 5.1.0 | 生成 A4 运维统计 PDF |

SQLite 使用 Python 标准库 `sqlite3`，未使用 ORM、迁移框架或外部数据库服务。

### 4.2 构建与测试依赖

`requirements-dev.txt` 先引用全部运行时依赖，再增加：

| 依赖 | 版本 | 用途 |
| --- | --- | --- |
| pyinstaller | 6.22.3 | 生成服务端、启动器、安装器 EXE |
| playwright | 1.65.1 | 浏览器端到端测试 |
| openpyxl | 3.1.5 | 测试或文档侧 XLSX 处理 |
| lxml | 6.1.3 | 文档/标记处理支持 |
| python-docx | 1.2.0 | 文档生成支持 |
| pillow | 13.0.0 | 启动器、安装器托盘图标 |
| pystray | 0.19.5 | Windows 系统托盘 |
| rjsmin | 1.3.0 | 发布时压缩自研 JS |
| rcssmin | 1.3.0 | 发布时压缩 CSS |

推荐 Python 3.11+，构建脚本优先使用 `.build-venv/Scripts/python.exe`，不存在时才回退到 PATH 中的 `python`。

### 4.3 前端第三方依赖

| 资源 | 加载方式 | 用途 |
| --- | --- | --- |
| `vendor/xlsx.full.min.js` | 首次 Excel 导入/导出时按需加载 | SheetJS 工作簿解析与生成 |
| `vendor/jspdf.umd.min.js` | 旧版前端 PDF 导出回退路径按需加载 | 浏览器 PDF 生成 |
| `vendor/html2canvas.min.js` | 与 jsPDF 配合按需加载 | 页面内容转图像 |
| 自研 SVG 图表 | 无外部库 | 折线图、环形图、横/纵条形图 |

前端不依赖 CDN，局域网离线环境可运行。

### 4.4 操作系统与外部工具耦合

- Windows 注册表：HKCU Run 自启项、安装记录、MachineGuid；
- Windows 命令：`schtasks`、`taskkill`、`netsh`、`icacls`；
- PowerShell 5.1+：发布、升级、回滚和签名脚本；
- Edge/Chrome：应用窗口模式；无二者时回退默认浏览器；
- Tkinter：安装器 GUI；
- 中文字体：`report_pdf.py` 会尝试注册本机可用中文字体。

---

## 5. 前端架构与页面模块

### 5.1 启动与脚本加载

`index.html` 提供登录页、强制改密页、导航、主视图、抽屉、弹窗等容器，并按依赖顺序加载：种子教室 → 版本 → Store → UI → 各 Views → App。

服务端 `_render_index()` 会把资源 URL 中的 `__BUILD__` 替换为“版本号 + 构建时间数字戳”。HTML、JS、CSS 响应同时设置 `Cache-Control: no-store`，降低升级后加载旧资源的概率。

关键位置：

- [index.html](index.html#L118-L139)：脚本顺序与缓存戳；
- [server.py](server.py#L1497-L1515)：HTML 注入与静态资源白名单；
- [assets/app.js](assets/app.js#L375-L407)：DOM 就绪后的授权、状态恢复和登录启动流程。

### 5.2 全局命名空间

项目未定义自研 JavaScript 类，主要采用命名空间对象和闭包：

| 对象 | 文件 | 职责 |
| --- | --- | --- |
| `window.App` | `app.js` | 路由、导航、权限可见性、登录、改密、授权锁屏、快捷方式 |
| `window.Store` | `store.js` | 单一业务状态、领域操作、数据迁移、导入导出、API 与保存队列 |
| `window.UI` | `ui.js` | 通用 UI、SVG 图表、下载、日历和第三方库懒加载 |
| `window.Views` | `views-*.js` | 每个路由页面的 `render()`、可选 `mount()/afterRender()` 及事件方法 |
| `window.DHU_ROOMS` | `seed-rooms.js` | 空库初始化时的教室种子数据 |
| `window.APP_VERSION` | `version.js` | 构建脚本生成的版本号 |

### 5.3 路由与页面访问

`app.js` 中：

- `NAV`：侧栏分组和菜单；
- `TITLES`：路由标题，包括隐藏路由；
- `ROUTE_PERM`：路由到权限点的映射；
- `ROUTE_MODULE`：报表、知识库、设备、审计到授权模块的映射；
- `canView(route)`：组合授权模块、管理员身份和用户权限；
- `render()`：Hash 解析 → 权限回退 → 页面审计 → `Views[route].render()` → 生命周期挂载。

注意：当前 `schedule` 路由复用 `dashboard` 权限点；排课上传/删除仍由服务端要求 `settings` 权限。

### 5.4 页面模块清单

| 路由/模块 | 源文件 | 主要职责与关键函数 |
| --- | --- | --- |
| 工作台 `dashboard` | `views-dashboard.js` | `todayData()` 今日指标；`wallHtml()` 按楼栋分组、按教室号排序的状态墙；14 天趋势、待办和最新动态 |
| 来电登记 `intake` | `views-intake.js` | `dutyEngineers()` 值班/楼栋推荐；`submit()` 创建待填报日志；协办人、故障和知识库提示 |
| 每日日志 `daily-log` | `views-daily-log.js` | 三时段日志、补录、批量、详情、编辑、导出与打印；并导出 `Views.dailyLog` 供其他页面复用 |
| 单条录入 `log-entry` | `views-log-entry.js` | 独立日志录入表单；提供 `Views.logEntry` 别名 |
| 巡视 `patrol` | `views-patrol.js` | 巡视任务、检查项、异常、打卡和关联日志 |
| 日志查询 `tickets` | `views-tickets.js` | `filterLogs()` 筛选、分页、导出；`openDetail()` 复用日志详情 |
| 统计报表 `reports` | `views-reports.js` | 并行加载报表 API；`loadAllApi()`、排课汇总、区间对比、Excel/CSV/PDF 导出；API 不可用时有客户端统计兜底 |
| 排课查询 `schedule` | `views-schedule.js` | `loadMonth()/loadDay()`、月历、日占用表、筛选、上传预览、覆盖导入、原 PDF 下载和删除 |
| 教室/设备 `assets` | `views-assets.js` | 教室每页 30 条、设备每页 25 条；健康档案、保修、Excel 导入导出、单条/分页/全部删除 |
| 知识库 `kb` | `views-kb.js` | 分类、搜索、详情、编辑、删除、有帮助反馈 |
| 导入导出 `data` | `views-data.js` | CSV/XLSX 预览导入、全量 Excel、JSON 业务备份恢复、SQLite 备份恢复、清库操作 |
| 基础配置 `settings` | `views-settings.js` | 故障字典、工程师、时段、排班、授权信息等配置 |
| 一次性导入 `ops-import` | `views-ops-import.js` | 管理员隐藏工具，用于旧运维工作台数据迁移，不在常规 NAV 中 |
| 用户权限 `user-manage` | `views-user-manage.js` | 用户、角色、启停、重置密码、用户权限、用户组和成员 |
| 审计 `audit` | `views-audit.js` | 筛选、分页、业务化详情与 CSV 导出 |
| 帮助 `help` | `views-help.js` | 内嵌使用说明 |

### 5.5 Store：客户端核心

#### 状态结构

`emptyState()` 定义顶层：

- `v`、`createdAt`：客户端状态版本和创建时间；
- `settings`：组织、角色、日志阶段、故障类型、工程师、巡视配置、教室、排班；
- `tickets`：工作日志/报修；
- `patrols`：巡视任务；
- `assets.devices`：设备台账；
- `kb.articles`：知识库文章。

`applyRemote()` 和 `migrate()` 负责旧数据兜底：补默认配置、迁移 BX → WL 编号、补时段/日志类型/时长、删除旧版明文用户字段等。

#### 保存机制

关键函数位于 [assets/store.js](assets/store.js#L385-L541)：

1. 业务方法先修改内存 `state`；
2. `save()` 固定最新快照，250ms 防抖；
3. `pumpSave()` 保证一次只有一个状态请求在途；
4. `postState()` 携带 `baseRev` POST 到 `/api/state`；
5. 成功更新 `serverRev`；
6. 409 时通过 `mergeConflict()` 合并服务端状态和本地日志/巡视，最多自动重试 3 次；
7. 网络、408、429、5xx 采用 2s、4s、8s、16s、最高 30s 的退避重试，连续最多 6 次；
8. 其他 4xx 视为权限或数据错误，不盲目重试；
9. 顶部同步状态通过 `dhu-save-state` 事件更新，支持手工重试。

冲突合并不是通用 CRDT：日志按 `no`、巡视按 `id` 合并，同编号以本次本地快照为准，其他顶层域以服务端数据为基础。因此仍需避免多人同时修改同一记录或同一配置。

#### 其他关键领域函数

| 函数 | 作用 |
| --- | --- |
| `createTicket()` / `fillLog()` / `updateTicket()` / `removeTicket()` | 创建报修、补全正式日志、更新和删除 |
| `ensurePatrols()` | 生成/补齐巡视任务，并处理过期待完成任务 |
| `stats()` / `dailySeries()` | 客户端统计和趋势兜底 |
| `buildBackup()` / `restoreBackup()` | 业务 JSON 备份与覆盖恢复，不包含服务端账号 |
| `previewRoomImport()` / `commitRoomImport()` | 教室 Excel 预览、同编号覆盖 |
| `previewDeviceImport()` / `commitDeviceImport()` | 设备按 SN 或“教室+名称”判重导入 |
| `login()` / `refreshMe()` / `changePassword()` | 登录、身份权限恢复、改密 |
| `listDbBackups()` / `createDbBackup()` / `restoreDbBackup()` | 服务端 SQLite 备份 API 封装 |
| `schedulePreview()` / `scheduleImport()` / `scheduleDays()` / `scheduleDay()` | 排课上传、查询、删除和源文件下载 |

`store.js` 文件头仍保留“纯前端、localStorage 持久化”的旧注释，但实际业务数据持久化已经改为服务端 SQLite；localStorage 当前主要用于保存 Bearer token。

---

## 6. 服务端架构与关键函数

### 6.1 实现风格

`server.py` 是过程式 Flask 单体模块，没有自研 ORM 模型类或后端业务实体类。路由函数、辅助函数和装饰器直接协作，SQL 使用参数化 `sqlite3`。

仓库显式定义的业务异常类是：

- `schedule_parser.ScheduleParseError`：表示可预期的排课 PDF 版式或解析错误。

`report_pdf.py` 使用 ReportLab 的 `BaseDocTemplate`、`PageTemplate`、`Frame`、`Paragraph`、`Table` 等第三方类，但这些不是项目自研领域类。

### 6.2 初始化与运行环境

| 函数/常量 | 位置 | 职责 |
| --- | --- | --- |
| `ROOT / CONFIG_DIR / DB` | [server.py](server.py#L34-L43) | 区分源码与 PyInstaller；静态资源在 `_MEIPASS`，配置在 EXE 目录；默认数据库路径随模式变化 |
| `_read_port_file()` | `server.py:46` | 读取程序目录 `port.txt` |
| `_read_access_file()` / `_default_host()` | `server.py:55-86` | `lan/local` 控制监听；兼容无访问配置的旧库 |
| `PORT / HOST` | `server.py:89-92` | 计算最终监听地址和端口 |
| `_read_version()` / `_build_stamp()` | `server.py:95-119` | 从 `assets/version.json` 读取版本与前端缓存戳 |
| `_setup_logger()` | `server.py:128-149` | 数据目录 `logs/server.log`，5MB × 3 滚动；源码模式控制台仅 WARNING+ |
| `_err_*()` | `server.py:157-207` | `/api/` 下统一 JSON 错误响应并记录异常 |
| `get_db()` | `server.py:211-218` | 5 秒连接超时、`Row` 结果、`busy_timeout=5000`、外键开启 |
| `init_db()` | `server.py:271-450` | 建表、WAL、索引、幂等补列、初始管理员和排课兼容迁移 |
| `mart_backfill()` | `server.py:568-598` | 启动时按需在 state 有数据而 mart 为空时回填 |
| `__main__` | `server.py:2938-3001` | 窗口化标准流兜底、建库、离线重置管理员、回填、授权日志、`app.run(threaded=True)` |

### 6.3 关键函数分组

#### 权限与安全

| 函数 | 作用 |
| --- | --- |
| `hash_pwd()` / `verify_pwd()` | PBKDF2-HMAC-SHA256 20 万次；兼容旧 SHA-256 并在成功登录后升级 |
| `bearer_token()` / `auth_user()` | 解析 Authorization、查询会话、清理过期 token |
| `require_auth()` | 登录保护及强制改密限制 |
| `require_admin()` | 登录 + 强制改密 + 管理员校验 |
| `require_perm(*keys)` | 任一权限点放行，管理员恒放行 |
| `effective_permissions()` | 用户权限 ∪ 所属用户组权限；管理员返回全部权限 |
| `denied_state_fields()` | 比较新旧 state，仅对实际变化的顶层域做权限校验 |
| `_login_lock_left()` / `_login_fail()` | 同一“用户名 + IP”5 分钟内失败 5 次，锁定 5 分钟 |

#### 状态与报表

| 函数 | 作用 |
| --- | --- |
| `get_state()` / `put_state()` | 读取完整业务状态；校验形状、权限和 `baseRev`；同事务保存 JSON 与 mart |
| `_sync_mart_table()` | 按主键比较内容，只写变化行并删除失效行，避免整表重插 |
| `mart_sync()` | 将 tickets、patrols、devices 映射为报表宽表；由调用方统一提交 |
| `report_summary()` | 总量、状态、故障、楼栋、人员工作量、响应/处理/完结和满意度 |
| `report_trend()` | 日/周/月趋势 |
| `report_patrol()` | 巡视完成率、异常、参与人及关联工单 |
| `report_device_summary()` / `report_device_warranty()` | 设备状态、分类和保修预警 |
| `report_compare()` | 主区间与对比区间核心指标变化 |

#### 审计与备份

| 函数 | 作用 |
| --- | --- |
| `audit_write()` | 写入用户、类别、动作、对象、详情、IP、UA；超过 20 万行清理最旧记录 |
| `_write_backup()` | SQLite Online Backup API 创建一致性快照 |
| `create_backup()` | 管理员创建并下载数据库备份，服务端滚动保留最近 20 份手动备份 |
| `restore_backup()` | 校验 SQLite 文件头和关键表，恢复前自动留底，使用在线备份覆盖当前库，再执行兼容迁移 |

#### 排课与文档

| 函数 | 作用 |
| --- | --- |
| `_schedule_upload_entries()` | 展开 PDF/ZIP 到临时文件；单文件 20MB、上传合计 80MB、最多 40 个 PDF |
| `parse_schedule_pdf()` | 在 `schedule_parser.py:208-315` 逐页解析日期、13 时段和教室行，合并重复教室并计算汇总 |
| `api_schedule_preview()` | 只解析和检查冲突，不入库 |
| `api_schedule_import()` | 任一批次错误则整批不导入；支持确认覆盖；保存位掩码、汇总和原 PDF |
| `_schedule_metrics()` | 普通教室的可用数、使用数、使用率和课/借/考节数与分钟 |
| `api_schedule_days()` / `api_schedule_day()` | 区间月历统计与单日教室×时段明细 |
| `build_report_pdf()` | 在 `report_pdf.py:117` 起生成 KPI、分析、故障分布、趋势等 A4 报告 |

### 6.4 静态文件安全边界

`static_files()` 只允许：

- `index.html`；
- `assets/**`；
- `vendor/**`。

源码、数据库、备份、授权文件和其他根目录文件不会经该通配路由直接暴露。`/license` 是单独生成的授权信息页，不是静态授权文件下载。

---

## 7. HTTP API 总览

### 7.1 通用约定

- 登录后请求通常携带：`Authorization: Bearer <token>`；
- 401：未登录或会话失效；403：权限、授权或只读限制；409：状态版本或排课日期冲突；
- `/api/` 错误统一返回 JSON，主要字段为 `error`；
- `/api/state` 另返回 `rev/conflict/denied` 等结构化信息；
- 请求进入业务路由前，还可能被授权钩子或授权模块钩子拦截。

### 7.2 静态、自检、身份与授权

| 方法 | 路径 | 访问要求 | 作用 |
| --- | --- | --- | --- |
| GET | `/`、`/index.html` | 公开 | 返回注入构建戳的 SPA |
| GET | `/<path:path>` | 公开，但仅静态白名单 | 获取 assets/vendor 资源 |
| GET | `/api/health` | 公开 | 返回 `ok/port/host/version`，用于启动和升级健康检查 |
| GET | `/license` | 公开页面；非本机详细数据需管理员 token | 授权状态、有效期和机器码展示 |
| POST | `/api/login` | 公开；有失败限流 | 校验密码，签发 24 小时 token，返回身份和权限 |
| POST | `/api/logout` | 公开；携带有效 token 时注销 | 删除当前会话 |
| GET | `/api/me` | 登录 | 当前用户、角色、强制改密标记和有效权限 |
| POST | `/api/change-password` | 登录 | 校验原密码和策略，保留当前会话并清除其他会话 |
| GET | `/api/license` | 公开概要；本机或管理员可见完整信息 | 强制刷新授权状态；远程非管理员隐藏机构和机器码 |
| POST | `/api/license` | 管理员 | 校验并导入正式授权 |

### 7.3 业务状态、导出与桌面集成

| 方法 | 路径 | 访问要求 | 作用 |
| --- | --- | --- | --- |
| GET | `/api/state` | 登录 | 返回完整业务 state 与 `rev`；空库返回 `rev: 0` |
| POST | `/api/state` | 登录 + 变化域权限 | 整体状态写入、乐观锁和 mart 同事务同步 |
| POST | `/api/export/csv` | `data`/`tickets`/`reports` 任一 | 服务端生成 GB18030 CSV；最多 20000 行 |
| POST | `/api/desktop/shortcut` | 登录 | 本机创建快捷方式；远程请求由前端降级下载 `.url` |

### 7.4 数据库备份

| 方法 | 路径 | 访问要求 | 作用 |
| --- | --- | --- | --- |
| GET | `/api/backups` | 管理员 | 列出服务器备份目录和文件 |
| POST | `/api/backup` | 管理员 | 创建一致性 SQLite 快照并下载 |
| POST | `/api/backup/restore` | 管理员 | 上传并覆盖恢复完整数据库 |

### 7.5 用户、用户组与权限

| 方法 | 路径 | 访问要求 | 作用 |
| --- | --- | --- | --- |
| GET | `/api/permissions` | 登录 | 返回可配置权限点 |
| GET/POST | `/api/users` | 管理员 | 用户列表 / 创建用户 |
| PUT/DELETE | `/api/users/<name>` | 管理员 | 更新角色、显示名、密码、启停 / 删除用户 |
| PUT | `/api/users/<name>/permissions` | 管理员 | 设置用户独立权限 |
| PUT | `/api/users/<name>/groups` | 管理员 | 设置用户所属组 |
| GET/POST | `/api/groups` | 管理员 | 用户组列表 / 创建 |
| PUT/DELETE | `/api/groups/<int:gid>` | 管理员 | 重命名 / 删除用户组 |
| PUT | `/api/groups/<int:gid>/permissions` | 管理员 | 设置组权限 |
| PUT | `/api/groups/<int:gid>/members` | 管理员 | 设置组成员 |

### 7.6 审计

| 方法 | 路径 | 访问要求 | 作用 |
| --- | --- | --- | --- |
| POST | `/api/audit` | 登录 + 类别权限 | 前端业务埋点；登录/用户/系统类别仅管理员 |
| GET | `/api/audit` | 管理员 | 筛选、分页查询审计记录 |

### 7.7 排课

| 方法 | 路径 | 访问要求 | 作用 |
| --- | --- | --- | --- |
| POST | `/api/schedule/preview` | `settings` | 上传 PDF/ZIP，返回每个文件的日期、汇总和覆盖冲突 |
| POST | `/api/schedule/import` | `settings` | 批量事务导入；`replace` 控制覆盖 |
| GET | `/api/schedule/days?from=&to=` | 登录 | 最长 400 天的月历、覆盖范围和汇总 |
| GET | `/api/schedule/day?date=` | 登录 | 单日 13 时段、教室明细与指标 |
| DELETE | `/api/schedule/day?date=` | `settings` | 删除当日排课和原始 PDF |
| GET | `/api/schedule/source?date=` | 登录 | 下载原始排课 PDF |

### 7.8 报表

以下接口均要求登录和 `reports` 权限，并受 `report` 授权模块控制：

| 方法 | 路径 | 作用 |
| --- | --- | --- |
| GET | `/api/report/summary` | 核心汇总、TOP、分布、工作量、SLA 和满意度 |
| GET | `/api/report/trend` | 日/周/月工单趋势 |
| GET | `/api/report/patrol` | 巡视统计和异常关联 |
| GET | `/api/report/device/summary` | 设备概览、状态、分类、保修 |
| GET | `/api/report/device/warranty` | 按到期时间排序的保修预警 |
| GET | `/api/report/compare` | 两时间段指标对比 |
| POST | `/api/report/pdf` | 接收前端汇总 payload，由 ReportLab 生成 PDF |

可用 `python docs/_gen_api_md.py` 重新生成 `docs/api.md`。生成器使用 AST，不导入服务端、不建库；但新增路由时应同时检查其分组配置和说明完整性。

---

## 8. 数据模型与持久化

### 8.1 SQLite 表清单

| 表 | 主要内容 | 说明 |
| --- | --- | --- |
| `state` | `id/json/updated_at/rev` | 固定 `id=1` 的单行 JSON 主状态；`rev` 为乐观锁 |
| `users` | 登录名、哈希、salt、角色、管理员、启停、显示名、强制改密 | 初始化后通过 `PRAGMA table_info` 幂等补列 |
| `sessions` | token、用户名、创建时间、过期时间 | 同一账号登录时删除旧会话，只保留最新会话 |
| `user_groups` | 组 ID、唯一组名、创建时间 | 用户组主体 |
| `group_members` | `group_id/user_name` | 用户与组多对多关系 |
| `user_permissions` | `user_name/permission` | 用户独立权限 |
| `group_permissions` | `group_id/permission` | 组权限 |
| `audit_logs` | 时间、用户、类别、动作、对象、详情、IP、UA | 有 `ts` 索引和 20 万行滚动清理 |
| `tickets_mart` | 日志/报修查询字段 | 由 state.tickets 同步，支撑报表 |
| `patrols_mart` | 巡视字段、失败/总检查项、结果 JSON | 由 state.patrols 同步 |
| `devices_mart` | 设备、教室、楼栋、保修、状态等 | 由 state.assets.devices 同步 |
| `state_meta` | 键值与更新时间 | 例如 `mart_synced_at` |
| `schedule_days` | 日期、星期、时段 JSON、来源、哈希、导入人、汇总 | 每天一行 |
| `schedule_rooms` | 日期、教室、楼栋、容量、特殊行、课/借/考掩码 | 每教室每天一行，按日期建索引 |

mart 表还有创建时间、状态、教室、故障、人员、紧急度、保修等查询索引。`foreign_keys=ON` 每连接开启，但当前多张关系表并未全部声明物理外键，不能把它理解为完整的引用完整性方案。

### 8.2 state JSON 逻辑模型

| 顶层域 | 关键对象与字段 |
| --- | --- |
| `settings` | `org/hotline/roles/lessonStages/defaultStage/faultTypes/engineers/patrolPeriods/patrolItems/rooms/schedule` |
| `tickets[]` | `no/createdAt/caller/phone/room/building/device/devices/fault/urgency/status/source/period/stage/logType/assignee`、各处理时间、`durationMin/solved/satisfaction/parts/helpers/remark/timeline` |
| `patrols[]` | `id/date/period/name/plan/assignee/status/at/by/remark/abnormal/results/logNo/repairNo` |
| `assets.devices[]` | `id/name/category/brand/sn/room/building/boughtAt/warrantyTo/repairCount/status/note/createdAt` |
| `kb.articles[]` | 标题、分类、标签、场景、症状、步骤、注意事项、来源、作者、浏览/反馈等 |
| `rev` | 服务端下发，保存时作为 `baseRev` 回传；不直接存入 JSON 主体 |

教室对象主要字段为 `no/capacity/building/zone/roomType/active`。排班 `settings.schedule` 是日期到工程师名单的映射，不要与独立排课表混淆。

### 8.3 保存事务与一致性

```mermaid
sequenceDiagram
    participant V as Views
    participant S as Store
    participant A as Flask /api/state
    participant D as SQLite

    V->>S: 调用领域方法修改内存 state
    S->>S: save() 固定快照并防抖
    S->>A: POST state + baseRev + Bearer token
    A->>D: 读取旧 state 与 rev
    A->>A: 检查变化域权限和版本
    alt 权限不足
        A-->>S: 403 + denied
    else 版本冲突
        A-->>S: 409 + 最新 state/rev
        S->>S: mergeConflict() 后重试
    else 校验通过
        A->>D: UPSERT state，rev + 1
        A->>D: mart_sync() 增量同步
        A->>D: 同一事务 COMMIT
        A-->>S: ok + 新 rev
    end
```

- WAL 在初始化时设置并持久化；每连接等待锁 5 秒。
- state JSON 与 mart 同步必须同成同败，mart 失败会回滚 state 写入。
- 启动回填只处理“state 有数据且对应 mart 为空”的场景，并非每次启动无条件重建。
- 未携带 `baseRev` 的旧客户端仍可覆盖写入，属于兼容通道，不具备同等并发保护。

### 8.4 文件系统数据

以数据库所在目录为基准：

| 路径 | 内容 |
| --- | --- |
| `logs/server.log` | 启动、保存、mart、授权、备份恢复等运行事件 |
| `server.err.log` | 窗口化服务端 stderr 兜底；按数据目录 → 程序目录 → TEMP 尝试 |
| `schedules/<date>.pdf` | 已导入排课原始文件 |
| `backups/dhu_ops_backup_*.db` | 手动数据库备份，最多保留最近 20 份 |
| `backups/pre_restore_*.db` | 恢复前自动安全备份，不随手动备份滚动清理 |
| `license.json` / `license.state` | 当前授权与防时间回拨状态 |
| `初始管理员密码.txt` | 首次初始化或离线重置时的一次性密码文件，改密后删除 |

---

## 9. 核心业务流程与调用链

### 9.1 登录与启动

1. 浏览器加载 `/` 或 `/index.html`；
2. App 先查询授权状态；过期时显示全屏授权锁；
3. Store 检查 localStorage 中 token；
4. 有 token：`GET /api/state` 恢复数据，再 `GET /api/me` 恢复身份与权限；
5. 无 token：登录页提交 `/api/login`；
6. 服务端校验失败限流、账号、密码和启停状态，升级旧密码哈希，删除旧会话并签发新 token；
7. 若 `must_change_pwd=1`，只进入强制改密页，改密前不加载业务数据；
8. 改密成功重新加载 state，再启动路由与页面。

### 9.2 空库初始化

首次 `init_db()`：

- 创建全部表与索引；
- 生成随机 12 位管理员密码，账号为 `admin`；
- 将密码写入数据库目录的一次性文件，并设置强制改密；
- 测试可通过 `DHU_OPS_INITIAL_ADMIN_PWD` 指定初始口令，此时跳过强制改密。

首次 `GET /api/state` 无业务行时返回 `rev:0`，前端生成种子配置和演示日志/巡视后回写。正式部署应识别并清理演示业务数据，避免与真实数据混淆。

### 9.3 报修与日志

1. 来电页选择教室、故障、紧急度和工程师；
2. `createTicket()` 生成 `WL-YYYYMMDD-NN` 等待填报日志；
3. 后续在每日日志或单条录入中通过 `fillLog()` 补全处理信息；
4. 状态机为：`待填报 → 已指派 → 处理中 →（待跟进）→ 已处理 → 已记录`，另有已取消；
5. 每次操作更新内存并进入统一保存队列；
6. 服务端保存 state 并同步 `tickets_mart`；
7. 日志查询和报表分别使用客户端状态与 SQL 宽表。

SLA 配置：紧急 120 分钟、常规 480 分钟、低 1440 分钟。

### 9.4 巡视

`ensurePatrols()` 负责生成三时段任务、兼容配置和过期待打卡处理。打卡时可生成巡检日志；异常可关联或生成报修。巡视统计依赖 `patrols_mart` 的结果计数和关联字段。

这不是独立后台调度器：许多自动生成/规范化动作由前端加载和页面渲染触发，不能假设服务进程会在无人打开页面时持续执行所有前端业务规则。

### 9.5 排课导入

1. 前端选择一个或多个 PDF，或包含 PDF 的 ZIP；
2. `/preview` 展开到临时文件并调用 `parse_schedule_pdf()`；
3. 解析器根据文字坐标识别日期、13 个时段、教室行和“课/借/考”；
4. 预览返回逐文件结果、汇总和已存在日期；
5. 确认后 `/import` 重新解析；任一文件失败则整批不导入；
6. 检查批内重复日期和数据库冲突；冲突需 `replace` 明确覆盖；
7. 事务写入 `schedule_days` 和 `schedule_rooms`，占用状态转为整数位掩码；
8. 原 PDF 复制为 `schedules/<date>.pdf`；
9. 查询时恢复时段数组并实时计算可用教室、使用率、节数和分钟。

当前解析器面向特定值班记录表版式，不是通用课程表 OCR；不保存课程名、教师或借用人。

### 9.6 报表与 PDF

报表页并行请求 summary/trend/patrol/device/compare 等接口，同时可加载排课汇总。服务端报表主要查询 mart 表；前端保留 `Store.stats()` 等客户端统计作为部分回退路径。

PDF 导出将已汇总的 KPI、分析结论、类型和趋势等 payload 发送到 `/api/report/pdf`。`build_report_pdf()` 注册中文字体，使用 ReportLab 生成带页脚、KPI 卡片、表格和条形图的 A4 文件。

### 9.7 备份与恢复

系统存在两类“备份”，不能混用：

| 类型 | 入口 | 范围 |
| --- | --- | --- |
| 业务 JSON | 前端 `buildBackup()/restoreBackup()` | settings、tickets、patrols 等业务数据；不含服务端账号体系 |
| 完整 SQLite | `/api/backup`、`/api/backup/restore` | 数据库内全部表，包括账号、权限、审计、mart、排课 |

完整恢复采用覆盖式；恢复前自动生成安全备份。授权文件、运行日志等数据库外文件不属于 SQLite 快照内容。

---

## 10. 鉴权、权限、授权与审计

### 10.1 三层权限模型

**用户 → 用户组 → 权限点**，有效权限是用户独立权限与所有所属组权限的并集。

12 个可配置权限点：

`dashboard`、`intake`、`daily-log`、`log-entry`、`patrol`、`tickets`、`reports`、`assets`、`kb`、`data`、`settings`、`help`。

`user-manage` 和 `audit` 页面仅管理员；隐藏工具 `ops-import` 也仅管理员。

### 10.2 state 变化域权限

| 变化的顶层域 | 允许修改所需的任一权限 |
| --- | --- |
| `tickets` | `intake` / `daily-log` / `log-entry` / `tickets` / `patrol` |
| `patrols` | `patrol` / `daily-log` |
| `assets` | `assets` / `settings` |
| `settings` | `settings` / `assets` |
| `kb` | `kb` |

管理员与首次空 state 写入放行；未变化域即使随完整快照提交，也不触发对应权限要求。

这是**写权限的页面级模型**，不是行级或字段级读权限。任何已登录用户的 `GET /api/state` 都会得到完整业务 state。

### 10.3 密码与会话

- 密码：PBKDF2-HMAC-SHA256，20 万次迭代，随机 salt；
- 旧单轮 SHA-256 哈希：成功登录后自动升级；
- 新密码至少 10 位，不得与登录名相同，也不得与原密码相同；
- token：安全随机值，数据库保存，24 小时过期；
- 同一账号新登录会使旧会话失效；
- 重置他人密码会强制改密并清理旧会话；
- 离线管理员重置：`dhu-ops-server.exe --reset-admin`。

### 10.4 License 授权链路

`license_key.py` 负责：

- 从 Windows MachineGuid、MAC 等生成 16 位机器码；
- 使用内嵌 RSA 公钥验证正式授权签名；
- 支持 `machine="*"` 的通用授权；
- 验证机器绑定、到期日、用户数和模块字段；
- 使用 `license.state` 检测明显系统时间回拨；
- 源码/测试模式可生成 30 天试用；打包模式缺授权不会借删除文件重新获得试用；
- 到期后 7 天为 `grace`，仅 `valid/trial` 允许写操作；
- 导入前验证 JSON、签名、机器码和有效期，然后写入数据目录。

授权目录查找顺序：数据库目录存在授权则优先，否则尝试程序目录，再尝试 PyInstaller 内置资源。导入始终写入数据目录。

请求控制分三层：

1. `_license_gate()`：过期时阻断除少数豁免接口外的 API；其他写请求仅 valid/trial 放行；
2. `_module_gate()`：在服务端限制 `/api/report*` 和 `/api/audit*` 的授权模块；
3. 前端 `ROUTE_MODULE`：控制 report、kb、device、audit 对应页面可见性。

**代码现状需特别注意**：`license_key.can_login()` 当前没有调用点，而 `/api/login` 在授权钩子豁免清单中。因此“过期禁止登录”主要体现为前端全屏锁定和业务 API 阻断，不能把它描述为登录 API 已实现独立的服务端硬校验。类似地，kb/device 模块授权主要在前端路由层，不能替代服务端权限设计。

### 10.5 审计

- 服务端记录登录成功/失败、改密、用户管理、备份、排课导入等；
- 前端通过 `Store.audit()` 批量延迟上报页面和业务操作；
- 类别包括登录、页面、日志、工单、巡视、配置、数据、知识库、用户、系统；
- 审计写入采用“不影响主流程”的 best-effort 策略，异常会被吞掉；因此审计不等同于严格不可丢失的合规日志。

---

## 11. 项目运行方式

### 11.1 开发环境直接运行

```powershell
python -m pip install -r requirements.txt
python server.py
```

默认访问：

- 系统：`http://127.0.0.1:8420/`
- 健康检查：`http://127.0.0.1:8420/api/health`
- 授权信息：`http://127.0.0.1:8420/license`

首次空库会从数据库目录的一次性文件获取管理员初始密码。不要假设固定密码。

### 11.2 调试批处理

`调试启动.bat`：

- 默认端口 8430，可用首个参数覆盖；
- 设置 `DHU_OPS_DB=%TEMP%\dhu_dev.db`；
- 打开浏览器后运行 `python server.py`。

该脚本界面仍显示固定账号密码提示，但它没有设置 `DHU_OPS_INITIAL_ADMIN_PWD`，实际初始化行为仍以 `init_db()` 的随机密码逻辑为准。自动化或新环境建议显式设置环境变量，而不要依赖批处理上的旧提示。

### 11.3 配置项

| 配置 | 优先级/位置 | 说明 |
| --- | --- | --- |
| `DHU_OPS_PORT` | 环境变量，最高 | 服务端口 |
| `HTTP_PLATFORM_PORT` | 环境变量，次高 | IIS HttpPlatformHandler 注入端口 |
| `port.txt` | 程序目录 | 安装器写入的端口 |
| 默认端口 | 无上述配置 | 8420 |
| `DHU_OPS_HOST` | 环境变量，最高 | 强制监听地址 |
| `access.txt` | 程序目录 | `lan` → `0.0.0.0`；`local` → `127.0.0.1` |
| 旧部署兼容 | 无 `access.txt` 且 DB 已存在 | 保持 `0.0.0.0`，避免升级后失联 |
| 全新部署默认 | 无 `access.txt` 且无 DB | `127.0.0.1` |
| `DHU_OPS_DB` | 环境变量 | 覆盖 SQLite 路径 |
| 开发默认 DB | 源码模式 | `data/dhu_ops.db` |
| 打包默认 DB | EXE 模式 | `%ProgramData%\DHU-Ops\dhu_ops.db` |
| `DHU_OPS_INITIAL_ADMIN_PWD` | 首次建库/重置 | 测试或离线引导指定管理员密码 |
| `DHU_OPS_ALLOW_TRIAL` | 源码模式 | 设为 `0` 可禁止自动试用 |
| `DHU_KEYS_DIR` | 签发工具 | 指向外部厂商私钥目录；运行服务端不需要私钥 |

### 11.4 已安装系统启动链路

```text
桌面快捷方式
  → DHU-Ops-Launcher.exe
    → 读取端口并探测本机页面
    → 服务未运行：先尝试旧计划任务
    → 仍未运行：直接启动同目录 dhu-ops-server.exe
    → 等待健康
    → Edge/Chrome --app=<URL>，否则默认浏览器
```

登录自启当前主要由 HKCU Run 项执行 `DHU-Ops-Launcher.exe --tray`。托盘提供打开系统、重启服务、停止服务和退出托盘。

诊断命令：

```powershell
DHU-Ops-Launcher.exe --check
DHU-Ops-Setup.exe --selftest
dhu-ops-server.exe --reset-admin
```

`--check` 只诊断，不应启动服务；`--reset-admin` 会修改管理员凭据和会话，只能在本机确有需要时执行。

---

## 12. 安装、构建、升级与回滚

### 12.1 安装器行为

`installer_gui.py` 的 `install()` 执行：

1. 停止旧实例；
2. 备份旧服务端 EXE 和版本文件到 `versions/<旧版本>/`；
3. 复制服务端、启动器、图标、版本及回滚工具；
4. 写入 `port.txt` 和 `access.txt`；
5. 创建 `%ProgramData%\DHU-Ops`；
6. 首次复制随包授权，已有可解析授权不覆盖；损坏授权会尝试用随包授权替换；
7. 清理旧 SYSTEM 计划任务，设置 HKCU 登录自启和托盘；
8. 有管理员权限且允许 LAN 时，添加仅专用网络、本地子网的防火墙规则；
9. 启动服务、创建当前用户桌面和开始菜单快捷方式；
10. 健康检查成功后写入 HKCU 安装记录。

默认安装目录在 `%LOCALAPPDATA%`，快捷方式和自启项均为当前用户级，正常安装不强制 UAC。标准用户不能修改防火墙或删除旧管理员计划任务，安装器会提示限制。

安装器通过注册表、自启项、旧目录和健康检查探测已安装状态；已安装时主按钮为“开始启动”，另提供“重新安装 / 升级”，避免每次打开都直接重复部署。

### 12.2 全量构建

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File build_release.ps1 -Notes "本次变更说明"
powershell -NoProfile -ExecutionPolicy Bypass -File build_release.ps1 -Version 2.2.0 -Notes "指定版本"
```

流程：

1. 从 `version.json` 自动递增补丁号，或使用 `-Version`；`-NoBump` 可保留版本；
2. 根据 `release_license.json` 调用外部私钥签发通用授权；当前代码实际到期日为构建日 **+7 个月**；
3. 更新根目录和 assets 的版本文件；
4. 压缩自研前端到 `build/assets`，生成哈希清单和 Windows 版本资源；
5. PyInstaller 打包服务端，内嵌 index、压缩 assets、vendor 和通用授权；
6. 打包 Launcher；
7. 将服务端和 Launcher 作为二进制资源内嵌到 Setup；
8. 存在签名脚本时签名三个 EXE；
9. 归档到 `releases/v<版本>/`；
10. 生成一键安装 ZIP、根目录 ZIP 副本和 `releases/releases.json`。

全量包核心文件：

- `dhu-ops-server.exe`；
- `DHU-Ops-Launcher.exe`；
- `DHU-Ops-Setup.exe`；
- `version.json`、`license.json`、`release_license.json`；
- `rollback.ps1`、`assets-manifest.json`；
- 存在时附代码签名证书公钥文件。

根目录 `dhu-ops-server.spec` 只包含 index 和 assets 的基础配置，不具备发布脚本中的 vendor、授权、裁剪 hook、版本资源和签名流程；正式发布以 `build_release.ps1` 为准。

### 12.3 前端资源构建

`tools/minify_assets.py`：

- 只压缩自研 assets 中较大的 JS/CSS；其他文件原样复制；
- 添加版权 banner；
- 检查空结果和异常压缩比；
- 生成 `build/assets-manifest.json`，记录原始/压缩大小和 SHA-256；
- 断言 `store.js/app.js/ui.js/styles.css` 存在。

`tools/pyi_hooks/hook-pymupdf.py` 排除未使用的 layout/ONNX、开发头文件和缓存，降低服务端体积。

### 12.4 增量升级包构建

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File build_update.ps1 -Notes "服务端与前端功能更新"
```

增量构建只重新生成 `dhu-ops-server.exe`，但因为 index、压缩前端、vendor 和授权兜底均内嵌在服务端，所以纯前端变更也通常通过替换服务端 EXE 发布。Launcher 和 Setup 不变。

产物位于：

- `releases/v<版本>-update/`；
- `releases/东华大学多媒体教室运维系统_v<版本>_增量升级包.zip`。

注意：`build_update.ps1` 使用 `build/license/license.json` 作为内嵌授权兜底，通常需要先由全量构建生成或确保该文件存在。

### 12.5 现场升级与自动回滚

`upgrade.ps1`：

1. 定位安装目录并比较版本；
2. 用户确认；
3. 备份当前 EXE/version 到 `versions/<当前版本>/`；
4. 停止任务和服务进程；
5. 仅替换服务端 EXE 和版本文件；
6. 根据 HKCU 自启状态启动 Launcher 托盘或服务端；
7. 轮询 `/api/health`；
8. 失败则恢复旧 EXE/version，再启动并检查。

默认参数仍是旧路径 `C:\dhu-ops`；当前用户目录安装或非默认目录部署时，应显式传入真实安装目录。

### 12.6 手工回滚边界

`rollback.ps1` 列出 `versions/` 中可用版本，确认后先备份当前版本，再替换 EXE/version 并执行健康检查。

**它回滚的是程序代码，不是数据库快照。** 新服务端启动时 `init_db()` 可能已补表/补列，业务数据也可能已变化；旧 EXE 恢复不等于数据库恢复。需要数据级回滚时必须另行使用事先创建的 SQLite 备份，并明确停机、覆盖和验证步骤。

---

## 13. 测试与质量保障

### 13.1 标准回归入口

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File tools\run_regression.ps1
powershell -NoProfile -ExecutionPolicy Bypass -File tools\run_regression.ps1 -WithUi
```

默认执行 5 组：

1. `test_state_rev.py`：乐观锁和统一错误；
2. `test_state_perm.py`：12 权限点的服务端写入控制；
3. `test_save_atomic.py`：state 与 mart 原子性；
4. `test_password_policy.py`：初始密码、强制改密、离线重置、监听配置；
5. `test_report_patrol_link.py`：巡视关联工单日期过滤。

`-WithUi` 追加 `ui_selftest.py`。这些核心测试使用临时数据库和临时端口，不应碰正式 `data/dhu_ops.db`。

### 13.2 其他专项测试

| 文件 | 覆盖点 |
| --- | --- |
| `test_schedule.py` | 排课解析、预览、导入、覆盖、查询、删除、考试和特殊行 |
| `test_license_universal.py` | 通用授权、机器绑定、打包试用策略、过期与导入 |
| `test_pdf_export.py` | 真实服务下 PDF 报告下载 |
| `test_daily_import.py` | 东华日报 XLSX 导入 |
| `test_march_import.py` | 3 月旧版日报不同表头和缺列兼容 |
| `test_export_format.py` | 月度 Excel 导出样式和区间 |
| `test_default_room.py` | 缺教室编号时默认 `0000` |
| `test_date_clamp.py` | 自定义日历禁止未来日期及月份切换 |
| `test_topbar_cal.py` | 顶栏登录徽章和录入日历交互 |

部分导入测试依赖真实 XLSX 样本或 `DHU_TEST_XLSX`/`DHU_TEST_MARCH_XLSX`；排课测试依赖指定样例，缺失时可跳过。运行前应查看脚本头部说明。

`tests/_env.py` 统一项目根路径和 Chrome/Edge/Chromium 探测。`smoke.py`、`smoke_clean.py`、`walkthrough.py`、`probe.py`、`debug_batch.py` 等属于额外冒烟或诊断工具，不等同于默认回归套件。

### 13.3 建议验证顺序

1. 静态语法/资源引用检查；
2. 默认核心回归；
3. 涉及排课、授权、导入导出时执行对应专项；
4. UI 变更执行 `-WithUi` 和针对性浏览器检查；
5. 打包后对 EXE 做健康检查、安装/覆盖安装、升级和回滚演练；
6. 使用临时数据库验证，不直接以客户数据做测试。

本次 Code Wiki 仅做静态分析，没有实际执行上述测试，因此本文不构成测试通过声明。

---

## 14. 开发扩展指南

### 14.1 新增前端页面

通常需要同步修改：

1. 新建或调整 `assets/views-*.js`，注册 `window.Views[route]`；
2. 在 `index.html` 按依赖顺序加入脚本和 `__BUILD__` 参数；
3. 在 `app.js` 配置 `NAV`、`TITLES`、`ROUTE_PERM`；
4. 若属于授权模块，配置 `ROUTE_MODULE`，并考虑服务端是否也需强制模块校验；
5. 新权限点需同时加入服务端 `PERMISSIONS`，并处理旧用户默认权限；
6. 业务变更通过 Store 领域方法和 `save()`，不要在视图中另建一套持久化；
7. 添加路由权限、核心交互和回归测试。

### 14.2 新增 API

1. 在 `server.py` 添加参数校验和路由；
2. 按需要添加 `@require_auth`、`@require_admin` 或 `@require_perm()`；
3. 写操作确认授权钩子行为；
4. 使用参数化 SQL，并在适当时写审计；
5. 对冲突、权限和参数错误返回一致 JSON；
6. 更新前端 Store/API 调用；
7. 重新生成并人工复核 `docs/api.md`，补充自动生成器无法表达的业务说明；
8. 添加正常、401、403、409/400 等测试。

### 14.3 扩展 state 顶层域

除了前端状态和服务端保存，还需评估：

- `STATE_FIELD_PERMS` 是否新增映射，否则新顶层域可能没有独立的写权限控制；
- `applyRemote()` 是否需要旧数据兜底；
- JSON 业务备份是否包含新域；
- mart 是否需要新表/列与同步逻辑；
- 全量 state 体积和冲突合并策略是否仍可接受。

### 14.4 修改数据库结构

当前没有独立 migration 框架，迁移集中在 `init_db()`：

- 使用 `CREATE TABLE IF NOT EXISTS`；
- 用 `PRAGMA table_info` 检查旧列并幂等 `ALTER TABLE`；
- 为报表字段补索引；
- 启动回填应保持幂等；
- 同时考虑旧备份恢复后会再次执行 `init_db()`；
- 发布说明必须提示“程序回滚不会自动回滚数据库”。

### 14.5 修改报表或排课

- 报表字段变更通常同时涉及 Store 对象、`mart_sync()`、mart 表结构、SQL 查询和前端视图；
- 排课版式变更主要在 `schedule_parser.py`，应增加真实样例测试；
- PDF 报告变更需同时检查前端 payload 和 `report_pdf.py`；
- 构建时保留 PyMuPDF 裁剪 hook，避免意外引入大模型文件。

---

## 15. 架构边界、风险与维护注意事项

以下是基于当前源码的工程边界，不代表本次已执行安全或运行时验证。

### 15.1 数据规模与并发

- 业务主状态为单行 JSON，每次保存会传输和序列化完整快照；数据量大时网络、内存和写锁成本会上升。
- 多客户端只通过 `rev` 和有限合并降低冲突，不是字段级协同编辑。
- 旧客户端不带 `baseRev` 仍可覆盖写入。
- Flask 使用内置 `app.run(threaded=True)`，适合当前小规模定位，不应直接等同于经过加固的生产 WSGI 集群。

### 15.2 权限与数据可见性

- `GET /api/state` 对任何登录用户返回全量业务数据；零权限或低权限用户也不等于数据不可见。
- 权限主要按页面/顶层域划分，不是按工程师、教室、日志归属做行级隔离。
- 排课读取只要求登录；上传/删除要求 `settings`。
- kb/device 授权模块限制主要在前端，服务端强模块钩子目前只覆盖 report/audit 路径。

### 15.3 浏览器与传输安全

- token 保存在 localStorage，持久且会被同源 JavaScript 读取；所有动态 HTML 拼接都必须严格转义，避免 XSS 扩大为会话泄露。
- 页面大量采用模板字符串和 inline `onclick`，新增字段时应优先使用 `UI.esc/Store.esc`，避免直接插入用户输入。
- 内置服务本身不提供 HTTPS；局域网开放时应限定可信网络，跨不可信网络需额外安全通道或反向代理。
- 静态路由有白名单，但不要自行改成暴露整个项目根目录。

### 15.4 授权与登录表述

- 宽限期只读由服务端写请求钩子实现。
- 过期锁屏由前端和服务端业务 API 阻断共同体现；`can_login()` 未被调用，不应误写成登录接口已有独立硬阻断。
- 私钥被设计为放在项目同级外部 `dhu-keys` 或 `DHU_KEYS_DIR`，运行客户端只需要公钥；不要重新生成密钥，否则旧授权会失效。
- 全量构建脚本注释仍出现“+1 年”，当前实际代码是 `AddMonths(7)`；维护时应以代码为准并修正文档。

### 15.5 备份、恢复和审计

- 业务 JSON 与完整 SQLite 备份范围不同，操作前必须确认类型。
- 数据库恢复为覆盖式，虽自动留 `pre_restore_*.db`，仍需先验证备份文件和恢复演练。
- 安装/升级默认保留数据库和有效授权，但启动新版可能执行结构迁移。
- 审计写失败不会影响主流程，可能产生审计缺口；运行日志与业务审计也需分别保留。

### 15.6 文档和脚本一致性

当前可见的维护债包括：

- README 版本和部分历史说明滞后；
- `docs/api.md` 基线较旧，需生成并人工补充；
- `store.js` 头部仍有纯前端旧注释；
- 调试 BAT 的固定密码提示与实际随机初始化不一致；
- 全量构建授权期限注释与实际 +7 个月不一致；
- 升级脚本默认安装目录仍是旧 `C:\dhu-ops`，与当前用户目录安装策略不同。

这些项目不妨碍按当前源码运行，但会影响新开发者理解和现场操作，应优先保持文档、脚本和实际行为同步。

---

## 16. 源码速查

### 16.1 最常用入口

| 需求 | 首先查看 |
| --- | --- |
| 改页面/路由 | [assets/app.js](assets/app.js)、[index.html](index.html)、对应 `assets/views-*.js` |
| 改业务规则/导入 | [assets/store.js](assets/store.js) |
| 改 API/数据库/权限 | [server.py](server.py) |
| 改排课解析 | [schedule_parser.py](schedule_parser.py) 与 `tests/test_schedule.py` |
| 改 PDF 报告 | [report_pdf.py](report_pdf.py)、`assets/views-reports.js`、`tests/test_pdf_export.py` |
| 改授权验证 | [license_key.py](license_key.py)、`server.py` 授权钩子、`tests/test_license_universal.py` |
| 签发授权 | [tools/make_license.py](tools/make_license.py)，私钥在仓库外 |
| 改桌面启动 | [launcher.py](launcher.py) |
| 改安装行为 | [installer_gui.py](installer_gui.py) |
| 改发布 | [build_release.ps1](build_release.ps1)、[build_update.ps1](build_update.ps1) |
| 改升级回滚 | [upgrade.ps1](upgrade.ps1)、[rollback.ps1](rollback.ps1) |
| 跑核心回归 | [tools/run_regression.ps1](tools/run_regression.ps1) |
| 重新生成 API 清单 | [docs/_gen_api_md.py](docs/_gen_api_md.py) |

### 16.2 关键行号索引

| 主题 | 当前源码位置 |
| --- | --- |
| 服务端运行目录、端口、监听 | `server.py:34-119` |
| 数据库初始化与兼容迁移 | `server.py:271-450` |
| mart 增量同步 | `server.py:481-598` |
| 权限点与变化域映射 | `server.py:602-662` |
| 密码、会话、鉴权装饰器 | `server.py:733-857` |
| 授权与模块请求钩子 | `server.py:951-1005` |
| 排课 API | `server.py:1080-1482` |
| 静态资源白名单和缓存 | `server.py:1486-1515` |
| 登录、改密 | `server.py:1519-1636` |
| state 乐观锁与事务 | `server.py:1639-1726` |
| 审计和数据库备份恢复 | `server.py:1770-1949` |
| 用户、组、权限 | `server.py:1952-2305` |
| 报表 SQL | `server.py:2528-2930` |
| 服务端主入口 | `server.py:2938-3001` |
| Store 保存队列和冲突处理 | `assets/store.js:385-541` |
| Store 状态加载与迁移 | `assets/store.js:599-689` |
| Store 登录与 API 封装 | `assets/store.js:3380-3615` |
| 前端路由与权限 | `assets/app.js:5-164` |
| 前端启动、改密和授权锁 | `assets/app.js:251-500` |
| UI 下载、懒加载与图表 | `assets/ui.js:118-298` |
| 教室/设备档案 | `assets/views-assets.js:1-641` |
| 排课前端 | `assets/views-schedule.js:1-612` |
| 排课 PDF 解析入口 | `schedule_parser.py:208-315` |
| PDF 报告入口 | `report_pdf.py:117` 起 |
| 授权状态与导入 | `license_key.py:195-310` |
| 安装主流程 | `installer_gui.py:512-625` |
| 安装器已安装识别与 UI | `installer_gui.py:710-1052` |
| 全量构建 | `build_release.ps1:23-269` |
| 增量构建 | `build_update.ps1:25-139` |
| 升级自动回滚 | `upgrade.ps1:69-130` |
| 手工版本回滚 | `rollback.ps1:34-136` |

---

**文档结束。** 若源码继续演进，建议至少同步更新版本基线、API 表、数据表清单、权限映射、构建/升级流程和关键行号索引。
