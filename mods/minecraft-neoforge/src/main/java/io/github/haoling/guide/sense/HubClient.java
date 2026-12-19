package io.github.haoling.guide.sense;

import com.google.gson.JsonObject;
import com.google.gson.JsonParser;
import org.slf4j.Logger;

import java.net.URI;
import java.net.http.HttpClient;
import java.net.http.WebSocket;
import java.time.Duration;
import java.util.concurrent.BlockingQueue;
import java.util.concurrent.CompletionStage;
import java.util.concurrent.LinkedBlockingQueue;
import java.util.concurrent.TimeUnit;
import java.util.function.Consumer;
import java.util.function.Supplier;

/**
 * ハブへのWebSocket。ハブから届いた封筒は onEnvelope に渡す(別スレッドから呼ばれる)。
 *
 * <p>ゲームのスレッドを止めないよう、送信は専用スレッドで行う。つながらない間は古いものから捨てる
 * (感覚器は「今」が分かればよく、溜め込んでもしかたがない)。切れたら間隔を伸ばしながらつなぎ直す。
 */
public final class HubClient implements AutoCloseable {
    private static final int QUEUE_LIMIT = 512;

    private final URI uri;
    private final String token;
    private final Consumer<JsonObject> onEnvelope;
    private final Supplier<String> hello;
    private final Logger log;
    private final BlockingQueue<String> queue = new LinkedBlockingQueue<>();
    private final Thread thread;
    private final HttpClient http = HttpClient.newBuilder().connectTimeout(Duration.ofSeconds(5)).build();
    private volatile boolean running = true;
    private volatile WebSocket socket;

    /** hello はつなぐたびに最初に送る名乗り(plugin.hello)。token は神経の合言葉(空なら付けない)。 */
    public HubClient(URI uri, String token, Logger log, Supplier<String> hello, Consumer<JsonObject> onEnvelope) {
        this.uri = uri;
        this.token = token == null ? "" : token.trim();
        this.onEnvelope = onEnvelope;
        this.hello = hello;
        this.log = log;
        this.thread = new Thread(this::run, "guide-sense-hub");
        this.thread.setDaemon(true);
        this.thread.start();
    }

    public void send(String json) {
        while (queue.size() >= QUEUE_LIMIT) {
            queue.poll();
        }
        queue.offer(json);
    }

    public boolean connected() {
        WebSocket ws = socket;
        return ws != null && !ws.isOutputClosed();
    }

    private void run() {
        long backoffMs = 1000;
        while (running) {
            try {
                WebSocket.Builder builder = http.newWebSocketBuilder();
                if (!token.isEmpty()) {
                    builder.header("Authorization", "Bearer " + token);
                }
                WebSocket ws = builder.buildAsync(uri, new Listener()).get(10, TimeUnit.SECONDS);
                ws.sendText(hello.get(), true).get(10, TimeUnit.SECONDS);
                socket = ws;
                log.info("[guide_sense] connected to hub {}", uri);
                backoffMs = 1000;
                while (running && !ws.isOutputClosed()) {
                    String msg = queue.poll(1, TimeUnit.SECONDS);
                    if (msg != null) {
                        ws.sendText(msg, true).get(10, TimeUnit.SECONDS);
                    }
                }
            } catch (InterruptedException e) {
                Thread.currentThread().interrupt();
                return;
            } catch (Exception e) {
                if (running) {
                    log.debug("[guide_sense] hub unavailable ({}), retry in {} ms", e.toString(), backoffMs);
                }
            }
            socket = null;
            if (!running) {
                return;
            }
            try {
                Thread.sleep(backoffMs);
            } catch (InterruptedException e) {
                Thread.currentThread().interrupt();
                return;
            }
            backoffMs = Math.min(backoffMs * 2, 30_000);
        }
    }

    @Override
    public void close() {
        running = false;
        WebSocket ws = socket;
        if (ws != null) {
            ws.sendClose(WebSocket.NORMAL_CLOSURE, "bye");
        }
        thread.interrupt();
    }

    private final class Listener implements WebSocket.Listener {
        private final StringBuilder buf = new StringBuilder();

        @Override
        public CompletionStage<?> onText(WebSocket ws, CharSequence data, boolean last) {
            buf.append(data);
            if (last) {
                String text = buf.toString();
                buf.setLength(0);
                if (text.startsWith("{\"error\"")) {
                    log.warn("[guide_sense] hub rejected an envelope: {}", text);
                } else {
                    try {
                        onEnvelope.accept(JsonParser.parseString(text).getAsJsonObject());
                    } catch (RuntimeException e) {
                        log.debug("[guide_sense] ignored a message from the hub: {}", e.toString());
                    }
                }
            }
            ws.request(1);
            return null;
        }
    }
}
