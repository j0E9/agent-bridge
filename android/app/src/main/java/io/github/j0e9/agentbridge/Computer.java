package io.github.j0e9.agentbridge;

import android.content.Context;
import android.content.SharedPreferences;
import android.content.pm.ApplicationInfo;

import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.security.GeneralSecurityException;
import java.security.MessageDigest;
import java.security.SecureRandom;
import java.security.cert.CertificateException;
import java.security.cert.X509Certificate;
import java.util.ArrayList;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Locale;
import java.util.concurrent.CompletionService;
import java.util.concurrent.ExecutorCompletionService;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

import javax.crypto.Mac;
import javax.crypto.spec.SecretKeySpec;
import javax.net.ssl.HttpsURLConnection;
import javax.net.ssl.SSLContext;
import javax.net.ssl.TrustManager;
import javax.net.ssl.X509TrustManager;

/**
 * The paired computer: where it is, which certificate it has and this phone's token.
 * The pairing steps are explained in phone.py; both sides must stay the same.
 */
final class Computer {
    static final String COOKIE = "agent_bridge";
    static final int PORT = 8766;

    /** The computer answered, but doesn't know this phone (any more). */
    static final class NotPaired extends IOException {
        NotPaired(String message) { super(message); }
    }

    private final SharedPreferences store;
    private final boolean test;

    Computer(Context context) {
        store = context.getSharedPreferences("computer", Context.MODE_PRIVATE);
        test = (context.getApplicationInfo().flags & ApplicationInfo.FLAG_DEBUGGABLE) != 0;
    }

    boolean paired() { return store.contains("token"); }
    String token() { return store.getString("token", ""); }
    String fingerprint() { return store.getString("fingerprint", ""); }
    String addresses() { return store.getString("addresses", ""); }
    void setAddresses(String addresses) { store.edit().putString("addresses", addresses).apply(); }
    void forget() { store.edit().clear().apply(); }

    /** Pairs with the computer at one of these addresses. Returns the address that worked. */
    String pair(String addresses, String code, String phoneName) throws IOException {
        String clean = code.toUpperCase(Locale.ROOT).replaceAll("[^A-Z0-9]", "");
        // Finding the address sends nothing secret; the proof below is what counts.
        String address = first(addresses, (a, entry) -> {
            Reply r = request(a, "/phone/where", null, null, null);
            if (r.status != 401) throw new IOException("That isn't Agent Bridge.");
            return a;
        });
        byte[] random = new byte[16];
        new SecureRandom().nextBytes(random);
        String nonce = hex(random);
        try {
            // The certificate is read first, because the proof is made for exactly that one.
            String seen = request(address, "/phone/where", null, null, null).fingerprint;
            JSONObject ask = new JSONObject().put("name", phoneName).put("nonce", nonce)
                    .put("proof", proof(clean, "phone", seen, nonce));
            Reply r = request(address, "/phone/pair", ask.toString(), seen, null);
            if (r.status != 200) throw new NotPaired("The code is wrong or no longer valid. Get a new one on the computer.");
            JSONObject answer = new JSONObject(r.body);
            String token = answer.getString("token");
            if (!same(proof(clean, "computer", seen, nonce, token), answer.getString("proof")))
                throw new NotPaired("This isn't the computer that showed the code.");
            store.edit().putString("token", token).putString("fingerprint", seen)
                    .putString("addresses", addresses).apply();
            return address;
        } catch (JSONException e) {
            throw new IOException("That isn't Agent Bridge.");
        }
    }

    /** Finds the paired computer and returns the address to use now. */
    String find() throws IOException {
        String token = token(), pin = fingerprint();
        return first(addresses(), (a, entry) -> {
            Reply r = request(a, "/phone/where", null, pin, token);
            if (r.status == 401) throw new NotPaired("This phone was removed on the computer. Connect it again.");
            if (r.status != 200) throw new IOException("Error " + r.status);
            try { // The computer may have got new addresses since; keep the one that works first.
                JSONArray now = new JSONObject(r.body).getJSONArray("addresses");
                LinkedHashSet<String> all = new LinkedHashSet<>();
                all.add(entry);
                for (int i = 0; i < now.length(); i++) all.add(now.getString(i));
                setAddresses(String.join(",", all));
            } catch (JSONException e) {
                throw new IOException("That isn't Agent Bridge.");
            }
            return a;
        });
    }

    /** Copies a file of the paired computer to out. */
    void download(String address, String path, OutputStream out) throws IOException {
        Download d = new Download(out);
        for (int failed = 0; d.total < 0 || d.done < d.total; ) {
            long before = d.done, began = System.nanoTime();
            try {
                Reply r = request(address, path, null, fingerprint(), token(), d);
                if (r.status == 404) throw new Stop("The file is no longer on the computer.");
                if (r.status == 401) throw new Stop("This phone was removed on the computer. Connect it again.");
                if (r.status != 200 && r.status != 206) throw new Stop("Error " + r.status);
                failed = 0;
                if (System.nanoTime() - began < 4_000_000_000L) d.piece = Math.min(d.piece * 2, 8 << 20);
            } catch (Stop e) {
                throw e;
            } catch (IOException e) { // on a phone the connection often breaks for a moment: go on from there
                if (d.done > before) failed = 0;
                if (++failed > 6) throw new IOException("The connection keeps breaking. Try again when it is better.", e);
                d.piece = Download.PIECE;
                d.pause(Math.min(500 << failed, 15000));
                try { address = find(); } // the phone may have changed networks
                catch (NotPaired gone) { throw gone; }
                catch (IOException ignored) { }
            }
        }
    }

    /** Trying again doesn't help. */
    private static final class Stop extends IOException {
        Stop(String message) { super(message); }
    }

    /** A file on its way. It comes in pieces, so that a broken connection costs little. */
    private static final class Download {
        static final int PIECE = 1 << 20;
        private static final Pattern RANGE = Pattern.compile("bytes (\\d+)-\\d+/(\\d+)");
        private final OutputStream out;
        long done, total = -1;
        int piece = PIECE;
        private String version;

        Download(OutputStream out) { this.out = out; }

        String range() { return "bytes=" + done + "-" + (done + piece - 1); }

        void take(HttpsURLConnection c, int status) throws IOException {
            String is = c.getHeaderField("ETag");
            long size = c.getContentLengthLong();
            if (status == 206) {
                Matcher m = RANGE.matcher(String.valueOf(c.getHeaderField("Content-Range")));
                if (!m.matches() || Long.parseLong(m.group(1)) != done) throw new Stop("The computer sent the wrong part of the file.");
                size = Long.parseLong(m.group(2));
            }
            if (done > 0 && (status != 206 || size != total || is != null && !is.equals(version)))
                throw new Stop("The file changed on the computer. Try again.");
            total = size;
            version = is;
            InputStream in = c.getInputStream();
            byte[] part = new byte[65536];
            for (int n; (n = in.read(part)) > 0; ) write(part, n);
            if (total < 0) total = done;
        }

        private void write(byte[] data, int n) throws Stop {
            try { out.write(data, 0, n); }
            catch (IOException e) { throw new Stop(e.getMessage() == null ? "The file can't be saved." : e.getMessage()); }
            done += n;
        }

        /** Waits, but not after the user has cancelled: then writing fails. */
        void pause(int ms) throws IOException {
            for (long end = System.nanoTime() + ms * 1_000_000L; System.nanoTime() < end; ) {
                write(new byte[0], 0);
                try { Thread.sleep(200); } catch (InterruptedException e) { throw new Stop("Stopped."); }
            }
        }
    }

    /** address: where to connect. entry: how it's written in the list of addresses. */
    private interface Try { String at(String address, String entry) throws IOException; }

    /**
     * Tries all addresses at once and returns the first that works. An address with a relay
     * is tried a little later, because the direct way is faster on the same Wi-Fi. For that
     * one, "at" gets the address on this phone that leads through the relay.
     */
    private String first(String addresses, Try attempt) throws IOException {
        List<String> list = new ArrayList<>();
        boolean relay = false;
        for (String a : addresses.split("[,\\s]+")) {
            if (Tunnel.isRelay(a)) { list.add(a); relay = true; continue; }
            a = a.replaceFirst("^https?://", "").replaceFirst("/.*$", "");
            if (!a.isEmpty()) list.add(a.contains(":") ? a : a + ":" + PORT);
        }
        if (list.isEmpty()) throw new IOException("Type the computer's address first.");
        ExecutorService pool = Executors.newFixedThreadPool(Math.min(list.size(), 16));
        try {
            CompletionService<Object> done = new ExecutorCompletionService<>(pool);
            for (String a : list) done.submit(() -> {
                try {
                    if (!Tunnel.isRelay(a)) return attempt.at(a, a);
                    Thread.sleep(700);
                    return attempt.at(Tunnel.open(a, test), a);
                } catch (IOException | RuntimeException e) { return e; }
            });
            NotPaired refused = null;
            for (int i = 0; i < list.size(); i++) {
                Object result = done.take().get();
                if (result instanceof String) return (String) result;
                if (result instanceof NotPaired) refused = (NotPaired) result;
            }
            if (refused != null) throw refused;
            throw new IOException("Can't reach your computer. Check that Agent Bridge is open there, the computer is awake, "
                    + (relay ? "and both have internet." : "and both are on the same Wi-Fi. To use other networks, set up "
                    + "From anywhere on the computer, then scan a new code."));
        } catch (InterruptedException | java.util.concurrent.ExecutionException e) {
            throw new IOException("Stopped.");
        } finally {
            pool.shutdownNow();
        }
    }

    private static final class Reply {
        int status;
        String body = "", fingerprint = "";
    }

    /** pin: the only certificate to accept, or null to accept any and report which one it was. */
    private static Reply request(String address, String path, String json, String pin, String token) throws IOException {
        return request(address, path, json, pin, token, null);
    }

    /** into: gets a good answer instead of reply.body; it can be large. */
    private static Reply request(String address, String path, String json, String pin, String token, Download into)
            throws IOException {
        Reply reply = new Reply();
        X509TrustManager trust = new X509TrustManager() {
            @Override public void checkClientTrusted(X509Certificate[] chain, String type) throws CertificateException {
                throw new CertificateException();
            }
            @Override public void checkServerTrusted(X509Certificate[] chain, String type) throws CertificateException {
                String is = fingerprintOf(chain[0]);
                if (pin != null && !same(pin, is)) throw new CertificateException("Another computer answered.");
                reply.fingerprint = is;
            }
            @Override public X509Certificate[] getAcceptedIssuers() { return new X509Certificate[0]; }
        };
        HttpsURLConnection c = (HttpsURLConnection) new URL("https://" + address + path).openConnection();
        try {
            SSLContext tls = SSLContext.getInstance("TLS");
            tls.init(null, new TrustManager[]{trust}, null);
            c.setSSLSocketFactory(tls.getSocketFactory());
        } catch (GeneralSecurityException e) {
            throw new IOException(e);
        }
        c.setHostnameVerifier((host, session) -> true); // the certificate itself is checked, which is stricter
        c.setConnectTimeout(4000);
        c.setReadTimeout(into == null ? 8000 : 30000);
        c.setInstanceFollowRedirects(false);
        c.setRequestProperty("Connection", "close");
        if (token != null) c.setRequestProperty("Cookie", COOKIE + "=" + token);
        if (into != null) c.setRequestProperty("Range", into.range());
        try {
            if (json != null) {
                c.setDoOutput(true);
                c.setRequestProperty("Content-Type", "application/json");
                c.getOutputStream().write(json.getBytes(StandardCharsets.UTF_8));
            }
            reply.status = c.getResponseCode();
            if (into != null && (reply.status == 200 || reply.status == 206)) {
                into.take(c, reply.status);
                return reply;
            }
            InputStream in = reply.status < 400 ? c.getInputStream() : c.getErrorStream();
            ByteArrayOutputStream out = new ByteArrayOutputStream();
            byte[] part = new byte[4096];
            for (int n; in != null && out.size() < 100_000 && (n = in.read(part)) > 0; ) out.write(part, 0, n);
            reply.body = new String(out.toByteArray(), StandardCharsets.UTF_8);
            return reply;
        } finally {
            c.disconnect();
        }
    }

    static String fingerprintOf(X509Certificate certificate) throws CertificateException {
        try {
            return hex(MessageDigest.getInstance("SHA-256").digest(certificate.getEncoded()));
        } catch (GeneralSecurityException e) {
            throw new CertificateException(e);
        }
    }

    static boolean same(String a, String b) {
        return MessageDigest.isEqual(a.getBytes(StandardCharsets.UTF_8), b.getBytes(StandardCharsets.UTF_8));
    }

    private static String proof(String code, String... parts) throws IOException {
        try {
            if (code.isEmpty()) throw new NotPaired("Type the code shown on the computer.");
            Mac mac = Mac.getInstance("HmacSHA256");
            mac.init(new SecretKeySpec(code.getBytes(StandardCharsets.UTF_8), "HmacSHA256"));
            return hex(mac.doFinal(String.join("|", parts).getBytes(StandardCharsets.UTF_8)));
        } catch (GeneralSecurityException e) {
            throw new IOException(e);
        }
    }

    private static String hex(byte[] bytes) {
        StringBuilder s = new StringBuilder();
        for (byte b : bytes) s.append(String.format(Locale.ROOT, "%02x", b));
        return s.toString();
    }
}
