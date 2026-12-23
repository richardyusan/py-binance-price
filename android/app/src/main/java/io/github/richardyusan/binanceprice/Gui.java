package io.github.richardyusan.binanceprice;

import android.content.ActivityNotFoundException;
import android.content.ClipData;
import android.content.ClipboardManager;
import android.content.Context;
import android.content.Intent;
import android.graphics.Bitmap;
import android.graphics.Typeface;
import android.net.Uri;
import android.os.Build;
import android.os.Handler;
import android.os.Looper;
import android.os.ParcelFileDescriptor;
import android.text.Editable;
import android.text.InputType;
import android.text.TextWatcher;
import android.util.Log;
import android.view.Gravity;
import android.view.MotionEvent;
import android.view.View;
import android.view.ViewGroup;
import android.view.WindowManager;
import android.view.inputmethod.EditorInfo;
import android.view.inputmethod.InputMethodManager;
import android.widget.EditText;
import android.widget.FrameLayout;
import android.widget.ImageView;
import android.widget.LinearLayout;
import android.widget.TextView;
import android.widget.Toast;

import androidx.core.widget.NestedScrollView;
import androidx.swiperefreshlayout.widget.SwipeRefreshLayout;

import com.chaquo.python.Python;
import com.chaquo.python.android.AndroidPlatform;

import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

import java.io.IOException;
import java.io.OutputStream;
import java.nio.ByteBuffer;
import java.nio.charset.StandardCharsets;
import java.util.HashMap;
import java.util.Map;
import java.util.concurrent.Callable;
import java.util.concurrent.ExecutionException;
import java.util.concurrent.FutureTask;
import java.util.concurrent.LinkedBlockingQueue;

/**
 * Runs the Python app and does what the Termux:GUI plugin does for the Termux version: the same
 * messages (only those that the app uses), but inside this process.
 *
 * <p>The app has its own thread. The public methods are called from there and never wait for more
 * than the UI thread; the UI thread never waits for the app. One Gui is one run of the app: it
 * survives when Android recreates the activity, and ends when the activity is finished.
 */
public final class Gui {
    private static final String TAG = "BinancePrice";
    private static final byte[] END = new byte[0];

    private static final class Frame {
        final int w, h;
        final byte[] rgba;

        Frame(int w, int h, byte[] rgba) {
            this.w = w;
            this.h = h;
            this.rgba = rgba;
        }
    }

    // UI thread only
    private static Gui current;
    private final Map<Integer, View> views = new HashMap<>();
    private MainActivity activity;
    private ViewGroup content;
    private boolean ended;

    private final Context context;
    private final Thread thread;
    private final Handler ui = new Handler(Looper.getMainLooper());
    private final LinkedBlockingQueue<byte[]> events = new LinkedBlockingQueue<>();
    private final Map<Integer, Frame> frames = new HashMap<>();  // guarded by itself
    private int lastId;  // app thread only

    // ------------------------------------------------------------------
    // Life of the app and its window
    // ------------------------------------------------------------------
    static Gui attach(MainActivity activity, ViewGroup content) {
        if (current == null || current.ended) {
            current = new Gui(activity.getApplicationContext(), current);
            current.thread.start();
        }
        current.activity = activity;
        current.content = content;
        return current;
    }

    private Gui(Context context, Gui previous) {
        this.context = context;
        Thread before = previous == null ? null : previous.thread;
        thread = new Thread(null, () -> run(before), "python-app", 8 << 20);
    }

    private void run(Thread before) {
        try {
            if (before != null) before.join(10_000);  // it may still be saving the settings
            if (!Python.isStarted()) Python.start(new AndroidPlatform(context));
            Python.getInstance().getModule("android_main").callAttr("main", this);
        } catch (Throwable e) {
            Log.e(TAG, "The app has stopped", e);
        }
        events.add(END);
        ui.post(this::finish);
    }

    private void finish() {
        ended = true;
        if (activity != null) activity.finish();
    }

    void detach(MainActivity old) {
        if (activity != old) return;
        boolean finishing = old.isFinishing();
        activityEvent("destroy", "finishing", finishing);
        if (finishing) ended = true;
        activity = null;
        content = null;
        views.clear();
    }

    // ------------------------------------------------------------------
    // Events for the app
    // ------------------------------------------------------------------
    void activityEvent(String type, Object... values) {
        try {
            JSONObject value = new JSONObject().put("aid", 0);
            for (int i = 0; i < values.length; i += 2) value.put((String) values[i], values[i + 1]);
            events.add(new JSONObject().put("type", type).put("value", value).toString()
                    .getBytes(StandardCharsets.UTF_8));
        } catch (JSONException e) {
            throw new IllegalArgumentException(e);
        }
    }

    private void viewEvent(String type, View v, Object... values) {
        Object[] all = new Object[values.length + 2];
        all[0] = "id";
        all[1] = v.getId();
        System.arraycopy(values, 0, all, 2, values.length);
        activityEvent(type, all);
    }

    /** From now on events are written to this socket: 4 bytes length, then JSON. */
    public void connect(int fd) throws IOException {
        ParcelFileDescriptor socket = ParcelFileDescriptor.fromFd(fd);  // a duplicate
        Thread writer = new Thread(() -> {
            try (OutputStream out = new ParcelFileDescriptor.AutoCloseOutputStream(socket)) {
                for (byte[] msg = events.take(); msg != END; msg = events.take()) {
                    out.write(ByteBuffer.allocate(4 + msg.length).putInt(msg.length).put(msg).array());
                }
            } catch (IOException | InterruptedException e) {
                Log.i(TAG, "No more events: " + e);
            }
        }, "gui-events");
        writer.setDaemon(true);
        writer.start();
    }

    private boolean touched(View v, MotionEvent e) {
        String action;
        switch (e.getActionMasked()) {
            case MotionEvent.ACTION_DOWN: action = "down"; break;
            case MotionEvent.ACTION_UP: action = "up"; break;
            case MotionEvent.ACTION_POINTER_DOWN: action = "pointer_down"; break;
            case MotionEvent.ACTION_POINTER_UP: action = "pointer_up"; break;
            case MotionEvent.ACTION_CANCEL: action = "cancel"; break;
            case MotionEvent.ACTION_MOVE: action = "move"; break;
            default: return false;
        }
        JSONArray pointers = new JSONArray();
        try {
            for (int i = 0; i < e.getPointerCount(); i++) {
                pointers.put(new JSONObject().put("x", Math.round(e.getX(i))).put("y", Math.round(e.getY(i)))
                        .put("id", e.getPointerId(i)));
            }
        } catch (JSONException ex) {
            throw new IllegalArgumentException(ex);
        }
        viewEvent("touch", v, "action", action, "pointers", pointers);
        return true;
    }

    // ------------------------------------------------------------------
    // Called by the app
    // ------------------------------------------------------------------
    /** A message without an answer. */
    public void send(String message) throws JSONException {
        JSONObject msg = new JSONObject(message);
        String method = msg.getString("method");
        JSONObject params = msg.getJSONObject("params");
        ui.post(() -> {
            try {
                handle(method, params);
            } catch (JSONException e) {
                throw new IllegalArgumentException(method, e);
            }
        });
    }

    /** A message with an answer. */
    public String request(String message) throws JSONException {
        JSONObject msg = new JSONObject(message);
        String method = msg.getString("method");
        JSONObject p = msg.getJSONObject("params");
        if (method.equals("newActivity")) return "[0, 0]";
        if (method.startsWith("create")) {
            int id = ++lastId;
            ui.post(() -> {
                try {
                    create(method, p, id);
                } catch (JSONException e) {
                    throw new IllegalArgumentException(method, e);
                }
            });
            return String.valueOf(id);
        }
        return await(() -> answer(method, p));
    }

    /** Shows an image (RGBA bytes) in an ImageView. If the UI thread is behind, only the latest one counts. */
    public void showPixels(int id, int w, int h, byte[] rgba) {
        Frame waiting;
        synchronized (frames) {
            waiting = frames.put(id, new Frame(w, h, rgba));
        }
        if (waiting != null) return;
        ui.post(() -> {
            Frame f;
            synchronized (frames) {
                f = frames.remove(id);
            }
            ImageView v = (ImageView) views.get(id);
            if (v == null) return;
            Bitmap bitmap = (Bitmap) v.getTag();
            boolean fits = bitmap != null && bitmap.getWidth() == f.w && bitmap.getHeight() == f.h;
            if (!fits) bitmap = Bitmap.createBitmap(f.w, f.h, Bitmap.Config.ARGB_8888);
            bitmap.copyPixelsFromBuffer(ByteBuffer.wrap(f.rgba));
            if (fits) {
                v.invalidate();
            } else {
                v.setTag(bitmap);
                v.setImageBitmap(bitmap);
            }
        });
    }

    public boolean openUrl(String url) {
        return await(() -> {
            try {
                context.startActivity(new Intent(Intent.ACTION_VIEW, Uri.parse(url))
                        .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK));
                return true;
            } catch (ActivityNotFoundException e) {
                return false;
            }
        });
    }

    public void copy(String text) {
        ui.post(() -> {
            context.getSystemService(ClipboardManager.class).setPrimaryClip(ClipData.newPlainText("", text));
            if (Build.VERSION.SDK_INT < 33) {  // newer versions show it themselves
                Toast.makeText(context, "Copied " + text, Toast.LENGTH_SHORT).show();
            }
        });
    }

    private <T> T await(Callable<T> job) {
        FutureTask<T> task = new FutureTask<>(job);
        ui.post(task);
        try {
            return task.get();
        } catch (ExecutionException | InterruptedException e) {
            throw new IllegalStateException(e);
        }
    }

    // ------------------------------------------------------------------
    // Messages, on the UI thread. A view can be gone already (the window was
    // closed or recreated a moment ago): such messages are ignored.
    // ------------------------------------------------------------------
    private int dp(double value) {
        return (int) Math.round(value * context.getResources().getDisplayMetrics().density);
    }

    private String answer(String method, JSONObject p) throws JSONException {
        if (method.equals("getConfiguration")) {
            Context c = activity == null ? context : activity;
            return new JSONObject().put("density", c.getResources().getDisplayMetrics().density)
                    .put("fontscale", c.getResources().getConfiguration().fontScale).toString();
        }
        View v = views.get(p.getInt("id"));
        switch (method) {
            case "getDimensions":
                return v == null ? "[0, 0]" : "[" + v.getWidth() + ", " + v.getHeight() + "]";
            case "getScrollPosition":
                return v == null ? "[0, 0]" : "[" + v.getScrollX() + ", " + v.getScrollY() + "]";
            default:
                throw new IllegalArgumentException("Unknown method " + method);
        }
    }

    private void create(String method, JSONObject p, int id) throws JSONException {
        if (activity == null) return;
        ViewGroup parent = p.has("parent") ? (ViewGroup) views.get(p.getInt("parent")) : content;
        if (parent == null) return;
        View v;
        switch (method) {
            case "createFrameLayout":
                v = new FrameLayout(activity);
                break;
            case "createLinearLayout":
                LinearLayout list = new LinearLayout(activity);
                list.setOrientation(p.getBoolean("vertical") ? LinearLayout.VERTICAL : LinearLayout.HORIZONTAL);
                v = list;
                break;
            case "createImageView":
                ImageView image = new ImageView(activity);
                image.setScaleType(ImageView.ScaleType.FIT_XY);
                v = image;
                break;
            case "createNestedScrollView":
                v = new NestedScrollView(activity);
                break;
            case "createSwipeRefreshLayout":
                SwipeRefreshLayout swipe = new SwipeRefreshLayout(activity);
                swipe.setColorSchemeResources(R.color.background);
                swipe.setProgressBackgroundColorSchemeResource(R.color.accent);
                swipe.setOnRefreshListener(() -> viewEvent("refresh", swipe));
                v = swipe;
                break;
            case "createEditText":
                v = editText(p);
                break;
            default:
                throw new IllegalArgumentException("Unknown method " + method);
        }
        v.setId(id);
        if (!p.isNull("visibility")) v.setVisibility(visibility(p.getInt("visibility")));
        if (parent == content) {  // the new content of the window
            content.removeAllViews();
            views.clear();
            v.addOnLayoutChangeListener((view, l, t, r, b, l0, t0, r0, b0) -> {
                if (r - l != r0 - l0 || b - t != b0 - t0) activityEvent("config");
            });
        }
        views.put(id, v);
        parent.addView(v);
    }

    private EditText editText(JSONObject p) throws JSONException {
        EditText e = new EditText(activity);
        int type;
        switch (p.getString("type")) {
            case "text":
                type = InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_FLAG_NO_SUGGESTIONS;
                break;
            case "number":
                type = InputType.TYPE_CLASS_NUMBER;
                break;
            case "textPassword":
                type = InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_VARIATION_PASSWORD;
                break;
            default:
                throw new IllegalArgumentException("Unknown input type " + p.getString("type"));
        }
        e.setInputType(type);  // these types have one line
        e.setTypeface(Typeface.DEFAULT);
        e.setImeOptions(EditorInfo.IME_ACTION_DONE | EditorInfo.IME_FLAG_NO_EXTRACT_UI);
        if (Build.VERSION.SDK_INT >= 26) e.setImportantForAutofill(View.IMPORTANT_FOR_AUTOFILL_NO);
        if (!p.getBoolean("line")) e.setBackground(null);
        e.setPadding(dp(4), 0, dp(4), 0);
        e.setText(p.getString("text"));
        return e;
    }

    private static int visibility(int value) {
        return value == 0 ? View.GONE : value == 1 ? View.INVISIBLE : View.VISIBLE;
    }

    /** Removes a view and everything in it from the list. */
    private void forget(View v) {
        views.remove(v.getId());
        if (v instanceof ViewGroup) {
            for (int i = 0; i < ((ViewGroup) v).getChildCount(); i++) forget(((ViewGroup) v).getChildAt(i));
        }
    }

    private int size(JSONObject p, String key) throws JSONException {
        Object value = p.get(key);
        if ("MATCH_PARENT".equals(value)) return ViewGroup.LayoutParams.MATCH_PARENT;
        if ("WRAP_CONTENT".equals(value)) return ViewGroup.LayoutParams.WRAP_CONTENT;
        return p.getBoolean("px") ? p.getInt(key) : dp(p.getInt(key));
    }

    private void handle(String method, JSONObject p) throws JSONException {
        switch (method) {
            case "toast":
                Toast.makeText(context, p.getString("text"), p.getBoolean("long") ? Toast.LENGTH_LONG
                        : Toast.LENGTH_SHORT).show();
                return;
            case "finishActivity":
                finish();
                return;
            case "keepScreenOn":
                if (activity == null) return;
                if (p.getBoolean("on")) {
                    activity.getWindow().addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
                } else {
                    activity.getWindow().clearFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
                }
                return;
            case "hideSoftKeyboard":
                if (activity == null) return;
                content.requestFocus();
                activity.getSystemService(InputMethodManager.class)
                        .hideSoftInputFromWindow(content.getWindowToken(), 0);
                return;
            case "setTheme":  // these are fixed: AndroidManifest.xml and styles.xml
            case "setInputMode":
            case "setTaskDescription":
                return;
        }
        View v = views.get(p.getInt("id"));
        if (v == null) return;
        ViewGroup.LayoutParams layout = v.getLayoutParams();
        switch (method) {
            case "deleteView":
                forget(v);
                ((ViewGroup) v.getParent()).removeView(v);
                break;
            case "deleteChildren":
                forget(v);
                views.put(v.getId(), v);
                ((ViewGroup) v).removeAllViews();
                break;
            case "setVisibility":
                v.setVisibility(visibility(p.getInt("vis")));
                break;
            case "setWidth":
                layout.width = size(p, "width");
                v.setLayoutParams(layout);
                break;
            case "setHeight":
                layout.height = size(p, "height");
                v.setLayoutParams(layout);
                break;
            case "setLinearLayoutParams":
                if (layout instanceof LinearLayout.LayoutParams) {
                    ((LinearLayout.LayoutParams) layout).weight = p.getInt("weight");
                    v.setLayoutParams(layout);
                }
                break;
            case "setMargin":
                ViewGroup.MarginLayoutParams m = (ViewGroup.MarginLayoutParams) layout;
                int margin = dp(p.getInt("margin"));
                String side = p.optString("dir");
                if (side.isEmpty() || side.equals("left")) m.leftMargin = margin;
                if (side.isEmpty() || side.equals("top")) m.topMargin = margin;
                if (side.isEmpty() || side.equals("right")) m.rightMargin = margin;
                if (side.isEmpty() || side.equals("bottom")) m.bottomMargin = margin;
                v.setLayoutParams(m);
                break;
            case "setText":
                ((TextView) v).setText(p.getString("text"));
                break;
            case "setTextSize":
                ((TextView) v).setTextSize(p.getInt("size"));
                break;
            case "setGravity":
                int[] h = {Gravity.START, Gravity.CENTER_HORIZONTAL, Gravity.END};
                int[] vert = {Gravity.TOP, Gravity.CENTER_VERTICAL, Gravity.BOTTOM};
                ((TextView) v).setGravity(h[p.getInt("horizontal")] | vert[p.getInt("vertical")]);
                break;
            case "setScrollPosition":
                NestedScrollView scroll = (NestedScrollView) v;
                if (p.getBoolean("soft")) scroll.smoothScrollTo(p.getInt("x"), p.getInt("y"));
                else scroll.scrollTo(p.getInt("x"), p.getInt("y"));
                break;
            case "setRefreshing":
                ((SwipeRefreshLayout) v).setRefreshing(p.getBoolean("refresh"));
                break;
            case "sendTouchEvent":
                v.setOnTouchListener(this::touched);
                break;
            case "sendClickEvent":
                v.setOnClickListener(x -> viewEvent("click", x));
                break;
            case "sendLongClickEvent":
                v.setOnLongClickListener(x -> {
                    viewEvent("longClick", x);
                    return true;
                });
                break;
            case "sendTextEvent":
                ((TextView) v).addTextChangedListener(new TextWatcher() {
                    @Override
                    public void beforeTextChanged(CharSequence s, int start, int count, int after) {}

                    @Override
                    public void onTextChanged(CharSequence s, int start, int before, int count) {}

                    @Override
                    public void afterTextChanged(Editable s) {
                        viewEvent("text", v, "text", s.toString());
                    }
                });
                break;
            default:
                throw new IllegalArgumentException("Unknown method " + method);
        }
    }
}
