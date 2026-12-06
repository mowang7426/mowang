# R2 物理清理：共享协调协议

## 使用范围

删除 packages/*.json 后，快速增量出版只更新 live 索引和必要变化 assets，保留其他对象的可信历史全文证明及本轮条件 HEAD；不会因为唯一对象集合缩小就全库重读，也不会在 fast 路径物理删除 DEB。共享对象只删一个引用时 refs 改变，该对象仍需全文验证，其他对象可 carry。空仓 all-unlist 仍需独立审批。

只有后续完整审计确认最后一个 live 引用消失，才开始缺失事件；必须两个不同有效完整审计 receipt 且从首次有效完整缺失观察起至少 48 小时，才能物理删除。不是从 Git 删除时间、fast receipt、manifest garbage 时间起算。每天 03:23 UTC（北京时间 11:23）的现行 schedule 强制 full，显式 force-full、缺证明等合法 full 也可审计。理想每日成功执行时，通常从 fast 下架约 48–72 小时才删除；失败、排队、锁、main 推进还会继续延后，不是到点计时器或 48h SLA。PR/fork 回归无生产 secrets。

首次状态只以当前成功发布引用建立基线，忽略历史 managed-manifest garbage；不扫桶，不回溯旧孤儿。原 1439 个历史 GitHub deb path/blob 没有清空授权，本 PR 不清。外部 owner 不纳管，所有内容键固定为 repo/debs/<sha256>.deb。

## 共享锁及发布顺序

r2_shared_lock.py 的 production-publish.lock 使用已实测的 R2 PUT IfNoneMatch/IfMatch CAS。每个独立 owner 使用随机 token，完整文档绑定 prefix、repository、run、attempt。没有超时抢占/lease renewal。外层 Actions 锁覆盖 import→Git CAS→reload→build→publish→GC；子步骤只在读回完整 owner 文档一致后借锁，嵌套调用不重复申请/提前释放。独立 importer 上传边界和 publisher 也都持同一锁。

异常终止留下锁时 fail closed。人工恢复必须先确认原 job/进程已停止，读回 lock 和成功收据/当前索引并审计；不能在仍存活的持锁者运行时删锁。外部管理员不遵守此协议、任意直接写 S3 的程序不在本协议保证内。

每个重新引用对象发布前必须认证 HEAD、S3 全 GET/hash/Git blob、公开全 GET。缺文件拒绝发布，不用旧 inbox 凑索引。新 importer 创建的对象以不可变 object-claims/<sha>.json 证明归属；owner stamp 本身不会接管旧孤儿。

Release 仍在必要对象、变化 assets、全部索引验证之后最后写入并读回校验，managed manifest 成功后写不可变 receipts/<commit>/<run>-<attempt>.json。GC 在同一锁内认证这些字节/owner/hash、当前 Release/Packages/catalog hash 和精确分支 head，再以 CAS 更新 physical-gc-state-v2.json。这里“有效成功观察”指上述 live 内容与 receipt 阶段通过认证，不等于整个 Actions job 已成功：此前失败不确认；此后 proof-head/final gate/unlock 失败不回滚已成立的观察/删除，但绝不伪造本地成功工件。每次 DELETE 前重复 head/锁/live 证据 gate，再验内容 owner/version/sha/size；DELETE 不使用 If-Match（既有生产协议不依赖它），删除后认证 S3 HEAD 必须 404。403/412/网络失败不能当作缺失。

fast 路径在相同现场认证门禁内只做 presence journal：首次只记当前真实引用的对象，每个新增/变更/恢复对象记录自己的 present receipt。fast 消失不建立候选、不累计确认、不调用 DEB DELETE；当前受管新对象即使两次 full 之间上传又下架，也已被持久记录，后续 full 能开始缺失事件。恢复会撤销整个 pending；再次下架必须在新的 full 缺失观察重新起算 48h。external 行也更新以保护合法外部恢复，不靠 owner stamp 把它重新纳管。

状态文件路径保留，wrapper 从 schema 2 升到 3，engine 保持 schema 1 并增加逐对象 present_receipts。wrapper 额外记录 `live_manifest_sha256`，绑定最后一次已协调 publication 的完整 live manifest 原始字节。publisher 在同一锁内、覆盖 live 前保留 prior manifest 字节 SHA，协调时只与此 prior SHA 比较，不与本次新 manifest 或 proof-head 比较；每次 fast/full 都更新新绑定，即使 fast 没有任何 presence 变化。

若认证 state 的绑定与 prior live manifest 不符，说明中间可能已发布恢复但 journal 未提交，不能沿用旧缺失事件。先只把原 tracked pending 行退回待 full 审计集合，保留各自原 `last_present_receipt`，清掉全部旧时钟/确认；本轮 full 才以 confirmations=1/removed_at=now 重启，fast 则不建缺失事件。这里不是伪称本轮真的见过这些对象 present，不重写其历史 present receipt。旧 schema 2 和缺绑定的旧 schema 3 同样只做一次保守迁移；成功写入新绑定后，后续匹配的 full 不反复重置，仍可正常回收。已存在但格式非法的绑定、未知 schema、foreign owner/hash/size 或坏状态拒绝，不能借迁移扫桶、读 history/garbage 纳管孤儿。

journal GET403/412、PUT403/412 或提交成功却回包失败均传播失败、无本地成功工件，也不继续 DELETE；未提交时下一轮由绑定不符重启，实际已提交时沿用已取消恢复的状态。proof-head 尾部失败不抹掉已写入的新绑定或观察。首次完全无 state 仍只以当前真实引用 baseline，不借 prior manifest/history/garbage 重建旧候选。manifest history/garbage 及永久 processed ledger 原样沿用，前者不是物理删除授权。

GitHub inbox cleanup 在发布/GC 后才运行。不会放宽 gate 接受任意新 head：若 cleanup 或用户提交先发生，当前 GC 退出；下次 main 定时重新读取、导入、成功发布并产生新收据再清理。Git/S3 不存在绝对跨系统原子性；check 后的新 Git commit 是未发布下一代，不能等同当前线上对象。后续发布必须验证/恢复才能上线。

## 保护窗口、客户端缓存与恢复

共享多记录只删除一个管理记录不会删除内容；每次认证出版的恢复引用通过 journal 取消整个候选事件。若 live 恢复已发布而 journal 失败，下一轮通过 prior-manifest 绑定不符废弃旧时钟，不能跨过恢复继续累计；再次下架须由新的 full 缺失观察从零计时。认证旧 schema 2/无绑定旧 schema 3 仅按上述保守规则迁移；未知 schema/foreign state、权限/owner 不符、head 改变或锁丢失均拒绝。生产固定 48h，R2_GC_TEST_NOW 只允许硬编码 catalog-e2e/r2-gc-* 独立 scope。

历史 snapshots 索引保留不等于其引用对象无限保留：最后线上引用下架后保护期至少 48h，超过窗口回滚旧索引可能下载失败。短域/客户端曾配置一年 immutable 缓存，无法远程删除设备已有副本；S3 HEAD404、canonical curl404 表示源端实体/公开新请求不存在，不代表已清除客户端本地副本。

误删/主动恢复：保护期内恢复 JSON 并成功发布可取消候选；如果对象已物理删除，必须从备份或 Git 历史找回同 SHA 的原始 deb 重传，随后恢复管理记录并重新发布。仅恢复 JSON 不恢复字节，publisher 会 fail closed。不要假定 R2 启用版本恢复（现权限无法查询 Versioning）。旧 Git 历史并未因清当前树而缩小。

## 验收

本次须运行全部相关 Python/Node 离线回归，特别验证 fast 恢复后 5 秒再下架不删、新 managed 在两次 full 之间新增/下架最终回收、旧 pending 重新起钟、两个独立完整缺失观察、owner/403/412/head/锁门禁和 pointer 前后失败分界。详见 WORK-REPORT.md 的实际结果，mock 不是生产性能或真实 R2 写测证明。

后续真实隔离试验须另行批准具体 branch/prefix/owner/额度/允许动作，使用独立的成功 workflow 轮次验证 baseline→subset unlist→restore→re-unlist；不能在同一尚未成功的 job 中 mock Actions provenance 冒充 warm。尚未授权真实 R2 写、DELETE、dispatch、部署或修改变量，本修复没有新增带凭据的运行入口。原有隔离 GC 驱动中的破坏性步骤也不得未经单独授权执行。
