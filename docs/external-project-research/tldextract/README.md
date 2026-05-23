# tldextract / publicsuffix2

## 基本信息

- 类型：URL parsing library (公共后缀感知)
- 主线归属：主线 2（host budget / robots scope）
- 项目：<https://github.com/john-kurkowski/tldextract>
- 公共后缀列表：<https://publicsuffix.org/>

## 为什么纳入

WebArchiver 的 host budget、robots 缓存、apex domain 都基于 hostname 拆分推断 "registered domain"，但当前 `scheduler/url_identity.py` 的 canonical key 只取 `urlsplit().hostname`，没有公共后缀感知。这导致：

- `forum.example.co.uk` 和 `blog.example.co.uk` 应该共享 `example.co.uk` 的 host budget，但当前可能被分配到不同 apex
- `users.github.io` 和 `myproject.github.io` 是不同 owner，但天真的 eTLD+1 推断会把它们错放到同一 budget
- `co.uk`、`com.au`、`github.io`、`vercel.app` 这类 effective TLD 是公共后缀；只有公共后缀列表 (Mozilla PSL) 能正确判定

公共后缀列表每周更新；任何不基于 PSL 的 host 拆分都会在边缘 case 上错配，10^9 URL 规模下错配累积会让 host budget / robots cache 失真。

## 可借鉴点

- `tldextract` 缓存 Mozilla PSL，每次构建 `ExtractResult(subdomain, domain, suffix)`，并支持离线 fallback snapshot。
- 默认 `LOOKUP_TABLES = ['en']`；项目可以 pin PSL snapshot version，保持 replay determinism。
- `tldextract.TLDExtract(cache_dir=...)` 允许在容器中 ship 一份 PSL，避免运行时下载。
- `extract.registered_domain` 是 eTLD+1，`extract.fqdn` 是完整 hostname；WebArchiver 应在 `ApexDomain` 表里保存 eTLD+1，在 `FullDomain` 保存 fqdn，并在 `host_budget_states` 上用 eTLD+1 做 cooldown / quota，在 robots cache 上用 fqdn。
- `publicsuffix2` 提供更轻量的纯 Python 实现，无第三方依赖（仅 dict-based lookup）。

## 与 WebArchiver 的差异

- WebArchiver 已经有 `ApexDomain` 与 `FullDomain` 两层，但当前 apex 推断（在 `application/frontier.py` / `application/archive_service.py` 中）使用简单的 `.split('.')[-2:]`，这只对 `.com` / `.org` 这种简单 TLD 正确。
- WebArchiver 当前没有 PSL snapshot，任何 PSL 更新（新增 vanity TLD）不会自动生效。
- WebArchiver 没有把 PSL 版本写入证据；如果未来从天真 split 切换到 PSL，历史 frontier evidence 中的 apex 推断会与新逻辑不一致。

## 本轮落地

- 写入 `docs/external-project-research/tldextract/README.md`。
- 在 `pyproject.toml` 增加 `tldextract>=5.1,<6.0` 作为依赖（lightweight, no native code），并在 `scheduler/url_identity.py` 增加 `registered_domain(url)` 与 `apex_domain_components(url)` helper，未来在 `application/archive_service.py` 创建 ApexDomain 时使用 PSL-aware 推断。
- 保持现有 ApexDomain 创建逻辑不变，仅新增 helper；下一轮 migration 时把 apex 推断切换为 PSL-based，并把 PSL snapshot version 写入 ApexDomain `notes_json["public_suffix_version"]`。

## 2026-05-23 追加落地

- 新增 `public_suffix_identity_profile()` 和 `GET /api/domains/public-suffix/identity-profile`，返回 `tldextract-inspired-public-suffix-identity-profile-v1`。
- 新增 `WEBARCHIVER_PUBLIC_SUFFIX_LIST_PATH` 配置；指向本地 `public_suffix_list.dat` 时，`tldextract.TLDExtract.suffix_list_urls` 只使用该 file URL，并关闭 fallback snapshot，使生产可以使用 pinned PSL snapshot 而不依赖运行时下载。
- profile 暴露 `extractor`、`extractor_available`、`include_psl_private_domains`、`suffix_list_source`、`offline_mode`、`configured_snapshot_path_present`、`configured_snapshot_available`、`configured_snapshot_digest_prefix`、`apex_storage_contract=apex_domains.apex_hostname=eTLD_plus_one_or_private_suffix_owner`、`full_domain_storage_contract=full_domains.subdomain=labels_above_apex_or_null` 和 `host_budget_contract=host_budget_and_frontier_grouping_use_apex_domain`。
- `sample_profiles` 只返回 host、registered domain、storage apex、subdomain 和 `fallback_to_bare_hostname`，不返回 raw URL；limitations 明确 `read_only_identity_profile`、`not_psl_update_checker`、`not_domain_backfill_migration`、`not_runtime_budget_mutation` 和 `raw_urls_not_returned`，未配置 snapshot 时额外包含 `not_psl_snapshot_pin`。
- 该 profile 让 operator 能确认当前 domain identity layer 是否包含 PSL private domains、是否处于 offline / packaged snapshot 模式，以及 IP / localhost / non-PSL hostname 是否走 bare-host fallback；它不更新 PSL、不迁移历史 domain row、不修改 host budget。

## 后续建议

1. Pin 一个完整 PSL snapshot 到镜像或部署配置，并通过 `WEBARCHIVER_PUBLIC_SUFFIX_LIST_PATH` 显式指向，避免容器运行时下载漂移；仓库目前不内置完整 snapshot 数据文件。
2. 在 ApexDomain `notes_json` 写入 `public_suffix_version`，让 evidence 包含 PSL snapshot 版本。
3. 改进 host budget key：用 eTLD+1 而不是 fqdn 做 budget aggregation；测试 `forum.example.co.uk` + `blog.example.co.uk` 是否共享 budget。
4. 评估对 internationalized domain names (IDN) 的 punycode 转换：tldextract 不直接做 IDN；可以在调用前用 `idna.encode()` 处理。
5. 在 SURT key 生成（参见 `docs/external-project-research/surt/README.md`）前先做 PSL + IDN normalization。

## 参考资料

- <https://github.com/john-kurkowski/tldextract>
- <https://publicsuffix.org/>
- <https://github.com/tkem/publicsuffix2>
