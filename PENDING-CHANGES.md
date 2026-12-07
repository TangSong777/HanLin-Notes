# 待发布变更

> 每次改动（代码、配置、文档、脚本）完成后，在这里**追加**一条，5 行以内。
> 发版时整本读完，逐条核对是否已写进 `CHANGELOG.md`，然后清空本文件。
> 只写事实，不写推理过程。历史条目不要回头修改。

## 2026-12-07 — 同步状态文案与测试运行器

- `autosync.status_text()` 的 `diverged` 文案改准确（现在下一趟会自动合并，不再说「两份内容都已保留」）。
- 新增 `tests/test_autosync.py`（11 项）把 pushed/pulled/same/unpaired/diverged/merged/去重/unknown/空输入的文案全部钉住，防止以后又出现「暂无法确定」兜底吞掉新状态。
- `tests/run_all.py` 单条用例失败时自动重跑一次：`test_undo` 这类依赖真实按键与焦点的用例在连跑几十个窗口后偶尔会漏一次，重跑仍失败才算回归。

## 2026-12-07 — 解析密码不能被静默覆盖

- `SecretVault.set_password()` 新增 `replace` 参数：库已经设过解析密码时直接调用会抛 `SecretError`，不再静默换掉校验值让旧密文永久解不开；`change_password()` 内部显式传 `replace=True`。
- `VaultDialog` 的「设置密码」分支捕获这个错误并显示在对话框里，而不是抛到界面外。
- `app._maybe_encrypt_passwords()` 区分两种情形：设过解析密码却还有明文（迁移中断或手工改过 `library.json`）走「先解锁 → 补加密」，绝不再走「设置密码」覆盖校验值；没设过才提示新建。
- `tests/test_secrets.py` 55 → 59 项（已启用时被拒、被拒后旧密码仍有效、显式 replace 可覆盖、覆盖后旧密码失效）。

## 2026-12-07 — 备份要带上解析密码的校验值

- `backup.create()` 现在把 `settings.json` 一起打包：`vault_verify` 存在里面，缺了它换台机器恢复备份后 `HLP1:` 密文就变成解不开的死数据。
- `backup.restore()` 补回 `vault_*` 校验值（目标已有自己的解析密码时不覆盖），用户恢复备份后仍能用自己的密码查看账号密码。
- `backup.restore()` 修一个真 bug：备份来自未加密时期时，目标残留的 `vault.json` 会把明文当密文解；现在清单跟着备份走（有就覆盖、没有就删掉）。
- `dialogs.BackupDialog._restore()` 恢复后重建进程内的 `SecretVault`，界面不会误判「还没设过解析密码」。
- `tests/test_backup.py` 12 → 26 项（备份含 settings/密文、换库恢复带回校验值、已有校验值不被覆盖、未加密备份恢复到加密库）。

## 2026-12-07 — 加密方式对不上时给出能照做的提示

- `sync.py` 新增 `_decrypt_or_explain()`：`pull()`/`merge_remote()` 下载后先核对暂存库是密文还是明文，对不上就抛带 `code` 的 `SyncError`（`remote_encrypted` / `remote_plaintext` / `decrypt_failed`），文案直接说该去设置里做什么，不再掉到「library.json 无法解析」。
- `sync.py` 关闭端到端加密改为「保留钥匙 + `encOff` 标记」，`enable_encryption()` 支持用同一个密码把加密接回去；关掉期间推过明文（`encPlainPushed`）则拒绝重开，避免同一条链混两种形态。
- `tests/test_sync.py` 新增 `TestEncryptionMismatch` 5 项（密文/明文不匹配提示、关掉再开、密码不一致、明文推送后不能重开）。

第 4 轮只动这几处，`test_sync.py` 23/23、全量 72/72、`pyflakes` 干净。

当前稳定版本：**1.2.0**

## 2026-12-07 — 两套口令分开命名，整库加密的边界补测

- 改：整库加密与账号密码保护都用「解析密码」这个词，但它们是两个独立口令（`vault.json` 与 `settings.json` 各存一份校验值），用户会拿错。整库加密一侧统一改称「整库密码」（确认框、输入框、启动解锁、错误提示），并在两处提示里互相点明区别：整库密码保护全部笔记，解析密码只管账号笔记里的密码。
- 测：`test_vault.py` 新增「运行中开启整库加密」一组——开启后库对象仍能读到明文、后续保存写成密文且内容不丢、加密期间的历史版本也是密文、新进程未解锁时读到空库并记下原因、解锁后正文与历史版本都能读回。
- 说明：解锁状态在进程内共享（`Library` 与界面里的 `DataVault` 共用同一把钥匙），所以「没解锁」只能在新进程里验证，测试用子进程复现用户重启程序时的处境。

## 2026-12-07 — 云同步的两个数据安全修复

- 修：`pull()` / `merge_remote()` 之后没有刷新客户端持有的 `Library` 对象。下一次 `push()` 会先 `library.save()` 落盘，于是用「切换前读进内存的旧数据」覆盖掉刚拉下来或刚合并出来的笔记——表现为拉取后一推送，新内容又消失。新增 `SyncClient._refresh_library()`，整库切换与三方合并之后都重新对齐磁盘。
- 修：本机记住的基准提交在服务端不存在时（被清理、换过服务器、凭据被改过），`_base_snapshot()` 抛出 `InvalidCommitError`，整个合并失败、状态卡在 diverged。改为降级为「谁新用谁、另一份留副本」，并记一条日志。
- 测试：`test_sync.py` 新增 `TestMergeConvergence` 三例（连续两轮分叉收敛且副本不重复膨胀、基准提交缺失时降级合并、合并后基准推进到最新 head），18 个同步用例全部通过。

## 2026-12-07 — 密码链路的三处加固

- 修：改解析密码时不会重加密已有密文，换完口令旧密码就永久解不开（而界面还提示「已更新」）。新增 `Library.rekey_passwords()`：先解旧密文、换密钥、再逐条重新加密；解不开的条目原样保留，不会被清空。`VaultDialog` 的修改模式只校验旧口令，换密钥交给调用方在重加密之后做。
- 修：`DataVault.init()` 重复调用会把已加密的文件再加密一层，旧密钥无处可寻，整库报废。加上「已加密则拒绝」的保护。
- 新增「重置解析密码（忘记口令时用）…」：彻底忘了口令时的救援入口，明文确认条数后清空已加密的密码并允许重设，不再需要手改 `settings.json`。
- 测试：`test_secrets.py` 55 项、`test_vault.py` 全部通过。

## 2026-12-07 — 密码「隐藏」按钮不响应
- 修：「查看」按钮的文字变成「隐藏」后仍然连着 `_view_password`，点下去只是把明文又显示一遍，视觉上像没反应（还会重置 45 秒计时）。改成一个入口 `_toggle_pw_view()` 按当前状态分发。
- `tests/test_pwui.py` 补 7 项真实点击测试（点一下显示、再点一下收起、连点两下回到遮罩）。
- 去掉复制密码后的剪贴板定时清空（用户明确不要这个保护）：复制就是复制，程序不再替你清剪贴板。

## 2026-12-07 — 密码查看与隐藏的四处修复

- 修：打开账号笔记时把 `HLP1:` 整串密文塞进密码输入框（可被框选复制，点「查看」反而还要再解锁）。密码框现在只由遮罩/占位符状态机管理。
- 修：`_reset_password_widget()` 直接改写 `self._loading`，会把批量加载中的 `set_note` 打断，导致半加载状态被写回。
- 修：明文显示态输入框可编辑但改动不写回；改为 shown 态只读。
- 新增：窗口失去焦点立即把明文收起。
- 新增 `tests/test_pwui.py`（50 项，真实控件交互）。

## 2026-12-07 — 账号密码改解析密码加密

- 新增 `timodesk/secrets.py`：账号密码不再明文落盘，改为 `HLP1:` + AES-GCM 密文（AAD 绑定笔记 id，挪到别的笔记上解不开）。密钥 = PBKDF2-HMAC-SHA256(解析密码, 固定应用盐, 20 万次)，同一份内容同一 id 密文稳定，云同步的去重与增量不受影响。
- 界面：账号名与备注照旧直接显示；密码默认遮住，点「查看」要输解析密码，明文只显示 45 秒后自动隐藏；「设置/修改」也要在解锁态下才能写回。
- 数据菜单新增「账号密码保护…」用来设置或更换解析密码；旧库第一次打开会在窗口出来后提示一次性迁移，迁移后 `library.json` 里只剩密文（`password_plain` 只在内存，`Note.to_json()` 落盘时剔除）。
- 云同步的安全扫描（`find_unsafe_content`）放行 `HLP1:` 开头的值，因此没开同步加密也能上传。
- 忘记解析密码 = 这批密码解不开，笔记本身不受影响。没有做 Windows PIN/Hello 校验：那需要 WinRT projection，打包体积与稳定性代价大。
- 测试：新增 `tests/test_secrets.py` 37 项（迁移幂等、错口令、换 id 解不开、落盘无明文、账号名仍明文、安全扫描豁免）。

## 2026-12-07 — 整库加密与账号密码解析密码

- 新增 `timodesk/vault.py`：`Data/` 里的 `library.json`、`notes/*.md`、`history/**` 全部以 `HLNV + nonce + AES-GCM` 密文落盘（AAD 绑定相对路径，换个文件名就解不开），明文清单 `vault.json` 只存 KDF 参数与校验值。密钥 = PBKDF2-HMAC-SHA256(解析密码, 固定应用盐, 20 万次)，不同电脑用同一口令能解开同一份数据。附件目录不加密（界面要直接加载图片，加密后每次都得解密到临时文件）。
- 保留目录结构而不是打成单个 vault 文件：改一条笔记只重写一条，不必每次重写整库（1009 条实测 3.3 秒、还怕断电）。
- 解锁状态按数据目录在进程内共享（`_UNLOCKED`），`Library`、同步、备份各自新建的 `Vault` 实例共享同一次解锁；启动时先问解析密码再 `Library.load()`。
- `Library` 新增 `_load_text`/`_dump` 两个加解密读写入口，`load/save/content/set_content/restore` 全部改走它们；`NoteHistory` 接受 `vault` 参数，历史版本同样加密。
- 备份把 `vault.json` 一并打包，恢复时一起还原（否则备份里的正文解不开）；`backup.create()` 与 `restore()` 同步调整。
- 云同步加守卫：`status/push/pull/merge_remote` 检测到整库加密直接抛 `SyncError(code="data_vault_enabled")` 并提示改用同步自带的端到端加密。整库密文上传后另一端需要同一个整库口令，而校验与合并都依赖明文结构。
- 界面：数据菜单新增「整库加密…」（开启时输入两次解析密码并提示忘了打不开、关闭时二次确认并还原明文）；启动时 `_unlock_data_vault()` 最多三次口令尝试。
- 测试：新增 `tests/test_vault.py` 26 项；`test_backup.py` 17 项、`test_history.py` 18 项、`test_secrets.py` 37 项通过；真实库副本演练：1012 条笔记 / 34 主题 / 1032 个文件，加密 3.34 秒，重开正文完全一致。

## 2026-12-07 — 云同步冲突改为逐条合并

- 原来 `sync_once()` 遇到分叉只把状态报成 `diverged`，什么都不做；`pull()` 是整库覆盖，本地未上传的改动只能到 `.sync-backup-*` 里手工找回。新增 `timodesk/merge.py` 做三方合并（基准 = 上次同步的提交），并把 `pull()` 换成 `merge_remote()`。
- 合并规则：一边改就用那一边；两边都改则「更新时间新的留在原 id，另一版另存为标题带（冲突 MM-DD HH:MM）的新笔记」；一边删、另一边没动才跟着删；附件与历史取并集，同名不同内容加 `-2` 后缀；悬空主题落到「（未分类）」。
- `PullResult` 增加 `merged/conflicts/copies`；`sync_once()` 的分叉分支返回 `state="merged"` 并在合并后自动把结果推回云端（推送失败不算同步失败，下一轮重试）。下载期间本地又改动会抛 `SnapshotUnstable` 放弃本次合并，两份都保留。
- 自动同步与云同步窗口都认 `merged` 状态：同步后刷新界面，提示里写清合并了几条、其中几条留了副本。
- 测试：新增 `test_merge.py` 33 项、`test_sync.py` 加一个分叉合并用例（15 个用例全过）；全量 69/69 通过。

## 2026-12-07 — 库体检与并发保存修复

- `store.save()` 与 `store.set_content()` 的临时文件改用 `tempfile.mkstemp` 唯一名（原来固定为 `library.json.tmp` 与 `<id>.md.tmp`）。自动同步线程与界面线程同时保存时会撞同一个临时文件，`Data/error.log` 里的 `FileNotFoundError: library.json.tmp -> library.json` 即此。`_replace_retry()` 另外把「源文件已被对方搬走、目标已存在」视为成功。
- 备份拆成两类：含附件的完整备份每天一份、保留 2 份（`-full.zip`）；其余每日快照只含索引、正文与历史，约 1 MB、保留 5 份。新增 `backup.need_full()`，`_schedule_backup()` 据此决定这一轮打不打附件。此前按「每份 38 MB × 7 份」会涨到 270 MB。
- 真实库（1009 条）体检与修复：7 张图片的 `note.images` 仍是导入时的 URL 编码文件名（磁盘上是解码名），预览里裂开——已按 `unquote` 还原，130 条图片引用现在全部指向真实文件；清掉 6 份 0.57 MB 的旧版备份（不含附件，已被新备份覆盖）。体检结论：md 与条目 1:1、无孤儿、无悬空 `topic_id`、无未引用附件。
- 设备凭据清掉 5 条 `127.0.0.1` 测试残留，只留 `https://sync.yanghanlin.cn`（该条目 `baseCommit` 为空，即云端从未收到过内容，正好可以先启用加密再首传）。
- 测试：`test_backup.py` 改测两类备份的保留与 `need_full()`，17 项；全量 68/68 通过。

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
