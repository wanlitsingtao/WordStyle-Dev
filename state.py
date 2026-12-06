# -*- coding: utf-8 -*-
"""
统一状态管理器
封装所有 st.session_state 操作，提供类型安全的访问接口

优化点：
1. 集中管理所有 session_state 键（当前 33 个）
2. 提供类型安全的 getter/setter
3. 避免魔法字符串分散在代码中
4. 便于后续添加默认值和验证逻辑
"""
import streamlit as st
from typing import Optional, List, Dict, Any


class AppState:
    """应用状态管理器 - 统一管理所有 session_state"""
    
    # ==================== 用户相关 ====================
    
    @staticmethod
    def get_user_id() -> str:
        """获取当前用户ID"""
        return st.session_state.get('user_id', '')
    
    @staticmethod
    def set_user_id(user_id: str):
        """设置当前用户ID"""
        st.session_state.user_id = user_id
    
    @staticmethod
    def get_device_fingerprint() -> Optional[str]:
        """获取设备指纹"""
        return st.session_state.get('device_fingerprint')
    
    @staticmethod
    def set_device_fingerprint(fingerprint: str):
        """设置设备指纹"""
        st.session_state.device_fingerprint = fingerprint
    
    @staticmethod
    def is_user_init_failed() -> bool:
        """检查用户初始化是否失败"""
        return st.session_state.get('user_init_failed', False)
    
    @staticmethod
    def set_user_init_failed(failed: bool):
        """设置用户初始化失败标志"""
        st.session_state.user_init_failed = failed
    
    # ==================== 文件上传相关 ====================
    
    @staticmethod
    def get_source_files_uploaded() -> bool:
        """检查源文件是否已上传"""
        return st.session_state.get('source_files_uploaded', False)
    
    @staticmethod
    def set_source_files_uploaded(uploaded: bool):
        """设置源文件上传状态"""
        st.session_state.source_files_uploaded = uploaded
    
    @staticmethod
    def get_template_file_uploaded() -> bool:
        """检查模板文件是否已上传"""
        return st.session_state.get('template_file_uploaded', False)
    
    @staticmethod
    def set_template_file_uploaded(uploaded: bool):
        """设置模板文件上传状态"""
        st.session_state.template_file_uploaded = uploaded
    
    @staticmethod
    def get_current_source_files() -> List[Any]:
        """获取当前源文件列表"""
        return st.session_state.get('current_source_files', [])
    
    @staticmethod
    def set_current_source_files(files: List[Any]):
        """设置当前源文件列表"""
        st.session_state.current_source_files = files
    
    @staticmethod
    def get_current_temp_template() -> Optional[str]:
        """获取当前临时模板路径"""
        return st.session_state.get('current_temp_template')
    
    @staticmethod
    def set_current_temp_template(path: str):
        """设置当前临时模板路径"""
        st.session_state.current_temp_template = path
    
    @staticmethod
    def get_last_template_name() -> Optional[str]:
        """获取上次使用的模板名称"""
        return st.session_state.get('last_template_name')
    
    @staticmethod
    def set_last_template_name(name: str):
        """设置上次使用的模板名称"""
        st.session_state.last_template_name = name
    
    # ==================== 样式分析相关 ====================
    
    @staticmethod
    def get_source_styles() -> Optional[Dict]:
        """获取源文档样式映射"""
        return st.session_state.get('source_styles')
    
    @staticmethod
    def set_source_styles(styles: Dict):
        """设置源文档样式映射"""
        st.session_state.source_styles = styles
    
    @staticmethod
    def get_template_styles() -> Optional[Dict]:
        """获取模板文档样式映射"""
        return st.session_state.get('template_styles')
    
    @staticmethod
    def set_template_styles(styles: Dict):
        """设置模板文档样式映射"""
        st.session_state.template_styles = styles
    
    @staticmethod
    def get_file_styles_map() -> Optional[Dict]:
        """获取文件样式映射"""
        return st.session_state.get('file_styles_map')
    
    @staticmethod
    def set_file_styles_map(styles_map: Dict):
        """设置文件样式映射"""
        st.session_state.file_styles_map = styles_map
    
    @staticmethod
    def get_file_style_mappings() -> Optional[Dict]:
        """获取文件样式映射配置"""
        return st.session_state.get('file_style_mappings')
    
    @staticmethod
    def set_file_style_mappings(mappings: Dict):
        """设置文件样式映射配置"""
        st.session_state.file_style_mappings = mappings
    
    @staticmethod
    def get_file_paragraph_counts() -> Optional[Dict]:
        """获取文件段落数统计"""
        return st.session_state.get('file_paragraph_counts')
    
    @staticmethod
    def set_file_paragraph_counts(counts: Dict):
        """设置文件段落数统计"""
        st.session_state.file_paragraph_counts = counts
    
    # ==================== 转换配置相关 ====================
    
    @staticmethod
    def get_do_mood_config() -> bool:
        """获取语气转换配置"""
        return st.session_state.get('do_mood_config', True)
    
    @staticmethod
    def set_do_mood_config(enabled: bool):
        """设置语气转换配置"""
        st.session_state.do_mood_config = enabled
    
    
    @staticmethod
    def get_do_answer_config() -> bool:
        """获取应答句插入配置"""
        return st.session_state.get('do_answer_config', True)
    
    @staticmethod
    def set_do_answer_config(enabled: bool):
        """设置应答句插入配置"""
        st.session_state.do_answer_config = enabled
    
    
    @staticmethod
    def get_answer_mode_config() -> str:
        """获取应答句插入模式"""
        return st.session_state.get('answer_mode_config', 'before_heading')
    
    @staticmethod
    def set_answer_mode_config(mode: str):
        """设置应答句插入模式"""
        st.session_state.answer_mode_config = mode
    
    @staticmethod
    def get_answer_text_config() -> str:
        """获取应答句文本配置"""
        return st.session_state.get('answer_text_config', '')
    
    @staticmethod
    def set_answer_text_config(text: str):
        """设置应答句文本配置"""
        st.session_state.answer_text_config = text
    
    @staticmethod
    def get_answer_style_config() -> str:
        """获取应答句样式配置"""
        return st.session_state.get('answer_style_config', '正文')
    
    @staticmethod
    def set_answer_style_config(style: str):
        """设置应答句样式配置"""
        st.session_state.answer_style_config = style
    
    # ========== 章节提示语配置 ==========
    
    @staticmethod
    def get_do_hint_config() -> bool:
        """获取是否插入章节提示语"""
        return st.session_state.get('do_hint_config', False)
    
    @staticmethod
    def set_do_hint_config(enabled: bool):
        """设置是否插入章节提示语"""
        st.session_state.do_hint_config = enabled
    
    @staticmethod
    def get_hint_type_config() -> str:
        """获取提示语类型"""
        return st.session_state.get('hint_type_config', 'text')
    
    @staticmethod
    def set_hint_type_config(type_: str):
        """设置提示语类型"""
        st.session_state.hint_type_config = type_
    
    @staticmethod
    def get_hint_text_config() -> str:
        """获取提示语文本"""
        return st.session_state.get('hint_text_config', '招标文件原文')
    
    @staticmethod
    def set_hint_text_config(text: str):
        """设置提示语文本"""
        st.session_state.hint_text_config = text
    
    @staticmethod
    def get_hint_image_config() -> str:
        """获取提示语图片路径"""
        return st.session_state.get('hint_image_config', None)
    
    @staticmethod
    def set_hint_image_config(path: str):
        """设置提示语图片路径"""
        st.session_state.hint_image_config = path
    
    @staticmethod
    def get_hint_style_config() -> str:
        """获取提示语样式"""
        return st.session_state.get('hint_style_config', 'Normal')
    
    @staticmethod
    def set_hint_style_config(style: str):
        """设置提示语样式"""
        st.session_state.hint_style_config = style
    
    # ==================== 表格/图片样式配置 ====================
    
    @staticmethod
    def get_enable_table_style_config() -> bool:
        """获取是否启用表格样式覆盖"""
        return st.session_state.get('enable_table_style_config', False)
    
    @staticmethod
    def set_enable_table_style_config(enabled: bool):
        """设置是否启用表格样式覆盖"""
        st.session_state.enable_table_style_config = enabled
    
    @staticmethod
    def get_table_style_config() -> str:
        """获取表格样式配置"""
        return st.session_state.get('table_style_config', 'Body Text')
    
    @staticmethod
    def set_table_style_config(style: str):
        """设置表格样式配置"""
        st.session_state.table_style_config = style
    
    @staticmethod
    def get_enable_image_style_config() -> bool:
        """获取是否启用图片样式覆盖"""
        return st.session_state.get('enable_image_style_config', False)
    
    @staticmethod
    def set_enable_image_style_config(enabled: bool):
        """设置是否启用图片样式覆盖"""
        st.session_state.enable_image_style_config = enabled
    
    @staticmethod
    def get_image_style_config() -> str:
        """获取图片样式配置"""
        return st.session_state.get('image_style_config', 'Body Text')
    
    @staticmethod
    def set_image_style_config(style: str):
        """设置图片样式配置"""
        st.session_state.image_style_config = style
    
    @staticmethod
    def get_answer_mode_keys_cache() -> List[str]:
        """获取应答模式缓存键"""
        return st.session_state.get('answer_mode_keys_cache', [])
    
    @staticmethod
    def set_answer_mode_keys_cache(keys: List[str]):
        """设置应答模式缓存键"""
        st.session_state.answer_mode_keys_cache = keys
    
    @staticmethod
    def get_list_bullet_config() -> str:
        """获取列表符号配置"""
        return st.session_state.get('list_bullet_config', '•')
    
    @staticmethod
    def set_list_bullet_config(bullet: str):
        """设置列表符号配置"""
        st.session_state.list_bullet_config = bullet

    # ========== 应答原文/副本样式配置（copy_chapter模式） ==========

    @staticmethod
    def get_answer_source_style_config() -> str:
        """获取应答原文样式（copy_chapter模式）"""
        return st.session_state.get('answer_source_style_config', '')

    @staticmethod
    def set_answer_source_style_config(style: str):
        """设置应答原文样式"""
        st.session_state.answer_source_style_config = style

    @staticmethod
    def get_answer_copy_style_config() -> str:
        """获取应答副本样式（copy_chapter模式）"""
        return st.session_state.get('answer_copy_style_config', '')

    @staticmethod
    def set_answer_copy_style_config(style: str):
        """设置应答副本样式"""
        st.session_state.answer_copy_style_config = style

    # ========== 列表段落兜底配置（原文+应答原文） ==========

    @staticmethod
    def get_list_method_config() -> str:
        """获取列表段落原文处理方式"""
        return st.session_state.get('list_method_config', 'bullet')

    @staticmethod
    def set_list_method_config(method: str):
        """设置列表段落原文处理方式"""
        st.session_state.list_method_config = method

    @staticmethod
    def get_list_style_config() -> str:
        """获取列表段落原文目标样式"""
        return st.session_state.get('list_style_config', 'Body Text')

    @staticmethod
    def set_list_style_config(style: str):
        """设置列表段落原文目标样式"""
        st.session_state.list_style_config = style

    @staticmethod
    def get_enable_list_style_config() -> bool:
        """获取是否启用列表段落兜底设置"""
        return st.session_state.get('enable_list_style_config', True)

    @staticmethod
    def set_enable_list_style_config(enabled: bool):
        """设置是否启用列表段落兜底设置"""
        st.session_state.enable_list_style_config = enabled

    @staticmethod
    def get_list_answer_method_config() -> str:
        """获取列表段落应答原文处理方式"""
        return st.session_state.get('list_answer_method_config', 'bullet')

    @staticmethod
    def set_list_answer_method_config(method: str):
        """设置列表段落应答原文处理方式"""
        st.session_state.list_answer_method_config = method

    @staticmethod
    def get_list_answer_style_config() -> str:
        """获取列表段落应答原文目标样式"""
        return st.session_state.get('list_answer_style_config', 'Body Text')

    @staticmethod
    def set_list_answer_style_config(style: str):
        """设置列表段落应答原文目标样式"""
        st.session_state.list_answer_style_config = style

    @staticmethod
    def get_list_answer_bullet_config() -> str:
        """获取列表段落应答原文符号"""
        return st.session_state.get('list_answer_bullet_config', '•')

    @staticmethod
    def set_list_answer_bullet_config(bullet: str):
        """设置列表段落应答原文符号"""
        st.session_state.list_answer_bullet_config = bullet

    # ========== 清除章/节/篇标签 ==========

    @staticmethod
    def get_remove_chapter_label_config() -> bool:
        """获取是否清除章/节/篇标签"""
        return st.session_state.get('remove_chapter_label_config', False)

    @staticmethod
    def set_remove_chapter_label_config(enabled: bool):
        """设置是否清除章/节/篇标签"""
        st.session_state.remove_chapter_label_config = enabled

    # ========== 表格/图片应答样式（copy_chapter模式） ==========

    @staticmethod
    def get_table_answer_style_config() -> str:
        """获取表格应答原文目标样式"""
        return st.session_state.get('table_answer_style_config', '')

    @staticmethod
    def set_table_answer_style_config(style: str):
        """设置表格应答原文目标样式"""
        st.session_state.table_answer_style_config = style

    @staticmethod
    def get_image_answer_style_config() -> str:
        """获取图片应答原文目标样式"""
        return st.session_state.get('image_answer_style_config', '')

    @staticmethod
    def set_image_answer_style_config(style: str):
        """设置图片应答原文目标样式"""
        st.session_state.image_answer_style_config = style
    
    # ==================== 转换执行相关 ====================
    
    @staticmethod
    def get_is_converting() -> bool:
        """检查是否正在转换"""
        return st.session_state.get('is_converting', False)
    
    @staticmethod
    def set_is_converting(converting: bool):
        """设置转换状态"""
        st.session_state.is_converting = converting
    
    @staticmethod
    def get_switch_to_background() -> bool:
        """检查是否切换到后台"""
        return st.session_state.get('switch_to_background', False)
    
    @staticmethod
    def set_switch_to_background(background: bool):
        """设置后台切换状态"""
        st.session_state.switch_to_background = background
    
    @staticmethod
    def get_conversion_summary() -> Optional[Dict]:
        """获取转换摘要"""
        return st.session_state.get('conversion_summary')
    
    @staticmethod
    def set_conversion_summary(summary: Dict):
        """设置转换摘要"""
        st.session_state.conversion_summary = summary
    
    @staticmethod
    def get_conversion_file_results() -> Optional[List[Dict]]:
        """获取转换文件结果"""
        return st.session_state.get('conversion_file_results')
    
    @staticmethod
    def set_conversion_file_results(results: List[Dict]):
        """设置转换文件结果"""
        st.session_state.conversion_file_results = results
    
    @staticmethod
    def get_recent_results() -> Optional[List[Dict]]:
        """获取最近的转换结果"""
        return st.session_state.get('recent_results')
    
    @staticmethod
    def set_recent_results(results: List[Dict]):
        """设置最近的转换结果"""
        st.session_state.recent_results = results
    
    @staticmethod
    def get_show_download_buttons() -> bool:
        """检查是否显示下载按钮"""
        return st.session_state.get('show_download_buttons', False)
    
    @staticmethod
    def set_show_download_buttons(show: bool):
        """设置下载按钮显示状态"""
        st.session_state.show_download_buttons = show

    @staticmethod
    def clear_conversion_results():
        """清掉上一次转换遗留在页面上的全部结果（2026-10-22）。

        使用场景：用户改完样式映射、在对话框里点「✅ 确定」，意味着要按新配置
        再转一次。此时上一轮的「🎉 转换完成！成功 N 个」「处理 X 个段落」
        「✅ xxx.docx 转换成功」以及「📥 下载转换结果」都必须消失，否则新旧结果
        同屏并存，用户无法判断界面上的成功提示属于哪一次转换，也不知道新配置
        到底有没有生效。

        只清 UI 状态，**不动磁盘文件**：结果仍在 temp/conversion_results 下，
        由既有过期清理机制回收；用户若还需旧结果，可在过期前从该目录取用。
        """
        # 转换摘要：驱动「🎉 转换完成！成功 N 个，失败 M 个」+「处理 X 个段落」
        # 逐文件结果：驱动「✅ xxx.docx 转换成功 / ❌ 转换失败」
        # 最近结果列表：驱动「📥 下载转换结果」下的下载按钮
        for _key in ('conversion_summary', 'conversion_file_results', 'recent_results'):
            st.session_state.pop(_key, None)
        # 总开关：False 后整块「下载结果」区域不再渲染
        st.session_state.show_download_buttons = False
    
    # ==================== 进度条相关 ====================
    
    @staticmethod
    def get_progress_update() -> Optional[Dict]:
        """获取进度更新信息"""
        return st.session_state.get('_progress_update')
    
    @staticmethod
    def set_progress_update(update: Dict):
        """设置进度更新信息"""
        st.session_state._progress_update = update
    
    # ==================== 免费额度相关 ====================
    
    @staticmethod
    def get_free_paragraphs_claimed() -> bool:
        """检查是否已领取免费段落"""
        return st.session_state.get('free_paragraphs_claimed', False)
    
    @staticmethod
    def set_free_paragraphs_claimed(claimed: bool):
        """设置免费段落领取状态"""
        st.session_state.free_paragraphs_claimed = claimed
    
    @staticmethod
    def get_free_claimed_today() -> bool:
        """[兼容保留] 旧会话级「今日已领」布尔，2026-11-23 起额度检查改走 get_free_claimed_uid。"""
        return st.session_state.get('free_claimed_today', False)
    
    @staticmethod
    def set_free_claimed_today(claimed: bool):
        """[兼容保留] 旧会话级「今日已领」布尔，新流程不再调用。"""
        st.session_state.free_claimed_today = claimed

    @staticmethod
    def get_free_claimed_uid() -> str:
        """[2026-11-23 Bug #028] 返回本次会话里已经检查过当日免费额度的用户ID。

        注意：这不是「今日已领」的判定。真正的闸门是数据库里每行 users.last_claim_date，
        按账号行独立。这里只用来避免同一身份在每次 rerun 都重复打库；身份一变
        （登录 / 退出 / 解绑）返回值就对不上，app.py 会重新检查该身份的领取资格。
        """
        return st.session_state.get('free_claimed_uid', '')

    @staticmethod
    def set_free_claimed_uid(uid: str):
        """记录「这个身份本次会话已检查过额度」。"""
        st.session_state.free_claimed_uid = uid
    
    # ==================== 反馈表单相关 ====================
    
    @staticmethod
    def get_feedback_form_reset() -> int:
        """获取反馈表单重置计数器"""
        return st.session_state.get('feedback_form_reset', 0)
    
    @staticmethod
    def set_feedback_form_reset(value: int):
        """设置反馈表单重置计数器"""
        st.session_state.feedback_form_reset = value
    
    @staticmethod
    def increment_feedback_form_reset():
        """递增反馈表单重置计数器"""
        st.session_state.feedback_form_reset = st.session_state.get('feedback_form_reset', 0) + 1
    
    @staticmethod
    def reset_feedback_form():
        """重置反馈表单"""
        st.session_state.feedback_form_reset = 0
    
    # ==================== 评论相关 ====================
    
    @staticmethod
    def get_comment_refresh_needed() -> bool:
        """检查是否需要刷新评论"""
        return st.session_state.get('comment_refresh_needed', False)
    
    @staticmethod
    def set_comment_refresh_needed(refresh: bool):
        """设置评论刷新标志"""
        st.session_state.comment_refresh_needed = refresh
    
    # ==================== 语气规则配置相关 ====================
    
    @staticmethod
    def get_tone_rules() -> Optional[Dict]:
        """获取当前编辑中的语气规则（会话级，未保存）"""
        return st.session_state.get('tone_rules')
    
    @staticmethod
    def set_tone_rules(rules: Dict):
        """设置当前编辑中的语气规则"""
        st.session_state.tone_rules = rules
    
    @staticmethod
    def get_tone_rules_dirty() -> bool:
        """检查语气规则是否有未保存的修改"""
        return st.session_state.get('tone_rules_dirty', False)
    
    @staticmethod
    def set_tone_rules_dirty(dirty: bool):
        """设置语气规则未保存标记"""
        st.session_state.tone_rules_dirty = dirty
    
    # ==================== 工具箱结果传递 ====================
    
    @staticmethod
    def get_toolbox_result() -> Optional[Dict]:
        """获取工具箱处理结果（供 P2 跨页面传递预留）"""
        return st.session_state.get('toolbox_result')
    
    @staticmethod
    def set_toolbox_result(result: Optional[Dict]):
        """设置工具箱处理结果"""
        st.session_state.toolbox_result = result
    
    # ==================== 引导相关 ====================
    
    @staticmethod
    def get_has_seen_guide() -> bool:
        """检查是否已看过引导"""
        return st.session_state.get('has_seen_guide', False)
    
    @staticmethod
    def set_has_seen_guide(seen: bool):
        """设置引导查看状态"""
        st.session_state.has_seen_guide = seen
    
    # ==================== 工具方法 ====================
    
    @staticmethod
    def initialize_all_defaults():
        """初始化所有默认值（在应用启动时调用）"""
        defaults = {
            'user_id': '',
            'device_fingerprint': None,
            'user_init_failed': False,
            'source_files_uploaded': False,
            'template_file_uploaded': False,
            'current_source_files': [],
            'current_temp_template': None,
            'last_template_name': None,
            'source_styles': None,
            'template_styles': None,
            'file_styles_map': None,
            'file_style_mappings': None,
            'file_paragraph_counts': None,
            'do_mood_config': True,
            'answer_mode_config': 'before_heading',
            'answer_text_config': '',
            'answer_style_config': '正文',
            'answer_mode_keys_cache': [],
            'list_bullet_config': '•',
            'do_hint_config': False,
            'hint_type_config': 'text',
            'hint_text_config': '招标文件原文',
            'hint_image_config': None,
            'hint_style_config': 'Normal',
            'enable_table_style_config': False,
            'table_style_config': 'Body Text',
            'enable_image_style_config': False,
            'image_style_config': 'Body Text',
            'is_converting': False,
            'switch_to_background': False,
            'conversion_summary': None,
            'conversion_file_results': None,
            'recent_results': None,
            'show_download_buttons': False,
            '_progress_update': None,
            'free_paragraphs_claimed': False,
            'free_claimed_today': False,
            'free_claimed_uid': '',
            'feedback_form_reset': 0,
            'comment_refresh_needed': False,
            'has_seen_guide': False,
            # 语气规则配置（会话级编辑状态）
            'tone_rules': None,
            'tone_rules_dirty': False,
            'toolbox_result': None,
            # 新增配置键（与桌面版同步）
            'answer_source_style_config': '',
            'answer_copy_style_config': '',
            'list_method_config': 'bullet',
            'list_style_config': 'Body Text',
            'list_answer_method_config': 'bullet',
            'list_answer_style_config': 'Body Text',
            'list_answer_bullet_config': '•',
            'enable_list_style_config': True,
            'remove_chapter_label_config': False,
            'table_answer_style_config': '',
            'image_answer_style_config': '',
        }
        
        for key, value in defaults.items():
            if key not in st.session_state:
                st.session_state[key] = value
    
    @staticmethod
    def delete_key(key: str):
        """删除指定的 session_state 键（如果存在）"""
        if key in st.session_state:
            del st.session_state[key]
    
    @staticmethod
    def clear_conversion_state():
        """清除转换相关状态（在重新上传文件时调用）"""
        keys_to_clear = [
            'source_styles',
            'template_styles',
            'file_styles_map',
            'file_style_mappings',
            'file_paragraph_counts',
            'file_special_styles_map',
            'conversion_summary',
            'conversion_file_results',
            'recent_results',
            'show_download_buttons',
            '_progress_update',
        ]

        # 派生分析缓存的值与签名必须一起清，否则下次只清了值、签名还在，
        # 界面会误以为缓存命中而拿到空数据（2026-12-05 系统性修复）。
        from upload_cache import invalidate
        for _key in ('file_styles_map', 'file_paragraph_counts', 'source_styles',
                     'file_special_styles_map', 'source_missing_headings',
                     'template_styles', 'template_style_count'):
            invalidate(_key)

        for key in keys_to_clear:
            if key in st.session_state:
                del st.session_state[key]


# 导出便捷实例
app_state = AppState()
