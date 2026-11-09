"""
数字人视频 Provider（可插拔）
================================
抽象出数字人讲解视频的生成接口，支持多种 provider 实现。
当前提供 MockProvider（模拟生成流程，返回占位视频），
接入真实服务（智影/闪剪/硅基智能等）时只需新增 Provider 子类并在工厂中注册。

所有 Provider 必须实现 generate() 方法，返回视频可访问的 URL（或本地路径）。
"""
import os
import time
import uuid
from typing import List, Dict, Optional, Callable
from abc import ABC, abstractmethod


class VideoProvider(ABC):
    """数字人视频 Provider 抽象基类。"""

    name: str = "abstract"

    @abstractmethod
    def generate(self, script_steps: List[Dict], kp_ids: List[int],
                 style: str = "default",
                 progress_cb: Optional[Callable[[float], None]] = None) -> str:
        """
        生成讲解视频。

        Args:
            script_steps: 讲稿步骤列表 [{type, script, ...}]
            kp_ids: 关联知识点 ID
            style: 视频风格（默认/活泼/严谨等）
            progress_cb: 进度回调，参数 0.0~1.0

        Returns:
            视频可访问的 URL 或本地文件路径（供前端 <video> 播放）。
        """
        ...

    def is_available(self) -> bool:
        """该 Provider 是否可用（如密钥是否配置）。"""
        return True


class MockProvider(VideoProvider):
    """
    模拟 Provider：用讲稿文本合成一个简易"讲解视频"。

    实现方式：将讲稿步骤拼接为带时间轴的字幕 SRT + 一张静态封面图，
    打包生成一个可播放的 MP4（若 ffmpeg 可用），否则返回一个占位视频 URL。
    进度通过 progress_cb 逐步推进，模拟真实生成耗时。
    """
    name = "mock"

    def __init__(self, output_dir: Optional[str] = None):
        base = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                            "data", "tutor_videos")
        self.output_dir = output_dir or base
        os.makedirs(self.output_dir, exist_ok=True)

    def generate(self, script_steps: List[Dict], kp_ids: List[int],
                 style: str = "default",
                 progress_cb: Optional[Callable[[float], None]] = None) -> str:
        total = max(len(script_steps), 1)
        # 1. 生成 SRT 字幕文件
        job_id = uuid.uuid4().hex[:12]
        srt_path = os.path.join(self.output_dir, f"{job_id}.srt")
        lines = []
        t = 0.0
        for i, step in enumerate(script_steps, 1):
            text = (step.get("script") or "").replace("\n", " ")
            dur = max(3.0, min(8.0, len(text) / 4.0))
            start = self._fmt_ts(t)
            end = self._fmt_ts(t + dur)
            lines.append(f"{i}\n{start} --> {end}\n{text}\n")
            t += dur
            if progress_cb:
                progress_cb(i / (total + 1))
        with open(srt_path, "w", encoding="utf-8") as f:
            f.write("\n".join(lines))

        # 2. 尝试用 ffmpeg 合成视频（标题卡 + 字幕）
        video_path = os.path.join(self.output_dir, f"{job_id}.mp4")
        if self._has_ffmpeg():
            ok = self._render_with_ffmpeg(script_steps, srt_path, video_path, progress_cb)
            if ok and os.path.exists(video_path):
                if progress_cb:
                    progress_cb(1.0)
                return f"/api/tutor/video-file/{job_id}.mp4"

        # 3. ffmpeg 不可用：返回占位（纯字幕播放页）
        if progress_cb:
            progress_cb(1.0)
        return self._placeholder_url(job_id, script_steps)

    @staticmethod
    def _fmt_ts(seconds: float) -> str:
        h = int(seconds // 3600)
        m = int((seconds % 3600) // 60)
        s = seconds % 60
        return f"{h:02d}:{m:02d}:{s:06.3f}".replace(".", ",")

    @staticmethod
    def _has_ffmpeg() -> bool:
        import shutil
        return shutil.which("ffmpeg") is not None

    def _render_with_ffmpeg(self, script_steps, srt_path, video_path, progress_cb) -> bool:
        """用 ffmpeg 合成：纯色背景 + drawtext 字幕（最简实现）。"""
        import subprocess
        text = (script_steps[0].get("script", "") if script_steps else "")[:30]
        # 生成 5 秒测试视频，后续可扩展为逐步骤
        cmd = [
            "ffmpeg", "-y", "-f", "lavfi", "-i",
            f"color=c=0x1a237e:s=1280x720:d=5",
            "-vf", f"drawtext=text='{text}':fontcolor=white:fontsize=36:x=(w-text_w)/2:y=(h-text_h)/2",
            "-pix_fmt", "yuv420p", video_path,
        ]
        try:
            subprocess.run(cmd, capture_output=True, timeout=30, check=True)
            return True
        except Exception:
            return False

    def _placeholder_url(self, job_id: str, script_steps: List[Dict]) -> str:
        """ffmpeg 不可用时，返回一个 HTML 字幕播放页作为占位视频。"""
        html_path = os.path.join(self.output_dir, f"{job_id}.html")
        steps_json = __import__("json").dumps(script_steps, ensure_ascii=False).replace("<", "\\u003c")
        html = f"""<!DOCTYPE html><html><head><meta charset="utf-8"><title>讲解视频</title>
<style>body{{margin:0;background:#1a237e;color:#fff;font-family:sans-serif;display:flex;align-items:center;justify-content:center;height:100vh}}
#sub{{font-size:28px;max-width:80%;text-align:center;padding:20px}}</style></head>
<body><div id="sub"></div>
<script>const steps={steps_json};let i=0;const el=document.getElementById('sub');
function show(){{if(i>=steps.length){{i=0;}}el.textContent=steps[i].script;setTimeout(show,3000);i++;}}show();</script>
</body></html>"""
        with open(html_path, "w", encoding="utf-8") as f:
            f.write(html)
        return f"/api/tutor/video-file/{job_id}.html"


# ==================== Provider 工厂 ====================

_PROVIDERS: Dict[str, VideoProvider] = {}


def register_provider(provider: VideoProvider):
    """注册一个视频 Provider。"""
    _PROVIDERS[provider.name] = provider


def get_provider(name: Optional[str] = None) -> Optional[VideoProvider]:
    """获取视频 Provider。未指定时返回第一个可用的。"""
    if name and name in _PROVIDERS:
        return _PROVIDERS[name]
    for p in _PROVIDERS.values():
        if p.is_available():
            return p
    return None


def list_providers() -> List[str]:
    """列出已注册的 Provider 名称。"""
    return list(_PROVIDERS.keys())


# 默认注册 MockProvider
register_provider(MockProvider())
