"""Word 排版工具箱。

集中处理中文学位论文排版的几个"坑"：

* **中文字体必须写进 ``w:eastAsia``**，只设 ``rFonts.ascii`` 在 Word 里中文仍是
  默认等线体；
* **三线表**没有内置样式，需要手工给表格和表头行分别写 ``tblBorders`` /
  ``tcBorders``；
* **页码**必须用 ``PAGE`` 域，且页码所在的 ``footer`` 需要与正文节关联；
* **目录**用 ``TOC`` 域，并在 ``settings.xml`` 里置 ``updateFields``，这样读者
  打开文档时 Word 会自动重建目录，不会看到一片空白。
"""

from __future__ import annotations

import re
from pathlib import Path

from docx import Document
from docx.enum.section import WD_SECTION
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_LINE_SPACING
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor

SONG = "宋体"
HEI = "黑体"
KAI = "楷体"
LATIN = "Times New Roman"
MONO = "Consolas"

# 正文段落里的强调标记写法：``**强调**``。``**kwargs`` 这种真实代码写法不能被误吃，
# 所以紧跟在英文字母/下划线前的双星号先替换成私有区占位符，落笔时再还原。
_BOLD_GUARD = re.compile(r"\*\*(?=[A-Za-z_])")
_BOLD_SENTINEL = "\ue000"


# ---------------------------------------------------------------- 底层 XML 工具
def _rfonts(run_or_style_element, east: str, latin: str) -> None:
    rpr = run_or_style_element.get_or_add_rPr()
    fonts = rpr.find(qn("w:rFonts"))
    if fonts is None:
        fonts = OxmlElement("w:rFonts")
        rpr.insert(0, fonts)
    fonts.set(qn("w:ascii"), latin)
    fonts.set(qn("w:hAnsi"), latin)
    fonts.set(qn("w:eastAsia"), east)
    fonts.set(qn("w:cs"), latin)


def set_run_font(run, size: float = 12, east: str = SONG, latin: str = LATIN,
                 bold: bool = False, color: RGBColor | None = None) -> None:
    run.font.size = Pt(size)
    run.font.bold = bold
    run.font.name = latin
    _rfonts(run._element, east, latin)
    if color is not None:
        run.font.color.rgb = color


def set_para_format(paragraph, first_line_indent_chars: float = 2.0,
                    line_spacing: float = 1.5, space_before: float = 0,
                    space_after: float = 0, align=WD_ALIGN_PARAGRAPH.JUSTIFY,
                    left_indent_cm: float = 0) -> None:
    pf = paragraph.paragraph_format
    pf.line_spacing = line_spacing
    pf.space_before = Pt(space_before)
    pf.space_after = Pt(space_after)
    pf.alignment = align
    pf.left_indent = Cm(left_indent_cm)
    if first_line_indent_chars:
        # 用字符单位缩进，保证换字号后仍是"两字符"
        ppr = paragraph._p.get_or_add_pPr()
        ind = ppr.find(qn("w:ind"))
        if ind is None:
            ind = OxmlElement("w:ind")
            ppr.append(ind)
        ind.set(qn("w:firstLineChars"), str(int(first_line_indent_chars * 100)))
        ind.set(qn("w:firstLine"), str(int(first_line_indent_chars * 240)))


def shade(paragraph_or_cell, hex_fill: str = "F2F2F2") -> None:
    el = paragraph_or_cell._element
    pr = el.get_or_add_pPr() if hasattr(el, "get_or_add_pPr") else el.get_or_add_tcPr()
    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:color"), "auto")
    shd.set(qn("w:fill"), hex_fill)
    pr.append(shd)


def add_page_number_footer(section) -> None:
    footer = section.footer
    para = footer.paragraphs[0]
    para.alignment = WD_ALIGN_PARAGRAPH.CENTER
    run = para.add_run()
    set_run_font(run, 9, SONG)
    fld_begin = OxmlElement("w:fldChar")
    fld_begin.set(qn("w:fldCharType"), "begin")
    instr = OxmlElement("w:instrText")
    instr.set(qn("xml:space"), "preserve")
    instr.text = " PAGE "
    fld_end = OxmlElement("w:fldChar")
    fld_end.set(qn("w:fldCharType"), "end")
    run._r.append(fld_begin)
    run._r.append(instr)
    run._r.append(fld_end)


def enable_update_fields(doc: Document) -> None:
    """让 Word 打开文档时自动更新域（目录、页码）。"""
    settings = doc.settings.element
    if settings.find(qn("w:updateFields")) is None:
        el = OxmlElement("w:updateFields")
        el.set(qn("w:val"), "true")
        settings.append(el)


def _border(el, edge: str, sz: int = 8, val: str = "single") -> None:
    borders = el
    tag = f"w:{edge}"
    node = borders.find(qn(tag))
    if node is None:
        node = OxmlElement(tag)
        borders.append(node)
    node.set(qn("w:val"), val)
    node.set(qn("w:sz"), str(sz))
    node.set(qn("w:space"), "0")
    node.set(qn("w:color"), "000000")


# ---------------------------------------------------------------- 文档骨架
class ThesisDoc:
    """论文风格的文档构建器。"""

    def __init__(self) -> None:
        self.doc = Document()
        self._setup_page()
        self._setup_styles()
        self.fig_no = 0
        self.tab_no = 0
        self.chapter = 0

    # ------------------------------------------------------------ 页面与样式
    def _setup_page(self) -> None:
        sec = self.doc.sections[0]
        sec.page_width = Cm(21.0)
        sec.page_height = Cm(29.7)
        sec.top_margin = Cm(2.5)
        sec.bottom_margin = Cm(2.5)
        sec.left_margin = Cm(3.0)
        sec.right_margin = Cm(2.5)
        sec.header_distance = Cm(1.5)
        sec.footer_distance = Cm(1.75)

    def _setup_styles(self) -> None:
        normal = self.doc.styles["Normal"]
        normal.font.size = Pt(12)
        normal.font.name = LATIN
        _rfonts(normal.element, SONG, LATIN)
        normal.paragraph_format.line_spacing = 1.5
        normal.paragraph_format.space_after = Pt(0)

        for level, size, font, before, after in (
            (1, 16, HEI, 18, 12),
            (2, 14, HEI, 12, 8),
            (3, 12, HEI, 8, 6),
        ):
            style = self.doc.styles[f"Heading {level}"]
            style.font.size = Pt(size)
            style.font.bold = True
            style.font.name = LATIN
            style.font.color.rgb = RGBColor(0, 0, 0)
            _rfonts(style.element, font, LATIN)
            style.paragraph_format.space_before = Pt(before)
            style.paragraph_format.space_after = Pt(after)
            style.paragraph_format.line_spacing = 1.5
            style.paragraph_format.alignment = (
                WD_ALIGN_PARAGRAPH.CENTER if level == 1 else WD_ALIGN_PARAGRAPH.LEFT
            )

    # ------------------------------------------------------------ 基础块
    def h1(self, text: str, chapter: bool = True, new_page: bool | None = None) -> None:
        """一级标题。

        ``new_page`` 为真时通过"标题自身的段前分页"换页，而不是插入一个只含分页符的
        空段落——后者会在页面刚好写满时多出一张空白页（Word 中很常见的排版事故）。
        """
        if chapter:
            self.chapter += 1
            self.fig_no = 0
            self.tab_no = 0
        p = self.doc.add_heading(text, level=1)
        p.paragraph_format.page_break_before = chapter if new_page is None else new_page

    def h2(self, text: str) -> None:
        self.doc.add_heading(text, level=2)

    def h3(self, text: str) -> None:
        self.doc.add_heading(text, level=3)

    def p(self, text: str, indent: bool = True, size: float = 12, align=None,
          bold: bool = False, east: str = SONG, space_after: float = 0) -> None:
        # 支持正文里的 **强调** 标记；但 ``**kwargs`` 这类紧跟英文字母的双星号是真实
        # 代码写法，先用占位符保护，避免被当成强调标记吞掉。
        text = _BOLD_GUARD.sub(_BOLD_SENTINEL, text)
        para = self.doc.add_paragraph()
        segments = text.split("**")
        if len(segments) == 1:
            run = para.add_run(text.replace(_BOLD_SENTINEL, "**"))
            set_run_font(run, size, east, bold=bold)
        else:
            for i, seg in enumerate(segments):
                if not seg:
                    continue
                run = para.add_run(seg.replace(_BOLD_SENTINEL, "**"))
                set_run_font(run, size, east, bold=bold or i % 2 == 1)
        set_para_format(
            para,
            first_line_indent_chars=2.0 if indent else 0,
            # 注意 WD_ALIGN_PARAGRAPH.LEFT 的枚举值是 0（假值），不能写成 `align or ...`
            align=WD_ALIGN_PARAGRAPH.JUSTIFY if align is None else align,
            space_after=space_after,
        )

    def rich(self, parts: list[tuple[str, bool]]) -> None:
        """一段内混排粗体。``parts`` 为 (文本, 是否加粗)。"""
        para = self.doc.add_paragraph()
        for text, bold in parts:
            run = para.add_run(text)
            set_run_font(run, 12, SONG, bold=bold)
        set_para_format(para, first_line_indent_chars=2.0)

    def bullets(self, items: list[str]) -> None:
        for item in items:
            para = self.doc.add_paragraph()
            run = para.add_run("· " + item)
            set_run_font(run, 12, SONG)
            set_para_format(
                para, first_line_indent_chars=0, left_indent_cm=0.74,
                align=WD_ALIGN_PARAGRAPH.JUSTIFY,
            )

    def numbered(self, items: list[str]) -> None:
        for i, item in enumerate(items, 1):
            para = self.doc.add_paragraph()
            run = para.add_run(f"({i}) {item}")
            set_run_font(run, 12, SONG)
            set_para_format(para, first_line_indent_chars=0, left_indent_cm=0.74)

    def quote(self, text: str) -> None:
        para = self.doc.add_paragraph()
        run = para.add_run(text)
        set_run_font(run, 10.5, KAI)
        set_para_format(para, first_line_indent_chars=0, left_indent_cm=0.74,
                        line_spacing=1.3)

    def spacer(self, pts: float = 6) -> None:
        para = self.doc.add_paragraph()
        para.add_run("")
        para.paragraph_format.space_after = Pt(pts)

    def page_break(self) -> None:
        from docx.enum.text import WD_BREAK

        self.doc.add_paragraph().add_run().add_break(WD_BREAK.PAGE)

    # ------------------------------------------------------------ 图表
    def figure(self, image: Path, caption: str, width_cm: float = 14.5,
               chapter_aware: bool = True) -> None:
        para = self.doc.add_paragraph()
        para.alignment = WD_ALIGN_PARAGRAPH.CENTER
        para.paragraph_format.space_before = Pt(6)
        para.add_run().add_picture(str(image), width=Cm(width_cm))

        cap = self.doc.add_paragraph()
        cap.alignment = WD_ALIGN_PARAGRAPH.CENTER
        if chapter_aware:
            self.fig_no += 1
            label = f"图 {self.chapter}-{self.fig_no}  {caption}"
        else:
            label = caption
        run = cap.add_run(label)
        set_run_font(run, 10.5, SONG)
        set_para_format(cap, first_line_indent_chars=0,
                        align=WD_ALIGN_PARAGRAPH.CENTER, space_after=8,
                        line_spacing=1.3)

    def table(self, header: list[str], rows: list[list], caption: str,
              col_widths_cm: list[float] | None = None,
              font_size: float = 10, align_right_cols: tuple[int, ...] = (),
              left_cols: tuple[int, ...] = (),
              auto_number: bool = True) -> None:
        if caption:
            if auto_number:
                self.tab_no += 1
                label = f"表 {self.chapter}-{self.tab_no}  {caption}"
            else:
                label = caption
            cap = self.doc.add_paragraph()
            cap.alignment = WD_ALIGN_PARAGRAPH.CENTER
            run = cap.add_run(label)
            set_run_font(run, 10.5, SONG)
            set_para_format(cap, first_line_indent_chars=0,
                            align=WD_ALIGN_PARAGRAPH.CENTER, space_before=8,
                            line_spacing=1.3)

        table = self.doc.add_table(rows=1, cols=len(header))
        table.alignment = WD_TABLE_ALIGNMENT.CENTER
        table.autofit = False

        tbl_pr = table._tbl.tblPr
        borders = OxmlElement("w:tblBorders")
        for edge, sz in (("top", 12), ("bottom", 12)):
            _border(borders, edge, sz)
        for edge in ("left", "right", "insideH", "insideV"):
            _border(borders, edge, 0, "none")
        tbl_pr.append(borders)

        hdr = table.rows[0]
        for i, text in enumerate(header):
            cell = hdr.cells[i]
            cell.text = ""
            para = cell.paragraphs[0]
            para.alignment = WD_ALIGN_PARAGRAPH.CENTER
            run = para.add_run(str(text))
            set_run_font(run, font_size, HEI, bold=True)
            set_para_format(para, first_line_indent_chars=0,
                            align=WD_ALIGN_PARAGRAPH.CENTER, line_spacing=1.15)
            tc_pr = cell._tc.get_or_add_tcPr()
            tc_borders = OxmlElement("w:tcBorders")
            _border(tc_borders, "bottom", 8)
            tc_pr.append(tc_borders)
        # 表头重复
        tr_pr = hdr._tr.get_or_add_trPr()
        tbl_header = OxmlElement("w:tblHeader")
        tr_pr.append(tbl_header)

        for row_data in rows:
            row = table.add_row()
            for i, value in enumerate(row_data):
                cell = row.cells[i]
                cell.text = ""
                para = cell.paragraphs[0]
                align = (
                    WD_ALIGN_PARAGRAPH.RIGHT if i in align_right_cols
                    else (
                        WD_ALIGN_PARAGRAPH.LEFT
                        if i in left_cols or len(str(value)) > 16
                        else WD_ALIGN_PARAGRAPH.CENTER
                    )
                )
                run = para.add_run(str(value))
                set_run_font(run, font_size, SONG)
                set_para_format(para, first_line_indent_chars=0, align=align,
                                line_spacing=1.15)

        if col_widths_cm:
            for row in table.rows:
                for i, w in enumerate(col_widths_cm):
                    row.cells[i].width = Cm(w)

        # 让整张表尽量不跨页：除最后一行外，所有单元格段落都"与下段同页"，
        # Word 就会把表格当作一个整体挪到下一页，而不是留下孤立表头。
        for row in table.rows[:-1]:
            for cell in row.cells:
                for para in cell.paragraphs:
                    para.paragraph_format.keep_with_next = True
        if caption:
            cap.paragraph_format.keep_with_next = True

        self.spacer(6)

    def code(self, source: str, caption: str = "", lang: str = "") -> None:
        if caption:
            cap = self.doc.add_paragraph()
            run = cap.add_run(f"{caption}")
            set_run_font(run, 10, KAI)
            set_para_format(cap, first_line_indent_chars=0, space_before=6,
                            line_spacing=1.2)
        lines = source.rstrip("\n").split("\n")
        paras = []
        for line in lines:
            para = self.doc.add_paragraph()
            run = para.add_run(line if line.strip() else " ")
            set_run_font(run, 9, MONO, latin=MONO)
            set_para_format(para, first_line_indent_chars=0, line_spacing=1.0,
                            left_indent_cm=0.4, align=WD_ALIGN_PARAGRAPH.LEFT)
            shade(para, "F5F5F5")
            paras.append(para)
        # 短清单整体不跨页；超过 26 行的长清单允许自然分页，否则会为塞下整块
        # 而在上一页留下大半页空白，反而更难看。
        if len(paras) <= 26:
            for para in paras[:-1]:
                para.paragraph_format.keep_with_next = True
        if caption:
            cap.paragraph_format.keep_with_next = True
        self.spacer(6)

    # ------------------------------------------------------------ 封面/目录
    def cover(self, title: str, subtitle: str, meta_rows: list[tuple[str, str]],
              course: str) -> None:
        for _ in range(2):
            self.doc.add_paragraph()
        p = self.doc.add_paragraph()
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        run = p.add_run(course)
        set_run_font(run, 16, HEI, bold=True)

        for _ in range(3):
            self.doc.add_paragraph()

        # 标题过长时手工断成两行，避免 Word 自动折行把"设计"和"与实现"拆开
        for idx, line in enumerate(title.split("\n")):
            p = self.doc.add_paragraph()
            p.alignment = WD_ALIGN_PARAGRAPH.CENTER
            p.paragraph_format.space_after = Pt(6)
            run = p.add_run(line)
            set_run_font(run, 24, HEI, bold=True)

        p = self.doc.add_paragraph()
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        run = p.add_run(subtitle)
        set_run_font(run, 14, HEI)

        for _ in range(4):
            self.doc.add_paragraph()

        table = self.doc.add_table(rows=0, cols=2)
        table.alignment = WD_TABLE_ALIGNMENT.CENTER
        for label, value in meta_rows:
            row = table.add_row()
            c0, c1 = row.cells
            for cell, text, align in ((c0, label, WD_ALIGN_PARAGRAPH.RIGHT),
                                      (c1, value, WD_ALIGN_PARAGRAPH.LEFT)):
                cell.text = ""
                para = cell.paragraphs[0]
                run = para.add_run(text)
                set_run_font(run, 12, SONG)
                set_para_format(para, first_line_indent_chars=0,
                                align=align, line_spacing=1.6)
            c0.width = Cm(4.2)
            c1.width = Cm(6.5)

        for _ in range(4):
            self.doc.add_paragraph()
        p = self.doc.add_paragraph()
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        run = p.add_run("2026 年 12 月")
        set_run_font(run, 12, SONG)

    def toc(self) -> None:
        # 目录标题本身不进目录：用普通段落手工排成一级标题的样子，
        # 而不是 add_heading（那会让"目  录"这一行也被 TOC 域收录进去）。
        p = self.doc.add_paragraph()
        p.paragraph_format.page_break_before = True
        p.paragraph_format.space_before = Pt(18)
        p.paragraph_format.space_after = Pt(18)
        run = p.add_run("目  录")
        set_run_font(run, 18, HEI, bold=True)
        set_para_format(p, first_line_indent_chars=0,
                        align=WD_ALIGN_PARAGRAPH.CENTER, line_spacing=1.5)
        para = self.doc.add_paragraph()
        run = para.add_run()
        fld_begin = OxmlElement("w:fldChar")
        fld_begin.set(qn("w:fldCharType"), "begin")
        instr = OxmlElement("w:instrText")
        instr.set(qn("xml:space"), "preserve")
        instr.text = r'TOC \o "1-3" \h \z \u'
        fld_sep = OxmlElement("w:fldChar")
        fld_sep.set(qn("w:fldCharType"), "separate")
        placeholder = OxmlElement("w:t")
        placeholder.text = "（在 Word 中按 Ctrl+A 后 F9 可更新目录）"
        fld_end = OxmlElement("w:fldChar")
        fld_end.set(qn("w:fldCharType"), "end")
        for el in (fld_begin, instr, fld_sep, placeholder, fld_end):
            run._r.append(el)
        set_run_font(run, 10.5, SONG)
        enable_update_fields(self.doc)

    def save(self, path: str | Path) -> Path:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        self.doc.save(str(path))
        return path
