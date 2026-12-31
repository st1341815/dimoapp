package com.dimo.app;

import android.content.Context;
import android.graphics.Canvas;
import android.graphics.Paint;
import android.graphics.RectF;
import android.view.MotionEvent;
import android.view.View;

/**
 * 圆形调温旋钮（仿原厂 App 的圆环进度条样式）。
 *
 * 样式对齐原 App：
 *   圆环起始 90°（12 点钟方向起算，顺时针）、扫过 254°；
 *   前景弧 + 圆形滑块用模式主色（制冷 #3590FF / 制热 #FFB268），
 *   背景环用对应浅色（#D1E8FF / #FFDECD）；
 *   中央大号温度数字 + °C，上方小字「出水温度 xx°C」。
 *
 * 交互：按住圆环拖动 → 按角度映射到 [min, max] 的整数温度，实时回调。
 */
public class KnobView extends View {

    public interface OnChangeListener {
        void onChanged(int value);
    }

    private int min = 7;
    private int max = 24;
    private int value = 16;

    private int mainColor = 0xFF3590FF;
    private int backColor = 0xFFD1E8FF;

    private String topText = "";
    private OnChangeListener listener;

    private static final float START_DEG = 90f;    // 12 点钟起算
    private static final float SWEEP_DEG = 254f;   // 与原始插件 startDegree=90 / andDegree=344 一致

    private final Paint arcPaint = new Paint(Paint.ANTI_ALIAS_FLAG);
    private final Paint thumbPaint = new Paint(Paint.ANTI_ALIAS_FLAG);
    private final Paint numPaint = new Paint(Paint.ANTI_ALIAS_FLAG);
    private final Paint unitPaint = new Paint(Paint.ANTI_ALIAS_FLAG);
    private final Paint topPaint = new Paint(Paint.ANTI_ALIAS_FLAG);

    private float cx, cy, radius, strokeW, thumbR;

    public KnobView(Context c) {
        super(c);
        init();
    }

    private void init() {
        strokeW = dp(14);
        thumbR = dp(13);
        arcPaint.setStyle(Paint.Style.STROKE);
        arcPaint.setStrokeCap(Paint.Cap.ROUND);
        arcPaint.setStrokeWidth(strokeW);

        numPaint.setTextAlign(Paint.Align.LEFT);
        numPaint.setFakeBoldText(true);
        unitPaint.setTextAlign(Paint.Align.LEFT);
        topPaint.setTextAlign(Paint.Align.CENTER);
    }

    public void setRange(int lo, int hi) {
        min = lo;
        max = Math.max(hi, lo + 1);
        invalidate();
    }

    public void setValue(int v) {
        value = clamp(v);
        invalidate();
    }

    public int getValue() { return value; }

    public void setColors(int main, int back) {
        mainColor = main;
        backColor = back;
        invalidate();
    }

    public void setTopText(String t) {
        topText = t == null ? "" : t;
        invalidate();
    }

    public void setOnChangeListener(OnChangeListener l) { listener = l; }

    private int clamp(int v) {
        return v < min ? min : (v > max ? max : v);
    }

    private float dp(float v) {
        return v * getResources().getDisplayMetrics().density;
    }

    private float sp(float v) {
        return v * getResources().getDisplayMetrics().scaledDensity;
    }

    @Override
    protected void onDraw(Canvas c) {
        int w = getWidth(), h = getHeight();
        cx = w / 2f;
        cy = h / 2f;
        radius = Math.min(w, h) / 2f - strokeW / 2f - thumbR;

        RectF rect = new RectF(cx - radius, cy - radius, cx + radius, cy + radius);
        float androidStart = START_DEG - 90f;   // Android 的 0° 在 3 点钟方向

        // 背景环
        arcPaint.setColor(backColor);
        c.drawArc(rect, androidStart, SWEEP_DEG, false, arcPaint);

        // 前景弧
        float f = (value - min) / (float) (max - min);
        arcPaint.setColor(mainColor);
        c.drawArc(rect, androidStart, SWEEP_DEG * f, false, arcPaint);

        // 滑块
        double rad = Math.toRadians(androidStart + SWEEP_DEG * f);
        float tx = cx + (float) Math.cos(rad) * radius;
        float ty = cy + (float) Math.sin(rad) * radius;
        thumbPaint.setStyle(Paint.Style.FILL);
        thumbPaint.setColor(0xFFFFFFFF);
        c.drawCircle(tx, ty, thumbR + dp(3), thumbPaint);
        thumbPaint.setColor(mainColor);
        c.drawCircle(tx, ty, thumbR, thumbPaint);

        // 上方小字
        if (!topText.isEmpty()) {
            topPaint.setColor(mainColor);
            topPaint.setTextSize(sp(13));
            c.drawText(topText, cx, cy - radius * 0.42f, topPaint);
        }

        // 中央温度
        String num = String.valueOf(value);
        numPaint.setColor(mainColor);
        numPaint.setTextSize(sp(52));
        unitPaint.setColor(mainColor);
        unitPaint.setTextSize(sp(18));

        float numW = numPaint.measureText(num);
        float unitW = unitPaint.measureText("°C");
        float startX = cx - (numW + unitW + dp(2)) / 2f;
        Paint.FontMetrics fm = numPaint.getFontMetrics();
        float baseY = cy - (fm.ascent + fm.descent) / 2f;

        c.drawText(num, startX, baseY, numPaint);
        c.drawText("°C", startX + numW + dp(2), baseY - dp(2), unitPaint);
    }

    @Override
    public boolean onTouchEvent(MotionEvent e) {
        switch (e.getActionMasked()) {
            case MotionEvent.ACTION_DOWN:
            case MotionEvent.ACTION_MOVE:
                pickByTouch(e.getX(), e.getY());
                return true;
            case MotionEvent.ACTION_UP:
            case MotionEvent.ACTION_CANCEL:
                return true;
        }
        return super.onTouchEvent(e);
    }

    private void pickByTouch(float x, float y) {
        float dx = x - cx;
        float dy = y - cy;
        if (dx == 0 && dy == 0) return;
        double ang = Math.toDegrees(Math.atan2(dy, dx));       // Android 角度
        double off = (ang - (START_DEG - 90f) + 360.0) % 360.0; // 相对起点的偏移
        if (off > SWEEP_DEG) {
            // 落在缺口里：贴近哪一端就吸附到哪一端
            off = (off > SWEEP_DEG + (360.0 - SWEEP_DEG) / 2.0) ? 0 : SWEEP_DEG;
        }
        float f = (float) (off / SWEEP_DEG);
        int v = clamp(min + Math.round(f * (max - min)));
        if (v != value) {
            value = v;
            invalidate();
            if (listener != null) listener.onChanged(value);
        }
    }
}
