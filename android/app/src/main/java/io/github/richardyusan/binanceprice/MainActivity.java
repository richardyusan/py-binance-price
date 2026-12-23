package io.github.richardyusan.binanceprice;

import android.app.Activity;
import android.graphics.Insets;
import android.os.Build;
import android.os.Bundle;
import android.view.Gravity;
import android.view.WindowInsets;
import android.widget.FrameLayout;
import android.widget.ProgressBar;
import android.window.OnBackInvokedDispatcher;

/** The window. Its content and behavior come from the Python app, see {@link Gui}. */
public final class MainActivity extends Activity {
    private Gui gui;

    @Override
    protected void onCreate(Bundle state) {
        super.onCreate(state);
        FrameLayout content = new FrameLayout(this);
        content.setFocusableInTouchMode(true);  // so that no text field has the focus at the start
        if (Build.VERSION.SDK_INT >= 26) content.setDefaultFocusHighlightEnabled(false);
        if (Build.VERSION.SDK_INT >= 30) {
            // Since Android 15 windows reach behind the system bars; before, these insets are 0
            content.setOnApplyWindowInsetsListener((v, insets) -> {
                Insets i = insets.getInsets(WindowInsets.Type.systemBars() | WindowInsets.Type.displayCutout());
                v.setPadding(i.left, i.top, i.right, i.bottom);
                return WindowInsets.CONSUMED;
            });
        }
        if (Build.VERSION.SDK_INT >= 29) {
            getWindow().setNavigationBarContrastEnforced(false);
        }
        if (Build.VERSION.SDK_INT >= 33) {
            getOnBackInvokedDispatcher().registerOnBackInvokedCallback(
                    OnBackInvokedDispatcher.PRIORITY_DEFAULT, () -> gui.activityEvent("back"));
        }
        int wrap = FrameLayout.LayoutParams.WRAP_CONTENT;
        content.addView(new ProgressBar(this), new FrameLayout.LayoutParams(wrap, wrap, Gravity.CENTER));
        setContentView(content);
        gui = Gui.attach(this, content);
    }

    @Override
    protected void onResume() {
        super.onResume();
        gui.activityEvent("resume");
    }

    @Override
    protected void onPause() {
        gui.activityEvent("pause");
        super.onPause();
    }

    @Override
    protected void onStop() {
        gui.activityEvent("stop");
        super.onStop();
    }

    @Override
    protected void onDestroy() {
        gui.detach(this);
        super.onDestroy();
    }

    @Override
    @SuppressWarnings("deprecation")
    public void onBackPressed() {  // up to Android 12
        gui.activityEvent("back");
    }
}
