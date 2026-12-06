# -*- coding: utf-8 -*-
"""
文档转换页（T03 / 从 app.py 迁移）
上传源文档 → 上传模板文档 → 转换配置 → 开始转换 → 下载结果 → 使用说明。
"""
import logging
import os
import time
from datetime import datetime
from pathlib import Path

import streamlit as st

from state import app_state
import upload_cache
from ui_theme import render_page_title, render_section_title
# [2026-11-26] 文件名/时间戳统一为**固定北京时间**（UTC+08:00，软件只面向国内
# 用户），不再依赖浏览器上报时区，也不再有"首帧拿不到回退 UTC"的中间态。
from user_tz import local_stamp, now_local, get_user_tzinfo, format_local

logger = logging.getLogger('WordStyle')


@st.cache_resource
def _get_logo_base64():
    """读取 logo.png 并 base64 编码（进程级缓存，仅读取一次）。"""
    import base64 as _b64
    _logo_path = Path(__file__).parent.parent / "resource" / "logo.png"
    if _logo_path.exists():
        return _b64.b64encode(_logo_path.read_bytes()).decode()
    return None


def _get_user_data():
    """获取当前用户数据（会话缓存，复用 app.py 入口统一初始化结果）。"""
    user_data = st.session_state.get('user_data')
    if user_data is None:
        user_data = {
            'user_id': app_state.get_user_id(),
            'balance': 0.0,
            'paragraphs_remaining': 0,
            'total_paragraphs_used': 0,
            'total_converted': 0,
            'is_active': False,
            'created_at': '',
            'last_login': '',
            'conversion_history': [],
        }
        st.session_state.user_data = user_data
    return user_data


def _render_header():
    """渲染全屏提示和说明信息。"""
    st.markdown("""
    <div style='background: #eff6ff; border: 1px solid #bfdbfe; color: #1e3a8a; padding: 12px 14px; border-radius: 12px; margin-bottom: 12px;'>
    💡 <strong>提示：</strong>按 <kbd>F11</kbd> 键可以让浏览器全屏显示，获得更好的体验
    </div>
    """, unsafe_allow_html=True)

    st.markdown("""
    <div style='background: #fffbeb; border: 1px solid #fde68a; color: #78350f; padding: 12px 14px; border-radius: 12px; margin-bottom: 12px;'>
     <strong>说明：</strong>文档转换完成后，请及时下载，源文档和结果文档会被自动清理。自行做好标书检查，Good luck！
    </div>
    """, unsafe_allow_html=True)


def _load_user_defaults():
    """加载用户持久化的默认配置到 session_state（幂等）。"""
    _sm = {}
    try:
        uid = app_state.get_user_id()
        if uid and 'file_style_mappings' not in st.session_state:
            from data_manager import load_user_data
            ud = load_user_data(uid)
            if ud and 'style_mappings' in ud:
                _sm = ud.get('style_mappings', {}) or {}
    except Exception:
        _sm = {}

    if 'file_style_mappings' not in st.session_state:
        st.session_state.file_style_mappings = _sm if isinstance(_sm, dict) else {}

    # [2026-10-10] 插入提示语 / 祈使语气转换 已改为文件级配置（原全局 _default_hint_settings 为兼容保留）
    _h = (_sm.get('_default_hint_config') or _sm.get('_default_hint_settings') or {})
    _a = _sm.get('_default_answer_config', {}) or {}
    _l = _sm.get('_default_list_config', {}) or {}
    _t = _sm.get('_default_tbl_img_config', {}) or {}
    _m = _sm.get('_default_mood_config', {}) or {}

    def _init(key, setter, value):
        if key not in st.session_state:
            setter(value)

    _init('do_answer_config', lambda v: app_state.set_do_answer_config(v), _a.get('do_answer', False))
    _init('answer_text_config', lambda v: app_state.set_answer_text_config(v), _a.get('answer_text', '应答：本投标人理解并满足要求。'))
    _init('answer_style_config', lambda v: app_state.set_answer_style_config(v), _a.get('answer_style', 'Normal'))
    _init('answer_mode_config', lambda v: app_state.set_answer_mode_config(v), _a.get('answer_mode', 'copy_chapter'))
    _init('answer_source_style_config', lambda v: app_state.set_answer_source_style_config(v), _a.get('answer_source_style', ''))
    _init('answer_copy_style_config', lambda v: app_state.set_answer_copy_style_config(v), _a.get('answer_copy_style', ''))

    _init('enable_list_style_config', lambda v: app_state.set_enable_list_style_config(v), _l.get('enable_list', True))
    _init('list_method_config', lambda v: app_state.set_list_method_config(v), _l.get('method', 'bullet'))
    _init('list_bullet_config', lambda v: app_state.set_list_bullet_config(v), _l.get('bullet', '•'))
    _init('list_style_config', lambda v: app_state.set_list_style_config(v), _l.get('style', 'Body Text'))
    _init('list_answer_method_config', lambda v: app_state.set_list_answer_method_config(v), _l.get('answer_method', 'bullet'))
    _init('list_answer_bullet_config', lambda v: app_state.set_list_answer_bullet_config(v), _l.get('answer_bullet', '•'))
    _init('list_answer_style_config', lambda v: app_state.set_list_answer_style_config(v), _l.get('answer_style', 'Body Text'))

    _init('enable_table_style_config', lambda v: app_state.set_enable_table_style_config(v), _t.get('enable_table_style', False))
    _init('table_style_config', lambda v: app_state.set_table_style_config(v), _t.get('table_style', 'Body Text'))
    _init('table_answer_style_config', lambda v: app_state.set_table_answer_style_config(v), _t.get('table_answer_style', ''))
    _init('enable_image_style_config', lambda v: app_state.set_enable_image_style_config(v), _t.get('enable_image_style', False))
    _init('image_style_config', lambda v: app_state.set_image_style_config(v), _t.get('image_style', 'Body Text'))
    _init('image_answer_style_config', lambda v: app_state.set_image_answer_style_config(v), _t.get('image_answer_style', ''))

    _rm = _sm.get('_default_remove_chapter_label', None)
    _init('remove_chapter_label_config', lambda v: app_state.set_remove_chapter_label_config(v), False if _rm is None else bool(_rm))

    _init('do_hint_config', lambda v: app_state.set_do_hint_config(v), _h.get('do_hint', False))
    _init('hint_type_config', lambda v: app_state.set_hint_type_config(v), _h.get('hint_type', 'text'))
    _init('hint_text_config', lambda v: app_state.set_hint_text_config(v), _h.get('hint_text', '招标文件原文'))
    _init('hint_style_config', lambda v: app_state.set_hint_style_config(v), _h.get('hint_style', 'Normal'))
    _init('hint_image_config', lambda v: app_state.set_hint_image_config(v), None)
    # 祈使语气转换（文件级配置的内置兜底默认值，2026-10-10）
    _init('do_mood_config', lambda v: app_state.set_do_mood_config(v), _m.get('do_mood', True))


def _resolve_file_answer_and_label(file_mapping_data, file_style_mappings,
                                   do_answer=False, answer_text='应答：本投标人理解并满足要求。',
                                   answer_style='Normal', answer_mode='copy_chapter',
                                   answer_source_style='', answer_copy_style=''):
    """[2026-10-10] 按「文件级 → 默认集 → 全局兜底」解析某文件的应答句配置与「清除第X章」开关。

    - 应答句配置：文件级 `_answer_config` → 默认集 `_default_answer_config` → 逐键全局兜底。
    - 清除章节标签：文件级 `_remove_chapter_label` → `_default_remove_chapter_label`
      → 历史遗留 `_default_style_map._remove_chapter_label` → False。

    返回 (answer_config, remove_chapter_label)：answer_config 键已齐全，可直接取值。
    """
    file_mapping_data = file_mapping_data or {}
    file_style_mappings = file_style_mappings or {}

    answer_config = file_mapping_data.get('_answer_config') or {}
    if not answer_config:
        answer_config = file_style_mappings.get('_default_answer_config') or {}

    remove_chapter_label = file_mapping_data.get('_remove_chapter_label')
    if remove_chapter_label is None:
        remove_chapter_label = file_style_mappings.get('_default_remove_chapter_label')
        if remove_chapter_label is None:
            remove_chapter_label = file_style_mappings.get('_default_style_map', {}).get(
                '_remove_chapter_label', False)

    answer_config = {
        'do_answer': bool(answer_config.get('do_answer', do_answer)),
        'answer_text': answer_config.get('answer_text', answer_text),
        'answer_style': answer_config.get('answer_style', answer_style),
        'answer_mode': answer_config.get('answer_mode', answer_mode),
        'answer_source_style': answer_config.get('answer_source_style', answer_source_style),
        'answer_copy_style': answer_config.get('answer_copy_style', answer_copy_style),
    }

    return answer_config, bool(remove_chapter_label)


def _render_usage_instructions():
    """使用说明（可折叠 expander，默认折叠）。"""
    from data_manager import get_config

    with st.expander("📖 使用说明", expanded=False):
        if 'free_paragraphs_display' not in st.session_state:
            try:
                v = get_config('free_paragraphs_daily')
                st.session_state.free_paragraphs_display = f"{int(v):,}" if v else "10,000"
            except Exception:
                st.session_state.free_paragraphs_display = "10,000"
        free_paragraphs_display = st.session_state.free_paragraphs_display

        st.markdown(f"""
### 🎯 本工具能帮你解决什么

如果你也是一名苦逼的售前，是否也被抄写标书这种低级的牛马工作折磨过？要把样式乱七八糟的需求文档或厂家方案，按照公司要求的标书样式重新复制粘贴一遍。为了不引入新格式、确保合稿顺利，还必须粘贴为纯文本，再一点一点调整格式……

**现在一键搞定**——过去数天的工作，现在只需几分钟：配置好源文档与模板的样式映射，工具自动完成全部转换。同时支持：
- 将招标文件的祈使语气自动转为投标人口吻（"应""须""必须"→统统消失）
- 五种应答句插入模式，自动批量生成应答内容
- 图片/文本提示语插入，标注原文位置
剩下的就是舒心检查、把标书打磨得更完美。

---

### ℹ️ 操作步骤

1. **上传源文档**：选择需要转换样式的 Word 文档（支持同时上传多个 `.docx` 文件）
2. **上传模板**：选择定义了目标样式的 Word 模板文档
3. **配置样式映射**（重要‼️）：点击「📊 配置样式映射」按钮，完成四个配置区
4. **配置转换选项**：应答句、插入提示语、祈使语气转换均在样式映射第 2 区**按文档分别配置**
5. **点击「🚀 开始转换」**：系统自动处理并生成结果
6. **下载结果**：转换完成后下载文档

---

### 🎁 段落额度说明

**每日免费额度**：每位用户每天可获得 **{free_paragraphs_display}** 段落的免费转换额度。

**额度规则**：
- 免费额度按日计算，每天自动重置
- 只统计非标题的正文段落
- 转换失败的文件不计入额度消耗

---

### 📊 段落定义

**什么是段落？**
- 段落指 Word 文档中的**正文内容段落**
- **不包括**标题（Heading 1-9、标题 1-9 等样式）
- **包括**普通文本段落、列表项、表格外文字等

---

### 👤 账号绑定（可选）

系统默认使用设备指纹识别用户身份，**无需注册登录即可使用**。

**绑定账号的优势：**
- 更换设备后可登录账号恢复额度
- 用户名易记易识别，方便区分多设备使用场景
- 绑定后每日额度与账号关联，不受设备限制

> ⚠️ 一个设备指纹只能绑定一个账号，用户名不区分大小写且不可重复。
        """)


def render_conversion_page():
    """文档转换页入口（供 st.navigation 调用）。"""
    from components.upload import (
        get_template_styles_list,
        detect_missing_heading_styles,
        count_template_styles,
        count_paragraphs,
    )
    from config import TEMPLATE_STYLE_THRESHOLD, TEMP_DIR, RESULTS_DIR

    from components.sidebar import render_sidebar
    render_sidebar("conversion")

    # 页面级标题：与侧边栏品牌「标书编写神器」顶对齐，文案与功能菜单项一致。
    # 必须紧跟 render_sidebar() 之后 —— 详见 ui_theme.PAGE_TITLE_MARGIN_TOP 的说明。
    render_page_title("📄 文档转换")

    _render_header()

    user_data = _get_user_data()
    user_id = app_state.get_user_id()

    # ==================== 上传源文档 ====================
    render_section_title("📄 上传源文档")
    source_files = st.file_uploader(
        "选择要转换的 Word 文档（支持 .docx，可多选）",
        type=['docx'],
        help="支持 .docx 格式，可同时选择多个文件",
        accept_multiple_files=True,
        key="source_uploader",
    )
    # 无条件同步：清空文件时也要同步清空 current_source_files，避免解析结果残留
    app_state.set_current_source_files(list(source_files) if source_files else [])
    current_source_files = app_state.get_current_source_files()

    # 上传文件签名：跨 rerun 稳定，文件一变（含同名换文件）立刻不同。
    # 所有派生结果都按它缓存，详见 upload_cache 模块说明。
    source_sig = upload_cache.files_signature(current_source_files)

    if not current_source_files:
        # 已清空全部上传文件，清理源文档解析缓存，确保内存不残留旧文件的解析内容
        for key in ('file_styles_map', 'file_paragraph_counts', 'source_styles',
                    'file_special_styles_map', 'source_missing_headings'):
            upload_cache.invalidate(key)

    if current_source_files:
        need_analyze = not upload_cache.fresh(
            'file_styles_map', source_sig, st.session_state.get('file_styles_map'))
        # 旧缓存缺「表格/图片专属样式」字段时也要重算（见下方原有注释）
        # [2026-10-11] 缺「表格/图片专属样式」分析结果（旧会话缓存）时也重新分析，
        # 保证第3区「不配置表格样式 / 不配置图片样式」两个复选框有数据可用。
        # [2026-10-22] 同理：旧缓存缺 'list_only' 键时重新分析，
        # 否则「不配置列表段落样式」复选框会因取不到列表虚拟样式而不显示。
        _special_cache = st.session_state.get('file_special_styles_map') or {}
        if not _special_cache or any(
                isinstance(_v, dict) and 'list_only' not in _v
                for _v in _special_cache.values()):
            need_analyze = True

        progress_bar = st.progress(0)
        status_text = st.empty()
        _last_progress_ts = [0.0]

        if need_analyze:
            progress_bar.progress(0)
            status_text.text(" 正在分析源文档...")
            start_time = time.time()

            file_styles_map = {}
            file_special_styles_map = {}  # {文件名: {'table_only': [...], 'image_only': [...]}}
            file_paragraph_counts = {}
            total_paragraphs = 0
            total_files = len(current_source_files)

            from docx import Document
            from doc_converter import DocumentConverter

            for idx, source_file in enumerate(current_source_files, 1):
                temp_source = str(TEMP_DIR / f"temp_source_{user_id}_{source_file.name}")
                with open(temp_source, 'wb') as f:
                    f.write(source_file.getbuffer())

                doc = Document(temp_source)
                current_file_total = count_paragraphs(doc)
                file_paragraph_counts[source_file.name] = current_file_total
                total_paragraphs += current_file_total

                styles = set()
                converter_temp = DocumentConverter()
                list_virtual_styles = converter_temp.get_list_virtual_styles(doc)
                styles.update(list_virtual_styles)

                # [2026-10-11] 区分纯文本段落 / 图片段落样式（供第3区「不配置图片样式」过滤）
                from docx.oxml.ns import qn as _qn
                text_styles = set()
                image_styles = set()

                status_text.text(f"🔍 正在分析文件 {idx}/{total_files}: {source_file.name}...")

                for para_idx, para in enumerate(doc.paragraphs):
                    if para.style and para.style.name:
                        styles.add(para.style.name)
                        para_style_lower = para.style.name.lower()
                        # [2026-10-11] 图片段落（drawing/pict）样式单列，用于「不配置图片样式」
                        _elem = para._element
                        _has_img = (_elem.find('.//' + _qn('w:drawing')) is not None or
                                    _elem.find('.//' + _qn('w:pict')) is not None)
                        (image_styles if _has_img else text_styles).add(para.style.name)
                        if not (para_style_lower.startswith('heading') or para_style_lower.startswith('head')):
                            pPr = _elem.find('{http://schemas.openxmlformats.org/wordprocessingml/2006/main}pPr')
                            if pPr is not None:
                                outline = pPr.find('{http://schemas.openxmlformats.org/wordprocessingml/2006/main}outlineLvl')
                                if outline is not None:
                                    val = outline.get('{http://schemas.openxmlformats.org/wordprocessingml/2006/main}val')
                                    if val is not None:
                                        try:
                                            level = int(val) + 1
                                            if 1 <= level <= 9:
                                                styles.add(f'[大纲级别 {level}]')
                                        except ValueError:
                                            pass

                    if (para_idx + 1) % 10 == 0 or para_idx == len(doc.paragraphs) - 1:
                        completed_files_progress = (idx - 1) * (100 / total_files)
                        current_file_progress = ((para_idx + 1) / len(doc.paragraphs)) * (100 / total_files)
                        total_progress = completed_files_progress + current_file_progress
                        _now = time.time()
                        if total_progress >= 99.9 or _now - _last_progress_ts[0] >= 0.2:
                            _last_progress_ts[0] = _now
                            progress_bar.progress(min(total_progress / 100, 1.0))

                # [2026-10-11] 表格内段落样式：纳入第3区可映射范围
                #（「不配置表格样式」未勾选时这些样式行会显示出来）。
                table_styles = set()

                def _collect_table_styles(tbl, acc):
                    for _row in tbl.rows:
                        for _cell in _row.cells:
                            for _p in _cell.paragraphs:
                                if _p.style and _p.style.name:
                                    acc.add(_p.style.name)
                            for _nt in _cell.tables:
                                _collect_table_styles(_nt, acc)

                for _t in doc.tables:
                    _collect_table_styles(_t, table_styles)

                # 「仅表格内出现」的样式 = 表格样式 - 顶层段落样式（正文/图片段落都算顶层）
                top_level_styles = text_styles | image_styles
                table_only = table_styles - top_level_styles
                # 「仅图片段落使用」的样式 = 图片段落样式 - 纯文本段落样式
                image_only = image_styles - text_styles
                styles.update(table_only)

                file_special_styles_map[source_file.name] = {
                    'table_only': sorted(table_only),
                    'image_only': sorted(image_only),
                    # [2026-10-22] 列表段落虚拟样式（'1 列表段落' / '● 列表段落'）：
                    # 供第3区「不配置列表段落样式」复选框判断是否显示、并决定隐藏哪些样式行。
                    'list_only': sorted(list_virtual_styles),
                }
                file_styles_map[source_file.name] = sorted(list(styles))
                if current_file_total == 0:
                    progress_bar.progress(min(idx * (100 / total_files) / 100, 1.0))

            elapsed = time.time() - start_time
            progress_bar.progress(1.0)
            status_text.text(f"[OK] 分析完成！耗时: {elapsed:.1f}秒")

            # 值与签名必须成对写：只写值不写签名，下次 rerun 又会重算一遍。
            upload_cache.save('file_styles_map', source_sig, file_styles_map)
            upload_cache.save('file_paragraph_counts', source_sig, file_paragraph_counts)
            upload_cache.save('file_special_styles_map', source_sig, file_special_styles_map)

            all_styles = set()
            for styles in file_styles_map.values():
                all_styles.update(styles)
            all_styles = sorted(list(all_styles))
            upload_cache.save('source_styles', source_sig, all_styles)
        else:
            file_styles_map = app_state.get_file_styles_map()
            file_paragraph_counts = st.session_state.get('file_paragraph_counts', {})
            all_styles = app_state.get_source_styles()
            progress_bar.progress(1.0)
            status_text.text("[OK] 已分析完成（使用缓存）")

        file_info = [(sf.name, file_paragraph_counts[sf.name]) for sf in current_source_files]
        total_paragraphs = sum(file_paragraph_counts.values())

        with st.expander(f"📄 源文档信息：{len(current_source_files)}个文件 | {len(all_styles)}种样式 | {total_paragraphs:,}段落", expanded=True):
            st.markdown(f"**✅ 已上传:** {len(current_source_files)} 个文件")
            st.markdown(f"**📋 检测到样式:** {len(all_styles)} 种 - {', '.join(all_styles[:10])}{'...' if len(all_styles) > 10 else ''}")
            st.markdown("**ℹ️ 文件详情：**")
            for fname, fpara in file_info:
                st.markdown(f"  • {fname}: {fpara:,} 个段落")
            st.markdown(f"**📊 总段落数:** {total_paragraphs:,}")
            if not st.session_state.get('show_download_buttons', False):
                if total_paragraphs > user_data.get('paragraphs_remaining', 0):
                    st.error(f"❌ 余额不足！需要 {total_paragraphs:,}，剩余 {user_data.get('paragraphs_remaining', 0):,}")

        # P1-1：源文档无标题样式引导提示
        # 这个检测会重写临时源文件并逐段解析，必须和源文档分析一样按签名缓存；
        # 否则每次点按钮/删文件都会把源文档再扫一遍（2026-12-05 系统性修复）。
        missing_map = upload_cache.load('source_missing_headings', source_sig)
        if missing_map is None:
            try:
                missing_map = detect_missing_heading_styles(current_source_files, user_id)
            except Exception as e:
                logger.warning(f"标题样式检测失败: {e}")
                missing_map = {}
            upload_cache.save('source_missing_headings', source_sig, missing_map)
        try:
            missing_files = [name for name, missing in missing_map.items() if missing]
            if missing_files:
                st.info(
                    "💡 检测到部分源文档未使用标题样式（如 1. / 1.1 / 1.1.1 编号标题以正文格式出现），"
                    "前往「🛠️ 工具箱 → 源文档标题预处理」可自动提取并修复标题级别。"
                )
        except Exception as e:
            logger.warning(f"标题样式检测失败: {e}")

    # ==================== 上传模板文档 ====================
    render_section_title("📋 上传模板文档")
    template_file = st.file_uploader(
        "选择模板文档（支持 .docx）",
        type=['docx'],
        help="用于定义目标样式的 Word 文档",
        key="template_uploader",
    )

    template_sig = upload_cache.file_signature(template_file)

    if template_file:
        # 旧实现每次页面 rerun 都无条件删 template_styles 并重写临时文件，
        # 于是删源文档 / 点转换 / 点下载都会让模板重新解析一遍（2026-12-05）。
        # 现在只有「模板真的换了」才失效；签名用 file_id，同名换文件也能识别。
        template_changed = st.session_state.get('last_template_id') != template_sig
        if template_changed:
            upload_cache.invalidate('template_styles')
            upload_cache.invalidate('template_style_count')
            st.session_state['last_template_id'] = template_sig
        temp_template = str(TEMP_DIR / f"temp_template_{user_id}.docx")
        # 转换结束会清理临时文件；文件不在了即使签名没变也要重建
        if template_changed or not os.path.exists(temp_template):
            with open(temp_template, 'wb') as f:
                f.write(template_file.getbuffer())
            logger.info("[REFRESH] 模板文件变化或临时文件缺失，已重建")
        app_state.set_current_temp_template(temp_template)
        app_state.set_last_template_name(template_file.name)
    else:
        # 模板文件被清空：清理模板路径状态与解析缓存，避免残留旧解析信息
        for key in ('template_styles', 'template_style_count'):
            upload_cache.invalidate(key)
        for key in ('current_temp_template', 'last_template_name', 'last_template_id'):
            app_state.delete_key(key)
        logger.info("[REFRESH] 模板文件已清空，清理模板解析缓存")

    current_temp_template = app_state.get_current_temp_template()
    last_template_name = app_state.get_last_template_name()

    if current_temp_template:
        need_analyze_template = not upload_cache.fresh(
            'template_styles', template_sig, st.session_state.get('template_styles'))
        template_progress_bar = st.progress(0)
        template_status_text = st.empty()

        if need_analyze_template:
            template_progress_bar.progress(0)
            template_status_text.text("[SEARCH] 正在分析模板样式...")
            template_progress_bar.progress(0.5)
            template_status_text.text("正在提取所有段落样式...")
            template_styles_list = get_template_styles_list(current_temp_template)
            template_progress_bar.progress(1.0)
            template_status_text.text(f"[OK] 已提取 {len(template_styles_list)} 个可选目标（样式 + 格式变体）！")
            upload_cache.save('template_styles', template_sig, template_styles_list)
        else:
            template_progress_bar.progress(1.0)
            template_status_text.text("[OK] 已分析完成（使用缓存）")

        template_styles = app_state.get_template_styles() or []
        with st.expander(f"📋 模板文档信息：{os.path.basename(current_temp_template)} | {len(template_styles)} 个可选目标", expanded=True):
            st.markdown(f"**✅ 已上传:** {os.path.basename(current_temp_template)}")
            st.markdown(f"**📋 检测到可选目标:** {len(template_styles)} 个 - {', '.join(template_styles[:10])}{'...' if len(template_styles) > 10 else ''}")
            st.caption(
                "提示：列表中形如「标题 1 + 四号, 段前: 0 磅, 段后: 0 磅, 行距: 1.5 倍行距」的条目，"
                "是模板段落上的「样式 + 直接格式」组合（Word 样式窗格里也能看到）。"
                "选中它作为目标时，转换后会与该示范段落格式保持一致。"
            )

        # P1-2：模板样式过多引导提示
        # count_template_styles 内部也会完整解析模板，同样按签名缓存（0 也是有效值）。
        style_count = upload_cache.load('template_style_count', template_sig)
        if style_count is None:
            try:
                style_count = count_template_styles(current_temp_template)
            except Exception as e:
                logger.warning(f"模板样式统计失败: {e}")
                style_count = 0
            upload_cache.save('template_style_count', template_sig, style_count)
        try:
            if style_count > TEMPLATE_STYLE_THRESHOLD:
                st.info(
                    f"💡 模板包含 {style_count} 种样式（超过 {TEMPLATE_STYLE_THRESHOLD} 种），"
                    "前往「🛠️ 工具箱 → 模板样式精简」可删除未使用样式，降低映射复杂度。"
                )
        except Exception as e:
            logger.warning(f"模板样式统计失败: {e}")

    # ==================== 转换配置 ====================
    st.markdown("---")
    render_section_title("⚙️ 转换配置")
    _load_user_defaults()

    #st.markdown("---")
    map_col1, map_col2 = st.columns([2, 8])
    with map_col1:
        if st.button("📊 配置样式映射", key="open_style_mapping_btn", use_container_width=True,
                     help="完整的配置流程（1.标题样式映射 2.应答句配置 3.样式映射 4.表格/图片/列表兜底，"
                          "插入提示语与祈使语气转换在第 2 区末尾）"):
            from components.dialogs.style_mapping import show_style_mapping_dialog
            show_style_mapping_dialog()
    with map_col2:
        if current_source_files and st.session_state.get('template_styles'):
            st.caption("点击按钮配置当前文件的样式映射（含应答句、插入提示语、祈使语气转换）")
        else:
            st.caption("上传源文档和模板文档后即可配置样式映射")

    # [2026-10-10] 原主页面「转换配置」区的两个配置（祈使语气转换 / 插入提示语）已并入
    # 样式映射对话框，成为**文件级**配置。此处仅取全局兜底值（供未配置过的文件使用）。
    do_answer = app_state.get_do_answer_config()
    list_bullet = st.session_state.get('list_bullet_config', '•')
    answer_text = app_state.get_answer_text_config()
    answer_style = app_state.get_answer_style_config()
    answer_mode = app_state.get_answer_mode_config()
    answer_source_style = app_state.get_answer_source_style_config()
    answer_copy_style = app_state.get_answer_copy_style_config()
    list_method = app_state.get_list_method_config()
    list_style = app_state.get_list_style_config()
    list_answer_method = app_state.get_list_answer_method_config()
    list_answer_style = app_state.get_list_answer_style_config()
    list_answer_bullet = app_state.get_list_answer_bullet_config()
    enable_list_style = app_state.get_enable_list_style_config()
    remove_chapter_label = app_state.get_remove_chapter_label_config()

    # ==================== 开始转换 ====================
    st.markdown("---")
    is_converting = st.session_state.get('is_converting', False)

    if is_converting:
        st.warning("⏳ **正在进行前台转换，请稍后...**\n\n转换期间无法进行其他操作，请耐心等待转换完成。")
        st.info("💡 转换完成后将自动恢复操作权限")
    else:
        if st.button("🚀 开始转换", type="primary", use_container_width=True):
            # [2026-10-22] 统一走 AppState.clear_conversion_results()。
            #   原来这里只清了逐文件结果 / 最近结果 / 下载开关，**漏了 conversion_summary**：
            #   若本次转换在早期分支就失败（还没走到写 summary 的地方），页面会继续挂着
            #   上一次的「🎉 转换完成！成功 N 个，失败 M 个」和「处理 X 个段落」，
            #   与本次的失败提示混在一起，容易误判。
            app_state.clear_conversion_results()

            progress_placeholder = st.empty()
            status_placeholder = st.empty()
            progress_bar = progress_placeholder.progress(0)

            current_source_files = st.session_state.get('current_source_files', None)
            current_temp_template = st.session_state.get('current_temp_template', None)

            if not current_source_files or not current_temp_template:
                st.error("❌ 请上传源文档和模板文档")
                status_placeholder.text("[ERROR] 验证失败：缺少文件")
                progress_bar.progress(0)
                st.stop()
            elif not os.path.exists(current_temp_template):
                st.error("❌ 文件上传失败，请重试")
                status_placeholder.text("[ERROR] 验证失败：文件上传错误")
                progress_bar.progress(0)
                st.stop()
            else:
                st.session_state.is_converting = True
                status_placeholder.text("⏳ 正在验证输入...")
                progress_bar.progress(5)

            # 每次点击都从当前上传对象重建临时文件并重新统计，不能复用旧缓存。
            file_paragraph_counts = {}
            file_info = []
            total_paragraphs = 0
            for source_file in current_source_files:
                temp_source = str(TEMP_DIR / f"temp_source_{user_id}_{source_file.name}")
                with open(temp_source, 'wb') as f:
                    f.write(source_file.getbuffer())
                paragraphs = count_paragraphs(temp_source)
                file_paragraph_counts[source_file.name] = paragraphs
                total_paragraphs += paragraphs
                file_info.append((source_file.name, paragraphs))

            app_state.set_file_paragraph_counts(file_paragraph_counts)

            # 转换开始前重新读取余额，避免页面缓存导致余额不足仍可转换。
            from data_manager import load_user_data
            latest_user_data = load_user_data(user_id)
            if latest_user_data:
                user_data = latest_user_data
                st.session_state.user_data = latest_user_data
            remaining_paragraphs = user_data.get('paragraphs_remaining', 0)
            if total_paragraphs > remaining_paragraphs:
                st.session_state.is_converting = False
                progress_bar.progress(0)
                status_placeholder.text("[ERROR] 额度不足，已停止转换")
                st.error(
                    f"❌ 额度不足！本次需要 {total_paragraphs:,} 段，"
                    f"当前剩余 {remaining_paragraphs:,} 段。"
                )
                st.stop()

            progress_bar.progress(10)
            status_placeholder.text("⏳ 准备转换...")

            source_files_info = []
            for fname, fpara in file_info:
                temp_source = str(TEMP_DIR / f"temp_source_{user_id}_{fname}")
                source_files_info.append((fname, temp_source, fpara))

            config = {
                # [2026-10-10] 祈使语气转换已改为按文件配置，此处记录全局兜底值（仅作转换记录用）
                'do_mood': app_state.get_do_mood_config(),
                'answer_text': answer_text,
                'answer_style': answer_style,
                'list_bullet': list_bullet if list_bullet else "—",
                'do_answer_insertion': do_answer,
                'answer_mode': answer_mode,
                'answer_source_style': answer_source_style,
                'answer_copy_style': answer_copy_style,
                'list_method': list_method,
                'list_style': list_style,
                'list_answer_method': list_answer_method,
                'list_answer_style': list_answer_style,
                'list_answer_bullet': list_answer_bullet,
                'remove_chapter_label': remove_chapter_label,
                'custom_style_map': st.session_state.get('style_mapping', None),
            }

            try:
                status_placeholder.text("⏳ 正在初始化转换器...")
                progress_bar.progress(10)
                _conv_progress_ts = [0.0]

                # 注入用户自定义语气规则（无配置时用默认规则）
                from data_manager import get_tone_rules
                from doc_converter import DocumentConverter
                user_tone_rules = get_tone_rules(user_id)
                # [2026-11-26] 备用文件名后缀统一北京时间（未传时 DocumentConverter 默认也是）
                converter = DocumentConverter(tone_rules=user_tone_rules,
                                              tzinfo=get_user_tzinfo())
                progress_bar.progress(10)

                output_files = []
                success_count = 0
                fail_count = 0
                total_success_paragraphs = 0

                if 'conversion_file_results' not in st.session_state:
                    st.session_state.conversion_file_results = []

                for idx, source_file_obj in enumerate(current_source_files):
                    base_name = os.path.splitext(source_file_obj.name)[0]
                    # [2026-11-26] 用固定北京时间，不用服务器时间（datetime.now()）。
                    # 云端服务器是 UTC，直接 now() 会让文件名差 8 小时。
                    output_filename = f"result_{base_name}_{local_stamp()}.docx"
                    # [FIX 2026-09-15] 原来写的是相对路径 os.path.join("conversion_results", ...)，
                    # 落点取决于进程 cwd（项目根），与 FileManager 扫描的 temp/conversion_results 不一致。
                    # 现统一用 config.RESULTS_DIR（= temp/conversion_results）。
                    output_file = str(RESULTS_DIR / output_filename)
                    temp_source = str(TEMP_DIR / f"temp_source_{user_id}_{source_file_obj.name}")

                    if not os.path.exists(temp_source):
                        logger.warning(f"临时文件 {temp_source} 不存在，从 UploadedFile 重新创建")
                        for sf in st.session_state.current_source_files:
                            if sf.name == source_file_obj.name:
                                with open(temp_source, 'wb') as f:
                                    f.write(sf.getbuffer())
                                break

                    file_paragraphs = 0
                    for fname, fpara in file_info:
                        if fname == source_file_obj.name:
                            file_paragraphs = fpara
                            break

                    status_placeholder.text(f" 正在转换第 {idx + 1}/{len(current_source_files)} 个文件 {source_file_obj.name} ({file_paragraphs:,} 段落)")

                    file_mapping = None
                    file_mapping_data = {}
                    file_tbl_img_config = {}
                    file_list_config = {}
                    # [2026-09-19] 标题编号清理开关（Step 1「清理编号」复选框），
                    # 与样式映射同为「文件级 → 默认集」两级回退；都没有时空表 = 全部清理。
                    file_clean_numbering = {}
                    file_hint_config = {}
                    file_mood_config = {}
                    if 'file_style_mappings' in st.session_state and source_file_obj.name in st.session_state.file_style_mappings:
                        file_mapping_data = st.session_state.file_style_mappings[source_file_obj.name]
                        file_mapping = {k: v for k, v in file_mapping_data.items() if not k.startswith('_')}
                        file_tbl_img_config = file_mapping_data.get('_table_image_style', {})
                        file_list_config = file_mapping_data.get('_list_config', {})
                        file_clean_numbering = file_mapping_data.get('_clean_numbering') or {}
                        file_hint_config = file_mapping_data.get('_hint_config') or {}
                        file_mood_config = file_mapping_data.get('_mood_config') or {}

                    if not file_mapping:
                        default_style_map = st.session_state.file_style_mappings.get('_default_style_map', {})
                        if default_style_map:
                            file_mapping = {k: v for k, v in default_style_map.items() if not k.startswith('_')}
                            if file_mapping:
                                st.info(f"📋 {source_file_obj.name}: 使用默认样式映射 ({len(file_mapping)} 个样式)")

                    if not file_tbl_img_config:
                        file_tbl_img_config = st.session_state.file_style_mappings.get('_default_tbl_img_config', {})
                    if not file_list_config:
                        file_list_config = st.session_state.file_style_mappings.get('_default_list_config', {})
                    if not file_clean_numbering:
                        file_clean_numbering = st.session_state.file_style_mappings.get('_default_clean_numbering', {}) or {}

                    # [2026-10-10] 插入提示语 / 祈使语气转换：文件级 → 默认集 → 全局兜底
                    if not file_hint_config:
                        file_hint_config = (st.session_state.file_style_mappings.get('_default_hint_config')
                                            or st.session_state.file_style_mappings.get('_default_hint_settings')
                                            or {})
                    if not file_mood_config:
                        file_mood_config = st.session_state.file_style_mappings.get('_default_mood_config', {}) or {}

                    # [2026-10-10] 应答句配置 / 清除章节标签：文件级 → 默认集 → 全局兜底
                    _file_answer_cfg, file_remove_chapter_label = _resolve_file_answer_and_label(
                        file_mapping_data, st.session_state.file_style_mappings,
                        do_answer=do_answer, answer_text=answer_text,
                        answer_style=answer_style, answer_mode=answer_mode,
                        answer_source_style=answer_source_style,
                        answer_copy_style=answer_copy_style,
                    )
                    _file_do_answer = _file_answer_cfg['do_answer']
                    _file_answer_text = _file_answer_cfg['answer_text']
                    _file_answer_style = _file_answer_cfg['answer_style']
                    _file_answer_mode = _file_answer_cfg['answer_mode']
                    # [2026-10-11] answer_source_style / answer_copy_style 已随
                    # 第 2 区两个下拉删除而废弃，不再传给转换引擎。

                    # [2026-10-22] 复选框默认值改为「不勾选」：文件级 → 默认集 → 默认 False
                    _file_skip_table = file_mapping_data.get('_skip_table_mapping')
                    if _file_skip_table is None:
                        _file_skip_table = st.session_state.file_style_mappings.get(
                            '_default_skip_table_mapping', False)
                    _file_skip_image = file_mapping_data.get('_skip_image_mapping')
                    if _file_skip_image is None:
                        _file_skip_image = st.session_state.file_style_mappings.get(
                            '_default_skip_image_mapping', False)
                    # [2026-10-22] 「不配置列表段落样式」：文件级 → 默认集 → 默认 False
                    _file_skip_list = file_mapping_data.get('_skip_list_mapping')
                    if _file_skip_list is None:
                        _file_skip_list = st.session_state.file_style_mappings.get(
                            '_default_skip_list_mapping', False)

                    _file_do_mood = bool(file_mood_config.get('do_mood',
                                        st.session_state.get('do_mood_config', True)))
                    _file_do_hint = bool(file_hint_config.get('do_hint',
                                        st.session_state.get('do_hint_config', False)))
                    # 插入提示语仅在「原文+应答句+应答原文」模式下生效（界面亦仅该模式下可配置）
                    if not (_file_do_answer and _file_answer_mode == 'copy_chapter'):
                        _file_do_hint = False
                    _file_hint_type = file_hint_config.get('hint_type', st.session_state.get('hint_type_config', 'text'))
                    _file_hint_text = file_hint_config.get('hint_text', st.session_state.get('hint_text_config', '招标文件原文'))
                    _file_hint_style = file_hint_config.get('hint_style', st.session_state.get('hint_style_config', 'Normal'))
                    _file_hint_image = (file_hint_config.get('hint_image_path')
                                        or st.session_state.get('hint_image_config'))

                    warnings_list = []
                    def warning_callback(msg):
                        warnings_list.append(msg)

                    def make_progress_callback(file_idx, total_files):
                        def callback(step, message):
                            base_progress = 10 + int((file_idx / total_files) * 70)
                            step_progress = int((step / 7) * (70 / total_files))
                            current_progress = min(base_progress + step_progress, 80)
                            _now = time.time()
                            if _now - _conv_progress_ts[0] >= 0.2:
                                _conv_progress_ts[0] = _now
                                progress_bar.progress(current_progress)
                                status_placeholder.text(f"⏀{message}")
                        return callback

                    source_styles_for_file = st.session_state.file_styles_map.get(source_file_obj.name, None)

                    file_table_answer_style = file_tbl_img_config.get('table_answer_style') or st.session_state.get('table_answer_style_config', '')
                    file_image_answer_style = file_tbl_img_config.get('image_answer_style') or st.session_state.get('image_answer_style_config', '')

                    _list_bullet = file_list_config.get('bullet', list_bullet if list_bullet else "—")
                    _list_method = file_list_config.get('method', list_method)
                    _list_style = file_list_config.get('style', list_style)
                    _list_answer_method = file_list_config.get('answer_method', list_answer_method)
                    _list_answer_style = file_list_config.get('answer_style', list_answer_style)
                    _list_answer_bullet = file_list_config.get('answer_bullet', list_answer_bullet)
                    _enable_list_style = file_list_config.get('enable_list', enable_list_style)

                    success, actual_file, msg = converter.full_convert(
                        source_file=temp_source,
                        template_file=current_temp_template,
                        output_file=output_file,
                        custom_style_map=file_mapping,
                        do_mood=_file_do_mood,
                        answer_text=_file_answer_text,
                        answer_style=_file_answer_style,
                        table_answer_style=file_table_answer_style,
                        list_bullet=_list_bullet,
                        list_method=_list_method,
                        list_style=_list_style,
                        list_answer_method=_list_answer_method,
                        list_answer_style=_list_answer_style,
                        list_answer_bullet=_list_answer_bullet,
                        do_answer_insertion=_file_do_answer,
                        answer_mode=_file_answer_mode,
                        do_hint_insertion=_file_do_hint,
                        hint_type=_file_hint_type,
                        hint_text=_file_hint_text,
                        hint_image_path=_file_hint_image,
                        hint_style=_file_hint_style,
                        progress_callback=make_progress_callback(idx, len(current_source_files)),
                        warning_callback=warning_callback,
                        source_styles_cache=source_styles_for_file,
                        table_style_override=file_tbl_img_config.get('table_style') or st.session_state.get('table_style_config', 'Body Text'),
                        enable_table_style=file_tbl_img_config.get('enable_table_style', st.session_state.get('enable_table_style_config', False)),
                        image_style_override=file_tbl_img_config.get('image_style') or st.session_state.get('image_style_config', 'Body Text'),
                        enable_image_style=file_tbl_img_config.get('enable_image_style', st.session_state.get('enable_image_style_config', False)),
                        remove_chapter_label=file_remove_chapter_label,
                        enable_list_style=_enable_list_style,
                        clean_numbering_map=file_clean_numbering,
                        skip_table_mapping=_file_skip_table,
                        skip_image_mapping=_file_skip_image,
                        skip_list_mapping=_file_skip_list,
                    )

                    if success:
                        output_files.append(actual_file)
                        success_count += 1
                        total_success_paragraphs += file_paragraphs
                        st.session_state.conversion_file_results.append({
                            'name': source_file_obj.name,
                            'status': 'success',
                            'paragraphs': file_paragraphs,
                            'warnings': warnings_list.copy(),
                        })
                    else:
                        fail_count += 1
                        st.session_state.conversion_file_results.append({
                            'name': source_file_obj.name,
                            'status': 'fail',
                            'msg': msg,
                        })

                progress_bar.progress(90)

                if success_count > 0:
                    progress_bar.progress(100)
                    conversion_record = {
                        # [2026-11-26] 转换历史里显示给用户看的时间，同样用固定北京时间
                        'time': now_local().strftime('%Y-%m-%d %H:%M:%S'),
                        'files': len(current_source_files),
                        'success': success_count,
                        'failed': fail_count,
                        'paragraphs_charged': total_success_paragraphs,
                        'mode': 'foreground',
                    }

                    # 1) 任务日志（保持原有行为：supabase 模式下为空实现，api 模式写 ConversionTask）
                    from data_manager import add_conversion_record, apply_conversion_result
                    add_conversion_record(
                        files_count=len(current_source_files),
                        success_count=success_count,
                        failed_count=fail_count,
                        user_id=user_id,
                        paragraphs=total_success_paragraphs,
                    )

                    # 2) [FIX 计数非原子] 计费与转换历史改为**数据库侧原子落账**。
                    #    原写法是"先在内存改 user_data，再由 save_user_data 整行覆盖写回"，
                    #    同一账号在两个标签页/两个会话并发时会互相回滚（丢失更新）。
                    #    现在计数字段由一条 UPDATE 完成，历史只追加该列。
                    fresh_user_data = apply_conversion_result(
                        user_id,
                        paragraphs_charged=total_success_paragraphs,
                        success_count=success_count,
                        record=conversion_record,
                    )
                    if fresh_user_data:
                        user_data = fresh_user_data
                        st.session_state.user_data = fresh_user_data
                        st.session_state.user_data_stale = False
                    else:
                        # 落账失败：不伪造界面数字，标记缓存失效让下次 rerun 重新拉取真实值
                        logger.error(
                            f"[FIX] 转换结果落账失败，额度可能未正确扣减: "
                            f"user={user_id}, paragraphs={total_success_paragraphs}"
                        )
                        st.session_state.user_data_stale = True

                    if 'recent_results' not in st.session_state:
                        st.session_state.recent_results = []
                    for output_file in output_files:
                        if os.path.exists(output_file):
                            st.session_state.recent_results.append({
                                'path': output_file,
                                'name': os.path.basename(output_file),
                                # [2026-11-26] 与文件名保持一致，用固定北京时间
                                'time': now_local().strftime('%Y-%m-%d %H:%M:%S'),
                            })

                    st.session_state.is_converting = False
                    st.session_state.conversion_summary = {
                        'success_count': success_count,
                        'fail_count': fail_count,
                        'total_paragraphs': total_success_paragraphs,
                    }

                    try:
                        from file_manager import get_file_manager
                        fm = get_file_manager()
                        fm.cleanup_temp_files(user_id)
                    except Exception as cleanup_error:
                        logger.warning(f"临时文件清理失败（不影响转换结果）{cleanup_error}")

                    st.session_state.show_download_buttons = True
                    st.rerun()
                else:
                    status_placeholder.text("[ERROR] 转换失败")
                    progress_bar.progress(100)
                    st.session_state.is_converting = False
                    st.session_state.conversion_summary = {
                        'success_count': success_count,
                        'fail_count': fail_count,
                        'total_paragraphs': total_success_paragraphs,
                    }
                    st.session_state.show_download_buttons = True
                    st.error("❌ 所有文件转换失败，请检查错误信息")
                    st.info("💡 请查看下方的具体错误提示，修正后重试")
                    st.rerun()

            except Exception as e:
                st.session_state.is_converting = False
                error_msg = f"发生错误: {str(e)}"
                st.error(error_msg)
                if 'conversion_file_results' not in st.session_state or not st.session_state.conversion_file_results:
                    st.session_state.conversion_file_results = []
                    for source_file_obj in st.session_state.get('current_source_files', []):
                        st.session_state.conversion_file_results.append({
                            'name': source_file_obj.name,
                            'status': 'fail',
                            'msg': f"系统异常: {error_msg}",
                        })
                st.session_state.conversion_summary = {
                    'success_count': 0,
                    'fail_count': len(st.session_state.get('current_source_files', [])),
                    'total_paragraphs': 0,
                }
                st.session_state.show_download_buttons = True
                import traceback
                with st.expander("📋 查看详细错误堆栈"):
                    st.code(traceback.format_exc())
                st.rerun()

    # ==================== 下载结果 ====================
    if st.session_state.get('show_download_buttons', False):
        if st.session_state.get('conversion_summary'):
            summary = st.session_state.conversion_summary
            st.success(f"🎉 转换完成！成功 {summary['success_count']} 个，失败: {summary['fail_count']} 个")
            if summary['fail_count'] > 0:
                st.warning(f"⚠️ 有 {summary['fail_count']} 个文件转换失败")
            st.info(f"处理 {summary['total_paragraphs']:,} 个段落")

        for result in st.session_state.get('conversion_file_results', []):
            if result['status'] == 'success':
                st.success(f"✅ {result['name']} 转换成功")
                if result.get('warnings'):
                    ole_fail_count = sum(1 for w in result['warnings'] if '无法自动提取预览图' in w)
                    if ole_fail_count > 0:
                        st.warning(
                            f"⚠️ **{result['name']}** 文件中有 {ole_fail_count} 个 OLE 对象无法自动转换，"
                            f"已在文档相应位置标注「[OLE对象，请手动复制]」，请手动处理。"
                        )
            else:
                st.error(f"❌ {result['name']} 转换失败: {result.get('msg', '')}")

        render_section_title("📥 下载转换结果")
        for idx, file_info in enumerate(st.session_state.get('recent_results', [])):
            if os.path.exists(file_info['path']):
                with open(file_info['path'], 'rb') as f:
                    col1, col2 = st.columns([3, 1])
                    with col1:
                        st.download_button(
                            label=f"[DOWNLOAD] 下载: {file_info['name']}",
                            data=f.read(),
                            file_name=file_info['name'],
                            mime="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                            use_container_width=True,
                            key=f"download_recent_{file_info['name']}",
                        )
                    with col2:
                        # [TZ 2026-11-24] 统一走 format_local()，不再裸拼字符串
                        st.caption(f"转换时间: {format_local(file_info.get('time', ''))}")
            else:
                st.warning(f"⚠️ 文件已过期或不存在: {file_info['name']}")

        st.markdown("---")

    # ==================== 使用说明 ====================
    _render_usage_instructions()
