// Host adapters for the small dependency surface used by Chromium's MIME code.
// MIME signatures, mappings and disposition decisions live in upstream C++.
#pragma once
#include <algorithm>
#include <optional>
#include <span>
#include <stdexcept>
#include <string>
#include <string_view>
#include <vector>

#define CHECK(condition) do { if (!(condition)) throw std::logic_error("Chromium MIME check: " #condition); } while (false)
#define DCHECK(condition) CHECK(condition)
#define CHECK_LE(a, b) CHECK((a) <= (b))
#define CHECK_EQ(a, b) CHECK((a) == (b))
#define DCHECK_LE(a, b) CHECK_LE(a, b)
#define DCHECK_GE(a, b) CHECK((a) >= (b))
#define DCHECK_LT(a, b) CHECK((a) < (b))
#define NOTREACHED() throw std::logic_error("Chromium MIME unreachable branch")
#define BUILDFLAG(flag) 0

namespace base {
template<class T> using span = std::span<T>;
enum class CompareCase { SENSITIVE, INSENSITIVE_ASCII };
enum TrimPositions { TRIM_LEADING = 1, TRIM_TRAILING = 2, TRIM_ALL = 3 };
enum WhitespaceHandling { TRIM_WHITESPACE };
enum SplitResult { SPLIT_WANT_ALL };
inline char LowerASCII(char c) { return c >= 'A' && c <= 'Z' ? c + ('a' - 'A') : c; }
inline bool EqualsCaseInsensitiveASCII(std::string_view a, std::string_view b) {
  return a.size() == b.size() && std::equal(a.begin(), a.end(), b.begin(),
      [](char x, char y) { return LowerASCII(x) == LowerASCII(y); });
}
inline bool StartsWith(std::string_view value, std::string_view prefix, CompareCase mode) {
  return value.size() >= prefix.size() && (mode == CompareCase::SENSITIVE
      ? value.starts_with(prefix) : EqualsCaseInsensitiveASCII(value.substr(0, prefix.size()), prefix));
}
inline bool EndsWith(std::string_view value, std::string_view suffix, CompareCase mode) {
  return value.size() >= suffix.size() && (mode == CompareCase::SENSITIVE
      ? value.ends_with(suffix) : EqualsCaseInsensitiveASCII(value.substr(value.size() - suffix.size()), suffix));
}
inline std::string_view TrimWhitespaceASCII(std::string_view value, TrimPositions positions) {
  constexpr std::string_view whitespace = "\t\n\v\f\r ";
  if (positions & TRIM_LEADING) {
    auto i = value.find_first_not_of(whitespace);
    if (i == value.npos) return {};
    value.remove_prefix(i);
  }
  if (positions & TRIM_TRAILING) {
    auto i = value.find_last_not_of(whitespace);
    if (i == value.npos) return {};
    value = value.substr(0, i + 1);
  }
  return value;
}
inline std::vector<std::string_view> SplitStringPiece(
    std::string_view value, std::string_view separators, WhitespaceHandling, SplitResult) {
  std::vector<std::string_view> result;
  while (true) {
    auto end = value.find_first_of(separators);
    result.push_back(TrimWhitespaceASCII(value.substr(0, end), TRIM_ALL));
    if (end == value.npos) return result;
    value.remove_prefix(end + 1);
  }
}
}  // namespace base

// The host supplies an already validated HTTP URL's scheme and path. This
// adapter is deliberately not a substitute implementation of Chromium GURL.
class GURL {
 public:
  GURL(std::string_view scheme, std::string_view path) : scheme_(scheme), path_(path) {}
  bool is_empty() const { return scheme_.empty() && path_.empty(); }
  bool SchemeIsHTTPOrHTTPS() const { return SchemeIs("http") || SchemeIs("https"); }
  bool SchemeIsFile() const { return SchemeIs("file"); }
  bool SchemeIsFileSystem() const { return SchemeIs("filesystem"); }
  bool SchemeIs(std::string_view value) const { return scheme_ == value; }
  std::string_view path() const { return path_; }
 private:
  std::string_view scheme_, path_;
};

namespace net {
class HttpResponseHeaders {
 public:
  explicit HttpResponseHeaders(std::string_view nosniff) : nosniff_(nosniff) {}
  std::optional<std::string_view> EnumerateHeader(void*, const char*) const {
    auto first = base::TrimWhitespaceASCII(nosniff_.substr(0, nosniff_.find(',')), base::TRIM_ALL);
    return nosniff_.empty() ? std::nullopt : std::optional(first);
  }
 private:
  std::string_view nosniff_;
};
class HttpUtil {
 public:
  static std::string_view TrimLWS(std::string_view value) {
    auto begin = value.find_first_not_of(" \t");
    if (begin == value.npos) return {};
    return value.substr(begin, value.find_last_not_of(" \t") - begin + 1);
  }
  static bool IsToken(std::string_view value) {
    for (unsigned char c : value) {
      if (c <= 32 || c >= 127 || std::string_view("()<>@,;:\\\"/[]?={}").find(c) != value.npos) return false;
    }
    return !value.empty();
  }
};
class HttpContentDisposition {
 public:
  enum Type { INLINE, ATTACHMENT };
  enum ParseResultFlags { HAS_DISPOSITION_TYPE = 1 << 0, HAS_UNKNOWN_DISPOSITION_TYPE = 1 << 1 };
  std::string_view ConsumeDispositionType(std::string_view header);
  bool is_attachment() const { return type_ == ATTACHMENT; }
 private:
  Type type_ = INLINE;
  int parse_result_flags_ = 0;
};
}  // namespace net
