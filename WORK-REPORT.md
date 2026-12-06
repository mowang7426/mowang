# WORK REPORT — fast catalog unlist / delayed managed-DEB GC

## B1 接续修补（2026-12-06，本轮仅离线）

独立审查的 journal 失败恢复窗口已定向修补：schema3 wrapper 记录 `live_manifest_sha256`，publisher 传入覆盖前 prior manifest 原始字节 SHA；旧绑定不符或旧 schema2/无绑定 schema3 时，原 tracked pending 保留历史 present receipt、废弃旧时钟/确认，full 从 now/1 重启，fast 仅保存待审计行。每次 fast/full 更新绑定，包括 presence 未变化的 fast；匹配后不反复重置。

本轮最终三套离线回归：incremental **75/75**、physical **22/22**、shared **20/20**，共 **117**，`git diff --check` 通过。新增覆盖 state GET403/412、PUT403/412、已提交但报错、pointer 尾部失败、首次 baseline 未提交/不确定提交、schema2 与旧 schema3 的 full/fast 迁移、非法绑定和连续 full 不重复起钟。未重跑此前 390 Python / 68 Node 全套，留主线程复核。

原 B1 探针修补前可复现 5 秒误删；修补后原“removed_at 仍为1”的漏洞断言不再成立。保留原探针与原证据；单独 `late-restore-state-failure-fixed.py` 验收通过：172796 起新钟/确认1；172801 与345595均保留；345596（新48h）才删 fake DEB。完整交接记录在 `/var/minis/workspace/mowang-unlist-evidence/B1-FIX-HANDOFF.md`。

没有 commit/push/PR、远端 API 写、dispatch/merge/cancel、生产或真实 R2 写删、真实锁操作。本节是本轮增量结果；下文原工作报告的全套/PR待填项仍由主线程负责。

## 范围与基线

- 仅开发、离线回归、独立分支及 PR；没有 merge、deploy、dispatch、cancel、disable、改仓库变量、强删锁或真实 R2 写/删。
- 开发前重新 GET `commits/main`，确认为 `16b3650d87ab43a4e5db25b78ef4f93172581098`。使用新目录 `/var/minis/workspace/mowang-unlist-fix`，未重置已有 dirty 目录或修改其他代理文件。
- Git HTTPS 在本环境发生 SSL EOF，改用 GitHub API 获取同一提交：重建原始签名 commit/所有 tree 并逐一核验 Git SHA，稀疏检出代码、静态资源和文档；catalog-state 原始基线仅按同一提交的精确 blob SHA 补齐供只读测试，所有数据与 base 完全一致；未修改生产 packages、catalog-state 或预生成索引。提交/PR 通过 Git database API 传送，父提交固定上述 main，完整 base tree 保留所有未改路径。

## 实现

1. `scripts/publish-r2.py` 不再因父 proof 的对象集合缩小清空 trusted；输出 `INCREMENTAL UNLIST DELTA`。剩余每个对象仍必须符合原 SHA/size/refs/source Git blob/owner 及本轮同 ETag 条件 HEAD。新增、变更、refs 变化、force_keys 仍全文验证；没有修改 proof 验证器或放宽绑定。
2. 下架不是 no-op：仍重建和校验 live Packages/所有压缩索引/Release，必要变化 assets 先完整验证，Release 仍在必要对象/asset/索引门禁之后。manifest history/garbage 和永久 processed ledger 保留，旧 source token/inbox 不复活记录；carry-only 不能授权清 inbox。
3. fast 保持 manifest `physical_gc_enabled=false`，不调用 DEB DELETE，不把 fast 缺失算成完整缺失确认。新增认证 presence journal：在原非接管共享锁和 receipt/manifest/current-main/live-index/owner 门禁内，仅记录当前受管 present、逐对象 present receipt，以及恢复取消候选。因此 fast 新 managed 上传→fast 下架→期间没有 full 的对象也不会漏记；后继 full 能开始回收事件。external 当前行也覆盖旧 managed 状态，不能重新纳管。
4. GC 状态文件路径 `physical-gc-state-v2.json` 不变，wrapper schema 升为 3，engine 仍为 1，增加 `present_receipts`。认证旧 schema 2 的 pending 可能跨过旧代码漏记恢复，迁移不沿用成熟时钟：只把原已纳管候选退回已见 present，清旧确认/时钟；下一次有效 full 缺失从 confirmations=1 / removed_at=now 重启。未知 schema/foreign/damaged state 拒绝，未扫桶、未从 history/garbage 纳管孤儿。
5. full 验证前后同样执行 gate，单批最多 2 个对象且 catalog size 总计不超过 64 MiB，超大单对象独占一批；最多两个 full worker。条件 HEAD 失去 carry 资格时也只进入该双 worker lane，不会在 8 个 HEAD worker 内直接全文回退。过期 main/锁丢失/读错误后不提交后续批次、不写 live 索引/Release。
6. schema-2 publication proof、implementation fingerprint、receipt chain、MAX_DEPTH、祖先与 Actions provenance、owner/public GET/完整证据/ETag/Release 门禁均保留。本次实现变化会合法触发新的 full baseline；不通过修改指纹绑定强行 warm。

## 物理回收的精确定义

- 至少两个不同 receipt SHA 的有效完整缺失观察；共享 DEB 只有最后一个当前 live 引用消失才缺失。恢复引用持久撤销整个旧事件，之后再次下架重新完整计时；managed 恢复与合法 external 恢复均有回归。
- 48h 从**首次有效 full 缺失观察**起算，不从删除 JSON commit、fast receipt、manifest garbage 时间起算。daily schedule 为 03:23 UTC / 北京时间 11:23；理想每日成功审计时，通常从 fast 下架约 48–72h，排队、失败、main 推进或锁还可更久，不保证刚好 48h。
- 使用既有 live 内容阶段成功语义：对象/索引/manifest/不可变 receipt 已完成并经现场认证才观察。公开索引等此前失败不计；之后 proof-head/final gate/unlock 失败不回滚有效观察或已完成删除。这不是两次最终 Actions-successful job；失败尾部仍无本地成功工件、下一轮因 manifest/proof-head 不匹配合法 full。
- 最终删除仍需 managed、严格内容键、本源 owner/version/hash/size、无当前引用、共享锁/current main/当前 receipt/manifest/Release/Packages 全部门禁，删除后认证 HEAD404。403/412/网络错不当作缺失；不依赖 R2 条件 DELETE、不加 TTL 抢锁。
- manifest history/garbage 兼容记账不充当 GC 授权；首次只记当前有引用对象和本次新增有效 present，未扩大历史孤儿删除授权。

## 及时性与风险

full 早停是请求/字节投递预算，不是秒级停止承诺。已经阻塞的认证 GET/公共 curl 不会被强制打断，既有 `--max-time 1800`、重试预算、SDK 超时保留；大对象及在飞 I/O 仍可延迟退出。没有修改 `cancel-in-progress`、非接管锁或队列策略。固定 live Packages/Release 多对象写入及 CDN/客户端缓存也不是原子事务。现有同包旧版 10 条保留，不将仅删某版本误报为整个 Package 名称消失。

## 本地回归实绩

补丁后主线程完整复跑：**397 项 Python、68 项 Node 全部通过**（16 个 Python 文件、3 个 Node 文件）；`compileall` 与 `git diff --check` 通过。B1 最终独立复核未发现新增阻断，故障序列证实新 48h 差一秒仍保留，到期且第二确认成立才回收 fake DEB。所有 Python 测试以移除凭据环境运行，额外禁止 Python TCP socket.connect；测试只用本地临时 Git、fake S3/公开读及本地构建工具。Node 测试没有 R2 凭据。未把 mock 当真实 R2 E2E 或线上速度证明。

## PR / CI

待提交后填写。CI 只允许正常 PR 的只读回归；未补 dispatch。

## 首次 baseline 与后续验收/部署需求

1. 本 PR 可审阅不等于部署批准；merge/deploy、任何正式 dispatch 和真实 R2 写测仍须单独明确授权。既有增量变量已启用，本次不改变量。
2. 合并获批后，首次出版因 fingerprint 变化必须合法 full，完成新 proof baseline，并保守迁移旧 pending。此轮仍慢，不能宣传补丁后的第一轮立即快速。
3. 后续验收须在新 baseline 成功后测：四个唯一对象删子集、共享 refs 变化、新 blob/import full、旧 inbox 不复活、changed assets 在 Release 前、压缩索引与强制 full 一致、自然 main 前进/锁丢失有界停止。
4. 真实隔离 runner 计划（未执行、未新增凭据入口）：先单独批准字面 branch/prefix/owner/流量/保留及允许动作；沿用严格 isolated_scope。独立成功 workflow 轮次依次做 full baseline→fast 新 managed→fast unlist→full 缺失观察→fast restore→fast re-unlist→新的完整保护期，保存 mode/summary/请求字节数、索引摘要、receipt/state/门禁与时间。不能在同一未结束 job mock succeeded 冒充 warm。真实 DEB DELETE、时钟注入、锁操作的允许范围必须另行批准；既有隔离 GC 驱动不可未经授权整段运行。
5. 生产只读验收须区分 origin 索引版本、短源/CDN 与 Sileo 本机缓存；记录下架 commit、首次 full 缺失时刻、第二确认及实际删除，而不是只看包名或承诺 48h SLA。
