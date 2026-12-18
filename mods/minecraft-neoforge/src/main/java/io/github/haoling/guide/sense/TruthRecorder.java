package io.github.haoling.guide.sense;

import org.slf4j.Logger;

import java.io.BufferedWriter;
import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.time.LocalDateTime;
import java.time.format.DateTimeFormatter;
import java.util.concurrent.BlockingQueue;
import java.util.concurrent.LinkedBlockingQueue;
import java.util.concurrent.TimeUnit;

/**
 * 正解の記録。封筒を1行ずつ JSONL に書く(ハブの記録と同じ形なので、同じ道具で読める)。
 *
 * <p>起動ごとに guide/truth/yyyy-MM-dd_HH-mm-ss.jsonl を1つ作る。書き込みは専用スレッドで、
 * 1秒ごとに flush する。
 */
public final class TruthRecorder implements AutoCloseable {
    private static final DateTimeFormatter NAME = DateTimeFormatter.ofPattern("yyyy-MM-dd_HH-mm-ss");

    private final Path file;
    private final Logger log;
    private final BlockingQueue<String> queue = new LinkedBlockingQueue<>();
    private final Thread thread;
    private volatile boolean running = true;

    public TruthRecorder(Path dir, Logger log) throws IOException {
        Files.createDirectories(dir);
        this.file = dir.resolve(NAME.format(LocalDateTime.now()) + ".jsonl");
        this.log = log;
        this.thread = new Thread(this::run, "guide-sense-truth");
        this.thread.setDaemon(true);
        this.thread.start();
        log.info("[guide_sense] recording ground truth to {}", file);
    }

    public Path file() {
        return file;
    }

    public void write(String json) {
        queue.offer(json);
    }

    private void run() {
        try (BufferedWriter w = Files.newBufferedWriter(file, StandardCharsets.UTF_8)) {
            while (running || !queue.isEmpty()) {
                String line = queue.poll(1, TimeUnit.SECONDS);
                if (line != null) {
                    w.write(line);
                    w.write('\n');
                    String more;
                    while ((more = queue.poll()) != null) {
                        w.write(more);
                        w.write('\n');
                    }
                }
                w.flush();
            }
        } catch (IOException e) {
            log.error("[guide_sense] failed to write ground truth", e);
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
        }
    }

    @Override
    public void close() {
        running = false;
        try {
            thread.join(2000);
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
        }
    }
}
