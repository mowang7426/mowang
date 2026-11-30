# 在线 Pages 源码取得、原产物溯源及最小移植评审（2026-11-30）

## 结论：有所推进，在线源码门仍未通过

当前仍没有从 Cloudflare 读回正式 Pages advanced-mode Worker 模块。普通 Worker 的 multipart 下载成功经验不能直接套用内部 Pages script；200 的版本/部署/build_metadata JSON不是源码。没有因此部署生产，也没有新增资源。

新的、可核验的进展：找到了**与当前正式部署ID相同的原上传脚本及回执**，而非仅凭“历史文件看起来一样”。并用可逆补丁SHA256约束及27场景行为比较，将候选相对原上传产物的最小差异锁定。该证据仍不等同于当前在线模块逐字节读回。

## 有限、合法只读调查

复核之前已失败的script/service content、Pages compiled等记录后，没有重复几十个猜测路径。本轮查看官方Dashboard Functions页、前端Pages路由表及官方workers-sdk源码下载实现，最多补查以下5个管理GET：

| 账户下路径 | 结果 | 含义 |
|---|---|---|
| workers/scripts/pages-worker--23990352-production（Accept multipart/form-data） | 404 / 10007 | 没有普通Worker下载对象 |
| workers/scripts/pages-worker--23990352-production/content/v2 | 404 / 10007 | 没有可读模块响应 |
| workers/services/pages-worker--23990352-production | 404 / 10090 | 不是可由普通service接口取得的对象 |
| pages/projects/mowang-repo/deployments/1c118693-8179-4b29-b115-1efd581d33e9 | 200 JSON | 部署元数据，不是bundle |
| 上一部署/build_metadata | 200 JSON | 仅redirects、headers、deploymentId、failOpen，无代码 |

官方Wrangler `downloadWorker` 先GET普通Workers service取得default_environment，再取`/workers/services/{name}/environments/{env}/content/v2`。当前Pages内部脚本在第一步已经404，不能据此承诺`wrangler init --from-dash`可导出本Pages部署。官方Dashboard Functions页仅显示绑定、实时日志等；本轮没有发现实际可用的导出按钮，不编造“控制台一定能下载”。

版本GET仍可读，活动版本`08383f70-491b-4217-ae42-eaf5b4afadc9`的script etag为`6f5c18f32dc736798856dc319fc8240303c577c6f18f924f984fe94c3372b139`。未核实该etag算法，不能拿它等同于模块SHA256，也未将其当源码。

## 原上传产物证据链

没有再次备份Worker，没有把远端源码另存为备份。

- 现有原产物：`/var/minis/workspace/short-source/_worker.js`，3602字节。
- SHA256：`2ce5c8034492393d2db9a5e120fac212b44f742ce9820d64be8c0b3bb1d18627`。
- 原`deploy-js.txt`内嵌code逐字节等于该文件。其请求将模块以`_worker.bundle`上传到此Pages项目。
- 原`deployment.json`回执时间2026-11-14 07:05:16 +08:00，部署ID为`1c118693-8179-4b29-b115-1efd581d33e9`。
- 2026-11-30 07:47 UTC重新读取，当前canonical部署仍是同一ID。
- 这关联的是本地保存的上传代码和回执；尚未独立读回当前线上字节，不将证据强度夸大为源码一致。

## 候选的最小差异

相对该3602字节原产物，候选运行时只增加：

1. import独立stats模块；fetch增加ctx。
2. 原路径/方法校验后调用只读stats API；原下载allowlist和固定`repo/`前缀不改。
3. CSS/JS缺省MIME补充，避免详情资产被当作octet-stream；已有R2元数据不覆盖。
4. 在原CAS保护的R2 body成功返回点构造Response，再调用异步countResponse。

原GET/HEAD、Range/If-Range、304/412/416、ETag、Last-Modified、缓存、CAS变化503等路径保持。统计不会触碰upload/catalog/ledger/CAS发布门禁、锁或GC。

`test-provenance.mjs`反向撤去这些精确补丁后，要求剩余源码SHA256与原上传产物完全相同。不在仓库复制一份Worker作为新备份。

新增30项测试：1项可逆补丁身份、27个关闭统计的完整响应/正文/headers/R2调用等价场景、2项CSS/JS仅MIME差异。与既有38项一起，本地68/68通过。这里的“等价”只相对于已保存上传产物，不相对于未读回的线上源码。

## 已授权隔离状态与预算

前轮34次功能HTTP请求；本轮没有追加云端功能请求，累计仍34/100、剩余66。没有必要为文档/注释/离线测试改动重复部署。review保留前轮云测版本，STATS_ENABLED仍false；数据库仍保留合成6计数。新PR提交不冒称已云端部署的版本。

## 真正解除源码门的替代路径

A. 通过Cloudflare官方支持请求只读提供该**精确部署的advanced-mode _worker.bundle或模块内容**，指定account/project/deployment/script/version IDs。请求只读导出，不创建新部署、不修改任何绑定或套餐。不是要求用户重复备份。

B. 若用户持有原始构建产物/部署归档，可提供与当前部署对应的模块及部署证明；优先使用现有上传产物证据链进一步核实。若Cloudflare无法导出，采用该原产物作为生产基线必须另获用户明确风险接受；此时只能称“用户接受的可追溯原上传产物基线”，不能称“在线源码已验证”。

C. 若以后控制台出现可用导出功能，应只导出上述既有部署并核对实际响应为multipart/JS模块。版本JSON、截图或更多黑盒200不解除源码门。

## 最小生产确认文本（未执行）

“批准在先取得并核验当前Pages实际模块、或我另行明确接受可追溯原上传产物作为基线后，仅为mowang-repo创建生产D1 `mowang-details-stats`并执行已审迁移；保留REPO→mowang-debs，只增加STATS_DB及STATS_ENABLED=false，部署经最小差异评审的Pages bundle。默认关闭部署验证通过后，须我再次确认才可打开STATS_ENABLED。不得升级套餐、修改生产域名、合并PR17、启用详情关联、改上传/账本/CAS/锁/GC或删除资源。”

创建D1/关闭态部署和打开统计分开批准，关闭态仍有Worker/R2请求成本；开启后GET/Range/重试/机器人每次写D1，API读及长期日行扫描另计，超额可能漏计。review真实14读/8写只是小样本，不是生产账单预测。以上确认文本不构成已获批准，也不触发任何生产命令。
