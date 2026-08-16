#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Markdown -> HTML -> PDF（本机无 pandoc / weasyprint / wkhtmltopdf，只能靠 Chromium）

用法:
    python3 md2pdf.py 输入.md 输出.pdf --color "#17457e" [--subtitle "副标题"] [--html-only]

说明:
    - 只实现本项目文档实际用到的 Markdown 子集: 标题 / 段落 / 有序无序列表(含两级缩进) /
      GFM 表格 / 粗体 / 行内代码 / 引用块 / 分隔线 / 任务框 `- [ ]` / `<!-- pagebreak -->`
    - 中文字体本机只有 WenQuanYi Zen Hei(无粗体字重), 粗体由浏览器合成, 因此层级
      主要靠字号 + 颜色 + 边框区分, 不依赖字重。
    - Chromium 是 snap 包, 读不到 /tmp, 中间 HTML 必须落在 /home/ly 下。
"""
import argparse
import html
import os
import re
import subprocess
import sys
import tempfile

CHROMIUM = "/snap/bin/chromium"


# --------------------------------------------------------------------------
# 行内元素
# --------------------------------------------------------------------------
def inline(text):
    """处理行内标记。先转义 HTML，再按 代码 > 粗体 > 链接 的顺序还原。"""
    out = html.escape(text)
    out = re.sub(r"`([^`]+)`", r"<code>\1</code>", out)
    out = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", out)
    out = re.sub(r"\[([^\]]+)\]\(([^)]+)\)", r"<a href='\2'>\1</a>", out)
    # 任务框
    out = out.replace("[ ]", "<span class='box'></span>")
    out = out.replace("[x]", "<span class='box done'>✓</span>")
    return out


def visible_len(html_text):
    """去掉标签后的可见字符数，用于判断该不该禁止折行。"""
    return len(re.sub(r"<[^>]+>", "", html_text).strip())


def render_cell(text, is_head=False):
    """表格单元格: 首字符 ✓ / ✗ / ⚠ 触发着色; 短单元格禁止逐字折行。"""
    t = inline(text.strip())
    cls = []
    if not is_head:
        if t.startswith("✓"):
            cls.append("ok")
        elif t.startswith("✗") or t.startswith("×"):
            cls.append("bad")
        elif t.startswith("⚠"):
            cls.append("warn")
    # 「⚠ 致命」「● 重要」「W1」这类短标签被压成一列一字非常难读
    plain = re.sub(r"<[^>]+>", "", t).strip()
    is_date_like = bool(plain) and re.fullmatch(r"[\d\s/\-—–.:~+×]+", plain)
    if visible_len(t) <= 8 or is_date_like:
        cls.append("nw")
    return (" class='%s'" % " ".join(cls)) if cls else "", t


# --------------------------------------------------------------------------
# 块级元素
# --------------------------------------------------------------------------
def md_to_html(md):
    lines = md.split("\n")
    out = []
    i = 0
    n = len(lines)

    def close_lists(stack):
        while stack:
            out.append("</%s>" % stack.pop())

    list_stack = []  # 元素为 'ul' / 'ol'

    while i < n:
        line = lines[i]
        stripped = line.strip()

        # 强制分页
        if stripped == "<!-- pagebreak -->":
            close_lists(list_stack)
            out.append("<div class='pagebreak'></div>")
            i += 1
            continue

        # 空行
        if not stripped:
            close_lists(list_stack)
            i += 1
            continue

        # 分隔线
        if re.fullmatch(r"-{3,}|\*{3,}", stripped):
            close_lists(list_stack)
            out.append("<hr>")
            i += 1
            continue

        # 标题
        m = re.match(r"^(#{1,5})\s+(.*)$", stripped)
        if m:
            close_lists(list_stack)
            lv = len(m.group(1))
            out.append("<h%d>%s</h%d>" % (lv, inline(m.group(2)), lv))
            i += 1
            continue

        # 表格: 当前行含 | 且下一行是分隔行
        if "|" in stripped and i + 1 < n and re.fullmatch(
            r"\|?[\s:\-|]+\|?", lines[i + 1].strip()
        ) and "-" in lines[i + 1]:
            close_lists(list_stack)
            header = [c for c in stripped.strip("|").split("|")]
            aligns = []
            for spec in lines[i + 1].strip().strip("|").split("|"):
                spec = spec.strip()
                if spec.startswith(":") and spec.endswith(":"):
                    aligns.append("center")
                elif spec.endswith(":"):
                    aligns.append("right")
                else:
                    aligns.append("left")
            out.append("<table><thead><tr>")
            for idx, cell in enumerate(header):
                a = aligns[idx] if idx < len(aligns) else "left"
                cls, t = render_cell(cell, is_head=True)
                out.append("<th%s style='text-align:%s'>%s</th>" % (cls, a, t))
            out.append("</tr></thead><tbody>")
            i += 2
            while i < n and "|" in lines[i] and lines[i].strip():
                cells = lines[i].strip().strip("|").split("|")
                out.append("<tr>")
                for idx, cell in enumerate(cells):
                    a = aligns[idx] if idx < len(aligns) else "left"
                    cls, t = render_cell(cell)
                    out.append("<td%s style='text-align:%s'>%s</td>" % (cls, a, t))
                out.append("</tr>")
                i += 1
            out.append("</tbody></table>")
            continue

        # 引用块
        if stripped.startswith(">"):
            close_lists(list_stack)
            buf = []
            while i < n and lines[i].strip().startswith(">"):
                buf.append(lines[i].strip().lstrip(">").strip())
                i += 1
            out.append("<blockquote>%s</blockquote>" % inline(" ".join(buf)))
            continue

        # 列表（支持一级缩进嵌套）
        m = re.match(r"^(\s*)([-*]|\d+\.)\s+(.*)$", line)
        if m:
            indent = len(m.group(1))
            kind = "ul" if m.group(2) in ("-", "*") else "ol"
            depth = 1 + indent // 2  # 每 2 空格算一级

            while len(list_stack) > depth:
                out.append("</%s>" % list_stack.pop())
            while len(list_stack) < depth:
                out.append("<%s>" % kind)
                list_stack.append(kind)
            if list_stack and list_stack[-1] != kind:
                out.append("</%s>" % list_stack.pop())
                out.append("<%s>" % kind)
                list_stack.append(kind)

            out.append("<li>%s</li>" % inline(m.group(3)))
            i += 1
            continue

        # 普通段落
        close_lists(list_stack)
        buf = [stripped]
        i += 1
        while i < n and lines[i].strip() and not re.match(
            r"^(\s*)([-*]|\d+\.|#{1,5}\s|>)", lines[i]
        ) and "|" not in lines[i]:
            buf.append(lines[i].strip())
            i += 1
        out.append("<p>%s</p>" % inline(" ".join(buf)))

    close_lists(list_stack)
    return "\n".join(out)


# --------------------------------------------------------------------------
# 页面模板
# --------------------------------------------------------------------------
CSS = """
@page { size: %(size)s; margin: 14mm 12mm 15mm 12mm; }
* { box-sizing: border-box; }
body {
  font-family: "WenQuanYi Zen Hei", "Noto Sans CJK SC", sans-serif;
  font-size: 10.5pt; line-height: 1.75; color: #1c1c1c; margin: 0;
  word-break: break-word;
}
h1 {
  font-size: 21pt; color: #fff; background: %(c)s; margin: 0 0 14pt 0;
  padding: 14pt 12pt 12pt 12pt; line-height: 1.35; letter-spacing: 0.5px;
}
h1 .sub { display: block; font-size: 10.5pt; opacity: .88; margin-top: 6pt; letter-spacing: 0; }
h2 {
  font-size: 15pt; color: %(c)s; margin: 20pt 0 9pt 0; padding: 0 0 5pt 0;
  border-bottom: 2.5pt solid %(c)s; page-break-after: avoid; line-height: 1.4;
}
h3 {
  font-size: 12.5pt; color: %(c)s; margin: 14pt 0 7pt 0; padding-left: 8pt;
  border-left: 4pt solid %(c)s; page-break-after: avoid; line-height: 1.45;
}
h4 {
  font-size: 11pt; color: #333; margin: 11pt 0 5pt 0; page-break-after: avoid;
  background: %(bg)s; padding: 3pt 7pt; display: inline-block; border-radius: 2pt;
}
h5 { font-size: 10.5pt; color: #444; margin: 9pt 0 4pt 0; page-break-after: avoid; }
p { margin: 6pt 0; }
ul, ol { margin: 5pt 0 5pt 0; padding-left: 20pt; }
li { margin: 2.5pt 0; }
li > ul, li > ol { margin: 2pt 0; }
code {
  font-family: "WenQuanYi Zen Hei Mono", monospace; font-size: 9.5pt;
  background: #f0f2f5; padding: 1pt 4pt; border-radius: 2pt; color: #a5343a;
}
strong { color: %(c)s; }
blockquote {
  margin: 8pt 0; padding: 7pt 10pt; background: %(bg)s;
  border-left: 4pt solid %(c)s; color: #333; font-size: 10pt;
}
hr { border: none; border-top: 1pt solid #d5d8dd; margin: 14pt 0; }
table {
  border-collapse: collapse; width: 100%%; margin: 8pt 0 10pt 0; font-size: 9.5pt;
  page-break-inside: auto;
}
thead { display: table-header-group; }
tr { page-break-inside: avoid; }
th {
  background: %(c)s; color: #fff; padding: 5pt 6pt; border: 0.6pt solid %(c)s;
  font-weight: normal; line-height: 1.5;
}
td { padding: 4.5pt 6pt; border: 0.6pt solid #c8ccd2; line-height: 1.55; vertical-align: top; }
tbody tr:nth-child(even) td { background: #f7f8fa; }
td.ok { color: #14743f; }
td.bad { color: #b3261e; }
td.warn { color: #9a6400; }
.nw { white-space: nowrap; }
.box {
  display: inline-block; width: 9pt; height: 9pt; border: 1pt solid #666;
  border-radius: 1.5pt; margin-right: 3pt; vertical-align: -1pt;
}
.box.done { background: %(c)s; color: #fff; border-color: %(c)s; }
.pagebreak { page-break-after: always; }
a { color: %(c)s; text-decoration: none; }
"""


def build_html(md_text, color, subtitle, landscape=False):
    body = md_to_html(md_text)
    # 把首个 h1 的副标题塞进标题块
    if subtitle:
        body = re.sub(
            r"(<h1>.*?)(</h1>)",
            lambda m: m.group(1) + "<span class='sub'>" + html.escape(subtitle) + "</span>" + m.group(2),
            body, count=1, flags=re.S,
        )
    bg = color + "14"  # 8 位十六进制透明度
    css = CSS % {"c": color, "bg": bg, "size": "A4 landscape" if landscape else "A4"}
    if landscape:
        css += "\nbody{font-size:9pt} table{font-size:8.5pt} h1{font-size:18pt}\n"
    return (
        "<!doctype html><html lang='zh-CN'><head><meta charset='utf-8'>"
        "<style>%s</style></head><body>%s</body></html>" % (css, body)
    )


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("src")
    ap.add_argument("dst")
    ap.add_argument("--color", default="#17457e")
    ap.add_argument("--subtitle", default="")
    ap.add_argument("--landscape", action="store_true", help="横向 A4，用于列多的进度表")
    ap.add_argument("--html-only", action="store_true")
    a = ap.parse_args()

    with open(a.src, encoding="utf-8") as f:
        md = f.read()
    doc = build_html(md, a.color, a.subtitle, a.landscape)

    # snap 版 Chromium 读不到 /tmp，中间文件必须放在源文件旁边
    workdir = os.path.dirname(os.path.abspath(a.src))
    fd, tmp_html = tempfile.mkstemp(suffix=".html", prefix=".md2pdf_", dir=workdir)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(doc)

    if a.html_only:
        print(tmp_html)
        return

    try:
        r = subprocess.run(
            [CHROMIUM, "--headless", "--disable-gpu", "--no-sandbox",
             "--no-pdf-header-footer", "--virtual-time-budget=8000",
             "--print-to-pdf=" + os.path.abspath(a.dst), tmp_html],
            capture_output=True, text=True, timeout=180,
        )
        if not os.path.exists(a.dst) or os.path.getsize(a.dst) < 2000:
            sys.stderr.write(r.stderr[-3000:] + "\n")
            sys.exit("PDF 生成失败: " + a.dst)
        print("OK %s (%d bytes)" % (a.dst, os.path.getsize(a.dst)))
    finally:
        os.unlink(tmp_html)


if __name__ == "__main__":
    main()
