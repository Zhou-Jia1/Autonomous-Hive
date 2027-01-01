"""Answer narrow file-capability questions from live tool names without probing files."""
from __future__ import annotations

import re
import unicodedata

_ZH = re.compile(
    r"(?:请问|我想问(?:一下)?|想知道)?(?:你们?|蜂巢|系统|现在|目前)?(?:现在|目前|是否)?"
    r"(?:(?:能不能|可不可以|可以|能否|能|支持|有权限)(?:直接)?"
    r"(?:读写|读取和写入|读取与写入|读和写|访问|读取|读|写入|写|查看|操作|修改|保存)"
    r"(?:我(?:的)?|用户的)?(?:本地|本机|电脑|计算机|工作区|工作空间|磁盘)?(?:上)?(?:的|里的|中的)?"
    r"(?:文件|文档|文件夹|目录)(?:的权限|的能力)?"
    r"|(?:有|具备)(?:本地|本机|工作区)?(?:文件)?(?:读写|读取|写入|访问)(?:本地|本机)?(?:文件)?(?:的)?权限)"
    r"(?:吗|么|嘛|不|呢)?"
)
_EN = re.compile(
    r"(?:(?:can|could) (?:you|hive)|are you (?:able|allowed) to|do you have permission to) "
    r"(?:directly )?(?:read(?: (?:and|or|&) write|/write)?|write(?: to)?|access|edit|list|save|modify) "
    r"(?:my |our |the )?(?:(?:local|workspace|computer|disk) )?(?:files?|folders?|documents?)"
    r"(?: (?:locally|on (?:my |this )?(?:computer|machine|pc|device)))?"
)


def file_question_language(text: str) -> str | None:
    # Full match only. A named file, path, attachment or second instruction must
    # remain a normal work request, even when it starts with "Can you read ...".
    if not text or len(text) > 150:
        return None
    normal = " ".join(unicodedata.normalize("NFKC", text).casefold().split()).rstrip("?.!。 ")
    if _ZH.fullmatch(normal.replace(" ", "").replace(",", "")):
        return "zh"
    if _EN.fullmatch(normal):
        return "en"
    return None


def describe_workspace(language: str, available: set[str], *, previous_write: bool = False) -> str:
    """Only describe the file tools exposed to this task, never the entire host."""
    if language == "zh":
        actions = [label for key, label in (
            ("files.list", "列出目录"), ("files.read", "读取文本"), ("files.write", "写入文本")
        ) if key in available]
        scope = ("当前任务可以在自己的隔离工作区内" + "、".join(actions) + "。"
                 if actions else "当前任务没有可用的工作区文件工具。")
        return scope + "这些工具不能直接访问你电脑上的任意路径。需要处理本机文件时，请把文件拖进对话框并说明要求。" + (
            "\n上一轮已在任务工作区写入过文件，本次没有重复写入。" if previous_write else ""
        )
    actions = [label for key, label in (
        ("files.list", "list files"), ("files.read", "read text"), ("files.write", "write text")
    ) if key in available]
    scope = ("This task can " + ", ".join(actions) + " in its isolated workspace."
             if actions else "No workspace file tools are available to this task.")
    return scope + " These tools cannot access arbitrary paths on your computer. Attach a local file here and tell me what to do with it." + (
        "\nA previous attempt wrote a file in the task workspace. I did not repeat that write." if previous_write else ""
    )
