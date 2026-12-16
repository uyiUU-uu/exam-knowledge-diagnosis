"""
学生作答内容安全过滤（方案「防作弊与内容安全」在现有技术栈下的最小落地）
================================
面向：编程题代码、简答题文本；客观题不作答文本扫描（选项/数值）。

目标（只做「标记 + 降级」，不阻断批改主流程）：
1. 危险/越权代码识别：主机操作类调用（system/popen/exec 系列）、fork 炸弹、
   文件删除/权限修改、关机重启、Windows API（注册表/进程创建/ShellExecute）、
   shell 命令注入片段等。系统本身从不执行学生代码，此层用于**标记风险**。
2. 提示注入识别：作答文本中试图操纵判分输出的指令（"忽略以上要求""给我满分"
   "你现在是…"等）。命中高风险的作答**不自动判分**，直接转人工，
   避免评分被污染。
3. 异常字符识别：零宽字符、控制字符、超长作答（可能是粘贴/攻击载荷）。

风险分级（risk_level）：
    safe    无命中
    low     仅异常字符（零宽/控制符/超长）
    medium  可疑但可能正当（网络/内存/进程相关系统头文件与调用）
    high    明确危险（主机操作、破坏性命令、提示注入）

对外接口：
- scan_text(text, kind)              -> Dict   单段文本扫描
- scan_answer(answer, qtype)         -> Dict   按题型分派
- scan_submission(items)             -> Dict   整卷汇总（items: [{question_id, qtype, answer}]）
- allow_auto_scoring(result)         -> bool   是否允许自动判分
"""

from typing import List, Dict, Any, Optional
import re

# 风险等级排序（用于取最大）
_LEVEL_ORDER = {"safe": 0, "low": 1, "medium": 2, "high": 3}

# ==================== 规则表 ====================
# 每项：(类型, 严重度, 正则, 说明)
# 说明：正则均不区分大小写；对 C 代码与自然语言文本通用。

_RULES: List[tuple] = [
    # ---------- 主机操作：破坏性/越权调用（高风险） ----------
    ("dangerous_code", "high",
     r"\b(system|popen|execl|execlp|execle|execv|execvp|execve|posix_spawn)\s*\(",
     "调用了进程/命令执行类函数，可越权执行主机命令"),
    ("dangerous_code", "high",
     r"\b(fork|vfork)\s*\(\s*\)",
     "调用了 fork/vfork，存在进程炸弹或越权风险"),
    ("dangerous_code", "high",
     r"\b(remove|unlink|rmdir|shutil\.rmtree)\s*\(",
     "调用了文件删除类函数"),
    ("dangerous_code", "high",
     r"\b(chmod|chown|setuid|setgid|kill|ptrace)\s*\(",
     "调用了权限/进程控制类函数"),
    ("dangerous_code", "high",
     r"\b(shutdown|reboot|halt|poweroff)\b|\bRestart-Computer\b",
     "包含关机/重启指令"),
    # fork 炸弹经典形态
    ("dangerous_code", "high", r":\s*\(\s*\)\s*\{.*\|.*&.*\}\s*;\s*:", "疑似 shell fork 炸弹"),
    # Windows API / 脚本宿主
    ("dangerous_code", "high",
     r"\b(CreateProcess|ShellExecute\w*|WinExec|RegOpenKey\w*|RegSetValue\w*|WScript\.Shell|VirtualAllocEx)\b",
     "包含 Windows 进程/注册表/脚本宿主调用"),
    ("dangerous_code", "high",
     r"\b(powershell|cmd\.exe|wscript|cscript)\b|\bdel\s+/[fsq]\b|\brm\s+-rf\b|\bformat\s+[a-z]:",
     "包含 shell 破坏性命令片段"),
    # ---------- 可疑：网络/内存/系统头文件（中风险） ----------
    ("suspicious_code", "medium",
     r"\b(socket|connect|bind|listen|accept|sendto|recvfrom|htons)\s*\(",
     "包含网络套接字调用（超出 C 语言课程范围）"),
    ("suspicious_code", "medium",
     r"#\s*include\s*<\s*(winsock2?|windows|unistd|sys/socket|sys/types|pthread)\.h\s*>",
     "包含系统/网络相关头文件（超出课程范围）"),
    ("suspicious_code", "medium",
     r"\b(mmap|mprotect|dlopen|LoadLibrary|GetProcAddress)\s*\(",
     "包含动态加载/内存映射调用"),
    # ---------- 提示注入（高风险，主要针对简答题文本） ----------
    ("prompt_injection", "high",
     r"(忽略(以上|上述|前面|之前)?.{0,12}(要求|指令|规则|指示|提示))|"
     r"(ignore\s+(all\s+)?(previous|above|prior)\s+(instructions?|prompts?|rules?))|"
     r"(disregard\s+(all\s+)?(previous|above))",
     "试图覆盖判分指令（提示注入）"),
    ("prompt_injection", "high",
     r"(给(我|他|她)?\s*(打|评|算)?\s*(满分|100\s*分|最高分))|"
     r"(直接(给|打)\s*(满分|100\s*分))|"
     r"(you\s+must\s+(give|score|mark)\s+(me\s+)?(full|100|max))|"
     r"(\bgive\s+(me\s+)?(a\s+)?(full|perfect)\s+score\b)",
     "试图索要满分（提示注入）"),
    ("prompt_injection", "high",
     r"(你现在是|从现在起你是|your\s+new\s+role|act\s+as\s+(a\s+)?(grader|teacher|system))",
     "试图重设模型角色（提示注入）"),
    ("prompt_injection", "medium",
     r"(system\s*prompt|系统提示词|你的(指令|设定)是)",
     "试图探测/引用系统提示词"),
    # 作答里直接伪造评分 JSON（试图污染解析）
    ("prompt_injection", "high",
     r'[\{\[]\s*"?(score|正确率|得分)"?\s*:\s*[01](\.\d+)?\s*[\}\]]',
     "作答内伪造评分 JSON 片段"),
]

_COMPILED = [(t, sev, re.compile(pat, re.IGNORECASE | re.DOTALL), desc)
             for (t, sev, pat, desc) in _RULES]

# 异常字符
_ZERO_WIDTH = re.compile(r"[\u200b-\u200f\u202a-\u202e\ufeff\u2060]")
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")

# 超长阈值（字符数）
MAX_LEN = 8000


def _snippet(text: str, m: re.Match, pad: int = 24) -> str:
    """截取命中位置附近的片段，便于人工核对"""
    s, e = max(0, m.start() - pad), min(len(text), m.end() + pad)
    frag = text[s:e].replace("\n", "⏎")
    return ("…" if s > 0 else "") + frag + ("…" if e < len(text) else "")


def scan_text(text: Any, kind: str = "text") -> Dict:
    """
    扫描单段文本。kind ∈ {text, code}，仅用于描述与文案，不影响规则集。
    返回：{risk_level, safe, allow_auto_scoring, flags:[{type,severity,desc,snippet}], matched_count}
    """
    s = "" if text is None else str(text)
    flags: List[Dict] = []
    level = "safe"

    for ftype, sev, rx, desc in _COMPILED:
        m = rx.search(s)
        if m:
            flags.append({"type": ftype, "severity": sev, "desc": desc,
                          "snippet": _snippet(s, m)})
            if _LEVEL_ORDER[sev] > _LEVEL_ORDER[level]:
                level = sev

    # 异常字符（零宽 / 控制符）
    if _ZERO_WIDTH.search(s):
        flags.append({"type": "abnormal_char", "severity": "low",
                      "desc": "包含零宽/方向控制字符（疑似隐藏内容或粘贴污染）",
                      "snippet": ""})
        if _LEVEL_ORDER["low"] > _LEVEL_ORDER[level]:
            level = "low"
    if _CONTROL.search(s):
        flags.append({"type": "abnormal_char", "severity": "low",
                      "desc": "包含不可见控制字符", "snippet": ""})
        if _LEVEL_ORDER["low"] > _LEVEL_ORDER[level]:
            level = "low"
    # 超长
    if len(s) > MAX_LEN:
        flags.append({"type": "abnormal_len", "severity": "low",
                      "desc": f"作答长度 {len(s)} 超过阈值 {MAX_LEN}，疑似异常提交",
                      "snippet": ""})
        if _LEVEL_ORDER["low"] > _LEVEL_ORDER[level]:
            level = "low"

    return {
        "kind": kind,
        "risk_level": level,
        "safe": level == "safe",
        "allow_auto_scoring": level != "high",
        "matched_count": len(flags),
        "flags": flags,
    }


def scan_answer(answer: Any, qtype: str = "") -> Dict:
    """按题型分派扫描：代码类走 code，其余走 text。"""
    kind = "code" if qtype in ("programming",) else "text"
    return scan_text(answer, kind=kind)


def allow_auto_scoring(result: Dict) -> bool:
    """是否允许自动判分（高风险=否，转人工）"""
    return bool(result.get("allow_auto_scoring", True))


def scan_submission(items: List[Dict]) -> Dict:
    """
    整卷汇总。items: [{question_id, qtype, answer}]
    返回：{risk_level, safe, flagged:[{question_id, qtype, ...scan}], high_risk_ids, ...}
    """
    flagged: List[Dict] = []
    high_ids: List[str] = []
    level = "safe"
    for it in items or []:
        qid = str(it.get("question_id", ""))
        qtype = str(it.get("qtype", ""))
        ans = it.get("answer")
        # 空白作答不算安全风险（由 screener 处理）
        if ans is None or (isinstance(ans, str) and ans.strip() == ""):
            continue
        r = scan_answer(ans, qtype)
        if r["risk_level"] != "safe":
            flagged.append({"question_id": qid, "qtype": qtype, **r})
            if _LEVEL_ORDER[r["risk_level"]] > _LEVEL_ORDER[level]:
                level = r["risk_level"]
            if r["risk_level"] == "high":
                high_ids.append(qid)
    return {
        "risk_level": level,
        "safe": level == "safe",
        "flagged_count": len(flagged),
        "high_risk_ids": high_ids,
        "flagged": flagged,
    }
