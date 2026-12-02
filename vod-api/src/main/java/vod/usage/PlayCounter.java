package vod.usage;

import java.util.List;
import java.util.Map;

/**
 * plan/capacity：开播用量（vod_usage_daily.play_requests）的暂存计数。
 *
 * <p>开播时只在这里累加，{@link PlayUsageFlusher} 定时把增量写回 MySQL；这样开播路径不再对同一租户当天那一行做同步 UPDATE
 * （基线证明那一行的行锁让开播串行在约 200 QPS）。play_requests 只用于用量展示（控制台「今日播放授权」），不参与配额与计费，
 * 允许最多一个写回周期的延迟。
 *
 * <p>写回协议（不丢不重，Redis 本身不丢的前提下）：{@link #snapshot()} 把当前累加中的计数原子地换成一个带唯一 id 的快照，
 * 之后的累加进新的计数；写回方在一个事务里「登记快照 id + 累加到 vod_usage_daily」，提交后才 {@link #ack} 删除快照。
 * 提交后、删除前崩溃，下一轮会再拿到同一个快照，但快照 id 已登记，不会重复累加。
 */
public interface PlayCounter {
    /** 是否启用；未启用时 {@link UsageService#addPlay} 直接写库（原行为）。 */
    boolean enabled();

    /** 累加一次；暂存不可用时返回 false，调用方改为直接写库，计数不丢。 */
    boolean increment(long tenantId, String day);

    /** 把当前累加中的计数换成快照，并返回所有尚未确认的快照（含上次没删掉的）。 */
    List<Snapshot> snapshot();

    /** 快照已写进 MySQL（或已确认写过），删除它。 */
    void ack(Snapshot snapshot);

    /** id 全局唯一（写回去重用）；counts 的键是租户 id。 */
    record Snapshot(String id, String day, Map<Long, Long> counts) {}
}
