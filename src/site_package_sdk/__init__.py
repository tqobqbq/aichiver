"""Stable public API available to trusted site packages.

Exports resolve lazily, so importing ``site_package_sdk`` loads only the
helpers and pipelines a package actually uses.
"""

from __future__ import annotations

from importlib import import_module
from typing import Final

_EXPORTS: Final[dict[str, tuple[str, str | None]]] = {
    'archive': ('site_package_sdk.archive', None),
    'browser': ('site_package_sdk.browser', None),
    'current': ('site_package_sdk.current', None),
    'db': ('site_package_sdk.db', None),
    'expose': ('site_package_sdk.rpc', 'expose'),
    'http': ('site_package_sdk.http', None),
    'learning': ('site_package_sdk.learning', None),
    'packages': ('site_package_sdk.packages', None),
    'periodic': ('site_package_sdk.periodic', None),
    'store_artifact': ('site_package_sdk.archive', 'store_artifact'),
    'url_blacklist': ('site_package_sdk.url_blacklist', None),
    'urls': ('site_package_sdk.urls', None),
    'ArchiveReadResult': ('site_package_sdk.results', 'ArchiveReadResult'),
    'ArchiveStoreResult': ('site_package_sdk.results', 'ArchiveStoreResult'),
    'CaptureRef': ('site_package_sdk.results', 'CaptureRef'),
    'DefaultRenderPipeline': ('site_package_sdk.defaults.render', 'DefaultRenderPipeline'),
    'DefaultSiteScript': ('site_package_sdk.site', 'DefaultSiteScript'),
    'DefaultUrlAdmission': ('site_package_sdk.site', 'DefaultUrlAdmission'),
    'DiscoverySubmissionResult': ('site_package_sdk.state', 'DiscoverySubmissionResult'),
    'FeatureVector': ('site_package_sdk.state', 'FeatureVector'),
    'FetchRequest': ('site_package_sdk.state', 'FetchRequest'),
    'FetchedResponse': ('site_package_sdk.state', 'FetchedResponse'),
    'FrontendActionRequest': ('site_package_sdk.results', 'FrontendActionRequest'),
    'FrontendActionResult': ('site_package_sdk.results', 'FrontendActionResult'),
    'HookChain': ('site_package_sdk.hooks', 'HookChain'),
    'HookContractError': ('site_package_sdk.hooks', 'HookContractError'),
    'HookEntry': ('site_package_sdk.hooks', 'HookEntry'),
    'HtmlLinkReference': ('site_package_sdk.state', 'HtmlLinkReference'),
    'JsonValue': ('site_package_sdk.results', 'JsonValue'),
    'KeywordMatcherSnapshot': ('site_package_sdk.learning', 'KeywordMatcherSnapshot'),
    'LearningDecisionPolicy': ('site_package_sdk.learning', 'LearningDecisionPolicy'),
    'LearningFamilyLineage': ('site_package_sdk.learning', 'LearningFamilyLineage'),
    'LearningLineageSnapshot': ('site_package_sdk.learning', 'LearningLineageSnapshot'),
    'LearningPrediction': ('site_package_sdk.state', 'LearningPrediction'),
    'PeriodicResult': ('site_package_sdk.results', 'PeriodicResult'),
    'ProcessHook': ('site_package_sdk.hooks', 'ProcessHook'),
    'ProcessUrlRequest': ('site_package_sdk.state', 'ProcessUrlRequest'),
    'ProcessUrlResult': ('site_package_sdk.results', 'ProcessUrlResult'),
    'RenderResult': ('site_package_sdk.results', 'RenderResult'),
    'RateLimitDeferred': ('aichiver.capture.politeness.contracts', 'RateLimitDeferred'),
    'UrlCandidate': ('site_package_sdk.state', 'UrlCandidate'),
    'UrlProcessState': ('site_package_sdk.state', 'UrlProcessState'),
    'UrlScoreConflict': ('site_package_sdk.state', 'UrlScoreConflict'),
    'UrlScoreState': ('site_package_sdk.state', 'UrlScoreState'),
    'UrlStateAccessError': ('site_package_sdk.state', 'UrlStateAccessError'),
    'UrlSubmissionResult': ('site_package_sdk.state', 'UrlSubmissionResult'),
    'archive_response_hook': ('site_package_sdk.defaults.archive', 'archive_response_hook'),
    'build_request_hook': ('site_package_sdk.defaults.fetch', 'build_request_hook'),
    'canonical_wire_url': ('aichiver.url_identity', 'canonical_wire_url'),
    'create_url_process_state': ('site_package_sdk.state', 'create_url_process_state'),
    'decode_or_parse_hook': ('site_package_sdk.defaults.discovery', 'decode_or_parse_hook'),
    'default_process_hooks': ('site_package_sdk.pipelines.process_url', 'default_process_hooks'),
    'default_url_admission': ('site_package_sdk.site', 'default_url_admission'),
    'discover_links_hook': ('site_package_sdk.defaults.discovery', 'discover_links_hook'),
    'extract_document_references': ('aichiver.parsing.links', 'extract_document_references'),
    'fetch_url_hook': ('site_package_sdk.defaults.fetch', 'fetch_url_hook'),
    'normalize_http_body_identity': ('aichiver.request_identity', 'normalize_http_body_identity'),
    'normalize_request_identity': ('aichiver.request_identity', 'normalize_request_identity'),
    'observe_page_value_hook': ('site_package_sdk.defaults.page_value', 'observe_page_value_hook'),
    'parse_html': ('aichiver.parsing.html', 'parse_html'),
    'persisted_url_identity': ('aichiver.url_identity', 'persisted_url_identity'),
    'readable_text_and_signal': ('aichiver.extract.readable_text', 'readable_text_and_signal'),
    'readable_text_preview': ('aichiver.extract.readable_text', 'readable_text_preview'),
    'reconstruct_persisted_url': ('aichiver.url_identity', 'reconstruct_persisted_url'),
    'render_http_content_type': ('aichiver.request_identity', 'render_http_content_type'),
    'response_postprocess_hook': ('site_package_sdk.defaults.discovery', 'response_postprocess_hook'),
    'run_process_hooks': ('site_package_sdk.hooks', 'run_process_hooks'),
    'strict_json_loads': ('aichiver.strict_json', 'strict_json_loads'),
    'submit_discovered_html': ('site_package_sdk.defaults.discovery', 'submit_discovered_html'),
    'template_tree': ('site_package_sdk.template_tree', None),
}

__all__ = tuple(_EXPORTS)


def __getattr__(name: str) -> object:
    try:
        module_name, attribute = _EXPORTS[name]
    except KeyError as exc:
        raise AttributeError(name) from exc
    module = import_module(module_name)
    value = module if attribute is None else getattr(module, attribute)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted((*globals(), *__all__))
