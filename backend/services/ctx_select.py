"""
追问上下文取料（材料侧单点）——决定"哪些视频内容真的进了模型的提示词"。

## 为什么需要它（2026-10-14）

追问原先对转录原文只做 `_truncate(原文, 12000, tail=4000)`：**头 12000 + 尾 4000 字，
中间整段丢弃**。一小时视频的转录常见 6~12 万字，也就是模型实际只看到约 16%，
而系统提示还让它"结合下方背景资料"作答——它不会说"我没看到"，会顺着残缺的头尾编。
这比"没有材料"更危险，因为它让幻觉看起来有据可查。

## 现在的取料规则

1. **短材料全量给**（≤ budget）：短视频零损失，行为与旧版一致（除尾数外）。
2. **长材料分层取**：头尾骨架（开场铺垫 + 收尾结论）**永远保留**；
   中间按**本轮提问的相关性**打分取 top_k 块，按原文顺序拼回，块间插入省略标记。
3. **一个词都没命中时不留空白**：退化为等距均匀取样，保证覆盖全片，
   不会出现"只喂了片子前 1/3"的另一种失明。
4. **省略必须可见**：块间写 `…（此处省略约 N 字）…`，模型知道这是节选。

## 纯函数 + 调用时读配置

`budget/chunk_chars/top_k/...` 一律写成 `None` 默认值，在**调用时**从模块常量读
（写成参数默认值会在导入期定死，env 和测试都改不动）——与 `routers/chat.py`
的 `HISTORY_MAX_CHARS` 同一约定。

## 与其它模块的关系

- 调用方：`routers/chat.py`（`_build_messages` 的 original_ctx / result_ctx）。
- 评分不用外部检索：`routers/jobs_batch.py` 的转录全文搜索是**逐行精确子串**匹配，
  拿中文自然语言提问去匹配基本命不中（"他为什么这么做"不是任何一行的子串），
  故这里自己做轻量分块打分。
"""
import logging
import math
import os
import re
from typing import Dict, List, Optional, Sequence, Set, Tuple

logger = logging.getLogger(__name__)


# ============ 配置（env 可调，默认值对 1~2 小时视频够用） ============

def _env_int(name: str, default: int) -> int:
    """读正整数 env；非法值/非正数一律回退默认并留日志（不静默）"""
    raw = os.getenv(name, "")
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        logger.warning(f"{name}={raw!r} 不是整数，回退默认 {default}")
        return default
    if value <= 0:
        logger.warning(f"{name}={value} 必须为正数，回退默认 {default}")
        return default
    return value


# 预算默认值在**调用时**从模块常量取（见模块 docstring）
TRANSCRIPT_HEAD_CHARS = _env_int("CHAT_TRANSCRIPT_HEAD_CHARS", 12000)
TRANSCRIPT_TAIL_CHARS = _env_int("CHAT_TRANSCRIPT_TAIL_CHARS", 4000)
TRANSCRIPT_BUDGET = _env_int("CHAT_TRANSCRIPT_BUDGET", 48000)
TRANSCRIPT_CHUNK_CHARS = _env_int("CHAT_TRANSCRIPT_CHUNK_CHARS", 1200)
TRANSCRIPT_TOP_K = _env_int("CHAT_TRANSCRIPT_TOP_K", 24)
RESULT_HEAD_CHARS = _env_int("CHAT_RESULT_HEAD_CHARS", 16000)
RESULT_TAIL_CHARS = _env_int("CHAT_RESULT_TAIL_CHARS", 4000)

# 命中块前后各带的上下文（拼接时相邻块可能因此连成一片）
CHUNK_PAD_CHARS = 300

# 块间合并的贴合阈值：两段之间空隙小于此值就直接连上，避免碎成筛子
_MERGE_GAP = 200

# 省略标记（计入长度时会挤占预算，故预留，见 _build_excerpt）
_GAP_MARK = "…（此处省略约 {n} 字）…"
_GAP_MARK_RESERVE = 60


# ============ 提问关键词（中文 bigram + 拉丁词） ============

_CJK = re.compile(r"[\u4e00-\u9fff]")
_LATIN = re.compile(r"[A-Za-z][A-Za-z0-9_+#.\-]*|\d+(?:\.\d+)+")

# 高频虚词：两个字符都在这里面的 bigram 不作为关键词（"是什么""怎么样的"之类）
_STOP_CHARS = set(
    "的了是我你他她它们在有和就都而及与也很不没这那些个着过来去说要会能可以"
    "么吗呢啊吧们但但而且或者以及一下一些因为所以如果怎么样样为什为何"
)


def extract_query_terms(question: str) -> Set[str]:
    """从提问抽检索用关键词。

    中文没有空格可切，按**字符 bigram** 抽（比单字稳、比真分词轻）；
    全是虚词的 bigram（如"的意""什么"）丢掉，否则"什么"两个字能把每块都命中一遍。
    拉丁词/数字按词切并小写。
    """
    if not question:
        return set()
    terms: Set[str] = set()
    lowered = question.lower()
    for word in _LATIN.findall(lowered):
        if len(word) >= 2:
            terms.add(word)

    cjk_runs = re.findall(r"[\u4e00-\u9fff]+", question)
    for run in cjk_runs:
        if len(run) == 1:
            if run not in _STOP_CHARS:
                terms.add(run)
            continue
        for i in range(len(run) - 1):
            a, b = run[i], run[i + 1]
            if a == b:
                continue
            if a in _STOP_CHARS and b in _STOP_CHARS:
                continue
            terms.add(a + b)
    return terms


def _chunk_terms(text: str) -> Set[str]:
    """块内关键词（与提问同口径，便于直接求交集）"""
    return extract_query_terms(text)


def _rank_chunks(chunks: Sequence[str], terms: Set[str]) -> List[Tuple[int, float]]:
    """按"命中不同提问词的数量"打分，稀有词权重更高。

    权重 = 1 / log(2 + 该词出现在多少个块里)：出现在所有块里的词（如视频口癖）
    几乎不携带定位信息，压到接近 0。
    返回 `[(块下标, 分数), ...]`，分数降序。
    """
    if not terms or not chunks:
        return []
    per_chunk = [_chunk_terms(c) & terms for c in chunks]
    df: Dict[str, int] = {}
    for hit in per_chunk:
        for t in hit:
            df[t] = df.get(t, 0) + 1

    ranked: List[Tuple[int, float]] = []
    for idx, hit in enumerate(per_chunk):
        if not hit:
            continue
        score = sum(1.0 / math.log(2 + df[t]) for t in hit)
        # 极弱的归一化：块越长命中越可能摊薄，按长度做温和惩罚
        score /= math.log(2 + len(chunks[idx]) / 1000.0)
        ranked.append((idx, score))
    ranked.sort(key=lambda t: (-t[1], t[0]))
    return ranked


# ============ 分块 ============

def split_chunks(transcript: str, chunk_chars: int) -> List[Tuple[int, int]]:
    """切块，**优先在换行处切**（转录一行一段，切在段落边界可读性最好）。

    返回 `[(start, end), ...]`，首尾相接覆盖全文。
    """
    if not transcript:
        return []
    if chunk_chars <= 0:
        chunk_chars = TRANSCRIPT_CHUNK_CHARS
    spans: List[Tuple[int, int]] = []
    start = 0
    n = len(transcript)
    while start < n:
        hard_end = min(n, start + chunk_chars)
        if hard_end >= n:
            spans.append((start, n))
            break
        window = transcript[start:hard_end]
        nl = window.rfind("\n")
        # ⚠️ `nl` 是**窗口内偏移**，不是绝对下标：cut 必须加回 start。
        #    漏加会让下一段起点倒退到 start 之前 → while 原地打转直到把内存撑爆。
        # 换行太靠前（<30% 块长）说明这一段是超长无换行文本，按硬切走
        cut = start + nl + 1 if nl >= int(chunk_chars * 0.3) else hard_end
        spans.append((start, cut))
        start = cut
    return spans


# ============ 合并片段 + 省略标记 ============

def _merge_spans(spans: List[Tuple[int, int]]) -> List[Tuple[int, int]]:
    """合并重叠或间隔很近的片段（避免碎成筛子），结果按位置升序"""
    if not spans:
        return []
    ordered = sorted(spans)
    merged = [list(ordered[0])]
    for start, end in ordered[1:]:
        last = merged[-1]
        if start <= last[1] + _MERGE_GAP:
            last[1] = max(last[1], end)
        else:
            merged.append([start, end])
    return [(s, e) for s, e in merged]


def _build_excerpt(transcript: str, spans: List[Tuple[int, int]]) -> str:
    """按位置拼接片段，间隙写省略标记（模型因此知道这是节选而非全文）"""
    parts: List[str] = []
    cursor = 0
    for start, end in spans:
        if start > cursor:
            parts.append(_GAP_MARK.format(n=start - cursor))
        parts.append(transcript[start:end])
        cursor = end
    if cursor < len(transcript):
        parts.append(_GAP_MARK.format(n=len(transcript) - cursor))
    return "".join(parts)


# ============ 对外：转录取料 ============

def select_transcript_context(
    transcript: str,
    question: str,
    *,
    budget: Optional[int] = None,
    head_chars: Optional[int] = None,
    tail_chars: Optional[int] = None,
    chunk_chars: Optional[int] = None,
    top_k: Optional[int] = None,
) -> Tuple[str, Dict]:
    """按提问相关性挑选转录原文，返回 `(送模型的文本, meta)`。

    meta: `mode`(full/excerpt) / `total_chars` / `sent_chars` / `omitted_chars` /
          `chunks_picked` / `chunks_total` / `reason`
    `mode=full` 表示全文给了（短视频，前端不必提示）。
    """
    budget = TRANSCRIPT_BUDGET if budget is None else budget
    head_chars = TRANSCRIPT_HEAD_CHARS if head_chars is None else head_chars
    tail_chars = TRANSCRIPT_TAIL_CHARS if tail_chars is None else tail_chars
    chunk_chars = TRANSCRIPT_CHUNK_CHARS if chunk_chars is None else chunk_chars
    top_k = TRANSCRIPT_TOP_K if top_k is None else top_k

    text = transcript or ""
    total = len(text)
    base_meta = {
        "mode": "full",
        "total_chars": total,
        "sent_chars": total,
        "omitted_chars": 0,
        "chunks_picked": 0,
        "chunks_total": 0,
        "reason": "",
    }
    if not text:
        base_meta["mode"] = "empty"
        return "", base_meta
    if total <= budget:
        return text, base_meta

    # 头尾骨架：开场铺垫 + 收尾结论永远保留
    head = text[:min(head_chars, total)]
    tail = text[-min(tail_chars, total):] if tail_chars > 0 else ""
    spans: List[Tuple[int, int]] = [(0, len(head))]
    tail_start = total - len(tail)
    if tail and tail_start > len(head):
        spans.append((tail_start, total))

    spans = _merge_spans(spans)
    skeleton_chars = sum(e - s for s, e in spans)
    if skeleton_chars >= budget:
        # 头尾自己就超预算：按比例缩，别把提问相关的那点预算全烧在骨架上
        ratio = budget / float(skeleton_chars)
        spans = _scaled_spans(spans, ratio)
        picked: List[int] = []
        total_chunks = 0
        reason = "skeleton_only"
    else:
        chunks = split_chunks(text, chunk_chars)
        total_chunks = len(chunks)
        ranked = _rank_chunks([text[s:e] for s, e in chunks], extract_query_terms(question))
        picked: List[int] = []
        if ranked:
            picked = [idx for idx, _ in ranked[:top_k]]
            reason = "keyword_ranked"
        else:
            # 一个词都没命中 → 等距均匀取样，保证覆盖全片（不让片子前半段垄断）
            if total_chunks > top_k:
                step = total_chunks / float(top_k)
                picked = [min(total_chunks - 1, int(i * step)) for i in range(top_k)]
            else:
                picked = list(range(total_chunks))
            reason = "uniform_sampling"

        # 逐个加命中块，超预算就丢最低分的那个（直到塞得下）
        picked = sorted(set(picked))
        while picked:
            trial = list(spans)
            for idx in picked:
                s, e = chunks[idx]
                trial.append((max(0, s - CHUNK_PAD_CHARS), min(total, e + CHUNK_PAD_CHARS)))
            trial = _merge_spans(trial)
            used = sum(e - s for s, e in trial)
            # 每个间隙的标记也占位置，预留后再比较
            reserve = _GAP_MARK_RESERVE * max(0, len(trial) - 1)
            if used + reserve <= budget:
                spans = trial
                break
            ranked_scores = {idx: sc for idx, sc in ranked}
            worst = min(picked, key=lambda i: ranked_scores.get(i, 0.0))
            picked.remove(worst)
        else:
            # 命中块全丢光仍塞不下（预算小于骨架）：退回按比例缩
            used = sum(e - s for s, e in spans)
            spans = _scaled_spans(spans, budget / float(used))
        picked = sorted(picked)

    out = _build_excerpt(text, spans)
    meta = {
        "mode": "excerpt",
        "total_chars": total,
        "sent_chars": len(out),
        "omitted_chars": max(0, total - sum(e - s for s, e in spans)),
        "chunks_picked": len(picked),
        "chunks_total": total_chunks,
        "reason": reason,
    }
    return out, meta


def _scaled_spans(spans: List[Tuple[int, int]], ratio: float) -> List[Tuple[int, int]]:
    """按比例收缩每段（保持相对位置），骨架超预算时的兜底"""
    if ratio >= 1:
        return spans
    return [(s, s + max(1, int((e - s) * ratio))) for s, e in spans]


# ============ 对外：总结取料 ============

def select_result_context(
    result_text: str,
    *,
    head_chars: Optional[int] = None,
    tail_chars: Optional[int] = None,
) -> Tuple[str, Dict]:
    """总结的头尾取料：**补上尾部**（原先只截头，长总结的结论段经常被切掉）。"""
    head_chars = RESULT_HEAD_CHARS if head_chars is None else head_chars
    tail_chars = RESULT_TAIL_CHARS if tail_chars is None else tail_chars
    text = result_text or ""
    total = len(text)
    if total <= head_chars:
        return text, {
            "mode": "full", "total_chars": total, "sent_chars": total,
            "omitted_chars": 0, "reason": "",
        }
    head = text[:head_chars]
    tail = text[-tail_chars:] if tail_chars > 0 else ""
    out = head + (_GAP_MARK.format(n=total - head_chars - tail_chars) if tail else "") + tail
    return out, {
        "mode": "excerpt", "total_chars": total, "sent_chars": len(out),
        "omitted_chars": total - head_chars - len(tail), "reason": "head_tail",
    }
