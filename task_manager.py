# -*- coding: utf-8 -*-
"""
后台任务管理器
负责管理转换任务的队列、状态和文件清理
"""
import sqlite3
import os
import uuid
import threading
from datetime import datetime, timedelta
from pathlib import Path

# 数据库文件路径
DB_PATH = "conversion_tasks.db"
# [FIX 2026-09-15] 结果目录改为引用 config.RESULTS_DIR（= temp/conversion_results），
# 不再用相对 cwd 的 "conversion_results"，避免与 FileManager / views/conversion.py 口径不一致。
try:
    from config import RESULTS_DIR
except Exception:  # pragma: no cover - 兜底，保证脱离工程上下文时仍可用
    RESULTS_DIR = Path(__file__).parent / "temp" / "conversion_results"


def _bj_stamp() -> str:
    """北京时间的当前时刻（'YYYY-MM-DD HH:MM:SS' 裸串），给任务表的时间列用。

    [2026-11-26] 全系统时间统一北京时间。SQLite 的 CURRENT_TIMESTAMP 是 **UTC**：
    服务器在 UTC 时（云端初始化失败会回退到本地模式）写入会比国内用户早 8 小时，
    再被管理后台按裸串原样显示。写入与 user_manager / views/conversion.py 的
    conversion_history.time 同口径（北京时间裸串）。
    ⚠️ expires_at 是内部过期计时器（与 datetime('now') 比较），不在此列、不要改。
    """
    try:
        from user_tz import now_local
        return now_local().strftime('%Y-%m-%d %H:%M:%S')
    except Exception:  # 精简沙箱缺 user_tz 时同样不许退回服务器本地时间
        from datetime import timezone as _tz
        return datetime.now(_tz(timedelta(hours=8))).strftime('%Y-%m-%d %H:%M:%S')

def init_database():
    """初始化数据库"""
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    
    # 创建任务表
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS conversion_tasks (
            task_id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL,
            filename TEXT NOT NULL,
            file_count INTEGER DEFAULT 1,
            paragraphs INTEGER,
            cost REAL,
            status TEXT DEFAULT 'PENDING',
            progress INTEGER DEFAULT 0,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            started_at TIMESTAMP,
            completed_at TIMESTAMP,
            output_files TEXT,
            error_message TEXT,
            expires_at TIMESTAMP
        )
    """)
    
    # 创建索引
    cursor.execute("""
        CREATE INDEX IF NOT EXISTS idx_user_status 
        ON conversion_tasks(user_id, status)
    """)
    
    cursor.execute("""
        CREATE INDEX IF NOT EXISTS idx_expires 
        ON conversion_tasks(expires_at)
    """)
    
    conn.commit()
    conn.close()
    
    # 创建结果目录
    os.makedirs(RESULTS_DIR, exist_ok=True)

def create_task(user_id, filename, file_count, paragraphs, cost):
    """创建新的转换任务"""
    task_id = str(uuid.uuid4())
    expires_at = datetime.now() + timedelta(days=7)
    
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    
    cursor.execute("""
        INSERT INTO conversion_tasks 
        (task_id, user_id, filename, file_count, paragraphs, cost, created_at, expires_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
    """, (task_id, user_id, filename, file_count, paragraphs, cost, _bj_stamp(), expires_at))
    
    conn.commit()
    conn.close()
    
    return task_id

def update_task_status(task_id, status, progress=None, error_message=None):
    """更新任务状态"""
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    
    if status == 'PROCESSING' and progress is None:
        progress = 0
        cursor.execute("""
            UPDATE conversion_tasks 
            SET status = ?, started_at = ?, progress = ?
            WHERE task_id = ?
        """, (status, _bj_stamp(), progress, task_id))
    elif progress is not None:
        cursor.execute("""
            UPDATE conversion_tasks 
            SET status = ?, progress = ?
            WHERE task_id = ?
        """, (status, progress, task_id))
    else:
        cursor.execute("""
            UPDATE conversion_tasks 
            SET status = ?
            WHERE task_id = ?
        """, (status, task_id))
    
    if error_message:
        cursor.execute("""
            UPDATE conversion_tasks 
            SET error_message = ?
            WHERE task_id = ?
        """, (error_message, task_id))
    
    conn.commit()
    conn.close()

def complete_task(task_id, output_files):
    """完成任务"""
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    
    # output_files 是列表，转换为JSON字符串存储
    import json
    output_files_json = json.dumps(output_files)
    
    cursor.execute("""
        UPDATE conversion_tasks 
        SET status = 'COMPLETED', 
            completed_at = ?,
            output_files = ?
        WHERE task_id = ?
    """, (_bj_stamp(), output_files_json, task_id))
    
    conn.commit()
    conn.close()

def fail_task(task_id, error_message):
    """标记任务失败"""
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    
    cursor.execute("""
        UPDATE conversion_tasks 
        SET status = 'FAILED', 
            completed_at = ?,
            error_message = ?
        WHERE task_id = ?
    """, (_bj_stamp(), error_message, task_id))
    
    conn.commit()
    conn.close()

def get_user_active_task(user_id):
    """获取用户当前进行中的任务（PENDING或PROCESSING）"""
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    
    cursor.execute("""
        SELECT task_id, status, progress, filename, created_at
        FROM conversion_tasks
        WHERE user_id = ? AND status IN ('PENDING', 'PROCESSING')
        ORDER BY created_at DESC
        LIMIT 1
    """, (user_id,))
    
    result = cursor.fetchone()
    conn.close()
    
    if result:
        return {
            'task_id': result[0],
            'status': result[1],
            'progress': result[2],
            'filename': result[3],
            'created_at': result[4]
        }
    return None

def get_user_completed_tasks(user_id, limit=20):
    """获取用户已完成的任务历史"""
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    
    cursor.execute("""
        SELECT task_id, filename, file_count, paragraphs, cost, 
               status, progress, created_at, completed_at, output_files, error_message
        FROM conversion_tasks
        WHERE user_id = ? AND status IN ('COMPLETED', 'FAILED')
        ORDER BY created_at DESC
        LIMIT ?
    """, (user_id, limit))
    
    results = cursor.fetchall()
    conn.close()
    
    tasks = []
    for row in results:
        import json
        output_files = json.loads(row[9]) if row[9] else []
        
        tasks.append({
            'task_id': row[0],
            'filename': row[1],
            'file_count': row[2],
            'paragraphs': row[3],
            'cost': row[4],
            'status': row[5],
            'progress': row[6],
            'created_at': row[7],
            'completed_at': row[8],
            'output_files': output_files,
            'error_message': row[10]
        })
    
    return tasks

def get_task_by_id(task_id):
    """根据ID获取任务详情"""
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    
    cursor.execute("""
        SELECT * FROM conversion_tasks WHERE task_id = ?
    """, (task_id,))
    
    row = cursor.fetchone()
    conn.close()
    
    if row:
        import json
        return {
            'task_id': row[0],
            'user_id': row[1],
            'filename': row[2],
            'file_count': row[3],
            'paragraphs': row[4],
            'cost': row[5],
            'status': row[6],
            'progress': row[7],
            'created_at': row[8],
            'started_at': row[9],
            'completed_at': row[10],
            'output_files': json.loads(row[11]) if row[11] else [],
            'error_message': row[12],
            'expires_at': row[13]
        }
    return None

def cleanup_expired_tasks():
    """清理过期任务和文件（7天前）"""
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    
    # 查询过期的任务
    cursor.execute("""
        SELECT task_id, output_files FROM conversion_tasks 
        WHERE expires_at < datetime('now')
    """)
    
    expired_tasks = cursor.fetchall()
    
    for task_id, output_files_json in expired_tasks:
        # 删除文件
        if output_files_json:
            import json
            output_files = json.loads(output_files_json)
            for filepath in output_files:
                try:
                    if os.path.exists(filepath):
                        os.remove(filepath)
                except Exception as e:
                    print(f"删除文件失败 {filepath}: {e}")
        
        # 删除记录
        cursor.execute("DELETE FROM conversion_tasks WHERE task_id = ?", (task_id,))
    
    conn.commit()
    conn.close()
    
    return len(expired_tasks)

def has_active_task(user_id):
    """检查用户是否有进行中的任务"""
    return get_user_active_task(user_id) is not None


def register_or_login_user(user_id, user_data):
    """
    用户首次访问时注册或更新登录时间
    :param user_id: 用户ID
    :param user_data: 用户数据字典（从JSON读取）
    """
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    
    try:
        # 检查用户是否存在
        cursor.execute("SELECT user_id FROM users WHERE user_id = ?", (user_id,))
        exists = cursor.fetchone()
        
        if exists:
            # 更新最后登录时间和用户信息
            cursor.execute("""
                UPDATE users 
                SET balance = ?,
                    paragraphs_remaining = ?,
                    total_converted = ?,
                    total_paragraphs_used = ?,
                    last_login = ?
                WHERE user_id = ?
            """, (
                user_data.get('balance', 0.0),
                user_data.get('paragraphs_remaining', 0),
                user_data.get('total_converted', 0),
                # [FIX 2026-09-15] 原误读 paragraphs_used（该键不存在）会把累计已用段落数写成 0；
                # 统一为标准键名 total_paragraphs_used，并保留旧键兜底
                user_data.get('total_paragraphs_used', user_data.get('paragraphs_used', 0)),
                _bj_stamp(),
                user_id
            ))
        else:
            # 创建新用户
            cursor.execute("""
                INSERT INTO users (
                    user_id, balance, paragraphs_remaining,
                    total_converted, total_paragraphs_used,
                    created_at, last_login
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                user_id,
                user_data.get('balance', 0.0),
                user_data.get('paragraphs_remaining', 0),
                user_data.get('total_converted', 0),
                # [FIX 2026-09-15] 同 UPDATE 分支：统一为标准键名，避免累计已用段落数被写成 0
                user_data.get('total_paragraphs_used', user_data.get('paragraphs_used', 0)),
                _bj_stamp(),
                _bj_stamp()
            ))
        
        conn.commit()
    except Exception as e:
        conn.rollback()
        print(f"[WARN] 注册用户失败: {e}")
    finally:
        conn.close()


def get_all_tasks(status_filter=None, limit=100, offset=0):
    """
    获取所有任务（管理后台使用）
    :param status_filter: 状态过滤 ('ALL', 'PENDING', 'PROCESSING', 'COMPLETED', 'FAILED')
    :param limit: 返回数量限制
    :param offset: 偏移量
    :return: 任务列表
    """
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    
    # 构建查询
    if status_filter and status_filter != 'ALL':
        cursor.execute("""
            SELECT task_id, user_id, filename, file_count, paragraphs, cost, 
                   status, progress, created_at, completed_at, error_message
            FROM conversion_tasks
            WHERE status = ?
            ORDER BY created_at DESC
            LIMIT ? OFFSET ?
        """, (status_filter, limit, offset))
    else:
        cursor.execute("""
            SELECT task_id, user_id, filename, file_count, paragraphs, cost, 
                   status, progress, created_at, completed_at, error_message
            FROM conversion_tasks
            ORDER BY created_at DESC
            LIMIT ? OFFSET ?
        """, (limit, offset))
    
    rows = cursor.fetchall()
    conn.close()
    
    tasks = []
    for row in rows:
        tasks.append({
            'task_id': row[0],
            'user_id': row[1],
            'filename': row[2],
            'file_count': row[3],
            'paragraphs': row[4],
            'cost': row[5],
            'status': row[6],
            'progress': row[7],
            'created_at': row[8],
            'completed_at': row[9],
            'error_message': row[10],
        })
    
    return tasks


def get_task_stats():
    """
    获取任务统计信息（管理后台使用）
    :return: 统计字典
    """
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    
    # 总任务数
    cursor.execute("SELECT COUNT(*) FROM conversion_tasks")
    total = cursor.fetchone()[0]
    
    # 各状态任务数
    cursor.execute("SELECT COUNT(*) FROM conversion_tasks WHERE status = 'COMPLETED'")
    completed = cursor.fetchone()[0]
    
    cursor.execute("SELECT COUNT(*) FROM conversion_tasks WHERE status = 'PROCESSING'")
    processing = cursor.fetchone()[0]
    
    cursor.execute("SELECT COUNT(*) FROM conversion_tasks WHERE status = 'PENDING'")
    pending = cursor.fetchone()[0]
    
    cursor.execute("SELECT COUNT(*) FROM conversion_tasks WHERE status = 'FAILED'")
    failed = cursor.fetchone()[0]
    
    conn.close()
    
    return {
        'total_tasks': total,
        'completed_tasks': completed,
        'processing_tasks': processing,
        'pending_tasks': pending,
        'failed_tasks': failed,
    }


# 初始化数据库
init_database()
