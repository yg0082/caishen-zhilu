#!/usr/bin/env python3
"""按安卓版 adaptive-icon 矢量原图重绘 Windows 图标。

来源: android-app/android/app/src/main/res/drawable/
  ic_launcher_background.xml  红底 #C0392B
  ic_launcher_foreground.xml  金色 K 线 #F7C948 + 白色上升箭头 (viewport 108x108)
输出: build/icon.png (512) + build/icon.ico (16..256 多尺寸)
"""
import os
from PIL import Image, ImageDraw

S = 2048            # 超采样画布
K = S / 108.0       # viewport -> 像素
RED = (0xC0, 0x39, 0x2B, 255)
GOLD = (0xF7, 0xC9, 0x48, 255)
WHITE = (255, 255, 255, 255)


def p(x, y):
    return (x * K, y * K)


def line(d, pts, fill, width):
    w = width * K
    d.line([p(x, y) for x, y in pts], fill=fill, width=round(w), joint="curve")
    r = w / 2
    for x, y in pts:  # 圆头/圆角
        cx, cy = p(x, y)
        d.ellipse([cx - r, cy - r, cx + r, cy + r], fill=fill)


img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
d = ImageDraw.Draw(img)
d.rounded_rectangle([0, 0, S - 1, S - 1], radius=round(20 * K), fill=RED)

# 金色 K 线: 竖线(影线) + 实体矩形
for (x, y1, y2, rx, ry, rw, rh) in [
    (32, 56, 90, 25, 66, 14, 16),
    (54, 44, 82, 47, 54, 14, 20),
    (76, 32, 70, 69, 42, 14, 22),
]:
    line(d, [(x, y1), (x, y2)], GOLD, 4)
    d.rectangle([p(rx, ry), p(rx + rw, ry + rh)], fill=GOLD)

# 白色上升箭头
line(d, [(20, 90), (46, 64), (60, 74), (88, 30)], WHITE, 5)
line(d, [(74, 30), (88, 30), (88, 44)], WHITE, 5)

here = os.path.dirname(os.path.abspath(__file__))
icon512 = img.resize((512, 512), Image.LANCZOS)
icon512.save(os.path.join(here, "icon.png"))
sizes = [(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)]
icon512.save(os.path.join(here, "icon.ico"), format="ICO", sizes=sizes)
print("wrote icon.png + icon.ico", sizes)
