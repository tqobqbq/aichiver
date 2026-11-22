from __future__ import annotations

import codecs

import pytest

from aichiver.parsing.text_encoding import decode_document


@pytest.mark.parametrize("bom,codec,encoding", [
    (codecs.BOM_UTF8, "utf-8", "UTF-8"),
    (codecs.BOM_UTF16_LE, "utf-16-le", "UTF-16LE"),
    (codecs.BOM_UTF16_BE, "utf-16-be", "UTF-16BE"),
])
def test_bom_overrides_http_and_meta(bom, codec, encoding):
    text = '<meta charset="euc-jp"><p>福沢祐巳\ufeff</p>'
    result = decode_document(bom + text.encode(codec), "text/html; charset=windows-1252")
    assert (result.text, result.encoding, result.source, result.had_errors) == (text, encoding, "bom", False)


@pytest.mark.parametrize("label", ["Shift_JIS", "windows-31j", "ms932", "x-sjis"])
def test_japanese_web_labels_include_windows_extensions(label):
    text = '<meta charset="UTF-8"><p>日本語の資料 ① 髙 﨑</p>'
    result = decode_document(text.encode("cp932"), f'text/html; title="a;b"; charset="{label}"')
    assert (result.text, result.encoding, result.source, result.had_errors) == (text, "Shift_JIS", "http", False)


@pytest.mark.parametrize("label,body,expected,encoding", [
    ("iso-8859-1", b"\x80\x91quote\x92", "€‘quote’", "windows-1252"),
    ("ascii", b"\x80", "€", "windows-1252"),
    ("gb2312", "扩展喆".encode("gbk"), "扩展喆", "GBK"),
    ("euc-kr", "똠방각하".encode("cp949"), "똠방각하", "EUC-KR"),
    ("Big5", bytes.fromhex("8862"), "\u00ca\u0304", "Big5"),
])
def test_web_encoding_mappings_are_not_python_codec_aliases(label, body, expected, encoding):
    result = decode_document(body, f"text/html; charset={label}")
    assert (result.text, result.encoding, result.had_errors) == (expected, encoding, False)


@pytest.mark.parametrize("declaration", [
    '<meta charset="euc-jp">',
    "<META CHARSET = 'EUC-JP'>",
    '<meta http-equiv="Content-Type" content="text/html; charset=euc-jp">',
    '<meta content="text/html; charset=euc-jp" http-equiv="content-type">',
    '<meta charset="euc-jp" charset="utf-8">',
])
@pytest.mark.parametrize("header", [None, "text/html", "text/html; charset=unsupported"])
def test_meta_is_used_when_http_has_no_supported_charset(declaration, header):
    text = declaration + "<title>このセリフを使え！ＳＳ掲示板</title>"
    result = decode_document(text.encode("euc_jp"), header)
    assert (result.text, result.encoding, result.source, result.had_errors) == (text, "EUC-JP", "meta", False)


@pytest.mark.parametrize("decoy", [
    '<!-- <meta charset="windows-1252"> -->',
    '<script>const x = \'<meta charset="windows-1252">\';</script>',
    '<style>/* <meta charset="windows-1252"> */</style>',
    '<title><meta charset="windows-1252"></title>',
    '<link title=\'<meta charset="windows-1252">\'>',
    '<meta content="text/html; charset=windows-1252">',
    '<meta charset="unsupported">',
])
def test_non_declarations_cannot_override_real_meta(decoy):
    text = decoy + '<meta charset="utf-8"><p>日本語</p>'
    result = decode_document(text.encode(), "text/html")
    assert (result.text, result.encoding, result.source, result.had_errors) == (text, "UTF-8", "meta", False)


def test_late_meta_in_head_and_meta_after_body_within_prefix():
    for prefix in ['<html><head><!--' + 'x' * 11000 + '-->', '<html><body>']:
        text = prefix + '<meta charset="euc-jp"><p>日本語</p>'
        result = decode_document(text.encode("euc_jp"), "text/html")
        assert result.text == text
        assert result.source == "meta"


def test_meta_prescan_has_no_script_execution_context():
    # The encoding prescan recognizes this declaration before DOM scripting
    # semantics apply, matching Chrome's navigation-time encoding decision.
    body = b'<noscript><meta charset="windows-1252"></noscript><meta charset="utf-8">\x80'
    result = decode_document(body, "text/html")
    assert result.encoding == "windows-1252" and result.source == "meta"
    assert result.text.endswith("€")


def test_meta_scan_stops_after_leaving_head_and_initial_prefix():
    body = b'<body>' + b'x' * 2048 + b'<meta charset="windows-1252">'
    result = decode_document(body + '日本語'.encode(), 'text/html')
    assert result.source == 'detector'
    assert result.text.endswith('日本語')


@pytest.mark.parametrize("label,body,expected,encoding", [
    ("utf-16", "日本語".encode(), "日本語", "UTF-8"),
    ("utf-16be", "日本語".encode(), "日本語", "UTF-8"),
    ("x-user-defined", b"\x80", "€", "windows-1252"),
])
def test_html_meta_encoding_adjustments(label, body, expected, encoding):
    meta = f'<meta charset="{label}">'.encode()
    result = decode_document(meta + body, "text/html")
    assert result.text == meta.decode() + expected
    assert result.encoding == encoding


def test_bad_byte_is_local_and_does_not_change_the_selected_encoding():
    prefix, suffix = "日本語の先頭", "日本語の末尾"
    result = decode_document(prefix.encode("cp932") + b"\x81 " + suffix.encode("cp932"), "text/html; charset=Shift_JIS")
    assert result.text == prefix + "� " + suffix
    assert result.encoding == "Shift_JIS" and result.had_errors


def test_literal_replacement_character_is_not_a_decode_error():
    result = decode_document("文字�文字".encode(), "text/html; charset=utf-8")
    assert result.text == "文字�文字" and not result.had_errors


def test_invalid_utf8_replacement_follows_web_decoder():
    result = decode_document(b"before\xe3\x81 after\xff", "text/html; charset=utf-8")
    assert result.text == "before� after�" and result.had_errors


@pytest.mark.parametrize("codec,encoding", [("euc_jp", "EUC-JP"), ("cp932", "Shift_JIS"), ("utf-8", "UTF-8")])
def test_undeclared_text_detection_uses_the_whole_decoding_result(codec, encoding):
    text = "<p>日本語の文字コードを正しく判断して文章を読むための資料です。</p>" * 50
    result = decode_document(text.encode(codec), "text/html")
    assert (result.text, result.encoding, result.source, result.had_errors) == (text, encoding, "detector", False)


def test_detection_does_not_truncate_or_treat_prefix_as_eof():
    text = 'a' * 65534 + '日本語' * 2000
    result = decode_document(text.encode(), "text/html")
    assert result.text == text and not result.had_errors


def test_xhtml_uses_xml_declaration_instead_of_html_meta():
    text = '<?xml version="1.0" encoding="euc-jp"?><html><meta charset="utf-8"/><p>日本語</p></html>'
    result = decode_document(text.encode("euc_jp"), "application/xhtml+xml")
    assert (result.text, result.encoding, result.source) == (text, "EUC-JP", "xml")


@pytest.mark.parametrize("codec,encoding", [("utf-16-le", "UTF-16LE"), ("utf-16-be", "UTF-16BE")])
def test_xml_utf16_without_bom(codec, encoding):
    text = '<?xml version="1.0" encoding="UTF-16"?><root>日本語</root>'
    result = decode_document(text.encode(codec), "application/xml")
    assert result.text == text and result.encoding == encoding


@pytest.mark.parametrize("media_type", [
    "text/javascript", "application/javascript", "application/x-javascript",
    "text/ecmascript", "application/ecmascript", "text/plain", "application/json",
])
def test_utf8_default_types_do_not_use_html_meta(media_type):
    text = '<meta charset="windows-1252">日本語'
    result = decode_document(text.encode(), media_type)
    assert (result.text, result.encoding, result.source) == (text, "UTF-8", "default")


def test_css_charset_and_plain_text_do_not_apply_html_meta_rules():
    css = '@charset "Shift_JIS";p::before{content:"日本語"}'
    result = decode_document(css.encode('cp932'), 'text/css')
    assert result.text == css and result.source == 'css'
    text = '<meta charset="windows-1252">日本語'
    assert decode_document(text.encode(), 'text/plain').text == text
