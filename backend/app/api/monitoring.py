# -*- coding: utf-8 -*-
"""
监控和指标API
"""
from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session
from sqlalchemy import text
from app.core.database import get_db
from datetime import datetime, timedelta, timezone

router = APIRouter(tags=["监控"])

# [2026-11-26] 全系统时间统一北京时间（软件只面向国内用户）。后端是独立进程，
# 不能依赖项目根的 user_tz，这里用内置 +08:00 常量；与 api/admin.py 的 _BEIJING_TZ 同值。
_BEIJING_TZ = timezone(timedelta(hours=8))


def _beijing_today_window():
    """北京时间「今天」的半开区间 [start, end)（带 +08:00 的绝对时刻）。

    「今日」统计原先写 DATE(created_at) = CURRENT_DATE，用的是数据库会话时区
    （Render / Supabase = UTC）的日期：北京时间 0 点到 8 点发生的任务会被算到「昨天」。
    改成用北京时间 0 点划界，并把边界作为**带时区的绝对时刻**传给 SQL ——
    不用 AT TIME ZONE 等数据库方言，timestamp / timestamptz 列都适用。
    """
    now = datetime.now(_BEIJING_TZ)
    start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    return start, start + timedelta(days=1)


# 注意：/health端点已在main.py中定义，此处不再重复定义
# 避免路由冲突导致405错误


@router.get("/metrics")
def get_metrics(db: Session = Depends(get_db)):
    """
    获取系统指标
    
    返回关键业务指标，用于监控和告警。
    """
    metrics = {}
    
    try:
        # 「今日」按北京时间划界（见 _beijing_today_window）
        day_start, day_end = _beijing_today_window()

        # 用户总数
        result = db.execute(text("SELECT COUNT(*) FROM users"))
        metrics['total_users'] = result.scalar() or 0

        # 今日活跃用户（今日有转换任务的用户）
        result = db.execute(
            text("SELECT COUNT(DISTINCT user_id) FROM conversion_tasks "
                 "WHERE created_at >= :day_start AND created_at < :day_end"),
            {"day_start": day_start, "day_end": day_end}
        )
        metrics['daily_active_users'] = result.scalar() or 0

        # 今日转换任务数
        result = db.execute(
            text("SELECT COUNT(*) FROM conversion_tasks "
                 "WHERE created_at >= :day_start AND created_at < :day_end"),
            {"day_start": day_start, "day_end": day_end}
        )
        metrics['daily_tasks'] = result.scalar() or 0
        
        # 待处理任务数
        result = db.execute(text(
            "SELECT COUNT(*) FROM conversion_tasks WHERE status = 'PENDING'"
        ))
        metrics['pending_tasks'] = result.scalar() or 0
        
        # 处理中任务数
        result = db.execute(text(
            "SELECT COUNT(*) FROM conversion_tasks WHERE status = 'PROCESSING'"
        ))
        metrics['processing_tasks'] = result.scalar() or 0
        
        # 订单相关统计已移除（项目无充值/订单功能）
        metrics['daily_orders'] = 0
        metrics['daily_revenue'] = 0.0
        metrics['total_orders'] = 0
        metrics['total_revenue'] = 0.0
        
        # 系统配置
        result = db.execute(text(
            "SELECT config_key, config_value FROM system_config"
        ))
        configs = result.fetchall()
        metrics['config'] = {row[0]: row[1] for row in configs}
        
        metrics['status'] = 'ok'
        
    except Exception as e:
        metrics['status'] = 'error'
        metrics['error'] = str(e)
    
    return metrics


@router.get("/metrics/summary")
def get_summary_metrics(db: Session = Depends(get_db)):
    """
    获取简化版指标（用于快速健康检查）
    """
    try:
        # 数据库连接测试
        db.execute(text("SELECT 1"))
        
        # 基本统计
        result = db.execute(text("SELECT COUNT(*) FROM users"))
        total_users = result.scalar() or 0
        
        result = db.execute(text(
            "SELECT COUNT(*) FROM conversion_tasks WHERE status = 'PENDING'"
        ))
        pending_tasks = result.scalar() or 0
        
        return {
            "status": "healthy",
            "total_users": total_users,
            "pending_tasks": pending_tasks,
            "database": "connected"
        }
        
    except Exception as e:
        return {
            "status": "unhealthy",
            "error": str(e),
            "database": "disconnected"
        }
