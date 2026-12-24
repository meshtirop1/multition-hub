"""
High-resolution (300 DPI) publication-grade sample scientific figures generator.

Produces crisp, anti-aliased (2x supersampled) biomedical charts embedded directly
inside the downloadable Multition Unified Author Manuscript Template (.docx) so authors
have real visual examples of figure resolution, dual SI/conventional axis labeling,
confidence ribbons, panel markers, and caption placement.
"""

from __future__ import annotations

import io
import math
import os
from functools import lru_cache

import reportlab
from PIL import Image, ImageDraw, ImageFont


@lru_cache(maxsize=16)
def _load_font(size: int, bold: bool = False, italic: bool = False) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    """Load bundled ReportLab Vera TrueType fonts reliably across Windows and Linux."""
    rl_fonts_dir = os.path.join(os.path.dirname(reportlab.__file__), 'fonts')
    if bold and italic:
        candidates = [
            os.path.join(rl_fonts_dir, 'VeraBI.ttf'),
            r'C:\Windows\Fonts\arialbi.ttf',
            '/usr/share/fonts/truetype/dejavu/DejaVuSans-BoldOblique.ttf',
        ]
    elif bold:
        candidates = [
            os.path.join(rl_fonts_dir, 'VeraBd.ttf'),
            r'C:\Windows\Fonts\arialbd.ttf',
            '/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf',
        ]
    elif italic:
        candidates = [
            os.path.join(rl_fonts_dir, 'VeraIt.ttf'),
            r'C:\Windows\Fonts\ariali.ttf',
            '/usr/share/fonts/truetype/dejavu/DejaVuSans-Oblique.ttf',
        ]
    else:
        candidates = [
            os.path.join(rl_fonts_dir, 'Vera.ttf'),
            r'C:\Windows\Fonts\arial.ttf',
            '/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf',
        ]
    for path in candidates:
        if os.path.exists(path):
            try:
                return ImageFont.truetype(path, size=size)
            except Exception:
                continue
    return ImageFont.load_default()


def _draw_rotated_text(base_img: Image.Image, text: str, center_xy: tuple[int, int], font, fill, angle: int = 90) -> None:
    """Render crisp rotated axis label onto an RGBA canvas."""
    dummy = Image.new('RGBA', (10, 10), (0, 0, 0, 0))
    d = ImageDraw.Draw(dummy)
    bbox = d.textbbox((0, 0), text, font=font)
    tw, th = bbox[2] - bbox[0] + 16, bbox[3] - bbox[1] + 16
    txt_img = Image.new('RGBA', (tw, th), (0, 0, 0, 0))
    td = ImageDraw.Draw(txt_img)
    td.text((8 - bbox[0], 8 - bbox[1]), text, font=font, fill=fill)
    rot = txt_img.rotate(angle, expand=True, resample=Image.Resampling.BICUBIC)
    rx, ry = int(center_xy[0] - rot.width / 2), int(center_xy[1] - rot.height / 2)
    base_img.alpha_composite(rot, (rx, ry))


def _draw_dashed_line(draw: ImageDraw.ImageDraw, pts: list[tuple[float, float]], fill, width: int = 4, dash: int = 18, gap: int = 12) -> None:
    """Draw a smooth dashed polyline across a sequence of (x, y) coordinates."""
    if len(pts) < 2:
        return
    draw_on = True
    rem = float(dash)
    for i in range(len(pts) - 1):
        x0, y0 = pts[i]
        x1, y1 = pts[i + 1]
        dx, dy = x1 - x0, y1 - y0
        seg_len = math.hypot(dx, dy)
        if seg_len <= 1e-6:
            continue
        ux, uy = dx / seg_len, dy / seg_len
        pos = 0.0
        while pos < seg_len:
            step = min(rem, seg_len - pos)
            sx, sy = x0 + ux * pos, y0 + uy * pos
            ex, ey = x0 + ux * (pos + step), y0 + uy * (pos + step)
            if draw_on:
                draw.line([(sx, sy), (ex, ey)], fill=fill, width=width)
            pos += step
            rem -= step
            if rem <= 1e-6:
                draw_on = not draw_on
                rem = float(dash if draw_on else gap)


def _catmull_rom_chain(points: list[tuple[float, float]], steps_per_seg: int = 14) -> list[tuple[float, float]]:
    """Smoothly interpolate a scientific curve through control points."""
    if len(points) < 3:
        return points
    ext = [points[0]] + list(points) + [points[-1]]
    out: list[tuple[float, float]] = []
    for i in range(1, len(ext) - 2):
        p0, p1, p2, p3 = ext[i - 1], ext[i], ext[i + 1], ext[i + 2]
        for s in range(steps_per_seg):
            t = s / float(steps_per_seg)
            t2, t3 = t * t, t * t * t
            x = 0.5 * (
                (2 * p1[0])
                + (-p0[0] + p2[0]) * t
                + (2 * p0[0] - 5 * p1[0] + 4 * p2[0] - p3[0]) * t2
                + (-p0[0] + 3 * p1[0] - 3 * p2[0] + p3[0]) * t3
            )
            y = 0.5 * (
                (2 * p1[1])
                + (-p0[1] + p2[1]) * t
                + (2 * p0[1] - 5 * p1[1] + 4 * p2[1] - p3[1]) * t2
                + (-p0[1] + 3 * p1[1] - 3 * p2[1] + p3[1]) * t3
            )
            out.append((x, y))
    out.append(points[-1])
    return out


@lru_cache(maxsize=2)
def generate_sample_figure_1_png() -> bytes:
    """
    Generate Figure 1 (1800x960 px, 300 DPI):
    Two-panel clinical AI validation figure:
      (a) ROC Discrimination Curves with 95% confidence band
      (b) 10-Bin Probability Calibration Reliability Diagram with density histogram
    """
    # Render at 2x supersampled resolution (3600 x 1920) then LANCZOS downsample to 1800 x 960
    W, H = 3600, 1920
    img = Image.new('RGBA', (W, H), (255, 255, 255, 255))
    draw = ImageDraw.Draw(img)

    navy = (16, 45, 67, 255)
    teal = (21, 154, 156, 255)
    amber = (217, 119, 6, 255)
    slate = (51, 65, 85, 255)
    muted = (100, 116, 139, 255)
    grid_c = (226, 232, 240, 255)
    frame_bg = (248, 250, 252, 255)

    f_panel = _load_font(48, bold=True)
    f_title = _load_font(42, bold=True)
    f_axis = _load_font(36, bold=True)
    f_tick = _load_font(32, bold=False)
    f_legend = _load_font(30, bold=False)
    f_badge = _load_font(31, bold=True)

    # Outer clean journal figure border
    draw.rectangle([16, 16, W - 16, H - 16], outline=(203, 213, 225, 255), width=4)

    # =========================================================================
    # PANEL (a): ROC Curves (Left Half)
    # =========================================================================
    ax1_l, ax1_t, ax1_r, ax1_b = 290, 220, 1700, 1620
    draw.rectangle([ax1_l, ax1_t, ax1_r, ax1_b], fill=frame_bg)

    draw.text((130, 88), '(a)', font=f_panel, fill=navy)
    draw.text((230, 94), 'ROC Discrimination Across Validation Cohorts', font=f_title, fill=navy)

    def m1(x: float, y: float) -> tuple[float, float]:
        return (ax1_l + x * (ax1_r - ax1_l), ax1_b - y * (ax1_b - ax1_t))

    # Grid and ticks
    for k in range(6):
        v = k * 0.2
        gx, gy = m1(v, v)
        draw.line([(gx, ax1_t), (gx, ax1_b)], fill=grid_c, width=3)
        draw.line([(ax1_l, gy), (ax1_r, gy)], fill=grid_c, width=3)
        # X tick labels
        draw.line([(gx, ax1_b), (gx, ax1_b + 14)], fill=slate, width=4)
        lbl = f'{v:.1f}'
        tb = draw.textbbox((0, 0), lbl, font=f_tick)
        draw.text((gx - (tb[2] - tb[0]) / 2, ax1_b + 24), lbl, font=f_tick, fill=slate)
        # Y tick labels
        draw.line([(ax1_l - 14, gy), (ax1_l, gy)], fill=slate, width=4)
        draw.text((ax1_l - (tb[2] - tb[0]) - 28, gy - (tb[3] - tb[1]) / 2 - 4), lbl, font=f_tick, fill=slate)

    # Chance reference line
    _draw_dashed_line(draw, [m1(0.0, 0.0), m1(1.0, 1.0)], fill=(148, 163, 184, 255), width=5, dash=22, gap=14)

    # Smooth ROC curves (FPR -> TPR = 1 - (1 - FPR)^alpha)
    xs = [i / 80.0 for i in range(81)]
    roc_internal = [m1(x, 1.0 - (1.0 - x) ** 10.6) for x in xs]
    roc_int_hi = [m1(x, min(1.0, 1.0 - (1.0 - x) ** 13.5)) for x in xs]
    roc_int_lo = [m1(x, max(0.0, 1.0 - (1.0 - x) ** 8.2)) for x in xs]
    roc_external = [m1(x, 1.0 - (1.0 - x) ** 7.8) for x in xs]
    roc_baseline = [m1(x, 1.0 - (1.0 - x) ** 3.8) for x in xs]

    # Shaded 95% CI ribbon on primary model
    overlay = Image.new('RGBA', (W, H), (0, 0, 0, 0))
    od = ImageDraw.Draw(overlay)
    od.polygon(roc_int_hi + list(reversed(roc_int_lo)), fill=(21, 154, 156, 46))
    img.alpha_composite(overlay)
    draw = ImageDraw.Draw(img)

    # Draw ROC curves
    draw.line(roc_internal, fill=navy, width=10, joint='curve')
    draw.line(roc_external, fill=teal, width=9, joint='curve')
    _draw_dashed_line(draw, roc_baseline, fill=amber, width=7, dash=24, gap=14)

    # Axes spines
    draw.rectangle([ax1_l, ax1_t, ax1_r, ax1_b], outline=slate, width=5)

    # Axis Labels
    xl1 = 'False Positive Rate (1 - Specificity)'
    xb1 = draw.textbbox((0, 0), xl1, font=f_axis)
    draw.text(((ax1_l + ax1_r) / 2 - (xb1[2] - xb1[0]) / 2, ax1_b + 96), xl1, font=f_axis, fill=navy)
    _draw_rotated_text(img, 'True Positive Rate (Sensitivity)', (120, (ax1_t + ax1_b) // 2), f_axis, navy, angle=90)
    draw = ImageDraw.Draw(img)

    # Legend Box (lower right of Panel a)
    lg_l, lg_t, lg_r, lg_b = 760, 1210, 1665, 1580
    draw.rectangle([lg_l, lg_t, lg_r, lg_b], fill=(255, 255, 255, 245), outline=(203, 213, 225, 255), width=4)
    legend_rows = [
        (navy, 'solid', 'Internal Subject-Level Split (AUROC 0.914)'),
        (teal, 'solid', 'External Clinical Cohort (AUROC 0.887)'),
        (amber, 'dashed', 'Baseline Logistic Model (AUROC 0.792)'),
        ((148, 163, 184, 255), 'dashed', 'Random Classifier (AUROC 0.500)'),
    ]
    for idx, (col, style, text) in enumerate(legend_rows):
        ly = lg_t + 46 + idx * 82
        if style == 'solid':
            draw.line([(lg_l + 28, ly), (lg_l + 104, ly)], fill=col, width=9)
        else:
            _draw_dashed_line(draw, [(lg_l + 28, ly), (lg_l + 104, ly)], fill=col, width=7, dash=18, gap=10)
        draw.text((lg_l + 124, ly - 20), text, font=f_legend, fill=slate)

    # =========================================================================
    # PANEL (b): Calibration Reliability Diagram (Right Half)
    # =========================================================================
    ax2_l, ax2_t, ax2_r, ax2_b = 2050, 220, 3460, 1620
    draw.rectangle([ax2_l, ax2_t, ax2_r, ax2_b], fill=frame_bg)

    draw.text((1890, 88), '(b)', font=f_panel, fill=navy)
    draw.text((1990, 94), 'Probability Calibration Audit (10-Bin ECE)', font=f_title, fill=navy)

    def m2(x: float, y: float) -> tuple[float, float]:
        return (ax2_l + x * (ax2_r - ax2_l), ax2_b - y * (ax2_b - ax2_t))

    for k in range(6):
        v = k * 0.2
        gx, gy = m2(v, v)
        draw.line([(gx, ax2_t), (gx, ax2_b)], fill=grid_c, width=3)
        draw.line([(ax2_l, gy), (ax2_r, gy)], fill=grid_c, width=3)
        draw.line([(gx, ax2_b), (gx, ax2_b + 14)], fill=slate, width=4)
        lbl = f'{v:.1f}'
        tb = draw.textbbox((0, 0), lbl, font=f_tick)
        draw.text((gx - (tb[2] - tb[0]) / 2, ax2_b + 24), lbl, font=f_tick, fill=slate)
        draw.line([(ax2_l - 14, gy), (ax2_l, gy)], fill=slate, width=4)
        draw.text((ax2_l - (tb[2] - tb[0]) - 28, gy - (tb[3] - tb[1]) / 2 - 4), lbl, font=f_tick, fill=slate)

    # Subtle bottom prediction density histogram bars
    densities = [0.16, 0.13, 0.09, 0.07, 0.06, 0.06, 0.08, 0.10, 0.12, 0.15]
    overlay2 = Image.new('RGBA', (W, H), (0, 0, 0, 0))
    od2 = ImageDraw.Draw(overlay2)
    for b_idx, d_val in enumerate(densities):
        bx0, by0 = m2(b_idx * 0.1 + 0.012, 0.0)
        bx1, by1 = m2((b_idx + 1) * 0.1 - 0.012, d_val * 1.15)
        od2.rectangle([bx0, by1, bx1, by0], fill=(16, 45, 67, 36), outline=(16, 45, 67, 75), width=2)
    img.alpha_composite(overlay2)
    draw = ImageDraw.Draw(img)

    # Ideal 45-degree calibration line
    _draw_dashed_line(draw, [m2(0.0, 0.0), m2(1.0, 1.0)], fill=(100, 116, 139, 255), width=5, dash=20, gap=12)

    # Empirical calibration points + 95% CI error bars
    cal_bins = [
        (0.05, 0.04, 0.025),
        (0.15, 0.13, 0.032),
        (0.25, 0.27, 0.038),
        (0.35, 0.34, 0.041),
        (0.45, 0.48, 0.045),
        (0.55, 0.53, 0.044),
        (0.65, 0.67, 0.040),
        (0.75, 0.72, 0.036),
        (0.85, 0.87, 0.030),
        (0.95, 0.94, 0.022),
    ]
    cal_pts = [m2(px, py) for px, py, _ in cal_bins]
    draw.line(cal_pts, fill=teal, width=9)
    for px, py, err in cal_bins:
        cx, cy = m2(px, py)
        _, ey_hi = m2(px, min(1.0, py + err))
        _, ey_lo = m2(px, max(0.0, py - err))
        draw.line([(cx, ey_hi), (cx, ey_lo)], fill=navy, width=5)
        draw.line([(cx - 12, ey_hi), (cx + 12, ey_hi)], fill=navy, width=4)
        draw.line([(cx - 12, ey_lo), (cx + 12, ey_lo)], fill=navy, width=4)
        r = 16
        draw.ellipse([cx - r, cy - r, cx + r, cy + r], fill=teal, outline=navy, width=5)

    draw.rectangle([ax2_l, ax2_t, ax2_r, ax2_b], outline=slate, width=5)

    # Metric callout box (upper left of Panel b)
    mb_l, mb_t, mb_r, mb_b = 2110, 275, 2860, 500
    draw.rectangle([mb_l, mb_t, mb_r, mb_b], fill=(255, 255, 255, 248), outline=teal, width=5)
    draw.rectangle([mb_l, mb_t, mb_l + 18, mb_b], fill=teal)
    draw.text((mb_l + 42, mb_t + 26), 'Calibration Audit Summary', font=f_badge, fill=navy)
    draw.text((mb_l + 42, mb_t + 84), 'Expected Calibration Error (ECE): 0.031', font=f_legend, fill=slate)
    draw.text((mb_l + 42, mb_t + 136), 'Brier Score: 0.084   |   Slope: 0.98', font=f_legend, fill=muted)

    xl2 = 'Mean Predicted Probability'
    xb2 = draw.textbbox((0, 0), xl2, font=f_axis)
    draw.text(((ax2_l + ax2_r) / 2 - (xb2[2] - xb2[0]) / 2, ax2_b + 96), xl2, font=f_axis, fill=navy)
    _draw_rotated_text(img, 'Observed Event Fraction', (1880, (ax2_t + ax2_b) // 2), f_axis, navy, angle=90)

    final_img = img.convert('RGB').resize((1800, 960), resample=Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    final_img.save(buf, format='PNG', dpi=(300, 300), optimize=True)
    return buf.getvalue()


@lru_cache(maxsize=2)
def generate_sample_figure_2_png() -> bytes:
    """
    Generate Figure 2 (1800x920 px, 300 DPI):
    24-Hour Ambulatory Continuous Glucose Monitoring (CGM) Trajectory with Time-in-Range
    shaded target zone, IQR confidence ribbon, meal event markers, and dual SI (mmol/L)
    and conventional (mg/dL) Y-axes.
    """
    W, H = 3600, 1840
    img = Image.new('RGBA', (W, H), (255, 255, 255, 255))
    draw = ImageDraw.Draw(img)

    navy = (16, 45, 67, 255)
    teal = (15, 118, 110, 255)
    amber = (217, 119, 6, 255)
    crimson = (185, 28, 28, 255)
    slate = (51, 65, 85, 255)
    muted = (100, 116, 139, 255)
    grid_c = (226, 232, 240, 255)

    f_title = _load_font(44, bold=True)
    f_sub = _load_font(31, italic=True)
    f_axis = _load_font(36, bold=True)
    f_tick = _load_font(32, bold=False)
    f_note = _load_font(29, bold=True)
    f_legend = _load_font(30, bold=False)

    draw.rectangle([16, 16, W - 16, H - 16], outline=(203, 213, 225, 255), width=4)
    draw.text((260, 74), '24-Hour Ambulatory Glycemic Profile (CGM) with Time-in-Range Target Band', font=f_title, fill=navy)
    draw.text((260, 134), 'Cohort Mean Trajectory +/- Interquartile Range (IQR)  |  Dual SI (mmol/L) and Conventional (mg/dL) Scaling', font=f_sub, fill=muted)

    ax_l, ax_t, ax_r, ax_b = 280, 230, 3260, 1520
    draw.rectangle([ax_l, ax_t, ax_r, ax_b], fill=(248, 250, 252, 255))

    y_min, y_max = 2.0, 14.0

    def mp(hr: float, mmol: float) -> tuple[float, float]:
        x = ax_l + (hr / 24.0) * (ax_r - ax_l)
        y = ax_b - ((mmol - y_min) / (y_max - y_min)) * (ax_b - ax_t)
        return (x, y)

    # Shaded Target Time-in-Range (3.9 to 10.0 mmol/L) band
    _, y_tir_hi = mp(0, 10.0)
    _, y_tir_lo = mp(0, 3.9)
    overlay = Image.new('RGBA', (W, H), (0, 0, 0, 0))
    od = ImageDraw.Draw(overlay)
    od.rectangle([ax_l, y_tir_hi, ax_r, y_tir_lo], fill=(16, 185, 129, 34))

    # Grid lines (X every 3 hours, Y every 2 mmol/L)
    for hr in range(0, 25, 3):
        gx, _ = mp(hr, y_min)
        draw.line([(gx, ax_t), (gx, ax_b)], fill=grid_c, width=3)
        draw.line([(gx, ax_b), (gx, ax_b + 14)], fill=slate, width=4)
        lbl = f'{hr:02d}:00'
        tb = draw.textbbox((0, 0), lbl, font=f_tick)
        draw.text((gx - (tb[2] - tb[0]) / 2, ax_b + 24), lbl, font=f_tick, fill=slate)

    for mmol in range(2, 15, 2):
        _, gy = mp(0, float(mmol))
        draw.line([(ax_l, gy), (ax_r, gy)], fill=grid_c, width=3)
        # Left SI ticks (mmol/L)
        draw.line([(ax_l - 14, gy), (ax_l, gy)], fill=slate, width=4)
        l_lbl = f'{mmol:.1f}'
        lb = draw.textbbox((0, 0), l_lbl, font=f_tick)
        draw.text((ax_l - (lb[2] - lb[0]) - 28, gy - (lb[3] - lb[1]) / 2 - 4), l_lbl, font=f_tick, fill=slate)
        # Right conventional ticks (mg/dL)
        draw.line([(ax_r, gy), (ax_r + 14, gy)], fill=slate, width=4)
        r_lbl = f'{int(round(mmol * 18.018))}'
        rb = draw.textbbox((0, 0), r_lbl, font=f_tick)
        draw.text((ax_r + 26, gy - (rb[3] - rb[1]) / 2 - 4), r_lbl, font=f_tick, fill=muted)

    # Glycemic control curve points (hour, mean mmol/L, half_iqr mmol/L)
    raw_profile = [
        (0.0, 6.2, 0.9),
        (2.0, 5.6, 0.8),
        (4.0, 5.1, 0.9),
        (6.0, 5.7, 0.8),
        (7.5, 6.1, 0.9),   # Breakfast
        (9.0, 9.6, 1.3),
        (10.5, 8.2, 1.1),
        (12.0, 6.7, 0.9),
        (13.0, 6.5, 0.9),  # Lunch
        (14.5, 10.6, 1.4),
        (16.0, 8.4, 1.1),
        (17.5, 6.9, 0.9),
        (19.0, 6.6, 0.9),  # Dinner
        (20.5, 10.2, 1.3),
        (22.0, 8.0, 1.0),
        (24.0, 6.4, 0.9),
    ]
    mean_pts = _catmull_rom_chain([mp(h, m) for h, m, _ in raw_profile], steps_per_seg=12)
    hi_pts = _catmull_rom_chain([mp(h, min(y_max - 0.1, m + iq)) for h, m, iq in raw_profile], steps_per_seg=12)
    lo_pts = _catmull_rom_chain([mp(h, max(y_min + 0.1, m - iq)) for h, m, iq in raw_profile], steps_per_seg=12)

    od.polygon(hi_pts + list(reversed(lo_pts)), fill=(21, 154, 156, 58))
    img.alpha_composite(overlay)
    draw = ImageDraw.Draw(img)

    # Clinical threshold lines
    _draw_dashed_line(draw, [mp(0, 10.0), mp(24, 10.0)], fill=amber, width=5, dash=22, gap=14)
    _draw_dashed_line(draw, [mp(0, 3.9), mp(24, 3.9)], fill=crimson, width=5, dash=22, gap=14)
    draw.text((ax_l + 28, y_tir_hi - 46), 'Hyperglycemia Threshold: 10.0 mmol/L (180 mg/dL)', font=f_note, fill=amber)
    draw.text((ax_l + 28, y_tir_lo + 14), 'Hypoglycemia Threshold: 3.9 mmol/L (70 mg/dL)', font=f_note, fill=crimson)
    draw.text((ax_l + 28, y_tir_hi + 22), 'Target Time-in-Range (TIR: 3.9 - 10.0 mmol/L)', font=f_note, fill=teal)

    # Meal markers
    for m_hr, m_val, m_label in [(7.5, 6.1, 'Breakfast'), (13.0, 6.5, 'Lunch'), (19.0, 6.6, 'Dinner')]:
        mx, my = mp(m_hr, m_val)
        _draw_dashed_line(draw, [(mx, my + 24), (mx, ax_b)], fill=(148, 163, 184, 255), width=3, dash=10, gap=10)
        d = 16
        draw.polygon([(mx, my - d), (mx + d, my), (mx, my + d), (mx - d, my)], fill=amber, outline=navy, width=4)
        mb = draw.textbbox((0, 0), m_label, font=f_note)
        draw.text((mx - (mb[2] - mb[0]) / 2, ax_b - 52), m_label, font=f_note, fill=slate)

    # Mean trajectory curve
    draw.line(mean_pts, fill=navy, width=10, joint='curve')
    draw.rectangle([ax_l, ax_t, ax_r, ax_b], outline=slate, width=5)

    # Top-right clinical KPI card
    kp_l, kp_t, kp_r, kp_b = 2160, 260, 3220, 420
    draw.rectangle([kp_l, kp_t, kp_r, kp_b], fill=(255, 255, 255, 246), outline=navy, width=4)
    draw.rectangle([kp_l, kp_t, kp_l + 18, kp_b], fill=teal)
    draw.text((kp_l + 40, kp_t + 24), 'Glycemic Summary  (n = 412 Patients, 14-Day CGM)', font=f_note, fill=navy)
    draw.text((kp_l + 40, kp_t + 84), 'TIR: 78.4%   |   TAR: 17.2%   |   TBR: 4.4%   |   CV: 24.1%', font=f_legend, fill=slate)

    # Axis titles
    xl = 'Time of Day (24-Hour Clock)'
    xb = draw.textbbox((0, 0), xl, font=f_axis)
    draw.text(((ax_l + ax_r) / 2 - (xb[2] - xb[0]) / 2, ax_b + 104), xl, font=f_axis, fill=navy)
    _draw_rotated_text(img, 'Interstitial Glucose (mmol/L, SI)', (108, (ax_t + ax_b) // 2), f_axis, navy, angle=90)
    _draw_rotated_text(img, 'Glucose (mg/dL)', (3480, (ax_t + ax_b) // 2), f_axis, muted, angle=270)

    final_img = img.convert('RGB').resize((1800, 920), resample=Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    final_img.save(buf, format='PNG', dpi=(300, 300), optimize=True)
    return buf.getvalue()
