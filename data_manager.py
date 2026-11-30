# -*- coding: utf-8 -*-
"""
统一数据访问层 - 支持三模式（SQLite/Supabase/API）
自动检测环境并选择合适的数据源
- local: 本地开发（SQLite + JSON）
- supabase: 直接连接 Supabase（Render 等允许出站数据库连接的环境）
- api: 通过后端 API 获取数据（Streamlit Cloud 等受限环境）

[2026-05-18] 修复：确保 get_all_configs 和 update_config 函数可被正确导入
"""
import os
import sys
import json
import uuid
import logging
import hashlib
import requests
from pathlib import Path
from typing import Dict, List, Optional, Any
from datetime import datetime, timezone, timedelta

# 配置日志
logger = logging.getLogger(__name__)

# 导入配置
sys.path.insert(0, os.path.dirname(__file__))
from config import DATA_SOURCE, DATABASE_URL, BACKEND_URL, USER_DATA_FILE, TASKS_DB_FILE


# ==================== 统一时间口径（固定北京时间 UTC+08:00）====================
# [2026-11-26] 软件只面向国内用户，全系统时间固定北京时间。user_tz 采用**函数内
# 延迟导入**：本模块在精简沙箱里可能没有 user_tz，顶层导入会让整条数据访问层
# import 失败；降级分支同样用内置 +08:00，绝不退回服务器本地时间（云端是 UTC）。
def _beijing_now():
    try:
        from user_tz import now_local
        return now_local()
    except Exception:
        return datetime.now(timezone(timedelta(hours=8)))


def _beijing_iso() -> str:
    """当前北京时间的 ISO 串（带 +08:00），用于 JSON 里的 created_at / last_login。"""
    return _beijing_now().isoformat()


def _beijing_today_str() -> str:
    """北京时间的今天（YYYY-MM-DD），用于每日免费额度日界。"""
    return _beijing_now().strftime('%Y-%m-%d')


def _beijing_date_of(value) -> str:
    """把数据库读出的时间（可能是 aware UTC / 裸串）换算成北京时间日期串。"""
    if value is None:
        return ''
    try:
        if isinstance(value, datetime):
            if value.tzinfo is None:
                return value.strftime('%Y-%m-%d')
            return value.astimezone(timezone(timedelta(hours=8))).strftime('%Y-%m-%d')
        from user_tz import format_local
        return format_local(value, '%Y-%m-%d')
    except Exception:
        return ''

# 初始化异常记录（Supabase/API 分支回退到 local 时写入，供诊断面板展示）
DATA_SOURCE_INIT_ERROR = ""

# ==================== 本地模式导入 ====================
if DATA_SOURCE == "local":
    from user_manager import (
        load_user_data as _load_user,
        save_user_data as _save_user,
        load_all_users_data as _load_all_users,
        claim_free_paragraphs as _claim_free,
        recharge_user as _recharge_user,
        deduct_paragraphs as _deduct_paragraphs,
        add_conversion_record as _add_conversion_record,
        get_user_stats as _get_user_stats,
        generate_user_id as _generate_user_id,
    )
    from task_manager import (
        create_task as _create_task,
        update_task_status as _update_task_status,
        complete_task as _complete_task,
        fail_task as _fail_task,
        get_all_tasks as _get_all_tasks,
        get_task_stats as _get_task_stats,
        register_or_login_user as _register_user,
        get_user_active_task as _get_user_active_task,
        get_user_completed_tasks as _get_user_completed_tasks,
        has_active_task as _has_active_task,
        cleanup_expired_tasks as _cleanup_expired_tasks,
    )
    
    # [FIX 2026-09-10] 原先这里定义了一个 local 私有的 `_get_or_create_user_by_device`，
    # 但 `get_or_create_user_by_device` 的 local 分支在模块级重定义时被遗漏（只留了 api/supabase 两个分支），
    # 导致该分支调用同名的未定义私有名 → NameError: name '_get_or_create_user_by_device' is not defined。
    # 现已把 local 实现内联进模块级的 `get_or_create_user_by_device`，此处不再重复定义，
    # 避免「分支内定义的同名私有函数」与「模块级统一实现」两套逻辑长期漂移。

    print(f"[OK] 数据访问层初始化：本地模式 (SQLite + JSON)")

# ==================== Supabase 模式导入 ====================
elif DATA_SOURCE == "supabase":
    try:
        # 添加 backend 路径
        backend_path = Path(__file__).parent / "backend"
        sys.path.insert(0, str(backend_path))
        
        from app.core.database import SessionLocal
        from app.models import User, ConversionTask
        
        def _load_user(user_id: str) -> Dict[str, Any]:
            """从 Supabase 加载用户数据
            
            防御性编程：失败时返回默认用户数据，而不是None
            
            [FIX] 修复：正确读取 style_mappings、conversion_history 等 JSONB 字段
            """
            db = SessionLocal()
            try:
                user = db.query(User).filter(User.id == user_id).first()
                if user:
                    # [FIX] 安全读取 JSONB 字段（可能为 None、dict、list）
                    raw_style_mappings = getattr(user, 'style_mappings', None)
                    style_mappings = raw_style_mappings if isinstance(raw_style_mappings, dict) else {}
                    raw_conv_history = getattr(user, 'conversion_history', None)
                    conversion_history = raw_conv_history if isinstance(raw_conv_history, list) else []
                    return {
                        'user_id': user.id,
                        'balance': float(user.balance or 0),
                        'paragraphs_remaining': int(user.paragraphs_remaining or 0),
                        'total_paragraphs_used': int(user.total_paragraphs_used or 0),
                        'total_converted': int(user.total_converted or 0),
                        'is_active': bool(user.is_active),
                        'created_at': user.created_at.isoformat() if user.created_at else '',
                        'last_login': user.last_login.isoformat() if user.last_login else '',
                        'conversion_history': conversion_history,
                        'style_mappings': style_mappings,
                    }
                # 用户不存在时返回默认数据而不是None
                logger.warning(f" 用户不存在: {user_id}，返回默认用户数据")
                return {
                    'user_id': user_id,
                    'balance': 0.0,
                    'paragraphs_remaining': 0,
                    'total_paragraphs_used': 0,
                    'total_converted': 0,
                    'is_active': False,
                    'created_at': '',
                    'last_login': '',
                    'conversion_history': [],
                    'style_mappings': {},
                }
            except Exception as e:
                logger.error(f" Supabase加载用户数据异常: {e}，返回默认数据")
                return {
                    'user_id': user_id,
                    'balance': 0.0,
                    'paragraphs_remaining': 0,
                    'total_paragraphs_used': 0,
                    'total_converted': 0,
                    'is_active': False,
                    'created_at': '',
                    'last_login': '',
                    'conversion_history': [],
                    'style_mappings': {},
                }
            finally:
                db.close()
        
        def _save_user(user_data: Dict[str, Any], user_id: str = None):
            """保存用户数据到 Supabase

            保存配置字段（style_mappings、conversion_history）以及计费字段
            （balance、paragraphs_remaining、total_paragraphs_used、total_converted）。

            [FIX] 修复 supabase 模式下转换后段落额度不减少的问题：
            之前只保存配置字段、不保存计费字段，导致 app.py 在 user_data 字典中
            扣减段落额度后无法持久化到数据库。现在同时保存计费字段。
            """
            if not user_id:
                logger.warning("⚠ _save_user 缺少 user_id，跳过保存")
                return
            db = SessionLocal()
            try:
                user = db.query(User).filter(User.id == user_id).first()
                if user:
                    # 保存配置字段
                    if 'style_mappings' in user_data:
                        user.style_mappings = user_data['style_mappings']
                    if 'conversion_history' in user_data:
                        user.conversion_history = user_data['conversion_history']
                    # [FIX] 保存计费字段，确保段落额度扣减、累计使用量能持久化
                    if 'balance' in user_data:
                        user.balance = user_data['balance']
                    if 'paragraphs_remaining' in user_data:
                        user.paragraphs_remaining = user_data['paragraphs_remaining']
                    if 'total_paragraphs_used' in user_data:
                        user.total_paragraphs_used = user_data['total_paragraphs_used']
                    if 'total_converted' in user_data:
                        user.total_converted = user_data['total_converted']
                    user.updated_at = datetime.now()
                    db.commit()
                    logger.info(f"[OK] 用户 {user_id} 的数据已保存到数据库")
                else:
                    logger.warning(f"⚠ 用户 {user_id} 不存在于数据库，无法保存")
            except Exception as e:
                db.rollback()
                logger.error(f" Supabase保存用户数据异常: {e}")
            finally:
                db.close()
        
        def _load_all_users() -> List[Dict[str, Any]]:
            """从 Supabase 加载所有用户
            
            [FIX] 修复：正确读取 style_mappings、conversion_history 等 JSONB 字段
            """
            db = SessionLocal()
            try:
                users = db.query(User).all()
                result = []
                for u in users:
                    raw_style_mappings = getattr(u, 'style_mappings', None)
                    style_mappings = raw_style_mappings if isinstance(raw_style_mappings, dict) else {}
                    raw_conv_history = getattr(u, 'conversion_history', None)
                    conversion_history = raw_conv_history if isinstance(raw_conv_history, list) else []
                    result.append({
                        'user_id': u.id,
                        'username': (getattr(u, 'username', None) or ''),  # [NEW] 管理后台用户列表展示用户名
                        'balance': float(u.balance or 0),
                        'paragraphs_remaining': int(u.paragraphs_remaining or 0),
                        'total_paragraphs_used': int(u.total_paragraphs_used or 0),
                        'total_converted': int(u.total_converted or 0),
                        'is_active': bool(u.is_active),
                        'created_at': u.created_at.isoformat() if u.created_at else '',
                        'last_login': u.last_login.isoformat() if u.last_login else '',
                        'conversion_history': conversion_history,
                        'style_mappings': style_mappings,
                    })
                return result
            finally:
                db.close()
        
        def _register_user(user_id: str, user_data: Dict[str, Any]):
            """注册或更新用户到 Supabase
            
            [FIX] 修复：创建/更新用户时同步携带 style_mappings
            """
            db = SessionLocal()
            try:
                user = db.query(User).filter(User.id == user_id).first()
                if user:
                    # 更新现有用户
                    user.balance = user_data.get('balance', 0)
                    user.paragraphs_remaining = user_data.get('paragraphs_remaining', 0)
                    user.total_paragraphs_used = user_data.get('total_paragraphs_used', 0)
                    user.total_converted = user_data.get('total_converted', 0)
                    if 'style_mappings' in user_data:
                        user.style_mappings = user_data['style_mappings']
                    user.last_login = datetime.now()
                else:
                    # 创建新用户
                    user = User(
                        id=user_id,
                        balance=user_data.get('balance', 0),
                        paragraphs_remaining=user_data.get('paragraphs_remaining', 0),
                        total_paragraphs_used=user_data.get('total_paragraphs_used', 0),
                        total_converted=user_data.get('total_converted', 0),
                        is_active=True,
                        style_mappings=user_data.get('style_mappings', {}),
                        created_at=datetime.now(),
                        last_login=datetime.now(),
                    )
                    db.add(user)
                db.commit()
            except Exception as e:
                db.rollback()
                raise e
            finally:
                db.close()
        
        def _create_task(*args, **kwargs):
            """创建任务（Supabase 模式）"""
            # TODO: 实现 Supabase 任务创建
            pass
        
        def _complete_task(*args, **kwargs):
            """完成任务（Supabase 模式）"""
            # TODO: 实现 Supabase 任务完成
            pass
        
        def _fail_task(*args, **kwargs):
            """标记任务失败（Supabase 模式）"""
            # TODO: 实现 Supabase 任务失败
            pass
        
        def _get_all_tasks(status_filter=None, limit=100, offset=0):
            """获取所有任务（Supabase 模式）"""
            db = SessionLocal()
            try:
                query = db.query(ConversionTask)
                if status_filter and status_filter != 'ALL':
                    query = query.filter(ConversionTask.status == status_filter)
                
                tasks = query.order_by(ConversionTask.created_at.desc()).limit(limit).offset(offset).all()
                
                return [
                    {
                        'task_id': str(t.id),  # 使用id字段并转换为字符串
                        'user_id': t.user_id,
                        'filename': t.source_file,  # 使用source_file字段
                        'file_count': 1,  # 默认值
                        'paragraphs': t.paragraphs,
                        'cost': float(t.cost if hasattr(t, 'cost') else 0),
                        'status': t.status,
                        'progress': t.progress,
                        'created_at': t.created_at.isoformat() if t.created_at else '',
                        'completed_at': t.completed_at.isoformat() if t.completed_at else '',
                        'error_message': t.error_message,
                    }
                    for t in tasks
                ]
            finally:
                db.close()
        
        def _get_task_stats():
            """获取任务统计（Supabase 模式）"""
            db = SessionLocal()
            try:
                total = db.query(ConversionTask).count()
                completed = db.query(ConversionTask).filter(
                    ConversionTask.status == 'COMPLETED'
                ).count()
                processing = db.query(ConversionTask).filter(
                    ConversionTask.status == 'PROCESSING'
                ).count()
                pending = db.query(ConversionTask).filter(
                    ConversionTask.status == 'PENDING'
                ).count()
                failed = db.query(ConversionTask).filter(
                    ConversionTask.status == 'FAILED'
                ).count()
                
                return {
                    'total_tasks': total,
                    'completed_tasks': completed,
                    'processing_tasks': processing,
                    'pending_tasks': pending,
                    'failed_tasks': failed,
                }
            finally:
                db.close()
        
        # 用户管理相关函数（Supabase 模式 - 完整实现）
        def _claim_free(user_id=None):
            """领取免费段落（Supabase 模式）- 每日只领取一次，从 system_config 动态读取额度"""
            # 从 system_config 表动态读取免费段落数
            try:
                config_val = get_config('free_paragraphs_daily')
                free_paragraphs = int(config_val) if config_val else 10000
            except Exception:
                free_paragraphs = 10000
            
            db = SessionLocal()
            try:
                user = db.query(User).filter(User.id == user_id).first()
                if user:
                    # [2026-11-26] 日界统一北京时间：DB 里是 UTC 绝对时刻，先换算再比日期
                    today = _beijing_today_str()
                    
                    # 检查今日是否已领取
                    if user.last_claim_date:
                        if _beijing_date_of(user.last_claim_date) == today:
                            # 今日已领取，不再重复发放
                            return 0
                    
                    # 今日首次领取：重置为免费额度（不累计）
                    user.paragraphs_remaining = free_paragraphs
                    user.last_claim_date = datetime.now()
                    db.commit()
                    return free_paragraphs
                return 0
            except Exception as e:
                db.rollback()
                print(f"[WARN] 领取免费段落失败: {e}")
                return 0
            finally:
                db.close()
        
        def _recharge_user(amount, package_label, user_id=None):
            """充值用户（Supabase 模式）"""
            # 计算段落数：1元 = 1000段落
            paragraphs = int(amount * 1000)
            
            db = SessionLocal()
            try:
                user = db.query(User).filter(User.id == user_id).first()
                if user:
                    user.balance += amount
                    user.paragraphs_remaining += paragraphs
                    db.commit()
                    return {
                        'success': True,
                        'amount': amount,
                        'paragraphs': paragraphs,
                        'new_balance': user.balance,
                        'new_paragraphs': user.paragraphs_remaining
                    }
                return {'success': False, 'error': '用户不存在'}
            except Exception as e:
                db.rollback()
                print(f"[WARN] 充值失败: {e}")
                return {'success': False, 'error': str(e)}
            finally:
                db.close()
        
        def _deduct_paragraphs(paragraphs, user_id=None):
            """扣除段落（Supabase 模式）"""
            db = SessionLocal()
            try:
                user = db.query(User).filter(User.id == user_id).first()
                if user:
                    if user.paragraphs_remaining >= paragraphs:
                        user.paragraphs_remaining -= paragraphs
                        db.commit()
                        return True
                    else:
                        return False  # 余额不足
                return False
            except Exception as e:
                db.rollback()
                print(f"[WARN] 扣除段落失败: {e}")
                return False
            finally:
                db.close()
        
        def _add_conversion_record(files_count, success_count, failed_count, user_id=None, paragraphs=0):
            """添加转换记录（Supabase 模式）"""
            # Supabase 模式下，转换记录通过 ConversionTask 表管理
            # 此函数主要用于兼容性，实际在任务完成时自动记录
            pass
        
        def _get_user_stats(user_id=None):
            """获取用户统计（Supabase 模式）"""
            db = SessionLocal()
            try:
                user = db.query(User).filter(User.id == user_id).first()
                if user:
                    return {
                        'user_id': str(user.id),
                        'balance': float(user.balance or 0),
                        'paragraphs_remaining': int(user.paragraphs_remaining or 0),
                        'is_active': bool(user.is_active),
                        'created_at': user.created_at.isoformat() if user.created_at else '',
                    }
                return {}
            finally:
                db.close()
        
        def _generate_user_id():
            """生成用户ID（Supabase 模式）"""
            import uuid
            return str(uuid.uuid4())
        
        def _create_task(task_id, user_id, filename, file_count=1, paragraphs=0, cost=0.0):
            """创建任务（Supabase 模式）"""
            db = SessionLocal()
            try:
                task = ConversionTask(
                    task_id=task_id,
                    user_id=user_id,
                    filename=filename,
                    file_count=file_count,
                    paragraphs=paragraphs,
                    cost=cost,
                    status='PENDING',
                    progress=0
                )
                db.add(task)
                db.commit()
                return task_id
            except Exception as e:
                db.rollback()
                print(f"[WARN] 创建任务失败: {e}")
                return None
            finally:
                db.close()
        
        def _update_task_status(task_id, status, progress=None, error_message=None):
            """更新任务状态（Supabase 模式）"""
            db = SessionLocal()
            try:
                task = db.query(ConversionTask).filter(ConversionTask.task_id == task_id).first()
                if task:
                    task.status = status
                    if progress is not None:
                        task.progress = progress
                    if error_message is not None:
                        task.error_message = error_message
                    if status == 'COMPLETED':
                        task.completed_at = datetime.now()
                    db.commit()
                    return True
                return False
            except Exception as e:
                db.rollback()
                print(f"[WARN] 更新任务状态失败: {e}")
                return False
            finally:
                db.close()
        
        def _complete_task(task_id):
            """完成任务（Supabase 模式）"""
            return _update_task_status(task_id, 'COMPLETED', progress=100)
        
        def _fail_task(task_id, error_message=""):
            """标记任务失败（Supabase 模式）"""
            return _update_task_status(task_id, 'FAILED', error_message=error_message)
        
        def _get_user_active_task(user_id):
            """获取用户活动任务（Supabase 模式）"""
            db = SessionLocal()
            try:
                task = db.query(ConversionTask).filter(
                    ConversionTask.user_id == user_id,
                    ConversionTask.status.in_(['PENDING', 'PROCESSING'])
                ).first()
                return task
            finally:
                db.close()
        
        def _get_user_completed_tasks(user_id, limit=20):
            """获取用户已完成任务（Supabase 模式）"""
            db = SessionLocal()
            try:
                tasks = db.query(ConversionTask).filter(
                    ConversionTask.user_id == user_id,
                    ConversionTask.status == 'COMPLETED'
                ).order_by(ConversionTask.created_at.desc()).limit(limit).all()
                
                return [
                    {
                        'task_id': t.task_id,
                        'filename': t.filename,
                        'paragraphs': t.paragraphs,
                        'cost': float(t.cost or 0),
                        'created_at': t.created_at.isoformat() if t.created_at else '',
                        'completed_at': t.completed_at.isoformat() if t.completed_at else '',
                    }
                    for t in tasks
                ]
            finally:
                db.close()
        
        def _has_active_task(user_id):
            """检查用户是否有活动任务（Supabase 模式）"""
            return _get_user_active_task(user_id) is not None
        
        def _cleanup_expired_tasks():
            """清理过期任务（Supabase 模式）"""
            from config import TASK_EXPIRY_DAYS
            from datetime import timedelta
            
            db = SessionLocal()
            try:
                expiry_date = datetime.now() - timedelta(days=TASK_EXPIRY_DAYS)
                deleted = db.query(ConversionTask).filter(
                    ConversionTask.created_at < expiry_date,
                    ConversionTask.status == 'COMPLETED'
                ).delete()
                db.commit()
                return deleted
            except Exception as e:
                db.rollback()
                print(f"[WARN] 清理过期任务失败: {e}")
                return 0
            finally:
                db.close()
        
        def _get_all_feedbacks_from_db():
            """从数据库获取所有反馈（Supabase 模式）"""
            from app.models import Feedback
            
            db = SessionLocal()
            try:
                feedbacks = db.query(Feedback).order_by(Feedback.created_at.desc()).all()
                
                return [
                    {
                        'id': str(fb.id),
                        'user_id': fb.user_id,
                        'feedback_type': fb.feedback_type,
                        'title': fb.title,
                        'description': fb.description,
                        'contact': fb.contact,
                        'status': fb.status,
                        'created_at': fb.created_at.isoformat() if fb.created_at else '',
                    }
                    for fb in feedbacks
                ]
            except Exception as e:
                print(f"[WARN] 获取反馈列表失败: {e}")
                return []
            finally:
                db.close()
        
        print(f"[OK] 数据访问层初始化：Supabase 模式 (PostgreSQL)")
    
    except ImportError as e:
        import traceback
        error_msg = f"Supabase 模式初始化失败: {e}"
        print(f" {error_msg}")
        print(f"   详细错误: {traceback.format_exc()}")
        print("   回退到本地模式")
        # [2026-10-06] 把初始化失败原因暴露给诊断面板，方便云端排查
        DATA_SOURCE_INIT_ERROR = traceback.format_exc()
        DATA_SOURCE = "local"
        from user_manager import (
            load_user_data as _load_user,
            save_user_data as _save_user,
            load_all_users_data as _load_all_users,
        )
        from task_manager import (
            create_task as _create_task,
            complete_task as _complete_task,
            fail_task as _fail_task,
            get_all_tasks as _get_all_tasks,
            get_task_stats as _get_task_stats,
            register_or_login_user as _register_user,
        )
    except Exception as e:
        import traceback
        error_msg = f"Supabase 模式初始化异常: {e}"
        print(f"[ERROR] {error_msg}")
        print(f"   详细错误: {traceback.format_exc()}")
        print("   回退到本地模式")
        # [2026-10-06] 暴露初始化失败原因给诊断面板
        DATA_SOURCE_INIT_ERROR = traceback.format_exc()
        DATA_SOURCE = "local"
        from user_manager import (
            load_user_data as _load_user,
            save_user_data as _save_user,
            load_all_users_data as _load_all_users,
        )
        from task_manager import (
            create_task as _create_task,
            complete_task as _complete_task,
            fail_task as _fail_task,
            get_all_tasks as _get_all_tasks,
            get_task_stats as _get_task_stats,
            register_or_login_user as _register_user,
        )

# ==================== API 模式导入 ====================
elif DATA_SOURCE == "api":
    """
    API 模式：通过后端 API 获取数据
    适用于 Streamlit Cloud 等无法直连数据库的环境
    """
    # 确保 BACKEND_URL 存在
    if not BACKEND_URL:
        print("[WARN] API 模式需要 BACKEND_URL，回退到本地模式")
        DATA_SOURCE = "local"
        from user_manager import (
            load_user_data as _load_user,
            save_user_data as _save_user,
            load_all_users_data as _load_all_users,
        )
        from task_manager import (
            create_task as _create_task,
            complete_task as _complete_task,
            fail_task as _fail_task,
            get_all_tasks as _get_all_tasks,
            get_task_stats as _get_task_stats,
            register_or_login_user as _register_user,
        )
    else:
        print(f" 数据访问层初始化：API 模式 (后端: {BACKEND_URL})")
        
        def _make_api_request(endpoint: str, params: dict = None, method: str = "get", json: dict = None) -> dict:
            """发送 API 请求到后端（支持 GET/POST/PUT）"""
            try:
                # 根据端点自动选择前缀
                # /users/by-device → /api/admin/users/by-device
                # /users/{id}/claim-free → /api/admin/users/{id}/claim-free
                url = f"{BACKEND_URL}/api/admin{endpoint}"
                logger.info(f"[API] API请求: {method.upper()} {url}")
                
                if method.lower() == "get":
                    response = requests.get(url, params=params, timeout=10)
                elif method.lower() == "post":
                    response = requests.post(url, json=json, timeout=10)
                elif method.lower() == "put":
                    response = requests.put(url, json=json, timeout=10)
                else:
                    response = requests.get(url, params=params, timeout=10)
                        
                response.raise_for_status()
                result = response.json()
                logger.info(f"[OK] API响应成功: {endpoint}")
                return result
            except requests.exceptions.Timeout:
                logger.error(f"[TIME] API请求超时 (10秒): {method.upper()} {endpoint}")
                return {}
            except requests.exceptions.ConnectionError as e:
                logger.error(f"[ERROR] API连接失败: {method.upper()} {endpoint} - {e}")
                return {}
            except requests.exceptions.HTTPError as e:
                logger.error(f"[ERROR] API HTTP错误: {method.upper()} {endpoint} - {e.response.status_code} - {e.response.text}")
                return {}
            except Exception as e:
                logger.error(f"[ERROR] API请求异常: {method.upper()} {endpoint} - {type(e).__name__}: {e}")
                return {}
        
        def _load_user(user_id: str) -> Dict[str, Any]:
            """
            从 API 加载用户数据
            
            ⚠ 安全修复：不再使用user_id作为查询参数，改用device_fingerprint
            防止用户通过修改URL参数获取其他用户数据
            
            [OK] 防御性编程：失败时返回默认用户数据，而不是None
            """
            # [TOOL] 从session_state获取device_fingerprint（需要在调用前设置）
            import streamlit as st
            device_fingerprint = st.session_state.get('device_fingerprint', '')
            
            # [OK] 默认用户数据（用于降级）
            default_user_data = {
                'user_id': user_id or 'unknown',
                'balance': 0.0,
                'paragraphs_remaining': 0,
                'total_paragraphs_used': 0,
                'total_converted': 0,
                'is_active': False,
                'created_at': '',
                'last_login': '',
                'conversion_history': [],
                'style_mappings': {},
            }
            
            if not device_fingerprint:
                logger.warning("⚠ API模式缺少device_fingerprint，返回默认用户数据")
                return default_user_data
            
            # 调用 /users/by-device 接口，通过设备指纹获取用户
            result = _make_api_request(
                "/users/by-device",
                method="post",
                json={"device_fingerprint": device_fingerprint}
            )
            
            if result.get('success'):
                # [OK] 修复：后端返回的是扁平结构，不是嵌套的'user'字段
                # 需要正确解析后端返回的用户数据
                if 'user' in result:
                    # 如果后端返回嵌套结构，直接使用
                    return result['user']
                else:
                    # 后端返回扁平结构，构造完整的用户数据字典
                    return {
                        'user_id': result.get('user_id', user_id or 'unknown'),
                        'balance': float(result.get('balance', 0)),
                        'paragraphs_remaining': int(result.get('paragraphs_remaining', 0)),
                        'total_paragraphs_used': int(result.get('total_paragraphs_used', 0)),
                        'total_converted': int(result.get('total_converted', 0)),
                        'is_active': True,
                        'created_at': result.get('created_at', ''),
                        'last_login': result.get('last_login', ''),
                        'conversion_history': result.get('conversion_history', []),
                        'style_mappings': result.get('style_mappings', {}),
                    }
            
            # [OK] API请求失败时返回默认用户数据
            logger.warning(f"⚠ API请求失败，返回默认用户数据: {user_id}")
            return default_user_data
        
        def _save_user(user_data: Dict[str, Any], user_id: str = None):
            """保存用户数据到 API"""
            if user_id:
                return _make_api_request(f"/users/{user_id}", method="post", json=user_data)
            return {}
        
        def _load_all_users() -> List[Dict[str, Any]]:
            """从 API 加载所有用户"""
            result = _make_api_request("/users", params={"limit": 1000})
            return result.get('users', [])
        
        def _register_user(user_id: str, user_data: Dict[str, Any]):
            """注册用户（API 模式）"""
            return _save_user(user_data, user_id)
        
        def _claim_free(user_id=None):
            """领取免费段落（API 模式）"""
            if user_id:
                logger.info(f"[API] API请求: POST /users/{user_id}/claim-free")
                result = _make_api_request(f"/users/{user_id}/claim-free", method="post")
                logger.info(f"[SEARCH] API响应: {result}")
                if result.get('success'):
                    paragraphs = result.get('paragraphs', 0)
                    logger.info(f"[OK] 领取成功: {paragraphs} 段落")
                    return paragraphs
                else:
                    logger.warning(f"⚠ 领取失败: {result.get('error', '未知错误')}")
            return 0
        
        def _recharge_user(amount, package_label, user_id=None):
            """充值用户（API 模式）"""
            pass
        
        def _deduct_paragraphs(paragraphs, user_id=None):
            """扣除段落（API 模式）"""
            if user_id:
                result = _make_api_request(f"/users/{user_id}/deduct", method="post", json={"paragraphs": paragraphs})
                return result.get('success', False)
            return False
        
        def _add_conversion_record(files_count, success_count, failed_count, user_id=None, paragraphs=0):
            """添加转换记录（API 模式）- 写入conversion_tasks表"""
            if not user_id:
                return False
            
            # [OK] 修复：API模式下，通过后端admin API创建ConversionTask记录
            task_data = {
                'user_id': user_id,
                'source_file': 'multiple_files',  # 多文件转换
                'template_file': 'default_template',
                'status': 'COMPLETED',
                'progress': 100,
                'paragraphs': paragraphs,  # [OK] 从参数获取段落数
                'error_message': None
            }
            
            # [OK] 修复：调用 /tasks 端点（_make_api_request会自动添加/api/admin前缀）
            result = _make_api_request("/tasks", method="post", json=task_data)
            return result.get('success', False)
        
        def _get_user_stats(user_id=None) -> Dict[str, Any]:
            """获取用户统计（API 模式）"""
            return {}
        
        def _generate_user_id():
            """生成用户ID（API 模式）"""
            import uuid
            return str(uuid.uuid4())
        
        def _get_or_create_user_by_device(device_fingerprint: str, user_agent: str = None,
                                          legacy_fingerprint: str = None) -> Dict[str, Any]:
            """
            通过设备指纹获取或创建用户（API模式）
            
            Args:
                device_fingerprint: 身份指纹（32位MD5）
                user_agent: User-Agent字符串（可选，用于日志）
                legacy_fingerprint: [IDENTITY v2] 可选的 v1（UA）指纹，用于后端认领历史账号
            
            Returns:
                用户数据字典
            """
            result = _make_api_request(
                "/users/by-device", 
                method="post", 
                json={
                    "device_fingerprint": device_fingerprint,
                    "user_agent": user_agent,
                    "legacy_fingerprint": legacy_fingerprint,
                }
            )
            
            # [TOOL] 检查API请求是否成功
            if not result:
                logger.error(f"[ERROR] API返回空结果，可能是后端服务不可用或网络超时")
                raise Exception("API请求失败：后端服务不可用或网络超时")
            
            if result.get('success'):
                return {
                    'user_id': result['user_id'],
                    'balance': result.get('balance', 0.0),
                    'paragraphs_remaining': result.get('paragraphs_remaining', 0),
                    'total_paragraphs_used': result.get('total_paragraphs_used', 0),  # [OK] 修复：从后端返回中读取，而不是硬编码0
                    'total_converted': result.get('total_converted', 0),
                    'conversion_history': result.get('conversion_history', []),  # [OK] 修复：从后端返回中读取转换历史
                    'is_active': True,
                    'created_at': '',
                    'last_login': '',
                }
            else:
                error_msg = result.get('message', '未知错误')
                logger.error(f"[ERROR] API返回失败: {error_msg}")
                raise Exception(f"API返回失败: {error_msg}")
        
        def _create_task(task_id, user_id, filename, file_count=1, paragraphs=0, cost=0.0):
            """创建任务（API 模式）"""
            task_data = {
                'task_id': task_id,
                'user_id': user_id,
                'filename': filename,
                'paragraphs': paragraphs,
                'cost': cost
            }
            result = _make_api_request("/tasks", method="post", json=task_data)
            return task_id if result.get('success') else None
        
        def _update_task_status(task_id, status, progress=None, error_message=None):
            """更新任务状态（API 模式）"""
            status_data = {'status': status}
            if progress is not None:
                status_data['progress'] = progress
            if error_message is not None:
                status_data['error_message'] = error_message
            
            result = _make_api_request(f"/tasks/{task_id}", method="put", json=status_data)
            return result.get('success', False)
        
        def _complete_task(task_id):
            """完成任务（API 模式）"""
            return _update_task_status(task_id, 'COMPLETED', progress=100)
        
        def _fail_task(task_id, error_message=""):
            """标记任务失败（API 模式）"""
            return _update_task_status(task_id, 'FAILED', error_message=error_message)
        
        def _get_all_tasks(status_filter=None, limit=100, offset=0):
            """从 API 获取所有任务"""
            params = {"skip": offset, "limit": limit}
            if status_filter and status_filter != 'ALL':
                params['status_filter'] = status_filter
            
            result = _make_api_request("/tasks", params=params)
            return result.get('tasks', [])
        
        def _get_task_stats() -> Dict[str, Any]:
            """从 API 获取任务统计"""
            return _make_api_request("/task-stats")
        
        def _get_user_active_task(user_id):
            """获取用户活动任务（API 模式）"""
            tasks = _get_all_tasks(status_filter='PROCESSING', limit=100)
            for task in tasks:
                if task.get('user_id') == user_id:
                    return task
            return None
        
        def _get_user_completed_tasks(user_id, limit=20):
            """获取用户已完成任务（API 模式）"""
            tasks = _get_all_tasks(status_filter='COMPLETED', limit=limit)
            return [t for t in tasks if t.get('user_id') == user_id]
        
        def _has_active_task(user_id):
            """检查用户是否有活动任务（API 模式）"""
            return False
        
        def _cleanup_expired_tasks():
            """清理过期任务（API 模式）"""
            return 0
        
        def _get_all_feedbacks_from_db():
            """从数据库获取所有反馈（API 模式 - 通过后端API）"""
            result = _make_api_request("/feedback/list")
            return result if isinstance(result, list) else []

# ==================== 统一 API ====================

def _ensure_default_tone_rules(user_data: Optional[Dict[str, Any]], user_id: str = None) -> Dict[str, Any]:
    """为没有语气规则的用户初始化并持久化默认规则。

    仅补齐缺失的 _tone_rules，不覆盖已有的个性化规则。
    """
    if not isinstance(user_data, dict) or not user_id:
        return user_data

    style_mappings = user_data.get('style_mappings')
    if not isinstance(style_mappings, dict):
        style_mappings = {}
        user_data['style_mappings'] = style_mappings

    if style_mappings.get('_tone_rules'):
        return user_data

    from tone_rules_manager import ToneRulesManager
    style_mappings['_tone_rules'] = ToneRulesManager.default_rules()
    try:
        _save_user(user_data, user_id)
        logger.info(f"[OK] 已为用户 {user_id} 初始化并持久化默认语气规则")
    except Exception as e:
        logger.error(f"[ERROR] 用户 {user_id} 默认语气规则持久化失败: {e}")
    return user_data

def load_user_data(user_id: str) -> Optional[Dict[str, Any]]:
    """加载用户数据"""
    user_data = _load_user(user_id)
    return _ensure_default_tone_rules(user_data, user_id)

def save_user_data(user_data: Dict[str, Any], user_id: str = None):
    """保存用户数据"""
    # [PERF] 保存成功后标记会话级用户数据缓存失效，下次 rerun 强制重新加载
    # （覆盖转换扣额度、设为默认、充值等所有写路径，避免界面显示旧数据）
    try:
        import streamlit as st
        if hasattr(st, 'session_state') and st.session_state is not None:
            st.session_state.user_data_stale = True
    except Exception:
        pass
    return _save_user(user_data, user_id)


def save_style_mappings_merged(user_id: str, cached_mappings: Dict[str, Any]) -> bool:
    """回写「样式映射」配置：只覆盖自身管辖的键，其余配置保留库内最新值。

    [2026-11-20 Bug #025] 旧写法把会话开始时缓存的整包 file_style_mappings
    直接赋给 user_data['style_mappings'] 写库。用户在祈使语气配置页保存新词之后，
    只要在转换页点过样式映射对话框的任一保存按钮，新词就会被这份旧缓存悄悄回滚，
    界面（会话副本）却仍显示"已保存" —— 这就是「保存不住 / 转换不生效」的根因。

    现在的口径：
      1) 先 load_user_data 新读库里最新的 style_mappings 打底；
      2) 只覆盖样式映射对话框管辖的键：
         - 文件名键（非下划线开头，每个上传文件一份配置）
         - _default_* 系列（「设为默认」写入的默认集）
      3) 其余键（尤其 _tone_rules）一律以库内最新为准，会话缓存不再整包覆盖。
    这样任何操作顺序都不会互相抹掉；没有 _tone_rules 的用户仍由
    _ensure_default_tone_rules 首次加载时补默认值。

    Args:
        user_id: 用户 ID
        cached_mappings: 会话中的 file_style_mappings（可能含 _tone_rules 等旧值）

    Returns:
        bool: 是否成功写入（用户数据加载失败时 False）
    """
    user_data = load_user_data(user_id)
    if not isinstance(user_data, dict):
        return False

    fresh = user_data.get('style_mappings')
    if not isinstance(fresh, dict):
        fresh = {}
    merged = dict(fresh)

    cached = cached_mappings if isinstance(cached_mappings, dict) else {}
    for key, value in cached.items():
        if not key.startswith('_') or key.startswith('_default_'):
            merged[key] = value

    user_data['style_mappings'] = merged
    save_user_data(user_data, user_id)
    return True


def load_all_users_data() -> List[Dict[str, Any]]:
    """加载所有用户数据"""
    return _load_all_users()

def register_or_login_user(user_id: str, user_data: Dict[str, Any]):
    """注册用户或更新登录时间"""
    return _register_user(user_id, user_data)

def claim_free_paragraphs(user_id=None):
    """领取免费段落"""
    return _claim_free(user_id)

def recharge_user(amount, package_label, user_id=None):
    """充值用户"""
    return _recharge_user(amount, package_label, user_id)

def deduct_paragraphs(paragraphs, user_id=None):
    """扣除段落"""
    return _deduct_paragraphs(paragraphs, user_id)

def add_conversion_record(files_count, success_count, failed_count, user_id=None, paragraphs=0):
    """添加转换记录"""
    return _add_conversion_record(files_count, success_count, failed_count, user_id, paragraphs)

def get_user_stats(user_id=None):
    """获取用户统计"""
    return _get_user_stats(user_id)

def generate_user_id():
    """生成用户ID"""
    return _generate_user_id()

def create_task(*args, **kwargs):
    """创建转换任务"""
    return _create_task(*args, **kwargs)

def update_task_status(*args, **kwargs):
    """更新任务状态"""
    return _update_task_status(*args, **kwargs)

def complete_task(*args, **kwargs):
    """标记任务完成"""
    return _complete_task(*args, **kwargs)

def fail_task(*args, **kwargs):
    """标记任务失败"""
    return _fail_task(*args, **kwargs)

def get_all_tasks(status_filter=None, limit=100, offset=0):
    """获取所有任务"""
    return _get_all_tasks(status_filter=status_filter, limit=limit, offset=offset)

def get_task_stats():
    """获取任务统计"""
    return _get_task_stats()

def get_all_feedbacks_from_db():
    """从数据库获取所有反馈（统一数据源）"""
    return _get_all_feedbacks_from_db()

def get_user_active_task(user_id):
    """获取用户活动任务"""
    return _get_user_active_task(user_id)

def get_user_completed_tasks(user_id, limit=20):
    """获取用户已完成任务"""
    return _get_user_completed_tasks(user_id, limit)

def has_active_task(user_id):
    """检查用户是否有活动任务"""
    return _has_active_task(user_id)

def cleanup_expired_tasks():
    """清理过期任务"""
    return _cleanup_expired_tasks()

# ==================== 导出当前数据源类型 ====================
def get_data_source():
    """获取当前数据源类型"""
    return DATA_SOURCE

def _claim_legacy_identity(db, v2_fingerprint: str, legacy_fingerprint: str):
    """把历史（v1 = md5(UA)）账号的 device_fingerprint 原子改写为 v2 指纹。

    [IDENTITY v2] 这是"老用户不丢额度/历史"的关键一步，也是**零结构变更**的实现方式：
    不新建表、不新建列、不复制数据，只把老记录的身份键换成新的浏览器持久化键。
    改写后 v1 指纹在库中即不复存在 → 天然**恰好一次**，无需额外的标记列，
    也天然阻止了"多人共用一个 UA 桶"（第一个到的人认领，其余人各建新号）。

    Returns: 认领成功后的 User 对象；未命中/不满足条件时返回 None。
    """
    try:
        from identity import is_trusted_legacy_fingerprint
    except Exception:
        return None
    if not v2_fingerprint or v2_fingerprint == legacy_fingerprint:
        return None
    if not is_trusted_legacy_fingerprint(legacy_fingerprint):
        return None
    try:
        updated = db.query(User).filter(
            User.device_fingerprint == legacy_fingerprint
        ).update(
            {User.device_fingerprint: v2_fingerprint, User.last_login: datetime.now()},
            synchronize_session=False,
        )
        db.commit()
    except Exception as e:
        db.rollback()
        logger.warning(f"[IDENTITY] 认领历史账号失败（不影响建号）: {e}")
        return None
    if updated != 1:
        return None
    return db.query(User).filter(User.device_fingerprint == v2_fingerprint).first()


def get_or_create_user_by_device(device_fingerprint: str, user_agent: str = None,
                                 legacy_fingerprint: str = None) -> Dict[str, Any]:
    """
    通过设备指纹获取或创建用户（统一接口）

    Args:
        device_fingerprint: 身份指纹（32位MD5）。v2 模式下 = md5("ws2|" + 浏览器持久化ID)
        user_agent: User-Agent字符串（可选，用于日志）
        legacy_fingerprint: [IDENTITY v2] 可选。本次同时可推算出的 v1（UA）指纹，
            仅用于"恰好一次"认领历史账号，不参与身份判定。

    Returns:
        用户数据字典
    """
    # 根据不同数据源调用对应的实现
    if DATA_SOURCE == "api":
        user_data = _get_or_create_user_by_device(device_fingerprint, user_agent, legacy_fingerprint)
        return _ensure_default_tone_rules(user_data, user_data.get('user_id'))
    elif DATA_SOURCE == "supabase":
        # Supabase模式直接使用已有的实现
        # [PERF] 统一使用 app.core.database.SessionLocal（与模块级第139行一致），
        # 避免 backend.app.core.database 二次导入导致重复创建引擎/连接池。
        # [FIX 2026-09-10] 移除函数内冗余的 `from datetime import datetime` / `import hashlib`：
        # 函数内的任何赋值/导入都会把该名字变成**函数局部名**，导致后面的 local 分支
        # 在走到 `hashlib.md5(...)` 时抛 UnboundLocalError（局部变量未绑定）。
        # 二者在模块顶部（L11-17）已导入，直接用即可。
        from app.core.database import SessionLocal

        # 从 system_config 动态读取免费段落数
        try:
            _config_val = get_config('free_paragraphs_daily')
            _free_paras = int(_config_val) if _config_val else 10000
        except Exception:
            _free_paras = 10000
        
        db = SessionLocal()
        try:
            # 优先通过device_fingerprint查询
            user = db.query(User).filter(User.device_fingerprint == device_fingerprint).first()

            # [IDENTITY v2] 未命中 v2 指纹时，尝试"恰好一次"认领该浏览器的历史(v1)账号，
            # 使老用户在切换到 cookie 身份的首次访问就把额度/历史/样式映射带过来。
            if not user and legacy_fingerprint:
                user = _claim_legacy_identity(db, device_fingerprint, legacy_fingerprint)
                if user:
                    logger.info(f"[IDENTITY] 已认领历史账号 → user_id={user.id} "
                                f"(v1={legacy_fingerprint[:12]}… → v2={device_fingerprint[:12]}…)")

            if user:
                # 用户已存在，更新last_login
                user.last_login = datetime.now()
                db.commit()
                
                raw_style_mappings = getattr(user, 'style_mappings', None)
                style_mappings = raw_style_mappings if isinstance(raw_style_mappings, dict) else {}
                raw_conv_history = getattr(user, 'conversion_history', None)
                conversion_history = raw_conv_history if isinstance(raw_conv_history, list) else []
                user_data = {
                    'user_id': user.id,
                    'balance': float(user.balance or 0),
                    'paragraphs_remaining': int(user.paragraphs_remaining or 0),
                    'total_paragraphs_used': int(user.total_paragraphs_used or 0),
                    'total_converted': int(user.total_converted or 0),
                    'is_active': bool(user.is_active),
                    'created_at': user.created_at.isoformat() if user.created_at else '',
                    'last_login': user.last_login.isoformat() if user.last_login else '',
                    'conversion_history': conversion_history,
                    'style_mappings': style_mappings,
                }
                
                return _ensure_default_tone_rules(user_data, user_data.get('user_id'))
            
            # 用户不存在，创建新用户
            # [IDENTITY v2] user_id 改为**随机生成**，不再用 md5("wordstyle_device_"+指纹)[:12]：
            # 旧写法使任何知道某人 UA 的人都能推算出其 user_id（信息泄露），
            # 且让"身份 → ID"可外部预测。改为随机后二者解耦。
            try:
                from identity import new_user_id as _new_user_id
                user_id = _new_user_id()
            except Exception:
                user_id = uuid.uuid4().hex[:12]
            
            new_user = User(
                id=user_id,
                device_fingerprint=device_fingerprint,
                balance=0.0,
                paragraphs_remaining=_free_paras,
                total_paragraphs_used=0,
                total_converted=0,
                is_active=True,
                style_mappings={},
                created_at=datetime.now(),
                last_login=datetime.now(),
            )
            
            db.add(new_user)
            db.commit()
            
            return _ensure_default_tone_rules({
                'user_id': user_id,
                'balance': 0.0,
                'paragraphs_remaining': _free_paras,
                'total_paragraphs_used': 0,
                'total_converted': 0,
                'is_active': True,
                'created_at': _beijing_iso(),
                'last_login': _beijing_iso(),
                'conversion_history': [],
                'style_mappings': {},
            }, user_id)
        finally:
            db.close()
    elif DATA_SOURCE == "local":
        # [FIX 2026-09-10] Local 模式原先调用 `_get_or_create_user_by_device`，
        # 而该函数只在「顶层 DATA_SOURCE == 'local'」时才会被定义；当模块级这里的
        # DATA_SOURCE 为 local 时（例如云端未加载到 secrets，自动回退 local），
        # 该私有名并不存在 → NameError。现改为在本函数内直接内联实现，无外部依赖。
        mapping_file = Path(__file__).parent / "user_mapping.json"

        # 从 config 表动态读取免费额度，读不到时回退到默认值
        try:
            _config_val = get_config('free_paragraphs_daily')
            _free_paras = int(_config_val) if _config_val else 10000
        except Exception as e:
            logger.warning(f"读取免费额度配置失败，使用默认值10000: {e}")
            _free_paras = 10000

        try:
            # 1) 读取设备指纹 → 用户ID 的映射文件
            user_mapping = {}
            if mapping_file.exists():
                with open(mapping_file, 'r', encoding='utf-8') as f:
                    user_mapping = json.load(f)

            # 2) 命中已有映射 → 加载并刷新 last_login
            if device_fingerprint in user_mapping:
                _uid = user_mapping[device_fingerprint]
                _user = _load_user(_uid)
                if _user:
                    _user['last_login'] = _beijing_iso()
                    _save_user(_user, _uid)
                    return _ensure_default_tone_rules(_user, _uid)

            # 2.5) [IDENTITY v2] 未命中 v2 指纹 → 尝试认领该浏览器的历史(v1)账号映射。
            #      与 supabase 分支同理：改写映射键，user_id 与数据完全不变，天然恰好一次。
            if legacy_fingerprint and legacy_fingerprint != device_fingerprint:
                try:
                    from identity import is_trusted_legacy_fingerprint
                    _claimable = is_trusted_legacy_fingerprint(legacy_fingerprint)
                except Exception:
                    _claimable = False
                if _claimable and legacy_fingerprint in user_mapping:
                    _claim_uid = user_mapping[legacy_fingerprint]
                    _claimed_user = _load_user(_claim_uid)
                    # ⚠️ 必须先校验 user_id 真实匹配再改写映射：
                    # user_manager.load_user_data 对「不存在的用户」会返回默认模板（非空），
                    # 只看真值会把不存在的账号也"认领"掉、并污染映射文件。
                    if _claimed_user and str(_claimed_user.get('user_id') or '') == str(_claim_uid):
                        user_mapping.pop(legacy_fingerprint, None)
                        user_mapping[device_fingerprint] = _claim_uid
                        with open(mapping_file, 'w', encoding='utf-8') as f:
                            json.dump(user_mapping, f, ensure_ascii=False, indent=2)
                        _claimed_user['last_login'] = _beijing_iso()
                        _save_user(_claimed_user, _claim_uid)
                        logger.info(f"[IDENTITY] 已认领历史账号(本地映射) → user_id={_claim_uid}")
                        return _ensure_default_tone_rules(_claimed_user, _claim_uid)

            # 3) 未命中 → 创建新用户（[IDENTITY v2] 随机 user_id，不再由指纹派生）
            try:
                from identity import new_user_id as _new_user_id
                user_id = _new_user_id()
            except Exception:
                user_id = uuid.uuid4().hex[:12]

            new_user_data = {
                'user_id': user_id,
                'balance': 0.0,
                'paragraphs_remaining': _free_paras,
                'total_paragraphs_used': 0,
                'total_converted': 0,
                'is_active': True,
                'created_at': _beijing_iso(),
                'last_login': _beijing_iso(),
                'conversion_history': [],
                'style_mappings': {},
            }

            _register_user(user_id, new_user_data)

            # 4) 回写设备指纹映射
            user_mapping[device_fingerprint] = user_id
            with open(mapping_file, 'w', encoding='utf-8') as f:
                json.dump(user_mapping, f, ensure_ascii=False, indent=2)

            return _ensure_default_tone_rules(new_user_data, user_id)

        except Exception as e:
            raise Exception(f"Local模式创建设备指纹用户失败: {e}")
    else:
        raise ValueError(f"未知的数据源模式: {DATA_SOURCE}")

# ==================== 转换结果原子落账 ====================

def _append_conversion_record_supabase(user_id: str, record: Dict[str, Any]) -> None:
    """仅追加一条 conversion_history（不触碰任何计数字段）。"""
    try:
        db = SessionLocal()
        try:
            user = db.query(User).filter(User.id == user_id).first()
            if not user:
                return
            hist = user.conversion_history
            if not isinstance(hist, list):
                hist = []
            hist.append(record)
            user.conversion_history = hist
            user.updated_at = datetime.now()
            db.commit()
        except Exception as e:
            db.rollback()
            logger.warning(f"[FIX] 追加转换历史失败（不影响计费）: {e}")
        finally:
            db.close()
    except Exception as e:
        logger.warning(f"[FIX] 追加转换历史异常（不影响计费）: {e}")


def apply_conversion_result(user_id: str, paragraphs_charged: int = 0, success_count: int = 0,
                            record: Optional[Dict[str, Any]] = None) -> Optional[Dict[str, Any]]:
    """转换完成后，用**数据库侧原子写入**更新计费字段与转换历史。

    [FIX 计数非原子 / 丢失更新]
    原实现（views/conversion.py）的写法是：
        1) 在内存里改 user_data：paragraphs_remaining -= n、total_converted += k、total_paragraphs_used += n；
        2) add_conversion_record(...)  —— 一次读改写
        3) save_user_data(user_data, uid) —— 再次**整行覆盖**写回
    两次写、且都是"用调用方内存里的旧值整体覆盖"，因此同一账号在两个会话/两个标签页
    并发时会互相回滚（后写的把先写的计数抹掉）。这也是"界面显示 3、库里是 6"那类
    对不上账的成因之一。

    本函数把计数字段收敛为**一条 UPDATE 在数据库侧完成**（读取即最新值），
    conversion_history 用第二次、只动该列的小范围写入追加。

    Args:
        user_id: 用户 ID
        paragraphs_charged: 本次消耗段落数（会做下限保护，不足时归零而不是负数）
        success_count: 本次成功转换的文件数（累加进 total_converted）
        record: 可选的转换历史记录（追加到 conversion_history）

    Returns:
        刷新后的用户数据字典；失败返回 None（调用方保留原数据即可，不要吞掉额度）
    """
    if not user_id:
        return None
    paragraphs_charged = max(0, int(paragraphs_charged or 0))
    success_count = max(0, int(success_count or 0))

    # ---------- Supabase 直连 ----------
    if DATA_SOURCE == "supabase":
        try:
            from sqlalchemy import text
            sql = (
                "UPDATE users SET "
                "  paragraphs_remaining = CASE WHEN COALESCE(paragraphs_remaining, 0) >= :n "
                "      THEN COALESCE(paragraphs_remaining, 0) - :n ELSE 0 END, "
                "  total_paragraphs_used = COALESCE(total_paragraphs_used, 0) + :n, "
                "  total_converted = COALESCE(total_converted, 0) + :c, "
                "  updated_at = now() "
                "WHERE id = :uid"
            )
            db = SessionLocal()
            try:
                db.execute(text(sql), {"n": paragraphs_charged, "c": success_count, "uid": user_id})
                db.commit()
            except Exception as e:
                db.rollback()
                logger.error(f"[FIX] 原子更新计费字段失败: {e}")
                return None
            finally:
                db.close()

            if record:
                _append_conversion_record_supabase(user_id, record)
            return load_user_data(user_id)
        except Exception as e:
            logger.error(f"[FIX] apply_conversion_result(supabase) 异常: {e}")
            return None

    # ---------- 后端 API ----------
    if DATA_SOURCE == "api":
        try:
            result = _make_api_request(
                f"/users/{user_id}/apply-conversion",
                method="post",
                json={
                    "paragraphs": paragraphs_charged,
                    "converted": success_count,
                    "record": record,
                },
            )
            if not result or not result.get('success'):
                logger.error(f"[FIX] apply-conversion API 失败: {result}")
                return None
            return {
                'user_id': result.get('user_id', user_id),
                'balance': result.get('balance', 0.0),
                'paragraphs_remaining': result.get('paragraphs_remaining', 0),
                'total_paragraphs_used': result.get('total_paragraphs_used', 0),
                'total_converted': result.get('total_converted', 0),
                'conversion_history': result.get('conversion_history', []),
                'is_active': True,
                'created_at': result.get('created_at', ''),
                'last_login': result.get('last_login', ''),
            }
        except Exception as e:
            logger.error(f"[FIX] apply_conversion_result(api) 异常: {e}")
            return None

    # ---------- 本地 JSON（单机开发用，无并发压力）----------
    try:
        data = _load_user(user_id) or {}
        data['paragraphs_remaining'] = max(
            0, int(data.get('paragraphs_remaining', 0) or 0) - paragraphs_charged
        )
        data['total_paragraphs_used'] = int(data.get('total_paragraphs_used', 0) or 0) + paragraphs_charged
        data['total_converted'] = int(data.get('total_converted', 0) or 0) + success_count
        if record:
            hist = data.get('conversion_history')
            if not isinstance(hist, list):
                hist = []
            hist.append(record)
            data['conversion_history'] = hist
        _save_user(data, user_id)
        return data
    except Exception as e:
        logger.error(f"[FIX] apply_conversion_result(local) 异常: {e}")
        return None


# ==================== 设备指纹相关辅助函数 ====================

def generate_device_fingerprint(user_agent: str) -> str:
    """生成 v1 指纹：md5(User-Agent)[:32]。

    [DEPRECATED — 不再作为身份来源]
    该函数的输入只有 UA，而 UA 不含任何设备唯一信息，因此：
      · 同版本浏览器的不同用户会得到同一指纹（共用账号、互相看到数据）；
      · 同一用户浏览器升级后指纹改变（被当成新用户，额度"消失"）。
    新身份由 `identity.resolve_identity()` 提供（浏览器持久化 cookie 派生）。
    本函数保留仅为兼容历史数据与"历史账号认领"逻辑的对比校验，请勿在新代码中调用。
    """
    return hashlib.md5(user_agent.encode('utf-8')).hexdigest()[:32]


# ==================== 文件管理 API ====================

def get_file_list(page: int = 1, page_size: int = 50) -> Dict:
    """
    获取文件列表（支持分页）
    
    Args:
        page: 页码（从1开始）
        page_size: 每页数量
    
    Returns:
        包含文件列表和分页信息的字典
    """
    if DATA_SOURCE == "api":
        try:
            api_url = f"{BACKEND_URL.rstrip('/')}/api/admin/files?page={page}&page_size={page_size}"
            response = requests.get(api_url, timeout=10)
            response.raise_for_status()
            return response.json()
        except Exception as e:
            logger.error(f"[ERROR] API获取文件列表失败: {e}")
            return {'files': [], 'pagination': {'total_count': 0}}
    elif DATA_SOURCE in ("local", "supabase"):
        # [FIX 2026-09-15] local 与 supabase 的文件都存在本进程本地磁盘：
        # 两者只区别用户/任务数据的来源（SQLite+JSON 还是 PostgreSQL），与文件存储无关，
        # 且工程内无可用的 Supabase Storage 文件实现，故共用 file_manager。
        from file_manager import get_file_manager
        fm = get_file_manager()
        return fm.get_file_list(page=page, page_size=page_size)
    else:
        raise ValueError(f"未知的数据源模式: {DATA_SOURCE}")


def delete_files(file_ids: List[str]) -> Dict[str, int]:
    """
    删除指定的文件
    
    Args:
        file_ids: 文件ID列表
    
    Returns:
        删除统计信息
    """
    if DATA_SOURCE == "api":
        try:
            api_url = f"{BACKEND_URL.rstrip('/')}/api/admin/files/delete"
            response = requests.post(api_url, json={'file_ids': file_ids}, timeout=10)
            response.raise_for_status()
            return response.json()
        except Exception as e:
            logger.error(f"[ERROR] API删除文件失败: {e}")
            return {'success': 0, 'failed': len(file_ids), 'errors': [str(e)]}
    elif DATA_SOURCE in ("local", "supabase"):
        # [FIX 2026-09-15] local 与 supabase 的文件都存在本进程本地磁盘：
        # 两者只区别用户/任务数据的来源（SQLite+JSON 还是 PostgreSQL），与文件存储无关，
        # 且工程内无可用的 Supabase Storage 文件实现，故共用 file_manager。
        from file_manager import get_file_manager
        fm = get_file_manager()
        return fm.delete_files(file_ids)
    else:
        raise ValueError(f"未知的数据源模式: {DATA_SOURCE}")


def get_storage_stats() -> Dict:
    """
    获取存储空间统计信息
    
    Returns:
        存储统计信息
    """
    if DATA_SOURCE == "api":
        try:
            api_url = f"{BACKEND_URL.rstrip('/')}/api/admin/files/stats"
            response = requests.get(api_url, timeout=10)
            response.raise_for_status()
            return response.json()
        except Exception as e:
            logger.error(f"[ERROR] API获取存储统计失败: {e}")
            return {}
    elif DATA_SOURCE in ("local", "supabase"):
        # [FIX 2026-09-15] local 与 supabase 的文件都存在本进程本地磁盘：
        # 两者只区别用户/任务数据的来源（SQLite+JSON 还是 PostgreSQL），与文件存储无关，
        # 且工程内无可用的 Supabase Storage 文件实现，故共用 file_manager。
        from file_manager import get_file_manager
        fm = get_file_manager()
        return fm.get_storage_stats()
    else:
        raise ValueError(f"未知的数据源模式: {DATA_SOURCE}")

# ==================== 系统配置管理 API ====================

# ==================== Supabase 连接池单例 ====================
_supabase_engine = None


def _install_read_write_guard(engine):
    """给 SQLAlchemy 引擎挂「只读自愈」钩子（Supavisor 事务池 6543 专用）。

    背景（2026-11-06 事故）：Supabase 的 6543 事务池会把**会话级设置**粘在物理
    backend 上 —— 任一客户端执行过 `SET default_transaction_read_only = on`，
    这条 backend 归还池后，下一个借到它的客户端就继承只读状态，报
    `psycopg2.errors.ReadOnlySqlTransaction: cannot execute UPDATE in a read-only
    transaction`。官方说明见 troubleshooting `.../ef582c`（"connection contamination"）。

    应用侧的表现正是最迷惑人的那种：**能读不能写** ——
    登录/查询都正常，一到 UPDATE users.last_login 就炸，
    app.py 的用户初始化异常分支接管，侧边栏显示「获取用户ID失败」、额度 0。

    为什么放在 connect 事件：它只在建立新物理连接时触发一次，开销可忽略；
    而脏 backend 只需要被纠正一次就永久恢复。真发生时日志会留下
    `[DB] 检测到只读的池连接` 一行，方便判断是不是又被污染了。
    """
    from sqlalchemy import event

    @event.listens_for(engine, "connect")
    def _force_read_write(dbapi_connection, connection_record):  # noqa: ARG001
        try:
            cur = dbapi_connection.cursor()
            cur.execute("SHOW transaction_read_only")
            row = cur.fetchone()
            if row and str(row[0]).lower() == "on":
                cur.execute("SET default_transaction_read_only = off")
                # 必须提交：psycopg2 默认非 autocommit，不提交的话 SET 会随事务回滚，
                # 钩子看着成功、实际完全没生效（第一版踩过）。
                dbapi_connection.commit()
                logger.warning(
                    "[DB] 检测到只读的池连接，已强制改回 read-write"
                    "（Supavisor 状态粘连，见 Supabase troubleshooting ef582c）")
            cur.close()
        except Exception as e:  # 自愈失败绝不能挡住正常连接
            try:
                dbapi_connection.rollback()
            except Exception:
                pass
            logger.debug("[DB] 只读状态自检跳过: %s", e)


def _get_supabase_engine():
    """
    获取 Supabase SQLAlchemy 引擎（进程级单例）

    [PERF] 修复：旧代码每次调用都 create_engine() 新建连接池 + TCP/TLS 握手，
    Streamlit 高频 rerun 下会触发连接耗尽（Supabase 免费额度约 10 连接）。
    改为进程级单例 + pool_pre_ping（连接被空闲回收时自动重连）。

    Returns:
        SQLAlchemy Engine 实例
    """
    global _supabase_engine
    if _supabase_engine is None:
        from sqlalchemy import create_engine

        # 保留 Supabase pooler 连接串（6543）；不要把 pooler 主机改成直连主机。
        # [PERF] connect_timeout 快速失败 + pool_recycle 对齐 pgbouncer 空闲回收，
        # 避免 Supabase 不可达/僵尸连接导致首页无限期挂起。
        # [FIX 2026-10-06] Supabase 要求 SSL；DATABASE_URL 未写 sslmode 时自动补全，
        # 否则连接会被拒绝/握手失败，data_manager 初始化时回退到 local。
        url = DATABASE_URL
        # [FIX 2026-10-06] SQLAlchemy 2.x 对 postgresql:// 默认走 psycopg3，
        # 环境里只装 psycopg2-binary 时会 ModuleNotFoundError: No module named 'psycopg'
        # → 固定驱动为 psycopg2（与 backend/app/core/database.py 同一修法）。
        if url and url.startswith("postgresql://"):
            url = "postgresql+psycopg2://" + url[len("postgresql://"):]
        if url and url.startswith("postgresql") \
                and ("supabase" in url.lower() or "pooler.supabase" in url.lower()) \
                and "sslmode=" not in url.lower():
            sep = "&" if "?" in url else "?"
            url = f"{url}{sep}sslmode=require"
        _supabase_engine = create_engine(
            url,
            connect_args={"connect_timeout": 10},
            pool_pre_ping=True,
            pool_recycle=300,
        )
        # [FIX 2026-11-06] 事务池(6543)会把会话级 read-only 设置粘在 backend 上，
        # 导致「能读不能写 → 用户初始化失败 → 侧边栏获取用户ID失败」。
        # 每条新连接先自检一次，发现脏状态立即改回 read-write。
        # 只挂 6543：session 模式(5432)连接归还即断，不存在跨客户端状态粘连；
        # 那边若读出只读，属于 Supabase 的配额保护，不该被静默绕过。
        if ":6543" in url:
            _install_read_write_guard(_supabase_engine)
    return _supabase_engine


# ==================== 系统配置缓存（30s TTL，避免每次 rerun 请求后端） ====================
_config_cache: Dict[str, tuple] = {}  # {key: (value, expire_at)}
CONFIG_CACHE_TTL_SECONDS = 30  # 配置缓存有效期（秒），维护模式/免费额度延迟30秒生效完全可接受

def _invalidate_config_cache(key: str = None):
    """清除配置缓存（配置更新后调用，保证新配置尽快生效）"""
    global _config_cache
    if key is None:
        _config_cache.clear()
    else:
        _config_cache.pop(key, None)

def get_all_configs() -> Dict:
    """
    获取所有系统配置
    
    Returns:
        配置列表
    """
    if DATA_SOURCE == "api":
        try:
            api_url = f"{BACKEND_URL.rstrip('/')}/api/admin/configs"
            response = requests.get(api_url, timeout=10)
            response.raise_for_status()
            return response.json()
        except Exception as e:
            logger.error(f"API获取配置列表失败: {e}")
            import traceback
            logger.error(traceback.format_exc())
            return {"success": False, "data": []}
    elif DATA_SOURCE == "supabase":
        # Supabase模式直接使用SQLAlchemy连接PostgreSQL（引擎为进程级单例）
        try:
            from sqlalchemy import text

            engine = _get_supabase_engine()
            with engine.connect() as conn:
                result = conn.execute(text("SELECT config_key, config_value, description, updated_at FROM system_config ORDER BY config_key"))
                rows = result.fetchall()
            
            configs = [
                {
                    "config_key": row[0],
                    "config_value": row[1],
                    "description": row[2],
                    "updated_at": row[3].isoformat() if row[3] else None
                }
                for row in rows
            ]
            
            return {"success": True, "data": configs}
        except Exception as e:
            logger.error(f"[ERROR] Supabase获取配置列表失败: {e}")
            return {"success": False, "data": []}
    else:
        # Local模式使用SQLite
        try:
            import sqlite3
            from pathlib import Path
            db_file = Path(__file__).parent / "conversion_tasks.db"
            
            if not db_file.exists():
                return {"success": False, "data": [], "message": "数据库文件不存在"}
            
            conn = sqlite3.connect(db_file)
            cursor = conn.cursor()
            
            # 检查表是否存在
            cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='system_config'")
            if not cursor.fetchone():
                conn.close()
                return {"success": False, "data": [], "message": "system_config表不存在"}
            
            cursor.execute("SELECT config_key, config_value, description, updated_at FROM system_config ORDER BY config_key")
            rows = cursor.fetchall()
            conn.close()
            
            configs = [
                {
                    "config_key": row[0],
                    "config_value": row[1],
                    "description": row[2],
                    "updated_at": row[3]
                }
                for row in rows
            ]
            
            return {"success": True, "data": configs}
        except Exception as e:
            logger.error(f"[ERROR] SQLite获取配置列表失败: {e}")
            return {"success": False, "data": []}

def _get_config_impl(key: str) -> Optional[str]:
    """
    获取单个配置项的值（不缓存，直接查询数据源）
    
    Args:
        key: 配置键
        
    Returns:
        配置值，不存在则返回None
    """
    if DATA_SOURCE == "api":
        try:
            api_url = f"{BACKEND_URL.rstrip('/')}/api/admin/config/{key}"
            response = requests.get(api_url, timeout=10)
            if response.status_code == 404:
                return None
            response.raise_for_status()
            data = response.json()
            return data.get('data', {}).get('config_value')
        except Exception as e:
            logger.error(f"[ERROR] API获取配置失败: {e}")
            return None
    elif DATA_SOURCE == "supabase":
        try:
            from sqlalchemy import text

            engine = _get_supabase_engine()
            with engine.connect() as conn:
                result = conn.execute(
                    text("SELECT config_value FROM system_config WHERE config_key = :key"),
                    {"key": key}
                )
                row = result.fetchone()
            
            if row:
                return row[0]
            return None
        except Exception as e:
            logger.error(f"[ERROR] Supabase获取配置失败: {e}")
            return None
    else:
        # Local模式使用SQLite
        try:
            import sqlite3
            from pathlib import Path
            db_file = Path(__file__).parent / "conversion_tasks.db"
            
            if not db_file.exists():
                return None
            
            conn = sqlite3.connect(db_file)
            cursor = conn.cursor()
            
            cursor.execute("SELECT config_value FROM system_config WHERE config_key = ?", (key,))
            row = cursor.fetchone()
            conn.close()
            
            if row:
                return row[0]
            return None
        except Exception as e:
            logger.error(f"[ERROR] SQLite获取配置失败: {e}")
            return None

def get_config(key: str) -> Optional[str]:
    """
    获取单个配置项的值（带 30 秒 TTL 缓存）
    
    [PERF] 修复：旧代码无缓存，Streamlit 每次 rerun 都发 HTTP/数据库请求。
    维护模式/免费额度等配置延迟 30 秒生效完全可接受。
    配置更新（update_config/batch_update_configs/init_default_configs）后会主动清除缓存。
    
    Args:
        key: 配置键
        
    Returns:
        配置值，不存在则返回None
    """
    import time as _time
    _now = _time.time()
    _cached = _config_cache.get(key)
    if _cached and _cached[1] > _now:
        return _cached[0]
    _value = _get_config_impl(key)
    _config_cache[key] = (_value, _now + CONFIG_CACHE_TTL_SECONDS)
    return _value

def get_tone_rules(user_id: str) -> Dict:
    """读取用户语气规则（无配置时返回默认规则集）。

    语气规则存储在 User.style_mappings._tone_rules（JSONB 嵌套子节点）。
    三个数据源模式（local/supabase/api）均通过 load_user_data 统一返回 style_mappings，
    因此无需数据库迁移。
    """
    from tone_rules_manager import ToneRulesManager
    return ToneRulesManager.load(user_id)


def save_tone_rules(user_id: str, rules: Dict) -> bool:
    """保存用户语气规则到 style_mappings._tone_rules。

    Returns:
        bool: 保存是否成功。
    """
    from tone_rules_manager import ToneRulesManager
    ok, _msg = ToneRulesManager.save(user_id, rules)
    return ok


def update_config(key: str, value: str, description: str = None) -> Dict:
    """
    更新配置项
    
    Args:
        key: 配置键
        value: 配置值
        description: 配置描述（可选）
        
    Returns:
        更新结果
    """
    if DATA_SOURCE == "api":
        try:
            api_url = f"{BACKEND_URL.rstrip('/')}/api/admin/config/{key}"
            payload = {
                "config_value": value,
                "description": description
            }
            response = requests.put(api_url, json=payload, timeout=10)
            response.raise_for_status()
            # [PERF] 更新成功后清除配置缓存，让新配置尽快生效
            _invalidate_config_cache(key)
            return response.json()
        except Exception as e:
            logger.error(f"[ERROR] API更新配置失败: {e}")
            return {"success": False, "message": str(e)}
    elif DATA_SOURCE == "supabase":
        # Supabase模式直接使用SQLAlchemy连接PostgreSQL（引擎为进程级单例）
        try:
            from sqlalchemy import text

            engine = _get_supabase_engine()
            with engine.connect() as conn:
                # 检查是否存在
                result = conn.execute(text("SELECT id FROM system_config WHERE config_key = :key"), {"key": key})
                existing = result.fetchone()
                
                if existing:
                    # 更新现有记录
                    if description:
                        conn.execute(
                            text("UPDATE system_config SET config_value = :value, description = :desc, updated_at = CURRENT_TIMESTAMP WHERE config_key = :key"),
                            {"value": value, "desc": description, "key": key}
                        )
                    else:
                        conn.execute(
                            text("UPDATE system_config SET config_value = :value, updated_at = CURRENT_TIMESTAMP WHERE config_key = :key"),
                            {"value": value, "key": key}
                        )
                else:
                    # 插入新记录
                    desc = description or ""
                    conn.execute(
                        text("INSERT INTO system_config (config_key, config_value, description) VALUES (:key, :value, :desc)"),
                        {"key": key, "value": value, "desc": desc}
                    )
                
                conn.commit()
            
            # [PERF] 更新成功后清除配置缓存，让新配置尽快生效
            _invalidate_config_cache(key)
            return {"success": True, "message": f"配置 '{key}' 更新成功"}
        except Exception as e:
            logger.error(f"[ERROR] Supabase更新配置失败: {e}")
            return {"success": False, "message": str(e)}
    else:
        # Local模式使用SQLite
        try:
            import sqlite3
            from pathlib import Path
            db_file = Path(__file__).parent / "conversion_tasks.db"
            
            if not db_file.exists():
                return {"success": False, "message": "数据库文件不存在"}
            
            conn = sqlite3.connect(db_file)
            cursor = conn.cursor()
            
            # 检查记录是否存在
            cursor.execute("SELECT id FROM system_config WHERE config_key = ?", (key,))
            existing = cursor.fetchone()
            
            if existing:
                # 更新现有记录
                if description:
                    # [2026-11-26] SQLite 的 CURRENT_TIMESTAMP 是 UTC，本地模式（含云端
                    # 初始化失败回退到本地模式）会早 8 小时 → 显式写北京时间裸串。
                    cursor.execute(
                        "UPDATE system_config SET config_value = ?, description = ?, updated_at = ? WHERE config_key = ?",
                        (value, description, _beijing_now().strftime('%Y-%m-%d %H:%M:%S'), key)
                    )
                else:
                    cursor.execute(
                        "UPDATE system_config SET config_value = ?, updated_at = ? WHERE config_key = ?",
                        (value, _beijing_now().strftime('%Y-%m-%d %H:%M:%S'), key)
                    )
            else:
                # 插入新记录
                desc = description or ""
                cursor.execute(
                    "INSERT INTO system_config (config_key, config_value, description) VALUES (?, ?, ?)",
                    (key, value, desc)
                )
            
            conn.commit()
            conn.close()
            
            # [PERF] 更新成功后清除配置缓存，让新配置尽快生效
            _invalidate_config_cache(key)
            return {"success": True, "message": "配置已更新"}
        except Exception as e:
            logger.error(f"[ERROR] SQLite更新配置失败: {e}")
            return {"success": False, "message": str(e)}

def batch_update_configs(configs: dict) -> Dict:
    """
    批量更新配置
    
    Args:
        configs: 配置字典 {key: value}
        
    Returns:
        更新结果
    """
    if DATA_SOURCE == "api":
        try:
            api_url = f"{BACKEND_URL.rstrip('/')}/api/admin/configs/batch"
            payload = {"configs": configs}
            response = requests.post(api_url, json=payload, timeout=10)
            response.raise_for_status()
            # [PERF] 批量更新成功后清除全部配置缓存
            _invalidate_config_cache()
            return response.json()
        except Exception as e:
            logger.error(f"[ERROR] API批量更新配置失败: {e}")
            return {"success": False, "message": str(e)}
    elif DATA_SOURCE == "supabase":
        # 逐个更新
        results = []
        for key, value in configs.items():
            result = update_config(key, str(value))
            results.append({"key": key, "success": result.get("success", False)})
        
        success_count = sum(1 for r in results if r["success"])
        return {
            "success": True,
            "message": f"成功更新 {success_count} 个配置",
            "updated_count": success_count,
            "results": results
        }
    else:
        return {"success": False, "message": "Local模式不支持配置管理"}

def init_default_configs() -> Dict:
    """
    初始化默认配置
    
    Returns:
        初始化结果
    """
    if DATA_SOURCE == "api":
        try:
            api_url = f"{BACKEND_URL.rstrip('/')}/api/admin/config/init-defaults"
            response = requests.post(api_url, timeout=10)
            response.raise_for_status()
            return response.json()
        except Exception as e:
            logger.error(f"[ERROR] API初始化默认配置失败: {e}")
            return {"success": False, "message": str(e)}
    elif DATA_SOURCE == "supabase":
        try:
            from sqlalchemy import text

            engine = _get_supabase_engine()
            
            default_configs = [
                {"config_key": "paragraph_price", "config_value": "0.001", "description": "每个段落的价格（元）"},
                {"config_key": "min_recharge", "config_value": "1.0", "description": "最低充值金额（元）"},
                {"config_key": "free_paragraphs_daily", "config_value": "10000", "description": "每日免费段落数"},
                {"config_key": "admin_contact", "config_value": "微信号：your_wechat_id", "description": "管理员联系方式"},
                {"config_key": "max_file_size_mb", "config_value": "50", "description": "最大文件大小（MB）"},
                {"config_key": "task_expiry_days", "config_value": "7", "description": "转换任务保留天数"},
            ]
            
            created_count = 0
            with engine.connect() as conn:
                for config_data in default_configs:
                    result = conn.execute(
                        text("SELECT id FROM system_config WHERE config_key = :key"),
                        {"key": config_data['config_key']}
                    )
                    existing = result.fetchone()
                    
                    if not existing:
                        conn.execute(
                            text("INSERT INTO system_config (config_key, config_value, description) VALUES (:key, :value, :desc)"),
                            {
                                "key": config_data['config_key'],
                                "value": config_data['config_value'],
                                "desc": config_data['description']
                            }
                        )
                        created_count += 1
                
                conn.commit()
            
            # [PERF] 初始化后清除全部配置缓存
            _invalidate_config_cache()
            return {
                "success": True,
                "message": f"成功初始化 {created_count} 个默认配置",
                "created_count": created_count
            }
        except Exception as e:
            logger.error(f"[ERROR] Supabase初始化默认配置失败: {e}")
            return {"success": False, "message": str(e)}
    else:
        return {"success": False, "message": "Local模式不支持配置管理"}
