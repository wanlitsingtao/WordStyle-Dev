# -*- coding: utf-8 -*-
"""
模板样式精简交互组件（T04 / 工具箱标签：模板样式精简）
上传分析（总样式/已使用/未使用）+ 精简方式选择 + 样式清单保留/删除单选 + 精简与下载。
分析结果按上传签名缓存（upload_cache），避免每次交互重解析；
「开始精简」只做精简、不下载，下载统一由下方唯一的 st.download_button 承担。
分析、精简均带进度条（按真实处理进度节流推进，对齐文档转换页，不静止、不阻塞）。
"""
import logging
import os
import time

import streamlit as st

import upload_cache
from style_cleaner import StyleCleaner

logger = logging.getLogger('WordStyle')


def visible_styles_when_kept_only(styles, delete_map, kept_only):
    """按「显示保留样式」开关筛出清单要显示的行（纯函数，不含 Streamlit 依赖）。

    只有「操作」列真的显示为「保留」的行才算保留：
      - 快照行显示「不可删除」，不是保留 → 勾选后隐藏；
      - delete_map 记的是该行的删除选择，False 即操作为保留。
    未勾选时原样返回全部行（顺序不变）。筛选只影响显示，delete_map 本身不改。
    """
    if not kept_only:
        return list(styles or [])
    return [
        s for s in (styles or [])
        if not s.get('snapshot') and not delete_map.get(s['style_id'], False)
    ]


@st.fragment
def render_style_cleanup():
    """渲染样式精简交互区（@st.fragment 局部刷新）。"""
    st.markdown(
        "分析模板文档中所有段落样式，删除未被使用的样式，"
        "仅保留实际使用的样式，降低样式映射配置复杂度。"
    )
    st.caption(
        "清单覆盖模板全部样式类型（段落 / 字符 / 表格 / 列表），再加"
        "「样式 + 直接格式」快照。其中段落样式与快照同「📊 配置样式映射」下拉"
        "同源同序；字符 / 表格 / 列表样式仅在精简清单中出现（转换目标仍只用段落样式）。"
    )

    user_id = st.session_state.get('user_id', 'default')

    uploaded = st.file_uploader(
        "上传模板文档（支持 .docx）",
        type=['docx'],
        key="style_cleanup_uploader",
    )

    if uploaded is None:
        # 文件被清空：值与签名一起清掉，不留"签名还在、值没了"的脏状态
        upload_cache.invalidate('style_cleanup_analysis')
        st.session_state.pop('sc_last_sig', None)
        st.info("📤 上传模板文档后自动分析样式使用情况。")
        return

    # 上传派生的分析结果按签名缓存（file_id + 文件名 + 字节数）：
    # @st.fragment 内每次交互（切精简方式、点精简、点下载）都会重跑函数体，
    # 旧实现把 analyze_styles 裸放在函数体里，于是每次交互都把文档重解析一遍。
    # 签名一致直接复用，只有换文件（含同名换文件）才重算。
    sig = upload_cache.file_signature(uploaded)
    changed = st.session_state.get('sc_last_sig') != sig
    if changed:
        upload_cache.invalidate('style_cleanup_analysis')
        st.session_state['sc_last_sig'] = sig

    from config import TEMP_DIR
    temp_path = str(TEMP_DIR / f"temp_style_cleanup_{user_id}.docx")
    # 临时文件只在换文件或文件缺失时重写，避免每次 rerun 都覆写磁盘
    if changed or not os.path.exists(temp_path):
        with open(temp_path, 'wb') as f:
            f.write(uploaded.getbuffer())

    # ===== 分析阶段（带进度条；命中缓存则直接显示完成）=====
    analyze_bar = st.progress(0)
    analyze_status = st.empty()
    analysis = upload_cache.load('style_cleanup_analysis', sig)

    if analysis is None:
        _analyze_ts = [0.0]

        def _on_analyze_progress(done, total):
            frac = done / total if total else 0.0
            _now = time.time()
            if frac >= 1.0 or _now - _analyze_ts[0] >= 0.1:
                _analyze_ts[0] = _now
                analyze_bar.progress(min(frac, 1.0))
                analyze_status.caption(f"🔍 正在分析样式… {done}/{total} 段")

        try:
            analysis = StyleCleaner.analyze_styles(temp_path, progress_callback=_on_analyze_progress)
        except Exception as e:
            st.error(f"❌ 文档解析失败：{e}")
            return
        upload_cache.save('style_cleanup_analysis', sig, analysis)
        analyze_bar.progress(1.0)
        analyze_status.caption("✅ 分析完成")
    else:
        analyze_bar.progress(1.0)
        analyze_status.caption("✅ 分析完成（使用缓存）")

    styles = analysis.get("styles", [])
    # 「总样式」= 清单条目总数（真实样式 + 快照），与下方清单长度一致；
    # 其余指标仍只统计真实样式（快照单列为「格式快照」）。
    total = analysis.get("total_with_snapshot", analysis.get("total", 0))
    builtin_count = analysis.get("builtin_count", 0)
    custom_count = analysis.get("custom_count", 0)
    used = analysis.get("used", 0)
    unused = analysis.get("unused", 0)
    cleanable = analysis.get("cleanable", 0)
    snapshot_count = analysis.get("snapshot_count", 0)

    # 统计指标（自定义卡片，字号比原生 st.metric 大一倍，避免全局 CSS 影响其它页面）
    st.markdown(
        """
<style>
.sc-metric-card {
    background: #ffffff;
    border: 1px solid #e0e3e8;
    border-radius: 8px;
    padding: 16px 8px;
    text-align: center;
}
.sc-metric-label {
    font-size: 1.1rem;
    color: #555555;
    margin-bottom: 8px;
}
.sc-metric-value {
    font-size: 2.4rem;
    font-weight: 700;
    color: #1f2937;
    line-height: 1.2;
}
</style>
""",
        unsafe_allow_html=True,
    )
    metric_cols = st.columns(7)
    metric_items = [
        ("总样式", total),
        ("自定义样式", custom_count),
        ("内置样式", builtin_count),
        ("格式快照", snapshot_count),
        ("使用样式", used),
        ("未使用样式", unused),
        ("可清理样式", cleanable),
    ]
    for col, (label, value) in zip(metric_cols, metric_items):
        with col:
            st.markdown(
                f'<div class="sc-metric-card">'
                f'<div class="sc-metric-label">{label}</div>'
                f'<div class="sc-metric-value">{value}</div>'
                f'</div>',
                unsafe_allow_html=True,
            )

    st.caption(
        f"总样式 = 全部真实样式 {analysis.get('total_all_styles', analysis.get('total', 0))}"
        f" + 格式快照 {snapshot_count}（段落 {analysis.get('type_counts', {}).get('段落', 0)} / "
        f"字符 {analysis.get('type_counts', {}).get('字符', 0)} / "
        f"表格 {analysis.get('type_counts', {}).get('表格', 0)} / "
        f"列表 {analysis.get('type_counts', {}).get('列表', 0)}）；"
        "「使用 / 未使用 / 可清理」统计全部真实样式，快照不可删除。"
    )

    st.markdown("---")

    # 精简方式选择（单选）+ 精简按钮
    # 按钮只做精简、不下载；下载统一走下方唯一的 st.download_button，
    # 与转换页「开始转换 → 下载」的交互保持一致（2026-12-06）。
    mode_row = st.columns([3, 1.5])
    with mode_row[0]:
        mode = st.radio(
            "精简方式",
            options=["删除全部未使用", "自定义配置"],
            horizontal=True,
            key="style_cleanup_mode",
        )
    with mode_row[1]:
        do_cleanup = st.button(
            "🧹 开始精简",
            key="sc_process",
            type="primary",
            use_container_width=True,
        )

    # 初始化/同步删除选择状态（默认：已使用或内置 → 保留，未使用 → 删除）
    # 用 file_id 唯一标识一次上传，避免重新上传同一文件时沿用旧的下载结果。
    detect_key = f"{getattr(uploaded, 'file_id', '')}_{uploaded.name}_{uploaded.size}_{len(styles)}"
    st.session_state.setdefault('style_cleanup_detect_key', '')
    if st.session_state.get('style_cleanup_detect_key') != detect_key:
        st.session_state.style_cleanup_detect_key = detect_key
        st.session_state.style_cleanup_delete = {
            s["style_id"]: (s["usage_count"] == 0 and not s["protected"])
            for s in styles
        }
        # 清除旧的逐行单选状态，确保新文档按默认规则重新渲染
        for s in styles:
            st.session_state.pop(f"sc_action_{s['style_id']}", None)
        st.session_state.pop('style_cleanup_result', None)

    delete_map = st.session_state.style_cleanup_delete

    # 精简执行 + 下载结果：紧跟"开始精简"按钮下方展示，避免用户误以为没有反应
    if do_cleanup:
        if mode == "删除全部未使用":
            delete_ids = [
                s["style_id"]
                for s in styles
                if s["usage_count"] == 0 and not s["protected"]
            ]
        else:
            delete_ids = [sid for sid, flag in delete_map.items() if flag]

        if not delete_ids:
            st.warning("⚠️ 未选择任何要删除的样式。")
        else:
            out_path = str(TEMP_DIR / f"style_cleaned_{user_id}.docx")

            # ===== 精简阶段（带进度条，按阶段推进）=====
            cleanup_bar = st.progress(0)
            cleanup_status = st.empty()
            _cleanup_ts = [0.0]

            def _on_cleanup_progress(done, total):
                frac = done / total if total else 0.0
                _now = time.time()
                if frac >= 1.0 or _now - _cleanup_ts[0] >= 0.1:
                    _cleanup_ts[0] = _now
                    cleanup_bar.progress(min(frac, 1.0))
                    cleanup_status.caption(f"🧹 正在精简样式… {int(frac * 100)}%")

            try:
                result = StyleCleaner.cleanup_styles(
                    temp_path, out_path, delete_ids,
                    progress_callback=_on_cleanup_progress,
                )
            except Exception as e:
                st.error(f"❌ 精简失败：{e}")
            else:
                cleanup_bar.progress(1.0)
                cleanup_status.caption("✅ 精简完成")
                st.session_state.style_cleanup_result = {
                    "path": out_path,
                    "name": f"样式精简_{uploaded.name}",
                    "deleted": result.get("deleted", 0),
                    "skipped_protected": result.get("skipped_protected", 0),
                    "repointed": result.get("repointed", 0),
                    "message": result.get("message", ""),
                }

    result = st.session_state.get('style_cleanup_result')
    if result and os.path.exists(result["path"]):
        st.success(f"✅ 精简完成！{result['message']}")
        with open(result["path"], 'rb') as f:
            st.download_button(
                label=f"⬇️ 下载精简后的模板（{result['name']}）",
                data=f.read(),
                file_name=result["name"],
                mime="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                use_container_width=True,
                key="style_cleanup_download",
            )
        st.info("💡 建议将精简后的文档作为模板上传到「📄 文档转换」页。")

    # 自定义配置：展示全部样式清单，每行提供 保留/删除 单选
    if mode == "自定义配置":
        st.markdown("---")
        if snapshot_count:
            st.caption(
                f"真实样式在前（段落 → 字符 → 表格 → 列表），其后是 {snapshot_count} 个"
                "「样式 + 直接格式」快照（🔒 不可删除，仅作提示；"
                "使用次数 = 该格式组合在文档中出现的段落数）。"
            )

        # [2026-12-09] 「显示保留样式」只筛显示，不碰 delete_map：
        # 精简范围仍由用户此前逐行选的保留/删除决定，勾选后点「开始精简」结果不变。
        show_kept_only = st.checkbox(
            "显示保留样式",
            key="sc_show_kept_only",
            help="勾选后清单只显示操作为「保留」的样式；快照「不可删除」不显示。"
                 "只影响显示，不改变实际精简范围。",
        )
        visible_styles = visible_styles_when_kept_only(styles, delete_map, show_kept_only)
        if show_kept_only:
            st.caption(
                "已勾选「显示保留样式」：仅显示操作为「保留」的样式；"
                "快照「不可删除」不显示，实际精简范围不变。"
            )

        if show_kept_only and not visible_styles:
            st.info("当前没有操作为「保留」的样式；取消勾选可查看全部样式。")
        else:
            h = st.columns([3.2, 1.8, 1.0, 3.0])
            h[0].markdown("**样式名称**")
            h[1].markdown("**使用情况**")
            h[2].markdown("**使用次数**")
            h[3].markdown("**操作**")

            for s in visible_styles:
                sid = s["style_id"]
                is_snapshot = bool(s.get("snapshot"))
                c_name, c_status, c_count, c_action = st.columns([3.2, 1.8, 1.0, 3.0])
                with c_name:
                    if is_snapshot:
                        st.markdown(f"🔒 {s['name']}")
                    else:
                        lock = "🔒" if s["protected"] else ""
                        style_type = s.get("type") or "段落"
                        tag = "" if style_type == "段落" else f"〔{style_type}〕"
                        st.markdown(f"{lock} {s['name'] or sid}{tag}")
                with c_status:
                    # 与内置样式同一套写法：先给「使用 / 未使用」，再用括号注明条目种类
                    status = "使用" if s["usage_count"] > 0 else "未使用"
                    if is_snapshot:
                        status += "（快照）"
                    elif s["builtin"]:
                        status += "（内置）"
                    st.caption(status)
                with c_count:
                    st.caption(str(s["usage_count"]))
                with c_action:
                    if is_snapshot:
                        # 快照是「样式 + 直接格式」的组合，不是文档里的真实样式，没有 styleId 可删
                        st.caption("不可删除")
                        delete_map[sid] = False
                    else:
                        action = st.radio(
                            "操作",
                            options=["保留", "删除"],
                            index=1 if delete_map.get(sid, False) else 0,
                            horizontal=True,
                            key=f"sc_action_{sid}",
                            label_visibility="collapsed",
                            disabled=s["protected"],
                        )
                        if s["protected"]:
                            delete_map[sid] = False
                        else:
                            delete_map[sid] = (action == "删除")
    else:
        st.caption(f"将删除全部未使用且非最小保留的样式，共 {cleanable} 个。")
