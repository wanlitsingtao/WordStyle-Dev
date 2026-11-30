# -*- coding: utf-8 -*-
"""
文档格式转换程序 - 核心处理模块
整合样式转换、祈使语气转换、标题后插入应答句功能
"""
import os
import sys
import re
import io
import logging
from datetime import datetime
from copy import deepcopy
from collections import defaultdict

try:
    from docx import Document
    from docx.table import _Cell
    from docx.oxml.ns import qn
    from docx.oxml import OxmlElement, parse_xml
    from lxml import etree
    from docx.shared import Emu, Pt, RGBColor
    from docx.enum.style import WD_STYLE_TYPE
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.image.exceptions import UnrecognizedImageError
except ImportError:
    print("错误：未安装 python-docx 库。请运行: pip install python-docx")
    sys.exit(1)

try:
    from PIL import Image
    PIL_AVAILABLE = True
except ImportError:
    PIL_AVAILABLE = False


# ==================== 配置常量 ====================
DEFAULT_TARGET = "Normal"
DEFAULT_TABLE_STYLE = "Body Text"
DEFAULT_IMAGE_STYLE = "Body Text"
IMAGE_SCALE_RATIO = 2 / 3
LIST_BULLET_SYMBOL = "● "
TABLE_BORDER_SIZE = '4'
TABLE_BORDER_COLOR = '000000'
ANSWER_TEXT = "应答：本投标人理解并满足要求。"
ANSWER_STYLE = "应答句"
HEADING_STYLE_IDS = {'1', '2', '3', '4', '5', '6', '7', '8', '9'}
HEADING_STYLES = {f"Heading {i}" for i in range(1, 10)}

# 样式映射表
STYLE_MAP = {
    "Heading 1": "Heading 1",
    "Heading 2": "Heading 2",
    "Heading 3": "Heading 3",
    "Heading 4": "Heading 4",
    "Heading 5": "Heading 5",
    "Heading 6": "Heading 6",
    "List Paragraph": "List Paragraph",
}

OUTLINE_STYLE_MAP = {
    1: "Heading 1", 2: "Heading 2", 3: "Heading 3",
    4: "Heading 4", 5: "Heading 5", 6: "Heading 6",
    7: "Heading 7", 8: "Heading 8", 9: "Heading 9",
}

# ==================== 样式映射：候选解析与宽松比较 ====================
# [2026-09-18] 默认样式映射支持"一个源样式对应多个候选目标样式"（多对多）。
# 历史数据是单个字符串，视作"只有一个候选"，取值行为与改造前完全一致。
STYLE_CANDIDATE_LIMIT = 5   # 每个源样式最多保留的候选数（新的排最前，超出丢最旧）


def normalize_style_name(name):
    """把样式名归一化，仅用于宽松查找，绝不作为结果写回文档。

    规则：忽略大小写、忽略全部空白（半角/全角/制表符/不换行空格），
    并把中文「标题」与英文「heading」视为同一种写法。
    例：'Heading 1' / 'heading1' / '标题 1' / '标题1' 归一后均为 'heading1'。
    """
    if not name:
        return ""
    s = str(name)
    for ch in ("\u3000", "\xa0", "\t", "\r", "\n"):
        s = s.replace(ch, " ")
    s = re.sub(r"\s+", "", s)
    s = s.lower()
    s = s.replace("标题", "heading")
    return s


def as_style_candidates(value):
    """把样式映射的值归一化成"有序候选列表"。

    兼容三种历史形态：
      None / 空串              -> []                        （未配置）
      '标题1'                  -> ['标题1']                  （旧数据：单一候选）
      ['投标标题1', '标题1']     -> 去掉空项后的列表            （新数据：按优先级排序）
    """
    if value is None:
        return []
    if isinstance(value, str):
        return [value] if value else []
    if isinstance(value, (list, tuple)):
        return [str(v) for v in value if isinstance(v, str) and v]
    return []


def _as_bool(value, default=False):
    """把配置里的勾选值宽容地转成布尔。

    前端可能传来 bool（JSON 原生）或 'true'/'false'/'1'/'0'（字符串化后的旧数据）。
    认不出来的值一律返回 default，避免"看不懂的值"被误判成不勾选而改变行为。
    """
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        v = value.strip().lower()
        if v in ("true", "1", "yes", "on", "是", "勾选"):
            return True
        if v in ("false", "0", "no", "off", "否", "不勾选"):
            return False
    return default


def merge_style_candidates(old_default, updated_mapping, limit=STYLE_CANDIDATE_LIMIT):
    """把本次配置合入默认候选表（供「⭐ 设为默认」使用）。

    - 本次未涉及的源样式：候选原样保留（并集语义不变，配过就一直记得）
    - 本次涉及的源样式：选中的目标样式排到最前，去重后最多保留 limit 个
    - 下划线开头的键（_answer_config / _table_image_style 等）是独立配置块，
      不参与候选累积，整体覆盖
    - 归一化后，样式键的值一律是列表，读取侧不必再做类型判断
    """
    old_map = old_default if isinstance(old_default, dict) else {}
    new_map = updated_mapping if isinstance(updated_mapping, dict) else {}

    merged = {}
    for key, value in old_map.items():
        if isinstance(key, str) and key.startswith("_"):
            merged[key] = value          # 配置块 / 历史遗留键（如 _remove_chapter_label）：保持原样
        else:
            merged[key] = as_style_candidates(value)

    for key, value in new_map.items():
        if isinstance(key, str) and key.startswith("_"):
            merged[key] = value          # 配置块整体覆盖
            continue
        if not isinstance(value, str) or not value:
            continue                     # 空值不参与累积，保留旧候选
        cands = [c for c in merged.get(key, []) if c != value]
        cands.insert(0, value)
        merged[key] = cands[:limit]

    return merged


def match_style_in_list(style_name, style_names):
    """在样式名列表中查找匹配项：先精确，再宽松（规则同 normalize_style_name）。

    返回列表中真实存在的样式名，找不到返回 None。
    """
    if not style_name or not isinstance(style_name, str):
        return None
    if style_name in style_names:
        return style_name
    key = normalize_style_name(style_name)
    if not key:
        return None
    for name in style_names:
        if normalize_style_name(name) == key:
            return name
    return None


def resolve_default_target(source_style, file_mapping, default_style_map, template_styles,
                           fallback, allow_same_name=False):
    """算出「源样式」在配置界面上应默认选中的模板样式（下拉框回显用）。

    **逐键**判定，与改造前的语义保持一致：

    - 文件级映射里有这个源样式 → **只用它**；它在模板里不存在时直接回落，
      不去看默认候选 —— 这与转换时"文件级映射优先且不回落"的行为一致，
      否则会出现"界面显示 A、实际转换用 B"的错位。
    - 文件级映射里没有这个源样式 → 默认候选（按优先级依次命中）→
      [可选] 源样式同名 → 兜底样式。

    allow_same_name 用于保留各分支改造前的原有行为（标题分支原本有同名回退，正文分支没有）。
    """
    mapping = file_mapping or {}
    defaults = default_style_map or {}

    if source_style in mapping:
        hit = match_style_in_list(mapping.get(source_style), template_styles)
        if hit:
            return hit
    else:
        for cand in as_style_candidates(defaults.get(source_style)):
            hit = match_style_in_list(cand, template_styles)
            if hit:
                return hit

    if allow_same_name:
        hit = match_style_in_list(source_style, template_styles)
        if hit:
            return hit
    if fallback in template_styles:
        return fallback
    return template_styles[0] if template_styles else fallback


# ==================== 模板段落「格式快照」（样式 + 直接格式） ====================
# [2026-09-18] Word 的样式窗格会把「某段落套了 X 样式、又在段落上直接刷了格式」
# 显示成一个额外条目，形如：
#     标题 1 + 四号, 段前: 0 磅, 段后: 0 磅, 行距: 1.5 倍行距
# 这类条目并不是真正的样式（文档 styles.xml 里没有它），而是「样式 + 直接格式」的组合。
# 这里把模板文档里出现过的这类组合提取成「格式快照」，作为可选的目标样式：
# 转换时先套快照里的真实样式，再把直接格式补到段落上，使结果与模板示范段落逐项一致。

# 磅值 → 中文字号名（Word 中文界面的习惯叫法）
CN_FONT_SIZE_NAMES = {
    42.0: "初号", 36.0: "小初", 26.0: "一号", 24.0: "小一", 22.0: "二号",
    18.0: "小二", 16.0: "三号", 15.0: "小三", 14.0: "四号", 12.0: "小四",
    10.5: "五号", 9.0: "小五", 7.5: "六号", 6.5: "小六", 5.5: "七号", 5.0: "八号",
}

# 内置样式名（英文）→ Word 中文界面显示名。仅用于拼快照显示名，绝不改变真实样式名。
BUILTIN_STYLE_CN_NAMES = {
    "Normal": "正文",
    "Body Text": "正文文本",
    "Header": "页眉",
    "Footer": "页脚",
    "Caption": "题注",
    "List Paragraph": "列表段落",
}
for _cn_i in range(1, 10):
    BUILTIN_STYLE_CN_NAMES["Heading %d" % _cn_i] = "标题 %d" % _cn_i
    BUILTIN_STYLE_CN_NAMES["toc %d" % _cn_i] = "目录 %d" % _cn_i
del _cn_i

# 段落对齐值 → 中文叫法
ALIGN_CN_NAMES = {
    "center": "居中", "right": "右对齐", "both": "两端对齐",
    "distribute": "分散对齐", "left": "左对齐",
}


def cn_font_size_name(pt):
    """磅值 → 中文字号名（14.0 → 四号）；没有对应中文名时返回 None。"""
    if pt is None:
        return None
    try:
        return CN_FONT_SIZE_NAMES.get(round(float(pt), 1))
    except (TypeError, ValueError):
        return None


def display_style_name(name):
    """样式名 → Word 中文界面显示名（仅用于拼快照显示名，不改真实样式名）。"""
    if not name:
        return ""
    return BUILTIN_STYLE_CN_NAMES.get(name, name)


def fmt_number(value):
    """把 0.0 / 1.5 / 12.0 写成 0 / 1.5 / 12（去掉多余小数位）。"""
    if value is None:
        return ""
    try:
        f = float(value)
    except (TypeError, ValueError):
        return str(value)
    if abs(f - round(f)) < 1e-6:
        return str(int(round(f)))
    return "%g" % f


def extract_paragraph_direct_format(para):
    """读出段落身上「显式写的」直接格式（不含从样式继承来的）。

    返回 (run_fmt, para_fmt) 两个字典，只收录显式存在的项；
    键不存在 = 该段没写这一项、跟随样式。

    run_fmt  : size_pt / bold / italic / underline / font_eastasia / font_ascii / color
    para_fmt : align / space_before_pt / space_after_pt / line_spacing /
               line_spacing_exact_pt / line_spacing_min_pt /
               first_line_chars / first_line_pt / left_chars / outline_level
    """
    run_fmt = {}
    para_fmt = {}
    try:
        pPr = para._p.pPr
    except Exception:
        return run_fmt, para_fmt

    # ---- 字体级：取段落中第一个带 rPr 的 run 作代表 ----
    rPr = None
    try:
        for run in para.runs:
            if run._r.rPr is not None:
                rPr = run._r.rPr
                break
    except Exception:
        rPr = None

    if rPr is not None:
        sz = rPr.find(qn("w:sz"))
        if sz is not None:
            try:
                run_fmt["size_pt"] = int(sz.get(qn("w:val"))) / 2.0
            except (TypeError, ValueError):
                pass
        else:
            # 只带 w:szCs、不带 w:sz 的段落真实存在（Word 从别处粘贴常见，
            # test.docx 的「■先进性：…」整段就是这样）。不兜底的话，
            # 模板快照会丢掉字号，该段就永远拿不到目标字号。
            szcs = rPr.find(qn("w:szCs"))
            if szcs is not None:
                try:
                    run_fmt["size_pt"] = int(szcs.get(qn("w:val"))) / 2.0
                except (TypeError, ValueError):
                    pass
        for tag, key in (("w:b", "bold"), ("w:i", "italic")):
            el = rPr.find(qn(tag))
            if el is not None:
                val = el.get(qn("w:val"))
                run_fmt[key] = val is None or str(val).lower() not in ("0", "false", "off")
        el = rPr.find(qn("w:u"))
        if el is not None:
            val = el.get(qn("w:val"))
            if val and str(val).lower() != "none":
                run_fmt["underline"] = val
        rf = rPr.find(qn("w:rFonts"))
        if rf is not None:
            ea = rf.get(qn("w:eastAsia"))
            asc = rf.get(qn("w:ascii"))
            if ea:
                run_fmt["font_eastasia"] = ea
            if asc:
                run_fmt["font_ascii"] = asc
        col = rPr.find(qn("w:color"))
        if col is not None:
            val = col.get(qn("w:val"))
            if val and str(val).lower() != "auto":
                run_fmt["color"] = val

    # ---- 段落级 ----
    if pPr is not None:
        jc = pPr.find(qn("w:jc"))
        if jc is not None:
            val = jc.get(qn("w:val"))
            if val:
                para_fmt["align"] = val

        sp = pPr.find(qn("w:spacing"))
        if sp is not None:
            for attr, key in (("w:before", "space_before_pt"), ("w:after", "space_after_pt")):
                raw = sp.get(qn(attr))
                if raw is not None:
                    try:
                        para_fmt[key] = int(raw) / 20.0
                    except (TypeError, ValueError):
                        pass
            raw_line = sp.get(qn("w:line"))
            if raw_line is not None:
                try:
                    line_v = int(raw_line)
                except (TypeError, ValueError):
                    line_v = None
                if line_v is not None:
                    rule = sp.get(qn("w:lineRule"))
                    if rule == "exact":
                        para_fmt["line_spacing_exact_pt"] = line_v / 20.0
                    elif rule == "atLeast":
                        para_fmt["line_spacing_min_pt"] = line_v / 20.0
                    else:
                        para_fmt["line_spacing"] = line_v / 240.0

        ind = pPr.find(qn("w:ind"))
        if ind is not None:
            flc = ind.get(qn("w:firstLineChars"))
            if flc:
                try:
                    para_fmt["first_line_chars"] = int(flc) / 100.0
                except (TypeError, ValueError):
                    pass
            else:
                fl = ind.get(qn("w:firstLine"))
                if fl:
                    try:
                        para_fmt["first_line_pt"] = int(fl) / 20.0
                    except (TypeError, ValueError):
                        pass
            lc = ind.get(qn("w:leftChars"))
            if lc:
                try:
                    para_fmt["left_chars"] = int(lc) / 100.0
                except (TypeError, ValueError):
                    pass

        ol = pPr.find(qn("w:outlineLvl"))
        if ol is not None:
            try:
                para_fmt["outline_level"] = int(ol.get(qn("w:val"))) + 1
            except (TypeError, ValueError):
                pass

    return run_fmt, para_fmt


def build_snapshot_name(style_name, run_fmt, para_fmt):
    """按 Word 样式窗格的写法拼出快照显示名。

    形如「标题 1 + 四号, 段前: 0 磅, 段后: 0 磅, 行距: 1.5 倍行距」。
    段落没有任何直接格式时，返回纯样式显示名（调用方据此跳过，不生成快照）。
    """
    parts = []

    # 字体级
    if run_fmt.get("font_eastasia"):
        parts.append(run_fmt["font_eastasia"])
    if "size_pt" in run_fmt:
        cn = cn_font_size_name(run_fmt["size_pt"])
        parts.append(cn if cn else "%s 磅" % fmt_number(run_fmt["size_pt"]))
    if run_fmt.get("bold"):
        parts.append("加粗")
    if run_fmt.get("italic"):
        parts.append("倾斜")
    if run_fmt.get("color"):
        parts.append("颜色 %s" % run_fmt["color"])

    # 段落级
    if para_fmt.get("align"):
        parts.append(ALIGN_CN_NAMES.get(para_fmt["align"], para_fmt["align"]))
    if "first_line_chars" in para_fmt:
        parts.append("首行缩进: %s 字符" % fmt_number(para_fmt["first_line_chars"]))
    elif "first_line_pt" in para_fmt:
        parts.append("首行缩进: %s 磅" % fmt_number(para_fmt["first_line_pt"]))
    if "left_chars" in para_fmt:
        parts.append("左缩进: %s 字符" % fmt_number(para_fmt["left_chars"]))
    if "space_before_pt" in para_fmt:
        parts.append("段前: %s 磅" % fmt_number(para_fmt["space_before_pt"]))
    if "space_after_pt" in para_fmt:
        parts.append("段后: %s 磅" % fmt_number(para_fmt["space_after_pt"]))
    if "line_spacing" in para_fmt:
        parts.append("行距: %s 倍行距" % fmt_number(para_fmt["line_spacing"]))
    elif "line_spacing_exact_pt" in para_fmt:
        parts.append("行距: 固定值 %s 磅" % fmt_number(para_fmt["line_spacing_exact_pt"]))
    elif "line_spacing_min_pt" in para_fmt:
        parts.append("行距: 最小值 %s 磅" % fmt_number(para_fmt["line_spacing_min_pt"]))
    if "outline_level" in para_fmt:
        parts.append("大纲级别 %s" % fmt_number(para_fmt["outline_level"]))

    base = display_style_name(style_name)
    if not parts:
        return base
    return "%s + %s" % (base, ", ".join(parts))


def build_style_id_name_map(doc):
    """建立 {styleId: 样式名} 与默认段落样式名，供批量取段落样式名使用。

    为什么要自己建表：python-docx 的 `paragraph.style.name` 每次都线性扫描整张
    样式表（`Styles.get_by_id`），大文档下逐段调用会非常慢（实测 318 个样式 ×
    1865 段要 3.8 秒）。这里一次性建表，之后 O(1) 查。
    """
    id2name = {}
    default_name = "Normal"
    try:
        for style in doc.styles:
            try:
                if style.type != WD_STYLE_TYPE.PARAGRAPH:
                    continue
                sid = style.element.get(qn("w:styleId"))
                name = style.name
                if sid and name:
                    id2name[sid] = name
                if style.element.get(qn("w:default")) in ("1", "true", "on"):
                    default_name = name or default_name
            except Exception:
                continue
    except Exception:
        pass
    return id2name, default_name


def paragraph_style_name(para, id2name, default_name):
    """快速取段落样式名（先查预建映射，极少见的情况才回退到 python-docx 原路径）。"""
    sid = None
    try:
        pPr = para._p.pPr
        if pPr is not None:
            pStyle = pPr.find(qn("w:pStyle"))
            if pStyle is not None:
                sid = pStyle.get(qn("w:val"))
    except Exception:
        sid = None

    if sid:
        name = id2name.get(sid)
        if name:
            return name
    elif not sid:
        return default_name

    # 兜底：样式定义缺失时，走 python-docx 原路径，保证与旧行为一致
    try:
        return para.style.name
    except Exception:
        return None


def iter_document_paragraphs(doc):
    """遍历文档里所有段落（正文、表格单元格、文本框内都算）。

    直接扫 body 下全部 w:p 元素：表格里的段落天然包含在内，
    比逐个单元格递归更快，也不会漏掉文本框里的段落。
    """
    from docx.text.paragraph import Paragraph
    try:
        body = doc.element.body
    except Exception:
        return
    for p in body.iter(qn("w:p")):
        try:
            yield Paragraph(p, doc)
        except Exception:
            continue


# ==================== 修订（w:ins）感知的 run 遍历 ====================
# [2026-10-14] python-docx 的 `paragraph.runs` 只返回 `w:p` 的**直接子级** `w:r`，
# 被「修订-插入」(w:ins) 包裹的内容整段看不到 —— 这些段落里的图片会被静默丢弃。
# 实测：test/test.docx 第 3 章「丢失的图片」的 Word 画布与两张 WMF 图片全部丢失，
# 根因就是它们的 run 全在 w:ins 内，图片扫描循环执行了 0 次。
# 这里补一条遍历入口：直接子级 w:r + w:ins 内部的 w:r（按文档顺序）。
# 必须排除 w:del（修订-删除）——那是被删掉的内容，不应进入成稿。
# 对不含 w:ins 的文档，本函数产出的元素序列与 `paragraph.runs` 完全一致。
# 仅用于「扫描图片」；文本提取保持原样，避免影响编号/语气/标题判定。

def iter_paragraph_run_elements(para_or_elem):
    """按文档顺序产出段落内的 run 元素：直接子级 w:r，以及 w:ins 内部的 w:r。"""
    p = para_or_elem._p if hasattr(para_or_elem, '_p') else para_or_elem
    r_tag = qn('w:r')
    ins_tag = qn('w:ins')
    for child in p:
        if child.tag == r_tag:
            yield child
        elif child.tag == ins_tag:
            for r in child.iter(r_tag):
                yield r


def iter_paragraph_runs(para):
    """与 `paragraph.runs` 用法一致的展开版：额外包含 w:ins 内部的 run。"""
    from docx.text.run import Run
    for r in iter_paragraph_run_elements(para):
        yield Run(r, para)

def extract_template_format_snapshots(doc):
    """扫描模板文档，提取「样式 + 直接格式」快照表。

    返回 {显示名: 快照}。只收录确有直接格式的段落，同一组合只保留第一次出现的那份。
    """
    snapshots = {}
    id2name, default_name = build_style_id_name_map(doc)
    for para in iter_document_paragraphs(doc):
        style_name = paragraph_style_name(para, id2name, default_name)
        if not style_name:
            continue
        run_fmt, para_fmt = extract_paragraph_direct_format(para)
        if not run_fmt and not para_fmt:
            continue
        name = build_snapshot_name(style_name, run_fmt, para_fmt)
        if not name or name in snapshots:
            continue
        snapshots[name] = {
            "name": name,
            "style": style_name,
            "run": run_fmt,
            "para": para_fmt,
        }
    return snapshots


# w:szCs 之后允许出现的元素（WordprocessingML schema 的严格顺序）。
# 插错位置 Word 会报「文档已损坏」，所以新增元素必须走 insert_element_before。
_SZCS_SUCCESSORS = (
    "w:highlight", "w:u", "w:effect", "w:bdr", "w:shd", "w:fitText",
    "w:vertAlign", "w:rtl", "w:cs", "w:em", "w:lang", "w:eastAsianLayout",
    "w:specVanish", "w:oMath",
)


def set_rpr_size(rPr, size_pt):
    """把字号同时写进 w:sz 与 w:szCs。成功返回 True。

    【为什么必须一起写】（2026-10-30 修复「有些符号不能应用目标样式字号」）
    python-docx 的 `font.size` / `style.font.size` **只写 w:sz**，完全不碰
    w:szCs（复杂文种字号，Complex Script size）。而 Word 存中文文档时，
    从别处粘贴过来的 run 经常只带 w:szCs、不带 w:sz（test.docx 里
    「■先进性：…」整段就是 `<w:szCs w:val="24"/>` 而无 w:sz）。

    转换时只写 w:sz 就会出现「w:sz=21（10.5pt）但 w:szCs 仍是 24（12pt）」。
    Word 渲染 ■ ● 这类符号时走 szCs 档位，于是符号保持 12pt、正文 10.5pt，
    表现为「符号不能应用目标样式字号、比正文大一圈」。
    用户在 Word 里手动重新应用样式能修好，正是因为 Word 会重写整个 rPr
    把 sz 与 szCs 同步 —— 这条现象就是定位本 bug 的关键线索。
    """
    if rPr is None or size_pt is None:
        return False
    try:
        half = str(int(round(float(size_pt) * 2)))   # w:val 单位是半磅
    except (TypeError, ValueError):
        return False

    sz = rPr.find(qn("w:sz"))
    if sz is None:
        sz = OxmlElement("w:sz")
        rPr.insert_element_before(sz, "w:szCs", *_SZCS_SUCCESSORS)
    sz.set(qn("w:val"), half)

    szcs = rPr.find(qn("w:szCs"))
    if szcs is None:
        szcs = OxmlElement("w:szCs")
        rPr.insert_element_before(szcs, *_SZCS_SUCCESSORS)
    szcs.set(qn("w:val"), half)
    return True


def set_run_size(run, size_pt):
    """设置 run 字号并同步 w:szCs（原因见 set_rpr_size）。"""
    try:
        run.font.size = Pt(size_pt)
    except Exception:
        return False
    try:
        return set_rpr_size(run._r.get_or_add_rPr(), size_pt)
    except Exception:
        return False


def _ensure_ppr_child(pPr, tag, successors):
    """在 pPr 中取出（必要时新建）某个子元素，并保证符合 OOXML 的元素顺序。"""
    el = pPr.find(qn(tag))
    if el is not None:
        return el
    el = OxmlElement(tag)
    pPr.insert_element_before(el, *successors)
    return el


def apply_format_snapshot(paragraph, snapshot):
    """把快照的「样式 + 直接格式」落到段落上。

    调用前请先把 paragraph.style 设为快照里的真实样式名（见 set_paragraph_style）。
    这里只负责补直接格式，使结果与模板示范段落逐项一致。
    """
    if not snapshot:
        return
    run_fmt = snapshot.get("run") or {}
    para_fmt = snapshot.get("para") or {}

    # ---------- 段落级 ----------
    pf = paragraph.paragraph_format

    if para_fmt.get("align"):
        _align_map = {
            "left": WD_ALIGN_PARAGRAPH.LEFT,
            "center": WD_ALIGN_PARAGRAPH.CENTER,
            "right": WD_ALIGN_PARAGRAPH.RIGHT,
            "both": WD_ALIGN_PARAGRAPH.JUSTIFY,
            "distribute": WD_ALIGN_PARAGRAPH.DISTRIBUTE,
        }
        _align = _align_map.get(para_fmt["align"])
        if _align is not None:
            pf.alignment = _align

    if "space_before_pt" in para_fmt:
        pf.space_before = Pt(para_fmt["space_before_pt"])
    if "space_after_pt" in para_fmt:
        pf.space_after = Pt(para_fmt["space_after_pt"])

    if "line_spacing" in para_fmt:
        pf.line_spacing = para_fmt["line_spacing"]          # 浮点 = 倍数（lineRule=auto）
    elif "line_spacing_exact_pt" in para_fmt:
        pf.line_spacing = Pt(para_fmt["line_spacing_exact_pt"])   # 磅值 = 固定值（lineRule=exact）

    if "first_line_pt" in para_fmt:
        pf.first_line_indent = Pt(para_fmt["first_line_pt"])

    # 字符单位的缩进、最小行距、大纲级别：python-docx 无对应 API，直接写原生 XML
    pPr = paragraph._p.get_or_add_pPr()

    if "line_spacing_min_pt" in para_fmt:
        sp = _ensure_ppr_child(pPr, "w:spacing", (
            "w:ind", "w:contextualSpacing", "w:mirrorIndents", "w:suppressOverlap",
            "w:jc", "w:textDirection", "w:textAlignment", "w:textboxTightWrap",
            "w:outlineLvl", "w:divId", "w:cnfStyle", "w:rPr", "w:sectPr", "w:pPrChange",
        ))
        sp.set(qn("w:line"), str(int(round(para_fmt["line_spacing_min_pt"] * 20))))
        sp.set(qn("w:lineRule"), "atLeast")

    if "first_line_chars" in para_fmt or "left_chars" in para_fmt:
        ind = _ensure_ppr_child(pPr, "w:ind", (
            "w:contextualSpacing", "w:mirrorIndents", "w:suppressOverlap", "w:jc",
            "w:textDirection", "w:textAlignment", "w:textboxTightWrap", "w:outlineLvl",
            "w:divId", "w:cnfStyle", "w:rPr", "w:sectPr", "w:pPrChange",
        ))
        if "first_line_chars" in para_fmt:
            ind.set(qn("w:firstLineChars"), str(int(round(para_fmt["first_line_chars"] * 100))))
        if "left_chars" in para_fmt:
            ind.set(qn("w:leftChars"), str(int(round(para_fmt["left_chars"] * 100))))

    if "outline_level" in para_fmt:
        ol = _ensure_ppr_child(pPr, "w:outlineLvl", (
            "w:divId", "w:cnfStyle", "w:rPr", "w:sectPr", "w:pPrChange",
        ))
        ol.set(qn("w:val"), str(int(para_fmt["outline_level"]) - 1))

    # ---------- 字体级 ----------
    # 用 iter_paragraph_runs 而非 paragraph.runs：后者看不到 w:ins（修订插入）
    # 内部的 run，那些 run 的字号会漏改（与图片扫描踩过的是同一个坑）。
    for run in iter_paragraph_runs(paragraph):
        try:
            if "size_pt" in run_fmt:
                # 走 set_run_size 而不是直接 font.size：后者只写 w:sz，
                # 源文档残留的 w:szCs 会让 ■ ● 这类符号保持旧字号（见函数注释）。
                set_run_size(run, run_fmt["size_pt"])
            if "bold" in run_fmt:
                run.font.bold = bool(run_fmt["bold"])
            if "italic" in run_fmt:
                run.font.italic = bool(run_fmt["italic"])
            if "underline" in run_fmt:
                run.font.underline = True
            if run_fmt.get("font_ascii"):
                run.font.name = run_fmt["font_ascii"]
            if run_fmt.get("font_eastasia"):
                rPr = run._r.get_or_add_rPr()
                rfonts = rPr.find(qn("w:rFonts"))
                if rfonts is not None:
                    rfonts.set(qn("w:eastAsia"), run_fmt["font_eastasia"])
            if run_fmt.get("color"):
                run.font.color.rgb = RGBColor.from_string(run_fmt["color"])
        except Exception:
            continue


def build_word_pattern(word):
    """构建单词匹配正则（前后用非字母数字边界限定）"""
    return r'(?<![a-zA-Z0-9])' + re.escape(word) + r'(?![a-zA-Z0-9])'


def build_single_imperative_pattern(word):
    """构建单字祈使词匹配正则，允许紧跟英文字母。"""
    return re.escape(word) + r'(?![a-zA-Z0-9])'


def clean_list_numbering(text):
    """清理开头数字编号：1、 1） (1) 等"""
    pattern = r'^\s*(?:\d+[、\)）]|[（(]\d+[）\)])\s*'
    cleaned = re.sub(pattern, '', text, count=1)
    return cleaned


class DocumentConverter:
    """文档转换器主类"""
    
    def __init__(self, tone_rules: dict = None, tzinfo=None):
        """初始化文档转换器。

        Args:
            tone_rules: 从持久化用户配置注入的语气规则字典。
                未传入时使用空规则，不在转换器内置默认映射。
            tzinfo: [2026-11-26] 重名时备用文件名时间戳所用的时区。
                全系统已统一为固定北京时间（UTC+08:00，见 user_tz.py）；
                **未传入时默认也是北京时间**，任何调用方都不再依赖服务器时区
                （云端是 UTC，裸 datetime.now() 会让文件名后缀差 8 小时）。
                桌面版（desk/）是独立副本，不受此影响。
        """
        if tzinfo is None:
            try:
                from user_tz import BEIJING_TZ as tzinfo
            except Exception:  # 精简沙箱可能没有 user_tz，退回内置常量
                from datetime import timezone as _tz, timedelta as _td
                tzinfo = _tz(_td(hours=8))
        self.tzinfo = tzinfo
        self.logger = None
        self.stats = {"para": 0, "table": 0, "heading": 0}
        self.source_styles = set()  # 源文档中使用的样式
        self.template_styles = set()  # 模板文档中的样式
        # 模板「样式 + 直接格式」快照表（{显示名: 快照}）。
        # 由 convert_styles / _convert_styles_in_memory 在清空模板内容之前提取并缓存；
        # None 表示尚未提取，取用一律走 get_format_snapshots()。
        self.template_format_snapshots = None
        self.list_bullet = LIST_BULLET_SYMBOL  # 列表段落符号，默认为配置常量
        # [2026-09-19] 标题编号清理开关：{源样式名: 是否清理编号}。
        # 由样式映射对话框 Step 1 的「清理编号」复选框写入，经 convert_styles 传入；
        # 空表 = 全部按勾选处理（向后兼容）。
        self.current_clean_numbering_map = {}
        # 语气规则由调用方从持久化用户配置注入。
        self.tone_rules = tone_rules if isinstance(tone_rules, dict) else {}
        self._build_tone_regexes()

    def _build_tone_regexes(self):
        """从 self.tone_rules 动态构建实例级正则（替代模块级常量正则）。

        构建以下实例属性：
            self.multi_imperative_map / self.multi_imperative_regex
            self.single_replace_map / self.single_imperative_regex
            self.replace_map / self.replace_regex
            self.multi_exceptions / self.exception_words_ying / self.exception_words_xu
            self.ying_dui_verbs_regex
        """
        tr = self.tone_rules or {}

        # 多字祈使词
        multi_map = tr.get("multi_imperative", {}) or {}
        # 按词长降序构建交替正则：Python 正则交替按「先列先试」取词，
        # 若短词排在长词前面（如「投标人」在「投标人需」前），短词会先命中、
        # 长规则永远轮不到——且这是正则层面的事，后面的重叠消解救不回来。
        # 故必须保证长词在前，与用户配置顺序无关。
        multi_keys = sorted(multi_map.keys(), key=len, reverse=True)
        self.multi_imperative_map = multi_map
        self.multi_imperative_regex = (
            re.compile('|'.join(build_word_pattern(w) for w in multi_keys))
            if multi_keys else None
        )

        # 单字祈使词
        single_map = tr.get("single_imperative", {}) or {}
        single_keys = list(single_map.keys())
        self.single_replace_map = single_map
        self.single_imperative_regex = (
            re.compile('|'.join(build_single_imperative_pattern(w) for w in single_keys))
            if single_keys else None
        )

        # 投标人称谓
        bidder_map = tr.get("bidder_terms", {}) or {}
        self.replace_map = bidder_map
        _patterns = []
        # 同上：长词在前（「投标人需要」>「投标人需」>「投标人」），
        # 避免用户把短词配在前面时正则先吃掉短词、长规则失效。
        for word in sorted(bidder_map.keys(), key=len, reverse=True):
            if word.startswith("投标人"):
                _patterns.append(r'(?<![本])' + re.escape(word) + r'(?![a-zA-Z0-9])')
            else:
                _patterns.append(build_word_pattern(word))
        self.replace_regex = re.compile('|'.join(_patterns)) if _patterns else None

        # 例外词
        exc = tr.get("exceptions", {}) or {}
        self.multi_exceptions = exc.get("multi", []) or []
        self.exception_words_ying = exc.get("ying", []) or []
        self.exception_words_xu = exc.get("xu", []) or []

        # "应+对"分离结构标志动词（存储为列表，运行时动态编译正则）
        verbs = tr.get("ying_dui_verbs", []) or []
        self.ying_dui_verbs_regex = (
            re.compile('(' + '|'.join(re.escape(v) for v in verbs) + ')')
            if verbs else None
        )
        
    def setup_logger(self, source_file):
        log_filename = os.path.splitext(source_file)[0] + "_err.log"
        logger = logging.getLogger(f"converter_{os.path.basename(source_file)}")
        logger.setLevel(logging.WARNING)
        if not logger.handlers:
            handler = logging.FileHandler(log_filename, encoding='utf-8')
            formatter = logging.Formatter('%(asctime)s - %(levelname)s - %(message)s')
            handler.setFormatter(formatter)
            logger.addHandler(handler)
        self.logger = logger
        return logger

    def iter_all_paragraphs(self, doc):
        """遍历文档中的主体、表格和文本框段落。"""
        paragraphs = list(doc.paragraphs)
        for table in doc.tables:
            for row in table.rows:
                for cell in row.cells:
                    paragraphs.extend(cell.paragraphs)
        try:
            from docx.text.paragraph import Paragraph
            body_parent = doc.paragraphs[0]._parent if doc.paragraphs else None
            if body_parent is not None:
                for txbx in doc.element.body.iter(qn('w:txbxContent')):
                    for p in txbx.findall(qn('w:p')):
                        paragraphs.append(Paragraph(p, body_parent))
        except Exception:
            pass
        return paragraphs
    
    def get_all_styles_from_doc(self, doc):
        """获取文档中使用的所有样式（包括虚拟大纲级别样式和列表段落虚拟样式）
        
        Args:
            doc: Document对象
        Returns:
            set: 样式名集合
        """
        styles = set()
        for para in self.iter_all_paragraphs(doc):
            if para.style and para.style.name:
                styles.add(para.style.name)
        # 额外收集具有 outlineLvl 但样式为 Normal 的段落，生成虚拟大纲样式名
        outline_styles = self.get_outline_virtual_styles(doc)
        styles.update(outline_styles)
        # 额外收集具有自动编号的列表段落，生成虚拟列表样式名（如 '1 列表段落'、'● 列表段落'）
        list_styles = self.get_list_virtual_styles(doc)
        styles.update(list_styles)
        return styles
    
    def get_outline_virtual_styles(self, doc):
        """检测文档中通过大纲级别（outlineLvl）标记但无独立样式的段落，
        返回虚拟样式名称集合（如 '[大纲级别 1]'、'[大纲级别 2]'）。
        仅统计那些段落应用的样式名称为 'Normal' 或其他无大纲级别的普通样式，
        且段落自身有 outlineLvl 属性（直接设置）的段落。"""
        virtual_styles = set()
        # 常见标题样式名，这些不需要虚拟化
        actual_heading_style_names = {'Heading 1', 'Heading 2', 'Heading 3', 'Heading 4', 'Heading 5',
                                       'Heading 6', 'Heading 7', 'Heading 8', 'Heading 9',
                                       'heading 1', 'heading 2', 'heading 3', 'heading 4', 'heading 5',
                                       'heading 6', 'heading 7', 'heading 8', 'heading 9',
                                       'Heading1', 'Heading2', 'Heading3', 'Heading4', 'Heading5',
                                       'Heading6', 'Heading7', 'Heading8', 'Heading9',
                                       'head 1', 'head 2', 'head 3', 'head 4', 'head 5',
                                       'head 6', 'head 7', 'head 8', 'head 9',
                                       '标题 1', '标题 2', '标题 3', '标题 4', '标题 5',
                                       '标题 6', '标题 7', '标题 8', '标题 9'}
        
        for para in self.iter_all_paragraphs(doc):
            para_style_name = para.style.name if para.style and para.style.name else 'Normal'
            # 如果段落已经有已知的标题样式名，跳过
            if para_style_name in actual_heading_style_names:
                continue
            
            elem = para._element
            pPr = elem.find(qn('w:pPr'))
            if pPr is not None:
                outline = pPr.find(qn('w:outlineLvl'))
                if outline is not None:
                    val = outline.get(qn('w:val'))
                    if val is not None:
                        try:
                            level = int(val) + 1  # 转为 1-9 级别
                            if 1 <= level <= 9:
                                virtual_styles.add(f'[大纲级别 {level}]')
                        except ValueError:
                            pass
        return virtual_styles
    
    def get_template_styles(self, template_doc):
        """获取模板文档中的所有可用样式"""
        styles = set()
        for style in template_doc.styles:
            if style.type == WD_STYLE_TYPE.PARAGRAPH and style.name:
                styles.add(style.name)
        return styles
    
    def clear_document_content(self, doc):
        """清空文档内容但保留样式"""
        for table in doc.tables:
            table._element.getparent().remove(table._element)
        for para in doc.paragraphs:
            p = para._element
            p.getparent().remove(p)
        doc.add_paragraph()
    
    def get_outline_level(self, paragraph_or_elem, doc=None):
        """获取段落的大纲级别
        
        参数可以是：
        - python-docx 的 Paragraph 对象
        - lxml 的 XML 元素
        """
        # 判断输入类型
        if hasattr(paragraph_or_elem, '_element'):
            # 这是 Paragraph 对象
            elem = paragraph_or_elem._element
        else:
            # 这是 XML 元素
            elem = paragraph_or_elem
        
        # 安全检查：确保elem是XML元素
        if not hasattr(elem, 'tag'):
            return 0
        if elem.tag != qn('w:p'):
            return 0
        
        # 1. 从段落自身 w:pPr/w:outlineLvl 获取
        pPr = elem.find(qn('w:pPr'))
        if pPr is not None:
            outline = pPr.find(qn('w:outlineLvl'))
            if outline is not None:
                val = outline.get(qn('w:val'))
                if val is not None:
                    try:
                        level = int(val) + 1
                        return level
                    except ValueError:
                        pass
        
        # 2. 从段落应用的样式中获取（仅当提供doc时）
        if doc is not None and pPr is not None:
            pStyle = pPr.find(qn('w:pStyle'))
            if pStyle is not None:
                style_id = pStyle.get(qn('w:val'))
                if style_id:
                    try:
                        style = doc.styles[style_id]
                        style_elem = style._element
                        style_pPr = style_elem.find(qn('w:pPr'))
                        if style_pPr is not None:
                            outline = style_pPr.find(qn('w:outlineLvl'))
                            if outline is not None:
                                val = outline.get(qn('w:val'))
                                if val is not None:
                                    try:
                                        return int(val) + 1
                                    except ValueError:
                                        pass
                    except KeyError:
                        pass
        
        return 0
    
    def is_toc_paragraph(self, paragraph):
        """检查段落是否为目录（TOC）"""
        # 只通过域代码来判断，不依赖样式名称，避免误判
        elem = paragraph._element
        
        # 检查是否包含 TOC 域指令
        has_toc_instr = False
        for instr_text in elem.findall('.//' + qn('w:instrText')):
            if instr_text.text and instr_text.text.strip().upper().startswith('TOC'):
                has_toc_instr = True
                break
        
        if has_toc_instr:
            return True
        
        # 检查是否有 PAGEREF 域（TOC 中的页码引用）且有超链接
        has_pageref = False
        for instr_text in elem.findall('.//' + qn('w:instrText')):
            if instr_text.text and 'PAGEREF' in instr_text.text.upper():
                has_pageref = True
                break
        
        has_hyperlink = len(elem.findall('.//' + qn('w:hyperlink'))) > 0
        
        # 只有同时有 PAGEREF 和超链接时，才判定为目录
        if has_pageref and has_hyperlink:
            return True
        
        return False
    
    def has_numbering(self, paragraph):
        """检查段落是否有编号
        numId=0 表示无编号（Word 中的特殊值），应视为没有编号。
        """
        pPr = paragraph._element.find(qn('w:pPr'))
        if pPr is not None:
            numPr = pPr.find(qn('w:numPr'))
            if numPr is not None:
                # 检查 numId 是否为 0（0 表示无编号）
                numId = numPr.find(qn('w:numId'))
                if numId is not None:
                    val = numId.get(qn('w:val'))
                    if val == '0':
                        return False
                return True
        return False
    
    def remove_auto_numbering(self, paragraph):
        """移除自动编号"""
        pPr = paragraph._element.get_or_add_pPr()
        numPr = pPr.find(qn('w:numPr'))
        if numPr is not None:
            pPr.remove(numPr)
    
    def remove_manual_numbering(self, text):
        """移除手动编号（智能判断中文数字是否为编号）
        
        仅匹配独立的编号格式，不会误伤文本中的数字（如"17号线"中的"17"）。
        改进：支持"1 .总则"（数字与分隔符之间有空格）等变体格式。
        """
        fragment_patterns = [
            # 字母+数字多级编号：如"C5.1.1.1"、"A1.2"、"B3.4.5"等附录/章节编号
            # 允许点之间有空格：如"C5. 1.1.1"
            r'[A-Za-z]\d+(?:\s*\.\s*\d+)*(?:\s*[\.、，,）\)\s]|(?=\D|$))?',
            # 多级阿拉伯数字编号："1.1"、"1.1.1"、"14.2.1"等，点分隔，后面可选分隔符或直接跟文字
            # 允许数字与点之间有空格，如"1 .总则"
            r'\d+\s*\.\s*\d+(?:\s*\.\s*\d+)*(?:\s*[\.、，,）\)\s]|(?=\D|$))',
            # 单级阿拉伯数字编号："1."、"1、"、"1）"等，必须有显式分隔符，避免误伤"17号线"
            # 允许数字与分隔符之间有空格：如"1 .总则"、"1 、总则"
            r'\d+\s*[\.、，,）\)\s]',
            # 中文数字后带分隔符才视为编号
            r'[一二三四五六七八九十]+\s*[、.．)）]',
            # 括号内的中/阿拉伯数字编号（如"（二）"、"（1）"）
            r'（[一二三四五六七八九十0-9]+）',
            r'\([0-9]+\)',
            r'[①-⑩]',
            r'[A-Za-z]\.[\s、，]',
        ]
        pattern = r'^\s*(' + '|'.join(fragment_patterns) + r')[\s、，]*'
        compiled = re.compile(pattern)
        cleaned = text
        while True:
            m = compiled.match(cleaned)
            if m:
                cleaned = cleaned[m.end():]
            else:
                break
        return cleaned
    
    # ==================== 桌面版迁移新增方法 ====================
    
    def get_list_virtual_styles(self, doc):
        """检测文档中具有编号/符号的列表段落，返回分类后的虚拟样式名称集合。
        
        对于有自动编号（numPr）的段落：
          - 如果能获取编号格式信息，根据格式类型生成：
            '1 列表段落'（数字编号）、'● 列表段落'（符号编号）
          - 如果无法获取具体格式信息，统一归为 '● 列表段落'
        
        同一种格式只出现一个虚拟样式名（不按序号区分）。
        """
        virtual_styles = set()
        for para in self.iter_all_paragraphs(doc):
            if self.has_numbering(para):
                fmt = self._detect_numbering_format(para)
                virtual_styles.add(fmt)
        return virtual_styles

    def _detect_numbering_format(self, paragraph):
        """检测段落的编号格式类型，返回分类标识字符串。
        
        返回格式：
          - '1 列表段落'：数字编号（1. / 1) / (1) / ①）
          - '● 列表段落'：符号编号（bullet）
        """
        try:
            pPr = paragraph._element.find(qn('w:pPr'))
            if pPr is not None:
                numPr = pPr.find(qn('w:numPr'))
                if numPr is not None:
                    numId_elem = numPr.find(qn('w:numId'))
                    ilvl_elem = numPr.find(qn('w:ilvl'))
                    if numId_elem is not None:
                        numId = numId_elem.get(qn('w:val'))
                        ilvl = ilvl_elem.get(qn('w:val')) if ilvl_elem is not None else '0'
                        if numId:
                            # ★ 修复：通过 paragraph.part.numbering_part.element 访问 numbering XML，
                            # 而不是 getroottree().getroot()（后者返回的是 document body 根，不包含 numbering）
                            numbering_root = paragraph.part.numbering_part.element
                            if numbering_root is not None:
                                # 查找 num 元素
                                num_elem = None
                                for n in numbering_root.findall(qn('w:num')):
                                    if n.get(qn('w:numId')) == numId:
                                        num_elem = n
                                        break
                                if num_elem is not None:
                                    abstractNumId_elem = num_elem.find(qn('w:abstractNumId'))
                                    if abstractNumId_elem is not None:
                                        abstractNumId = abstractNumId_elem.get(qn('w:val'))
                                        if abstractNumId:
                                            # 查找 abstractNum 定义
                                            abs_num = None
                                            for an in numbering_root.findall(qn('w:abstractNum')):
                                                if an.get(qn('w:abstractNumId')) == abstractNumId:
                                                    abs_num = an
                                                    break
                                            if abs_num is not None:
                                                # 查找对应 ilvl 的级别定义
                                                target_lvl = None
                                                for l in abs_num.findall(qn('w:lvl')):
                                                    if l.get(qn('w:ilvl')) == ilvl:
                                                        target_lvl = l
                                                        break
                                                if target_lvl is None:
                                                    target_lvl = abs_num.find(qn('w:lvl'))
                                                if target_lvl is not None:
                                                    numFmt = target_lvl.find(qn('w:numFmt'))
                                                    if numFmt is not None:
                                                        fmt_val = numFmt.get(qn('w:val'))
                                                        if fmt_val == 'bullet':
                                                            return '● 列表段落'
                                                        elif fmt_val == 'decimal':
                                                            return '1 列表段落'
                                            # 查找替代格式：通过 numStyleLink
                                            styleLink = abs_num.find(qn('w:numStyleLink'))
                                            if styleLink is not None:
                                                val = styleLink.get(qn('w:val'))
                                                if val:
                                                    return '1 列表段落'
        except Exception:
            pass

        text = paragraph.text.strip() if paragraph.text else ''
        if text:
            if text[0].isdigit():
                return '1 列表段落'
            if text[0] in ('●', '◆', '▪', '▸', '➢', '○', '·', '', '-', '–', '*', '+', '·'):
                return '● 列表段落'
            if text.startswith('(') or text.startswith('（'):
                return '1 列表段落'
            if text.startswith('①') or text.startswith('②') or text.startswith('③'):
                return '1 列表段落'
            if text[0] in '一二三四五六七八九十':
                if len(text) > 1 and text[1] in ('、', '，', '　', '.'):
                    return '1 列表段落'
        return '● 列表段落'

    def remove_chapter_section_marking(self, text):
        """移除"第X章/第X节/第X篇/第X部分"等章节标记
        
        匹配如：第一章、第一节、第一篇、第二部分、第二章、第二节等。
        仅对文本中实际存在的章节标记进行清理，不影响自动编号。
        """
        if not text:
            return text
        chapter_pattern = r'^\s*第[一二三四五六七八九十]+(?:部分|[章节篇])[\s、，]*'
        cleaned = re.sub(chapter_pattern, '', text).strip()
        return cleaned

    def _clean_residual_numbering_artifacts(self, text):
        """清理自动编号段落中残留的手动编号痕迹
        
        当段落具有自动编号（numPr）时，原文中可能残留：
        - 前导点号：如".总则"（原始文档中自动编号提供"1"，文本残留"."）
        - 空格+点号：如" .总则"
        - 前导空格：如"  概述"
        - 其他分隔符残留
        
        此方法仅在段落有自动编号时调用，用于清理这些残留字符。
        """
        if not text:
            return text
        cleaned = re.sub(r'^[\s\.．、，,）\)]+', '', text)
        return cleaned

    # ==================== 样式链继承编号（2026-09-19 修复） ====================
    # 背景：不少投标文档把多级编号挂在 Heading 样式定义上（段落本身没有直接 numPr）。
    # 只查段落直接 numPr 会把这些标题误判成"无编号"，导致「清理编号」不勾选时
    # 编号照样丢失（用户感知就是"开关没起效"）。

    @staticmethod
    def _read_numPr_vals(numPr):
        """读 numPr 节点的 (numId, ilvl)；ilvl 缺省按 Word 语义取 '0'。无 numId 返回 (None, None)。"""
        if numPr is None:
            return None, None
        nid_e = numPr.find(qn('w:numId'))
        ilv_e = numPr.find(qn('w:ilvl'))
        nid = nid_e.get(qn('w:val')) if nid_e is not None else None
        ilv = ilv_e.get(qn('w:val')) if ilv_e is not None else '0'
        return nid, ilv

    @staticmethod
    def _is_hidden_empty_anchor(element):
        """判断段落是否是"隐藏 + 空文本"的目录锚点（Word 生成目录时插入的 _Toc 宿主）。

        这类段落有 w:vanish 隐藏、无正文文本、且往往带 _Toc 书签，只用于目录跳转。
        它们不应参与标题编号计数 —— 否则会污染同一 numId 序列的序号（真实标题
        编号被抬高，出现"信息中心子系统 → 3.9"这类错位）。
        """
        pPr = element.find(qn('w:pPr'))
        if pPr is None:
            return False
        rPr = pPr.find(qn('w:rPr'))
        if rPr is None or rPr.find(qn('w:vanish')) is None:
            return False
        # 空文本：无任何 w:t 文字内容
        for t in element.findall('.//' + qn('w:t')):
            if t.text and t.text.strip():
                return False
        return True

    def _effective_numPr(self, paragraph):
        """段落的生效编号 (numId, ilvl)：先段落直接 numPr，再沿样式链（含 basedOn）向上找。

        numId='0' 在 Word 语义里是"显式关闭编号"：直接 numPr 出现 numId=0 时不再看样式。
        无编号返回 None。样式查询按 style_id 缓存（一篇文档里样式高度重复）。
        """
        pPr = paragraph._element.find(qn('w:pPr'))
        if pPr is not None:
            nid, ilv = self._read_numPr_vals(pPr.find(qn('w:numPr')))
            if nid is not None:
                return (nid, ilv) if nid != '0' else None

        cache = getattr(self, '_style_numpr_cache', None)
        if cache is None:
            cache = self._style_numpr_cache = {}
        style = None
        try:
            style = paragraph.style
        except Exception:
            style = None
        seen = set()
        while style is not None:
            sid = getattr(style, 'style_id', None)
            if sid is None or sid in seen:
                break
            seen.add(sid)
            if sid in cache:
                hit = cache[sid]
            else:
                sPr = style.element.find(qn('w:pPr'))
                nid, ilv = self._read_numPr_vals(sPr.find(qn('w:numPr')) if sPr is not None else None)
                if nid is None:
                    hit = None            # 该样式未定义编号 -> 继续向 basedOn 找
                elif nid == '0':
                    hit = ('off',)        # 显式关闭 -> 停止向上
                else:
                    hit = (nid, ilv)
                cache[sid] = hit
            if hit is None:
                style = style.base_style
                continue
            return None if hit == ('off',) else hit
        return None

    def _effective_numpr_table(self, para):
        """整篇文档每段落的生效编号表 [(element, (numId, ilvl) | None), ...]，按文档实例缓存。

        供编号计数使用：把"样式继承编号"的段落也算进序号，结果才与 Word 实际显示一致。

        缓存键用 doc._element（底层 lxml 元素，稳定唯一）而不是 doc 包装对象 ——
        python-docx 的 ``part.document`` 每次访问都返回新包装对象，用 ``is`` 比较会恒 False，
        导致缓存失效、每次重建 2828 段落表，放大到 lxml 深层迭代时触发不稳定崩溃。
        """
        doc = para.part.document
        cached = getattr(self, '_eff_numpr_cache', None)
        if cached is not None and cached[0] is doc._element:
            return cached[1]
        table = []
        for p in doc.paragraphs:
            try:
                # 隐藏空锚点（目录 _Toc 宿主）不参与编号计数，直接记为 None
                if self._is_hidden_empty_anchor(p._element):
                    table.append((p._element, None))
                    continue
                table.append((p._element, self._effective_numPr(p)))
            except Exception:
                table.append((p._element, None))
        self._eff_numpr_cache = (doc._element, table)
        return table

    def _resolve_auto_numbering_text(self, para):
        """解析段落自动编号的文本表示（如numId=4, ilvl=0 → "第二节"）

        通过访问源文档的 numbering part（内存中的 XML），查找 numId 对应的
        abstractNumId，再找到对应级别的 lvlText 和 numFmt，结合编号实例的
        当前值，生成完整的编号文本。如果无法解析，返回空字符串。

        改进：支持多级编号占位符（%1、%2、%3...）的完整解析。
        例如 lvlText='%1.%2.%3' 时，会分别解析级别0、1、2的编号值，
        正确替换所有占位符，避免出现未替换的"%2"等残留字符。
        """
        pPr = para._element.find(qn('w:pPr'))
        if pPr is None:
            return ''
        numPr = pPr.find(qn('w:numPr'))
        if numPr is None:
            return ''
        numId_elem = numPr.find(qn('w:numId'))
        ilvl_elem = numPr.find(qn('w:ilvl'))
        if numId_elem is None or ilvl_elem is None:
            return ''
        numId = numId_elem.get(qn('w:val'))
        ilvl = ilvl_elem.get(qn('w:val'))
        if numId is None or ilvl is None:
            return ''
        return self._resolve_numbering_text(para, numId, ilvl, effective=False)

    def _resolve_auto_numbering_text_effective(self, para):
        """[2026-09-19] 编号解析的"生效"版：段落直接 numPr 优先，其次样式链继承的 numPr。

        供「清理编号」不勾选分支使用 —— 编号挂在样式上也要能解析出来原样保留。
        """
        eff = self._effective_numPr(para)
        if eff is None:
            return ''
        return self._resolve_numbering_text(para, eff[0], eff[1], effective=True)

    def _resolve_numbering_text(self, para, numId, ilvl, effective=False):
        """编号解析核心：按 (numId, ilvl) 查 numbering 定义并生成等效文字（含尾部空格）。

        effective=True 时，同序号计数把"样式继承编号"的段落也算进去（贴近 Word 实际序号）。
        """
        if numId is None or ilvl is None:
            return ''
        try:
            doc = para.part.document
            numbering_part = doc.part.numbering_part
            root = numbering_part._element
            
            nsmap = {'w': 'http://schemas.openxmlformats.org/wordprocessingml/2006/main'}

            # [2026-09-19 修复] 构建 numId -> abstractNumId 映射。
            # Word 对「关联段落样式(pStyle)」的多级编号，跨 numId 共享计数器
            # （同一 abstractNum 被多个 numId 引用时，序号连续而非各自从 start 重计）。
            num_to_abs = {}
            for _num in root.findall('.//w:num', nsmap):
                _nid = _num.get(qn('w:numId'))
                _abs = _num.find('w:abstractNumId', nsmap)
                if _nid is not None and _abs is not None:
                    num_to_abs[_nid] = _abs.get(qn('w:val'))

            abstractNumId = None
            for num in root.findall('.//w:num', nsmap):
                nid = num.get(qn('w:numId'))
                if nid == numId:
                    abs_ref = num.find('w:abstractNumId', nsmap)
                    if abs_ref is not None:
                        abstractNumId = abs_ref.get(qn('w:val'))
                    break
            
            if abstractNumId is None:
                return ''
            
            abstractNum = None
            for an in root.findall('.//w:abstractNum', nsmap):
                aid = an.get(qn('w:abstractNumId'))
                if aid == abstractNumId:
                    abstractNum = an
                    break
            
            if abstractNum is None:
                return ''
            
            current_lvl = None
            for l in abstractNum.findall('w:lvl', nsmap):
                li = l.get(qn('w:ilvl'))
                if li == ilvl:
                    current_lvl = l
                    break
            
            if current_lvl is None:
                return ''
            
            lvlText_elem = current_lvl.find('w:lvlText', nsmap)
            if lvlText_elem is None:
                return ''
            lvlText = lvlText_elem.get(qn('w:val'), '')
            
            if not lvlText:
                return ''
            
            placeholders = set(re.findall(r'%(\d+)', lvlText))
            
            result = lvlText
            for ph in placeholders:
                level = int(ph) - 1
                level_str = str(level)
                
                lvl_def = None
                for l in abstractNum.findall('w:lvl', nsmap):
                    li = l.get(qn('w:ilvl'))
                    if li == level_str:
                        lvl_def = l
                        break
                
                if lvl_def is None:
                    lvl_def = current_lvl

                # [2026-09-19 修复] 该层级是否关联段落样式(pStyle)：
                # 关联时 Word 按 abstractNum 跨 numId 共享计数器（见 num_to_abs 说明）。
                lvl_def_has_pstyle = lvl_def.find('w:pStyle', nsmap) is not None

                start_elem = lvl_def.find('w:start', nsmap)
                start_val = 1
                if start_elem is not None:
                    start_val = int(start_elem.get(qn('w:val'), '1'))
                
                for num in root.findall('.//w:num', nsmap):
                    nid = num.get(qn('w:numId'))
                    if nid == numId:
                        for lo in num.findall('w:lvlOverride', nsmap):
                            loi = lo.get(qn('w:ilvl'))
                            if loi == level_str:
                                so = lo.find('w:startOverride', nsmap)
                                if so is not None:
                                    start_val = int(so.get(qn('w:val'), str(start_val)))
                        break
                
                count = 0
                if effective:
                    # [2026-09-19] 编号来源含样式链时，计数也要把"样式继承编号"的段落
                    # 算进去，序号才与 Word 实际显示一致（用整篇生效编号表，避免重复解析）。
                    for _el, _pair in self._effective_numpr_table(para):
                        if _el is para._element:
                            break
                        if _pair is None:
                            continue
                        _pnid = _pair[0]
                        if lvl_def_has_pstyle:
                            if num_to_abs.get(_pnid) != abstractNumId:
                                continue
                        elif _pnid != numId:
                            continue
                        try:
                            _plvl = int(_pair[1])
                        except (TypeError, ValueError):
                            continue
                        # 更高层级出现 -> 当前层级计数归零（多级编号按父级重置）
                        if _plvl < level:
                            count = 0
                        elif _plvl == level:
                            count += 1
                else:
                    for p in doc.paragraphs:
                        if p._element is para._element:
                            break
                        # 隐藏空锚点不参与编号计数
                        if self._is_hidden_empty_anchor(p._element):
                            continue
                        ppPr = p._element.find(qn('w:pPr'))
                        if ppPr is None:
                            continue
                        pnumPr = ppPr.find(qn('w:numPr'))
                        if pnumPr is None:
                            continue
                        pnid = pnumPr.find(qn('w:numId'))
                        if pnid is None:
                            continue
                        _pnid = pnid.get(qn('w:val'))
                        if lvl_def_has_pstyle:
                            if num_to_abs.get(_pnid) != abstractNumId:
                                continue
                        elif _pnid != numId:
                            continue
                        pilvl = pnumPr.find(qn('w:ilvl'))
                        if pilvl is None:
                            continue
                        try:
                            _plvl = int(pilvl.get(qn('w:val')))
                        except (TypeError, ValueError):
                            continue
                        # 更高层级出现 -> 当前层级计数归零（多级编号按父级重置）
                        if _plvl < level:
                            count = 0
                        elif _plvl == level:
                            count += 1
                
                # [2026-09-19 修复] 区分「自己的层级」与「上级层级」的计数语义：
                # - 自己层级（level_str == ilvl）：当前段落是同级第 count+1 个，
                #   值 = start_val + count。
                # - 上级层级（level_str != ilvl）：取「前面最近一个该级段落的编号」，
                #   值 = start_val + count - 1（即前面同级的个数，start=1 时恰为 count）。
                #   原代码统一用 start_val + count，导致上级编号多算 1
                #   （如 Heading2 的 %1 会把最新 Heading1 的序号 +1 错位）。
                if level_str == str(ilvl):
                    current_num = start_val + count
                else:
                    # [FIX] 上级层级：count=0（前面无该级段落）时回退 start_val，避免 0.1 错位
                    current_num = start_val + max(0, count - 1)
                
                numFmt_elem = lvl_def.find('w:numFmt', nsmap)
                if numFmt_elem is None:
                    continue
                numFmt = numFmt_elem.get(qn('w:val'), '')
                
                num_text = self._format_numbering_value(current_num, numFmt)
                if num_text is None:
                    continue
                
                result = result.replace('%' + ph, num_text)
            
            if result:
                result = result + ' '
            
            return result
        except Exception:
            return ''

    def _is_chapter_style_numbering(self, para):
        """判断段落的自动编号是否是章节样式（如"第%1节"、"第%1章"等）
        
        返回 True 如果编号模板中包含"第"字，表示是章节标记类编号。
        用于在不勾选"清除章/节/篇"时，仅对章节类编号进行解析和保留。
        """
        result = self._get_numbering_lvl_text(para)
        if result and '第' in result:
            return True
        return False

    def get_style_id_by_name(self, doc, style_name):
        """通过样式名称获取样式ID（处理 name 与 style_id 不一致的情况）"""
        if not style_name:
            return None
        try:
            style = doc.styles[style_name]
            return style.style_id
        except KeyError:
            return None

    def _get_numbering_lvl_text(self, para):
        """获取段落自动编号的 lvlText 模板
        
        返回 lvlText 的 val 属性值（如"第%1节"、"%1"、"%1.%2"等），
        如果无法获取则返回空字符串。
        """
        pPr = para._element.find(qn('w:pPr'))
        if pPr is None:
            return ''
        numPr = pPr.find(qn('w:numPr'))
        if numPr is None:
            return ''
        numId_elem = numPr.find(qn('w:numId'))
        ilvl_elem = numPr.find(qn('w:ilvl'))
        if numId_elem is None or ilvl_elem is None:
            return ''
        numId = numId_elem.get(qn('w:val'))
        ilvl = ilvl_elem.get(qn('w:val'))
        if numId is None or ilvl is None:
            return ''
        
        try:
            doc = para.part.document
            numbering_part = doc.part.numbering_part
            root = numbering_part._element
            nsmap = {'w': 'http://schemas.openxmlformats.org/wordprocessingml/2006/main'}

            # [2026-09-19 修复] 构建 numId -> abstractNumId 映射。
            # Word 对「关联段落样式(pStyle)」的多级编号，跨 numId 共享计数器
            # （同一 abstractNum 被多个 numId 引用时，序号连续而非各自从 start 重计）。
            num_to_abs = {}
            for _num in root.findall('.//w:num', nsmap):
                _nid = _num.get(qn('w:numId'))
                _abs = _num.find('w:abstractNumId', nsmap)
                if _nid is not None and _abs is not None:
                    num_to_abs[_nid] = _abs.get(qn('w:val'))

            abstractNumId = None
            for num in root.findall('.//w:num', nsmap):
                nid = num.get(qn('w:numId'))
                if nid == numId:
                    abs_ref = num.find('w:abstractNumId', nsmap)
                    if abs_ref is not None:
                        abstractNumId = abs_ref.get(qn('w:val'))
                    break
            if abstractNumId is None:
                return ''
            
            abstractNum = None
            for an in root.findall('.//w:abstractNum', nsmap):
                aid = an.get(qn('w:abstractNumId'))
                if aid == abstractNumId:
                    abstractNum = an
                    break
            if abstractNum is None:
                return ''
            
            current_lvl = None
            for l in abstractNum.findall('w:lvl', nsmap):
                li = l.get(qn('w:ilvl'))
                if li == ilvl:
                    current_lvl = l
                    break
            if current_lvl is None:
                return ''
            
            lvlText_elem = current_lvl.find('w:lvlText', nsmap)
            if lvlText_elem is None:
                return ''
            return lvlText_elem.get(qn('w:val'), '')
        except Exception:
            return ''

    def _format_numbering_value(self, num, fmt):
        """将数字编号值转换为指定格式的文本"""
        if fmt == 'decimal':
            return str(num)
        elif fmt in ('upperRoman', 'upperLetter'):
            return str(num)
        elif fmt in ('lowerRoman', 'lowerLetter'):
            return str(num)
        elif fmt in ('chineseCounting', 'chineseCountingThousand', 'japaneseCounting'):
            chinese_nums = '一二三四五六七八九十'
            if num <= 10:
                return chinese_nums[num - 1]
            elif num < 100:
                tens = num // 10
                ones = num % 10
                if tens == 1:
                    result = '十'
                else:
                    result = chinese_nums[tens - 1] + '十'
                if ones > 0:
                    result += chinese_nums[ones - 1]
                return result
            return str(num)
        elif fmt == 'bullet':
            return ''
        elif fmt == 'none':
            return ''
        else:
            return str(num)

    def _copy_numPr_to_paragraph(self, target_para, src_numPr):
        """复制自动编号定义(numPr)到目标段落"""
        if src_numPr is None:
            return
        new_pPr = target_para._element.find(qn('w:pPr'))
        if new_pPr is None:
            new_pPr = etree.SubElement(target_para._element, qn('w:pPr'))
            target_para._element.insert(0, new_pPr)
        new_numPr = etree.SubElement(new_pPr, qn('w:numPr'))
        for child_tag in ['w:numId', 'w:ilvl']:
            src_child = src_numPr.find(qn(child_tag))
            if src_child is not None:
                val = src_child.get(qn('w:val'))
                if val is not None:
                    new_child = etree.SubElement(new_numPr, qn(child_tag))
                    new_child.set(qn('w:val'), val)

    # ==================== 编号原样保留（复制 numPr + 合并 numbering 定义） ====================

    def _create_numbering_part(self, target_doc):
        """为目标文档创建一个空的 numbering part（模板没有 numbering.xml 时）。

        python-docx 1.2.0 的 NumberingPart.new() 未实现，这里手动构造并挂载。
        """
        from docx.opc.packuri import PackURI
        from docx.opc.constants import CONTENT_TYPE as CT, RELATIONSHIP_TYPE as RT
        from docx.parts.numbering import NumberingPart
        from docx.oxml.ns import nsdecls

        element = parse_xml('<w:numbering %s/>' % nsdecls('w'))
        partname = PackURI('/word/numbering.xml')
        numbering_part = NumberingPart(partname, CT.WML_NUMBERING, element, target_doc.part.package)
        target_doc.part.relate_to(numbering_part, RT.NUMBERING)
        return numbering_part

    def _collect_used_numids(self, source_doc):
        """收集源文档用到的 numId（段落直接 numPr + 样式继承 numPr），排除 numId=0。"""
        used = set()
        for p in source_doc.paragraphs:
            pPr = p._element.find(qn('w:pPr'))
            if pPr is None:
                continue
            numPr = pPr.find(qn('w:numPr'))
            if numPr is None:
                continue
            numId = numPr.find(qn('w:numId'))
            if numId is not None:
                val = numId.get(qn('w:val'))
                if val and val != '0':
                    used.add(val)
        for style in source_doc.styles:
            for numPr in style._element.findall('.//' + qn('w:numPr')):
                numId = numPr.find(qn('w:numId'))
                if numId is not None:
                    val = numId.get(qn('w:val'))
                    if val and val != '0':
                        used.add(val)
        return used

    def _merge_numbering_to_target(self, source_doc, target_doc):
        """把源文档的编号定义（num + abstractNum）合并到目标文档 numbering.xml。

        不清理编号模式下，直接复制 numPr 到目标段落、让 Word 自己渲染编号，
        编号值天然与源文档一致，从而避免"重新推算编号"导致的累加/跨序列串号。
        返回 {源numId: 目标numId} 重映射表（冲突时才重映射，否则保持原 numId）。
        """
        try:
            src_np = source_doc.part.numbering_part
        except Exception:
            return {}

        try:
            tgt_np = target_doc.part.numbering_part
        except Exception:
            tgt_np = self._create_numbering_part(target_doc)

        src_root = src_np.element
        tgt_root = tgt_np.element

        used_numids = self._collect_used_numids(source_doc)
        if not used_numids:
            return {}

        # 源 numId -> abstractNumId
        src_num_abs = {}
        for num in src_root.findall(qn('w:num')):
            nid = num.get(qn('w:numId'))
            absref = num.find(qn('w:abstractNumId'))
            if nid is not None and absref is not None:
                src_num_abs[nid] = absref.get(qn('w:val'))

        # 目标 numId -> abstractNumId
        tgt_num_abs = {}
        for num in tgt_root.findall(qn('w:num')):
            nid = num.get(qn('w:numId'))
            absref = num.find(qn('w:abstractNumId'))
            if nid is not None and absref is not None:
                tgt_num_abs[nid] = absref.get(qn('w:val'))

        # 目标已有 abstractNumId
        tgt_abs_ids = set()
        for an in tgt_root.findall(qn('w:abstractNum')):
            aid = an.get(qn('w:abstractNumId'))
            if aid is not None:
                tgt_abs_ids.add(aid)

        def _int_id(x):
            try:
                return int(x)
            except (TypeError, ValueError):
                return -1
        next_numid = max([_int_id(x) for x in tgt_num_abs.keys()] + [0]) + 1

        numid_map = {}
        for src_numid in sorted(used_numids):
            src_abs_id = src_num_abs.get(src_numid)
            if src_abs_id is None:
                continue

            # 1) 目标缺少该 abstractNum 时，先复制 abstractNum 定义
            if src_abs_id not in tgt_abs_ids:
                for an in src_root.findall(qn('w:abstractNum')):
                    if an.get(qn('w:abstractNumId')) == src_abs_id:
                        tgt_root.append(deepcopy(an))
                        tgt_abs_ids.add(src_abs_id)
                        break

            # 2) 确定目标 numId：定义一致复用，冲突则分配新 numId
            if src_numid in tgt_num_abs:
                if tgt_num_abs[src_numid] == src_abs_id:
                    new_numid = src_numid
                else:
                    new_numid = str(next_numid)
                    next_numid += 1
            else:
                new_numid = src_numid

            # 3) 新建或重映射时，复制 num 定义
            if new_numid not in tgt_num_abs:
                for num in src_root.findall(qn('w:num')):
                    if num.get(qn('w:numId')) == src_numid:
                        new_num = deepcopy(num)
                        new_num.set(qn('w:numId'), new_numid)
                        tgt_root.append(new_num)
                        tgt_num_abs[new_numid] = src_abs_id
                        break

            numid_map[src_numid] = new_numid

        return numid_map

    def _set_numpr_values(self, target_para, numId, ilvl):
        """显式写入 numPr（numId + ilvl）到目标段落，numPr 紧跟 pStyle 之后。"""
        new_pPr = target_para._element.get_or_add_pPr()
        old_numPr = new_pPr.find(qn('w:numPr'))
        if old_numPr is not None:
            new_pPr.remove(old_numPr)
        new_numPr = etree.SubElement(new_pPr, qn('w:numPr'))
        numId_elem = etree.SubElement(new_numPr, qn('w:numId'))
        numId_elem.set(qn('w:val'), str(numId))
        ilvl_elem = etree.SubElement(new_numPr, qn('w:ilvl'))
        ilvl_elem.set(qn('w:val'), str(ilvl))
        # 调整顺序：Word 要求 numPr 紧跟 pStyle
        pStyle = new_pPr.find(qn('w:pStyle'))
        if pStyle is not None:
            pStyle.addnext(new_numPr)
        else:
            new_pPr.insert(0, new_numPr)

    @staticmethod
    def _elem_has_numbering(elem, doc=None):
        """检查XML元素（w:p）是否有编号
        检查两种方式：
        1. 段落元素自身是否有 w:numPr（直接定义的编号）
        2. 段落样式（pStyle）是否在样式定义中包含 w:numPr（样式自带的编号）
        注意：numId=0 表示无编号，应视为没有编号。
        """
        from docx.oxml.ns import qn as _qn
        pPr = elem.find(_qn('w:pPr'))
        if pPr is not None:
            numPr = pPr.find(_qn('w:numPr'))
            if numPr is not None:
                numId = numPr.find(_qn('w:numId'))
                if numId is not None:
                    val = numId.get(_qn('w:val'))
                    if val == '0':
                        return False
                return True
            pStyle = pPr.find(_qn('w:pStyle'))
            if pStyle is not None:
                pStyle_val = pStyle.get(_qn('w:val'))
                if pStyle_val and doc is not None:
                    try:
                        style_xml = doc.styles[pStyle_val]._element.xml
                        if '<w:numPr>' in style_xml:
                            return True
                    except Exception:
                        pass
        return False

    def resolve_template_style(self, style_name, template_doc):
        """在模板中查找样式：先精确匹配，再宽松匹配。

        宽松规则见 normalize_style_name（忽略空格/大小写、「标题」与「Heading」写法差异）。
        返回模板中真实存在的样式名，找不到返回 None。
        仅用于查找，绝不会返回模板里不存在的名字。
        """
        if not style_name or not isinstance(style_name, str):
            return None
        try:
            template_doc.styles[style_name]
            return style_name
        except KeyError:
            pass
        except Exception:
            pass
        key = normalize_style_name(style_name)
        if not key:
            return None
        return self._get_template_style_lookup(template_doc).get(key)

    def _get_template_style_lookup(self, template_doc):
        """模板样式的 {归一化名: 真实名} 查找表（同名时取文档中先定义的那个）。

        按模板文档对象缓存，避免逐段落重复遍历样式表。
        """
        if getattr(self, '_tpl_lookup_doc', None) is template_doc:
            cached = getattr(self, '_tpl_lookup_map', None)
            if cached is not None:
                return cached
        lookup = {}
        try:
            for style in template_doc.styles:
                try:
                    name = style.name
                except Exception:
                    continue
                if not name:
                    continue
                key = normalize_style_name(name)
                if key and key not in lookup:
                    lookup[key] = name
        except Exception:
            pass
        self._tpl_lookup_doc = template_doc
        self._tpl_lookup_map = lookup
        return lookup

    def get_format_snapshots(self):
        """模板「样式 + 直接格式」快照表（{显示名: 快照}）。

        由 convert_styles / _convert_styles_in_memory 在**清空模板内容之前**用原始
        模板文档提取并缓存。取不到时返回空表，行为退化为改造前的「纯样式」逻辑。
        """
        cached = getattr(self, 'template_format_snapshots', None)
        return cached if cached else {}

    def is_format_snapshot(self, name):
        """该名字是否是模板里的一个格式快照（而不是真实样式名）。"""
        return bool(name) and name in self.get_format_snapshots()

    def set_paragraph_style(self, paragraph, style_name, doc=None):
        """给段落设目标样式；命中格式快照时，改套快照里的真实样式名。

        返回命中的快照（未命中返回 None），调用方据此决定要不要补直接格式。
        """
        snap = self.get_format_snapshots().get(style_name)
        real_style = snap["style"] if snap else style_name
        try:
            paragraph.style = real_style
        except Exception:
            try:
                paragraph.style = (doc or paragraph.part.document).styles[DEFAULT_TARGET]
            except Exception:
                pass
        return snap

    def is_heading_by_mapping(self, original_style_name):
        """映射是否把该源样式指向了标题样式（Heading 1..9）。

        注意：映射值可能是有序候选列表，**任一候选**指向标题样式即视为标题映射。
        这里不能直接用 `value in HEADING_STYLES` 判断，否则列表形态永远为 False，
        本应作为标题处理的段落会被误判成正文（列表段落分支）。

        候选还可能是格式快照名（如「标题 1 + 四号, 段前: 0 磅」），
        此时要看快照里的**真实样式**是不是标题样式。
        """
        style_map = getattr(self, 'current_style_map', STYLE_MAP)
        snapshots = self.get_format_snapshots()
        for c in as_style_candidates(style_map.get(original_style_name)):
            if c in HEADING_STYLES:
                return True
            snap = snapshots.get(c)
            if snap and snap.get("style") in HEADING_STYLES:
                return True
        return False

    # ==================== 标题编号清理开关（2026-09-19） ====================
    # 样式映射对话框 Step 1「标题样式映射」为每个源标题样式配了一个「清理编号」复选框。
    # 勾选（默认）= 照历史逻辑清理编号；不勾选 = 该源样式对应的标题段落完全不动编号。
    # 未配置（老数据 / 未在 Step 1 列出的样式）= 视为勾选，行为与改造前逐字一致。
    def should_clean_heading_numbering(self, virtual_style_name, src_style_name):
        """该标题段落是否执行编号清理。

        查找顺序与标题样式映射一致：先虚拟大纲样式名（`[大纲级别 N]`），
        再真实样式名；两者都没有配置时按勾选处理（向后兼容）。
        取值容忍 bool / 'true' / 1 等形态（JSON 与旧数据兜底）。
        """
        flags = getattr(self, 'current_clean_numbering_map', None)
        if not isinstance(flags, dict) or not flags:
            return True
        for key in (virtual_style_name, src_style_name):
            if key and key in flags:
                return _as_bool(flags.get(key), default=True)
        return True

    def get_target_style(self, original_style_name, template_doc, source_file=""):
        """获取目标样式名称。

        命中顺序：
          1) 映射候选按优先级依次解析（精确 → 宽松），谁在模板里就用谁；
             候选也可能是「格式快照」名，此时原样返回（落地时换成真实样式 + 补格式）
          2) 模板中与源样式同名的样式（精确 → 宽松）
          3) 兜底样式 DEFAULT_TARGET

        映射值兼容旧数据：字符串视作"只有一个候选"，取值结果与改造前一致。
        """
        style_map = getattr(self, 'current_style_map', STYLE_MAP)
        snapshots = self.get_format_snapshots()
        for candidate in as_style_candidates(style_map.get(original_style_name)):
            if candidate in snapshots:
                return candidate
            resolved = self.resolve_template_style(candidate, template_doc)
            if resolved:
                return resolved
        resolved = self.resolve_template_style(original_style_name, template_doc)
        if resolved:
            return resolved
        return DEFAULT_TARGET

    # ==================== 第3区映射工具（2026-10-11） ====================
    # copy_chapter 模式下副本样式完全由样式映射对话框第 3 区决定：
    # 「已映射」= 该段落在第 3 区有对应键（真实样式名 / 列表虚拟名），
    # 已映射则兜底（列表/表格/图片）不介入；未映射才走第 4 区兜底。
    def _region3_lookup(self, key, template_doc):
        """按第3区映射解析 key 的目标样式名；未配置返回 None。

        值兼容旧字符串与候选列表；候选含格式快照名时原样返回
        （与 get_target_style 第一阶段同口径）。
        """
        region3 = getattr(self, '_region3_map', None)
        if not isinstance(region3, dict) or key not in region3:
            return None
        cands = as_style_candidates(region3.get(key))
        if not cands:
            return None
        for cand in cands:
            if self.is_format_snapshot(cand):
                return cand
            resolved = self.resolve_template_style(cand, template_doc)
            if resolved:
                return resolved
        return cands[0]

    def _region3_mapped(self, keys):
        """keys 中任一键在第3区映射里即视为已映射。"""
        region3 = getattr(self, '_region3_map', None)
        if not isinstance(region3, dict) or not region3:
            return False
        return any(k in region3 for k in keys if k)

    def _region3_answer_target(self, keys, template_doc):
        """按顺序查 `answer_<键>`，返回第一个命中的目标样式名；都没有返回 None。"""
        for k in keys:
            if not k:
                continue
            target = self._region3_lookup(f"answer_{k}", template_doc)
            if target:
                return target
        return None

    def get_image_size(self, image_bytes):
        """获取图片尺寸"""
        if not PIL_AVAILABLE:
            return None, None
        try:
            img = Image.open(io.BytesIO(image_bytes))
            return img.width, img.height
        except:
            return None, None
    
    def get_image_extent(self, blip_element):
        """从 blip 元素向上查找 wp:inline，并返回图片的原始显示尺寸 (cx, cy) 单位 EMU，若失败则返回 (None, None)"""
        parent = blip_element.getparent()
        while parent is not None:
            if parent.tag == qn('wp:inline'):
                extent = parent.find(qn('wp:extent'))
                if extent is not None:
                    cx = int(extent.get('cx', '0'))
                    cy = int(extent.get('cy', '0'))
                    return (cx, cy)
                break
            parent = parent.getparent()
        return (None, None)
    
    def resize_image_to_fixed_width(self, image_bytes, target_width_emu, dpi=96):
        """调整图片大小"""
        w_px, h_px = self.get_image_size(image_bytes)
        if w_px is None or h_px is None:
            return None, None
        w_emu = int(w_px / dpi * 914400)
        if w_emu <= target_width_emu:
            return w_emu, int(h_px / dpi * 914400)
        scale = target_width_emu / w_emu
        return int(w_emu * scale), int(h_px / dpi * 914400 * scale)
    
    def add_picture(self, run, img_bytes, page_width_emu, available_width_emu, emu_width=None, emu_height=None):
        """
        添加图片。
        若提供了源文档的显示尺寸 (emu_width, emu_height)，则优先使用；
        当图片宽度超出可用宽度时，缩放到页面宽度的 IMAGE_SCALE_RATIO，高度等比缩放。
        如果未提供尺寸，则使用图片的像素尺寸（96 DPI 计算）并做相同处理。
        """
        # [2026-10-14] WMF/EMF 走原生矢量插入：python-docx 不认这两种格式
        # （docx.image.Image.from_blob → UnrecognizedImageError），Pillow 在 Linux
        # （Streamlit Cloud）上也栅格化不了它们 —— 直接把原始字节作为图片部件插入，
        # Word 原生可渲染，无需引入 LibreOffice 等系统依赖。
        # 这一步必须早于下面的 PIL / run.add_picture 分支：否则 WMF 会在 run.add_picture
        # 处抛异常，并在各调用点的 `except Exception: pass` 下**静默丢失** ——
        # 这正是第 3 章两张 CAD 图片丢失的直接原因。
        _fmt = self._detect_image_format(img_bytes)
        if _fmt in ('wmf', 'emf'):
            w_emu, h_emu = emu_width, emu_height
            if not w_emu or not h_emu:
                w_emu, h_emu = self._metafile_extent(img_bytes, _fmt, available_width_emu)
            if w_emu > available_width_emu:
                _scale = int(page_width_emu * IMAGE_SCALE_RATIO) / w_emu
                w_emu, h_emu = int(w_emu * _scale), int(h_emu * _scale)
            self._insert_metafile_as_picture(run, img_bytes, _fmt, w_emu, h_emu)
            return
        if not PIL_AVAILABLE:
            run.add_picture(io.BytesIO(img_bytes))
            return

        # 如果有源尺寸，直接使用；否则从像素计算
        if emu_width is not None and emu_height is not None:
            w_emu = emu_width
            h_emu = emu_height
        else:
            try:
                img = Image.open(io.BytesIO(img_bytes))
                w_px, h_px = img.size
                w_emu = int(w_px / 96 * 914400)
                h_emu = int(h_px / 96 * 914400)
            except:
                run.add_picture(io.BytesIO(img_bytes))
                return

        # 如果宽度超出可用宽度，则按页面宽度的 IMAGE_SCALE_RATIO 缩放
        if w_emu > available_width_emu:
            target_w = int(page_width_emu * IMAGE_SCALE_RATIO)
            scale = target_w / w_emu
            new_w = int(w_emu * scale)
            new_h = int(h_emu * scale)
            run.add_picture(io.BytesIO(img_bytes), width=Emu(new_w), height=Emu(new_h))
        else:
            run.add_picture(io.BytesIO(img_bytes), width=Emu(w_emu), height=Emu(h_emu))
    
    @staticmethod
    def _parse_vml_length(style, key):
        """从 VML shape 的 style 字符串中解析长度值并转为 EMU。
        支持 pt/in/cm/mm/px 单位（默认 pt），返回 int 或 None。"""
        if not style:
            return None
        m = re.search(key + r':\s*([\d.]+)\s*(pt|in|cm|mm|px)?', style)
        if not m:
            return None
        val = float(m.group(1))
        unit = (m.group(2) or 'pt').lower()
        emu_per_unit = {
            'pt': 12700,
            'in': 914400,
            'cm': 360000,
            'mm': 36000,
            'px': 9525,  # 96dpi 下 1px ≈ 9525 EMU
        }
        return int(round(val * emu_per_unit.get(unit, 12700)))

    @staticmethod
    def _detect_image_format(blob):
        """根据魔数判断图片格式，返回 'wmf'/'emf'/'png'/'jpeg'/'gif'/'bmp'/'tiff' 或 None。"""
        if blob[:4] == b'\xd7\xcd\xc6\x9a' or blob[:4] == b'\x01\x00\x09\x00':
            return 'wmf'
        if blob[:4] == b'\x01\x00\x00\x00':
            return 'emf'
        if blob[:8] == b'\x89PNG\r\n\x1a\n':
            return 'png'
        if blob[:3] == b'\xff\xd8\xff':
            return 'jpeg'
        if blob[:4] == b'GIF8':
            return 'gif'
        if blob[:2] == b'BM':
            return 'bmp'
        if blob[:4] in (b'II*\x00', b'MM\x00*'):
            return 'tiff'
        return None

    @staticmethod
    def _metafile_extent(blob, fmt, available_width_emu):
        """从 WMF/EMF 头部推算显示尺寸（EMU）；解析不出来就给保底尺寸。

        WMF：Placeable 头（22 字节）偏移 6 起的 BoundingBox，单位 twips（1/1440 英寸）。
        EMF：EMR_HEADER 偏移 24 起的 rclFrame，单位 0.01 毫米。
        仅在没有 wp:extent（如浮动锚定对象）时才走到这里。
        """
        import struct
        w_emu = h_emu = None
        try:
            if fmt == 'wmf' and blob[:4] == b'\xd7\xcd\xc6\x9a' and len(blob) >= 22:
                left, top, right, bottom = struct.unpack('<hhhh', blob[6:14])
                w_emu = int(abs(right - left) * 635)      # 1 twip = 635 EMU
                h_emu = int(abs(bottom - top) * 635)
            elif fmt == 'emf' and len(blob) >= 40:
                left, top, right, bottom = struct.unpack('<iiii', blob[24:40])
                w_emu = int(abs(right - left) * 360)      # 0.01mm = 360 EMU
                h_emu = int(abs(bottom - top) * 360)
        except Exception:
            w_emu = h_emu = None
        if not w_emu or not h_emu or w_emu <= 0 or h_emu <= 0:
            w_emu = int(available_width_emu)              # 保底：占满可用宽度，按 4:3 给高度
            h_emu = int(w_emu * 0.75)
        return w_emu, h_emu
    def _insert_metafile_as_picture(self, run, blob, fmt, emu_w, emu_h):
        """把 WMF/EMF 原始字节作为图片直接插入（绕过 add_picture 的格式限制）。

        Word 原生支持 WMF/EMF 矢量图，直接插入可无损保留、无需栅格化。
        这既避免 Linux 上 Pillow 无法渲染 WMF/EMF 的问题，也避免引入 LibreOffice
        等重量级系统依赖（拖慢 Streamlit Cloud 部署）。
        """
        from docx.opc.part import Part
        from docx.opc.packuri import PackURI
        from docx.opc.constants import RELATIONSHIP_TYPE as RT, CONTENT_TYPE as CT
        from docx.oxml.ns import nsdecls

        counter = getattr(self, '_ole_image_counter', 0) + 1
        self._ole_image_counter = counter

        content_type = CT.X_WMF if fmt == 'wmf' else CT.X_EMF
        partname = PackURI('/word/media/ole_preview_%d.%s' % (counter, fmt))
        image_part = Part(partname, content_type, blob, run.part.package)
        rId = run.part.relate_to(image_part, RT.IMAGE)

        # [2026-10-14] docPr id 取「python-docx 自己的下一个可用 id」与「counter+1000」的较大值：
        # 既保证不与 python-docx 分配的 id 撞车（实测：硬编码 1003 会与 python-docx 生成的
        # "Picture 1003" 重复 —— 因为 python-docx 按 max(@id)+1 分配），又不改变既有文档里
        # 原本就会拿到的那些 id（counter+1000 更大时仍用它），保持与改造前一致。
        try:
            docPr_id = max(run.part.next_id, counter + 1000)
        except Exception:
            docPr_id = counter + 1000
        drawing_xml = (
            '<w:drawing %s>'
            '<wp:inline distT="0" distB="0" distL="0" distR="0">'
            '<wp:extent cx="%d" cy="%d"/>'
            '<wp:effectExtent l="0" t="0" r="0" b="0"/>'
            '<wp:docPr id="%d" name="OLE %d"/>'
            '<wp:cNvGraphicFramePr><a:graphicFrameLocks noChangeAspect="1"/></wp:cNvGraphicFramePr>'
            '<a:graphic>'
            '<a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/picture">'
            '<pic:pic>'
            '<pic:nvPicPr><pic:cNvPr id="0" name="ole_preview_%d"/><pic:cNvPicPr/></pic:nvPicPr>'
            '<pic:blipFill><a:blip r:embed="%s"/><a:stretch><a:fillRect/></a:stretch></pic:blipFill>'
            '<pic:spPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="%d" cy="%d"/></a:xfrm>'
            '<a:prstGeom prst="rect"><a:avLst/></a:prstGeom></pic:spPr>'
            '</pic:pic>'
            '</a:graphicData>'
            '</a:graphic>'
            '</wp:inline>'
            '</w:drawing>'
        ) % (
            nsdecls('w', 'wp', 'a', 'pic', 'r'),
            emu_w, emu_h,
            docPr_id, docPr_id,
            counter,
            rId,
            emu_w, emu_h,
        )
        run._element.append(parse_xml(drawing_xml))

    # ---- Word 画布 / VML 图形组：无关系引用时可原样搬移 ----
    # [2026-10-14] 段落里的「Word 画布（wpc:wpc）/ VML 图形组（v:group）/ 文本框」不含
    # a:blip，普通图片通道处理不到；原实现又把「独立 VML 形状」直接 pass 丢掉。
    # 实测：test/test.docx 第 3 章「轨旁天线安装」示意图（6 形状 + 12 文本框）就是这样丢的。
    # 这里补一条**有守卫**的搬移通道：只在图形内部**不含任何关系引用**
    # （r:embed / r:id / r:link）时才原样复制 —— 否则会把源文档的 rId 带进新文档导致
    # Word 打开报错（这正是原注释不敢复制 XML 的原因）。含引用的一律维持原行为（丢弃）。
    _GRAPHIC_REL_ATTRS = (
        '{http://schemas.openxmlformats.org/officeDocument/2006/relationships}embed',
        '{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id',
        '{http://schemas.openxmlformats.org/officeDocument/2006/relationships}link',
    )
    _MC_NS = 'http://schemas.openxmlformats.org/markup-compatibility/2006'

    def _is_copyable_graphic(self, el):
        """图形内部不含关系引用、且不是普通图片（pic:pic）→ 可原样复制。"""
        if el.findall('.//' + qn('a:blip')):
            return False          # 含图片 → 交给 a:blip 通道处理，避免重复插入
        xml = etree.tostring(el, encoding='unicode')
        if '<pic:pic' in xml:
            return False          # 普通图片交给 a:blip 通道处理，避免重复插入
        for node in el.iter():
            for attr in self._GRAPHIC_REL_ATTRS:
                if node.get(attr):
                    return False  # 含 rId 引用 → 不能原样搬
        return True

    def _pick_copyable_graphic(self, para_elem):
        """从段落里挑一个「可原样搬移」的图形元素；没有则返回 None。

        优先级：mc:Choice 内的 w:drawing（DrawingML 画布）> 独立 w:drawing > w:pict（VML 组）。
        Fallback 分支只在没有 Choice 时才考虑，避免画布被复制两遍。
        """
        w_drawing = qn('w:drawing')
        w_pict = qn('w:pict')
        ac_tag = '{%s}AlternateContent' % self._MC_NS
        choice_tag = '{%s}Choice' % self._MC_NS
        fallback_tag = '{%s}Fallback' % self._MC_NS

        choice_candidates = []
        fallback_candidates = []
        for alt in para_elem.findall('.//' + ac_tag):
            for br in alt:
                if br.tag == choice_tag:
                    choice_candidates.extend(br.findall('.//' + w_drawing))
                elif br.tag == fallback_tag:
                    fallback_candidates.extend(br.findall('.//' + w_pict))
        # 有 Choice 就只看 Choice：同一图形在 Choice / Fallback 里各存一份，
        # 都看会导致它被搬两次（重复渲染）。
        candidates = choice_candidates or fallback_candidates
        if not candidates:
            candidates = (para_elem.findall('.//' + w_drawing)
                          + para_elem.findall('.//' + w_pict))
        for el in candidates:
            if self._is_copyable_graphic(el):
                return el
        return None

    def _copy_paragraph_graphics(self, source_para, new_para):
        """把段落里「无关系引用」的图形（画布 / VML 图形组 / 文本框）原样搬进新段落。

        找不到可搬移的图形时什么都不做（保持原行为）。成功返回 True。
        搬移失败只记警告，不影响其余内容 —— 宁可少搬，也不产出无法打开的文档。
        """
        try:
            el = self._pick_copyable_graphic(source_para._element)
            if el is None:
                return False
            frag = etree.tostring(el, encoding='unicode')
            new_run = new_para.add_run()
            new_run._element.append(parse_xml(frag))
            return True
        except Exception as e:
            print(f"[IMAGE-WARN] 图形（画布/VML组）搬移失败，已跳过: {e!r}")
            return False
    def _add_ole_preview_image(self, run, blob, fmt, page_width_emu, available_width_emu, emu_w, emu_h):
        """插入 OLE 预览图：WMF/EMF 直接插入原始矢量字节，其他格式走 add_picture。"""
        # 超宽缩放（与 add_picture 保持一致）
        if emu_w > available_width_emu:
            target_w = int(page_width_emu * IMAGE_SCALE_RATIO)
            scale = target_w / emu_w
            emu_w = int(emu_w * scale)
            emu_h = int(emu_h * scale)
        if fmt in ('wmf', 'emf'):
            self._insert_metafile_as_picture(run, blob, fmt, emu_w, emu_h)
        else:
            self.add_picture(run, blob, page_width_emu, available_width_emu, emu_w, emu_h)
    
    def _extract_ole_preview(self, part, obj_elem):
        """从 OLE 对象中提取预览图，返回 (blob, emu_w, emu_h, fmt) 或 None。
        fmt 为 'wmf'/'emf'/'png'/'jpeg' 等原始格式标识；WMF/EMF 不做栅格化转换。
        显示尺寸从 v:shape 的 style 属性解析（pt → EMU），避免用图片像素反推导致失真。"""
        try:
            shape = obj_elem.find('{urn:schemas-microsoft-com:vml}shape')
            if shape is None:
                print("[OLE-DIAG] 未找到 v:shape")
                return None
            imagedata = shape.find('{urn:schemas-microsoft-com:vml}imagedata')
            if imagedata is None:
                print("[OLE-DIAG] v:shape 中未找到 v:imagedata")
                return None
            rId = imagedata.get(qn('r:id')) or imagedata.get(qn('r:embed'))
            if not rId:
                print("[OLE-DIAG] v:imagedata 缺少 r:id/r:embed")
                return None
            style = shape.get('style') or ''
            emu_w = self._parse_vml_length(style, 'width')
            emu_h = self._parse_vml_length(style, 'height')
            if emu_w is None or emu_h is None:
                print(f"[OLE-DIAG] 无法解析尺寸 style={style!r}")
                return None
            blob = part.related_parts[rId].blob
            fmt = self._detect_image_format(blob)
            if fmt is None:
                print(f"[OLE-DIAG] 无法识别预览图格式 rId={rId} 头={blob[:4].hex()}")
                return None
            return (blob, emu_w, emu_h, fmt)
        except Exception as e:
            print(f"[OLE-DIAG] _extract_ole_preview 异常: {e!r}")
            return None
    
    def set_table_width(self, table, width_emu):
        """设置表格宽度"""
        width_dxa = int(width_emu / 635)
        tbl = table._tbl
        tblPr = tbl.find(qn('w:tblPr'))
        if tblPr is None:
            tblPr = parse_xml('<w:tblPr xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"/>')
            tbl.insert(0, tblPr)
        tblW = tblPr.find(qn('w:tblW'))
        if tblW is None:
            tblW = parse_xml('<w:tblW xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"/>')
            tblPr.append(tblW)
        tblW.set(qn('w:w'), str(width_dxa))
        tblW.set(qn('w:type'), 'dxa')
    
    def set_table_borders(self, table):
        """为表格添加边框"""
        for row in table.rows:
            for cell in row.cells:
                tc = cell._tc
                tcPr = tc.get_or_add_tcPr()
                for border_name in ['top', 'left', 'bottom', 'right']:
                    existing = tcPr.find(qn(f'w:{border_name}'))
                    if existing is not None:
                        tcPr.remove(existing)
                for border_name in ['top', 'left', 'bottom', 'right']:
                    border = OxmlElement(f'w:{border_name}')
                    border.set(qn('w:val'), 'single')
                    border.set(qn('w:sz'), TABLE_BORDER_SIZE)
                    border.set(qn('w:space'), '0')
                    border.set(qn('w:color'), TABLE_BORDER_COLOR)
                    tcPr.append(border)
    
    def copy_element_with_objects(self, source_elem, target_doc, target_style_name,
                                  page_width_emu, available_width_emu, para_idx=None, source_file="",
                                  warning_callback=None):
        """复制元素（包含图片、Visio图、OLE对象等）
        :param warning_callback: 警告回调函数 callback(message)
        """
        # 检查是否为段落
        if hasattr(source_elem, 'tag') and source_elem.tag == qn('w:p'):
            return self.copy_paragraph_with_images(
                source_elem, target_doc, target_style_name,
                page_width_emu, available_width_emu, 
                para_idx if para_idx is not None else 0, source_file,
                warning_callback
            )
        
        # 检查是否为表格
        elif hasattr(source_elem, 'tag') and source_elem.tag == qn('w:tbl'):
            # 这里需要找到对应的表格索引
            return None
        
        # 处理其他类型的元素（如OLE对象、Visio图等）
        else:
            return self.copy_special_element(source_elem, target_doc, target_style_name)
    
    def copy_special_element(self, source_elem, target_doc, target_style_name,
                             source_part=None, page_width_emu=None, available_width_emu=None,
                             warning_callback=None):
        """复制特殊元素（OLE对象、Visio图等）
        OLE 对象：提取其预览图转为 PNG 后作为普通图片插入；
        独立 VML 形状（非 OLE 预览）无法安全复制关系 ID，跳过其 XML 结构。
        :param warning_callback: 警告回调函数 callback(message)
        """
        try:
            # 创建一个新的段落来容纳特殊对象
            new_para = target_doc.add_paragraph()
            self.set_paragraph_style(new_para, target_style_name, target_doc)
            
            # 检查是否包含OLE对象或形状（使用正确的命名空间）
            objects = source_elem.findall('.//{http://schemas.openxmlformats.org/wordprocessingml/2006/main}object')
            shapes = source_elem.findall('.//{urn:schemas-microsoft-com:vml}shape')
            
            if objects or shapes:
                inserted = False
                if source_part is not None and page_width_emu is not None and available_width_emu is not None:
                    for obj in objects:
                        result = self._extract_ole_preview(source_part, obj)
                        if result is not None:
                            blob, emu_w, emu_h, fmt = result
                            pic_run = new_para.add_run()
                            self._add_ole_preview_image(pic_run, blob, fmt, page_width_emu, available_width_emu, emu_w, emu_h)
                            inserted = True
                            break
                if not inserted:
                    # 无法提取预览图时回退占位提示
                    new_para.add_run("[OLE对象，请手动复制]")
                    if warning_callback:
                        try:
                            warning_callback(f"[WARNING] 存在无法自动提取预览图的 OLE 对象，已跳过")
                        except Exception:
                            pass
                return new_para
            else:
                # 如果没有特殊对象，返回空段落
                return new_para
        except Exception as e:
            print(f"警告：复制特殊元素时出错: {e}")
            # 出错时返回一个空段落
            new_para = target_doc.add_paragraph()
            self.set_paragraph_style(new_para, target_style_name, target_doc)
            return new_para
    
    def extract_and_add_images(self, source_para, new_para, page_width_emu, available_width_emu):
        """从源段落提取图片并添加到新段落（DRY原则：避免代码重复）"""
        for run in iter_paragraph_runs(source_para):
            blips = run._element.findall('.//' + qn('a:blip'))
            for blip in blips:
                rId = blip.get(qn('r:embed'))
                if rId:
                    try:
                        img_part = source_para.part.related_parts[rId]
                        img_bytes = img_part.blob
                        emu_w, emu_h = self.get_image_extent(blip)
                        pic_run = new_para.add_run()
                        self.add_picture(pic_run, img_bytes, page_width_emu, available_width_emu, emu_w, emu_h)
                    except Exception:
                        pass
    
    def copy_paragraph_with_images(self, source_para, target_doc, target_style_name,
                                   page_width_emu, available_width_emu, para_idx, source_file="",
                                   warning_callback=None, image_style_override=None, enable_image_style=False,
                                   remove_chapter_label=False,
                                   list_method='bullet', list_style='Body Text',
                                   enable_list_style=True, resolved_numbering_text=None,
                                   region3_mapped=False):
        """复制段落（包含图片、Visio图、OLE对象等）
        :param warning_callback: 警告回调函数 callback(message)
        :param image_style_override: 图片样式覆盖（当enable_image_style=True时使用）
        :param enable_image_style: 是否启用图片样式覆盖
        :param remove_chapter_label: 是否清除"第X章/第X节"等章节标记
        :param list_method: 列表段落处理方式 'bullet'（符号）或 'style'（样式）
        :param list_style: 列表段落兜底样式名（当list_method='style'时使用）
        :param enable_list_style: 是否启用列表样式处理
        :param region3_mapped: 该段落样式已在第3区映射（图片兜底仅对未映射段落生效，
                               除非勾选了「不配置图片样式」——历史行为：图片强制走兜底）
        """
        # 调试：检查大纲级别
        # [修复] 必须传入 doc，才能读取「样式定义里的 outlineLvl」——
        # 否则 BN_标题0/BN_标题1 这类依赖样式大纲级别的自定义标题会被误判为普通段落。
        outline_level = self.get_outline_level(source_para, source_para.part.document)
        
        # [2026-09-18] 格式快照（样式 + 直接格式）：命中时先套快照里的真实样式，
        # 等段落内容填完（各分支的 clear()/add_run() 之后）再统一补直接格式 ——
        # 因为 clear() 会清掉 run，格式必须在内容就绪之后才补得上。
        _snap_holder = [None]

        def _set_style(p, style_name):
            """设样式；命中格式快照则改套真实样式名，并记下待补的格式。"""
            snap = self.set_paragraph_style(p, style_name, target_doc)
            if snap:
                _snap_holder[0] = snap
            return p

        def _finish(p):
            """段落收尾：把快照的直接格式补到段落与所有 run 上。"""
            if _snap_holder[0] and p is not None:
                try:
                    apply_format_snapshot(p, _snap_holder[0])
                except Exception as _e:
                    print(f"[WARNING] 应用格式快照失败: {_e}")
            return p

        # 检查是否为目录段落，如果是则保持原样式
        if self.is_toc_paragraph(source_para):
            new_para = target_doc.add_paragraph()
            # 保持原始样式或应用目标样式
            _set_style(new_para, target_style_name)
            
            # 复制内容但不修改
            for run in iter_paragraph_runs(source_para):
                new_run = new_para.add_run(run.text)
                # 复制格式
                new_run.bold = run.bold
                new_run.italic = run.italic
                new_run.underline = run.underline
                
                # 复制图片
                blips = run._element.findall('.//' + qn('a:blip'))
                for blip in blips:
                    rId = blip.get(qn('r:embed'))
                    if rId:
                        try:
                            img_part = source_para.part.related_parts[rId]
                            img_bytes = img_part.blob
                            emu_w, emu_h = self.get_image_extent(blip)
                            pic_run = new_para.add_run()
                            self.add_picture(pic_run, img_bytes, page_width_emu, available_width_emu, emu_w, emu_h)
                        except Exception:
                            pass
            return _finish(new_para)
        
        # 检查是否包含 OLE 对象或 VML 形状
        has_ole_objects = source_para._element.findall('.//{http://schemas.openxmlformats.org/wordprocessingml/2006/main}object')
        has_vml_shapes = source_para._element.findall('.//{urn:schemas-microsoft-com:vml}shape')
        
        # 包含 OLE/VML 对象的段落，按源文档顺序重建内容：
        # OLE 对象提取其预览图作为普通图片插入；独立 VML 形状跳过其 XML；
        # 文本内容保持原位置。不 deepcopy OLE 的 XML（rId 在新文档中无效，会导致文档损坏）。
        if has_ole_objects or has_vml_shapes:
            # 创建新段落，设置目标样式（OLE 图片段落使用图片兜底样式）
            # [2026-10-11] 图片兜底降级：仅当「不配置图片样式」勾选（历史行为）
            # 或该段落样式未在第3区映射时才覆盖。
            ole_para_style = target_style_name
            if enable_image_style and image_style_override and (
                    getattr(self, '_r3_skip_image', True) or not region3_mapped):
                try:
                    target_doc.styles[image_style_override]
                    ole_para_style = image_style_override
                except KeyError:
                    pass
            new_para = target_doc.add_paragraph()
            _set_style(new_para, ole_para_style)
            
            ole_fallback = False
            for run in iter_paragraph_runs(source_para):
                # 检查这个run是否包含OLE对象
                run_has_ole = bool(run._element.findall('.//{http://schemas.openxmlformats.org/wordprocessingml/2006/main}object'))
                run_has_vml = bool(run._element.findall('.//{urn:schemas-microsoft-com:vml}shape'))
                
                if run_has_ole:
                    # 提取 OLE 预览图作为普通图片插入
                    inserted = False
                    for obj in run._element.findall('.//{http://schemas.openxmlformats.org/wordprocessingml/2006/main}object'):
                        result = self._extract_ole_preview(source_para.part, obj)
                        if result is not None:
                            blob, emu_w, emu_h, fmt = result
                            pic_run = new_para.add_run()
                            self._add_ole_preview_image(pic_run, blob, fmt, page_width_emu, available_width_emu, emu_w, emu_h)
                            inserted = True
                            break
                    if not inserted:
                        # 提取失败：在文档相应位置插入占位提示（该段落已按图片目标样式设置）
                        new_para.add_run("[OLE对象，请手动复制]")
                        ole_fallback = True
                elif run_has_vml:
                    # 独立 VML 形状（非 OLE 预览）：run 级不复制其 XML（rId 不可搬），
                    # 段落级由 _copy_paragraph_graphics 兜底搬移「无关系引用」的图形
                    pass
                elif run.text:
                    # 普通文本：复制文本及格式
                    new_run = new_para.add_run(run.text)
                    # 复制基本格式
                    if run.font:
                        new_run.font.bold = run.font.bold
                        new_run.font.italic = run.font.italic
                        new_run.font.underline = run.font.underline
                        if run.font.size:
                            # 同步 w:szCs，否则 ■ ● 等符号会保留旧字号
                            set_run_size(new_run, run.font.size.pt)
                        if run.font.color and run.font.color.rgb:
                            try:
                                new_run.font.color.rgb = run.font.color.rgb
                            except:
                                pass
            
            if ole_fallback:
                warning_msg = f"[WARNING] 段落 {para_idx} 存在无法自动提取预览图的 OLE 对象，已跳过该对象"
                print(warning_msg)
                if warning_callback:
                    try:
                        warning_callback(warning_msg)
                    except:
                        pass
            
            self._copy_paragraph_graphics(source_para, new_para)
            return _finish(new_para)
        
        # 普通段落处理（原有逻辑）
        has_image = any(run._element.findall('.//' + qn('a:blip'))
                         for run in iter_paragraph_runs(source_para))
        new_para = target_doc.add_paragraph()
        src_style_name = source_para.style.name
        
        if outline_level > 0:
            style_map = getattr(self, 'current_style_map', STYLE_MAP)
            # 生成虚拟大纲样式名，用于查找用户映射
            virtual_style_name = f'[大纲级别 {outline_level}]'
            mapped_style = style_map.get(virtual_style_name)
            if mapped_style is None:
                # 回退：用原始样式名查找
                mapped_style = style_map.get(src_style_name)
            
            # [2026-09-18] 映射值可能是有序候选列表，依次解析（精确 → 宽松），
            # 首个在模板中存在的候选即结果；都不存在时退回第一个候选，
            # 保留"从源文档复制该样式 / 新建该样式"的原有兜底行为。
            _candidates = as_style_candidates(mapped_style)
            final_style = None
            for _cand in _candidates:
                if self.is_format_snapshot(_cand):
                    final_style = _cand          # 命中格式快照
                    break
                _resolved = self.resolve_template_style(_cand, target_doc)
                if _resolved:
                    final_style = _resolved
                    break
            if final_style is None and _candidates:
                final_style = _candidates[0]
            if final_style is None:
                # 未配置映射，使用大纲级别对应的默认样式
                final_style = OUTLINE_STYLE_MAP.get(outline_level)
                if final_style is None:
                    final_style = f"Heading {outline_level}"
            
            # 命中格式快照时，先把目标换成快照里的真实样式名：
            # 快照名不是文档里真实存在的样式，直接拿去做存在性检查会被误判成缺样式。
            _snap = self.get_format_snapshots().get(final_style)
            if _snap:
                _snap_holder[0] = _snap
                final_style = _snap["style"]

            # 检查目标文档中是否存在该样式
            try:
                target_doc.styles[final_style]
            except KeyError:
                # 样式不存在，尝试从源文档复制
                print(f"[WARNING] 模板中缺少样式 '{final_style}'，尝试从源文档复制...")
                try:
                    source_style = source_para.part.document.styles[final_style]
                    # 复制样式到目标文档
                    new_style = target_doc.styles.add_style(final_style, WD_STYLE_TYPE.PARAGRAPH)
                    new_style.base_style = target_doc.styles['Normal']
                    # 复制基本格式
                    if hasattr(source_style, 'font'):
                        if source_style.font.bold:
                            new_style.font.bold = True
                        if source_style.font.size:
                            new_style.font.size = source_style.font.size
                            # 样式里同样要同步 szCs，否则继承该样式的符号字符字号不一致
                            try:
                                set_rpr_size(new_style.element.get_or_add_rPr(),
                                             source_style.font.size.pt)
                            except Exception:
                                pass
                        if source_style.font.color and source_style.font.color.rgb:
                            new_style.font.color.rgb = source_style.font.color.rgb
                    print(f"[INFO] 已从源文档复制样式 '{final_style}'")
                except Exception as e:
                    print(f"[WARNING] 无法复制样式 '{final_style}': {e}，将尝试创建基本样式")
                    try:
                        # 创建基本的标题样式
                        new_style = target_doc.styles.add_style(final_style, WD_STYLE_TYPE.PARAGRAPH)
                        new_style.base_style = target_doc.styles['Normal']
                        new_style.font.bold = True
                        # 根据大纲级别设置字体大小
                        size_map = {1: 24, 2: 20, 3: 16, 4: 14, 5: 13, 6: 12, 7: 12, 8: 12, 9: 12}
                        from docx.shared import Pt
                        _title_pt = size_map.get(outline_level, 12)
                        new_style.font.size = Pt(_title_pt)
                        try:
                            set_rpr_size(new_style.element.get_or_add_rPr(), _title_pt)
                        except Exception:
                            pass
                        print(f"[INFO] 已创建基本样式 '{final_style}'")
                    except Exception as e2:
                        print(f"[ERROR] 无法创建样式 '{final_style}': {e2}，使用默认样式")
                        final_style = DEFAULT_TARGET
        else:
            if has_image:
                # 图片段落样式 [2026-10-11] 第3区优先：
                # - 「不配置图片样式」勾选（默认，历史行为）或该段落样式未在第3区映射
                #   → 走第4区图片兜底样式（enable_image_style + image_style_override）；
                # - 已在第3区映射 → 直接用第3区映射结果（target_style_name）。
                if enable_image_style and image_style_override and (
                        getattr(self, '_r3_skip_image', True) or not region3_mapped):
                    # 级别1：复选框选中，使用覆盖样式
                    # （命中格式快照时跳过存在性检查：快照名不是文档里真实存在的样式）
                    final_style = image_style_override
                    if not self.is_format_snapshot(final_style):
                        try:
                            target_doc.styles[final_style]
                        except KeyError:
                            final_style = DEFAULT_TARGET
                else:
                    # 第3区映射结果（未映射时 get_target_style 已回退到模板同名/DEFAULT_TARGET）
                    final_style = target_style_name
            else:
                final_style = target_style_name
        
        _set_style(new_para, final_style)
        
        is_heading_by_outline = outline_level > 0
        is_heading_by_style = src_style_name in HEADING_STYLES
        is_heading_by_target = final_style in HEADING_STYLES
        is_custom_src_heading = '标题' in src_style_name or src_style_name.startswith('Heading')
        is_custom_tgt_heading = '标题' in final_style or final_style.startswith('Heading')
        
        if is_heading_by_outline or is_heading_by_style or is_heading_by_target or is_custom_src_heading or is_custom_tgt_heading:
            # 使用 para.text 而非手动拼接 runs，因为 runs 不包含超链接(w:hyperlink)内部的 run 文本
            # 例如"第六章  图纸（如有）"中，"第六章"和"图纸"在 hyperlink 内部，runs 无法获取
            full_text = source_para.text
            has_auto_numbering = self.has_numbering(source_para)
            
            # [2026-09-19] 「清理编号」开关：样式映射对话框 Step 1 里每个源标题样式后面
            # 都有一个复选框（默认全勾）。不勾选时，该源样式对应的标题段落编号完全不动。
            # 查找键与标题样式映射一致：先虚拟大纲样式名，再真实样式名。
            _virtual_style_name = f'[大纲级别 {outline_level}]' if outline_level > 0 else None
            _clean_numbering = self.should_clean_heading_numbering(_virtual_style_name, src_style_name)

            if not _clean_numbering:
                # 未勾选「清理编号」：源标题编号以纯文本保留，并使用目标样式。
                # 1) 手动编号：编号已在 para.text 里，直接保留；
                # 2) 自动编号：把编号解析成纯文本（而非复制 numPr / 合并 numbering 定义），
                #    拼到标题文本前 —— 编号是纯文本、样式是目标样式，且不引入源 numbering
                #    定义（避免 Word 打开时因 numId 缺失而衍生出新样式）；
                # 3) 空标题 / 隐藏目录锚点段落不处理编号。
                cleaned_text = full_text
                if cleaned_text.strip() and not self._is_hidden_empty_anchor(source_para._element):
                    # 确保目标段落不使用自动编号（避免目标样式自带 numPr 造成双编号）
                    self.remove_auto_numbering(new_para)
                    _num_text = self._resolve_auto_numbering_text_effective(source_para)
                    if _num_text and _num_text.strip():
                        # 自动编号文本不包含在 para.text 里，需拼接到标题文本前
                        cleaned_text = _num_text + cleaned_text
            elif remove_chapter_label:
                # 勾选"清除第X章/第X节"：
                # 1. 移除自动编号（章节标记可能来自自动编号，如numId=17→"第二节"）
                self.remove_auto_numbering(new_para)
                # 2. 清理文本中的"第X章/第X节/第X篇"
                cleaned_text = self.remove_chapter_section_marking(full_text)
                # 3. 清理常规手动编号（"一、"、"3.1"等）
                cleaned_text = self.remove_manual_numbering(cleaned_text)
                # 4. 如果有自动编号，清理残留的手动编号痕迹（如".总则"中的前导点）
                if has_auto_numbering:
                    cleaned_text = self._clean_residual_numbering_artifacts(cleaned_text)
            else:
                # 未勾选"清除第X章/第X节"：
                # 保留章节标记，只清理常规手动编号（"一、"、"3.1"、"（1）"等）
                cleaned_text = self.remove_manual_numbering(full_text)
                # 如果有自动编号，清理残留的手动编号痕迹
                if has_auto_numbering:
                    cleaned_text = self._clean_residual_numbering_artifacts(cleaned_text)
                # ★ 修复：不直接复制 numPr（不同文档的 numId 映射不同，会导致错误编号），
                # 改为选择性解析自动编号：
                # 1. 如果编号是章节样式（如"第%1节"→"第二节"），解析并拼接到文本前
                # 2. 普通数字编号（如"%1"→"1"、"%1.%2"→"1.1"）不解析，避免文本中出现冗余编号
                if has_auto_numbering and self._is_chapter_style_numbering(source_para):
                    numbering_text = self._resolve_auto_numbering_text(source_para)
                    if numbering_text:
                        cleaned_text = numbering_text + cleaned_text
            new_para.clear()
            new_para.add_run(cleaned_text)
            # [HIGH_VOLTAGE] 使用统一的图片处理方法
            self.extract_and_add_images(source_para, new_para, page_width_emu, available_width_emu)
            return _finish(new_para)
        
        if self.has_numbering(source_para) and enable_list_style:
            if list_method == 'style':
                # "样式"模式：使用 Step 4 的 list_style 作为列表段落的样式。
                # 列表段落的样式由 Step 4 的"列表段落"配置区独立控制，不使用 Step 3 的样式映射结果。
                # 不加符号，不清除自动编号，只复制文本内容（保留原始编号）
                if self.is_format_snapshot(list_style):
                    # 列表目标命中了格式快照：快照名不是真实样式，走统一设样式入口
                    _set_style(new_para, list_style)
                else:
                    try:
                        target_doc.styles[list_style]
                        new_para.style = list_style
                    except Exception:
                        try:
                            new_para.style = target_doc.styles['Normal']
                        except Exception:
                            pass
                # 检查目标样式本身是否已经包含 numPr 定义（如 BN_原文引用列表项目符号
                # 样式自带 numId=4 的项目符号编号）。如果样式自带编号，则不再从源段落
                # 拷贝 numPr，以免覆盖样式中定义的项目符号/编号格式。
                style_has_numPr = False
                try:
                    style_xml = target_doc.styles[list_style]._element.xml
                    if '<w:numPr>' in style_xml or '<w:numPr ' in style_xml:
                        style_has_numPr = True
                except Exception:
                    pass
                
                if not style_has_numPr:
                    # ★ 修复：如果目标样式没有自带编号定义（如 BN_正文），
                    # 说明用户希望将列表段落转为普通正文段落。
                    # 此时不应该从源段落复制自动编号，而应该移除原有编号。
                    # 清除源段落原有的自动编号，使其变为普通正文段落
                    self.remove_auto_numbering(new_para)
                # 使用 para.text 获取完整文本（包括超链接内部的run）
                list_runs_text = ''.join(run.text for run in source_para.runs)
                list_full_text = source_para.text
                if list_full_text and len(list_full_text) > len(list_runs_text):
                    # 有超链接内部文本，使用完整文本
                    # 但仍需处理图片
                    for run_idx, run in enumerate(iter_paragraph_runs(source_para)):
                        blips = run._element.findall('.//' + qn('a:blip'))
                        if blips:
                            for blip in blips:
                                rId = blip.get(qn('r:embed'))
                                if rId:
                                    try:
                                        img_part = source_para.part.related_parts[rId]
                                        img_bytes = img_part.blob
                                        emu_w, emu_h = self.get_image_extent(blip)
                                        pic_run = new_para.add_run()
                                        self.add_picture(pic_run, img_bytes, page_width_emu, available_width_emu, emu_w, emu_h)
                                    except Exception:
                                        pass
                    if list_full_text.strip():
                        new_para.add_run(list_full_text.strip())
                else:
                    for run_idx, run in enumerate(iter_paragraph_runs(source_para)):
                        blips = run._element.findall('.//' + qn('a:blip'))
                        if blips:
                            for blip in blips:
                                rId = blip.get(qn('r:embed'))
                                if rId:
                                    try:
                                        img_part = source_para.part.related_parts[rId]
                                        img_bytes = img_part.blob
                                        emu_w, emu_h = self.get_image_extent(blip)
                                        pic_run = new_para.add_run()
                                        self.add_picture(pic_run, img_bytes, page_width_emu, available_width_emu, emu_w, emu_h)
                                    except Exception:
                                        pass
                        else:
                            if run.text:
                                new_para.add_run(run.text)
                return _finish(new_para)
            else:
                # "符号"模式：保留原有逻辑（添加 bullet 符号，清除编号）
                # [2026-10-11] 第3区映射已命中时，兜底符号不再追加；
                # 目标样式若自带 numPr 会由 Word 自动生成符号，
                # 目标样式不带 numPr 时则按普通正文处理（同样不加兜底符号）。
                if not region3_mapped:
                    new_para.add_run(self.list_bullet)
                self.remove_auto_numbering(new_para)
                # 对于列表段落，使用专门的编号清理函数
                # 使用 para.text 获取完整文本（包括超链接内部的run）
                symbol_runs_text = ''.join(run.text for run in source_para.runs)
                symbol_full_text = source_para.text
                if symbol_full_text and len(symbol_full_text) > len(symbol_runs_text):
                    full_text = symbol_full_text
                else:
                    full_text = symbol_runs_text
                cleaned_text = clean_list_numbering(full_text)
                if cleaned_text:
                    new_para.add_run(cleaned_text)
                for run_idx, run in enumerate(iter_paragraph_runs(source_para)):
                    blips = run._element.findall('.//' + qn('a:blip'))
                    for blip in blips:
                        rId = blip.get(qn('r:embed'))
                        if rId:
                            try:
                                img_part = source_para.part.related_parts[rId]
                                img_bytes = img_part.blob
                                emu_w, emu_h = self.get_image_extent(blip)
                                pic_run = new_para.add_run()
                                self.add_picture(pic_run, img_bytes, page_width_emu, available_width_emu, emu_w, emu_h)
                            except Exception:
                                pass
                return _finish(new_para)
        
        # ★ 修复：如果传入了 resolved_numbering_text（虚拟样式映射到非列表样式时，
        # 需要保留原始编号文本），将其作为第一个 run 添加到段落最前面
        if resolved_numbering_text:
            new_para.add_run(resolved_numbering_text)
        
        # 获取段落完整文本（包括超链接内部的run文本）
        # python-docx 的 para.runs 不返回超链接(w:hyperlink)内部的run，需要用 para.text
        runs_text = ''.join(run.text for run in source_para.runs)
        full_para_text = source_para.text
        
        if full_para_text and len(full_para_text) > len(runs_text):
            # 段落中有超链接内部的隐藏文本，使用完整文本
            # 但仍需处理图片（图片在直接子级run中）
            for run_idx, run in enumerate(iter_paragraph_runs(source_para)):
                blips = run._element.findall('.//' + qn('a:blip'))
                if blips:
                    for blip in blips:
                        rId = blip.get(qn('r:embed'))
                        if rId:
                            try:
                                img_part = source_para.part.related_parts[rId]
                                img_bytes = img_part.blob
                                emu_w, emu_h = self.get_image_extent(blip)
                                pic_run = new_para.add_run()
                                self.add_picture(pic_run, img_bytes, page_width_emu, available_width_emu, emu_w, emu_h)
                            except Exception:
                                pass
            # 使用完整段落文本
            cleaned_text = full_para_text.strip()
            if cleaned_text:
                new_para.add_run(cleaned_text)
        else:
            for run_idx, run in enumerate(iter_paragraph_runs(source_para)):
                blips = run._element.findall('.//' + qn('a:blip'))
                if blips:
                    for blip in blips:
                        rId = blip.get(qn('r:embed'))
                        if rId:
                            try:
                                img_part = source_para.part.related_parts[rId]
                                img_bytes = img_part.blob
                                emu_w, emu_h = self.get_image_extent(blip)
                                pic_run = new_para.add_run()
                                self.add_picture(pic_run, img_bytes, page_width_emu, available_width_emu, emu_w, emu_h)
                            except Exception:
                                pass
                else:
                    if run.text:
                        new_para.add_run(run.text)
        
        self._copy_paragraph_graphics(source_para, new_para)
        return _finish(new_para)
    
    def _copy_table_grid(self, new_table, source_table):
        """复制源表格的列宽网格（w:tblGrid，纯数值，不含任何样式定义）。"""
        src_grid = source_table._tbl.find(qn('w:tblGrid'))
        new_grid = new_table._tbl.find(qn('w:tblGrid'))
        if src_grid is None or new_grid is None:
            return
        # 清空目标表格默认的等宽 gridCol
        for gc in list(new_grid.findall(qn('w:gridCol'))):
            new_grid.remove(gc)
        # 复制源表格的列宽（deepcopy 仅复制列宽数值，安全）
        for gc in src_grid.findall(qn('w:gridCol')):
            new_grid.append(deepcopy(gc))
    
    def _collect_merge_regions(self, source_table):
        """收集表格中所有合并单元格区域。
        
        返回 [(top, left, bottom, right), ...]，坐标为网格坐标，bottom/right 为开区间（结束行/列索引）。
        横向合并通过 gridSpan 识别，纵向合并通过 vMerge=restart 及后续 continue 链识别。
        """
        tbl_el = source_table._tbl
        tr_lst = tbl_el.tr_lst
        regions = []
        for ri, tr in enumerate(tr_lst):
            for tc in tr.tc_lst:
                vm = tc.vMerge
                if vm == 'continue':
                    # continue 单元格不是合并区域起点，跳过
                    continue
                span = tc.grid_span
                top = tc.top
                left = tc.left
                right = left + span
                bottom = top + 1
                if vm == 'restart':
                    # 向下找纵向 continue 链，计算合并高度
                    r = ri + 1
                    while r < len(tr_lst):
                        found = False
                        for tcc in tr_lst[r].tc_lst:
                            if tcc.vMerge == 'continue' and tcc.left == left:
                                bottom = r + 1
                                found = True
                                break
                        if not found:
                            break
                        r += 1
                if span > 1 or vm == 'restart':
                    regions.append((top, left, bottom, right))
        return regions
    
    def _collect_special_styles(self, doc):
        """从源文档收集表格/图片专属样式集合。

        与 views/conversion.py 的口径一致：
        - table_only = 表格内使用过的样式 − 顶层段落使用过的样式
        - image_only = 含图片段落的样式 − 纯文本段落样式
        用于在表格复制阶段决定「非专属样式是否仍走第 3 区映射」。
        """
        top_level_styles = set()
        for para in doc.paragraphs:
            if para.style:
                top_level_styles.add(para.style.name)

        table_styles = set()

        def _collect_table_styles(tbl, acc):
            for row in tbl.rows:
                for cell in row.cells:
                    for para in cell.paragraphs:
                        if para.style:
                            acc.add(para.style.name)
                    for nested in cell.tables:
                        _collect_table_styles(nested, acc)

        for tbl in doc.tables:
            _collect_table_styles(tbl, table_styles)

        text_styles = set()
        image_styles = set()
        for para in doc.paragraphs:
            if para.style:
                style_name = para.style.name
                has_img = (para._element.find('.//' + qn('w:drawing')) is not None or
                           para._element.find('.//' + qn('w:pict')) is not None)
                if has_img:
                    image_styles.add(style_name)
                else:
                    text_styles.add(style_name)

        return table_styles - top_level_styles, image_styles - text_styles
    
    def _copy_cell_content(self, source_cell, new_cell, target_doc, table_idx, cell_pos,
                           available_width_emu, warning_callback=None,
                           table_style_override=None, enable_table_style=False):
        """复制单个单元格内容（段落文本、图片、OLE/VML 对象）。

        样式决策 [2026-10-11] 第3区优先：
        - 「不配置表格样式」未勾选 且 该段落样式在第3区已映射 → 用第3区映射目标；
        - 否则保持与原来一致：表格内段落只按表格样式定义处理，不参与正文样式映射
          （enable_table_style + table_style_override → 模板同名 → DEFAULT_TARGET）。
        同时按 w:p 元素记录应答副本计划（self._tbl_para_plans[table_idx]，键为元素
        对象本身，Python 侧持强引用以保证身份稳定），
        供 copy_chapter 模式生成表格的应答原文副本时使用。
        """
        def _get_table_para_style(src_style_name):
            # [2026-10-11] 第3区映射优先：
            # 仅对「表格专属样式」生效；共享样式（如 Normal）即使已在第3区映射，
            # 表格内仍走第4区兜底或保持原样，避免正文映射污染表格。
            if not getattr(self, '_r3_skip_table', True):
                _table_only = getattr(self, '_table_only_styles', set())
                if src_style_name in _table_only and self._region3_mapped([src_style_name]):
                    mapped = self._region3_lookup(src_style_name, target_doc)
                    if mapped:
                        return mapped
            if enable_table_style and table_style_override:
                if self.is_format_snapshot(table_style_override):
                    return table_style_override   # 格式快照：真实样式与直接格式稍后统一落地
                try:
                    target_doc.styles[table_style_override]
                    return table_style_override
                except KeyError:
                    return DEFAULT_TARGET
            else:
                try:
                    target_doc.styles[src_style_name]
                    return src_style_name
                except KeyError:
                    return DEFAULT_TARGET

        # 清空单元格内容
        new_cell._element.clear_content()

        # [2026-10-11] 本表格的逐段应答计划容器（copy_chapter 模式用）
        _tbl_plans = (self._tbl_para_plans[table_idx]
                      if table_idx < len(getattr(self, '_tbl_para_plans', [])) else None)

        for para in source_cell.paragraphs:
            new_para = new_cell.add_paragraph()
            src_para_style = para.style.name
            self.set_paragraph_style(new_para, _get_table_para_style(src_para_style), target_doc)
            if _tbl_plans is not None:
                # 表格内「已映射」只认表格专属样式；共享样式视为未映射，
                # 使 copy_chapter 应答副本能正确落回表格兜底样式。
                _table_only = getattr(self, '_table_only_styles', set())
                _is_r3_table_only = src_para_style in _table_only
                _mapped = _is_r3_table_only and self._region3_mapped([src_para_style])
                _answer = (self._region3_answer_target([src_para_style], target_doc)
                           if _is_r3_table_only else None)
                # ⚠️ 键必须是**元素对象本身**，不能用 id()：
                # lxml 的 Python 代理对象在无强引用时会被回收，之后 iter() 会生成
                # 新代理、id 变化，导致查找失效（实测踩坑）。用元素作键既保持身份
                # 稳定（dict 键持强引用），又天然免疫代理回收。
                _tbl_plans[new_para._element] = {
                    'mapped': _mapped,
                    'answer': _answer,
                }
            
            if self.has_numbering(para):
                new_para.add_run(self.list_bullet)
                self.remove_auto_numbering(new_para)
                full_text = ''.join(run.text for run in para.runs)
                cleaned_text = clean_list_numbering(full_text)
                if cleaned_text:
                    new_para.add_run(cleaned_text)
                for run in iter_paragraph_runs(para):
                    blips = run._element.findall('.//' + qn('a:blip'))
                    for blip in blips:
                        rId = blip.get(qn('r:embed'))
                        if rId:
                            try:
                                img_part = para.part.related_parts[rId]
                                img_bytes = img_part.blob
                                emu_w, emu_h = self.get_image_extent(blip)
                                pic_run = new_para.add_run()
                                self.add_picture(pic_run, img_bytes, available_width_emu, available_width_emu, emu_w, emu_h)
                            except Exception:
                                pass
                continue
            
            # 检查是否包含特殊对象（Visio图、OLE对象等）
            objects = para._element.findall('.//{http://schemas.openxmlformats.org/wordprocessingml/2006/main}object')
            shapes = para._element.findall('.//{urn:schemas-microsoft-com:vml}shape')
            
            if objects or shapes:
                # OLE 对象：提取预览图作为普通图片插入；独立 VML 形状跳过其 XML（不 deepcopy，避免损坏文档）
                inserted = False
                for obj in objects:
                    result = self._extract_ole_preview(para.part, obj)
                    if result is not None:
                        blob, emu_w, emu_h, fmt = result
                        pic_run = new_para.add_run()
                        self._add_ole_preview_image(pic_run, blob, fmt, available_width_emu, available_width_emu, emu_w, emu_h)
                        inserted = True
                        break
                if not inserted:
                    # 提取失败：在单元格内插入占位提示
                    new_para.add_run("[OLE对象，请手动复制]")
                    if warning_callback:
                        try:
                            warning_msg = f"表格 {table_idx} 单元格 {cell_pos} 存在无法自动提取预览图的 OLE/VML 对象"
                            warning_callback(warning_msg)
                        except Exception:
                            pass
            else:
                for run in iter_paragraph_runs(para):
                    blips = run._element.findall('.//' + qn('a:blip'))
                    if blips:
                        for blip in blips:
                            rId = blip.get(qn('r:embed'))
                            if rId:
                                try:
                                    img_part = para.part.related_parts[rId]
                                    img_bytes = img_part.blob
                                    emu_w, emu_h = self.get_image_extent(blip)
                                    pic_run = new_para.add_run()
                                    self.add_picture(pic_run, img_bytes, available_width_emu, available_width_emu, emu_w, emu_h)
                                except Exception:
                                    pass
                    else:
                        if run.text:
                            new_para.add_run(run.text)
    
        # [2026-09-18] 表格内的格式快照：单元格段落内容填完后，统一补上直接格式
        if enable_table_style and table_style_override:
            _tbl_snap = self.get_format_snapshots().get(table_style_override)
            if _tbl_snap:
                for _p in new_cell.paragraphs:
                    try:
                        apply_format_snapshot(_p, _tbl_snap)
                    except Exception:
                        pass

    def copy_table_with_images(self, source_table, target_doc, table_idx, available_width_emu, source_file="",
                               warning_callback=None, table_style_override=None, enable_table_style=False):
        """
        复制表格（包含图片、边框、合并单元格结构）
        合并单元格通过底层网格坐标 + 官方 merge() 重建，仅搬移合并结构（gridSpan/vMerge），
        不 deepcopy 源表格 XML，因此不会引入模板之外的样式。
        :param source_table: 源表格
        :param target_doc: 目标文档
        :param table_idx: 表格索引
        :param available_width_emu: 可用宽度
        :param source_file: 源文件名
        :param warning_callback: 警告回调函数
        :param table_style_override: 表格样式覆盖（当enable_table_style=True时使用）
        :param enable_table_style: 是否启用表格样式覆盖
        """
        # 获取源表格的网格维度（用底层网格，避免 row.cells 展开导致维度失真）
        tbl_el = source_table._tbl
        rows = len(tbl_el.tr_lst)
        cols = tbl_el.col_count
        
        # 创建规则网格表格
        new_table = target_doc.add_table(rows=rows, cols=cols)
        try:
            new_table.style = source_table.style
        except (KeyError, ValueError):
            # 模板中不存在该表格样式时保持默认样式，避免引入模板外样式
            pass
        
        # 复制列宽、设置宽度和边框
        self._copy_table_grid(new_table, source_table)
        self.set_table_width(new_table, available_width_emu)
        self.set_table_borders(new_table)
        
        # 先建立合并结构（在空表上 merge，仅重建 gridSpan/vMerge）
        for (top, left, bottom, right) in self._collect_merge_regions(source_table):
            try:
                new_table.cell(top, left).merge(new_table.cell(bottom - 1, right - 1))
            except Exception:
                # 个别非法/重叠区域跳过，不影响整体转换
                pass
        
        # 复制内容：遍历底层 tc，跳过 vMerge=continue，用网格坐标定位目标单元格。
        # 先一次性构建目标表格 grid 坐标 -> _Cell 映射，避免反复调用 table.cell()
        # （每次 cell() 都会重算整个 _cells 列表，导致 O(n²) 性能问题）。
        cell_map = {}
        for tr in new_table._tbl.tr_lst:
            for tc in tr.tc_lst:
                # ★ 修复：纵向合并的 continue cell 的 top 会继承 restart 的 top 值，
                # 若不加过滤，continue 会用相同 (top,left) 覆盖 restart 的映射，
                # 导致内容被复制到 continue 位置而 restart 位置为空。
                if tc.vMerge == 'continue':
                    continue
                cell_map[(tc.top, tc.left)] = _Cell(tc, new_table)
        
        for tr in tbl_el.tr_lst:
            for tc in tr.tc_lst:
                if tc.vMerge == 'continue':
                    continue
                top = tc.top
                left = tc.left
                new_cell = cell_map.get((top, left))
                if new_cell is None:
                    continue
                source_cell = _Cell(tc, source_table)
                cell_pos = f"[{top},{left}]"
                self._copy_cell_content(source_cell, new_cell, target_doc, table_idx, cell_pos,
                                        available_width_emu, warning_callback,
                                        table_style_override=table_style_override,
                                        enable_table_style=enable_table_style)
        
        return new_table
    
    def convert_styles(self, source_file, template_file, output_file, custom_style_map=None, list_bullet=None,
                       warning_callback=None, source_styles_cache=None,
                       table_style_override=None, enable_table_style=False,
                       image_style_override=None, enable_image_style=False,
                       remove_chapter_label=False,
                       list_method='bullet', list_style='Body Text',
                       enable_list_style=True,
                       clean_numbering_map=None):
        """
        样式转换主函数
        :param source_file: 源文件路径
        :param template_file: 模板文件路径
        :param output_file: 输出文件路径
        :param custom_style_map: 自定义样式映射表（可选）
        :param list_bullet: 列表段落符号（可选，默认为配置常量）
        :param warning_callback: 警告回调函数 callback(message)
        :param source_styles_cache: 缓存的源文件样式列表（可选，避免重复分析）
        :param table_style_override: 表格样式覆盖（当enable_table_style=True时使用）
        :param enable_table_style: 是否启用表格样式覆盖
        :param image_style_override: 图片样式覆盖（当enable_image_style=True时使用）
        :param enable_image_style: 是否启用图片样式覆盖
        :param remove_chapter_label: 是否清除"第X章/第X节"等章节标记
        :param list_method: 列表段落处理方式 'bullet'（符号）或 'style'（样式）
        :param list_style: 列表段落兜底样式名（当list_method='style'时使用）
        :param enable_list_style: 是否启用列表样式处理
        :param clean_numbering_map: 标题编号清理开关 {源样式名: 是否清理编号}，
                                    来自样式映射对话框 Step 1 的「清理编号」复选框；
                                    缺省（None/空表）= 全部清理，与历史行为一致
        :return: (success, actual_file, message)
        """
        # 使用局部样式映射副本，避免修改全局变量
        style_map = STYLE_MAP.copy()
        if custom_style_map:
            style_map.update(custom_style_map)
        
        # 将样式映射存储为实例变量，供get_target_style使用
        self.current_style_map = style_map
        self.current_clean_numbering_map = clean_numbering_map if isinstance(clean_numbering_map, dict) else {}
        # [2026-09-19] 编号相关缓存按文档实例键控，换文档必须清掉，
        # 防止上一份文档的样式/编号定义串味。
        self._style_numpr_cache = {}
        self._eff_numpr_cache = None

        # 设置列表符号
        if list_bullet is not None:
            self.list_bullet = list_bullet
        
        logger = self.setup_logger(source_file)
        
        try:
            template_doc = Document(template_file)
        except Exception as e:
            return False, f"加载模板文档失败: {e}"
        
        # 获取模板和源文档的样式
        self.template_styles = self.get_template_styles(template_doc)
        # [2026-09-18] 提取模板的「样式 + 直接格式」快照。
        # 必须用尚未清空内容的原始模板文档 —— 下面的 new_doc 会被 clear_document_content 清空。
        self.template_format_snapshots = extract_template_format_snapshots(template_doc)
        
        try:
            source_doc = Document(source_file)
        except Exception as e:
            return False, f"加载源文档失败: {e}"
        
        # [HIGH_VOLTAGE] 性能优化：使用缓存的样式列表，避免重复分析
        if source_styles_cache:
            self.source_styles = source_styles_cache
        else:
            # 如果没有缓存，重新分析（兜底逻辑）
            self.source_styles = self.get_all_styles_from_doc(source_doc)
        
        new_doc = Document(template_file)
        self.clear_document_content(new_doc)
        
        section = new_doc.sections[0]
        page_width = section.page_width
        left_margin = section.left_margin
        right_margin = section.right_margin
        available_width = page_width - left_margin - right_margin
        
        body = source_doc.element.body
        para_idx = 0
        table_idx = 0
        self.stats = {"para": 0, "table": 0, "heading": 0}
        
        for child in body:
            if child.tag == qn('w:p'):
                if para_idx < len(source_doc.paragraphs):
                    para = source_doc.paragraphs[para_idx]
                    src_style = para.style.name
                    
                    # ★ 修复：对于有编号的列表段落，使用虚拟样式名（如 "1 列表段落"）进行样式映射，
                    # 而不是用真实的样式名（通常是 "Normal"）。这样 Step 3 中用户配置的
                    # "1 列表段落" → "BN_原文引用列表项目符号" 映射才能生效。
                    # ★ 修复：标题段落（有outlineLevel或样式为Heading）即使有编号也不视为列表段落，
                    # 应走正常的标题样式映射路径。
                    is_heading_by_outline = self.get_outline_level(para, source_doc) > 0
                    is_heading_by_style = src_style in HEADING_STYLES
                    style_map = getattr(self, 'current_style_map', STYLE_MAP)
                    is_heading_by_mapped = self.is_heading_by_mapping(src_style)
                    is_custom_heading = '标题' in src_style or src_style.startswith('Heading')
                    if is_heading_by_outline or is_heading_by_style or is_heading_by_mapped or is_custom_heading:
                        # 标题段落：走标题样式映射
                        target_style = self.get_target_style(src_style, new_doc, source_file)
                        _enable_list_fallback = enable_list_style
                        _list_style = list_style
                        _resolve_num_text = None
                    elif self.has_numbering(para):
                        # 非标题的列表段落：使用虚拟样式名进行映射
                        virtual_style = self._detect_numbering_format(para)
                        target_style = self.get_target_style(virtual_style, new_doc, source_file)
                        _resolve_num_text = None
                        if (virtual_style in style_map
                                and not getattr(self, '_r3_skip_list', True)):
                            # ★ 修复：虚拟样式已在 Step 3 映射
                            # 判断目标样式是否为列表段落样式（模板中自带 w:numPr 定义）
                            target_has_numPr = False
                            try:
                                tpl_style_xml = new_doc.styles[target_style]._element.xml
                                if '<w:numPr>' in tpl_style_xml or '<w:numPr ' in tpl_style_xml:
                                    target_has_numPr = True
                            except KeyError:
                                pass
                            
                            if target_has_numPr:
                                # 目标样式是列表段落样式 → 走样式模式兜底，用映射目标样式替代 list_style
                                # 这样 copy_paragraph_with_images 会应用目标样式的 numPr 编号
                                _enable_list_fallback = True
                                _list_style = target_style
                            else:
                                # 目标样式是正文/普通段落 → 保留原编号文本，应用目标样式
                                _enable_list_fallback = False
                                _resolve_num_text = self._resolve_auto_numbering_text(para)
                        else:
                            if getattr(self, '_r3_skip_list', True):
                                # [2026-10-22] 勾选「不配置列表段落样式」：虚拟样式不参与第3区映射，
                                # 段落基础样式跟随真实样式，编号走第4区列表兜底。
                                target_style = self.get_target_style(src_style, new_doc, source_file)
                            _enable_list_fallback = enable_list_style
                            _list_style = list_style
                    else:
                        target_style = self.get_target_style(src_style, new_doc, source_file)
                        _enable_list_fallback = enable_list_style
                        _list_style = list_style
                        _resolve_num_text = None
                    
                    new_para = self.copy_paragraph_with_images(
                        para, new_doc, target_style,
                        page_width, available_width,
                        para_idx, source_file,
                        warning_callback,
                        image_style_override=image_style_override,
                        enable_image_style=enable_image_style,
                        remove_chapter_label=remove_chapter_label,
                        list_method=list_method,
                        list_style=_list_style,
                        enable_list_style=_enable_list_fallback,
                        resolved_numbering_text=_resolve_num_text
                    )
                    
                    if self.get_outline_level(para, source_doc) > 0 or src_style in HEADING_STYLES or is_heading_by_mapped or '标题' in src_style or src_style.startswith('Heading'):
                        self.stats["heading"] += 1
                    self.stats["para"] += 1
                    para_idx += 1
            
            elif child.tag == qn('w:tbl'):
                if table_idx < len(source_doc.tables):
                    table = source_doc.tables[table_idx]
                    self.copy_table_with_images(table, new_doc, table_idx, available_width, source_file,
                                               warning_callback,
                                               table_style_override=table_style_override,
                                               enable_table_style=enable_table_style)
                    self.stats["table"] += 1
                    table_idx += 1
            
            else:
                # 处理其他类型的元素（如OLE对象、Visio图等）
                # 尝试获取样式名称，如果无法获取则使用默认样式
                try:
                    # 对于非段落/表格元素，尝试查找其所属段落的样式
                    parent_para = child.getparent()
                    while parent_para is not None and parent_para.tag != qn('w:p'):
                        parent_para = parent_para.getparent()
                    
                    if parent_para is not None:
                        # 找到父段落，尝试获取其样式
                        pPr = parent_para.find(qn('w:pPr'))
                        if pPr is not None:
                            pStyle = pPr.find(qn('w:pStyle'))
                            if pStyle is not None:
                                style_id = pStyle.get(qn('w:val'))
                                if style_id:
                                    target_style = self.get_target_style(style_id, new_doc, source_file)
                                else:
                                    target_style = DEFAULT_TARGET
                            else:
                                target_style = DEFAULT_TARGET
                        else:
                            target_style = DEFAULT_TARGET
                    else:
                        target_style = DEFAULT_TARGET
                except:
                    target_style = DEFAULT_TARGET
                
                # 复制特殊元素
                special_para = self.copy_special_element(child, new_doc, target_style,
                                                         source_doc.part, page_width, available_width,
                                                         warning_callback)
                if special_para is not None:
                    self.stats["para"] += 1  # 计入统计
        
        # 使用重试机制保存文档
        success, actual_file, msg = self.save_with_retry(new_doc, output_file)
        if success:
            return True, f"转换完成！段落: {self.stats['para']}, 表格: {self.stats['table']}, 标题: {self.stats['heading']}。{msg}"
        else:
            return False, msg
    
    def is_part_of_exception(self, full_text, match_start, match_end, word):
        """判断单字词是否属于例外词
        
        特殊处理"应对"：复合词"应对"(yìng duì = 处理/对付) 作为例外保留"应"，
        但情态动词"应"+介词"对"(yīng + duì = 应该 + 对于) 不是例外，需去掉"应"。
        区分方法：检查"对"之后 ~25 字范围是否存在 "负责/进行/予以..." 等标志动词，
        且动词距"对" > 2 字 → 分离结构，不视为例外。
        """
        if word == "应":
            exceptions = self.exception_words_ying
        elif word == "须":
            exceptions = self.exception_words_xu
        else:
            return False
        
        start = max(0, match_start - 20)
        end = min(len(full_text), match_end + 20)
        substr = full_text[start:end]
        for exc in exceptions:
            if exc in substr:
                pos = substr.find(exc)
                while pos != -1:
                    exc_start = start + pos
                    exc_end = exc_start + len(exc)
                    if exc_start <= match_start < exc_end:
                        # 特殊处理"应对"：区分复合词 vs "应+对"分离结构
                        if exc == "应对":
                            if self._is_ying_dui_separable(full_text, match_end):
                                return False  # 类型B：应+对分离，不视为例外，正常去掉"应"
                        return True
                    pos = substr.find(exc, pos+1)
        return False
    
    def _is_ying_dui_separable(self, full_text, dui_pos):
        """判断"应+对"是否属于分离结构（应 yīng + 对 duì = 应当 + 对于）
        
        参数 dui_pos 是"对"字在 full_text 中的位置（即 match_end）。
        检查"对"之后 ~25 字范围内是否存在标志动词（负责/进行/予以...），
        且动词距"对" > 2 字，防止误杀"应对措施/应对方案"等复合词。
        
        返回 True 表示是分离结构（类型B），"应"不应受"应对"例外保护。
        """
        after_dui = full_text[dui_pos:dui_pos + 25]
        if self.ying_dui_verbs_regex is None:
            return False
        for m in self.ying_dui_verbs_regex.finditer(after_dui):
            verb_dist = m.start()  # 动词距"对"的字数
            if verb_dist > 2:
                return True
        return False
    
    def is_multi_exception(self, full_text, match_start, match_end, word):
        """判断多字祈使词是否属于例外词"""
        start = max(0, match_start - 20)
        end = min(len(full_text), match_end + 20)
        substr = full_text[start:end]
        for exc in self.multi_exceptions:
            if exc in substr:
                pos = substr.find(exc)
                while pos != -1:
                    exc_start = start + pos
                    exc_end = exc_start + len(exc)
                    if exc_start <= match_start < exc_end:
                        return True
                    pos = substr.find(exc, pos+1)
        return False
    
    def replace_multiple_imperative(self, run_text, full_text, run_start_offset):
        """替换多字祈使词"""
        if not run_text:
            return run_text
        if self.multi_imperative_regex is None:
            return run_text
        def repl(match):
            word = match.group(0)
            abs_start = run_start_offset + match.start()
            abs_end = run_start_offset + match.end()
            if self.is_multi_exception(full_text, abs_start, abs_end, word):
                return word
            return self.multi_imperative_map.get(word, word)
        return self.multi_imperative_regex.sub(repl, run_text)
    
    def replace_single_imperative(self, run_text, full_text, run_start_offset):
        """替换单字祈使词"""
        if not run_text:
            return run_text
        if self.single_imperative_regex is None:
            return run_text
        def repl(match):
            word = match.group(0)
            abs_start = run_start_offset + match.start()
            abs_end = run_start_offset + match.end()
            if self.is_part_of_exception(full_text, abs_start, abs_end, word):
                return word
            return self.single_replace_map.get(word, word)
        return self.single_imperative_regex.sub(repl, run_text)
    
    _ZW_CHARS_RE = re.compile(r'[\u200b\u200c\u200d\ufeff]')

    def process_paragraph_mood(self, para):
        """处理段落语气转换 - 基于段落全文匹配，支持跨run和零宽字符
        
        修复两个遗留问题：
        A. Word 拼写检查/语言检测/Track Changes 导致"投标人"被拆分到多个 run
        B. 零宽空格(U+200B)等不可见字符夹在"投标人"中间导致正则断裂
        
        策略：在段落全文(para.text)上匹配，清理零宽字符后再做正则搜索，
        匹配结果映射回原始 run 边界执行替换。
        """
        runs = para.runs
        if not runs:
            return False

        # 收集所有 run 的原始文本
        run_texts_orig = [run.text for run in runs]
        full_text = ''.join(run_texts_orig)
        if not full_text.strip():
            return False

        # 清理零宽字符，用于正则匹配
        clean_text = self._ZW_CHARS_RE.sub('', full_text)
        if not clean_text.strip():
            return False

        # 构建 clean_text -> full_text 索引映射
        clean_to_full = []
        for fi, ch in enumerate(full_text):
            if ch not in '\u200b\u200c\u200d\ufeff':
                clean_to_full.append(fi)

        if not clean_to_full:
            return False

        # 收集所有候选替换（统一在 full_text 坐标中）
        # 三类规则各自在**原始文本**上匹配，重叠部分在下面统一消解。
        candidates = []   # (fs, fe, repl, source)

        def _map_range(clean_start, clean_end):
            """clean_text 坐标 -> full_text 坐标；越界返回 None。"""
            if clean_start >= len(clean_to_full) or clean_end - 1 >= len(clean_to_full):
                return None
            return clean_to_full[clean_start], clean_to_full[clean_end - 1] + 1

        # 1. 投标人称谓：逐词扫描（不能用合并交替正则）
        # 合并交替正则在每个位置只产出**一个**候选（先列先试），短词先命中后
        # 长词候选根本不会生成，后面的全局消解无从选起。逐词扫描把每个词的
        # 匹配都收进候选池，交给 select_non_overlapping 做全局最优选择。
        if self.replace_map:
            for word, repl in self.replace_map.items():
                if word.startswith("投标人"):
                    pat = re.compile(r'(?<![本])' + re.escape(word) + r'(?![a-zA-Z0-9])')
                else:
                    pat = re.compile(build_word_pattern(word))
                for m in pat.finditer(clean_text):
                    rng = _map_range(m.start(), m.end())
                    if rng:
                        candidates.append((rng[0], rng[1], repl or '', 'bidder'))

        # 2. 多字祈使词：同样逐词扫描
        if self.multi_imperative_map:
            for word, repl in self.multi_imperative_map.items():
                if not repl:
                    continue
                pat = re.compile(build_word_pattern(word))
                for m in pat.finditer(clean_text):
                    rng = _map_range(m.start(), m.end())
                    if not rng:
                        continue
                    fs, fe = rng
                    if self.is_multi_exception(full_text, fs, fe, word):
                        continue
                    candidates.append((fs, fe, repl, 'multi'))

        # 3. single_imperative_regex: 单字祈使词
        if self.single_imperative_regex:
            for m in self.single_imperative_regex.finditer(clean_text):
                rng = _map_range(m.start(), m.end())
                if not rng:
                    continue
                fs, fe = rng
                word = m.group(0)
                if self.is_part_of_exception(full_text, fs, fe, word):
                    continue
                repl = self.single_replace_map.get(word)
                if repl:
                    candidates.append((fs, fe, repl, 'single'))

        # 丢掉「替换结果与原文本一致」的空操作
        candidates = [c for c in candidates if c[2] != full_text[c[0]:c[1]]]
        if not candidates:
            return False

        # 重叠消解：全局最大覆盖的区间选择（common.select_non_overlapping）。
        # 旧贪心（长匹配优先、同长按起始位置）对同长重叠（如称谓词「投标人需」
        # 与多字词「需要提供」）会错杀右侧规则，产生「本投标人要提供…」这类残留。
        # 另注意：交替正则必须长词在前（上面构建处已排序），否则短词在正则层面
        # 先命中，根本产生不了长候选，消解无从谈起。
        from common import select_non_overlapping
        kept = select_non_overlapping(candidates)

        # 按原始坐标一次性重建，绝不在已修改的字符串上二次切片。
        kept.sort(key=lambda x: x[0])
        pieces = []
        pos = 0
        for fs, fe, repl, src in kept:
            pieces.append(full_text[pos:fs])
            pieces.append(repl)
            pos = fe
        pieces.append(full_text[pos:])
        result = ''.join(pieces).replace('将将', '将把')

        # 按原始字符数比例将 result 分配回各个 run
        total_orig = len(full_text)
        total_result = len(result)

        if total_orig == 0:
            return False

        new_run_texts = []
        result_pos = 0
        cum_orig = 0

        if len(run_texts_orig) == 1:
            new_run_texts.append(result)
        else:
            for i, orig_text in enumerate(run_texts_orig[:-1]):
                cum_orig += len(orig_text)
                target_end = int(total_result * cum_orig / total_orig)
                target_end = max(result_pos, min(target_end, total_result))
                new_text = result[result_pos:target_end]
                new_run_texts.append(new_text)
                result_pos = target_end
            new_run_texts.append(result[result_pos:])

        # 写回 run 文本
        modified = False
        for i, run in enumerate(runs):
            if run.text != new_run_texts[i]:
                run.text = new_run_texts[i]
                modified = True

        return modified
    
    def convert_mood(self, input_file, output_file=None):
        """
        祈使语气转换
        :param input_file: 输入文件
        :param output_file: 输出文件（如果为None则覆盖原文件）
        :return: (success, actual_output_file, message)
        """
        if output_file is None:
            output_file = input_file
        
        try:
            doc = Document(input_file)
        except Exception as e:
            return False, f"加载文档失败: {e}"
        
        modified_count = 0
        para_count = 0
        
        for para in doc.paragraphs:
            para_count += 1
            # 跳过标记为 keepOriginal 的段落（copy_chapter 模式的第一份副本）
            if self._is_keep_original_paragraph(para._element):
                continue
            # 跳过标题段落（标题中的"投标人"不应转换）
            if self.is_heading_paragraph(para._element, doc):
                continue
            if self.process_paragraph_mood(para):
                modified_count += 1
        
        for table in doc.tables:
            for row in table.rows:
                for cell in row.cells:
                    for para in cell.paragraphs:
                        para_count += 1
                        if self._is_keep_original_paragraph(para._element):
                            continue
                        # 跳过标题段落（表格内通常无标题，但保持一致）
                        if self.is_heading_paragraph(para._element, doc):
                            continue
                        if self.process_paragraph_mood(para):
                            modified_count += 1
        
        # 使用重试机制保存文档
        success, actual_file, msg = self.save_with_retry(doc, output_file)
        if success:
            return True, f"语气转换完成！处理段落: {para_count}, 修改: {modified_count}。{msg}"
        else:
            return False, msg
    
    def ensure_style_exists(self, doc, style_name):
        """确保文档中存在指定样式"""
        try:
            doc.styles[style_name]
        except KeyError:
            style = doc.styles.add_style(style_name, WD_STYLE_TYPE.PARAGRAPH)
            style.base_style = doc.styles['Normal']
    
    def get_style_id(self, elem):
        """获取段落元素的样式ID"""
        pPr = elem.find(qn('w:pPr'))
        if pPr is None:
            return None
        pStyle = pPr.find(qn('w:pStyle'))
        if pStyle is None:
            return None
        return pStyle.get(qn('w:val'))
    
    def is_plain_paragraph(self, elem):
        """判断是否为无样式的普通正文段落"""
        if not hasattr(elem, 'tag'):
            return False
        if elem.tag != qn('w:p'):
            return False
        pPr = elem.find(qn('w:pPr'))
        if pPr is None:
            return True
        pStyle = pPr.find(qn('w:pStyle'))
        return pStyle is None
    
    def contains_image(self, elem):
        """检查段落是否包含图片"""
        if not hasattr(elem, 'tag'):
            return False
        if elem.tag != qn('w:p'):
            return False
        blips = elem.findall('.//' + qn('a:blip'))
        return len(blips) > 0
    
    def is_table_elem(self, elem):
        """判断是否为表格"""
        if not hasattr(elem, 'tag'):
            return False
        return elem.tag == qn('w:tbl')
    
    def create_answer_paragraph_element(self, doc, answer_text, answer_style):
        """创建应答句段落XML元素"""
        temp_para = doc.add_paragraph(answer_text)
        temp_para.style = answer_style
        para_elem = deepcopy(temp_para._element)
        temp_para._element.getparent().remove(temp_para._element)
        return para_elem
    
    def is_heading_paragraph(self, elem, doc=None):
        """判断段落是否为标题（通过大纲级别 + 样式名/ID判断）
        
        支持标准 Heading 1-9 样式、自定义"标题"样式（如 BN_标题0），
        以及具有大纲级别的段落。
        
        兼容两种调用场景：
        - python-docx Paragraph 对象：.style 返回 Style 对象，有 .name 属性
        - lxml/CT_P XML 元素：.style 返回样式 ID 字符串（如 '1', 'a3', 'BN0'）
        """
        if self.get_outline_level(elem, doc) > 0:
            return True
        
        if hasattr(elem, 'style') and elem.style:
            s = elem.style
            if isinstance(s, str):
                # XML元素 (CT_P等)：.style 返回样式ID字符串
                style_id = s
                # 检查是否为内置标题样式ID (1-9)
                if style_id in HEADING_STYLE_IDS:
                    return True
                # 尝试通过doc解析样式名称，识别自定义标题样式
                if doc is not None:
                    try:
                        style_obj = doc.styles[style_id]
                        style_name = style_obj.name
                        if style_name in HEADING_STYLES:
                            return True
                        if '标题' in style_name or style_name.startswith('Heading'):
                            return True
                    except (KeyError, AttributeError):
                        pass
            elif hasattr(s, 'name'):
                # Paragraph对象：.style 返回Style对象
                style_name = s.name
                if style_name in HEADING_STYLES:
                    return True
                if '标题' in style_name or style_name.startswith('Heading'):
                    return True
        
        return False
    
    def insert_response_after_headings(self, input_file, output_file=None, 
                                       answer_text=None, answer_style=None,
                                       mode='before_heading',
                                       answer_source_style=None,
                                       answer_copy_style=None,
                                       table_answer_style=None,
                                       list_method='bullet',
                                       list_style='Body Text',
                                       list_answer_method='bullet',
                                       list_answer_style='Body Text',
                                       list_answer_bullet='● ',
                                       enable_image_style=False,
                                       image_style_override=None):
        """
        在章节或段落前后插入应答句（改进版：使用大纲级别识别标题）
        :param input_file: 输入文件
        :param output_file: 输出文件（如果为None则覆盖原文件）
        :param answer_text: 应答文本
        :param answer_style: 应答样式
        :param mode: 插入模式
            - 'before_heading': 章节前插入（默认，原有逻辑）
            - 'after_heading': 章节末插入（在章节正文最后一段后插入）
            - 'copy_chapter': 复制章节内容（未来扩展）
            - 'before_paragraph': 逐段前应答（未来扩展）
            - 'after_paragraph': 逐段后应答（未来扩展）
        :return: 是否成功，消息
        """
        if output_file is None:
            output_file = input_file
        if answer_text is None:
            answer_text = ANSWER_TEXT
        if answer_style is None:
            answer_style = ANSWER_STYLE
        
        try:
            doc = Document(input_file)
        except Exception as e:
            return False, f"加载文档失败: {e}"
        
        self.ensure_style_exists(doc, answer_style)
        
        # 预创建应答段落模板
        temp_para = doc.add_paragraph(answer_text)
        temp_para.style = answer_style
        answer_template = deepcopy(temp_para._element)
        temp_para._element.getparent().remove(temp_para._element)
        
        body = doc.element.body
        children = list(body)
        new_children = []
        insert_count = 0
        total_heading_count = 0
        para_index = 0
        i = 0
        
        # 根据模式选择不同的处理逻辑
        if mode == 'before_heading':
            # 原有逻辑：标题前插入（下一个不是标题时插入）
            insert_count, total_heading_count = self._insert_before_headings(
                children, new_children, answer_template, doc
            )
        elif mode == 'after_heading':
            # 新需求：章节后插入（在章节正文最后一段后插入）
            insert_count, total_heading_count = self._insert_after_headings(
                children, new_children, answer_template, doc
            )
        elif mode == 'copy_chapter':
            # 复制章节插入（在应答句后复制章节内容）
            insert_count, total_heading_count = self._insert_with_copy_chapter(
                children, new_children, answer_template, doc
            )
        elif mode == 'before_paragraph':
            # 逐段前应答（在非标题段落前插入应答句）
            insert_count, total_heading_count = self._insert_before_paragraphs(
                children, new_children, answer_template, doc
            )
        elif mode == 'after_paragraph':
            # 逐段后应答（在非标题段落后插入应答句）
            insert_count, total_heading_count = self._insert_after_paragraphs(
                children, new_children, answer_template, doc
            )
        else:
            return False, output_file, f"不支持的插入模式: {mode}"
        
        # 清空并重组body
        for child in list(body):
            body.remove(child)
        for elem in new_children:
            body.append(elem)
        
        # 使用重试机制保存文档
        success, actual_file, msg = self.save_with_retry(doc, output_file)
        if success:
            return True, actual_file, f"已插入 {insert_count} 个应答句，共发现标题 {total_heading_count} 个。{msg}"
        else:
            return False, output_file, msg
    
    def _insert_before_headings(self, children, new_children, answer_template, doc):
        """
        在章节前插入应答句（原有逻辑）
        判断条件：如果标题后下一个元素不是标题，则在该标题前插入
        :return: (insert_count, total_heading_count)
        """
        insert_count = 0
        total_heading_count = 0
        i = 0
        
        while i < len(children):
            child = children[i]
            
            # 安全检查
            if not hasattr(child, 'tag'):
                i += 1
                continue
            
            new_children.append(child)
            
            # 检查是否为标题
            if child.tag == qn('w:p') and self.is_heading_paragraph(child, doc):
                total_heading_count += 1
                
                # 检查下一个元素
                if i + 1 < len(children):
                    next_elem = children[i + 1]
                    
                    if hasattr(next_elem, 'tag'):
                        # 如果下一个不是标题，则插入应答句
                        if not self.is_heading_paragraph(next_elem, doc):
                            answer_elem = deepcopy(answer_template)
                            new_children.append(answer_elem)
                            insert_count += 1
            
            i += 1
        
        return insert_count, total_heading_count
    
    def _insert_after_headings(self, children, new_children, answer_template, doc):
        """
        在章节末插入应答句（需求2：章节后插入）
        判断条件：如果标题前是正文段落（不是标题），就在这个正文后插入应答句
        特殊情况：
        - 全文档第一个标题前不插入（因为前面没有章节）
        - 两个标题之间不插入
        - 文章最后一段如果是正文，在其后插入
        :return: (insert_count, total_heading_count)
        """
        insert_count = 0
        total_heading_count = 0
        has_started_chapter = False
        
        # 第一步：遍历所有元素，添加元素并统计标题
        for i, child in enumerate(children):
            # 安全检查
            if not hasattr(child, 'tag'):
                new_children.append(child)
                continue
            
            # 统计标题数量
            if child.tag == qn('w:p') and self.is_heading_paragraph(child, doc):
                total_heading_count += 1
                has_started_chapter = True
            
            # 添加当前元素
            new_children.append(child)
            
            # 第二步：判断是否需要在当前元素后插入应答句
            # 条件：当前不是标题 + 下一个元素是标题
            if i + 1 < len(children):
                next_elem = children[i + 1]
                
                # 检查下一个元素是否为标题
                if hasattr(next_elem, 'tag') and next_elem.tag == qn('w:p'):
                    if has_started_chapter and self.is_heading_paragraph(next_elem, doc):
                        # 下一个是标题，检查当前元素是否不是标题
                        is_not_heading = True
                        
                        # 检查当前是否为标题
                        if hasattr(child, 'tag') and child.tag == qn('w:p'):
                            if self.is_heading_paragraph(child, doc):
                                is_not_heading = False
                        
                        # 如果当前不是标题（可以是正文、表格、图片等），则在其后插入应答句
                        if is_not_heading:
                            answer_elem = deepcopy(answer_template)
                            new_children.append(answer_elem)
                            insert_count += 1
            else:
                # 当前是最后一个元素
                # 如果当前不是标题，在其后插入应答句
                is_not_heading = True
                if hasattr(child, 'tag') and child.tag == qn('w:p'):
                    if self.is_heading_paragraph(child, doc):
                        is_not_heading = False
                
                if has_started_chapter and is_not_heading:
                    answer_elem = deepcopy(answer_template)
                    new_children.append(answer_elem)
                    insert_count += 1
        
        return insert_count, total_heading_count
    
    def _insert_with_copy_chapter(self, children, new_children, answer_template, doc,
                                   answer_source_style=None,
                                   answer_copy_style=None,
                                   table_answer_style=None,
                                   list_method='bullet',
                                   list_style='Body Text',
                                   list_answer_method='bullet',
                                   list_answer_style='Body Text',
                                   list_answer_bullet='● ',
                                   enable_image_style=False,
                                   image_style_override=None,
                                   enable_list_style=True):
        """
        原文+应答句+应答原文（需求3：copy_chapter）
        最终效果：标题 → 提示语 → 原文（未转换，标记为 keepOriginal）→ 应答句 → 原文（语气转换后）
        注意：此模式在 full_convert 中会调换流水线顺序（先插入应答句，后语气转换），
              因此原始正文在插入应答句时仍是未转换状态，加上 keepOriginal 标记后会被跳过。
        
        增强功能：
        - answer_source_style: 原文（第一份副本）的样式
        - answer_copy_style: 应答原文（第二份副本）的样式
        - table_answer_style: 表格应答原文样式
        - list_method/list_style: 原文列表段落处理
        - list_answer_method/list_answer_style/list_answer_bullet: 应答原文列表段落处理
        - enable_image_style/image_style_override: 图片兜底样式
        :return: (insert_count, total_heading_count)
        """
        from copy import deepcopy as deep_copy

        insert_count = 0
        total_heading_count = 0
        bookmark_id = 0  # 书签 ID 计数器

        # [2026-10-11] 第3区成为副本样式的唯一权威（原 source_template / copy_template
        # 统一模板已删除，answer_source_style / answer_copy_style 参数仅保留兼容签名）：
        # - 原文副本：deep_copy 转换后的段落，保留第3区「原文目标样式」列映射结果；
        # - 应答原文副本：deep_copy 后查第3区「应答目标样式」（answer_ 键）改样式；
        # - 列表/表格/图片兜底仅在「未映射」或对应 skip 复选框勾选时生效。
        # ⚠️ 计划一律**按元素对象键控**，绝不用「出现顺序计数」：
        # 模板清空后残留一个空段落、提示语插入也会新增元素，任何位置计数都会整体错位
        # （实测踩坑：图片段落被误判为「未映射」而错误套上图片兜底）。
        # 元素对象作键 = 与真实元素一一对应，且 dict 键持强引用，lxml 代理身份稳定。
        _para_plans_by_elem = getattr(self, '_region3_para_plans', {})
        _tbl_plans_by_elem = getattr(self, '_region3_tbl_plans', {})
        _r3_skip_image = getattr(self, '_r3_skip_image', True)
        _r3_skip_table = getattr(self, '_r3_skip_table', True)

        def _para_plan_of(elem):
            """取顶层段落的第3区计划；未记录（模板残留 / 新增元素）→ (False, None)。"""
            plan = _para_plans_by_elem.get(elem)
            if not plan:
                return False, None
            return bool(plan.get('mapped')), plan.get('answer')

        def _elem_has_img(elem):
            return (elem.find('.//' + qn('w:drawing')) is not None or
                    elem.find('.//' + qn('w:pict')) is not None or
                    elem.find('.//' + qn('pic:pic')) is not None or
                    elem.find('.//' + qn('wp:inline')) is not None or
                    elem.find('.//' + qn('wp:anchor')) is not None)

        def _table_answer_copy(orig_tbl, tbl_plans):
            """生成表格的应答原文副本：第3区逐单元格优先，未映射才落表格应答兜底。

            tbl_plans = 转换阶段记录的本表格逐段计划 {w:p元素: {'mapped','answer'}}
            （已按元素对象键控，直接查表即可，不依赖任何顺序假设）。
            """
            source_elem = deep_copy(orig_tbl)
            tbl_plans = tbl_plans if isinstance(tbl_plans, dict) else {}
            if _r3_skip_table:
                # 历史行为（「不配置表格样式」勾选）：统一表格应答目标样式
                tbl_style_id = (self.get_style_id_by_name(doc, table_answer_style)
                                if table_answer_style else None)
                if tbl_style_id:
                    for p_elem in source_elem.iter(qn('w:p')):
                        _apply_paragraph_style(p_elem, tbl_style_id)
            else:
                fallback_sid = (self.get_style_id_by_name(doc, table_answer_style)
                                if table_answer_style else None)
                for orig_p, new_p in zip(orig_tbl.iter(qn('w:p')),
                                         source_elem.iter(qn('w:p'))):
                    plan = tbl_plans.get(orig_p)
                    if plan is not None:
                        if plan.get('answer'):
                            sid = self.get_style_id_by_name(doc, plan['answer'])
                            if sid:
                                _apply_paragraph_style(new_p, sid)
                                continue
                        if plan.get('mapped'):
                            continue  # 已映射：保持第3区映射后的样式
                    if fallback_sid:
                        _apply_paragraph_style(new_p, fallback_sid)
            return source_elem
        
        def is_heading(elem):
            """判断元素是否为标题段落"""
            if not hasattr(elem, 'tag'):
                return False
            if elem.tag != qn('w:p'):
                return False
            return self.is_heading_paragraph(elem, doc)
        
        def remove_keep_original_from_element(elem):
            """移除元素中的 keepOriginal 书签标记"""
            if not hasattr(elem, 'tag') or elem.tag != qn('w:p'):
                return
            bookmark_ids = set()
            starts_to_remove = []
            ends_to_remove = []
            for child in elem:
                if child.tag == qn('w:bookmarkStart'):
                    if child.get(qn('w:name')) == '_keepOriginal_':
                        bookmark_ids.add(child.get(qn('w:id')))
                        starts_to_remove.append(child)
                elif child.tag == qn('w:bookmarkEnd'):
                    if child.get(qn('w:id')) in bookmark_ids:
                        ends_to_remove.append(child)
            for start in starts_to_remove:
                elem.remove(start)
            for end in ends_to_remove:
                elem.remove(end)
        
        def _apply_paragraph_style(elem, style_id):
            """将段落样式ID写入段落的 pStyle，保留已有 numPr/numId 等编号信息。"""
            if not hasattr(elem, 'tag') or elem.tag != qn('w:p') or not style_id:
                return
            pPr = elem.find(qn('w:pPr'))
            if pPr is None:
                pPr = OxmlElement('w:pPr')
                elem.insert(0, pPr)
            pStyle = pPr.find(qn('w:pStyle'))
            if pStyle is None:
                pStyle = OxmlElement('w:pStyle')
                pPr.append(pStyle)
            pStyle.set(qn('w:val'), style_id)
        
        # 当前章节标题索引，None 表示尚未进入任何章节
        current_chapter_heading = None
        # 章节内容缓冲区：保存当前章节内的非提示语元素，用于生成第二份副本
        chapter_buffer = []
        # [2026-10-11] 与 chapter_buffer 对齐的第3区计划：
        #   段落 → (mapped, answer_target)；表格 → ('__table__', 表格序号)；其他 → None
        chapter_plans = []

        i = 0
        while i < len(children):
            child = children[i]

            # 安全检查：非 XML 元素直接输出
            if not hasattr(child, 'tag'):
                new_children.append(child)
                i += 1
                continue

            # [2026-10-11] 顶层段落/表格的第3区计划：按元素对象查表。
            # 提示语段落是插入应答句阶段新加的，不在转换阶段记录的计划内。
            _child_plan = None
            if child.tag == qn('w:p'):
                if not self._is_hint_paragraph(child):
                    _child_plan = _para_plan_of(child)
            elif child.tag == qn('w:tbl'):
                _child_plan = ('__table__', _tbl_plans_by_elem.get(child))
            
            # 遇到标题：先刷新前一个章节，再输出当前标题
            if is_heading(child):
                # 刷新前一个章节的内容
                if current_chapter_heading is not None and chapter_buffer:
                    # 检查是否有非提示语内容
                    has_real_content = any(not self._is_hint_paragraph(elem) for elem in chapter_buffer)
                    if has_real_content:
                        # 插入应答句
                        answer_elem = deep_copy(answer_template)
                        new_children.append(answer_elem)
                        insert_count += 1

                        # 复制应答原文副本（第3区「应答目标样式」列决定样式），跳过提示语
                        for _bi, elem in enumerate(chapter_buffer):
                            if self._is_hint_paragraph(elem):
                                continue
                            _plan = chapter_plans[_bi] if _bi < len(chapter_plans) else None
                            # 表格元素：deep_copy + 第3区逐单元格优先 / 表格应答兜底
                            if elem.tag == qn('w:tbl'):
                                _tplans = (_plan[1] if (isinstance(_plan, tuple)
                                                        and _plan[0] == '__table__') else None)
                                new_children.append(_table_answer_copy(elem, _tplans))
                                continue
                            _mapped, _ans = (_plan if isinstance(_plan, tuple) else (False, None))
                            # 列表段落：deep_copy 保留列表结构
                            if DocumentConverter._elem_has_numbering(elem, doc):
                                source_elem = deep_copy(elem)
                                remove_keep_original_from_element(source_elem)
                                if _mapped:
                                    # 已映射：应答列有配置则改样式，否则保持第3区映射结果
                                    if _ans:
                                        _sid = self.get_style_id_by_name(doc, _ans)
                                        if _sid:
                                            _apply_paragraph_style(source_elem, _sid)
                                elif list_answer_method == 'style' and list_answer_style:
                                    # 未映射：走列表应答兜底
                                    list_sid = self.get_style_id_by_name(doc, list_answer_style)
                                    if list_sid:
                                        _apply_paragraph_style(source_elem, list_sid)
                                new_children.append(source_elem)
                            else:
                                # 普通段落 / OLE占位：deep_copy + 第3区应答列；
                                # 图片兜底仅在未映射或勾选「不配置图片样式」时生效
                                is_ole_placeholder = self._is_ole_placeholder_paragraph(elem)
                                source_elem = deep_copy(elem)
                                remove_keep_original_from_element(source_elem)
                                if is_ole_placeholder and enable_image_style and image_style_override and (
                                        _r3_skip_image or not _mapped):
                                    img_sid = self.get_style_id_by_name(doc, image_style_override)
                                    if img_sid:
                                        _apply_paragraph_style(source_elem, img_sid)
                                else:
                                    if _ans:
                                        _sid = self.get_style_id_by_name(doc, _ans)
                                        if _sid:
                                            _apply_paragraph_style(source_elem, _sid)
                                    if enable_image_style and image_style_override and (
                                            _r3_skip_image or not _mapped):
                                        if _elem_has_img(elem):
                                            img_sid = self.get_style_id_by_name(doc, image_style_override)
                                            if img_sid:
                                                _apply_paragraph_style(source_elem, img_sid)
                                new_children.append(source_elem)

                chapter_buffer.clear()
                chapter_plans.clear()
                new_children.append(child)
                current_chapter_heading = i
                total_heading_count += 1
                i += 1
                continue
            
            # 非标题元素
            if current_chapter_heading is not None:
                # 在章节内：提示语直接输出，其他内容标记为 keepOriginal 后输出，并加入缓冲区
                if self._is_hint_paragraph(child):
                    new_children.append(child)
                else:
                    _mapped, _ans = (_child_plan if isinstance(_child_plan, tuple) else (False, None))
                    # [2026-10-11] 原文副本：deep_copy 保留第3区映射结果，不再套统一模板
                    if child.tag == qn('w:p'):
                        _pStyle_val = None
                        child_pPr = child.find(qn('w:pPr'))
                        if child_pPr is not None:
                            _pStyle_elem = child_pPr.find(qn('w:pStyle'))
                            if _pStyle_elem is not None:
                                _pStyle_val = _pStyle_elem.get(qn('w:val'))

                        # 标题段落（包括带编号的标题）不视为列表段落
                        if _pStyle_val and self.is_heading_paragraph(child, doc):
                            _is_list_para = False
                        else:
                            _is_list_para = DocumentConverter._elem_has_numbering(child, doc)
                            if not _is_list_para:
                                if _pStyle_val and ('列表段落' in _pStyle_val):
                                    _is_list_para = True
                                if not _is_list_para:
                                    if _pStyle_val and list_method == 'style' and list_style:
                                        _list_sid = self.get_style_id_by_name(doc, list_style)
                                        if _list_sid and _pStyle_val == _list_sid:
                                            _is_list_para = True

                        source_elem = deep_copy(child)
                        bookmark_start = OxmlElement('w:bookmarkStart')
                        bookmark_start.set(qn('w:id'), str(bookmark_id))
                        bookmark_start.set(qn('w:name'), '_keepOriginal_')
                        source_elem.insert(0, bookmark_start)
                        bookmark_end = OxmlElement('w:bookmarkEnd')
                        bookmark_end.set(qn('w:id'), str(bookmark_id))
                        source_elem.append(bookmark_end)
                        bookmark_id += 1

                        if _is_list_para and enable_list_style:
                            # 列表段落：已映射则保留第3区映射结果（兜底不介入）；
                            # 未映射才应用列表兜底样式
                            if (not _mapped) and list_method == 'style' and list_style:
                                list_sid = self.get_style_id_by_name(doc, list_style)
                                if list_sid:
                                    _apply_paragraph_style(source_elem, list_sid)
                                try:
                                    _style_xml2 = doc.styles[list_style]._element.xml
                                    if not ('<w:numPr>' in _style_xml2 or '<w:numPr ' in _style_xml2):
                                        self.remove_auto_numbering(source_elem)
                                except Exception:
                                    pass
                        elif not _is_list_para:
                            # OLE占位段落：图片兜底降级（未映射或勾选「不配置图片样式」才覆盖）
                            is_ole_ph = self._is_ole_placeholder_paragraph(child)
                            if is_ole_ph and enable_image_style and image_style_override and (
                                    _r3_skip_image or not _mapped):
                                img_sid = self.get_style_id_by_name(doc, image_style_override)
                                if img_sid:
                                    _apply_paragraph_style(source_elem, img_sid)

                        # 图片段落：同上降级规则（已映射且未勾选 skip → 保留第3区映射结果）
                        if enable_image_style and image_style_override and (
                                _r3_skip_image or not _mapped):
                            if _elem_has_img(child):
                                img_sid = self.get_style_id_by_name(doc, image_style_override)
                                if img_sid:
                                    _apply_paragraph_style(source_elem, img_sid)

                        new_children.append(source_elem)
                        chapter_buffer.append(source_elem)
                        chapter_plans.append(_child_plan)
                    else:
                        # 表格等非段落元素：需要给原文副本的表格添加 keepOriginal 保护，
                        # 避免语气转换时把表格中的"投标人"转为"本投标人"
                        if child.tag == qn('w:tbl'):
                            source_elem = deepcopy(child)
                            bookmark_id = self._add_keep_original_to_table(source_elem, bookmark_id)
                            new_children.append(source_elem)
                            chapter_buffer.append(child)  # 保留原始引用，供应答副本使用
                        else:
                            new_children.append(child)
                            chapter_buffer.append(child)
                        chapter_plans.append(_child_plan)
            else:
                # 不在任何章节内（文档开头无标题），直接输出
                new_children.append(child)
            
            i += 1
        
        # 处理最后一个章节
        if current_chapter_heading is not None and chapter_buffer:
            has_real_content = any(not self._is_hint_paragraph(elem) for elem in chapter_buffer)
            if has_real_content:
                # 插入应答句
                answer_elem = deep_copy(answer_template)
                new_children.append(answer_elem)
                insert_count += 1

                # 复制第二份副本（应答原文，第3区「应答目标样式」列决定样式），跳过提示语
                # [2026-10-11] 与章节中段的刷新逻辑保持一致（deep_copy 保留结构与编号）。
                for _bi, elem in enumerate(chapter_buffer):
                    if self._is_hint_paragraph(elem):
                        continue
                    _plan = chapter_plans[_bi] if _bi < len(chapter_plans) else None
                    if elem.tag == qn('w:tbl'):
                        _tplans = (_plan[1] if (isinstance(_plan, tuple)
                                                and _plan[0] == '__table__') else None)
                        new_children.append(_table_answer_copy(elem, _tplans))
                        continue
                    _mapped, _ans = (_plan if isinstance(_plan, tuple) else (False, None))
                    if DocumentConverter._elem_has_numbering(elem, doc):
                        # 列表段落：deep_copy 保留列表结构；已映射则不用兜底
                        source_elem = deep_copy(elem)
                        remove_keep_original_from_element(source_elem)
                        if _mapped:
                            if _ans:
                                _sid = self.get_style_id_by_name(doc, _ans)
                                if _sid:
                                    _apply_paragraph_style(source_elem, _sid)
                        elif list_answer_method == 'style' and list_answer_style:
                            list_sid = self.get_style_id_by_name(doc, list_answer_style)
                            if list_sid:
                                _apply_paragraph_style(source_elem, list_sid)
                        new_children.append(source_elem)
                    else:
                        # 普通段落 / OLE占位：deep_copy + 第3区应答列；
                        # 图片兜底仅在未映射或勾选「不配置图片样式」时生效
                        is_ole_placeholder = self._is_ole_placeholder_paragraph(elem)
                        source_elem = deep_copy(elem)
                        remove_keep_original_from_element(source_elem)
                        if is_ole_placeholder and enable_image_style and image_style_override and (
                                _r3_skip_image or not _mapped):
                            img_sid = self.get_style_id_by_name(doc, image_style_override)
                            if img_sid:
                                _apply_paragraph_style(source_elem, img_sid)
                        else:
                            if _ans:
                                _sid = self.get_style_id_by_name(doc, _ans)
                                if _sid:
                                    _apply_paragraph_style(source_elem, _sid)
                            if enable_image_style and image_style_override and (
                                    _r3_skip_image or not _mapped):
                                if _elem_has_img(elem):
                                    img_sid = self.get_style_id_by_name(doc, image_style_override)
                                    if img_sid:
                                        _apply_paragraph_style(source_elem, img_sid)
                        new_children.append(source_elem)

        return insert_count, total_heading_count
    
    def _insert_before_paragraphs(self, children, new_children, answer_template, doc):
        """
        逐段前应答（需求4）- 改进版：支持语义段落分组
        逻辑：
        1. 将连续的语义相关段落分组（短句、引号上下文、列表）
        2. 在每个语义单元前插入一个应答句
        :return: (insert_count, total_heading_count)
        """
        from copy import deepcopy as deep_copy
        
        insert_count = 0
        total_heading_count = 0
        
        # 第一步：将元素分组为语义单元
        semantic_groups = self._group_semantic_units(children, doc)
        
        # 第二步：遍历每个语义单元，在单元前插入应答句
        for group in semantic_groups:
            if not group:
                continue
            
            first_elem = group[0]
            
            # 统计标题数量
            if hasattr(first_elem, 'tag') and first_elem.tag == qn('w:p'):
                if self.is_heading_paragraph(first_elem, doc):
                    total_heading_count += len([e for e in group if hasattr(e, 'tag') and e.tag == qn('w:p') and self.is_heading_paragraph(e, doc)])
            
            # 判断是否为需要插入应答句的语义单元
            should_insert = self._should_insert_answer_for_group(group, doc)
            
            if should_insert:
                # 在语义单元前插入应答句
                answer_elem = deep_copy(answer_template)
                new_children.append(answer_elem)
                insert_count += 1
            
            # 添加语义单元中的所有元素
            for elem in group:
                new_children.append(elem)
        
        return insert_count, total_heading_count
    
    def _is_list_paragraph(self, elem):
        """判断段落是否是列表（有编号或项目符号）
        numId=0 表示无编号，应视为没有列表。
        """
        if not hasattr(elem, 'tag') or elem.tag != qn('w:p'):
            return False
        
        pPr = elem.find(qn('w:pPr'))
        if pPr is not None:
            # 检查是否有编号（numPr）
            numPr = pPr.find(qn('w:numPr'))
            if numPr is not None:
                numId = numPr.find(qn('w:numId'))
                if numId is not None:
                    val = numId.get(qn('w:val'))
                    if val == '0':
                        return False
                return True
        
        return False
    
    def _get_paragraph_text(self, elem):
        """
        获取段落的文本内容
        :param elem: 段落元素
        :return: 文本字符串
        """
        if not hasattr(elem, 'tag') or elem.tag != qn('w:p'):
            return ""
        
        text_elems = elem.findall('.//' + qn('w:t'))
        return ''.join([t.text for t in text_elems if t.text])
    
    def _ends_with_colon_or_quote(self, text):
        """
        判断文本是否以冒号或引号结尾（需要与下一段合并）
        :param text: 文本内容
        :return: True 如果需要合并
        """
        if not text:
            return False
        
        # 去除末尾空白
        text = text.rstrip()
        
        # 检查是否以冒号、冒号+引号结尾
        if text.endswith('：') or text.endswith(':'):
            return True
        if text.endswith('”') or text.endswith('"'):
            # 检查前面是否有冒号
            if len(text) > 1 and (text[-2] == '：' or text[-2] == ':'):
                return True
        
        return False
    
    def _is_short_paragraph(self, text, threshold=20):
        """
        判断是否为短段落
        :param text: 文本内容
        :param threshold: 字数阈值
        :return: True 如果是短段落
        """
        if not text:
            return True
        return len(text.strip()) < threshold
    
    def _is_manual_numbered_paragraph(self, text):
        """
        判断段落是否是手动编号（如"1、"、"2）"、"a."等）
        :param text: 段落文本
        :return: True 如果是手动编号段落
        """
        if not text:
            return False
        
        text = text.strip()
        
        # 匹配常见的中文编号格式
        import re
        patterns = [
            r'^\d+[、\.．]',      # 1、 或 1. 或 1．
            r'^\d+）',             # 1）
            r'^\d+\)',             # 1)
            r'^[（(]\d+[）)]',     # （1） 或 (1)
            r'^[一二三四五六七八九十]+[、\.．]',  # 一、 或 一.
            r'^[a-zA-Z][、\.．]',  # a. 或 A、
            r'^[a-zA-Z]）',        # a）
            r'^[a-zA-Z]\)',        # a)
        ]
        
        for pattern in patterns:
            if re.match(pattern, text):
                return True
        
        return False
    
    def _is_bullet_point_paragraph(self, text):
        """
        判断段落是否是项目符号列表（如●、■、◆等）
        :param text: 段落文本
        :return: True 如果是项目符号段落
        """
        if not text:
            return False
        
        text = text.strip()
        
        # 常见的项目符号
        bullet_symbols = ['●', '○', '■', '□', '◆', '◇', '▲', '△', '►', '▶', '•', '-', '*']
        
        for symbol in bullet_symbols:
            if text.startswith(symbol):
                return True
        
        return False
    
    def _is_empty_paragraph(self, text):
        """
        判断段落是否为空行
        :param text: 段落文本
        :return: True 如果是空行
        """
        if not text:
            return True
        return len(text.strip()) == 0
    
    def _group_semantic_units(self, children, doc):
        """
        将元素分组为语义单元
        规则：
        1. 标题单独成组
        2. 连续的列表项合并为一个组
        3. 以冒号/引号结尾的段落与下一段合并
        4. 连续的短段落合并为一个组
        :param children: 所有元素列表
        :param doc: 文档对象
        :return: 分组后的列表 [[elem1, elem2], [elem3], ...]
        """
        groups = []
        current_group = []
        
        for i, child in enumerate(children):
            if not hasattr(child, 'tag'):
                # 非段落元素（如表格），单独成组
                if current_group:
                    groups.append(current_group)
                    current_group = []
                groups.append([child])
                continue
            
            # 检查是否为标题
            is_heading = False
            if child.tag == qn('w:p') and self.is_heading_paragraph(child, doc):
                is_heading = True
            
            # 获取文本内容（提前获取，供后续判断使用）
            text = self._get_paragraph_text(child) if child.tag == qn('w:p') else ""
            
            # 检查是否为空行
            is_empty = False
            if child.tag == qn('w:p'):
                is_empty = self._is_empty_paragraph(text)
            
            # 如果是空行，跳过不处理
            if is_empty:
                continue
            
            # 检查是否为列表
            is_list = False
            if child.tag == qn('w:p'):
                is_list = self._is_list_paragraph(child)
            
            # 检查是否为手动编号段落
            is_manual_numbered = False
            if child.tag == qn('w:p'):
                is_manual_numbered = self._is_manual_numbered_paragraph(text)
            
            # 检查是否为项目符号段落
            is_bullet_point = False
            if child.tag == qn('w:p'):
                is_bullet_point = self._is_bullet_point_paragraph(text)
            
            # 决策逻辑
            if is_heading:
                # 标题：结束当前组，标题单独成组
                if current_group:
                    groups.append(current_group)
                    current_group = []
                groups.append([child])
            elif is_list or is_manual_numbered or is_bullet_point:
                # 列表项（包括自动列表、手动编号、项目符号）：如果前一个也是列表，则合并；否则新起一组
                should_merge = False
                
                if current_group:
                    # 检查前一段是否是列表/编号/项目符号
                    if (self._is_last_group_list(current_group, doc) or 
                        self._is_last_group_manual_numbered(current_group) or
                        self._is_last_group_bullet_point(current_group)):
                        should_merge = True
                    else:
                        # 检查前一段是否以冒号/引号结尾
                        prev_text = self._get_last_paragraph_text(current_group)
                        if self._ends_with_colon_or_quote(prev_text):
                            should_merge = True
                
                if should_merge:
                    current_group.append(child)
                else:
                    if current_group:
                        groups.append(current_group)
                    current_group = [child]
            elif self._ends_with_colon_or_quote(text):
                # 以冒号/引号结尾：与下一段合并
                current_group.append(child)
                # 标记需要与下一段合并（通过保持 current_group 不结束）
            elif self._is_short_paragraph(text) and current_group:
                # 短段落：尝试与前一段合并
                prev_text = self._get_last_paragraph_text(current_group)
                if self._is_short_paragraph(prev_text) or self._ends_with_colon_or_quote(prev_text):
                    # 前一段也是短句或以冒号结尾，合并
                    current_group.append(child)
                else:
                    # 否则新起一组
                    groups.append(current_group)
                    current_group = [child]
            else:
                # 普通段落：检查是否需要与前一段合并
                if current_group:
                    prev_text = self._get_last_paragraph_text(current_group)
                    prev_is_numbered_or_bullet = self._is_last_group_manual_numbered(current_group) or self._is_last_group_bullet_point(current_group)
                    
                    if self._ends_with_colon_or_quote(prev_text):
                        # 前一段以冒号结尾，合并
                        current_group.append(child)
                    elif prev_is_numbered_or_bullet:
                        # 前一段是手动编号或项目符号，当前普通段落是其内容，合并
                        current_group.append(child)
                    else:
                        # 否则新起一组
                        groups.append(current_group)
                        current_group = [child]
                else:
                    current_group = [child]
        
        # 处理最后一组
        if current_group:
            groups.append(current_group)
        
        return groups
    
    def _is_last_group_list(self, group, doc):
        """检查组中最后一个元素是否是列表"""
        if not group:
            return False
        last_elem = group[-1]
        if hasattr(last_elem, 'tag') and last_elem.tag == qn('w:p'):
            return self._is_list_paragraph(last_elem)
        return False
    
    def _is_last_group_manual_numbered(self, group):
        """检查组中最后一个元素是否是手动编号段落"""
        if not group:
            return False
        last_elem = group[-1]
        if hasattr(last_elem, 'tag') and last_elem.tag == qn('w:p'):
            text = self._get_paragraph_text(last_elem)
            return self._is_manual_numbered_paragraph(text)
        return False
    
    def _is_last_group_bullet_point(self, group):
        """检查组中最后一个元素是否是项目符号段落"""
        if not group:
            return False
        last_elem = group[-1]
        if hasattr(last_elem, 'tag') and last_elem.tag == qn('w:p'):
            text = self._get_paragraph_text(last_elem)
            return self._is_bullet_point_paragraph(text)
        return False
    
    def _get_last_paragraph_text(self, group):
        """获取组中最后一个段落的文本"""
        for elem in reversed(group):
            if hasattr(elem, 'tag') and elem.tag == qn('w:p'):
                return self._get_paragraph_text(elem)
        return ""
    
    def _should_insert_answer_for_group(self, group, doc):
        """
        判断是否应该为该语义单元插入应答句
        :param group: 语义单元（元素列表）
        :param doc: 文档对象
        :return: True 如果需要插入
        """
        if not group:
            return False
        
        first_elem = group[0]
        
        # 排除标题
        if hasattr(first_elem, 'tag') and first_elem.tag == qn('w:p'):
            if self.is_heading_paragraph(first_elem, doc):
                return False
        
        # 排除图片
        if hasattr(first_elem, 'tag') and first_elem.tag == qn('w:p'):
            if len(first_elem.findall('.//' + qn('a:blip'))) > 0:
                return False
        
        # 其他情况都插入（包括列表、普通段落等）
        return True
    
    def _insert_after_paragraphs(self, children, new_children, answer_template, doc):
        """
        逐段后应答（需求5）- 改进版：支持语义段落分组
        逻辑：
        1. 将连续的语义相关段落分组（短句、引号上下文、列表）
        2. 在每个语义单元后插入一个应答句
        :return: (insert_count, total_heading_count)
        """
        from copy import deepcopy as deep_copy
        
        insert_count = 0
        total_heading_count = 0
        
        # 第一步：将元素分组为语义单元
        semantic_groups = self._group_semantic_units(children, doc)
        
        # 第二步：遍历每个语义单元，在单元后插入应答句
        for group in semantic_groups:
            if not group:
                continue
            
            first_elem = group[0]
            
            # 统计标题数量
            if hasattr(first_elem, 'tag') and first_elem.tag == qn('w:p'):
                if self.is_heading_paragraph(first_elem, doc):
                    total_heading_count += len([e for e in group if hasattr(e, 'tag') and e.tag == qn('w:p') and self.is_heading_paragraph(e, doc)])
            
            # 先添加语义单元中的所有元素
            for elem in group:
                new_children.append(elem)
            
            # 判断是否为需要插入应答句的语义单元
            should_insert = self._should_insert_answer_for_group(group, doc)
            
            if should_insert:
                # 在语义单元后插入应答句
                answer_elem = deep_copy(answer_template)
                new_children.append(answer_elem)
                insert_count += 1
        
        return insert_count, total_heading_count
    
    def full_convert(self, source_file, template_file, output_file,
                     custom_style_map=None, do_mood=True,
                     answer_text=None, answer_style=None,
                     answer_source_style=None,
                     answer_copy_style=None,
                     table_answer_style=None,
                     list_bullet=None, do_answer_insertion=True,
                     answer_mode='before_heading',
                     do_hint_insertion=False, hint_type='text',
                     hint_text='招标文件原文', hint_image_path=None,
                     hint_style='Normal',
                     progress_callback=None, warning_callback=None,
                     source_styles_cache=None,
                     table_style_override=None, enable_table_style=False,
                     image_style_override=None, enable_image_style=False,
                     remove_chapter_label=False,
                     list_method='bullet', list_style='Body Text',
                     list_answer_method='bullet', list_answer_style='Body Text',
                     list_answer_bullet='● ',
                     enable_list_style=True,
                     clean_numbering_map=None,
                     skip_table_mapping=False,
                     skip_image_mapping=False,
                     skip_list_mapping=False):
        """
        完整转换流程：样式转换 -> 语气转换 -> 插入应答句
        [HIGH_VOLTAGE] 性能优化：合并为一次性流水线，避免多次加载/保存文档
        :param source_file: 源文件
        :param template_file: 模板文件
        :param output_file: 最终输出文件
        :param custom_style_map: 自定义样式映射
        :param do_mood: 是否进行语气转换
        :param answer_text: 应答文本
        :param answer_style: 应答样式
        :param list_bullet: 列表段落符号
        :param do_answer_insertion: 是否插入应答句
        :param answer_mode: 应答句插入模式
            - 'before_heading': 标题前插入（默认）
            - 'after_heading': 章节后插入（在章节正文最后一段后插入）
        :param progress_callback: 进度回调函数 callback(step, message)
        :param warning_callback: 警告回调函数 callback(message)
        :param source_styles_cache: 缓存的源文件样式列表（可选，避免重复分析）
        :param table_style_override: 表格样式覆盖（当enable_table_style=True时使用）
        :param enable_table_style: 是否启用表格样式覆盖
        :param image_style_override: 图片样式覆盖（当enable_image_style=True时使用）
        :param enable_image_style: 是否启用图片样式覆盖
        :param clean_numbering_map: 标题编号清理开关 {源样式名: 是否清理编号}（可选）
        :return: (success, actual_output_file, message)
        """
        import time
        start_time = time.time()
        
        # 固定7个步骤，确保进度条能正确填满
        if progress_callback:
            progress_callback(1, "正在进行转换...")
        
        # ========== [HIGH_VOLTAGE] 性能优化：一次性流水线处理 ==========
        # 原来：Load → StyleConv → Save → Load → MoodConv → Save → Load → AnswerInsert → Save
        # 现在：  Load → StyleConv → MoodConv → AnswerInsert → Save（一次加载，一次保存）
        
        # 特殊处理：copy_chapter 模式时，调换语气转换和应答句插入的顺序，
        # 使第一份副本保留原文（祈使语气），第二份副本完成语气转换。
        
        # 步骤1：样式转换（返回Document对象，不保存）
        # [2026-10-11] skip_table_mapping / skip_image_mapping 来自第3区
        # 「不配置表格样式 / 不配置图片样式」复选框（默认不勾选 = 逐样式映射优先）。
        # [2026-10-22] skip_list_mapping 同上：第3区「不配置列表段落样式」（默认不勾选）。
        doc = self._convert_styles_in_memory(source_file, template_file, custom_style_map, list_bullet,
                                              warning_callback, source_styles_cache,
                                              table_style_override, enable_table_style,
                                              image_style_override, enable_image_style,
                                              remove_chapter_label=remove_chapter_label,
                                              list_method=list_method,
                                              list_style=list_style,
                                              enable_list_style=enable_list_style,
                                              clean_numbering_map=clean_numbering_map,
                                              skip_table_mapping=skip_table_mapping,
                                              skip_image_mapping=skip_image_mapping,
                                              skip_list_mapping=skip_list_mapping)
        if doc is None:
            elapsed = time.time() - start_time
            return False, output_file, f"样式转换失败（耗时{elapsed:.1f}秒）"
        
        if progress_callback:
            progress_callback(2, "正在进行转换...")
        
        # ========== 章节提示语插入（在语气转换之前） ==========
        if do_hint_insertion:
            hint_result = self._insert_hint_in_memory(
                doc, hint_type, hint_text, hint_image_path, hint_style
            )
            if not hint_result:
                elapsed = time.time() - start_time
                return False, output_file, f"插入提示语失败（耗时{elapsed:.1f}秒）"
        
        actual_output_file = output_file
        
        # ========== 根据 answer_mode 决定流水线顺序 ==========
        if answer_mode == 'copy_chapter' and do_answer_insertion and do_mood:
            # ===== copy_chapter 模式专用流水线 =====
            # 步骤2-3：插入应答句（在语气转换之前，此时原文未转换）
            if progress_callback:
                progress_callback(3, "正在插入应答句（保留原文模式）...")
            insert_result = self._insert_response_in_memory(
                doc, answer_text, answer_style, mode=answer_mode,
                answer_source_style=answer_source_style,
                answer_copy_style=answer_copy_style,
                table_answer_style=table_answer_style,
                list_method=list_method,
                list_style=list_style,
                list_answer_method=list_answer_method,
                list_answer_style=list_answer_style,
                list_answer_bullet=list_answer_bullet,
                enable_image_style=enable_image_style,
                image_style_override=image_style_override,
                enable_list_style=enable_list_style
            )
            if not insert_result:
                elapsed = time.time() - start_time
                return False, output_file, f"插入应答句失败（耗时{elapsed:.1f}秒）"
            
            if progress_callback:
                progress_callback(4, "正在插入应答句...")
            
            # 步骤4-5：语气转换（跳过标记为 keepOriginal 的第一份副本段落）
            if progress_callback:
                progress_callback(5, "正在语气转换（跳过原文副本）...")
            mood_result = self._convert_mood_in_memory(doc)
            if not mood_result:
                elapsed = time.time() - start_time
                return False, output_file, f"语气转换失败（耗时{elapsed:.1f}秒）"
            
            if progress_callback:
                progress_callback(6, "正在转换...")
        
        else:
            # ===== 标准流水线（其他模式） =====
            # 步骤2-3：语气转换（直接在内存中的Document对象上操作）
            if do_mood:
                if progress_callback:
                    progress_callback(3, "正在进行转换...")
                mood_result = self._convert_mood_in_memory(doc)
                if not mood_result:
                    elapsed = time.time() - start_time
                    return False, output_file, f"语气转换失败（耗时{elapsed:.1f}秒）"
                if progress_callback:
                    progress_callback(4, "正在进行转换...")
            else:
                # 跳过语气转换，但仍然占用步骤3和4
                if progress_callback:
                    progress_callback(3, "正在进行转换...")
                    progress_callback(4, "正在进行转换...")
            
            # 步骤5-6：插入应答句（直接在内存中的Document对象上操作）
            if do_answer_insertion:
                if progress_callback:
                    progress_callback(5, "正在进行转换...")
                insert_result = self._insert_response_in_memory(
                    doc, answer_text, answer_style, mode=answer_mode,
                    answer_source_style=answer_source_style,
                    answer_copy_style=answer_copy_style,
                    table_answer_style=table_answer_style,
                    list_method=list_method,
                    list_style=list_style,
                    list_answer_method=list_answer_method,
                    list_answer_style=list_answer_style,
                    list_answer_bullet=list_answer_bullet,
                    enable_image_style=enable_image_style,
                    image_style_override=image_style_override,
                    enable_list_style=enable_list_style
                )
                if not insert_result:
                    elapsed = time.time() - start_time
                    return False, output_file, f"插入应答句失败（耗时{elapsed:.1f}秒）"
                
                if progress_callback:
                    progress_callback(6, "正在进行转换...")
            else:
                # 不插入应答句，但仍然占用步骤5和6
                if progress_callback:
                    progress_callback(5, "正在进行转换...")
                    progress_callback(6, "正在进行转换...")
        
        # 步骤7：保存文档（只保存一次！）
        if progress_callback:
            progress_callback(7, "正在保存...")
        
        success, actual_file, msg = self.save_with_retry(doc, output_file)
        elapsed = time.time() - start_time
        
        if success:
            return True, actual_file, f"转换成功完成！（耗时{elapsed:.1f}秒）"
        else:
            return False, output_file, f"保存失败: {msg}（耗时{elapsed:.1f}秒）"
    
    def _generate_unique_filename(self, output_file):
        """
        生成不重复的文件名：若原始文件名已存在，则追加 _HHMMSS 时间戳；
        若同一秒内仍有冲突，再追加三位序号（_001）。
        :param output_file: 原始输出文件路径
        :return: 可用的文件路径
        """
        import os

        if not os.path.exists(output_file):
            return output_file

        base, ext = os.path.splitext(output_file)
        # [2026-11-26] 统一北京时间：self.tzinfo 默认即为 UTC+8（见 __init__）。
        time_suffix = datetime.now(self.tzinfo).strftime("_%H%M%S")
        candidate = f"{base}{time_suffix}{ext}"

        if not os.path.exists(candidate):
            return candidate

        # 极端情况：同一秒内仍有冲突，追加序号
        for i in range(1, 1000):
            candidate = f"{base}{time_suffix}_{i:03d}{ext}"
            if not os.path.exists(candidate):
                return candidate

        # 兜底，理论上不会走到这里
        return output_file

    def save_with_retry(self, doc, output_file, max_retries=10):
        """
        智能保存文档：若目标文件已存在（重名），自动追加 _HHMMSS 时间戳；
        保存过程中如遇占用，也会自动生成新的备用文件名并重试。
        :param doc: Document对象
        :param output_file: 原始输出文件路径
        :param max_retries: 最大重试次数
        :return: (success, actual_output_file, message)
        """
        import os
        import time

        # 首次保存：若存在重名文件则生成带时间戳的备用文件名
        current_file = self._generate_unique_filename(output_file)
        if current_file != output_file:
            print(f"  检测到重名文件，使用备用文件名: {current_file}")

        for attempt in range(max_retries):
            try:
                doc.save(current_file)
                if current_file == output_file:
                    return True, current_file, f"文档已保存到 {current_file}"
                else:
                    return True, current_file, f"检测到重名，文档已保存到: {current_file}"
            except (PermissionError, OSError, IOError) as e:
                # 文件在保存过程中被占用（罕见情况）
                if attempt == 0:
                    print(f"  警告：保存文档失败（文件可能被占用）: {e}")

                # 生成新的文件名
                base, ext = os.path.splitext(output_file)
                # [2026-11-26] 统一北京时间：self.tzinfo 默认即为 UTC+8。
                time_suffix = datetime.now(self.tzinfo).strftime("_%H%M%S")
                current_file = f"{base}{time_suffix}{ext}"

                # 如果新文件名仍冲突，追加序号避免覆盖
                idx = 1
                while os.path.exists(current_file) and idx < 1000:
                    current_file = f"{base}{time_suffix}_{idx:03d}{ext}"
                    idx += 1

                print(f"  尝试备用文件名: {current_file}")

                # 稍等片刻再重试
                time.sleep(0.3)
            except Exception as e:
                # 其他异常直接返回失败
                return False, output_file, f"保存文档失败: {e}"

        # 重试次数用尽
        return False, output_file, f"无法保存文档，已尝试 {max_retries} 次"
    
    def _convert_styles_in_memory(self, source_file, template_file, custom_style_map=None, list_bullet=None,
                                   warning_callback=None, source_styles_cache=None,
                                   table_style_override=None, enable_table_style=False,
                                   image_style_override=None, enable_image_style=False,
                                   remove_chapter_label=False,
                                   list_method='bullet', list_style='Body Text',
                                   enable_list_style=True,
                                   clean_numbering_map=None,
                                   skip_table_mapping=False,
                                   skip_image_mapping=False,
                                   skip_list_mapping=False):
        """
        [HIGH_VOLTAGE] 性能优化：在内存中进行样式转换，不保存中间文件
        :param table_style_override: 表格样式覆盖（当enable_table_style=True时使用）
        :param enable_table_style: 是否启用表格样式覆盖
        :param image_style_override: 图片样式覆盖（当enable_image_style=True时使用）
        :param enable_image_style: 是否启用图片样式覆盖
        :param clean_numbering_map: 标题编号清理开关 {源样式名: 是否清理编号}（可选）
        :param skip_table_mapping: 第3区「不配置表格样式」勾选状态（True=表格不参与第3区映射；默认 False）
        :param skip_image_mapping: 第3区「不配置图片样式」勾选状态（True=图片段落不参与第3区映射；默认 False）
        :param skip_list_mapping: 第3区「不配置列表段落样式」勾选状态（True=列表段落不参与第3区映射，
                                  段落样式跟随真实样式、编号统一走第4区列表兜底；默认 False）
        :return: Document对象或None（失败时）

        [2026-10-11] 第3区成为副本样式的唯一权威：
        - copy_chapter 模式下两份副本的段落样式由第3区双列决定（应答副本查 answer_ 键），
          第2区的统一「原文/应答原文目标样式」已删除；
        - 列表/表格/图片兜底降级为「未映射才生效」；
        - 本函数记录逐元素的第3区映射计划（self._region3_para_plans /
          self._region3_tbl_plans，均按元素对象键控），
          供后续 _insert_with_copy_chapter 生成应答原文副本时使用。
        """
        # [2026-09-19] 编号相关缓存按文档实例键控，换文档必须清掉，
        # 防止上一份文档的样式/编号定义串味。
        self._style_numpr_cache = {}
        self._eff_numpr_cache = None
        # [2026-10-11] 第3区映射上下文与逐段计划（按顶层段落/表格顺序对齐）
        self._region3_map = custom_style_map if isinstance(custom_style_map, dict) else {}
        self._r3_skip_table = bool(skip_table_mapping)
        self._r3_skip_image = bool(skip_image_mapping)
        self._r3_skip_list = bool(skip_list_mapping)
        # [2026-10-11] 逐元素第3区计划（**按元素对象键控**，不用位置序号）：
        #   模板清空后会残留一个空段落、提示语插入还会新增元素，任何「按出现顺序计数」
        #   都会整体错位；元素对象作键既与真实元素一一对应，又靠 dict 强引用保证
        #   lxml 代理对象身份稳定（无强引用时 iter() 会生成新代理，id() 不可靠）。
        self._region3_para_plans = {}   # {w:p元素: {'mapped': bool, 'answer': 名或None}}
        self._region3_tbl_plans = {}    # {w:tbl元素: {w:p元素: {'mapped':…, 'answer':…}}}
        self._tbl_para_plans = []       # 临时：按 table_idx 存放当前表格的逐段计划
        try:
            from docx import Document
            from copy import deepcopy
            from lxml import etree
            from docx.oxml.ns import qn
            
            # 加载源文档和模板文档
            source_doc = Document(source_file)
            new_doc = Document(template_file)
            # [2026-09-18] 必须在清空内容之前提取模板的「样式 + 直接格式」快照
            self.template_format_snapshots = extract_template_format_snapshots(new_doc)
            self.clear_document_content(new_doc)
            
            # 设置样式映射
            style_map = STYLE_MAP.copy()
            if custom_style_map:
                style_map.update(custom_style_map)
            self.current_style_map = style_map
            self.current_clean_numbering_map = clean_numbering_map if isinstance(clean_numbering_map, dict) else {}
            
            # 使用缓存的样式列表或重新分析
            if source_styles_cache:
                self.source_styles = source_styles_cache
            else:
                self.source_styles = self.get_all_styles_from_doc(source_doc)
            
            # [2026-10-11] 计算表格/图片专属样式集合，供表格复制阶段使用。
            # 只有专属样式在表格内才走第3区映射；共享样式走兜底/保持原样。
            _table_only, _image_only = self._collect_special_styles(source_doc)
            self._table_only_styles = _table_only
            self._image_only_styles = _image_only
            
            # 获取页面宽度信息
            section = new_doc.sections[0]
            page_width = section.page_width
            left_margin = section.left_margin
            right_margin = section.right_margin
            available_width = page_width - left_margin - right_margin
            
            # 处理源文档的所有元素
            body = source_doc.element.body
            para_idx = 0
            table_idx = 0
            
            for child in body:
                if child.tag == qn('w:p'):
                    if para_idx < len(source_doc.paragraphs):
                        para = source_doc.paragraphs[para_idx]
                        src_style = para.style.name
                        
                        # ★ 修复：对于有编号的列表段落，使用虚拟样式名（如 "1 列表段落"）进行样式映射，
                        # 而不是用真实的样式名（通常是 "Normal"）。这样 Step 3 中用户配置的
                        # "1 列表段落" → "BN_原文引用列表项目符号" 映射才能生效。
                        # ★ 修复：标题段落（有outlineLevel或样式为Heading）即使有编号也不视为列表段落，
                        # 应走正常的标题样式映射路径。
                        is_heading_by_outline = self.get_outline_level(para, source_doc) > 0
                        is_heading_by_style = src_style in HEADING_STYLES
                        style_map = getattr(self, 'current_style_map', STYLE_MAP)
                        is_heading_by_mapped = self.is_heading_by_mapping(src_style)
                        is_custom_heading = '标题' in src_style or src_style.startswith('Heading')
                        if is_heading_by_outline or is_heading_by_style or is_heading_by_mapped or is_custom_heading:
                            # 标题段落：走标题样式映射
                            target_style = self.get_target_style(src_style, new_doc, source_file)
                            _enable_list_fallback = enable_list_style
                            _list_style = list_style
                            _resolve_num_text = None
                        elif self.has_numbering(para):
                            # 非标题的列表段落：使用虚拟样式名进行映射
                            virtual_style = self._detect_numbering_format(para)
                            _resolve_num_text = None
                            if getattr(self, '_r3_skip_list', True):
                                # [2026-10-22] 勾选「不配置列表段落样式」：
                                #   虚拟样式不参与第3区映射 —— 段落基础样式跟随该段落的真实样式，
                                #   编号统一走第4区「列表段落兜底」（enable_list_style + list_style）。
                                target_style = self.get_target_style(src_style, new_doc, source_file)
                                _enable_list_fallback = enable_list_style
                                _list_style = list_style
                            else:
                                target_style = self.get_target_style(virtual_style, new_doc, source_file)
                                if virtual_style in style_map:
                                    # ★ 修复：虚拟样式已在 Step 3 映射
                                    target_has_numPr = False
                                    try:
                                        tpl_style_xml = new_doc.styles[target_style]._element.xml
                                        if '<w:numPr>' in tpl_style_xml or '<w:numPr ' in tpl_style_xml:
                                            target_has_numPr = True
                                    except KeyError:
                                        pass
                                    if target_has_numPr:
                                        _enable_list_fallback = True
                                        _list_style = target_style
                                    else:
                                        _enable_list_fallback = False
                                        _resolve_num_text = self._resolve_auto_numbering_text(para)
                                else:
                                    _enable_list_fallback = enable_list_style
                                    _list_style = list_style
                        else:
                            target_style = self.get_target_style(src_style, new_doc, source_file)
                            _enable_list_fallback = enable_list_style
                            _list_style = list_style
                            _resolve_num_text = None
                        
                        # [2026-10-11] 记录该段落在第3区的映射键（真实样式名 / 列表虚拟名），
                        # 以及「已映射」标志与应答副本目标样式（answer_ 键），供
                        # _insert_with_copy_chapter 与图片/列表兜底降级判定使用。
                        if is_heading_by_outline or is_heading_by_style or is_heading_by_mapped or is_custom_heading:
                            _r3_keys = [src_style]
                        elif self.has_numbering(para):
                            # [2026-10-22] 勾选「不配置列表段落样式」时视为未映射，
                            # 让第4区列表兜底在 copy_chapter 副本上也生效。
                            _r3_keys = ([] if getattr(self, '_r3_skip_list', True)
                                        else [self._detect_numbering_format(para), src_style])
                        else:
                            _r3_keys = [src_style]
                        _r3_mapped = self._region3_mapped(_r3_keys)
                        _r3_answer = self._region3_answer_target(_r3_keys, new_doc)

                        # 使用copy_paragraph_with_images方法复制段落
                        _new_para_obj = self.copy_paragraph_with_images(
                            para, new_doc, target_style,
                            page_width, available_width,
                            para_idx, source_file,
                            warning_callback,
                            image_style_override=image_style_override,
                            enable_image_style=enable_image_style,
                            remove_chapter_label=remove_chapter_label,
                            list_method=list_method,
                            list_style=_list_style,
                            enable_list_style=_enable_list_fallback,
                            resolved_numbering_text=_resolve_num_text,
                            region3_mapped=_r3_mapped
                        )
                        # 计划键 = 转换后段落元素本身（同一棵 doc 树，身份稳定）
                        _new_el = getattr(_new_para_obj, '_element', None)
                        if _new_el is not None:
                            self._region3_para_plans[_new_el] = {
                                'mapped': _r3_mapped, 'answer': _r3_answer}
                        para_idx += 1
                elif child.tag == qn('w:tbl'):
                    if table_idx < len(source_doc.tables):
                        table = source_doc.tables[table_idx]
                        self._tbl_para_plans.append({})
                        _new_tbl_obj = self.copy_table_with_images(
                            table, new_doc, table_idx, available_width,
                            source_file, warning_callback,
                            table_style_override=table_style_override,
                            enable_table_style=enable_table_style
                        )
                        # 计划键 = 转换后表格元素本身（与单元格段落计划同一 dict）
                        _new_tbl_el = getattr(_new_tbl_obj, '_element', None)
                        if _new_tbl_el is not None:
                            self._region3_tbl_plans[_new_tbl_el] = self._tbl_para_plans[-1]
                        table_idx += 1
            
            return new_doc
        except Exception as e:
            print(f"样式转换失败: {e}")
            import traceback
            traceback.print_exc()
            return None
    
    def _convert_mood_in_memory(self, doc):
        """
        [HIGH_VOLTAGE] 性能优化：在内存中进行语气转换，不保存中间文件
        跳过标记为 _keepOriginal_ 的段落（copy_chapter 模式的第一份副本），转换完成后清除标记
        :param doc: Document对象
        :return: True/False
        """
        try:
            modified_count = 0
            para_count = 0
            
            for para in doc.paragraphs:
                para_count += 1
                # 跳过标记为 keepOriginal 的段落
                if self._is_keep_original_paragraph(para._element):
                    continue
                # 跳过标题段落（标题中的"投标人"不应转换）
                if self.is_heading_paragraph(para._element, doc):
                    continue
                if self.process_paragraph_mood(para):
                    modified_count += 1
            
            for table in doc.tables:
                for row in table.rows:
                    for cell in row.cells:
                        for para in cell.paragraphs:
                            para_count += 1
                            if self._is_keep_original_paragraph(para._element):
                                continue
                            # 跳过标题段落（表格内通常无标题，但保持一致）
                            if self.is_heading_paragraph(para._element, doc):
                                continue
                            if self.process_paragraph_mood(para):
                                modified_count += 1
            
            # 清除所有 _keepOriginal_ 书签标记
            self._remove_keep_original_markers(doc)
            
            print(f"语气转换完成！处理段落: {para_count}, 修改: {modified_count}")
            return True
        except Exception as e:
            print(f"语气转换失败: {e}")
            import traceback
            traceback.print_exc()
            return False
    
    def _is_keep_original_paragraph(self, elem):
        """检查段落是否标记为 keepOriginal（不做语气转换）"""
        if not hasattr(elem, 'tag') or elem.tag != qn('w:p'):
            return False
        for child in elem:
            if child.tag == qn('w:bookmarkStart'):
                if child.get(qn('w:name')) == '_keepOriginal_':
                    return True
        return False
    
    def _remove_keep_original_markers(self, doc):
        """清除文档中所有 _keepOriginal_ 书签标记"""
        body = doc.element.body
        for elem in body.iter(qn('w:p')):
            bookmark_ids_to_remove = set()
            starts_to_remove = []
            ends_to_remove = []
            
            for child in elem:
                if child.tag == qn('w:bookmarkStart'):
                    if child.get(qn('w:name')) == '_keepOriginal_':
                        bookmark_ids_to_remove.add(child.get(qn('w:id')))
                        starts_to_remove.append(child)
                elif child.tag == qn('w:bookmarkEnd'):
                    if child.get(qn('w:id')) in bookmark_ids_to_remove:
                        ends_to_remove.append(child)
            
            for start in starts_to_remove:
                elem.remove(start)
            for end in ends_to_remove:
                elem.remove(end)

    def _add_keep_original_to_table(self, tbl_elem, start_bookmark_id):
        """为表格内所有段落添加 _keepOriginal_ 标记，返回下一个可用的 bookmark_id
        
        用于 copy_chapter 模式：表格属于原文副本的一部分，其内容（如"投标人"）
        不应被语气转换修改。
        """
        bid = start_bookmark_id
        for p_elem in tbl_elem.iter(qn('w:p')):
            bookmark_start = OxmlElement('w:bookmarkStart')
            bookmark_start.set(qn('w:id'), str(bid))
            bookmark_start.set(qn('w:name'), '_keepOriginal_')
            p_elem.insert(0, bookmark_start)
            bookmark_end = OxmlElement('w:bookmarkEnd')
            bookmark_end.set(qn('w:id'), str(bid))
            p_elem.append(bookmark_end)
            bid += 1
        return bid

    def _is_hint_paragraph(self, elem):
        """检查段落是否标记为提示语（hint）"""
        if not hasattr(elem, 'tag') or elem.tag != qn('w:p'):
            return False
        for child in elem:
            if child.tag == qn('w:bookmarkStart'):
                if child.get(qn('w:name')) == '_hint_':
                    return True
        return False

    def _is_ole_placeholder_paragraph(self, elem):
        """检查段落是否包含OLE占位提示文本 [OLE对象，请手动复制]"""
        if not hasattr(elem, 'tag') or elem.tag != qn('w:p'):
            return False
        for run in elem.findall('.//' + qn('w:r')):
            text_elem = run.find(qn('w:t'))
            if text_elem is not None and text_elem.text and '[OLE对象，请手动复制]' in text_elem.text:
                return True
        return False

    def _remove_hint_markers(self, doc):
        """清除文档中所有 _hint_ 书签标记"""
        body = doc.element.body
        for elem in body.iter(qn('w:p')):
            bookmark_ids_to_remove = set()
            starts_to_remove = []
            ends_to_remove = []
            for child in elem:
                if child.tag == qn('w:bookmarkStart'):
                    if child.get(qn('w:name')) == '_hint_':
                        bookmark_ids_to_remove.add(child.get(qn('w:id')))
                        starts_to_remove.append(child)
                elif child.tag == qn('w:bookmarkEnd'):
                    if child.get(qn('w:id')) in bookmark_ids_to_remove:
                        ends_to_remove.append(child)
            for start in starts_to_remove:
                elem.remove(start)
            for end in ends_to_remove:
                elem.remove(end)
    
    def _insert_hint_in_memory(self, doc, hint_type='text', hint_text='招标文件原文',
                               hint_image_path=None, hint_style='Normal'):
        """
        在内存中插入章节提示语（在每个章节标题后、正文开始前插入提示语）
        :param doc: Document对象
        :param hint_type: 提示语类型 'text' 或 'image'
        :param hint_text: 提示语文本内容
        :param hint_image_path: 提示语图片文件路径
        :param hint_style: 提示语段落样式
        :return: True/False
        """
        try:
            from copy import deepcopy
            
            self.ensure_style_exists(doc, hint_style)

            # 计算可用页面宽度（用于图片提示语）
            section = doc.sections[0]
            available_width = section.page_width - section.left_margin - section.right_margin
            
            body = doc.element.body
            children = list(body)
            new_children = []
            insert_count = 0
            total_heading_count = 0
            hint_bookmark_id = 0
            
            i = 0
            while i < len(children):
                child = children[i]
                
                if not hasattr(child, 'tag'):
                    new_children.append(child)
                    i += 1
                    continue
                
                new_children.append(child)
                
                # 检查是否为标题
                if child.tag == qn('w:p') and self.is_heading_paragraph(child, doc):
                    total_heading_count += 1
                    
                    # 检查下一个元素：如果不是标题，在标题后插入提示语
                    if i + 1 < len(children):
                        next_elem = children[i + 1]
                        if hasattr(next_elem, 'tag') and not self.is_heading_paragraph(next_elem, doc):
                            if hint_type == 'text':
                                # 文本提示语
                                hint_para = doc.add_paragraph(hint_text)
                                hint_para.style = hint_style
                                hint_elem = deepcopy(hint_para._element)
                                hint_para._element.getparent().remove(hint_para._element)
                                # 标记为提示语，避免 copy_chapter 模式重复复制
                                self._add_hint_marker(hint_elem, hint_bookmark_id)
                                hint_bookmark_id += 1
                                new_children.append(hint_elem)
                                insert_count += 1
                            elif hint_type == 'image' and hint_image_path:
                                # 图片提示语：宽度设为版心宽度，高度按比例缩放
                                hint_para = doc.add_paragraph()
                                hint_para.style = hint_style
                                try:
                                    picture = hint_para.add_run().add_picture(hint_image_path)
                                    picture.width = available_width
                                    # 使用 PIL 按原始宽高比显式计算高度，避免比例异常
                                    try:
                                        from PIL import Image
                                        with Image.open(hint_image_path) as img:
                                            img_w, img_h = img.size
                                        if img_w and img_w > 0:
                                            picture.height = int(int(picture.width) * img_h / img_w)
                                    except Exception:
                                        pass
                                except Exception as e:
                                    print(f"插入提示语图片失败: {e}")
                                    hint_para.text = hint_text  # 回退为文本
                                hint_elem = deepcopy(hint_para._element)
                                hint_para._element.getparent().remove(hint_para._element)
                                # 标记为提示语，避免 copy_chapter 模式重复复制
                                self._add_hint_marker(hint_elem, hint_bookmark_id)
                                hint_bookmark_id += 1
                                new_children.append(hint_elem)
                                insert_count += 1
                
                i += 1
            
            # 清空并重组body
            for child in list(body):
                body.remove(child)
            for elem in new_children:
                body.append(elem)
            
            print(f"章节提示语插入完成！插入: {insert_count}个，标题: {total_heading_count}个")
            return True
        except Exception as e:
            print(f"插入提示语失败: {e}")
            import traceback
            traceback.print_exc()
            return False

    def _add_hint_marker(self, elem, bookmark_id):
        """为提示语段落添加 _hint_ 书签标记"""
        if not hasattr(elem, 'tag') or elem.tag != qn('w:p'):
            return
        bookmark_start = OxmlElement('w:bookmarkStart')
        bookmark_start.set(qn('w:id'), str(bookmark_id))
        bookmark_start.set(qn('w:name'), '_hint_')
        elem.insert(0, bookmark_start)
        bookmark_end = OxmlElement('w:bookmarkEnd')
        bookmark_end.set(qn('w:id'), str(bookmark_id))
        elem.append(bookmark_end)
    
    def _insert_response_in_memory(self, doc, answer_text=None, answer_style=None, mode='before_heading',
                                    answer_source_style=None,
                                    answer_copy_style=None,
                                    table_answer_style=None,
                                    list_method='bullet', list_style='Body Text',
                                    list_answer_method='bullet', list_answer_style='Body Text',
                                    list_answer_bullet='● ',
                                    enable_image_style=False, image_style_override=None,
                                    enable_list_style=True):
        """
        [HIGH_VOLTAGE] 性能优化：在内存中插入应答句，不保存中间文件
        :param doc: Document对象
        :param answer_text: 应答文本
        :param answer_style: 应答样式
        :param mode: 插入模式
        :return: True/False
        """
        try:
            from copy import deepcopy
            from docx.oxml.ns import qn
            
            if answer_text is None:
                answer_text = ANSWER_TEXT
            if answer_style is None:
                answer_style = ANSWER_STYLE
            
            self.ensure_style_exists(doc, answer_style)
            
            # 预创建应答段落模板
            temp_para = doc.add_paragraph(answer_text)
            temp_para.style = answer_style
            answer_template = deepcopy(temp_para._element)
            temp_para._element.getparent().remove(temp_para._element)
            
            body = doc.element.body
            children = list(body)
            new_children = []
            
            # 根据模式选择不同的处理逻辑（与 insert_response_after_headings 保持一致）
            if mode == 'before_heading':
                insert_count, total_heading_count = self._insert_before_headings(
                    children, new_children, answer_template, doc
                )
            elif mode == 'after_heading':
                insert_count, total_heading_count = self._insert_after_headings(
                    children, new_children, answer_template, doc
                )
            elif mode == 'copy_chapter':
                insert_count, total_heading_count = self._insert_with_copy_chapter(
                    children, new_children, answer_template, doc,
                    answer_source_style=answer_source_style,
                    answer_copy_style=answer_copy_style,
                    table_answer_style=table_answer_style,
                    list_method=list_method,
                    list_style=list_style,
                    list_answer_method=list_answer_method,
                    list_answer_style=list_answer_style,
                    list_answer_bullet=list_answer_bullet,
                    enable_image_style=enable_image_style,
                    image_style_override=image_style_override,
                    enable_list_style=enable_list_style
                )
            elif mode == 'before_paragraph':
                insert_count, total_heading_count = self._insert_before_paragraphs(
                    children, new_children, answer_template, doc
                )
            elif mode == 'after_paragraph':
                insert_count, total_heading_count = self._insert_after_paragraphs(
                    children, new_children, answer_template, doc
                )
            else:
                # 默认使用标题前插入
                insert_count, total_heading_count = self._insert_before_headings(
                    children, new_children, answer_template, doc
                )
            
            # 清空并重组body
            for child in list(body):
                body.remove(child)
            for elem in new_children:
                body.append(elem)
            
            # 清除提示语标记（避免残留到最终文档）
            self._remove_hint_markers(doc)
            
            print(f"插入应答句完成！插入: {insert_count}个，标题: {total_heading_count}个")
            return True
        except Exception as e:
            print(f"插入应答句失败: {e}")
            import traceback
            traceback.print_exc()
            return False


if __name__ == "__main__":
    # 测试代码
    converter = DocumentConverter()
    print("文档转换器模块加载成功")
    print(f"Pillow可用: {PIL_AVAILABLE}")
