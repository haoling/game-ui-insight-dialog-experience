package io.github.haoling.guide.sense;

import com.google.gson.JsonObject;

import java.security.SecureRandom;
import java.time.Instant;
import java.time.ZoneOffset;
import java.time.format.DateTimeFormatter;
import java.util.HexFormat;

/**
 * 神経の封筒(src/guide/protocol/envelope.py)と同じ形のJSONを作る。
 *
 * <p>ts はゲームPCの時計(UTC、ミリ秒)。画面キャプチャ(目)も同じPCの時計で ts を付けるので、
 * フレームと正解をこの時刻で突き合わせられる。
 */
public final class Envelope {
    private static final char[] CROCKFORD = "0123456789ABCDEFGHJKMNPQRSTVWXYZ".toCharArray();
    private static final SecureRandom RANDOM = new SecureRandom();
    private static final DateTimeFormatter TS =
            DateTimeFormatter.ofPattern("yyyy-MM-dd'T'HH:mm:ss.SSS'Z'").withZone(ZoneOffset.UTC);
    private static final HexFormat HEX = HexFormat.of();

    private Envelope() {
    }

    public static JsonObject gameLog(Instant ts, String source, String sessionId, JsonObject payload) {
        return event("game.log", ts, source, sessionId, newTraceId(), payload);
    }

    /** 任意の type の封筒。同じ trace_id を渡すと、ひと続きの出来事として神経の trace にまとまる。 */
    public static JsonObject event(String type, Instant ts, String source, String sessionId, String traceId,
                                   JsonObject payload) {
        JsonObject env = new JsonObject();
        env.addProperty("id", ulid(ts.toEpochMilli(), randomBytes(10)));
        env.addProperty("type", type);
        env.addProperty("ts", TS.format(ts));
        env.addProperty("source", source);
        env.addProperty("session_id", sessionId);
        env.addProperty("game", "minecraft");
        env.addProperty("trace_id", traceId);
        env.addProperty("span_id", nonZeroHex(8));
        env.add("payload", payload);
        return env;
    }

    /**
     * プラグインの名乗り(docs/plugins.md)。つなぐたびに最初に送る。
     * 感覚器(Minecraft)と返事の表示(チャット欄)を名乗る。
     */
    public static JsonObject pluginHello(Instant ts, String source, String sessionId, String modVersion) {
        JsonObject game = new JsonObject();
        game.addProperty("id", "minecraft");
        game.addProperty("name", "Minecraft");
        JsonObject provides = new JsonObject();
        provides.addProperty("sense", true);
        provides.addProperty("say", true);
        JsonObject payload = new JsonObject();
        payload.addProperty("name", "GUIDE Sense (Minecraft)");
        payload.addProperty("version", modVersion);
        payload.add("game", game);
        payload.add("provides", provides);
        return event("plugin.hello", ts, source, sessionId, newTraceId(), payload);
    }

    public static String newTraceId() {
        return nonZeroHex(16);
    }

    /** ULID(時刻48bit + 乱数80bit、Crockford base32)。 */
    public static String ulid(long epochMillis, byte[] randomness) {
        if (randomness.length != 10) {
            throw new IllegalArgumentException("randomness must be 10 bytes");
        }
        char[] out = new char[26];
        // 128bit = 上位64bit(hi) + 下位64bit(lo)
        long hi = (epochMillis << 16) | ((randomness[0] & 0xFFL) << 8) | (randomness[1] & 0xFFL);
        long lo = 0;
        for (int i = 2; i < 10; i++) {
            lo = (lo << 8) | (randomness[i] & 0xFFL);
        }
        for (int i = 25; i >= 0; i--) {
            out[i] = CROCKFORD[(int) (lo & 0x1F)];
            lo = (lo >>> 5) | ((hi & 0x1F) << 59);
            hi >>>= 5;
        }
        return new String(out);
    }

    /** 封筒の source(component@host)に使えるホスト名。使えない文字は - にする。 */
    public static String sanitizeHost(String host) {
        String h = host == null ? "" : host.replaceAll("[^A-Za-z0-9_.-]", "-");
        return h.isEmpty() ? "gamepc" : h;
    }

    private static byte[] randomBytes(int n) {
        byte[] b = new byte[n];
        RANDOM.nextBytes(b);
        return b;
    }

    private static String nonZeroHex(int bytes) {
        while (true) {
            byte[] b = randomBytes(bytes);
            for (byte x : b) {
                if (x != 0) {
                    return HEX.formatHex(b);
                }
            }
        }
    }
}
