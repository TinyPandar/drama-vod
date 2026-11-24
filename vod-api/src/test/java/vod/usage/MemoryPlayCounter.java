package vod.usage;

import java.util.ArrayList;
import java.util.HashMap;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.UUID;

/** 测试用 {@link PlayCounter}：语义同 Redis 版（live → 快照 → ack），可模拟不可用和 ack 前崩溃。 */
class MemoryPlayCounter implements PlayCounter {
    final Map<String, Map<Long, Long>> live = new HashMap<>();
    final Map<String, Snapshot> snaps = new LinkedHashMap<>();
    volatile boolean available = true;
    volatile int failAcks;

    @Override
    public boolean enabled() {
        return true;
    }

    @Override
    public synchronized boolean increment(long tenantId, String day) {
        if (!available) return false;
        live.computeIfAbsent(day, d -> new HashMap<>()).merge(tenantId, 1L, Long::sum);
        return true;
    }

    @Override
    public synchronized List<Snapshot> snapshot() {
        for (var e : live.entrySet()) {
            String id = "snap:" + e.getKey() + ":" + UUID.randomUUID();
            snaps.put(id, new Snapshot(id, e.getKey(), Map.copyOf(e.getValue())));
        }
        live.clear();
        return new ArrayList<>(snaps.values());
    }

    @Override
    public synchronized void ack(Snapshot snapshot) {
        if (failAcks > 0) {
            failAcks--;
            throw new IllegalStateException("simulated crash before ack");
        }
        snaps.remove(snapshot.id());
    }

    /** 直接塞一个快照（模拟别的实例已经产生、或含坏数据的快照）。 */
    synchronized void put(Snapshot s) {
        snaps.put(s.id(), s);
    }
}
