# 待发布变更

> 每次改动（代码、配置、文档、脚本）完成后，在这里**追加**一条，5 行以内。
> 发版时整本读完，逐条核对是否已写进 `CHANGELOG.md`，然后清空本文件。
> 只写事实，不写推理过程。历史条目不要回头修改。

当前稳定版本：**1.5.0**

## 2026-12-28 — 登录启动与托盘唤回
- **类型**：变更 / 修复
- **内容**：默认静默自启、可选前台启动、卸载时清理本程序两种命令；手动启动检查窗口可见性，处理移出屏幕、系统隐藏与延迟提示。便携构建默认改用临时目录。
- **文件**：timodesk/{app,activation,instance,startup,ui/dialogs,ui/tray}.py、tests/test_settings.py、installer/HanLin-Notes.iss、tools/make-portable.py、README.md
- **验证**：隔离设置测试 36/36 通过；升级后首次运行更新登录命令。

## 2026-12-28 — 启动对话框检查与版本资源
- **类型**：修复
- **内容**：重复打开时识别欢迎页、整库解锁窗口并激活现有模态框，补测隐藏窗口、禁用静默启动；安装包明确区分四段文件版本和三段产品版本。
- **文件**：timodesk/{activation,app,instance}.py、tests/{test_settings,test_ui}.py、installer/HanLin-Notes.iss
- **验证**：隔离探针已复现修复前两个可见窗口均被误判；影响重复启动时的窗口提示。
