package com.dimo.app;

import android.content.Context;
import android.graphics.Canvas;
import android.graphics.Color;
import android.graphics.Paint;
import android.graphics.Path;
import android.util.AttributeSet;
import android.view.View;

import java.text.SimpleDateFormat;
import java.util.ArrayList;
import java.util.Date;
import java.util.List;
import java.util.Locale;

/**
 * 折线图控件：支持多条线、Y 轴自动缩放、时间 X 轴、null 断线。
 * 数据点结构见 LinePoint。
 */
public class ChartView extends View {

    public static class Line {
        public String code;
        public String name;
        public int color;
        public boolean visible = true;
        public Line(String code, String name, int color) {
            this.code = code; this.name = name; this.color = color;
        }
    }

    public static class Pt {
        public long ts;          // epoch 秒
        public double[] vals;    // 与 lines 一一对应的值，NaN 表示缺失
        public Pt(long ts, double[] vals) { this.ts = ts; this.vals = vals; }
    }

    private final List<Line> lines = new ArrayList<Line>();
    private final List<Pt> pts = new ArrayList<Pt>();

    private final Paint pLine = new Paint(Paint.ANTI_ALIAS_FLAG);
    private final Paint pGrid = new Paint(Paint.ANTI_ALIAS_FLAG);
    private final Paint pText = new Paint(Paint.ANTI_ALIAS_FLAG);

    private float yMin = 0f, yMax = 1f;
    private boolean zeroBased = false;   // Y 轴是否强制从 0 起（功率图）
    private String emptyText = "数据不足，等待设备上报…";
    private String unit = "";
    private boolean kwDisplay = false;   // Y 刻度按 kW 显示（值/1000）

    private static final SimpleDateFormat HHMM = new SimpleDateFormat("HH:mm", Locale.CHINA);

    public ChartView(Context c) { super(c); init(); }
    public ChartView(Context c, AttributeSet a) { super(c, a); init(); }

    private void init() {
        pLine.setStyle(Paint.Style.STROKE);
        pLine.setStrokeWidth(dp(2));
        pLine.setStrokeJoin(Paint.Join.ROUND);
        pGrid.setStyle(Paint.Style.STROKE);
        pGrid.setStrokeWidth(1);
        pGrid.setColor(Color.parseColor("#243044"));
        pText.setColor(Color.parseColor("#8b96a8"));
        pText.setTextSize(dp(10));
    }

    private float dp(float v) {
        return v * getResources().getDisplayMetrics().density;
    }

    public void setLines(List<Line> ls) {
        lines.clear();
        lines.addAll(ls);
    }

    public void setPoints(List<Pt> ps) {
        pts.clear();
        if (ps != null) pts.addAll(ps);
        invalidate();
    }

    public void setZeroBased(boolean z) { zeroBased = z; }
    public void setUnit(String u) { unit = u; }
    public void setKwDisplay(boolean k) { kwDisplay = k; }
    public void setEmptyText(String t) { emptyText = t; }

    public void clear() { pts.clear(); invalidate(); }

    @Override
    protected void onDraw(Canvas c) {
        super.onDraw(c);
        int W = getWidth(), H = getHeight();
        if (W == 0 || H == 0) return;

        float padL = dp(46), padR = dp(10), padT = dp(12), padB = dp(24);
        float iw = W - padL - padR, ih = H - padT - padB;

        c.drawColor(Color.parseColor("#111827"));

        if (pts.size() < 2) {
            pText.setTextAlign(Paint.Align.CENTER);
            pText.setTextSize(dp(13));
            c.drawText(emptyText, W / 2f, H / 2f, pText);
            return;
        }

        long t0 = pts.get(0).ts, t1 = pts.get(pts.size() - 1).ts;
        if (t1 <= t0) t1 = t0 + 1;

        // ---- Y 轴范围 ----
        double lo = Double.MAX_VALUE, hi = -Double.MAX_VALUE;
        for (Pt p : pts) {
            for (int i = 0; i < lines.size() && i < p.vals.length; i++) {
                if (!lines.get(i).visible) continue;
                double v = p.vals[i];
                if (Double.isNaN(v)) continue;
                if (v < lo) lo = v;
                if (v > hi) hi = v;
            }
        }
        if (lo == Double.MAX_VALUE) { lo = 0; hi = 1; }
        if (zeroBased) lo = 0;
        if (hi <= lo) hi = lo + 1;
        double pad = (hi - lo) * 0.08;
        if (!zeroBased) lo -= pad;
        hi += pad;
        if (zeroBased) lo = 0;
        yMin = (float) lo; yMax = (float) hi;

        // ---- 网格 + Y 刻度 ----
        pText.setTextAlign(Paint.Align.RIGHT);
        pText.setTextSize(dp(10));
        int rows = 4;
        for (int i = 0; i <= rows; i++) {
            float y = padT + ih * i / rows;
            c.drawLine(padL, y, W - padR, y, pGrid);
            double val = yMax - (yMax - yMin) * i / rows;
            String lbl;
            if (kwDisplay) lbl = String.format(Locale.US, "%.1fkW", val / 1000.0);
            else lbl = fmt(val) + unit;
            c.drawText(lbl, padL - dp(4), y + dp(3), pText);
        }

        // ---- X 轴时间刻度 ----
        pText.setTextAlign(Paint.Align.CENTER);
        int nTicks = 5;
        for (int i = 0; i <= nTicks; i++) {
            long ts = t0 + (long) ((t1 - t0) * (i / (double) nTicks));
            float x = padL + iw * i / nTicks;
            c.drawText(HHMM.format(new Date(ts * 1000)), x, H - dp(6), pText);
        }

        // ---- 折线 ----
        for (int li = 0; li < lines.size(); li++) {
            Line ln = lines.get(li);
            if (!ln.visible) continue;
            pLine.setColor(ln.color);
            Path path = new Path();
            boolean started = false;
            for (Pt p : pts) {
                double v = li < p.vals.length ? p.vals[li] : Double.NaN;
                if (Double.isNaN(v)) { started = false; continue; }
                float x = padL + (float) ((p.ts - t0) / (double) (t1 - t0)) * iw;
                float y = padT + (float) ((yMax - v) / (yMax - yMin)) * ih;
                if (!started) { path.moveTo(x, y); started = true; }
                else path.lineTo(x, y);
            }
            c.drawPath(path, pLine);
        }
    }

    private String fmt(double v) {
        if (Math.abs(v - Math.round(v)) < 0.05) return String.valueOf(Math.round(v));
        return String.format(Locale.US, "%.1f", v);
    }
}
