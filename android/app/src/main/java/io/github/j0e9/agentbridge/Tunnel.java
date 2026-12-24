package io.github.j0e9.agentbridge;

import android.util.Base64;

import java.io.BufferedInputStream;
import java.io.ByteArrayOutputStream;
import java.io.Closeable;
import java.io.EOFException;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.InetAddress;
import java.net.InetSocketAddress;
import java.net.ServerSocket;
import java.net.Socket;
import java.nio.charset.StandardCharsets;
import java.security.SecureRandom;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

import javax.net.ssl.SSLParameters;
import javax.net.ssl.SSLSocket;
import javax.net.ssl.SSLSocketFactory;

/**
 * Reaches the computer through its relay, from any network (see anywhere.py).
 * It listens on this phone only. Each connection made to it goes through the relay to the
 * computer, still encrypted with the computer's own certificate, which the app checks as usual.
 */
final class Tunnel {
    /** "relay.example.com/room". Only a test build accepts http:// in front. */
    private static final Pattern RELAY = Pattern.compile("(https?://)?([A-Za-z0-9.-]+)(?::(\\d{1,5}))?/([0-9a-f]{32})");
    private static final int PORT = 8767; // the same each time, so the page keeps what it remembers

    private static Tunnel current;

    private final String relay, host, room;
    private final int relayPort;
    private final boolean plain;
    private final ServerSocket server;

    static boolean isRelay(String address) { return RELAY.matcher(address).matches(); }

    /** Returns the address on this phone that leads to the computer. */
    static synchronized String open(String relay, boolean test) throws IOException {
        if (current == null || !current.relay.equals(relay) || current.server.isClosed()) {
            if (current != null) current.server.close();
            current = null;
            current = new Tunnel(relay, test);
        }
        return "127.0.0.1:" + current.server.getLocalPort();
    }

    private Tunnel(String relay, boolean test) throws IOException {
        Matcher m = RELAY.matcher(relay);
        if (!m.matches()) throw new IOException("Wrong relay address.");
        this.relay = relay;
        plain = test && "http://".equals(m.group(1));
        host = m.group(2);
        relayPort = m.group(3) == null ? (plain ? 80 : 443) : Integer.parseInt(m.group(3));
        room = m.group(4);
        InetAddress here = InetAddress.getByAddress(new byte[]{127, 0, 0, 1});
        ServerSocket s;
        try { s = new ServerSocket(PORT, 16, here); } catch (IOException e) { s = new ServerSocket(0, 16, here); }
        server = s;
        start(() -> {
            try {
                while (true) {
                    Socket app = server.accept();
                    start(() -> carry(app));
                }
            } catch (IOException e) {
                close(server);
            }
        });
    }

    private static void start(Runnable work) {
        Thread t = new Thread(work, "tunnel");
        t.setDaemon(true);
        t.start();
    }

    private static void close(Closeable c) {
        try { if (c != null) c.close(); } catch (IOException ignored) { }
    }

    private void carry(Socket app) {
        Socket out = null;
        try {
            app.setTcpNoDelay(true);
            out = connect();
            InputStream in = new BufferedInputStream(out.getInputStream(), 32768);
            OutputStream to = out.getOutputStream();
            greet(in, to);
            Socket up = out;
            start(() -> {
                try {
                    InputStream from = app.getInputStream();
                    byte[] part = new byte[16384];
                    for (int n; (n = from.read(part)) > 0; ) send(to, 2, part, n);
                    send(to, 8, new byte[]{3, (byte) 232}, 2); // 1000: finished
                } catch (IOException ignored) {
                } finally {
                    close(up);
                    close(app);
                }
            });
            receive(in, to, app.getOutputStream());
        } catch (IOException | RuntimeException ignored) { // the app sees a closed connection and tries again
        } finally {
            close(out);
            close(app);
        }
    }

    private Socket connect() throws IOException {
        IOException last = new IOException("No address");
        for (InetAddress a : InetAddress.getAllByName(host)) {
            Socket s = new Socket();
            try {
                s.connect(new InetSocketAddress(a, relayPort), 4000);
                s.setTcpNoDelay(true);
                s.setKeepAlive(true);
                if (plain) return s;
                s.setSoTimeout(8000);
                SSLSocket tls = (SSLSocket) ((SSLSocketFactory) SSLSocketFactory.getDefault()).createSocket(s, host, relayPort, true);
                SSLParameters p = tls.getSSLParameters();
                p.setEndpointIdentificationAlgorithm("HTTPS"); // checks that the certificate is for this host
                tls.setSSLParameters(p);
                tls.startHandshake();
                return tls;
            } catch (IOException e) {
                close(s);
                last = e;
            }
        }
        throw last;
    }

    /** Asks the relay for a WebSocket. */
    private void greet(InputStream in, OutputStream to) throws IOException {
        byte[] key = new byte[16];
        new SecureRandom().nextBytes(key);
        to.write(("GET /phone/" + room + " HTTP/1.1\r\nHost: " + host + (relayPort == 443 ? "" : ":" + relayPort)
                + "\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Version: 13\r\nSec-WebSocket-Key: "
                + Base64.encodeToString(key, Base64.NO_WRAP) + "\r\nUser-Agent: agent-bridge\r\n\r\n")
                .getBytes(StandardCharsets.US_ASCII));
        to.flush();
        ByteArrayOutputStream head = new ByteArrayOutputStream();
        for (int end = 0; end < 4; ) {
            int b = read(in);
            head.write(b);
            end = b == (end % 2 == 0 ? '\r' : '\n') ? end + 1 : b == '\r' ? 1 : 0;
            if (head.size() > 16384) throw new IOException("Not a relay.");
        }
        if (!head.toString("US-ASCII").startsWith("HTTP/1.1 101")) throw new IOException("The relay refused.");
    }

    private static void receive(InputStream in, OutputStream to, OutputStream app) throws IOException {
        byte[] part = new byte[16384];
        while (true) {
            int kind = read(in) & 15;
            long size = read(in) & 127;
            int more = size == 126 ? 2 : size == 127 ? 8 : 0;
            if (more > 0) size = 0;
            for (int i = 0; i < more; i++) size = size << 8 | read(in);
            if (kind == 8 || size < 0) return;
            if (kind > 8) { // ping or pong, at most 125 bytes
                if (size > 125) return;
                byte[] data = new byte[(int) size];
                for (int i = 0; i < data.length; i++) data[i] = (byte) read(in);
                if (kind == 9) send(to, 10, data, data.length);
                continue;
            }
            while (size > 0) {
                int n = in.read(part, 0, (int) Math.min(size, part.length));
                if (n < 0) return;
                app.write(part, 0, n);
                size -= n;
            }
            app.flush();
        }
    }

    private static int read(InputStream in) throws IOException {
        int b = in.read();
        if (b < 0) throw new EOFException();
        return b;
    }

    private static final SecureRandom RANDOM = new SecureRandom();

    /** Sends one frame. The standard says that a client's frames are masked. */
    private static void send(OutputStream to, int kind, byte[] data, int n) throws IOException {
        byte[] mask = new byte[4];
        RANDOM.nextBytes(mask);
        ByteArrayOutputStream f = new ByteArrayOutputStream(n + 8);
        f.write(128 | kind);
        if (n < 126) f.write(128 | n);
        else { f.write(128 | 126); f.write(n >> 8); f.write(n); }
        f.write(mask, 0, 4);
        for (int i = 0; i < n; i++) f.write(data[i] ^ mask[i & 3]);
        synchronized (to) {
            f.writeTo(to);
            to.flush();
        }
    }
}
