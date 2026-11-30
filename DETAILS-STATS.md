# 自动详情与下载请求统计

## 2026-11-30 正式激活批准（取代下方历史审批状态）

用户已明确批准评审并合并 PR17、启用自动详情，并通过既有严格 publisher 将详情、包级 mapping 与统计展示发布正式源。`details-publication.json` 已设为 `enabled:true`；合并后须等待完整发布、公共验证与 receipt 成功，不能把 Build 成功当作上线完成。本文后续“未批准/默认关闭/未接线”描述是阶段性历史，不是当前状态。

正式统计已于 11:11 UTC 启用：Pages deployment `49ba6980-2a1a-4603-a23c-638ccbc5e67f`、STATS_ENABLED=true、STATS_DB=`320162a8-de9b-4fb1-a4b7-f4896e2ba0dc`、REPO=mowang-debs。本轮不重新部署 Worker、不重置计数、不修改 preview。Sileo 原生 JSON 仅显示静态真实元数据；动态统计在 HTML 页面，由两个只读 API 加载，不能宣称 Sileo 原生页具有动态统计。

已评审的严格投影为所有生成、校验、publisher、receipt、cleanup 提供同一预期字节；没有关闭等值/哈希校验。配置或 detail-assets 变更也必须触发原完整发布流程。作者任一原入口存在则两者保留；只有两者皆无才补自动入口。激活会新增 R2 资产存储与请求成本，不改变 Deb/catalog/processed、上传清理、48小时 GC、CAS 或共享锁政策。

安全停用：在**最新 main** 上另建分支+PR，仅设 `details-publication.json.enabled=false`，通过原全量严格流程从最新 catalog 重建发布。保留统计 true、D1 数据与用户之后上传，不恢复旧备份、不强删锁、不手写 R2 上传或立即删除旧对象。仅配置停用不等于已发布停用，须再次验证正式 Release 与 receipt。

## 历史交付边界（保留审阅记录）
本 PR 新增离线自动详情导出、候选 Depiction 关联、候选 R2 只读 Worker、独立 D1 日聚合统计与测试。**没有修改生产发布门禁/导入/CAS/清理/GC/共享锁，没有生产部署、绑定或D1创建。** Cloudflare登录有效；已批准的review Worker/D1/R2完成34次小流量隔离云测，收尾关闭统计。候选可追溯到与当前部署相同回执的原上传产物，但尚未独立导出在线模块，不宣称源码一致。最新证据见 `cloudflare/SOURCE-PROVENANCE-20261130.md`。合并本 PR 也不会自动开启功能，激活仍需后述单独批准。

## 真实数据详情
```sh
python3 scripts/build-details.py --root . \
  --output /tmp/mowang-details-review-UNIQUE \
  --candidate-index /tmp/Packages.candidate-UNIQUE
node --test cloudflare/test-stats.mjs
python3 scripts/test-details.py
```
必须使用新的仓库外输出目录。生成器拒绝覆盖已存在目录、写入仓库或祖先目录。它只读并验证 `packages/*.json` 与 `catalog-state/processed.json`，不读取/改写 Deb，不改 `metadata_b64`。生成 `depictions/auto/<record-id>/index.html`、可选供 Sileo 使用的 `sileo.json`、共享样式/交互、自动目录、记录映射及每包映射。

- 紫色移动布局，描述/日志 tabs、信息、系统深浅色与手动切换；不加入示例截图、虚构作者、中文介绍、系统范围或更新日志。
- 原始 Architecture 原样展示；Depends 中只有明确 firmware 依赖才展示为系统依赖，全部原始依赖另列。作者与维护者不混同。没有字段即显示未提供。
- 旧元数据若有非 UTF8 字节，HTML 显示替换字符，但原始 bytes/base64 不变；多行描述保留段落。
- 纯文本 HTML 转义；外链只启用无凭据 HTTP(S)，无第三方图片/字体/跟踪器。通用图标明确不是作者图标。
- **任一原始 Depiction / SileoDepiction 非空，就把两者字节原样保留**，不为了自动页抢走作者入口。即便原字段是不安全协议，也不擅自改作者元数据；本页不启用危险链接。
- 只有两字段皆缺失/为空时，候选 Packages 添加自动 HTML/Sileo URL。其余元数据 bytes 不变，Filename 仍为 SHA 对象键。
- 候选 Packages 是单独审阅产物。现有生产 publisher 仍要求 `site/Packages == catalog.render(records)`，因此**不会接受此候选变体**，不可用它手工替换线上索引。下一阶段若批准启用索引关联，应为同一个纯函数渲染建立对等校验，重新生成压缩索引与 Release 摘要；不得删除/跳过现有相等性与全量对象校验。也可以先仅发布静态目录，不改变 Packages。

## 统计口径与映射
`cloudflare/stats.mjs` 是独立模块，默认 `STATS_ENABLED != "true"` 时不写数据。D1 不可用不阻断 R2 Deb 响应。

**一次计数 = 此候选 Worker 为 GET `debs/<sha256>.deb` 构造具有 R2 body 的 200 或 206 响应。** 不是安装次数，不是完整下载，不是独立用户。流可能中断；客户端没收完也可能已计数。HEAD、304、412、404、416、503、非 Deb、不允许方法不计。每个 Range 请求、断点续传/重试、机器人和自动全量校验的成功 GET 都分别计一次，完全不按用户去重。

模块不读取或保存 IP、User-Agent、Cookie，不创建用户 ID，不做指纹，不保存逐请求事件或外部分析请求。这里只保证应用模块的数据最小化；Cloudflare 平台日志/访问保留设置尚未核实，不能据此承诺整个基础设施绝无 IP 日志。

- UTC 自然日。今日为当前 UTC 日期；7 日为今日加前 6 个 UTC 日期，不是滚动 168 小时。
- 累计是此 D1 从启用以来保留的日聚合总和，无历史回填。首次真实查询成功且数据库为空才显示 0；关闭、失败、超额、缺少映射显示不可用，不拿示例数字代替。
- 物理统计键 `(sha256, UTC day)`。单一 UPSERT 增加日计数，不保存事件；一个不同 SHA / 活跃日通常只有一行存储。
- record → 包 ID /版本/架构 → SHA 来自真实 catalog。相同 SHA 的重复记录共享同一对象请求数；一个 SHA 被不同包引用时每包均可显示这个共享数，**不能把不同包显示的统计直接相加当全源总量**。
- 每包聚合对**当前收录的所有版本/架构的 SHA 去重求和**。包映射更新后移除的版本不再进入该包聚合，所以此汇总不是不可下降的历史全包累计；SHA 自身累计仍保留。若要不可下降的包历史累计，需要单独批准保留历史映射，不能猜测归属。
- canonical R2 直链、旧入口、浏览器/代理缓存绕过 Worker 的请求不计；未经过此 Worker 的响应也不计。不能称全网下载量。
- 使用 `ctx.waitUntil` 异步写入，遇 D1 故障/额度或平台中止可能丢计数，**是 best effort 成功响应请求数，不是严格财务账本**。不为统计失败重试下载或故障封锁包。

## API
只读 GET/HEAD：
- `/api/stats/<sha256>.json`：对象口径；先确认 R2 对象存在。404 不是假 0。
- `/api/stats/package/<sha256-of-original-package-id-bytes>.json`：读取 `repo/depictions/auto/packages/<key>.json` 后对对象去重汇总。绑定参数每次不超过 80 个，映射上限 5000 对象。

成功含 `available:true, timezone:"UTC", metric, total, today, week, days[7], object_count, scope, key`。成功可缓存 60 秒，故页面不是实时秒级。关闭或读失败为 503 / `available:false` / no-store。页面 5 秒超时后显示“统计不可用；不影响下载”，数字为 `—`；没有模拟按钮或模拟初始值。Sileo JSON 只放真实静态字段，不塞虚假的实时统计。

## 资源与成本
每个成功 GET/Range 会产生一个异步 D1 UPSERT。**按日聚合减少存储，不减少每请求写操作数量**；实际 D1 写入计费含索引更新，以 Cloudflare 当期计量为准。读取按 SHA 范围查询聚合所有保留日，活跃年限增长后读取扫描成本也增长；每包跨多对象有额外查询。页面当前会读对象及包汇总两个 API，Worker/Pages 请求、R2 HEAD/GET、D1 读取、Pages 上传文件数量与存储均需预算；CDN 缓存政策不保证 API 一定缓存命中。

不能承诺无限免费。上线前按成功请求峰值×Range/重试系数估算 D1 每日写额度，并核实帐户免费/付费计划、告警、R2 操作费与 D1 限额。超额降级为统计不可用/漏计，下载继续。若量级大可另审队列批量合并/采样方案：会引入延迟、丢失或非精确计数，需要重新标注口径，不能悄悄改成安装人数。

详见 `DETAILS-STATS-ROLLOUT.md`，所有创建/绑定/部署/合并动作均未执行。

## 2026-11-30 后续修订（取代前文“尚未接入”的状态）

发布侧已接入统一严格确定性投影：`scripts/catalog-projection.py`。`details-publication.json` 默认 `enabled:false`，所以本PR不会因合并自动启用新关联；仍需明确批准激活。开启态 render/validate/prospective/publisher/receipt/cleanup gate 一致，原 `catalog.render` 未改。站点组装生成并验证完整资产集合，原publisher逐资源S3/public完整验证保留，manifest带全资产证据；提交绑定覆盖配置/模板/生成实现。新增12项开启态回归含真实APT站点构建。生产锁、CAS reload、Deb全量验证、账本、48小时GC政策均保留。

用户豁免Worker备份，不再要求重复备份。实际部署ID/版本/bindings/套餐已只读取得；在线bundle源码尚未取出，候选Worker不能宣称已核实在线同源码。隔离资源创建、部署及测试已在独立review授权内完成，不是生产部署。补充溯源及最小差异回归见 `cloudflare/SOURCE-PROVENANCE-20261130.md`；该文档也提供只读官方支持导出请求及精确生产审批文本。
