"""
tests/test_export_render.py — services/md_render 渲染契约

覆盖（2026-10-08 导出成品化）：
  - 元信息：UTC → 北京时间 +8、标签/transcript_meta 解析、损坏 JSON 不崩
  - 目录：二/三级标题 ≥3 才插
  - docx 读回：标题层级 / run 级加粗 / 原生列表样式 / 真表格 / 无字面 '**' '|'
  - txt：列表序号保留、表格分列
  - html：表格 + 文档信息 + 目录
  - pdf：weasyprint 与 fpdf2 两条路径都能出合法 PDF
  - 端点 404/400 保持
"""
import json
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from services import md_render  # noqa: E402

SAMPLE_MD = """# 顶层标题

这是一段**加粗**与*斜体*，还有 `inline_code`。

## 一、结论先行

- 要点甲
- 要点乙

## 二、数据

| 药材 | 用量 |
|---|---|
| 黄芪 | 30g |
| 当归 | 12g |

## 三、编号清单

1. 第一步
2. 第二步

> 引用一段结论。

---

```text
plain code block
```
"""


@pytest.fixture
def job():
    return {
        "id": "abc12345deadbeef",
        "title": "《伤寒论》太阳篇逐条研读",
        "platform": "B站",
        "input_url": "https://www.bilibili.com/video/BV1xx411c7mD",
        "model": "glm-5-2",
        # 本地 11:39 写库，DB 存 UTC 03:39
        "created_at": "2026-10-07 03:39:04",
        "tags": json.dumps(["中医学习", "方证"], ensure_ascii=False),
        "transcript_meta": json.dumps(
            {"source": "transcription", "engine": "cloud_free", "engine_label": "星尘 XingChen（免费）", "seg_count": 128},
            ensure_ascii=False,
        ),
        "result_text": SAMPLE_MD,
    }


# ---------- 元信息 ----------

def test_meta_time_is_shifted_to_beijing(job):
    """★ created_at 是 UTC 无时区标记，导出件必须 +8（03:39 → 11:39）"""
    meta = dict(md_render.doc_meta(job))
    assert meta["任务创建时间"] == "2026-10-07 11:39"


def test_meta_keeps_tz_aware_value(job):
    """已带时区标记的值按自带时区换算，不做二次偏移"""
    job["created_at"] = "2026-10-07T03:39:04+00:00"
    assert dict(md_render.doc_meta(job))["任务创建时间"] == "2026-10-07 11:39"
    job["created_at"] = "2026-10-07T11:39:04+08:00"
    assert dict(md_render.doc_meta(job))["任务创建时间"] == "2026-10-07 11:39"


def test_meta_fields_and_transcript_source(job):
    meta = dict(md_render.doc_meta(job))
    assert meta["来源平台"] == "B站"
    assert meta["模型"] == "glm-5-2"
    assert meta["标签"] == "中医学习、方证"
    assert meta["转录来源"] == "语音识别 / 星尘 XingChen（免费） / 128 段"
    assert meta["正文字数"].endswith(" 字")
    assert int(meta["正文字数"].split()[0]) > 0


def test_meta_survives_corrupt_json(job):
    """tags/transcript_meta 是损坏 JSON 时不能抛异常（写空即可，但必须留日志）"""
    job["tags"] = "{not json"
    job["transcript_meta"] = "<<broken>>"
    meta = dict(md_render.doc_meta(job))
    assert meta["标签"] == ""
    assert meta["转录来源"] == ""


def test_meta_without_transcript_meta(job):
    job["transcript_meta"] = None
    assert dict(md_render.doc_meta(job))["转录来源"] == ""


# ---------- 目录 ----------

def test_toc_threshold():
    """二/三级标题 3 个才插目录，2 个不插"""
    blocks = md_render.parse_blocks("## 甲\n\n正文\n\n## 乙\n\n正文")
    assert md_render.doc_toc(blocks) == []
    blocks3 = md_render.parse_blocks("## 甲\n\n正文\n\n## 乙\n\n正文\n\n## 丙\n\n正文")
    assert [t for _, t in md_render.doc_toc(blocks3)] == ["甲", "乙", "丙"]


def test_toc_skips_level1_and_deeper():
    md = "# 一级\n\n## 甲\n\n### 甲一\n\n### 甲二\n\n#### 甲一零一"
    toc = md_render.doc_toc(md_render.parse_blocks(md))
    assert [t for _, t in toc] == ["甲", "甲一", "甲二"]


# ---------- docx ----------

def test_docx_structure_readback(job, tmp_path):
    docx = pytest.importorskip("docx")
    out = tmp_path / "out.docx"
    md_render.render_docx(job, SAMPLE_MD, out)
    assert out.exists() and out.stat().st_size > 0

    doc = docx.Document(str(out))
    styles = [p.style.name for p in doc.paragraphs]
    texts = [p.text for p in doc.paragraphs]
    joined = "\n".join(texts)

    # 标题层级：Heading 1/2 真实样式
    assert "Heading 2" in styles, styles
    assert any(p.style.name == "List Bullet" for p in doc.paragraphs), styles
    assert any(p.style.name == "List Number" for p in doc.paragraphs), styles

    # 真表格：1 表（2 列 × 3 行：表头 + 2 行数据）
    assert len(doc.tables) == 1
    table = doc.tables[0]
    assert len(table.columns) == 2
    header_bold = [run.bold for cell in table.rows[0].cells for para in cell.paragraphs for run in para.runs]
    assert header_bold and all(header_bold), "表头必须加粗"
    assert "黄芪" in table.rows[1].cells[0].text
    assert "30g" in table.rows[1].cells[1].text

    # run 级加粗（不是被剥掉）
    bold_paras = [p.text for p in doc.paragraphs if any(run.bold for run in p.runs)]
    assert any("加粗" in t for t in bold_paras), bold_paras

    # 文档信息块 + 目录
    assert "文档信息" in joined
    assert "2026-10-07 11:39" in joined, "元信息时间必须是北京时间"
    assert "目录" in joined

    # 不再出现字面标记
    assert "**" not in joined
    assert "|---" not in joined


def test_docx_inline_code_and_quote(job, tmp_path):
    out = tmp_path / "code.docx"
    md_render.render_docx(job, SAMPLE_MD, out)
    doc = pytest.importorskip("docx").Document(str(out))
    code_runs = [run.text for p in doc.paragraphs for run in p.runs if run.font.name == "Consolas"]
    assert "inline_code" in code_runs, code_runs
    assert any(p.style.name == "Intense Quote" for p in doc.paragraphs), "引用应保留"


# ---------- txt ----------

def test_text_keeps_list_numbers_and_bullets(job):
    out = md_render.render_text(job, SAMPLE_MD)
    assert "1. 第一步" in out and "2. 第二步" in out, "有序列表序号不能被删掉"
    assert "• 要点甲" in out
    assert "黄芪 | 30g" in out, "表格应按列分隔保留"
    assert "**" not in out and "`" not in out


def test_text_has_meta_header(job):
    out = md_render.render_text(job, SAMPLE_MD)
    assert out.startswith(job["title"])
    assert "任务创建时间：2026-10-07 11:39" in out


# ---------- html ----------

def test_html_has_table_meta_and_toc(job):
    page = md_render.render_html(job, SAMPLE_MD)
    assert "<table>" in page and "<th>药材</th>" in page
    assert "文档信息" in page and "2026-10-07 11:39" in page
    assert "class=\"toc\"" in page and "一、结论先行" in page
    assert "<strong>加粗</strong>" in page
    assert "<code>inline_code</code>" in page


def test_html_without_toc_when_few_headings(job):
    page = md_render.render_html(job, "# 单标题\n\n正文")
    assert "class=\"toc\"" not in page


def test_html_escapes_injection(job):
    page = md_render.render_html(job, "# <script>alert(1)</script>\n\n正文")
    assert "<script>" not in page
    assert "&lt;script&gt;" in page


# ---------- 数学公式 ----------

def test_html_renders_inline_math_as_mathml(job):
    """行内 $…$ → MathML（浏览器原生渲染，不依赖 JS/CDN）"""
    page = md_render.render_html(job, "质能方程 $E=mc^2$ 成立")
    assert "<math" in page
    assert "$E=mc^2$" not in page


def test_html_renders_block_math_without_invalid_nesting(job):
    """整段 $$…$$ → 居中公式块；不能再包 <p>（<p><div> 会被浏览器提前闭合）"""
    page = md_render.render_html(job, "$$\\frac{a}{b}$$")
    assert 'class="math-block"' in page
    assert "<math" in page
    assert "<p><div" not in page


def test_html_degrades_math_when_disabled(job):
    """PDF 的 weasyprint 路径传 math=False：既不转 MathML，也不许把 $\\frac{} 丢进 PDF"""
    page = md_render.render_html(job, "$\\frac{a}{b}$ 与 $x^2$", math=False)
    assert "<math" not in page
    assert "$" not in page.split("<body>")[1]
    assert "\\frac" not in page.split("<body>")[1]
    assert "(a)/(b)" in page


def test_dollar_prices_are_not_math(job):
    """★ 转录里讲价格很常见：`$5 到 $10` 不能被当成公式（闭合 $ 后紧跟数字不算闭合）"""
    page = md_render.render_html(job, "价格 $5 到 $10 之间")
    body = page.split("<body>")[1]
    assert "<math" not in body
    assert "$5 到 $10" in body


def test_math_tight_against_chinese_still_parses(job):
    """中文不算 word 字符（与前端 JS \\w 一致）：`价格$x$元` 必须能解析成公式"""
    page = md_render.render_html(job, "价格$x$元")
    assert "<math" in page


def test_math_closing_delimiter_before_digit_is_rejected(job):
    """闭合 $ 后紧跟数字不算闭合（前端插件同一规则），避免把价格后半个数字吞掉"""
    page = md_render.render_html(job, "单价 $x$10 元")
    assert "<math" not in page.split("<body>")[1]


def test_html_does_not_convert_math_in_code(job):
    page = md_render.render_html(job, "```\n$x^2$\n```")
    assert "<math" not in page
    assert "$x^2$" in page


def test_inline_code_wrapping_whole_formula_is_unwrapped(job):
    """★ 模型常把公式写成 `$A \\neq A$`（反引号）：整段是公式就解包，否则界面/导出露出 LaTeX"""
    body = md_render.render_html(job, "并借 `$A \\neq A$` 与 `$A=A+BA$` 概括").split("<body>")[1]
    assert body.count("<math") == 2
    assert "<code>" not in body
    assert "\\neq" not in body


def test_bold_with_cjk_punct_before_closing_delimiter(job):
    """★ CommonMark 中文坑：`**一句话结论：**正文` 闭合 `**` 前是标点、后是汉字 ⇒ 不成立"""
    body = md_render.render_html(job, "**一句话结论：**这份内容").split("<body>")[1]
    assert "<strong>一句话结论：</strong>" in body
    assert "**" not in body
    assert "\u200b" not in body


def test_stray_bold_marker_at_heading_tail(job):
    """模型手滑：`## 立论评估**` 的尾随 `**` 不该出现在标题里"""
    page = md_render.render_html(job, "## 立论评估**")
    assert "<h2>立论评估</h2>" in page


def test_code_symbol_used_inside_a_formula_becomes_math(job):
    """同一批符号混写：`$A$` 走公式、`BA` 走代码 ⇒ 导出件里灰底等宽夹在数学中间像乱码"""
    body = md_render.render_html(
        job, "借 `$A \\neq A$` 与 `$A=A+BA$`；原文没有定义 `$A$`、`BA` 与“差异”"
    ).split("<body>")[1]
    assert "<code>BA</code>" not in body
    assert body.count("<math") >= 3


def test_code_identifier_absent_from_formulas_stays_code(job):
    """判据只看公式字母序列：`API` 没在任何公式里出现，必须保持代码"""
    body = md_render.render_html(job, "公式 `$A=BA$` 之外，`API` 与 `$PATH` 仍是代码").split("<body>")[1]
    assert "<code>API</code>" in body
    assert "<code>$PATH</code>" in body


def test_inline_code_that_is_not_a_formula_stays_code(job):
    """金额/变量/命令不当公式：保持行内代码原样"""
    body = md_render.render_html(job, "价格 `$5`、`$10`，命令 `$HOME`，代码 `print(1)`").split("<body>")[1]
    assert "<math" not in body
    assert "<code>$5</code>" in body
    assert "<code>$HOME</code>" in body
    assert "<code>print(1)</code>" in body


def test_escaped_dollar_stays_text(job):
    """★ markdown-it 会吃掉 `\\$` 的反斜杠：入口必须用哨兵保护，否则 `$5` 会被当定界符"""
    body = md_render.render_html(job, "美元 \\$5 与 $x$ 的价格").split("<body>")[1]
    assert body.count("<math") == 1
    assert "$5" in body


def test_native_latex_delimiters(job):
    """模型偶尔写 `\\(…\\)` / `\\[…\\]`：也要渲染，不能漏出反斜杠"""
    body = md_render.render_html(job, "行内 \\(a+b\\) 与\n\n\\[c^2\\]\n").split("<body>")[1]
    assert "<math" in body
    assert "\\(" not in body and "\\[" not in body


def test_math_fence_renders_as_formula(job):
    """```math 围栏内容本身是公式，不该走代码块样式"""
    page = md_render.render_html(job, "```math\n\\frac{a}{b}\n```")
    assert 'class="math-block"' in page
    assert "<pre>" not in page


def test_inline_double_dollar_gets_block_wrapper(job):
    """段落中间的 `$$…$$` 也要居中独占一行（不能躺在 <p> 里当行内公式）"""
    body = md_render.render_html(job, "前 $$x$$ 后 $$y$$").split("<body>")[1]
    assert body.count("math-block-inline") == 2


def test_docx_downgrades_math_to_plain(job, tmp_path):
    """Word 不支持数学排版：$\\frac{a}{b}$ 必须变成可读纯文本"""
    docx = pytest.importorskip("docx")
    out = tmp_path / "math.docx"
    md_render.render_docx(job, "行内 $\\frac{a}{b}$ 结果", out)
    text = "\n".join(p.text for p in docx.Document(str(out)).paragraphs)
    assert "\\frac" not in text
    assert "(a)/(b)" in text


def test_text_downgrades_math_to_plain(job):
    out = md_render.render_text(job, "行内 $a \\geq b$ 比较")
    assert "\\geq" not in out
    assert "≥" in out


# ---------- pdf ----------

def test_pdf_fpdf2_path(job, tmp_path, monkeypatch):
    """fpdf2 兜底路径：伪造 weasyprint ImportError，出合法 PDF"""
    import builtins

    real_import = builtins.__import__

    def _fake_import(name, *args, **kwargs):
        if name == "weasyprint":
            raise ImportError("no weasyprint in this env")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", _fake_import)

    out = tmp_path / "out.pdf"
    md_render.render_pdf(job, SAMPLE_MD, out)
    assert out.exists()
    raw = out.read_bytes()
    assert raw[:5] == b"%PDF-"
    assert raw.rstrip()[-5:] == b"%%EOF"
    assert len(raw) > 3000


def test_pdf_font_missing_is_explicit(job, tmp_path, monkeypatch):
    """字体缺失必须明确报错，不能静默出乱码 PDF"""
    monkeypatch.setattr(md_render, "_MS_YAHEI", str(tmp_path / "nope.ttc"))
    with pytest.raises(FileNotFoundError) as exc:
        md_render._render_pdf_fpdf(job, md_render.parse_blocks(SAMPLE_MD), tmp_path / "x.pdf")
    assert "EXPORT_PDF_FONT" in str(exc.value)


# ---------- 端点 ----------

@pytest.fixture
def client():
    """只挂 export 路由的最小 app（端点校验行为）"""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from routers.export import router as export_router

    app = FastAPI()
    app.include_router(export_router, prefix="/api/export")
    return TestClient(app, client=('127.0.0.1', 50000))


@pytest.mark.parametrize("fmt", ["docx", "pdf", "html", "txt"])
def test_export_endpoint_404_for_missing_job(client, fmt):
    """端点校验保持：404 任务不存在（ExportRequest.format 是必填字段）"""
    resp = client.post(f"/api/export/{fmt}", json={"job_id": "deadbeef", "format": fmt})
    assert resp.status_code == 404
    assert "不存在" in resp.json()["detail"]


def test_export_endpoint_400_without_result_text(client):
    """端点校验保持：400 任务没有结果文本"""
    import routers.export as export_router_mod

    with patch.object(export_router_mod, "get_job", return_value={"id": "abc12345", "result_text": None}):
        resp = client.post("/api/export/html", json={"job_id": "abc12345", "format": "html"})
    assert resp.status_code == 400
    assert "没有结果文本" in resp.json()["detail"]


def test_export_html_endpoint_end_to_end(client, tmp_path, monkeypatch):
    """端点 → md_render 全链：真实生成 HTML 文件并含文档信息块"""
    import routers.export as export_router_mod

    job = {
        "id": "abc12345deadbeef",
        "title": "端到端导出",
        "platform": "B站",
        "input_url": "https://www.bilibili.com/video/BV1",
        "model": "glm-5-2",
        "created_at": "2026-10-07 03:39:04",
        "result_text": "## 甲\n\n正文 **加粗**\n\n## 乙\n\n正文\n\n## 丙\n\n正文",
    }
    with patch.object(export_router_mod, "get_job", return_value=job), \
         patch.object(export_router_mod, "EXPORT_DIR", tmp_path):
        resp = client.post("/api/export/html", json={"job_id": job["id"], "format": "html"})
    assert resp.status_code == 200
    written = list(tmp_path.glob("*.html"))
    assert len(written) == 1
    content = written[0].read_text(encoding="utf-8")
    assert "2026-10-07 11:39" in content
    assert "<strong>加粗</strong>" in content
    assert "class=\"toc\"" in content
