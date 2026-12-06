# -*- coding: utf-8 -*-
"""上传文件派生的分析结果缓存（2026-12-05）。

为什么要有这一层（系统性根因）：
    Streamlit 每次交互都会把页面脚本从头重跑一遍。上传控件里的 UploadedFile 对象
    跨 rerun 保持不变，但脚本里「凡是有上传文件就重新读 docx」的写法会把同一份
    文件反复解析 —— 删除源文档、点转换、点下载都会让模板进度条重新跑一遍。
    以前只在模板样式这一处打补丁（比对文件名）解决不了：
      ① 同名不同内容的重新上传识别不出来；
      ② 同一个文件的其它派生结果（源样式、段落数、缺标题检测、模板样式数）
         仍是每次 rerun 重算，问题换个地方继续出现。

统一规则（本模块只做这一件事）：
    1. 上传文件的身份 = `file_id + 文件名 + 字节数`（file_id 是 Streamlit 每次上传
       分配的唯一 id，同名换文件也会变；同一 UploadedFile 跨 rerun 不变）。
    2. 所有"从上传文件算出来的东西"都按这个签名缓存：签名一致且值存在 → 直接用；
       否则重算并同时写值 + 签名。
    3. 文件被清空时，值和签名一起清掉；不留"签名还在、值没了"的脏状态。

用法见 views/conversion.py：源文档分析、缺标题检测、模板样式、模板样式数四组。
"""
import json

import streamlit as st

_SIG_PREFIX = '_upload_sig_'


def file_signature(uploaded) -> str:
    """单个 UploadedFile 的跨 rerun 稳定签名；None 返回空串。"""
    if uploaded is None:
        return ''
    fid = getattr(uploaded, 'file_id', None)
    name = getattr(uploaded, 'name', '') or ''
    size = getattr(uploaded, 'size', None)
    if size is None:
        try:
            size = len(uploaded.getbuffer())
        except Exception:
            size = 0
    return f'{fid or "-"}|{name}|{size}'


def files_signature(uploaded_files) -> str:
    """一组 UploadedFile（多源文件）的整体签名，顺序敏感。"""
    return json.dumps([file_signature(f) for f in (uploaded_files or [])],
                      ensure_ascii=False)


def fresh(key: str, sig: str, value) -> bool:
    """缓存命中判定：值存在（None 不算）且签名与当前上传文件一致。"""
    return (value is not None
            and st.session_state.get(_SIG_PREFIX + key) == sig)


def load(key: str, sig: str):
    """命中返回缓存值，未命中返回 None。0 / [] / {} 都是有效缓存值。"""
    value = st.session_state.get(key)
    return value if fresh(key, sig, value) else None


def save(key: str, sig: str, value) -> None:
    """写入缓存值与签名（必须成对写，否则下次 rerun 会误判失效）。"""
    st.session_state[key] = value
    st.session_state[_SIG_PREFIX + key] = sig


def invalidate(key: str) -> None:
    """同时清掉值与签名。文件被清空 / 上传内容变化时调用。"""
    st.session_state.pop(key, None)
    st.session_state.pop(_SIG_PREFIX + key, None)
