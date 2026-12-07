# 待发布变更

> 每次改动（代码、配置、文档、脚本）完成后，在这里**追加**一条，5 行以内。
> 发版时整本读完，逐条核对是否已写进 `CHANGELOG.md`，然后清空本文件。
> 只写事实，不写推理过程。历史条目不要回头修改。

当前稳定版本：**1.2.0**

## 2026-12-07 — 移除导入导出入口，云同步加端到端加密

- 删掉「导入」「导出」两个子菜单与背后的 `import_zip`/`import_folder`/`_do_import`/`_import_package`/`export_zip`/`export_md_tree`/`_backup_current`/`_restore_from_backup`；拖拽只接受 `.md/.markdown/.txt`（zip 与文件夹不再导入）；欢迎页改成「开始使用」单按钮。数据层 `importer.import_export` 与 `exporter.export_zip/export_markdown_tree` 保留给测试与迁移工具，界面无入口。
- 新增 `timodesk/crypto.py`：PBKDF2-HMAC-SHA256（20 万次）派生 32 字节密钥，AES-256-GCM 加密单个文件，AAD 绑定相对路径，文件头 `HLN1` + 12 字节 nonce + 16 字节 tag。
- nonce 由（密钥, 路径, 明文 sha256）派生，同一份内容得到同一份密文：跨进程清单稳定，增量与去重照旧；内容或路径一变 nonce 就变。
- `SyncClient` 支持 `cipher`：上传前把快照原地加密再算清单，下载后先解密再校验；凭据里存 `encKey`，重开程序自动沿用。`enable_encryption()` 要求云端尚无提交，已有明文链不能中途转密文。
- 云同步窗口加「启用加密 / 关闭加密」与同步密码输入（两次确认）；未加密时明示「服务器能读到笔记内容」，加密后明示「忘了密码就解不开」。
- 测试：新增 `test_crypto.py` 30 项；全量 68/68 通过。

## 2026-12-07 — 启动不再等备份、备份不再空压图片

- 每日自动备份从 `win.show()` 之前挪到窗口出来之后 2.5 秒执行；窗口很快关掉时在 `aboutToQuit` 补做一次，当天仍会留下一份。启动路径不再被 38 MB 附件的压缩挡住。
- 备份按扩展名分流压缩：图片/音视频/压缩包直接存储，md/json 才 DEFLATE。实测同一份库 `create()` 2.4 秒 → 1.6 秒，体积 37.8 → 38.9 MB。
- `tests/run_all.py` 默认用离屏平台跑，测试不再连续弹窗抢焦点；`test_pdf.py` 仍走真实平台。
- 测试：68/68 通过（`test_backup` 15/15）。
