# 分阶段上线与非破坏回退（未执行）

当前运行时代码仍为隔离候选，不得把本文件视为生产部署授权。已在明确批准的同名review Worker/D1/R2完成隔离云测试，累计34/100次功能HTTP请求，收尾关闭review统计；没有生产Cloudflare写操作。最新源码证据及批准边界见 `SOURCE-PROVENANCE-20261130.md`。

## 0. 上线前硬门

1. 已只读核实正式Pages部署、Worker版本、REPO绑定和配置。用户已豁免再次备份Worker；不再以创建或验证新Worker备份为前提。实际在线bundle模块尚未取得，已找到与当前部署ID相同回执的原上传产物，但不能据此宣称在线字节一致。
2. Cloudflare登录有效；普通Worker导出接口对该Pages内部脚本返回404，Functions页/部署元数据不提供本轮可读源码。下一步是官方支持只读导出精确部署模块，或用户另行接受有回执关联的原上传产物基线及其残余风险。版本JSON不是源码。
3. 核对最新 main 与本 PR 基线的差异；保留之后新增的全部 catalog 和 processed。发现新包时重新生成，绝不 reset 到旧 tag。
4. 明确 R2 全部对象尚未备份；本备份仅保证代码/索引/配置资料范围，不能恢复丢失的全部 Deb。
5. 用户批准测试环境、D1 创建、迁移、生产绑定/Worker 发布、PR 合并须分别确认。任何生产改动都不得由本 PR 的只读 CI 自动执行。

## 1. 隔离验证（已批准并完成一轮；不代表生产授权）

- 在专用测试 R2 与测试 D1，审阅后替换 `wrangler.review.toml` 占位符；默认 `STATS_ENABLED=false`。
- 只向隔离数据库应用 `migrations/0001_download_daily.sql`。SQL 没有示例数字、事件资料或删除数据操作。
- 对实际在线 Worker 进行模块级 diff，把 stats 模块移植到核实的 R2 成功响应点。不要直接用本地历史移植的 `worker.mjs` 覆盖未知线上版本。
- 确认隔离 200/206 加一、HEAD/304/404/412/416/失败不加、重试各计一次。人为故障 D1，Deb 必须照常成功。API 故障返回 503，页面显示不可用而非 0。
- UTC 跨日、连续 7 日、package SHA 去重、共享 SHA 与两个绑定缺失场景均须复验。先默认关闭，再在测试环境显式启用。

## 2. 详情资产接线（另一次生产发布评审）

离线 `build-details.py` 已完整生成 HTML/Sileo/映射/候选索引；本 PR 没有更改现发布脚本。将来接线应：

1. 在现有 import→CAS/reload 后，用当次权威 catalog 快照生成到临时 staging，不回写源记录。
2. 在现有完整 R2 校验和发布成功顺序内，把 `depictions/auto/**` 作为附加静态对象纳入当次 manifest。使用已有 `production-publish.lock`，不可另写旁路 uploader/放宽锁。
3. 不新增绕过全量验证的发布快捷路径。详情、映射、索引需要一致发布；先映射可读，再让客户看到新入口。
4. 候选 `Packages.candidate` **不能直接投入现生产 publisher**：当前 `Packages == catalog.render(records)` 是刻意保留的防线。本 PR 没有把它绕开。
5. 关联采用“作者任一原入口存在则都保持；两者都缺失才补自动入口”。未来激活须把已评审的确定性详情投影纳入所有 build/verify/publication 比较点，并增加端到端回归。不得简单跳过/关闭 catalog 等值检查。未完成该集成前可只把自动页作为独立可浏览目录，APT/Sileo 索引保持旧关联。
6. 发布 candidate Worker 的 CSS/JS MIME 与只读 stats API 路由，必须先核验现网 allowlist。canonical 直接访问不会经过 stats；在 canonical 打开页时 API 不可用是诚实降级，不可伪造。

## 3. 生产批准清单与成本

- 批准新增 D1 数据库及迁移 SQL，确认账户套餐、免费读写/存储限额、账单提醒和超额策略。不要预先创建。
- 批准 Pages/Worker `STATS_DB` 绑定及 `STATS_ENABLED=true`，保留已验证的 `REPO→mowang-debs` 与生产域名绑定。
- 下载每次成功 GET/206 都发起一次异步 UPSERT；D1 rows written 含索引维护成本，不保证一次 SQL 只算一行额度。Range/重试/自动校验/机器人会写放大。
- 累计读取扫描该 SHA 自启用以来的 daily 行；包汇总对当下 catalog 中所有 SHA 去重，每批最多 80 个 SQL 参数。60 秒 HTTP 缓存不保证 Cloudflare 实际零读放大。
- 超额时统计可能丢计且不会自动重放，但 Deb fail-open。平台本身的 Worker/R2 故障及 Worker 额度耗尽不在 D1 fail-open 保证范围；不能承诺无限免费或永不阻断。
- 本模块不读取/存储 IP、UA、cookie 或指纹；部署时还应另行确认 Cloudflare 平台日志/observability，不能把应用不采集等同于平台绝不处理 IP。
- 先在低流量时段发布，观察下载错误/延迟、D1 quota、API 可用性后再讨论关联激活。不配置取消正在运行的发布或 GC。

## 4. 立即停用和回退

1. 统计故障优先把 `STATS_ENABLED` 关为 `false`，统计 API 503，页面明确不可用；Deb 通道仍有效。此项本身是生产配置变更，需用户批准。
2. 如 Worker 回退，使用上线前核实的旧部署 ID/bundle/绑定快照恢复，不使用本地 UNVERIFIED 历史码。保留 D1 数据库，禁止 DROP 或回灌旧计数。
3. 代码回退用新分支+PR仅撤详情/统计改动。保护最新 `packages/` 与追加账本，禁止整仓 reset 到备份 tag、禁止恢复过期 processed。
4. 详情目录可保持不再关联，允许缓存自然过期；不要为了回退立刻删除共享 SHA 的 Deb 或静态对象。
5. 不修改 48 小时 protected GC，不强删 production-publish.lock，不取消现有运行，不另启重复发布。

## 5. 可在本机离线复现

```sh
PYTHONDONTWRITEBYTECODE=1 python3 scripts/test-details.py
node --test cloudflare/test-stats.mjs scripts/test-detail-ui.mjs
python3 scripts/build-details.py --output /tmp/mowang-details-new \
  --candidate-index /tmp/Packages.details-candidate
```

路径必须全新且在源 repo 之外。配置模板只有占位符、默认关闭且无生产 route；上述命令不需要 Cloudflare/GitHub 凭证，也不上传、不部署。
