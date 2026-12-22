# TodoDesk

<p align="center">
  <img src="assets/icon.png" width="96" alt="TodoDesk 图标">
</p>

<p align="center">
  面向 Windows 的本地优先桌面任务管理应用，基于 PySide6 与 SQLite 构建。
</p>

<p align="center">
  <img alt="Python" src="https://img.shields.io/badge/Python-3.10%2B-3776AB">
  <img alt="PySide6" src="https://img.shields.io/badge/PySide6-6.x-41CD52">
  <img alt="Platform" src="https://img.shields.io/badge/Platform-Windows-0078D4">
  <img alt="License" src="https://img.shields.io/badge/License-MIT-blue">
  <img alt="Version" src="https://img.shields.io/badge/Version-1.3.88-orange">
</p>

## 项目简介

TodoDesk 是一款轻量级、本地优先的 Windows 桌面待办应用。它提供每日任务管理、日历计划、周期任务、提醒、历史时间轴、富文本备注与系统托盘等功能。所有数据均存储于本地 SQLite 数据库，无需账号、云服务或遥测。

## 界面预览

> 界面截图由独立临时数据库生成，仅包含合成的演示数据。

| 今日待办 · 时间胶囊 | 任务详情 · 富文本备注 |
| --- | --- |
| ![今日待办](assets/screenshots/main-light.png) | ![任务详情](assets/screenshots/detail-note.png) |

| 历史周视图 | 迷你日历 | 半点时间选择 |
| --- | --- | --- |
| ![历史周视图](assets/screenshots/history-week.png) | ![迷你日历](assets/screenshots/calendar.png) | ![半点时间选择](assets/screenshots/time-picker.png) |

## 功能特性

### 任务管理

- 提供今日、计划、逾期、已完成四类任务分组。
- 支持创建、编辑、完成、删除与撤销任务。
- 支持可选的计划开始时间与截止时间，精确到分钟。
- 支持每日、每周、每月周期任务。
- 支持图片、文件与文件夹附件，并提供图片预览。
- 提供任务历程与字段恢复功能。

### 计划与日历

- 提供主题化日历选择器，支持键盘操作。
- 选择日期后可快速选择 30 分钟时间档，同时保留精确分钟输入。
- 在任务详情中直接编辑开始与结束时间，并进行合法性校验。
- 时间胶囊根据任务状态显示距开始、距结束、逾期或完成用时。
- 提供周视图、月视图与日详情视图。
- 支持桌面周视图小组件。

### 备注与附件

- 备注支持粗体、斜体、下划线、字体颜色、文字底色与清除格式。
- 保留纯文本内容，用于搜索与摘要展示。
- 附件区域支持拖放、选择文件与粘贴剪贴板图片。

### 搜索

- 支持对任务标题、备注正文与附件名称进行模糊搜索。
- 提供相关性排序，并在标题与备注摘要中高亮匹配内容。
- 搜索结果保留与主列表一致的任务操作。

### 历史与时间轴

- 提供周视图、月视图与日详情历史页面。
- 任务条按计划开始时间、完成时间与逾期状态展示。
- 悬停卡片显示任务状态、计划、耗时与关联信息。
- 记录已完成任务的历史生命周期与任务历程。

### 桌面集成

- 常驻系统托盘，可配置关闭行为。
- 支持自定义全局快捷键。
- 单实例运行，重复启动时激活已有窗口。
- 支持桌面通知、提醒持久化与开机自启。
- 提供可选的备忘录工作簿导入工具。

### 界面与窗口

- 提供浅色与深色主题，以及多种强调色与背景色。
- 支持界面缩放、背景透明度与空闲自动淡出。
- 使用无边框窗口，提供拖动、缩放与位置记忆。
- 统一窗口、菜单、日历与弹出面板的圆角与视觉样式。

## 系统要求

- Windows 10 或 Windows 11（64 位）
- 从源码运行时需要 Python 3.10 或更高版本
- PySide6 6.x
- 可选：`openpyxl`，仅用于备忘录导入工具

## 下载与安装

请从 [Releases](https://github.com/banyeshu/ToDoDesk/releases/latest) 页面下载最新的便携版 ZIP：

1. 解压压缩包。
2. 运行 `TodoDesk.exe`。
3. 应用数据将在可执行文件同级的 `data/` 目录中创建。

便携版无需安装，也无需管理员权限。

## 从源码运行

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
.venv\Scripts\python src\main.py
```

在 Windows 上也可以运行 `run-dev.bat`，该脚本会创建虚拟环境、安装依赖并启动应用。

## 数据存储

TodoDesk 采用本地优先的数据存储方式。

| 运行方式 | 数据目录 |
| --- | --- |
| 便携版 | `TodoDesk.exe` 同级的 `data/` 目录 |
| 源码运行 | `%APPDATA%\TodoDesk` |
| 自定义位置 | 环境变量 `TODODESK_DATA_DIR` 指定的目录 |

当默认目录不可写时，应用会依次回退到 `%APPDATA%\TodoDesk`、`%LOCALAPPDATA%\TodoDesk` 与系统临时目录。数据库使用 SQLite WAL 模式，附件存储在独立的 `attachments/` 目录中。
