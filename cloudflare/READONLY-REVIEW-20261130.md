# 2026-11-30 只读云核查与最小审批

用户豁免另做 Worker 备份；本次不再将备份作为新要求。豁免不代表允许覆盖未知代码。所有 Cloudflare 请求均为 GET，没有创建资源/绑定/部署。

## 已确认线上事实
- Pages mowang-repo，项目 ID `554a57f2-19b7-452c-9cbe-a26f128a0d88`。
- 正式部署 `1c118693-8179-4b29-b115-1efd581d33e9`，2026-11-13T23:05:15Z，ad_hoc main，无 commit hash，状态 success。
- 实际内部脚本 `pages-worker--23990352-production`；活动 Worker deployment `92f0233c-f9e2-4c05-b668-6359a7de129a`，版本 `08383f70-491b-4217-ae42-eaf5b4afadc9`，100% 流量。
- 版本 etag `6f5c18f32dc736798856dc319fc8240303c577c6f18f924f984fe94c3372b139`，fetch handler，compatibility_date 2026-11-13，无 flags。
- 版本实际 bindings：REPO → mowang-debs，及 CF_PAGES/BRANCH/COMMIT_SHA/URL 系统变量；没有 D1。
- 项目 production/preview 配置 REPO → mowang-debs，usage_model standard，fail_open false，env_vars 空；部署版本元数据 usage_model bundled。不能把 usage_model 当付费订阅证据。
- 唯一公开项目域名 mowang-repo.pages.dev；没有普通 Workers scripts 列表项。
- D1 数据库 0；R2 桶只有 mowang-debs；无现成隔离测试桶。
- subscriptions 唯一条为 R2 Paid/PAYGO；未发现 Workers Paid 订阅。standard/account-settings 和 standard/pricing 返回 standard:true，不能单凭此断言已付费或账户当天余量。

## 尚未取得的在线源码
已读官方 Dashboard 函数页及 Wrangler 源码下载实现，尝试标准 script/service content/v2、Pages functions/compiled 等 GET。普通 content 返回 405，service content/v2 返回环境不存在，Pages compiled 返回未上传Functions配置；versions/{id}/content 实际仍返回版本元数据，不是源码。没有把这些结果或旧本地码冒充在线源码。当前 candidate Worker 仍标 historical/unverified，不允许以此覆盖生产。需找到 Pages advanced-mode bundle 的合法只读导出入口，或用户提供其实际模块；无需再做备份。

## 离线接线已补齐，默认关闭
`details-publication.json` 提交为 enabled:false。显式开启时统一 catalog-projection 用于 catalog-build render/validate/prospective、publisher、receipt、cleanup/gate；原 catalog.render 保持原字节语义。网站组装生成保留命名空间资产，publisher 在任何对象写入前逐字节核对完整资产集合、随后通过原 put_verify 对每个静态对象执行S3/public完整验证，manifest记录全资产hash/size。receipt再次验证资产与manifest覆盖。CAS提交绑定扩展到配置、生成代码和模板。没有关闭原索引等值门禁，没有更改锁、48小时GC或账本政策。

## 官方公开额度（不是账户实时剩余额度）
来源 https://developers.cloudflare.com/d1/platform/pricing/ 与 https://developers.cloudflare.com/workers/platform/pricing/ ，本次实时读取。
- Workers Free：100,000请求/日，10ms CPU/次；D1 Free：5百万rows read/日、10万rows written/日、5GB总存储、10库。超额会失败，不自动无限免费。
- Workers Paid：最低$5/月，含1000万请求/月与3000万CPU毫秒；请求超额$0.30/百万、CPU超额$0.02/百万毫秒。
- D1 Paid：含250亿reads/月、5000万writes/月、5GB；超额$0.001/百万reads、$1/百万writes、$0.75/GB月。
- 一次UPSERT不等于一个计费row；Range/重试/检查器会放大写入。需要D1 meta实际测量。
- 全量详情初次约3626个小资源，每次严格发布均有PUT/S3 GET/public GET/HEAD验证，增加R2 Class A/B和Worker请求；不承诺现有账户剩余额度或零账单。

## 最小待批准动作
A. 隔离真实云测试（不碰正式项目、桶、路由）：新建 `mowang-details-stats-review` D1；新建 `mowang-details-stats-review` R2桶；上传一份明确合成Deb/测试资产；部署仅workers.dev的 `mowang-details-stats-review` Worker，绑定仅这两个隔离资源，启用测试统计。跑不超过100个HTTP请求，记录D1 rows_read/rows_written和R2操作、GET/HEAD/Range/503等。资源和代码部署可删，少量已发生计费不可撤回；不升级套餐，无生产流量切换。需批准创建资源、测试绑定、测试部署及该上限。
B. 生产最小改动另行审批：取得实际线上源码后才移植；创建生产D1/迁移、添加STATS_DB、生产Worker部署、启用开关；详情发布配置enabled:true并触发原严格生产流水线。不能把A批准当B批准，不能因为PR测试通过就自动合并或部署。
C. 回退：详情配置关闭后从最新catalog重建；统计开关关闭并撤候选逻辑。保留最新processed/catalog/R2 Deb和统计库；不恢复旧账本、不DROP数据、不改GC。Worker回退不要求另做备份，但必须有可核实的目标版本/源码，不得凭旧本地文件覆盖。
