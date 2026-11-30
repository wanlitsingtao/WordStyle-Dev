# -*- coding: utf-8 -*-
"""全系统统一时间口径：北京时间（UTC+08:00，固定，不依赖浏览器）。

为什么固定北京时间
------------------
本软件只面向国内用户（用户 2026-11-26 明确）。Python 跑在服务器上，云端
（Streamlit Community Cloud / Render）服务器时区是 UTC，直接用 datetime.now()
会得到比用户手表早 8 小时的时间：转换结果文件名、转换历史、留言时间、
后台各种「创建/登录/提交时间」都会显示成"半夜"。

曾经尝试过由浏览器上报时区（cookie / URL 参数桥），但 Cloud 代理会丢弃 WS
握手的 Cookie 头、独立应用（admin_web.py）还要各自建桥，链路长且线上难以验证。
2026-11-26 起统一为**固定北京时间**：一个常量、一个出口，零重载、零依赖、
100% 确定，本地与云端结果完全一致。

统一口径
--------
① **写入 / 生成**（文件名、时间戳、历史记录、留言、反馈、用户创建登录时间等）
   一律用北京时间：`now_local()` / `local_stamp()` / `now_beijing_iso()`。
② **显示**（前台与后台管理端所有给人看的时间列）
   一律走 `format_local()`：带时区的值（历史 UTC +00:00、新数据 +08:00）
   换算到北京时间；不带时区的历史裸串按既有口径原样显示（本来就是本机
   GMT+8 写的，即北京时间），硬平移反而会改错。
③ **数据库 timestamptz 列**（后端 / Supabase）存 UTC 绝对时刻，这是
   PostgreSQL 的标准语义，不需要也不应该迁移；显示时由 ② 换算成北京时间。
④ **不归本模块管**（内部计时，与时区无关）：文件锁 / 缓存 TTL / 耗时统计 /
   JWT 过期 / 登录会话 Unix 秒 / 任务过期天数；每日额度换日与「今日新增」
   日界按既有运营口径保持不动。
"""
import logging
from datetime import datetime, timedelta, timezone
from typing import Optional

logger = logging.getLogger('WordStyle')

# 全工程唯一的时区常量。任何需要 tzinfo 的地方都从这里取，不要再各写一份。
BEIJING_TZ = timezone(timedelta(hours=8))
TZ_LABEL = "北京时间 UTC+08:00（固定）"


def get_user_tzinfo():
    """返回全系统统一时区：北京时间。

    保留旧函数名是为了兼容既有调用点（views/conversion.py 等）；
    不再读取浏览器 cookie / URL 参数，任何环境下结果恒定。
    """
    return BEIJING_TZ


def now_local():
    """当前北京时间（aware datetime）。"""
    return datetime.now(BEIJING_TZ)


def local_stamp(fmt: str = '%Y%m%d_%H%M%S') -> str:
    """当前北京时间字符串，默认给文件名用（如 20261126_085000）。"""
    return now_local().strftime(fmt)


def now_beijing_iso() -> str:
    """当前北京时间的 ISO 串（带 +08:00 偏移），用于留言/反馈/用户记录落盘。

    带偏移而不是裸串：锚定绝对时刻，format_local() 能正确换算，
    跨时区混排时 sort_key_ts() 也能排对。历史 UTC 值（+00:00）与新值
    在显示层都会被换算成北京时间，无需迁移数据。
    """
    return now_local().isoformat()


def now_utc_iso() -> str:
    """[兼容别名] 历史名称，语义已统一为北京时间。新代码请用 now_beijing_iso()。"""
    return now_beijing_iso()


def _parse_any(value) -> Optional[datetime]:
    """尽力把各种时间戳解析成 datetime；解析不了返回 None（调用方原样保留）。"""
    if isinstance(value, datetime):
        return value
    s = (str(value) if value is not None else '').strip()
    if not s:
        return None
    candidate = s[:-1] + '+00:00' if s.endswith(('Z', 'z')) else s
    try:
        return datetime.fromisoformat(candidate)
    except Exception:
        pass
    for fmt in ('%Y-%m-%d %H:%M:%S.%f', '%Y-%m-%d %H:%M:%S',
                '%Y-%m-%d %H:%M', '%Y-%m-%dT%H:%M:%S'):
        try:
            return datetime.strptime(s, fmt)
        except Exception:
            continue
    return None


def format_local(value, fmt: str = '%Y-%m-%d %H:%M:%S') -> str:
    """把时间戳按**北京时间**显示（前台与后台管理端统一出口）。

    - 带时区的值（历史 UTC +00:00 / 新数据 +08:00 / DB timestamptz）→ 换算到北京。
    - 不带时区的裸串（改动前的历史数据）→ 原样返回，绝不平移：老数据是本机
      GMT+8 写的，本来就是北京时间，硬加 8 小时只会把对的时间改错。
    - 空值/垃圾值 → 原样返回，不吞内容。
    """
    dt = _parse_any(value)
    if dt is None:
        return '' if value is None else str(value)
    if dt.tzinfo is None:
        return dt.strftime(fmt)
    try:
        return dt.astimezone(BEIJING_TZ).strftime(fmt)
    except Exception:
        return dt.strftime(fmt)


def sort_key_ts(value) -> float:
    """按绝对时刻排序的安全键；裸串按北京时间解释（与写入口径一致）。"""
    dt = _parse_any(value)
    if dt is None:
        return float('-inf')
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=BEIJING_TZ)
    try:
        return dt.timestamp()
    except Exception:
        return float('-inf')


def describe_user_tz() -> str:
    """诊断用：固定文字，不再有「首帧拿不到 / 回退」这类中间态。"""
    return TZ_LABEL
