package dev.jerry.watchdog;

import android.app.AppOpsManager;
import android.app.usage.UsageEvents;
import android.app.usage.UsageStatsManager;
import android.content.Context;
import android.os.Process;

import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.text.SimpleDateFormat;
import java.util.Calendar;
import java.util.HashMap;
import java.util.HashSet;
import java.util.Locale;
import java.util.Map;
import java.util.Set;

import org.json.JSONObject;

/** Today's foreground time per app (Android usage stats), uploaded to the NUC so the
 *  PC can count phone distractions toward WATCHDOG's screen-time deductions.
 *  Only package names + minutes are sent; nothing about what happened inside apps. */
final class UsageReporter {
    // UsageEvents.Event types (numeric so they work on every API level we support)
    private static final int RESUMED = 1;            // ACTIVITY_RESUMED / MOVE_TO_FOREGROUND
    private static final int PAUSED = 2;             // ACTIVITY_PAUSED / MOVE_TO_BACKGROUND
    private static final int SCREEN_OFF = 16;        // SCREEN_NON_INTERACTIVE
    private static final int SHUTDOWN = 26;          // DEVICE_SHUTDOWN

    static boolean hasAccess(Context c) {
        AppOpsManager ops = (AppOpsManager) c.getSystemService(Context.APP_OPS_SERVICE);
        int mode = android.os.Build.VERSION.SDK_INT >= 29
                ? ops.unsafeCheckOpNoThrow(AppOpsManager.OPSTR_GET_USAGE_STATS, Process.myUid(), c.getPackageName())
                : ops.checkOpNoThrow(AppOpsManager.OPSTR_GET_USAGE_STATS, Process.myUid(), c.getPackageName());
        return mode == AppOpsManager.MODE_ALLOWED;
    }

    /** Minutes in the foreground today, per package. */
    static Map<String, Double> today(Context c) {
        Calendar cal = Calendar.getInstance();
        cal.set(Calendar.HOUR_OF_DAY, 0);
        cal.set(Calendar.MINUTE, 0);
        cal.set(Calendar.SECOND, 0);
        cal.set(Calendar.MILLISECOND, 0);
        long dayStart = cal.getTimeInMillis(), now = System.currentTimeMillis();

        UsageStatsManager usm = (UsageStatsManager) c.getSystemService(Context.USAGE_STATS_SERVICE);
        UsageEvents events = usm.queryEvents(dayStart, now);
        Map<String, Long> ms = new HashMap<>();
        Map<String, Long> openSince = new HashMap<>();
        Set<String> seen = new HashSet<>();
        UsageEvents.Event e = new UsageEvents.Event();
        while (events.hasNextEvent()) {
            events.getNextEvent(e);
            String pkg = e.getPackageName();
            long t = e.getTimeStamp();
            int type = e.getEventType();
            if (type == RESUMED) {
                if (!openSince.containsKey(pkg)) openSince.put(pkg, t);
                seen.add(pkg);
            } else if (type == PAUSED) {
                Long since = openSince.remove(pkg);
                // first event of the day is a pause: the app was already open at midnight
                if (since == null && !seen.contains(pkg)) since = dayStart;
                seen.add(pkg);
                if (since != null) add(ms, pkg, t - since);
            } else if (type == SCREEN_OFF || type == SHUTDOWN) {
                for (Map.Entry<String, Long> o : openSince.entrySet()) add(ms, o.getKey(), t - o.getValue());
                openSince.clear();
            }
        }
        for (Map.Entry<String, Long> o : openSince.entrySet()) add(ms, o.getKey(), now - o.getValue());

        Map<String, Double> minutes = new HashMap<>();
        for (Map.Entry<String, Long> m : ms.entrySet()) {
            if (m.getValue() >= 1000) minutes.put(m.getKey(), Math.round(m.getValue() / 600.0) / 100.0);
        }
        return minutes;
    }

    private static void add(Map<String, Long> ms, String pkg, long d) {
        if (d > 0) ms.put(pkg, ms.getOrDefault(pkg, 0L) + d);
    }

    /** state.json URL -> upload URL on the same server. */
    static String uploadUrl(String stateUrl) {
        int slash = stateUrl.lastIndexOf('/');
        return (slash > 8 ? stateUrl.substring(0, slash) : stateUrl) + "/phone_usage";
    }

    /** Blocking; call off the main thread. Throws on failure. */
    static void upload(Context c, String stateUrl) throws Exception {
        JSONObject apps = new JSONObject();
        for (Map.Entry<String, Double> m : today(c).entrySet()) apps.put(m.getKey(), m.getValue());
        JSONObject body = new JSONObject();
        body.put("date", new SimpleDateFormat("yyyy-MM-dd", Locale.US).format(new java.util.Date()));
        body.put("updated", System.currentTimeMillis() / 1000.0);
        body.put("apps", apps);
        byte[] bytes = body.toString().getBytes(StandardCharsets.UTF_8);

        HttpURLConnection conn = (HttpURLConnection) new URL(uploadUrl(stateUrl)).openConnection();
        conn.setConnectTimeout(4000);
        conn.setReadTimeout(4000);
        conn.setRequestMethod("POST");
        conn.setDoOutput(true);
        conn.setRequestProperty("Content-Type", "application/json");
        conn.setRequestProperty("X-Watchdog-Token", c.getString(R.string.watchdog_token));
        conn.setFixedLengthStreamingMode(bytes.length);
        try (OutputStream out = conn.getOutputStream()) {
            out.write(bytes);
        }
        int code = conn.getResponseCode();
        conn.disconnect();
        if (code / 100 != 2) throw new Exception("HTTP " + code);
    }
}
