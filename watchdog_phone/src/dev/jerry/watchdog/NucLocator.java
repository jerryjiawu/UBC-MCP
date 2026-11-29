package dev.jerry.watchdog;

import android.content.Context;

import java.io.ByteArrayOutputStream;
import java.io.InputStream;
import java.net.HttpURLConnection;
import java.net.URL;

import org.json.JSONObject;

/** Finds the NUC after its IP changes: the NUC reports its address to the cloud
 *  (screenshot-app server), and this reads it back with a read-only key. */
final class NucLocator {
    /** The NUC's current LAN IP as reported to the cloud, or null if unknown. */
    static String lookup(Context c) throws Exception {
        String base = c.getString(R.string.cloud_url);
        if (base.isEmpty()) return null;
        HttpURLConnection conn = (HttpURLConnection) new URL(base + "/device/nuc").openConnection();
        conn.setConnectTimeout(6000);
        conn.setReadTimeout(6000);
        conn.setRequestProperty("X-API-Key", c.getString(R.string.cloud_read_key));
        try {
            int code = conn.getResponseCode();
            if (code == 404) return null;
            if (code != 200) throw new Exception("cloud HTTP " + code);
            InputStream in = conn.getInputStream();
            ByteArrayOutputStream buf = new ByteArrayOutputStream();
            byte[] chunk = new byte[2048];
            int n;
            while ((n = in.read(chunk)) > 0 && buf.size() < 8192) buf.write(chunk, 0, n);
            String ip = new JSONObject(buf.toString("UTF-8")).optString("ip", "");
            return ip.matches("\\d{1,3}(\\.\\d{1,3}){3}") ? ip : null;
        } finally {
            conn.disconnect();
        }
    }

    /** Same URL with the host swapped for `ip` (keeps scheme, port and path). */
    static String withHost(String url, String ip) throws Exception {
        URL u = new URL(url);
        return new URL(u.getProtocol(), ip, u.getPort(), u.getFile()).toString();
    }
}
