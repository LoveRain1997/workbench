# -*- coding: utf-8 -*-
"""位置协议与文本三态（Novel Context Engine Rev.1.0 §2.2 / P0-1A）。

**三种文本状态必须分清**（审计发现 F-03 的根因就是把三者混成一个 hash）：

```
原始文件字节
    │  raw_source_hash   —— 用户上传的文件是否发生任何变化
    ▼
解码文本
    │  decoded_text_hash —— 实际解码出的 Unicode 文本
    ▼
规范化文本（canonical text）
    │  canonical_text_hash —— 位置 / 段落 / Span / 检索的唯一坐标基准
    ▼
source.txt = 规范化文本
```

为什么必须分三层：
- 换行符、BOM、Unicode 形式的变化**必须产生新的文件版本**（历史不能丢）；
- 但规范化后正文相同的两个版本，**语义分析应当可以复用**（不因换行变化重跑全书记忆）；
- Evidence 所谓「逐字」= **相对规范化文本逐字一致**。除非额外维护位置映射，
  否则不能声称它与原始字节或未规范化文本完全相同。

位置口径：
- **Code Point**：Python ``str`` 索引口径，本仓库的唯一坐标系
- **UTF-16 Code Unit**：JS ``String.slice`` 口径，补充平面字符占 2 个 unit
- **UTF-8 字节**：文件字节口径——**只用于身份计算，不用于定位**
"""

from __future__ import annotations

import hashlib
import unicodedata
from dataclasses import dataclass

# 规范化版本号：改规则必须升版本号，否则历史 offset 坐标系的含义会被静默改写
# （v1：BOM 去除 + CRLF→LF + NFC。规范化规则本身未变，v2 的变化是"三态哈希"
#   与"版本身份改用 raw hash"，属于版本身份语义变化，不是规范化规则变化。）
NORMALIZATION_VERSION = "text-normalizer-v1"


@dataclass(frozen=True)
class CanonicalSource:
    """一份原文的三种文本状态与三个指纹。"""

    raw_bytes: bytes
    decoded_text: str
    canonical_text: str
    raw_source_hash: str
    decoded_text_hash: str
    canonical_text_hash: str
    normalization_version: str = NORMALIZATION_VERSION
    # 实际命中的解码编码（诊断信息，不参与版本身份）；decode_text 路径恒为 "utf-8"
    source_encoding: str = "utf-8"

    @property
    def char_count(self) -> int:
        return len(self.canonical_text)


def sha256_hex(text: str) -> str:
    """UTF-8 字节的 sha256 十六进制（不带前缀）。"""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def sha256_bytes(data: bytes) -> str:
    """原始字节的 sha256 十六进制（不带前缀）。"""
    return hashlib.sha256(data).hexdigest()


def quote_hash(quote: str) -> str:
    """引用指纹：``sha256:<hex>``。位置可漂移，指纹恒定。"""
    return f"sha256:{sha256_hex(quote)}"


def hash_matches(quote: str, fingerprint: str) -> bool:
    """校验指纹是否与引用文本一致（大小写敏感，前后缀不敏感）。"""
    if not fingerprint:
        return False
    return quote_hash(quote) == fingerprint


def normalize_text(text: str) -> str:
    """规范化原文。**规范化后的文本是所有 offset 的唯一坐标系。**

    规则：BOM 去除 → 行尾统一 ``\\n`` → Unicode NFC。

    刻意不做的事：删标点、压空白、全角转半角、繁简转换——任何改写都会让
    offset 语义漂移。宁可留着噪声文本，也不能让"证据位置"指向错误字符。
    """
    if text.startswith("﻿"):
        text = text[1:]
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    return unicodedata.normalize("NFC", text)


def decode_source(raw: bytes) -> CanonicalSource:
    """原始字节 → 三种文本状态 + 三个指纹。

    解码策略：按候选编码表**依次严格解码**，失败**不静默替换**——
    用 ``errors="replace"`` 会让原文悄悄变形，而位置协议建立在
    "文本可精确复现"的前提上。候选顺序：

    1. ``utf-8``——本管线自身的存储与交换编码，绝大多数场景命中；
    2. ``gb18030``——中文网页小说（GBK/GB2312 超集）的兜底，
       常见上传样本的实际编码。

    命中的编码记入 ``source_encoding``（只作诊断信息，**不参与版本身份**：
    版本内部身份 = raw hash，同一字节序列无论按哪种编码解出来，身份不变）。
    全部候选都失败时抛 ``UnicodeDecodeError``，消息列出已尝试的编码——
    不猜、不降级。

    BOM 不在解码阶段剥离（它是解码后的一个字符），留给规范化阶段处理，
    这样 ``decoded_text_hash`` 仍然能反映"文件里确实有 BOM"。
    """
    errors: list[str] = []
    for enc in ("utf-8", "gb18030"):
        try:
            decoded = raw.decode(enc)
            break
        except UnicodeDecodeError as exc:
            errors.append(f"{enc}: {exc}")
    else:
        raise UnicodeDecodeError(
            "decode_source",
            raw, 0, len(raw),
            f"原文不是任何受支持编码的有效文本（已尝试 {' / '.join(e.split(':')[0] for e in errors)}）；"
            f"详情：{'；'.join(errors)}",
        )
    canonical = normalize_text(decoded)
    return CanonicalSource(
        raw_bytes=raw,
        decoded_text=decoded,
        canonical_text=canonical,
        raw_source_hash=f"sha256:{sha256_bytes(raw)}",
        decoded_text_hash=f"sha256:{sha256_hex(decoded)}",
        canonical_text_hash=f"sha256:{sha256_hex(canonical)}",
        normalization_version=NORMALIZATION_VERSION,
        source_encoding=enc,
    )


def decode_text(text: str) -> CanonicalSource:
    """从字符串构造（等价于先 UTF-8 编码再解码）。"""
    return decode_source(text.encode("utf-8"))


def to_utf16_offsets(text: str, start: int, end: int) -> tuple[int, int]:
    """code point 偏移 → UTF-16 code unit 偏移（前端 JS ``String.slice`` 用）。

    JS 的字符串索引按 UTF-16 code unit，中文 BMP 字符 1:1，但 emoji 等
    补充平面字符占 2 个 code unit——直接传 code point 会让前端取到半个代理对。
    """
    _check_range(text, start, end)
    head_units = len(text[:start].encode("utf-16-le")) // 2
    end_units = len(text[:end].encode("utf-16-le")) // 2
    return head_units, end_units


def from_utf16_offsets(text: str, start_u16: int, end_u16: int) -> tuple[int, int]:
    """UTF-16 code unit 偏移 → code point 偏移（前端回传坐标时用）。

    切在代理对中间时回退一个 code unit，避免劈开字符产生半个码点。
    """
    units = text.encode("utf-16-le")
    total = len(units) // 2

    def to_cp(n: int) -> int:
        n = max(0, min(n, total))
        if n == 0:
            return 0
        raw = units[: n * 2]
        # 高位代理被劈开（0xD800-0xDBFF 的高字节为 0xD8/0xD9）→ 回退一个 code unit
        if n < total and 0xD8 <= raw[-1] <= 0xDB:
            raw = raw[:-2]
        return len(raw.decode("utf-16-le"))

    return to_cp(start_u16), to_cp(end_u16)


def _check_range(text: str, start: int, end: int) -> None:
    if start < 0 or end < start or end > len(text):
        raise ValueError(f"非法区间 [{start}, {end})，文本长度 {len(text)}")
