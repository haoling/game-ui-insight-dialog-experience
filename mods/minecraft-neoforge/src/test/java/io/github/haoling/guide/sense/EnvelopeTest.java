package io.github.haoling.guide.sense;

import com.google.gson.JsonObject;
import org.junit.jupiter.api.Test;

import java.time.Instant;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertTrue;

class EnvelopeTest {
    /** 期待値は神経側の guide.protocol.envelope.new_ulid で作ったもの。 */
    @Test
    void ulidMatchesPythonImplementation() {
        byte[] seq = new byte[10];
        for (int i = 0; i < 10; i++) {
            seq[i] = (byte) i;
        }
        assertEquals("01MA4Y3D3V000G40R40M30E209", Envelope.ulid(1797609600123L, seq));
        byte[] ff = new byte[10];
        java.util.Arrays.fill(ff, (byte) 0xFF);
        assertEquals("0000000000ZZZZZZZZZZZZZZZZ", Envelope.ulid(0, ff));
        assertEquals("7ZZZZZZZZZ0000000000000000", Envelope.ulid((1L << 48) - 1, new byte[10]));
    }

    @Test
    void gameLogHasEveryEnvelopeField() {
        JsonObject payload = new JsonObject();
        payload.addProperty("kind", "death");
        JsonObject env = Envelope.gameLog(Instant.parse("2026-12-18T15:00:00.123Z"), "mod@gamepc", "main", payload);
        assertTrue(env.get("id").getAsString().matches("^[0-9A-HJKMNP-TV-Z]{26}$"));
        assertEquals("game.log", env.get("type").getAsString());
        assertEquals("2026-12-18T15:00:00.123Z", env.get("ts").getAsString());
        assertEquals("mod@gamepc", env.get("source").getAsString());
        assertEquals("main", env.get("session_id").getAsString());
        assertEquals("minecraft", env.get("game").getAsString());
        assertTrue(env.get("trace_id").getAsString().matches("^[0-9a-f]{32}$"));
        assertTrue(env.get("span_id").getAsString().matches("^[0-9a-f]{16}$"));
        assertEquals("death", env.getAsJsonObject("payload").get("kind").getAsString());
    }

    @Test
    void pluginHelloNamesTheGameAndRoles() {
        JsonObject env = Envelope.pluginHello(Instant.parse("2026-12-19T07:00:00Z"), "mod@gamepc", "main", "0.3.0");
        assertEquals("plugin.hello", env.get("type").getAsString());
        JsonObject p = env.getAsJsonObject("payload");
        assertEquals("Minecraft", p.getAsJsonObject("game").get("name").getAsString());
        assertEquals("minecraft", p.getAsJsonObject("game").get("id").getAsString());
        assertTrue(p.getAsJsonObject("provides").get("sense").getAsBoolean());
        assertTrue(p.getAsJsonObject("provides").get("say").getAsBoolean());
    }

    @Test
    void hostIsSanitizedForSource() {
        assertEquals("DESKTOP-AB12", Envelope.sanitizeHost("DESKTOP-AB12"));
        assertEquals("my-pc", Envelope.sanitizeHost("my pc"));
        assertEquals("gamepc", Envelope.sanitizeHost(""));
    }
}
