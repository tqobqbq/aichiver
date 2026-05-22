# SURT (Sort-friendly URI Reordering Transform)

## 基本信息

- 类型：URL canonicalization library / format spec
- 主线归属：主线 1（archive lookup）+ 主线 2（frontier identity）
- 官网：<https://github.com/internetarchive/surt>
- 规范：<https://iipc.github.io/warc-specifications/specifications/cdx-format/openwayback-cdxlineformat/>

## 为什么纳入

WebArchiver 已经有 `scheduler/url_identity.py` 的 `canonical_frontier_key()`，但它产出的是 `scheme://host/path?query` 形式，与 IIPC 生态（pywb、OpenWayback、OutbackCDX、Common Crawl CDX）使用的 SURT 格式不互通。SURT 把 host 反转成 `com,example,www)`，让按 host 的 prefix scan 自然成为 B-tree range scan。对于本项目目标的 10^9 URL / 10^11 capture，CDX 风格的 SURT key 是与外部 archive 生态互操作的最低门槛，也是 host-locality 的天然实现。

## 可借鉴点

- **格式**：`http://www.example.com/path?b=2&a=1` -> `com,example,www)/path?a=1&b=2`。同 host 下不同 path 形成相邻 prefix，做 host-scoped CDX 查找时是单次 B-tree range query。
- **canonicalization rules**：
  - 路径大小写保留（与 path 大小写敏感的 web server 保持一致）
  - query 参数按 key 排序
  - 默认 trailing slash 处理
  - default port 移除
  - 路径中 `index.html` 等 directory index 可选去除
  - utm / gclid / fbclid / `sessionid` 等 tracking param 去除
- **可逆性**：SURT 字符串能完整还原原 URL（保留 scheme、user info 等），不是单向 hash。
- **CDXJ 兼容**：CDXJ 第一列就是 SURT key，第二列是 ISO timestamp，第三列是 JSON metadata。WebArchiver 的 `/api/replay/timemap?format=cdxj`、WACZ `indexes/index.cdxj` 和 replay lookup profile 现在共享 `scheduler.url_identity.surt_canonical_key`，让 archive lookup key 与 pywb / OutbackCDX 习惯保持一致。

## 与 WebArchiver 的差异

- WebArchiver `canonical_frontier_key()` 当前只去掉 `utm_*` / `fbclid` / `gclid` / `dclid` 四个 tracking param；SURT 标准 dropper 移除更多 (`sessionid`、`PHPSESSID`、`jsessionid`、`__cf_bm`、`s_session_id` 等)，并保留 `q` / `id` 等内容相关参数。
- WebArchiver 没有把 hostname 反转。`forum.example.com` 与 `blog.example.com` 在排序上不会相邻，无法用 B-tree prefix scan 做 host-scoped iteration。
- SURT 不强制处理 internationalized domain names (IDN)；WebArchiver 的 `surt_canonical_key()` 会在 host label 层做 IDN -> punycode (`.encode('idna')`)，避免中文 / unicode hostname 输出不一致。
- SURT 不处理 public suffix（与 `tldextract` 配合使用）。WebArchiver 的 `apex_domain` 概念应在 SURT 层之上保持独立。

## 本轮落地

- `scheduler/url_identity.py` 增加 `surt_canonical_key()` 函数，输出 SURT 格式 runtime lookup key。它会反转 host labels、把 IDN host 转成 punycode、保留非默认端口、保留 path 大小写、排序 query，并移除 `utm_*`、`gclid`、`fbclid`、`PHPSESSID` 等常见 tracking/session 参数。
- replay CDXJ、WACZ `indexes/index.cdxj`、`replay_urlkey_capture_index` 查询和 `GET /api/replay/cdxj-lookup-key` 都通过这个函数生成 archive lookup key。
- 不直接替换 `canonical_frontier_key()`，避免数据库 `duplicate_cluster_key` 全量回填；既有 `canonical_frontier_key()` 作为内部 frontier identity 继续使用，避免对运行时数据结构破坏。

## 后续建议

1. 把 SURT key 加入 `capture_search_documents.indexed_fields_json` 作为 host-locality search key，让按 host prefix 的搜索 query 受 GIN index 支持。
2. 对照 `surt.surt(url, surt_dragnet=True)` 的更激进 tracking param dropper，扩展 WebArchiver 的 tracking param 列表。
3. 若未来需要把 frontier duplicate identity 也迁到 SURT，需要单独设计 `duplicate_cluster_key` backfill 和 mixed-version lookup。

## 参考资料

- <https://github.com/internetarchive/surt>
- <https://iipc.github.io/warc-specifications/specifications/cdx-format/cdx-format/>
- <https://github.com/iipc/openwayback/wiki/CDX-and-CDXJ-Format>
