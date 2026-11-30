# -*- coding: utf-8 -*-
"""
技术支持页（T03 / 从 app.py 迁移；2026-11-23 按需求改造）
技术支持二维码 / 留言 / 留言列表 / 点赞。
"""
import json
import logging
from pathlib import Path

import streamlit as st

from state import app_state
from utils import sanitize_html
# [2026-11-26] 存储与展示统一为固定北京时间（UTC+08:00）；今/历史数据一律走
# format_local() 换算；排序用 sort_key_ts() 安全键（带偏移的 ISO 串不能直接比字符串）。
# now_utc_iso 是兼容别名，语义已是北京时间。
from user_tz import now_beijing_iso, format_local, sort_key_ts

logger = logging.getLogger('WordStyle')

COMMENTS_FILE = Path("comments_data.json")

# 技术支持二维码（2026-11-23 需求变更：替代原统计指标区）。
# resource 下图片一律用 __file__ 拼绝对路径 —— 按 cwd 拼在云端偶发读不到（同 sidebar 的 gzh.png 口径）。
SUPPORT_IMAGE_PATH = Path(__file__).resolve().parent.parent / "resource" / "support.jpg"


def load_comments():
    """加载评论数据（优先从API获取）"""
    from config import BACKEND_URL, DATA_SOURCE

    if BACKEND_URL and DATA_SOURCE == 'api':
        try:
            import requests
            api_url = f"{BACKEND_URL.rstrip('/')}/api/comments/comments/list?limit=100"
            response = requests.get(api_url, timeout=10)
            response.raise_for_status()
            comments = response.json()
            for c in comments:
                if isinstance(c.get('id'), str) and len(c['id']) > 20:
                    c['display_id'] = c['id'][:8]
            return comments
        except Exception as e:
            logger.error(f"[ERROR] API加载评论失败: {e}，降级到本地文件")

    if COMMENTS_FILE.exists():
        with open(COMMENTS_FILE, 'r', encoding='utf-8') as f:
            try:
                return json.load(f)
            except Exception:
                return []
    return []


def save_comments(comments):
    """保存评论数据"""
    with open(COMMENTS_FILE, 'w', encoding='utf-8') as f:
        json.dump(comments, f, ensure_ascii=False, indent=2)


def add_comment(username, content, rating=5):
    """添加新评论（使用API提交到数据库）"""
    from config import BACKEND_URL, DATA_SOURCE

    if BACKEND_URL and DATA_SOURCE == 'api':
        try:
            import requests
            api_url = f"{BACKEND_URL.rstrip('/')}/api/comments/comments/submit"
            logger.info(f"[INFO] 尝试调用API: {api_url}")
            response = requests.post(
                api_url,
                json={
                    'username': username or f'用户{app_state.get_user_id()[:6]}',
                    'content': content,
                    'rating': rating,
                    'user_id': app_state.get_user_id()
                },
                timeout=10
            )
            logger.info(f"[INFO] API响应状态码: {response.status_code}")

            if response.status_code == 200:
                result = response.json()
                new_comment = {
                    'id': result.get('id'),
                    'username': result.get('username'),
                    'content': result.get('content'),
                    'rating': result.get('rating'),
                    'timestamp': result.get('timestamp'),
                    'likes': result.get('likes', 0),
                    'user_id': result.get('user_id')
                }
                comments = load_comments()
                comments.append(new_comment)
                save_comments(comments)
                logger.info("[SUCCESS] 评论已成功写入数据库并同步到本地")
                return new_comment
            else:
                error_detail = response.json().get('detail', '未知错误')
                logger.error(f"[ERROR] API返回错误状态码 {response.status_code}: {error_detail}")
                raise Exception(f"数据库写入失败: {error_detail}")
        except Exception as e:
            logger.error(f"[ERROR] API提交评论失败: {e}，降级到本地存储")

    # 本地/Supabase 模式：使用本地存储（兜底逻辑）
    comments = load_comments()
    new_comment = {
        'id': len(comments) + 1,
        'username': username or f'用户{app_state.get_user_id()[:6]}',
        'content': content,
        'rating': rating,
        'timestamp': now_beijing_iso(),
        'likes': 0,
        'user_id': app_state.get_user_id()
    }
    comments.append(new_comment)
    save_comments(comments)
    logger.info("[SUCCESS] 评论已保存到本地文件")
    return new_comment


def like_comment(comment_id):
    """点赞评论（API模式下同步到数据库，保持数据一致性）"""
    from config import BACKEND_URL, DATA_SOURCE

    if BACKEND_URL and DATA_SOURCE == 'api':
        try:
            import requests
            api_url = f"{BACKEND_URL.rstrip('/')}/api/comments/comments/like/{comment_id}"
            response = requests.put(api_url, timeout=10)
            response.raise_for_status()
            logger.info(f"[OK] 评论 {comment_id} 点赞成功（已同步到数据库）")
            return
        except Exception as e:
            logger.error(f"[ERROR] API点赞失败: {e}，降级到本地文件")

    comments = load_comments()
    for comment in comments:
        if comment['id'] == comment_id:
            comment['likes'] += 1
            break
    save_comments(comments)


def render_comments_page():
    """技术支持页入口（供 st.navigation 调用）"""
    from components.sidebar import render_sidebar
    render_sidebar("comments")

    # 页面级标题：与侧边栏品牌「标书编写神器」顶对齐，文案与功能菜单项一致。
    # 必须紧跟 render_sidebar() 之后 —— 详见 ui_theme.PAGE_TITLE_MARGIN_TOP 的说明。
    from ui_theme import render_page_title
    render_page_title("💬 技术支持")

    if app_state.get_comment_refresh_needed():
        app_state.set_comment_refresh_needed(False)
        st.session_state.comments_dirty = True

    if 'comments_cache' not in st.session_state or st.session_state.get('comments_dirty', False):
        st.session_state.comments_cache = load_comments()
        st.session_state.comments_dirty = False
    comments = st.session_state.comments_cache

    # 技术支持二维码（2026-11-23：替代原统计指标区，评分/统计展示随需求一并取消）
    # 宽度口径：三列等分 [1,1,1]，中间列占 1/3 容器宽 = 原 [1,2,1] 中间列（1/2）的 2/3；
    # 图片跟随列宽等比缩放并居中。再要调尺寸只改这里的列比例，别写死像素。
    _col_l, _col_c, _col_r = st.columns([2, 1, 2])
    with _col_c:
        st.image(str(SUPPORT_IMAGE_PATH), use_container_width=True)
    st.markdown(
        "<div style='text-align: center; color: #888; font-size: 0.9em; margin-top: 4px;'>"
        "扫码联系技术支持</div>",
        unsafe_allow_html=True,
    )

    st.markdown("---")

    # 留言表单（2026-11-23：表单改为留言，评分功能取消）
    with st.expander("✍️ 留言", expanded=False):
        with st.form("comment_form", clear_on_submit=True):
            content = st.text_area(
                "留言内容",
                placeholder="分享您的使用体验、建议或问题...",
                height=100,
                max_chars=500
            )
            col_submit, col_cancel = st.columns([1, 3])
            with col_submit:
                submit_comment = st.form_submit_button("📤 发表", type="primary")

            if submit_comment:
                if not content.strip():
                    st.error("❌ 请输入留言内容")
                else:
                    with st.spinner('正在提交留言...'):
                        # 评分已取消：不传 rating，走 add_comment 默认值 5 落库，
                        # 数据库 rating 字段与后端 API 均保持原样（不动表结构）。
                        new_comment = add_comment(None, content)
                    if new_comment:
                        st.success("✅ 留言提交成功！")
                        st.session_state.comments_dirty = True
                        app_state.set_comment_refresh_needed(True)
                        st.rerun()
                    else:
                        st.error("❌ 留言提交失败，请稍后重试")

    st.markdown("---")

    # 留言列表（2026-11-23：去掉空列表状态提示；星级展示随评分功能一并取消）
    if comments:
        # 用 sort_key_ts 而不是裸字符串比较：带时区偏移的 ISO 串（+08:00 / -05:00）
        # 直接按字符串排会排错；统一折算成 UTC 时刻后比较才对。
        comments_sorted = sorted(comments, key=lambda x: sort_key_ts(x.get('timestamp')), reverse=True)
        for comment in comments_sorted[:20]:
            with st.container():
                col_header, col_like = st.columns([4, 1])
                with col_header:
                    # 按查看者本地时区渲染；老数据（无时区裸串）原样显示，不做平移
                    _ts = sanitize_html(format_local(comment.get('timestamp', '')))
                    _content = sanitize_html(comment.get('content', ''))
                    st.markdown(
                        f"<div style='padding: 10px; background-color: #f0f2f6; "
                        f"border-radius: 5px; margin: 5px 0;'>"
                        f"<span style='color: #666; font-size: 0.85em;'>🕒 {_ts}</span><br>"
                        f"{_content}</div>",
                        unsafe_allow_html=True
                    )
                with col_like:
                    likes = comment.get('likes', 0)
                    if st.button(f"👍 {likes}", key=f"like_{comment['id']}"):
                        st.session_state.comments_dirty = True
                        like_comment(comment['id'])
                st.markdown("---")

        if len(comments) > 20:
            st.caption(f"显示最近20条留言，共 {len(comments)} 条")
