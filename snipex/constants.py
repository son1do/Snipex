from __future__ import annotations

from typing import Literal

ToneName = Literal["clear_dark", "frost_light", "crystal_blue"]
SubfolderMode = Literal["none", "monthly", "app"]
BrushMode = Literal["mosaic", "blur", "black"]
TailDir = Literal["bl", "br", "tl", "tr"]
CropGuideMode = Literal["thirds", "golden", "cross", "none"]
BackdropPattern = Literal["dots", "checker", "solid"]

ToolId = Literal[
    "select",
    "arrow",
    "rect",
    "ellipse",
    "callout",
    "pen",
    "highlighter",
    "eraser",
    "text",
    "mosaic",
    "mosaic_brush",
    "blur",
    "black",
    "focus_blur",
    "eyedropper",
    "color_key",
    "color_pop_pick",
    "spotlight",
    "crop",
]

TOOL_LABELS: dict[str, str] = {
    "select": "選択",
    "arrow": "矢印",
    "rect": "枠線",
    "ellipse": "楕円",
    "callout": "吹き出し",
    "pen": "ペン",
    "highlighter": "蛍光ペン",
    "eraser": "消しゴム",
    "text": "テキスト",
    "deco_stamp": "デコスタンプ",
    "mosaic": "モザイク",
    "mosaic_brush": "塗モザイク",
    "blur": "ぼかし",
    "black": "黒塗り",
    "focus_blur": "周辺ぼかし",
    "eyedropper": "スポイト",
    "color_key": "背景透過",
    "color_pop_pick": "カラーポップ抽出",
    "wb_pick": "自動WB(灰点)",
    "clone": "クローンスタンプ",
    "retouch_brush": "部分レタッチ",
    "perspective": "台形/パース補正",
    "spotlight": "スポット",
    "crop": "切り抜き",
}

IMAGE_EXTENSIONS: frozenset[str] = frozenset({".png", ".jpg", ".jpeg", ".webp", ".bmp"})
