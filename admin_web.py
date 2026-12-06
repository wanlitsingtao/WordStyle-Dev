# -*- coding: utf-8 -*-
"""
WordStyle Pro - Web管理后台
支持双模式数据源（本地SQLite/云端Supabase）
"""
import streamlit as st

st.set_page_config(
    page_title="管理后台",
    page_icon="🔧",
    layout="wide",
    initial_sidebar_state="expanded"
)

import sys
import os
from datetime import datetime
from typing import Optional

# [OK] 支持UptimeRobot健康检查：通过URL参数检测
from urllib.parse import urlparse, parse_qs, urlencode
try:
    # 获取当前URL参数
    query_params = st.query_params
    if 'health' in query_params:
        # 返回health检查响应
        import json
        st.json({"status": "healthy", "service": "admin-panel", "version": "1.0.0"})
        st.stop()
except Exception:
    # 如果query_params不可用（旧版本Streamlit），忽略
    pass

# 添加项目路径
sys.path.insert(0, os.path.dirname(__file__))

# [2026-11-26] 全系统时间统一为固定北京时间（UTC+08:00），见 user_tz.py。
# 管理后台是独立 Streamlit 应用，此前专门为它搭的"时区桥"已整体拆除：
# 不再探测 / 不再写 cookie / 不再重载，显示时间一律由 user_tz 出口渲染。
from user_tz import BEIJING_TZ, format_local, describe_user_tz, sort_key_ts

# 使用统一数据访问层（支持双模式）
import data_manager  # 供下方诊断面板读取 DATA_SOURCE_INIT_ERROR
from data_manager import (
    get_all_tasks,
    get_task_stats,
    load_all_users_data,
    get_data_source,
    DATA_SOURCE as ACTUAL_DATA_SOURCE,
    get_file_list,
    delete_files,
    get_storage_stats
)
from comments_manager import delete_comment  # 修复：只保留delete_comment，其他改用API
from config import DATA_SOURCE as CONFIG_DATA_SOURCE, DATABASE_URL

# 在页面顶部显示数据源配置信息（用于调试）
st.sidebar.info(f"数据源: {get_data_source()}")
st.sidebar.info(f"DB URL: {'已配置' if DATABASE_URL else '未配置'}")

# 显示详细诊断信息
with st.sidebar.expander("诊断信息"):
    # [2026-11-26] 全系统时间固定北京时间；这里给出当前口径便于排查
    st.write(f"**时区口径**: {describe_user_tz()}")
    st.write(f"**CONFIG_DATA_SOURCE**: {CONFIG_DATA_SOURCE}")
    st.write(f"**ACTUAL_DATA_SOURCE**: {ACTUAL_DATA_SOURCE}")
    st.write(f"**get_data_source()**: {get_data_source()}")
    if DATABASE_URL:
        masked_url = DATABASE_URL.replace(DATABASE_URL.split("//")[-1].split("@")[0], "***")
        st.write(f"**DATABASE_URL**: {masked_url}")
    # [2026-10-06] 配置与实际不一致时，把 data_manager 初始化失败原因直接展示出来，
    # 避免"CONFIG=supabase 但 ACTUAL=local"时只能猜。
    if ACTUAL_DATA_SOURCE != CONFIG_DATA_SOURCE:
        init_error = getattr(data_manager, "DATA_SOURCE_INIT_ERROR", "")
        if init_error:
            st.error("**初始化异常（导致回退到 local）**")
            st.code(init_error, language="text")
        else:
            st.warning("ACTUAL_DATA_SOURCE 与 CONFIG_DATA_SOURCE 不一致，但未捕获到初始化异常。")
        # 显示部分URL用于调试（隐藏密码）
        parts = DATABASE_URL.split('@')
        if len(parts) == 2:
            safe_url = f"{parts[0].split(':')[0]}://***@{parts[1][:30]}..."
        else:
            safe_url = "***"
        st.write(f"**数据库连接**: {safe_url}")

# ==================== 样式优化 ====================
st.markdown("""
<style>
    .metric-card {
        background: linear-gradient(135deg, #1d4ed8 0%, #2563eb 55%, #60a5fa 100%);
        padding: 20px;
        border-radius: 14px;
        color: white;
        margin: 10px 0;
        box-shadow: 0 10px 24px rgba(37, 99, 235, 0.18);
    }
    .metric-value {
        font-size: 2.5em;
        font-weight: bold;
    }
    .metric-label {
        font-size: 1em;
        opacity: 0.9;
    }
</style>
""", unsafe_allow_html=True)

# ==================== 辅助函数 ====================

# [FIX 2026-10-29] 时区口径统一（「今日新增」显示 2 但其实没人注册的根因之一）
# 数据库（Supabase / PostgreSQL）里 created_at、last_login 都是带 +00:00 的 UTC，
# 而管理后台此前用 datetime.now()（宿主机本地时间）去判断「今天」。宿主机是 GMT+8
# 时，「今日」的窗口会整体错位 8 小时：
#   - 本地 00:00-08:00 发生的注册/登录，UTC 日期还是前一天 -> 漏算
#   - UTC 16:00 之后发生的记录会落到「明天」           -> 误算
#
# [2026-11-26] 时间口径已统一为**固定北京时间**（软件只面向国内用户）：
#   ① **显示**（注册时间 / 最后登录 / 创建时间 / 提交时间等给人看的列）
#      → 一律走 user_tz.format_local()：带时区的值（历史 UTC +00:00、新数据
#        +08:00）换算到北京时间；不带时区的历史裸串原样显示（本来就是本机
#        GMT+8 写的，即北京时间，硬平移反而改错）。
#   ② **日界**（「今日新增」统计、任务页日期筛选）
#      → 仍按北京时间比较，保持既有运营口径不变。
#        这属于「按用户本地自然日」的范围（需求明确 **C 不做**），
#        因此 to_beijing() / beijing_date_str() 只服务于 ②。
#   BEIJING_TZ 从 user_tz 导入（全工程唯一一份），本文件不再自定义。


def to_beijing(dt_str):
    """把时间字符串换算成北京时间；解析失败或本身无时区时，返回原解析值/None。

    返回 None 表示「解析不了」，调用方需自行回退到原始字符串。
    """
    if not dt_str or dt_str == '-':
        return None
    try:
        # PostgreSQL/Supabase 可能返回 Z 结尾，fromisoformat 在 3.11 前不认 Z
        dt = datetime.fromisoformat(str(dt_str).replace('Z', '+00:00'))
    except (ValueError, TypeError):
        return None
    if dt.tzinfo is None:
        return dt
    return dt.astimezone(BEIJING_TZ)


def beijing_date_str(dt_str):
    """取该时刻在北京时间下的日期（YYYY-MM-DD）；解析失败返回空串。

    看板「今日」统计与任务页日期筛选都必须走这里，
    否则就会回到「UTC 日期 vs 本地日期」混比的老 bug。
    """
    dt = to_beijing(dt_str)
    return dt.strftime('%Y-%m-%d') if dt else ''


def format_datetime(dt_str):
    """格式化给人看的时间：**统一北京时间**（2026-11-26）。

    带时区的 UTC 值（DB / API）由 format_local() 换算到北京时间；不带时区的
    历史裸串（本地 JSON 模式）按 user_tz 的既定口径原样显示，绝不硬平移。
    ⚠️ 日界统计仍走 beijing_date_str()（C 不做），不要用本函数比日期。
    """
    if dt_str and dt_str != '-':
        return format_local(dt_str, '%Y-%m-%d %H:%M:%S')
    return '-'

def format_currency(amount):
    """格式化金额"""
    return f"¥{amount:,.2f}" if amount else "¥0.00"


# [FIX 2026-09-15] 「已用段落」字段名兼容取值
# 背景：三种数据源返回的键名曾不一致，导致「已用段落」列在部分模式下恒显示 0：
#   - Supabase 模式 _load_all_users() → total_paragraphs_used（与数据库模型一致）
#   - 本地 JSON 模式 user_manager     → 曾误读 paragraphs_used（本地文件里其实是 total_paragraphs_used）
#   - API 模式 /api/admin/users       → 曾返回 paragraphs_used
# 现已在数据源头统一为 total_paragraphs_used；此处再做一次兜底读取，
# 避免将来新增数据源或漏改时该列「静默显示 0」（本 Bug 的隐蔽之处）。
USED_PARAGRAPHS_KEY = 'total_paragraphs_used'        # 标准键名（与数据库模型一致）
USED_PARAGRAPHS_LEGACY_KEY = 'paragraphs_used'       # 历史遗留键名（仅作兼容兜底）


def get_used_paragraphs(user):
    """
    读取用户「已用段落」累计值。

    优先取标准键 total_paragraphs_used，取不到时兜底历史遗留键 paragraphs_used；
    两者都没有（或值非法）时返回 0。

    :param user: 用户数据字典
    :return: 已用段落数（int）
    """
    if not isinstance(user, dict):
        return 0
    for key in (USED_PARAGRAPHS_KEY, USED_PARAGRAPHS_LEGACY_KEY):
        if user.get(key) is not None:
            try:
                return int(user[key])
            except (TypeError, ValueError):
                return 0
    return 0


def compute_conversion_task_stats(all_users, today):
    """
    汇总「转换任务」指标（纯函数，便于自动化测试；不含任何 Streamlit 依赖）。

    [FIX 2026-11-16] 旧口径读 conversion_tasks 表 count()，有两个致命问题：
      1) supabase 模式下 _add_conversion_record 是空实现，线上转换根本不写这张表；
      2) 即便有记录，_cleanup_expired_tasks 也会把保留期（默认 7 天）外的已完成任务
         物理删除。
    因此那个数只剩历史遗留脏数据，与「用户管理」列表里的「总转换数」完全对不上。

    现口径与用户列表同源，保证两处能对账：
      - total  = Σ users.total_converted（累计成功转换的文件数）
      - today  = 今日 conversion_history 记录里的 success 之和（同样是成功文件数）
      - failed = conversion_history 记录里的 failed 之和（累计失败文件数）

    :param all_users: 用户数据字典列表（load_all_users_data() 的返回值）
    :param today: 北京时间日期字符串 YYYY-MM-DD
    :return: {'total': int, 'today': int, 'failed': int}
    """
    total = 0
    today_count = 0
    failed = 0
    for user in all_users or []:
        if not isinstance(user, dict):
            continue
        try:
            total += int(user.get('total_converted') or 0)
        except (TypeError, ValueError):
            pass
        history = user.get('conversion_history')
        if not isinstance(history, list):
            continue
        for record in history:
            if not isinstance(record, dict):
                continue
            try:
                failed += int(record.get('failed') or 0)
            except (TypeError, ValueError):
                pass
            # conversion_history.time 由 now_local() 写入（统一北京时间裸串），
            # 但历史记录可能是带时区的 ISO 串，这里统一换算成北京时间日期再比。
            if beijing_date_str(record.get('time')) == today:
                try:
                    today_count += int(record.get('success') or 0)
                except (TypeError, ValueError):
                    pass
    return {'total': total, 'today': today_count, 'failed': failed}


# [2026-11-30 / Bug #032] 用户列表列头：顺序即界面列顺序。
# 每个列头都是一枚按钮，点击后由服务器对**全量用户**重新排序，排序完成后才分页。
USER_LIST_COLUMNS = [
    "用户ID", "剩余段落", "已用段落", "总转换数", "余额",
    "状态", "注册时间", "最后登录", "用户名",
]
USER_LIST_DEFAULT_SORT_COL = "总转换数"


def filter_sort_paginate_users(all_users, keyword, sort_col, desc, page, page_size):
    """
    用户列表的纯逻辑处理：搜索过滤 → **对全量数据排序** → 分页。

    （抽离为独立函数，便于自动化测试；不含任何 Streamlit 依赖）

    [2026-11-30 / Bug #032] 排序改由「列头按钮」驱动：
      · sort_col 取 USER_LIST_COLUMNS 中的列名，任意一列都可排序；desc 控制升/降序。
      · 排序发生在分页之前、作用于全部匹配用户，翻页不会改变全局顺序。
      · 界面表格改用 st.table（静态、无客户端表头排序），彻底消除
        「点表头只排当前页」的误导行为。

    :param all_users: 用户字典列表。调用方需为每个用户预填 ``_used_paragraphs``
                      派生字段（由 get_used_paragraphs() 计算），供「已用段落」列排序
    :param keyword: 搜索关键词（大小写不敏感，函数内部自行归一化；空串表示不过滤）
    :param sort_col: 排序列名，取值 USER_LIST_COLUMNS
    :param desc: True 降序 / False 升序
    :param page: 目标页码（从 1 开始，越界会被自动纠正）
    :param page_size: 每页条数
    :return: (page_users, total, total_pages, current_page, start_idx, end_idx)
    """
    def _to_number(value):
        try:
            return float(value or 0)
        except (TypeError, ValueError):
            return 0.0

    # 搜索过滤（匹配用户ID / 用户名，大小写不敏感）
    keyword = (keyword or '').strip().lower()
    if keyword:
        users = [
            u for u in all_users
            if keyword in str(u.get('user_id') or '').lower()
            or keyword in str(u.get('username') or '').lower()
        ]
    else:
        users = list(all_users)

    # 排序列 → 主键口径（数值 / 时间 / 字符串三类；同一列内类型一致）
    numeric_fields = {
        "剩余段落": "paragraphs_remaining",
        "已用段落": "_used_paragraphs",
        "总转换数": "total_converted",
        "余额": "balance",
    }
    time_fields = {"注册时间": "created_at", "最后登录": "last_login"}

    def _primary(u):
        if sort_col == "总转换数":
            # 沿用历史口径：次数相同时按注册时间降序作次级键
            return (_to_number(u.get('total_converted')),
                    sort_key_ts(u.get('created_at')))
        if sort_col in numeric_fields:
            return _to_number(u.get(numeric_fields[sort_col]))
        if sort_col in time_fields:
            return sort_key_ts(u.get(time_fields[sort_col]))
        if sort_col == "状态":
            return 1 if u.get('is_active', True) else 0
        if sort_col == "用户名":
            # 未绑定账号显示「未绑定」，排序按同一显示值，避免空串沉底
            return str(u.get('username') or '未绑定')
        if sort_col == "用户ID":
            return str(u.get('user_id') or '')
        # 未知列名（防御）：退化为默认列，避免整页报错
        return _to_number(u.get('total_converted'))

    # 关键：排序作用于 users（全量过滤结果），之后才切片分页
    # user_id 作稳定次级键，保证跨页顺序不抖动
    users.sort(key=lambda x: (_primary(x), str(x.get('user_id') or '')),
               reverse=bool(desc))

    # 分页计算与页码边界保护
    total = len(users)
    page_size = max(1, int(page_size))
    total_pages = max(1, (total + page_size - 1) // page_size)

    if page < 1:
        page = 1
    if page > total_pages:
        page = total_pages

    start_idx = (page - 1) * page_size
    end_idx = min(start_idx + page_size, total)

    return users[start_idx:end_idx], total, total_pages, page, start_idx, end_idx


def build_user_table_rows(users):
    """把用户字典列表转成表格显示行（列顺序 = USER_LIST_COLUMNS）。纯函数，无 Streamlit 依赖。

    显示口径集中在此，UI 与测试共用同一实现：
      · 用户名未绑定显示「未绑定」；已用段落取 get_used_paragraphs；时间走 format_datetime。
    """
    import html as _html

    rows = []
    for user in users:
        username = str(user.get('username') or '').strip()
        rows.append({
            "用户ID": user.get('user_id', '-'),
            "剩余段落": user.get('paragraphs_remaining', 0),
            "已用段落": get_used_paragraphs(user),
            "总转换数": user.get('total_converted', 0),
            "余额": user.get('balance', 0.0),
            "状态": "✅ 活跃" if user.get('is_active', True) else "❌ 禁用",
            "注册时间": format_datetime(user.get('created_at', '')),
            "最后登录": format_datetime(user.get('last_login', '')),
            "用户名": username if username else "未绑定",
        })
    return rows


def build_user_table_html(rows, sort_col, sort_desc, query_base):
    """生成真 <table> 的 HTML（列头为可点击链接，点击后改 URL 参数触发重跑）。

    设计（2026-12-03 / Bug #033）：
      · 列头是真正的 <th><a>，不是额外一排按钮；点击即把 sort_col / sort_desc 写进 URL。
      · Python 侧从 URL 读参数 → filter_sort_paginate_users 对**全量**用户排序 → 分页 → 本函数渲染。
        排序口径仍是唯一实现（Python 纯函数），无 JS 复刻、无 DOMPurify 脚本注入风险。
      · query_base 是调用方给出的「除排序外需保留的 URL 参数」字典（q / page / page_size）。

    :return: (html_text, sort_links)；sort_links 为列名 → href，便于测试断言列头可点。
    """
    import html as _html

    def _href(col):
        params = dict(query_base)
        params['sort_col'] = col
        # 点当前列 → 切换升/降；点新列 → 默认降序
        params['sort_desc'] = '0' if (col == sort_col and sort_desc) else '1'
        params['page'] = 1
        return '?' + urlencode(params)

    head = []
    for col in USER_LIST_COLUMNS:
        mark = ''
        if col == sort_col:
            mark = ' <span class="ws-sort-mark">' + ('▼' if sort_desc else '▲') + '</span>'
        cls = ' class="ws-sorted"' if col == sort_col else ''
        head.append(
            '<th' + cls + '><a href="' + _html.escape(_href(col), quote=True) + '">'
            + _html.escape(col) + mark + '</a></th>'
        )

    body = []
    for row in rows:
        cells = []
        for col in USER_LIST_COLUMNS:
            val = row.get(col, '')
            cells.append('<td>' + _html.escape(str(val if val is not None else '')) + '</td>')
        body.append('<tr>' + ''.join(cells) + '</tr>')

    css = (
        '<style>'
        '.ws-user-table{width:100%;border-collapse:collapse;font-size:0.86rem;}'
        '.ws-user-table th,.ws-user-table td{border:1px solid #d0d7de;padding:6px 8px;text-align:left;}'
        '.ws-user-table th{background:#f6f8fa;white-space:nowrap;}'
        '.ws-user-table th a{color:inherit;text-decoration:none;cursor:pointer;}'
        '.ws-user-table th a:hover{text-decoration:underline;}'
        '.ws-user-table th.ws-sorted{background:#e8f0fe;}'
        '.ws-user-table .ws-sort-mark{color:#1a73e8;font-size:0.75rem;}'
        '.ws-user-table tbody tr:nth-child(even){background:#fafbfc;}'
        '</style>'
    )
    table = (
        css + '<table class="ws-user-table"><thead><tr>' + ''.join(head)
        + '</tr></thead><tbody>' + ''.join(body) + '</tbody></table>'
    )
    return table, {col: _href(col) for col in USER_LIST_COLUMNS}


# ==================== 数据看板 ====================

def show_dashboard():
    """显示数据看板"""
    st.title("📊 数据看板")
    st.markdown("---")
    
    try:
        # 获取统计数据（从统一数据访问层）
        stats = get_task_stats()
        
        # 调试信息：检查 stats 是否为空
        if not stats:
            st.warning("⚠️ 无法获取任务统计数据，请检查后端服务是否正常运行")
            st.info(f"当前数据源: {get_data_source()}")
            if get_data_source() == 'api':
                from config import BACKEND_URL
                st.info(f"后端地址: {BACKEND_URL}")
                st.error("请确认后端服务已启动并可访问")
        
        # 获取用户总数（从 JSON/Supabase）
        all_users = load_all_users_data()
        
        # 调试信息：显示详细的数据加载情况
        st.sidebar.markdown("### 🔍 数据加载诊断")
        st.sidebar.write(f"**数据源模式**: {get_data_source()}")
        st.sidebar.write(f"**用户数量**: {len(all_users)}")
        
        if get_data_source() == 'api':
            from config import BACKEND_URL
            st.sidebar.write(f"**后端地址**: {BACKEND_URL}")
            
            # 测试后端 API 连接
            try:
                import requests
                test_url = f"{BACKEND_URL}/api/admin/users?limit=5"
                response = requests.get(test_url, timeout=5)
                st.sidebar.write(f"**API 状态码**: {response.status_code}")
                if response.status_code == 200:
                    api_data = response.json()
                    st.sidebar.write(f"**API 返回用户数**: {api_data.get('total', 0)}")
                    if api_data.get('users'):
                        st.sidebar.success("✅ API 连接正常，用户数据可获取")
                    else:
                        st.sidebar.warning("⚠️ API 返回空用户列表")
                else:
                    st.sidebar.error(f"❌ API 请求失败: {response.status_code}")
            except Exception as e:
                st.sidebar.error(f"❌ API 连接失败: {str(e)}")
        
        # 调试信息：检查用户数据
        if not all_users:
            st.warning("⚠️ 未找到用户数据")
            st.info(f"当前数据源: {get_data_source()}")
            if get_data_source() == 'api':
                from config import BACKEND_URL
                st.info(f"后端地址: {BACKEND_URL}")
                st.error("请确认：1) 后端服务已启动 2) 数据库中有用户数据 3) API 端点正确")
        total_users = len(all_users)
        
        # 计算今日新增用户
        # [FIX 2026-10-29] 原来这两行有两个 bug，导致「今日新增」与用户列表对不上：
        #   1) 取的是 last_login —— 数出来的是「今天登录过的老用户」，标签却叫新增。
        #      实测线上库：今日新增显示 2，实际当天注册 0，那两个一个是 5 月注册、
        #      一个是 10-27 注册，只是今天登录过。
        #   2) today 用宿主机本地日期，与库里的 UTC 时间直接 startswith 比较，
        #      跨时区每天会错 8 小时。
        # 现在：口径改用 created_at（真正的注册时间），并把双方都换算成北京时间的
        # 日期再比。想再看「今日活跃」请另加指标，不要复用这一格。
        today = datetime.now(BEIJING_TZ).strftime('%Y-%m-%d')
        today_users = sum(1 for u in all_users if beijing_date_str(u.get('created_at')) == today)
        
        # [FIX 2026-11-16] 「转换任务」改用累计口径 + 新增「今日转换任务」。
        # 详见 compute_conversion_task_stats() 的注释：原来读 conversion_tasks 表
        # count() 得到的 37 之类数字（该表线上不写入 + 保留期后被物理删除）毫无意义。
        conv_stats = compute_conversion_task_stats(all_users, today)
        total_tasks = conv_stats['total']
        today_tasks = conv_stats['today']
        failed_tasks = conv_stats['failed']
        
        # 显示关键指标
        col1, col2, col3, col4 = st.columns(4)
        
        with col1:
            st.markdown(f"""
            <div class="metric-card">
                <div class="metric-value">{total_users}</div>
                <div class="metric-label">总用户数</div>
            </div>
            """, unsafe_allow_html=True)
        
        with col2:
            st.markdown(f"""
            <div class="metric-card">
                <div class="metric-value">{today_users}</div>
                <div class="metric-label">今日新增</div>
            </div>
            """, unsafe_allow_html=True)
        
        with col3:
            st.markdown(f"""
            <div class="metric-card">
                <div class="metric-value">{total_tasks}</div>
                <div class="metric-label">累计转换任务</div>
            </div>
            """, unsafe_allow_html=True)
        
        with col4:
            st.markdown(f"""
            <div class="metric-card">
                <div class="metric-value">{today_tasks}</div>
                <div class="metric-label">今日转换任务</div>
            </div>
            """, unsafe_allow_html=True)
        
        st.caption(
            "说明：累计/今日转换任务均按**成功转换的文件数**统计，与「用户管理」列表的"
            "「总转换数」同源；conversion_tasks 表仅作任务日志，超过保留期会被清理，不参与统计。"
        )
        
        st.markdown("### 📈 转换任务统计")
        
        # 任务状态分布（已完成/失败来自 conversion_history 累计；处理中/等待中来自任务表）
        task_col1, task_col2, task_col3, task_col4 = st.columns(4)
        
        with task_col1:
            st.metric("✅ 已完成", total_tasks)
        
        with task_col2:
            st.metric("⏳ 处理中", stats.get('processing_tasks', 0))
        
        with task_col3:
            st.metric("⏸️ 等待中", stats.get('pending_tasks', 0))
        
        with task_col4:
            st.metric("❌ 失败", failed_tasks)
        
        # 成功率（分母 = 成功 + 失败；两者都来自 conversion_history 累计）
        total_attempts = total_tasks + failed_tasks
        success_rate = (total_tasks / total_attempts * 100) if total_attempts > 0 else 0
        
        st.metric("🎯 成功率", f"{success_rate:.1f}%")
        
    except Exception as e:
        st.error(f"加载数据失败: {str(e)}")
        import traceback
        st.code(traceback.format_exc())

# ==================== 用户管理 ====================

def show_user_management():
    """显示用户管理（支持搜索 / 排序 / 分页）"""
    st.title("👥 用户管理")
    st.markdown("---")

    # [NEW] 分页状态：user_page 仅由本函数维护，不作为任何 widget 的 key，
    # 避免 Streamlit 组件状态回写导致翻页失效或反复 rerun。
    if 'user_page' not in st.session_state:
        st.session_state.user_page = 1
    if 'user_list_signature' not in st.session_state:
        st.session_state.user_list_signature = None
    # [2026-12-03 / Bug #033] 排序状态由 URL 参数驱动：点真表头 → 链接带 sort_col /
    # sort_desc 导航回来 → Python 对全量用户排序后再分页。搜索词与每页条数一并写进
    # 链接，整页导航后不丢失。
    def _qp_get(key, default):
        try:
            value = st.query_params.get(key, default)
        except Exception:
            value = default
        return default if value in (None, '') else value

    _sort_col = str(_qp_get('sort_col', USER_LIST_DEFAULT_SORT_COL))
    if _sort_col not in USER_LIST_COLUMNS:
        _sort_col = USER_LIST_DEFAULT_SORT_COL
    _sort_desc = str(_qp_get('sort_desc', '1')).lower() not in ('0', 'false', 'no')
    try:
        _init_size = int(_qp_get('size', 20))
    except (TypeError, ValueError):
        _init_size = 20
    if _init_size not in (10, 20, 50, 100):
        _init_size = 20
    _init_q = str(_qp_get('q', ''))

    try:
        # 显示当前数据源信息（调试用）
        st.info(f"📊 当前数据源: {get_data_source()}")

        # 搜索与每页条数
        col1, col2 = st.columns([3, 1])

        with col1:
            # URL 回传搜索词：点列头整页导航后搜索条件不丢（key 避免与 URL 值冲突）
            search_keyword = st.text_input("🔍 搜索用户", value=_init_q,
                                           placeholder="输入用户ID或用户名")

        with col2:
            page_size = st.selectbox("每页显示", [10, 20, 50, 100],
                                     index=[10, 20, 50, 100].index(_init_size))

        # 加载所有用户数据
        with st.spinner("正在从数据库加载用户数据..."):
            try:
                all_users = load_all_users_data()
                st.success(f" 从数据库加载了 {len(all_users)} 个用户")
            except Exception as e:
                st.error(f"加载用户数据失败: {e}")
                import traceback
                st.code(traceback.format_exc())
                all_users = []

        # [2026-11-30 / Bug #032] 「已用段落」派生值必须在全量数据上算好，
        # 否则按该列排序时只有当前页有值，全量顺序会错。
        all_users = [dict(u, _used_paragraphs=get_used_paragraphs(u))
                     for u in all_users]

        # [NEW] 搜索过滤 + 排序 + 分页（纯逻辑见 filter_sort_paginate_users，便于自动化测试）
        keyword = (search_keyword or '').strip().lower()
        page_size = int(page_size)

        # 搜索 / 排序列 / 升降序 / 每页条数变化时，自动回到第 1 页
        signature = (keyword, _sort_col, _sort_desc, page_size)
        if st.session_state.user_list_signature != signature:
            st.session_state.user_list_signature = signature
            st.session_state.user_page = 1

        users, total, total_pages, current_page, start_idx, end_idx = filter_sort_paginate_users(
            all_users, keyword, _sort_col, _sort_desc,
            st.session_state.user_page, page_size
        )
        # 页码越界时回写纠正后的页码，保证状态与展示一致
        st.session_state.user_page = current_page

        st.info(f"共找到 {total} 个用户，第 {current_page}/{total_pages} 页，本页显示第 {start_idx + 1}-{end_idx} 条")

        if users:
            # [2026-12-03 / Bug #033] 真 <table> 渲染：列头是 <th><a>，点击写 URL 参数
            # → 整页导航 → Python 对全量用户重新排序 → 再分页 → 渲染。
            # 显示行构造集中在 build_user_table_rows（纯函数，测试共用同一实现）。
            user_data = build_user_table_rows(users)
            table_html, _sort_links = build_user_table_html(
                user_data, _sort_col, _sort_desc,
                {'q': keyword, 'size': page_size}
            )
            st.html(table_html)
            st.caption("点击列头按该列对全部用户排序，再点切换升 / 降序；排序作用于全部用户后再分页。")

            # ==================== [NEW] 分页控件：上一页 / 下一页 ====================
            col_prev, col_pageinfo, col_next = st.columns([1, 2, 1])

            with col_prev:
                if st.button(
                    "⬅️ 上一页",
                    key="user_prev_page",
                    use_container_width=True,
                    disabled=(current_page <= 1)
                ):
                    st.session_state.user_page = current_page - 1
                    st.rerun()

            with col_pageinfo:
                st.markdown(
                    f"<div style='text-align:center; padding-top:0.5rem;'>"
                    f"第 <b>{current_page}</b> / {total_pages} 页&nbsp;&nbsp;（共 {total} 个用户）"
                    f"</div>",
                    unsafe_allow_html=True
                )

            with col_next:
                if st.button(
                    "下一页 ➡️",
                    key="user_next_page",
                    use_container_width=True,
                    disabled=(current_page >= total_pages)
                ):
                    st.session_state.user_page = current_page + 1
                    st.rerun()
            
            # 用户操作
            st.markdown("### 🔧 用户操作")
            
            selected_user_id = st.text_input("输入用户ID进行操作", placeholder="粘贴完整的用户ID")
            
            if selected_user_id:
                # 查找用户（使用统一数据访问层）
                from data_manager import load_user_data, save_user_data
                user_data_dict = load_user_data(selected_user_id)
                
                if user_data_dict:
                    st.success(f"找到用户: {selected_user_id}")
                    
                    col1, col2 = st.columns(2)
                    
                    with col1:
                        new_paragraphs = st.number_input(
                            "调整剩余段落",
                            value=int(user_data_dict.get('paragraphs_remaining', 0)),
                            step=100,
                            key=f"para_{selected_user_id}"
                        )
                        if st.button("保存段落数", key=f"save_para_{selected_user_id}"):
                            user_data_dict['paragraphs_remaining'] = new_paragraphs
                            save_user_data(user_data_dict, selected_user_id)
                            st.success("✅ 段落数已更新")
                            st.rerun()
                    
                    with col2:
                        new_balance = st.number_input(
                            "调整余额",
                            value=float(user_data_dict.get('balance', 0.0)),
                            step=1.0,
                            key=f"balance_{selected_user_id}"
                        )
                        if st.button("保存余额", key=f"save_balance_{selected_user_id}"):
                            user_data_dict['balance'] = new_balance
                            save_user_data(user_data_dict, selected_user_id)
                            st.success("✅ 余额已更新")
                            st.rerun()
                else:
                    st.error("❌ 未找到该用户")
        else:
            st.warning("未找到匹配的用户")
            
            # 如果是 Supabase 模式但没有用户，给出提示
            if get_data_source() == 'supabase':
                st.info("💡 提示：数据库中没有用户数据。如果转换页面有用户，说明数据源配置可能不一致。请检查：1. 管理后台和转换页面是否使用同一个数据库 2. 管理后台的 USE_SUPABASE 和 DATABASE_URL 环境变量是否正确")
    
    except Exception as e:
        st.error(f"加载用户数据失败: {str(e)}")
        import traceback
        st.code(traceback.format_exc())

# ==================== 转换任务管理 ====================

def show_task_management():
    """显示转换任务管理"""
    st.title("📋 转换任务管理")
    st.markdown("---")
    
    try:
        # 筛选条件
        col1, col2, col3 = st.columns(3)
        
        with col1:
            status_filter = st.selectbox(
                "任务状态",
                ["ALL", "PENDING", "PROCESSING", "COMPLETED", "FAILED"]
            )
        
        with col2:
            date_filter = st.date_input("筛选日期", value=None)
        
        with col3:
            task_limit = st.selectbox("显示数量", [20, 50, 100], index=0)
        
        # 从SQLite获取任务列表
        all_tasks = get_all_tasks(status_filter=status_filter, limit=1000)
        
        # 日期过滤
        # [FIX 2026-10-29] 同样不能拿 UTC 字符串前缀去比本地日期：用户选北京时间的
        # 10-29，命中的却是 UTC 的 10-29（= 北京时间 10-29 08:00 之后那一段），
        # 当天的任务会凭空少掉 8 小时。统一按北京时间日期比较。
        if date_filter:
            filtered_tasks = [
                t for t in all_tasks
                if beijing_date_str(t.get('created_at')) == str(date_filter)
            ]
        else:
            filtered_tasks = all_tasks
        
        # 限制显示数量
        tasks = filtered_tasks[:task_limit]
        total = len(filtered_tasks)
        
        st.info(f"共找到 {total} 个任务，显示前 {len(tasks)} 个")
        
        if tasks:
            task_data = []
            for task in tasks:
                status_emoji = {
                    'PENDING': '⏳',
                    'PROCESSING': '🔄',
                    'COMPLETED': '✅',
                    'FAILED': '❌'
                }.get(task.get('status', ''), '❓')
                
                # [OK] 修复：适配ConversionTask模型的实际字段
                # 从source_file提取文件名
                source_file = task.get('source_file', '') or ''
                filename = source_file.split('/')[-1].split('\\')[-1] if source_file else '-'
                
                task_data.append({
                    "任务ID": str(task.get('id', ''))[:8] + "..." if task.get('id') else '-',
                    "用户ID": str(task.get('user_id', ''))[:8] + "..." if task.get('user_id') else '-',
                    "源文件": filename,
                    "状态": f"{status_emoji} {task.get('status', '')}",
                    "进度": f"{task.get('progress', 0)}%",
                    "错误信息": (task.get('error_message', '-') or '-')[:50],
                    "创建时间": format_datetime(task.get('created_at', '')),
                    "完成时间": format_datetime(task.get('completed_at', ''))
                })
            
            st.dataframe(task_data, use_container_width=True, hide_index=True)
            
            # 任务操作
            st.markdown("### 🔧 任务操作")
            
            selected_task_id = st.text_input("输入任务ID进行操作", placeholder="粘贴完整的任务ID")
            
            if selected_task_id:
                # 使用统一数据访问层
                from data_manager import update_task_status
                
                # [OK] 修复：查找任务时使用id字段而不是task_id
                task_found = any(str(t.get('id', '')) == selected_task_id for t in all_tasks)
                
                if task_found:
                    st.success(f"找到任务: {selected_task_id}")
                    
                    col1, col2 = st.columns(2)
                    
                    with col1:
                        if st.button("标记为完成", key=f"complete_{selected_task_id}"):
                            update_task_status(selected_task_id, 'COMPLETED', progress=100)
                            st.success("✅ 任务已标记为完成")
                            st.rerun()
                    
                    with col2:
                        if st.button("标记为失败", key=f"fail_{selected_task_id}"):
                            update_task_status(selected_task_id, 'FAILED')
                            st.success("✅ 任务已标记为失败")
                            st.rerun()
                else:
                    st.error("❌ 未找到该任务")
        else:
            st.warning("未找到匹配的任务")
    
    except Exception as e:
        st.error(f"加载任务数据失败: {str(e)}")
        import traceback
        st.code(traceback.format_exc())

# ==================== 订单管理 ====================

def show_order_management():
    """显示订单管理（暂未实现）"""
    st.title("💰 订单管理")
    st.markdown("---")
    
    st.info("ℹ️ 订单管理功能暂未实现。当前版本使用本地JSON存储，不支持订单系统。")
    st.warning("如需订单管理功能，请切换到云端Supabase模式。")

# ==================== 反馈管理 ====================

def show_feedback_management():
    """显示反馈管理"""
    st.title("💬 用户反馈管理")
    st.markdown("---")
    
    try:
        # [OK] 修复：使用 API 获取反馈统计（兼容多实例部署）
        import requests
        from config import BACKEND_URL
        
        if BACKEND_URL and ACTUAL_DATA_SOURCE == 'api':
            # API 模式：通过后端 API 获取统计
            try:
                api_url = f"{BACKEND_URL.rstrip('/')}/api/feedback/stats"
                response = requests.get(api_url, timeout=10)
                response.raise_for_status()
                stats = response.json()
            except Exception as e:
                st.error(f"❌ 加载统计失败: {str(e)}")
                stats = {'total': 0, 'by_type': {}, 'by_status': {}}
        else:
            # 本地/Supabase 模式：使用本地文件（兜底逻辑）
            from comments_manager import get_feedback_stats
            stats = get_feedback_stats()
        
        # 显示统计信息
        col1, col2, col3 = st.columns(3)
        with col1:
            st.metric("ℹ️ 总反馈数", stats.get('total', 0))
        with col2:
            st.metric("⏳ 待处理", stats.get('by_status', {}).get('pending', 0))  # [OK] 修复：使用正确的统计字段
        with col3:
            st.metric("✅ 已处理", stats.get('by_status', {}).get('resolved', 0))  # 修复：使用resolved而非processed
        
        st.markdown("---")
        
        # [OK] 修复：统一数据源 - 始终从Supabase数据库读取反馈
        # 不再使用本地JSON文件，确保与管理页面数据一致
        all_feedbacks = []
        
        if BACKEND_URL and ACTUAL_DATA_SOURCE == 'api':
            # API 模式：通过后端 API 获取反馈
            try:
                api_url = f"{BACKEND_URL.rstrip('/')}/api/feedback/list"
                response = requests.get(api_url, timeout=10)
                response.raise_for_status()
                all_feedbacks = response.json()
            except Exception as e:
                st.error(f"❌ 加载反馈失败: {str(e)}")
                all_feedbacks = []
        else:
            # Supabase 模式：直接从数据库查询
            try:
                from data_manager import get_all_feedbacks_from_db
                all_feedbacks = get_all_feedbacks_from_db()
            except Exception as e:
                st.error(f"❌ 从数据库加载反馈失败: {str(e)}")
                all_feedbacks = []
        
        if all_feedbacks:
            # [OK] 新增：分页功能
            PAGE_SIZE = 10  # 每页显示10条
            total_pages = (len(all_feedbacks) + PAGE_SIZE - 1) // PAGE_SIZE
            
            # 分页控件
            col1, col2, col3 = st.columns([1, 2, 1])
            with col2:
                current_page = st.number_input(
                    "页码",
                    min_value=1,
                    max_value=total_pages if total_pages > 0 else 1,
                    value=1,
                    step=1,
                    format="%d",
                    help=f"共 {len(all_feedbacks)} 条反馈，{total_pages} 页"
                )
            
            # 计算当前页的数据范围
            start_idx = (current_page - 1) * PAGE_SIZE
            end_idx = min(start_idx + PAGE_SIZE, len(all_feedbacks))
            page_feedbacks = all_feedbacks[start_idx:end_idx]
            
            st.info(f"📄 第 {current_page}/{total_pages} 页，显示 {start_idx + 1}-{end_idx} 条，共 {len(all_feedbacks)} 条")
            
            # 显示反馈列表（仅当前页）
            feedback_data = []
            for fb in page_feedbacks:
                # [OK] 修复：兼容多种字段名（API返回、数据库直接读取、本地存储）
                # ID字段：优先使用id，其次feedback_id
                fb_id_raw = fb.get('id') or fb.get('feedback_id') or ''
                fb_id = str(fb_id_raw)
                if fb_id and len(fb_id) > 8:
                    fb_id = fb_id[:8] + "..."
                
                # 时间字段：优先使用created_at，其次timestamp
                # [TZ] 后端现在返回带时区偏移的 ISO 串，统一按北京时间渲染；
                # 历史裸串（无时区）format_datetime 会原样返回，不会被平移错。
                submit_time = format_datetime(fb.get('created_at') or fb.get('timestamp') or '')
                
                # 类型字段：优先使用feedback_type，其次type
                feedback_type = fb.get('feedback_type') or fb.get('type') or '-'
                
                # 用户ID字段
                user_id = fb.get('user_id') or '-'
                if user_id and len(str(user_id)) > 12:
                    user_id = str(user_id)[:12] + "..."
                
                # 标题/内容字段
                title = fb.get('title', '-')
                content_display = title[:50] + "..." if len(title) > 50 else title
                
                # 详细描述字段（用于表格显示）
                description = fb.get('description', '')
                desc_display = description[:30] + "..." if description and len(description) > 30 else (description or '-')
                
                # 状态字段
                status = fb.get('status', 'pending')
                status_display = "✅ 已处理" if status == 'resolved' else ("🔄 处理中" if status == 'processing' else "⏳ 待处理")
                
                feedback_data.append({
                    "ID": fb_id if fb_id else '-',
                    "用户ID": user_id,
                    "类型": feedback_type,
                    "标题": content_display,
                    "详细描述": desc_display,
                    "状态": status_display,
                    "提交时间": submit_time,
                })
            
            st.dataframe(feedback_data, use_container_width=True, hide_index=True)
            
            # 反馈操作
            st.markdown("### 🔧 反馈操作")
            
            selected_feedback_id = st.text_input("输入反馈ID进行操作", placeholder="粘贴完整的反馈ID")
            
            if selected_feedback_id:
                # 查找反馈
                feedback_found = next((fb for fb in all_feedbacks if fb.get('id') == selected_feedback_id), None)
                
                if feedback_found:
                    st.success(f"找到反馈 ID: {selected_feedback_id}")
                    
                    # 显示完整内容
                    with st.expander("查看完整反馈内容", expanded=True):
                        st.write(f"**用户ID:** {feedback_found.get('user_id', '-')}")
                        st.write(f"**类型:** {feedback_found.get('feedback_type', '-')}")  # [OK] 修复：使用正确的字段名
                        st.write(f"**标题:** {feedback_found.get('title', '-')}")  # [OK] 修复：使用title
                        st.write(f"**描述:** {feedback_found.get('description', '-')}")  # [OK] 修复：使用description
                        st.write(f"**联系方式:** {feedback_found.get('contact', '-')}")
                        # [OK] 修复：优先使用created_at（原写法在 created_at 存在但为空时不会回退到 timestamp）
                        st.write(f"**提交时间:** {format_datetime(feedback_found.get('created_at') or feedback_found.get('timestamp') or '')}")
                        status_text = "✅ 已处理" if feedback_found.get('status') == 'resolved' else ("🔄 处理中" if feedback_found.get('status') == 'processing' else "⏳ 待处理")
                        st.write(f"**状态:** {status_text}")  # [OK] 修复：使用status字段
                    
                    col1, col2 = st.columns(2)
                    
                    with col1:
                        if feedback_found.get('status') != 'resolved':  # [OK] 修复：使用status字段
                            if st.button("标记为已处理", key=f"process_{selected_feedback_id}"):
                                # [OK] 修复：使用 API 更新状态
                                import requests
                                from config import BACKEND_URL
                                
                                if BACKEND_URL and ACTUAL_DATA_SOURCE == 'api':
                                    try:
                                        api_url = f"{BACKEND_URL.rstrip('/')}/api/feedback/update-status/{selected_feedback_id}"
                                        response = requests.put(
                                            api_url,
                                            params={'status': 'resolved'},
                                            timeout=10
                                        )
                                        response.raise_for_status()
                                        st.success("✅ 已标记为已处理")
                                        st.rerun()
                                    except Exception as e:
                                        st.error(f"❌ 更新失败: {str(e)}")
                                else:
                                    # 本地模式：使用本地文件（兜底逻辑）
                                    from comments_manager import save_feedbacks, load_feedbacks
                                    feedback_found['status'] = 'resolved'
                                    all_fb = load_feedbacks()
                                    for fb in all_fb:
                                        if fb.get('id') == selected_feedback_id:
                                            fb['status'] = 'resolved'
                                            break
                                    save_feedbacks(all_fb)
                                    st.success("✅ 已标记为已处理")
                                    st.rerun()
                    
                    with col2:
                        if st.button("删除反馈", key=f"delete_{selected_feedback_id}", type="secondary"):
                            delete_comment(selected_feedback_id)  # 复用删除评论函数
                            st.success("✅ 反馈已删除")
                            st.rerun()
                else:
                    st.error("❌ 未找到该反馈")
        else:
            st.info("📭 暂无用户反馈")
    
    except Exception as e:
        st.error(f"加载反馈数据失败: {str(e)}")
        import traceback
        st.code(traceback.format_exc())

# ==================== 系统配置 ====================

def show_system_config():
    """显示系统配置管理页面（可编辑）"""
    st.title("⚙️ 系统配置")
    st.markdown("---")
    
    # 初始化session_state
    if 'config_refresh' not in st.session_state:
        st.session_state.config_refresh = 0
    
    # 顶部操作按钮
    col_btn1, col_btn2, col_btn3 = st.columns([1, 1, 3])
    
    with col_btn1:
        if st.button("🔄 刷新配置", use_container_width=True):
            st.session_state.config_refresh += 1
            st.rerun()
    
    with col_btn2:
        if st.button("📥 初始化默认配置", use_container_width=True, type="secondary"):
            from data_manager import init_default_configs
            result = init_default_configs()
            if result.get('success'):
                st.success(f"✅ {result.get('message', '初始化成功')}")
                st.session_state.config_refresh += 1
                st.rerun()
            else:
                st.error(f"❌ {result.get('message', '初始化失败')}")
    
    st.markdown("---")
    
    # 获取所有配置
    try:
        from data_manager import get_all_configs, update_config
        
        configs_response = get_all_configs()
        
        if not configs_response.get('success'):
            st.warning("⚠️ 无法加载配置数据")
            st.info("💡 提示：请确保后端服务正常运行，或切换到Supabase模式")
            return
        
        configs_data = configs_response.get('data', [])
        
        # 将配置列表转换为字典
        configs_dict = {}
        for config in configs_data:
            configs_dict[config['config_key']] = config
        
        if not configs_dict:
            st.info("📭 暂无配置项，点击“初始化默认配置”按钮创建默认配置")
            return
        
        # ==================== 计费配置 ====================
        with st.expander("💰 计费配置", expanded=True):
            st.markdown("**段落单价和充值相关配置**")
            
            # 段落单价
            paragraph_price_config = configs_dict.get('paragraph_price', {})
            paragraph_price = st.number_input(
                "段落单价（元/段）",
                value=float(paragraph_price_config.get('config_value', '0.001')),
                min_value=0.0001,
                step=0.0001,
                format="%.4f",
                key="input_paragraph_price"
            )
            
            # 最低充值
            min_recharge_config = configs_dict.get('min_recharge', {})
            min_recharge = st.number_input(
                "最低充值金额（元）",
                value=float(min_recharge_config.get('config_value', '1.0')),
                min_value=0.1,
                step=0.1,
                format="%.1f",
                key="input_min_recharge"
            )
            
            col_save1, col_info1 = st.columns([1, 4])
            with col_save1:
                if st.button("💾 保存计费配置", key="save_billing", use_container_width=True):
                    try:
                        result1 = update_config('paragraph_price', str(paragraph_price))
                        result2 = update_config('min_recharge', str(min_recharge))
                        
                        if result1.get('success') and result2.get('success'):
                            st.success("✅ 计费配置已保存")
                            st.session_state.config_refresh += 1
                            st.rerun()
                        else:
                            st.error("❌ 保存失败")
                    except Exception as e:
                        st.error(f"❌ 保存失败: {str(e)}")
            
            with col_info1:
                st.caption(f"最后更新: {format_datetime(paragraph_price_config.get('updated_at', ''))}")
        
        # ==================== 免费额度 ====================
        with st.expander("🎁 免费额度配置", expanded=True):
            st.markdown("**用户每日免费转换段落数**")
            
            free_paragraphs_config = configs_dict.get('free_paragraphs_daily', {})
            free_paragraphs = st.number_input(
                "每日免费段落数",
                value=int(free_paragraphs_config.get('config_value', '10000')),
                min_value=0,
                step=100,
                key="input_free_paragraphs"
            )
            
            col_save2, col_info2 = st.columns([1, 4])
            with col_save2:
                if st.button("💾 保存免费额度", key="save_free", use_container_width=True):
                    try:
                        result = update_config('free_paragraphs_daily', str(free_paragraphs))
                        if result.get('success'):
                            st.success("✅ 免费额度已保存")
                            st.session_state.config_refresh += 1
                            st.rerun()
                        else:
                            st.error("❌ 保存失败")
                    except Exception as e:
                        st.error(f"❌ 保存失败: {str(e)}")
            
            with col_info2:
                st.caption(f"最后更新: {format_datetime(free_paragraphs_config.get('updated_at', ''))}")
        
        # ==================== 管理员联系 ====================
        with st.expander("👤 管理员联系方式", expanded=True):
            st.markdown("**用户反馈时显示的联系方式**")
            
            admin_contact_config = configs_dict.get('admin_contact', {})
            admin_contact = st.text_area(
                "联系方式",
                value=admin_contact_config.get('config_value', '微信号：your_wechat_id'),
                height=100,
                max_chars=500,
                key="input_admin_contact"
            )
            
            col_save3, col_info3 = st.columns([1, 4])
            with col_save3:
                if st.button("💾 保存联系方式", key="save_contact", use_container_width=True):
                    try:
                        result = update_config('admin_contact', admin_contact)
                        if result.get('success'):
                            st.success("✅ 联系方式已保存")
                            st.session_state.config_refresh += 1
                            st.rerun()
                        else:
                            st.error("❌ 保存失败")
                    except Exception as e:
                        st.error(f"❌ 保存失败: {str(e)}")
            
            with col_info3:
                st.caption(f"最后更新: {format_datetime(admin_contact_config.get('updated_at', ''))}")
        
        # ==================== 文件配置 ====================
        with st.expander("📄 文件限制配置", expanded=False):
            st.markdown("**上传文件的大小和类型限制**")
            
            max_file_size_config = configs_dict.get('max_file_size_mb', {})
            max_file_size = st.number_input(
                "最大文件大小（MB）",
                value=int(max_file_size_config.get('config_value', '50')),
                min_value=1,
                max_value=500,
                step=1,
                key="input_max_file_size"
            )
            
            col_save4, col_info4 = st.columns([1, 4])
            with col_save4:
                if st.button("💾 保存文件配置", key="save_file", use_container_width=True):
                    try:
                        result = update_config('max_file_size_mb', str(max_file_size))
                        if result.get('success'):
                            st.success("✅ 文件配置已保存")
                            st.session_state.config_refresh += 1
                            st.rerun()
                        else:
                            st.error("❌ 保存失败")
                    except Exception as e:
                        st.error(f"❌ 保存失败: {str(e)}")
            
            with col_info4:
                st.caption(f"最后更新: {format_datetime(max_file_size_config.get('updated_at', ''))}")
        
        # ==================== 任务清理 ====================
        with st.expander("🗑️ 任务清理配置", expanded=False):
            st.markdown("**转换任务的保留期限**")
            
            task_expiry_config = configs_dict.get('task_expiry_days', {})
            task_expiry_days = st.number_input(
                "任务保留天数",
                value=int(task_expiry_config.get('config_value', '7')),
                min_value=1,
                max_value=365,
                step=1,
                key="input_task_expiry"
            )
            
            col_save5, col_info5 = st.columns([1, 4])
            with col_save5:
                if st.button("💾 保存清理配置", key="save_cleanup", use_container_width=True):
                    try:
                        result = update_config('task_expiry_days', str(task_expiry_days))
                        if result.get('success'):
                            st.success("✅ 清理配置已保存")
                            st.session_state.config_refresh += 1
                            st.rerun()
                        else:
                            st.error("❌ 保存失败")
                    except Exception as e:
                        st.error(f"❌ 保存失败: {str(e)}")
            
            with col_info5:
                st.caption(f"最后更新: {format_datetime(task_expiry_config.get('updated_at', ''))}")
        
        # ==================== 维护模式 ====================
        with st.expander("🔧 维护模式配置", expanded=False):
            st.markdown("**系统维护模式开关（启用后用户将无法访问主应用）**")
            
            maintenance_mode_config = configs_dict.get('maintenance_mode', {})
            current_mode = maintenance_mode_config.get('config_value', 'false').lower() == 'true'
            
            maintenance_mode = st.toggle(
                "启用维护模式",
                value=current_mode,
                help="启用后，所有用户访问主应用时将显示维护页面，管理员仍可访问管理后台",
                key="input_maintenance_mode"
            )
            
            # 显示当前状态
            if current_mode:
                st.warning("⚠️ **当前状态：维护模式已启用** - 用户无法访问主应用")
            else:
                st.success("✅ **当前状态：正常运行** - 用户可以正常访问")
            
            col_save6, col_info6 = st.columns([1, 4])
            with col_save6:
                if st.button("💾 保存维护模式", key="save_maintenance", use_container_width=True, type="primary" if maintenance_mode != current_mode else "secondary"):
                    try:
                        result = update_config('maintenance_mode', 'true' if maintenance_mode else 'false')
                        if result.get('success'):
                            if maintenance_mode:
                                st.success("✅ 维护模式已启用 - 用户将被重定向到维护页面")
                            else:
                                st.success("✅ 维护模式已禁用 - 系统恢复正常")
                            st.session_state.config_refresh += 1
                            st.rerun()
                        else:
                            st.error("❌ 保存失败")
                    except Exception as e:
                        st.error(f"❌ 保存失败: {str(e)}")
            
            with col_info6:
                st.caption(f"最后更新: {format_datetime(maintenance_mode_config.get('updated_at', ''))}")
        
        # ==================== 批量操作 ====================
        st.markdown("---")
        st.subheader("🚀 批量操作")
        
        col_batch1, col_batch2 = st.columns(2)
        
        with col_batch1:
            if st.button("📤 导出当前配置", use_container_width=True):
                import json
                config_export = {k: v['config_value'] for k, v in configs_dict.items()}
                st.json(config_export)
                st.download_button(
                    label="[DOWNLOAD] 下载配置文件",
                    data=json.dumps(config_export, indent=2, ensure_ascii=False),
                    file_name="system_config.json",
                    mime="application/json"
                )
        
        with col_batch2:
            if st.button("🗑️ 重置为默认值", use_container_width=True, type="secondary"):
                st.warning("⚠️ 此操作将覆盖所有自定义配置")
                if st.button("确认重置", key="confirm_reset"):
                    result = init_default_configs()
                    if result.get('success'):
                        st.success(f"✅ {result.get('message')}")
                        st.session_state.config_refresh += 1
                        st.rerun()
                    else:
                        st.error(f"❌ {result.get('message')}")
        
    except Exception as e:
        st.error(f"❌ 加载配置失败: {str(e)}")
        st.exception(e)
    
    st.markdown("---")
    st.caption("[TIP] 提示：修改配置后立即生效，无需重启服务")

# ==================== 文件管理 ====================

def show_file_management():
    """显示文件管理页面"""
    st.title("📁 文件管理")
    st.markdown("---")
    
    # 初始化session_state
    if 'file_page' not in st.session_state:
        st.session_state.file_page = 1
    if 'selected_files' not in st.session_state:
        st.session_state.selected_files = []
    
    try:
        # 获取存储统计信息
        stats = get_storage_stats()
        
        # 显示存储统计卡片
        col1, col2, col3, col4 = st.columns(4)
        
        with col1:
            st.metric(
                "📄 临时源文件",
                f"{stats.get('temp_source_count', 0)}个",
                f"{stats.get('temp_source_size_mb', 0):.2f}MB"
            )
        
        with col2:
            st.metric(
                "📋 临时模板文件",
                f"{stats.get('temp_template_count', 0)}个",
                f"{stats.get('temp_template_size_mb', 0):.2f}MB"
            )
        
        with col3:
            st.metric(
                "✅ 转换结果文件",
                f"{stats.get('results_count', 0)}个",
                f"{stats.get('results_size_mb', 0):.2f}MB"
            )
        
        with col4:
            results_count = stats.get('results_count', 0)
            st.metric(
                "📄 结果文件",
                f"{results_count}个",
                f"{stats.get('results_size_mb', 0):.2f}MB"
            )
        
        st.markdown(f"**总占用空间**: {stats.get('total_size_mb', 0):.2f}MB")
        st.markdown("---")
        
        # 操作按钮
        col_btn1, col_btn2 = st.columns([1, 4])
        
        with col_btn1:
            if st.button("🗑️ 清理所有临时文件", type="primary", use_container_width=True):
                from file_manager import get_file_manager
                fm = get_file_manager()
                cleanup_result = fm.cleanup_temp_files()
                st.success(f"✅ 清理完成！删除了 {cleanup_result['source_files'] + cleanup_result['template_files']} 个临时文件")
                st.rerun()
        
        with col_btn2:
            if st.session_state.selected_files:
                if st.button(f"❌ 删除选中的 {len(st.session_state.selected_files)} 个文件", type="secondary", use_container_width=True):
                    # 确认对话框
                    st.warning(f"⚠️ 确定要删除 {len(st.session_state.selected_files)} 个文件吗？此操作不可恢复！")
                    if st.button("✅ 确认删除", type="primary"):
                        result = delete_files(st.session_state.selected_files)
                        st.success(f"✅ 删除完成！成功: {result['success']}, 失败: {result['failed']}")
                        if result['errors']:
                            for error in result['errors']:
                                st.error(error)
                        st.session_state.selected_files = []
                        st.rerun()
        
        st.markdown("---")
        
        # 获取文件列表（分页）
        page_size = 20
        file_data = get_file_list(page=st.session_state.file_page, page_size=page_size)
        files = file_data.get('files', [])
        pagination = file_data.get('pagination', {})
        
        if not files:
            st.info("📭 暂无文件")
        else:
            # 构建表格数据
            table_data = []
            for file_info in files:
                file_id = file_info['file_id']
                is_selected = file_id in st.session_state.selected_files
                
                # 复选框
                checkbox = st.checkbox(
                    "选择",
                    value=is_selected,
                    key=f"checkbox_{file_id}",
                    label_visibility="collapsed"
                )
                
                # 更新选中状态
                if checkbox and file_id not in st.session_state.selected_files:
                    st.session_state.selected_files.append(file_id)
                elif not checkbox and file_id in st.session_state.selected_files:
                    st.session_state.selected_files.remove(file_id)
                
                table_data.append({
                    '选择': checkbox,
                    '用户ID': file_info.get('user_id', 'unknown')[:12],
                    '文件名': file_info['filename'],
                    '文件类型': file_info['file_type'],
                    # [TZ 2026-11-24] 统一走 format_local()，不再裸截断 ISO 串
                    '生成时间': format_local(file_info.get('created_at', '')),
                    '大小(KB)': file_info['size_kb'],
                    '文件ID': file_id  # 隐藏列，用于删除
                })
            
            # 全选/取消全选按钮
            col_select1, col_select2 = st.columns(2)
            with col_select1:
                if st.button("☑️ 全选", key="select_all"):
                    for file_info in files:
                        file_id = file_info['file_id']
                        if file_id not in st.session_state.selected_files:
                            st.session_state.selected_files.append(file_id)
                    st.rerun()
            
            with col_select2:
                if st.button("☐ 取消全选", key="deselect_all"):
                    st.session_state.selected_files = []
                    st.rerun()
            
            # 显示文件列表
            st.dataframe(
                table_data,
                column_config={
                    "选择": st.column_config.CheckboxColumn(width="small"),
                    "用户ID": st.column_config.TextColumn(width="medium"),
                    "文件名": st.column_config.TextColumn(width="large"),
                    "文件类型": st.column_config.TextColumn(width="small"),
                    "生成时间": st.column_config.DatetimeColumn(width="medium"),
                    "大小(KB)": st.column_config.NumberColumn(format="%.2f", width="small"),
                    "状态": st.column_config.TextColumn(width="small"),
                    "文件ID": None  # 隐藏列
                },
                hide_index=True,
                use_container_width=True
            )
            
            # 分页控件
            total_pages = pagination.get('total_pages', 1)
            total_count = pagination.get('total_count', 0)
            
            st.markdown(f"**共 {total_count} 个文件，第 {st.session_state.file_page}/{total_pages} 页**")
            
            col_prev, col_mid, col_next = st.columns([1, 3, 1])
            
            with col_prev:
                if st.session_state.file_page > 1:
                    if st.button("⬅️ 上一页", use_container_width=True):
                        st.session_state.file_page -= 1
                        st.rerun()
            
            with col_next:
                if st.session_state.file_page < total_pages:
                    if st.button("下一页 ➡️", use_container_width=True):
                        st.session_state.file_page += 1
                        st.rerun()
            
            # 页码跳转
            with col_mid:
                new_page = st.number_input(
                    "跳转到页码",
                    min_value=1,
                    max_value=total_pages,
                    value=st.session_state.file_page,
                    step=1,
                    key="page_jump"
                )
                if new_page != st.session_state.file_page:
                    st.session_state.file_page = new_page
                    st.rerun()
        
    except Exception as e:
        st.error(f"❌ 加载文件列表失败: {str(e)}")
        st.exception(e)

# ==================== 主界面 ====================

def main():
    """主函数"""
    
    # 侧边栏导航
    with st.sidebar:
        st.header("🔧 管理后台")
        st.markdown("---")
        
        page = st.radio(
            "选择页面",
            [
                "📊 数据看板",
                "👥 用户管理",
                "📋 转换任务",
                "💬 用户反馈",
                "💰 订单管理",
                "⚙️ 系统配置",
                "📁 文件管理"
            ],
            label_visibility="collapsed"
        )
        
        st.markdown("---")
        st.caption("© 2026 WordStyle Pro")
        st.caption("版本: v2.9.0")
    
    # 根据选择显示不同页面
    if page == "📊 数据看板":
        show_dashboard()
    elif page == "👥 用户管理":
        show_user_management()
    elif page == "📋 转换任务":
        show_task_management()
    elif page == "💬 用户反馈":
        show_feedback_management()
    elif page == "💰 订单管理":
        show_order_management()
    elif page == "⚙️ 系统配置":
        show_system_config()
    elif page == "📁 文件管理":
        show_file_management()

if __name__ == "__main__":
    main()
