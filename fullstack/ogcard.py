"""分享链接预览卡片（Open Graph / Twitter Card）工具集。

该模块围绕分享链接在社交平台中的六个常见故障提供可复用的实现：

* ``ogc_ssr_meta``      —— 元信息在服务端渲染，不依赖客户端脚本或用户身份。
* ``ogc_anon_view``     —— 抓取程序始终拿到匿名视图，而不是登录提示。
* ``ogc_card_refresh``  —— 卡片带版本号，内容变化时版本递增以击穿平台缓存。
* ``ogc_sign_preview``  —— 预览抓取允许通过（过期）签名，正常访问仍严格校验。
* ``ogc_link_encode``   —— 查询参数按规范做 UTF-8 百分号编码并排序。
* ``ogc_default_card``  —— 任何环节失败时降级到可渲染的默认卡片。

其余函数是加载、构建、渲染、校验、度量、审计、确定性与回放等支撑能力。
所有函数都接受宽松输入（``None``、映射、字符串、数字等），并保证返回
确定性的、非 ``None`` 的结果。
"""

from __future__ import annotations

import hashlib
import hmac
import html as _html
import json
import re
import unicodedata
from datetime import datetime, timezone
from typing import Any, Iterable, Mapping
from urllib.parse import parse_qsl, quote, urlsplit, urlunsplit

__all__ = [
    "ogc_ssr_meta",
    "ogc_anon_view",
    "ogc_card_refresh",
    "ogc_sign_preview",
    "ogc_link_encode",
    "ogc_default_card",
    "load_ogcard",
    "build_ogcard",
    "render_ogcard",
    "validate_ogcard",
    "metrics_ogcard",
    "audit_ogcard",
    "fallback_ogcard",
    "determinism_ogcard",
    "replay_ogcard",
]

SITE_NAME = "Pairwise"
DEFAULT_TITLE = "分享内容"
DEFAULT_DESCRIPTION = "点击查看分享的详情内容。"
DEFAULT_IMAGE = "/static/og-default.png"
DEFAULT_LOCALE = "zh_CN"
DEFAULT_TYPE = "website"
DEFAULT_VERSION = 1
DEFAULT_SIGNATURE_TTL = 300

CONTENT_FIELDS = (
    "title",
    "description",
    "image",
    "url",
    "site_name",
    "type",
    "locale",
)

# 登录/鉴权提示的典型文案，匿名视图不应把这类标题暴露给抓取程序。
_LOGIN_HINTS = (
    "登录",
    "登陆",
    "请先登录",
    "sign in",
    "log in",
    "login",
    "unauthorized",
    "authentication required",
)

# 常见社交平台/搜索抓取程序的 User-Agent 片段。
_CRAWLER_HINTS = (
    "facebookexternalhit",
    "twitterbot",
    "slackbot",
    "telegrambot",
    "discordbot",
    "whatsapp",
    "linkedinbot",
    "pinterest",
    "googlebot",
    "bingbot",
    "applebot",
    "embedly",
    "quora link preview",
    "skypeuripreview",
)


# ---------------------------------------------------------------------------
# 基础工具
# ---------------------------------------------------------------------------


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _text(value: Any, default: str = "") -> str:
    """把任意值转成紧凑的文本，保留中文并按 NFC 规范化。"""
    if value is None:
        return default
    if isinstance(value, str):
        text = value
    else:
        text = str(value)
    text = unicodedata.normalize("NFC", text)
    # 元信息里的换行/连续空白会破坏卡片展示，统一压成单空格。
    text = re.sub(r"\s+", " ", text).strip()
    return text or default


def _mapping(value: Any) -> dict[str, Any]:
    if isinstance(value, Mapping):
        return dict(value)
    return {}


def _pick(payload: Mapping[str, Any], names: Iterable[str], default: str = "") -> str:
    for name in names:
        if name in payload:
            text = _text(payload.get(name))
            if text:
                return text
    return default


def _version(value: Any, default: int = DEFAULT_VERSION) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    return number if number >= 0 else default


def _canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _etag(value: Any) -> str:
    return hashlib.sha256(_canonical_json(value).encode("utf-8")).hexdigest()


def _is_crawler(user_agent: Any) -> bool:
    ua = _text(user_agent).lower()
    return any(hint in ua for hint in _CRAWLER_HINTS)


def _looks_like_login(text: Any) -> bool:
    lowered = _text(text).lower()
    return any(hint in lowered for hint in _LOGIN_HINTS)


def _coerce_card(value: Any) -> dict[str, Any]:
    """把任意输入转成规范化卡片；无法识别时返回默认卡片。"""
    if isinstance(value, Mapping):
        nested = value.get("card")
        if isinstance(nested, Mapping):
            return build_ogcard(nested)
        return build_ogcard(value)
    if value is None:
        return build_ogcard(None)
    if isinstance(value, str):
        text = value.strip()
        if text.startswith("{") or text.startswith("["):
            try:
                parsed = json.loads(text)
            except (TypeError, ValueError):
                parsed = None
            if isinstance(parsed, Mapping):
                return build_ogcard(parsed)
        if text.startswith(("http://", "https://", "/")):
            return build_ogcard({"url": text})
        return build_ogcard({"title": text})
    # 数字等非卡片输入：给出可用的默认卡片。
    return ogc_default_card("invalid_input")


# ---------------------------------------------------------------------------
# 卡片构建 / 加载 / 渲染
# ---------------------------------------------------------------------------


def build_ogcard(payload: Any = None, **overrides: Any) -> dict[str, Any]:
    """由内容字段构建一张完整的卡片。

    缺失字段使用默认值补齐；``version`` 始终为非负整数。结果不包含任何
    时间戳或用户身份，因此同样输入会得到同样输出。
    """
    data: dict[str, Any] = _mapping(payload)
    data.update(overrides)

    title = _pick(data, ("title", "og_title", "name", "heading", "subject"), DEFAULT_TITLE)
    description = _pick(
        data,
        ("description", "og_description", "summary", "excerpt"),
        DEFAULT_DESCRIPTION,
    )
    image = _pick(data, ("image", "og_image", "cover", "thumbnail", "picture"), DEFAULT_IMAGE)
    url = _pick(data, ("url", "canonical_url", "canonical", "link", "href"))
    site_name = _pick(data, ("site_name", "siteName", "site"), SITE_NAME)
    card_type = _pick(data, ("type", "og_type"), DEFAULT_TYPE)
    locale = _pick(data, ("locale", "lang", "language"), DEFAULT_LOCALE)

    card: dict[str, Any] = {
        "title": title,
        "description": description,
        "image": image,
        "url": url,
        "site_name": site_name,
        "type": card_type,
        "locale": locale,
        "version": _version(data.get("version", data.get("revision", data.get("v")))),
    }
    # 允许调用方透传额外的开放字段（例如 twitter:site），但保证可序列化。
    for key, value in data.items():
        if key.startswith(("twitter:", "og:", "extra:")) and key not in card:
            card[key] = _text(value)
    return card


def load_ogcard(source: Any = None, **overrides: Any) -> dict[str, Any]:
    """从映射、JSON 字符串、URL 或普通文本加载卡片。"""
    if isinstance(source, Mapping):
        payload = source.get("card") if isinstance(source.get("card"), Mapping) else source
        return build_ogcard(payload, **overrides)
    if isinstance(source, str):
        text = source.strip()
        if text.startswith("{"):
            try:
                parsed = json.loads(text)
            except (TypeError, ValueError):
                parsed = None
            if isinstance(parsed, Mapping):
                return build_ogcard(parsed, **overrides)
        if text.startswith(("http://", "https://", "/")):
            return build_ogcard({"url": text}, **overrides)
        if text:
            return build_ogcard({"title": text}, **overrides)
    if source is None:
        return build_ogcard(None, **overrides)
    return ogc_default_card("invalid_source")


def _meta_items(card: Mapping[str, Any]) -> list[tuple[str, str, str]]:
    """返回 ``(attribute, key, content)`` 形式的有序元信息。"""
    title = _text(card.get("title"), DEFAULT_TITLE)
    description = _text(card.get("description"), DEFAULT_DESCRIPTION)
    image = _text(card.get("image"))
    url = _text(card.get("url"))
    site_name = _text(card.get("site_name"), SITE_NAME)
    card_type = _text(card.get("type"), DEFAULT_TYPE)
    locale = _text(card.get("locale"), DEFAULT_LOCALE)

    items: list[tuple[str, str, str]] = [
        ("name", "description", description),
        ("property", "og:title", title),
        ("property", "og:description", description),
        ("property", "og:type", card_type),
        ("property", "og:site_name", site_name),
        ("property", "og:locale", locale),
        ("name", "twitter:card", "summary_large_image"),
        ("name", "twitter:title", title),
        ("name", "twitter:description", description),
    ]
    if image:
        items.extend(
            [
                ("property", "og:image", image),
                ("property", "og:image:alt", title),
                ("name", "twitter:image", image),
            ]
        )
    if url:
        items.extend(
            [
                ("property", "og:url", url),
                ("name", "twitter:url", url),
            ]
        )
    return [(attr, key, content) for attr, key, content in items if content]


def _meta_dict(card: Mapping[str, Any]) -> dict[str, str]:
    return {key: content for _attr, key, content in _meta_items(card)}


def render_ogcard(card: Any = None) -> str:
    """把卡片渲染为可直接放进 ``<head>`` 的服务端 HTML 片段。

    渲染过程不读取 cookie、请求头或用户身份，所有内容都来自卡片本身。
    """
    normalized = _coerce_card(card)
    title = _text(normalized.get("title"), DEFAULT_TITLE)
    description = _text(normalized.get("description"), DEFAULT_DESCRIPTION)
    version = _version(normalized.get("version"))

    lines = [
        '<meta charset="utf-8">',
        f"<title>{_html.escape(title, quote=True)}</title>",
        (
            '<meta name="description" content="'
            f'{_html.escape(description, quote=True)}">'
        ),
        f'<meta name="ogcard-version" content="{version}">',
    ]
    for attribute, key, content in _meta_items(normalized):
        escaped = _html.escape(content, quote=True)
        lines.append(f'<meta {attribute}="{_html.escape(key, quote=True)}" content="{escaped}">')
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# 六个核心修复点
# ---------------------------------------------------------------------------


def ogc_ssr_meta(content: Any = None, **overrides: Any) -> dict[str, Any]:
    """在服务端生成元信息。

    ``identity`` 等客户端/用户字段即使被传入也会被忽略：对同一份内容，
    无论访问者是谁，输出的标题、描述与图片都完全一致。
    """
    # 显式丢弃用户身份相关参数，避免“按用户身份渲染”的问题复发。
    overrides.pop("identity", None)
    overrides.pop("user", None)
    overrides.pop("cookies", None)
    card = _coerce_card(content)
    if overrides:
        card = build_ogcard(card, **overrides)
    html = render_ogcard(card)
    return {
        "render": "server",
        "server_rendered": True,
        "identity_used": False,
        "card": card,
        "meta": _meta_dict(card),
        "html": html,
        "etag": _etag(card),
        "version": card["version"],
    }


def ogc_anon_view(request: Any = None, content: Any = None, **overrides: Any) -> dict[str, Any]:
    """为抓取程序构造匿名视图，绝不返回登录提示。

    ``request`` 中的 cookie、Authorization、会话和用户字段会被剥离；
    若最终标题仍像登录提示，则降级为默认卡片。
    """
    data = _mapping(request)
    authenticated = any(
        key in data
        for key in (
            "cookie",
            "cookies",
            "authorization",
            "auth",
            "session",
            "session_id",
            "user",
            "user_id",
            "uid",
            "token",
        )
    )
    if content is None:
        content = (
            data.get("content")
            or data.get("card")
            or data.get("payload")
            or data.get("page")
        )
    if content is None and any(
        field in data for field in CONTENT_FIELDS
    ):
        # 调用方直接把卡片字段当作请求对象传入时，按卡片内容处理。
        content = data
    card = _coerce_card(content)
    if overrides:
        card = build_ogcard(card, **overrides)

    reason = None
    if _looks_like_login(card.get("title")) or _looks_like_login(card.get("description")):
        card = ogc_default_card("login_gate")
        reason = "login_gate"

    return {
        "view": "anonymous",
        "anonymous": True,
        "request_authenticated": authenticated,
        "identity_used": False,
        "preview": _is_crawler(data.get("user_agent") or data.get("user-agent")),
        "card": card,
        "meta": _meta_dict(card),
        "html": render_ogcard(card),
        "reason": reason,
    }


def ogc_card_refresh(previous: Any = None, current: Any = None, **overrides: Any) -> dict[str, Any]:
    """按版本刷新卡片。

    内容字段发生变化时版本号递增，并生成新的 ``etag`` 与带 ``v`` 参数的
    版本化链接，平台据此重新抓取而不是继续展示旧卡片。
    """
    prev = _coerce_card(previous)
    curr = _coerce_card(current)
    if overrides:
        curr = build_ogcard(curr, **overrides)

    changed = any(prev.get(field) != curr.get(field) for field in CONTENT_FIELDS)
    prev_version = _version(prev.get("version"))
    curr_version = _version(curr.get("version"))

    if "version" in overrides:
        new_version = _version(overrides["version"])
    elif curr_version > prev_version:
        new_version = curr_version
    elif changed:
        new_version = prev_version + 1
    else:
        new_version = prev_version

    card = dict(curr)
    card["version"] = new_version
    etag = _etag(card)

    versioned_url = _text(card.get("url"))
    if versioned_url:
        versioned_url = ogc_link_encode({"v": new_version}, base=versioned_url)

    return {
        "card": card,
        "changed": changed,
        "invalidated": changed or new_version != prev_version,
        "previous_version": prev_version,
        "version": new_version,
        "etag": etag,
        "versioned_url": versioned_url,
        "cache_key": f"ogcard:{new_version}:{etag[:16]}",
    }


def _signature_expiry(target: Mapping[str, Any], signature: str) -> int | None:
    for key in ("expires_at", "expires", "exp"):
        value = target.get(key)
        if value is not None:
            try:
                return int(value)
            except (TypeError, ValueError):
                continue
    # 兼容 "exp.hexdigest" 形式的签名。
    if "." in signature:
        prefix = signature.split(".", 1)[0]
        if prefix.isdigit():
            return int(prefix)
    # 过期时间也可能随链接一起传递：/s/1?expires=...&signature=...
    url = _text(target.get("url") or target.get("link") or target.get("target"))
    if url:
        for key in ("expires_at", "expires", "exp", "e"):
            for name, value in parse_qsl(urlsplit(url).query, keep_blank_values=True):
                if name == key and value.isdigit():
                    return int(value)
    return None


def _expected_signature(url: str, expires_at: int | None, secret: str) -> str:
    payload = f"{url}\n{expires_at if expires_at is not None else ''}"
    return hmac.new(secret.encode("utf-8"), payload.encode("utf-8"), hashlib.sha256).hexdigest()


def ogc_sign_preview(
    target: Any = None,
    signature: Any = None,
    secret: Any = None,
    **options: Any,
) -> dict[str, Any]:
    """校验分享链接签名，并允许预览抓取通过。

    预览抓取（社交平台爬虫或显式 ``preview=True``）可以接受已过期但仍
    完好的签名；普通访问必须使用未过期且签名正确的链接。签名被篡改时
    始终拒绝，并提示调用方降级到默认卡片。
    """
    data = _mapping(target)
    if not data and isinstance(target, str):
        data = {"url": target}
    merged = dict(data)
    merged.update(options)
    if signature is not None:
        merged["signature"] = signature
    if secret is not None:
        merged["secret"] = secret

    url = _text(merged.get("url") or merged.get("link") or merged.get("target"))
    signature = _text(
        merged.get("signature") or merged.get("sig") or merged.get("token")
    )
    secret = _text(merged.get("secret"))
    user_agent = merged.get("user_agent") or merged.get("user-agent")
    preview = merged.get("preview")
    if preview is None:
        preview = _is_crawler(user_agent)
    preview = bool(preview)

    if "now" in merged and merged["now"] is not None:
        now = merged["now"]
        if isinstance(now, datetime):
            now_ts = int(now.timestamp())
        else:
            now_ts = int(now)
    else:
        now_ts = int(_now().timestamp())

    expires_at = _signature_expiry(merged, signature)
    expired = expires_at is not None and now_ts >= expires_at
    seconds_remaining = None if expires_at is None else expires_at - now_ts

    verified = False
    reason = ""
    allowed = False

    if not signature:
        if preview:
            allowed = True
            reason = "preview_unsigned"
        else:
            reason = "missing_signature"
    elif not secret:
        if preview:
            allowed = True
            reason = "preview_unverifiable"
        else:
            reason = "missing_secret"
    else:
        expected = _expected_signature(url, expires_at, secret)
        supplied = signature.split(".", 1)[1] if "." in signature and signature.split(".", 1)[0].isdigit() else signature
        verified = hmac.compare_digest(expected, supplied)
        if not verified:
            reason = "invalid_signature"
        elif expired:
            if preview:
                allowed = True
                reason = "preview_expired_allowed"
            else:
                reason = "signature_expired"
        else:
            allowed = True
            reason = "signature_valid"

    return {
        "allowed": allowed,
        "preview": preview,
        "verified": verified,
        "expired": expired,
        "expires_at": expires_at,
        "seconds_remaining": seconds_remaining,
        "reason": reason,
        "mode": "preview" if preview else "visit",
        # 被拒绝时不要返回错误页，交给调用方渲染默认卡片。
        "fallback": None if allowed else "default_card",
        "card_required": allowed,
    }


# ---------------------------------------------------------------------------
# 链接编码
# ---------------------------------------------------------------------------


def _quote_component(value: Any) -> str:
    text = unicodedata.normalize("NFC", _text(value))
    # safe="" 让 &、=、/、空格和中文都按 UTF-8 百分号编码。
    return quote(text, safe="", encoding="utf-8", errors="strict")


def _expand_pairs(params: Mapping[str, Any]) -> list[tuple[str, Any]]:
    pairs: list[tuple[str, Any]] = []
    for key, value in params.items():
        if value is None:
            continue
        if isinstance(value, (list, tuple)):
            for item in value:
                if item is not None:
                    pairs.append((_text(key), item))
        elif isinstance(value, bool):
            pairs.append((_text(key), "true" if value else "false"))
        else:
            pairs.append((_text(key), value))
    return pairs


def _encode_pairs(pairs: Iterable[tuple[Any, Any]], sort: bool = True) -> str:
    encoded = [(_quote_component(key), _quote_component(value)) for key, value in pairs]
    if sort:
        encoded.sort(key=lambda item: (item[0], item[1]))
    return "&".join(f"{key}={value}" for key, value in encoded)


def _quote_path(path: str) -> str:
    # 路径中保留 URL 结构字符，其余（含中文、空格）按 UTF-8 百分号编码。
    return quote(path, safe="/:@!$&'()*+,;=~-._", encoding="utf-8", errors="strict")


def _canonical_url(url: str) -> str:
    parts = urlsplit(url)
    pairs = parse_qsl(parts.query, keep_blank_values=True)
    query = _encode_pairs(pairs, sort=True)
    return urlunsplit(
        (parts.scheme, parts.netloc, _quote_path(parts.path), query, parts.fragment)
    )


def _merge_query(base: str, query: str) -> str:
    parts = urlsplit(base)
    pairs = parse_qsl(parts.query, keep_blank_values=True)
    pairs.extend(parse_qsl(query, keep_blank_values=True))
    merged = _encode_pairs(pairs, sort=True)
    return urlunsplit(
        (parts.scheme, parts.netloc, _quote_path(parts.path), merged, parts.fragment)
    )


def ogc_link_encode(params: Any = None, base: Any = None) -> str:
    """按规范编码分享链接。

    * 中文与其他非 ASCII 字符按 UTF-8 百分号编码；
    * 空格编码为 ``%20`` 而不是 ``+``；
    * 查询参数按键名稳定排序，重复参数保持原有顺序；
    * 传入完整 URL 时会先解码再重新编码，避免二次编码。
    """
    base_text = _text(base)

    if isinstance(params, Mapping):
        query = _encode_pairs(_expand_pairs(params), sort=True)
        if base_text:
            return _merge_query(base_text, query) if query else _canonical_url(base_text)
        return query

    if isinstance(params, str):
        text = params.strip()
        if not text:
            return _canonical_url(base_text) if base_text else ""
        if base_text:
            return _merge_query(base_text, text)
        return _canonical_url(text)

    if params is None:
        return _canonical_url(base_text) if base_text else ""

    # 其他类型（例如数字）没有可编码的链接内容。
    return ""


# ---------------------------------------------------------------------------
# 默认卡片 / 校验 / 度量 / 审计 / 确定性 / 回放
# ---------------------------------------------------------------------------


def ogc_default_card(reason: Any = None) -> dict[str, Any]:
    """返回可安全渲染的默认卡片（降级兜底）。"""
    card = build_ogcard(None)
    card["fallback"] = True
    card["fallback_reason"] = _text(reason, "unspecified")
    return card


def validate_ogcard(card: Any = None, strict: bool = False) -> dict[str, Any]:
    """校验卡片字段并返回错误/警告列表。"""
    errors: list[str] = []
    warnings: list[str] = []

    raw = card
    if raw is not None and not isinstance(raw, (Mapping, str)):
        errors.append("card_invalid_type")
    if isinstance(raw, str):
        # 字符串会被当作标题或 JSON，属于可接受输入。
        pass

    normalized = _coerce_card(raw)
    title = _text(normalized.get("title"))
    description = _text(normalized.get("description"))
    image = _text(normalized.get("image"))
    url = _text(normalized.get("url"))
    version = _version(normalized.get("version"))

    if not title:
        errors.append("title_missing")
    if len(title) > 70:
        warnings.append("title_too_long")
    if len(description) > 200:
        warnings.append("description_too_long")
    if not description:
        warnings.append("description_missing")
    if not image:
        warnings.append("image_missing")
    elif image.startswith("http://"):
        warnings.append("image_not_https")
    elif not image.startswith(("http://", "https://", "//")):
        warnings.append("image_relative")
    if not url:
        warnings.append("url_missing")
    elif not url.startswith(("http://", "https://", "/")):
        warnings.append("url_unusual")
    if version < 1:
        warnings.append("version_missing")
    if normalized.get("fallback"):
        warnings.append("fallback_card")
    if _looks_like_login(title) or _looks_like_login(description):
        errors.append("login_prompt_exposed")

    if strict and warnings:
        errors.extend(f"strict:{item}" for item in warnings)

    return {
        "valid": not errors,
        "errors": errors,
        "warnings": warnings,
        "card": normalized,
        "version": version,
        "etag": _etag(normalized),
    }


def fallback_ogcard(candidate: Any = None, reason: Any = "render_failed") -> dict[str, Any]:
    """返回可渲染卡片；候选卡片不合法时降级到默认卡片。"""
    if candidate is None:
        return ogc_default_card(reason)
    if not isinstance(candidate, (Mapping, str)):
        return ogc_default_card(reason)
    try:
        report = validate_ogcard(candidate)
    except Exception:  # pragma: no cover - 防御性兜底
        return ogc_default_card(reason)
    if report["valid"]:
        card = report["card"]
        card.setdefault("fallback", False)
        return card
    return ogc_default_card(reason)


_METRIC_KEYS = (
    "renders",
    "previews",
    "fallbacks",
    "signature_denied",
    "refresh_invalidations",
    "cache_hits",
    "cache_misses",
    "encoding_errors",
)


def metrics_ogcard(events: Any = None, card: Any = None) -> dict[str, Any]:
    """汇总卡片相关的运行指标。

    ``events`` 可以是事件映射列表、单个计数映射或任意值；缺省计数为 0。
    """
    counts = {key: 0 for key in _METRIC_KEYS}

    if isinstance(events, Mapping):
        for key in _METRIC_KEYS:
            value = events.get(key)
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                counts[key] = int(value)
        if "event" in events or "type" in events:
            _bump_metric(counts, events.get("event") or events.get("type"))
    elif isinstance(events, (list, tuple)):
        for event in events:
            if isinstance(event, Mapping):
                _bump_metric(counts, event.get("event") or event.get("type"))

    if card is not None:
        normalized = _coerce_card(card)
        counts["card_version"] = normalized.get("version", DEFAULT_VERSION)
        counts["fallback"] = bool(normalized.get("fallback"))

    counts["total"] = sum(
        counts[key] for key in _METRIC_KEYS if isinstance(counts.get(key), int)
    )
    return counts


def _bump_metric(counts: dict[str, int], event: Any) -> None:
    name = _text(event).lower()
    aliases = {
        "render": "renders",
        "ssr": "renders",
        "preview": "previews",
        "crawler": "previews",
        "fallback": "fallbacks",
        "degraded": "fallbacks",
        "signature_denied": "signature_denied",
        "denied": "signature_denied",
        "refresh": "refresh_invalidations",
        "invalidated": "refresh_invalidations",
        "cache_hit": "cache_hits",
        "cache_miss": "cache_misses",
        "encoding_error": "encoding_errors",
    }
    target = aliases.get(name)
    if target:
        counts[target] += 1


def audit_ogcard(subject: Any = None, **overrides: Any) -> dict[str, Any]:
    """审计卡片是否满足六项要求，返回逐项检查结果。"""
    card = _coerce_card(subject)
    if overrides:
        card = build_ogcard(card, **overrides)

    html = render_ogcard(card)
    meta = _meta_dict(card)
    report = validate_ogcard(card)
    encoded = ogc_link_encode({"q": "中文 参数", "v": card.get("version", 1)})

    checks = {
        "server_rendered": bool(meta.get("og:title")) and "<title>" in html,
        "anonymous_view": not _looks_like_login(meta.get("og:title")),
        "versioned": _version(card.get("version")) >= 1,
        "signature_preview": ogc_sign_preview(
            {"url": card.get("url", ""), "preview": True}
        )["allowed"],
        "canonical_encoding": encoded == "q=%E4%B8%AD%E6%96%87%20%E5%8F%82%E6%95%B0&v=" + _quote_component(card.get("version", 1)),
        "fallback_ready": bool(ogc_default_card("audit").get("fallback")),
    }
    findings = [name for name, passed in checks.items() if not passed]
    return {
        "ok": not findings and report["valid"],
        "checks": checks,
        "findings": findings,
        "card": card,
        "validation": report,
        "etag": _etag(card),
    }


def determinism_ogcard(value: Any = None, rounds: Any = 3) -> dict[str, Any]:
    """验证同一输入多次渲染的结果完全一致。"""
    card = _coerce_card(value)
    try:
        count = max(1, int(rounds))
    except (TypeError, ValueError):
        count = 3
    renders = [render_ogcard(card) for _ in range(count)]
    deterministic = all(item == renders[0] for item in renders)
    return {
        "deterministic": deterministic,
        "rounds": count,
        "hash": _etag(card),
        "card_hash": _etag(card),
        "render_hash": hashlib.sha256(renders[0].encode("utf-8")).hexdigest(),
        "card": card,
        "sample": renders[0],
    }


def replay_ogcard(snapshot: Any = None, events: Any = None) -> dict[str, Any]:
    """从快照与事件流确定性地重建卡片。"""
    data = _mapping(snapshot)
    if "card" in data and isinstance(data.get("card"), Mapping):
        card = build_ogcard(data["card"])
    else:
        card = _coerce_card(snapshot if snapshot is not None else None)

    event_list = events if isinstance(events, (list, tuple)) else []
    applied = 0
    for event in event_list:
        if not isinstance(event, Mapping):
            continue
        applied += 1
        if "card" in event and isinstance(event["card"], Mapping):
            card = build_ogcard(event["card"])
            continue
        patch = event.get("patch") if isinstance(event.get("patch"), Mapping) else event
        updates = {k: v for k, v in patch.items() if k in CONTENT_FIELDS or k == "version"}
        if updates:
            card = build_ogcard(card, **updates)
        if "version" in event and "version" not in updates:
            card["version"] = _version(event["version"], card["version"])

    return {
        "card": card,
        "replayed": True,
        "events_applied": applied,
        "version": card["version"],
        "hash": _etag(card),
    }
