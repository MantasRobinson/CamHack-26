"""Print the primary screen's physical size, Windows scaling and suggested [browser] window bounds."""

import ctypes

user32 = ctypes.windll.user32
user32.SetProcessDPIAware()
w, h = user32.GetSystemMetrics(0), user32.GetSystemMetrics(1)
dpi = ctypes.windll.gdi32.GetDeviceCaps(user32.GetDC(0), 88)  # LOGPIXELSX
scale = dpi / 96
lw, lh = round(w / scale), round(h / scale)
print(f"physical {w}x{h}, scaling {scale:.0%}, logical {lw}x{lh}")
print(f"screen_logical = [{lw}, {lh}]")
print(f"window_size = [{lw // 2}, {round(lh * 0.6)}]")
print(f"window_a_pos = [0, 0]\nwindow_b_pos = [{lw // 2}, 0]")
