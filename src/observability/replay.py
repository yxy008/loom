"""过程回放：从 Trace 还原执行过程。

对应 spec SubTask 16.2：实现过程回放（从 Trace 还原执行过程）。

设计依据：
- 回放基于 Trace：TraceReplayer 接收 Trace，按序号逐步还原
- 回放是只读的：不重新执行动作，只重新触发事件
- 回放可注入回调：每步触发回调，供 CLI 渲染、断言、归因等消费
- 回放支持过滤：按事件类型/分类/序号范围筛选
- 回放支持跳转：跳到指定序号或事件 ID

使用示例：
    replayer = TraceReplayer(trace)
    replayer.replay(callback=lambda entry: print(entry.event.event_type.value))

    # 只回放工具调用
    replayer.replay_by_category("tool", callback=...)

    # 跳到指定序号
    replayer.replay_from(sequence=5, callback=...)
"""

from __future__ import annotations

from typing import Any, Callable

from src.events.types import EventType
from src.observability.trace import Trace, TraceEntry


# 回调类型：接收 TraceEntry，返回值忽略
ReplayCallback = Callable[[TraceEntry], None]


class TraceReplayer:
    """过程回放器：从 Trace 还原执行过程。

    属性说明：
    - trace: 待回放的轨迹
    - position: 当前回放位置（已回放的条目数，从 0 开始）
    """

    def __init__(self, trace: Trace) -> None:
        """初始化回放器。

        Args:
            trace: 待回放的轨迹。
        """
        self._trace = trace
        self._position = 0

    # ------------------------------------------------------------
    # 属性
    # ------------------------------------------------------------

    @property
    def trace(self) -> Trace:
        """返回关联的 Trace。"""
        return self._trace

    @property
    def position(self) -> int:
        """返回当前回放位置（已回放的条目数）。"""
        return self._position

    @property
    def total(self) -> int:
        """返回总条目数。"""
        return self._trace.entry_count

    @property
    def is_finished(self) -> bool:
        """是否已回放到末尾。"""
        return self._position >= self._trace.entry_count

    def reset(self) -> None:
        """重置回放位置到起点。"""
        self._position = 0

    # ------------------------------------------------------------
    # 回放
    # ------------------------------------------------------------

    def replay(self, callback: ReplayCallback) -> int:
        """从头回放所有条目。

        Args:
            callback: 每条条目触发的回调。

        Returns:
            实际回放的条目数。
        """
        self.reset()
        return self._replay_range(1, self._trace.entry_count, callback)

    def replay_from(self, sequence: int, callback: ReplayCallback) -> int:
        """从指定序号回放到末尾。

        Args:
            sequence: 起始序号（从 1 开始）。
            callback: 回调。

        Returns:
            实际回放的条目数。
        """
        if sequence < 1:
            sequence = 1
        self._position = sequence - 1
        return self._replay_range(sequence, self._trace.entry_count, callback)

    def replay_to(self, sequence: int, callback: ReplayCallback) -> int:
        """从起点回放到指定序号。

        Args:
            sequence: 结束序号（含）。
            callback: 回调。

        Returns:
            实际回放的条目数。
        """
        if sequence > self._trace.entry_count:
            sequence = self._trace.entry_count
        self.reset()
        return self._replay_range(1, sequence, callback)

    def replay_range(
        self,
        start: int,
        end: int,
        callback: ReplayCallback,
    ) -> int:
        """回放指定序号范围。

        Args:
            start: 起始序号（含，从 1 开始）。
            end: 结束序号（含）。
            callback: 回调。

        Returns:
            实际回放的条目数。
        """
        if start < 1:
            start = 1
        if end > self._trace.entry_count:
            end = self._trace.entry_count
        self._position = start - 1
        return self._replay_range(start, end, callback)

    def replay_step(self, callback: ReplayCallback) -> bool:
        """回放下一条条目。

        Args:
            callback: 回调。

        Returns:
            True 表示已回放一条，False 表示已到末尾。
        """
        if self.is_finished:
            return False
        entry = self._trace.entries[self._position]
        callback(entry)
        self._position += 1
        return True

    # ------------------------------------------------------------
    # 过滤回放
    # ------------------------------------------------------------

    def replay_by_type(
        self,
        event_type: EventType,
        callback: ReplayCallback,
    ) -> int:
        """只回放指定事件类型的条目。

        Args:
            event_type: 事件类型。
            callback: 回调。

        Returns:
            实际回放的条目数。
        """
        count = 0
        for entry in self._trace.entries:
            if entry.event.event_type is event_type:
                callback(entry)
                count += 1
        self._position = self._trace.entry_count
        return count

    def replay_by_category(
        self,
        category: str,
        callback: ReplayCallback,
    ) -> int:
        """只回放指定分类的条目。

        Args:
            category: 事件分类。
            callback: 回调。

        Returns:
            实际回放的条目数。
        """
        count = 0
        for entry in self._trace.entries:
            if entry.event.category == category:
                callback(entry)
                count += 1
        self._position = self._trace.entry_count
        return count

    def replay_terminating(self, callback: ReplayCallback) -> int:
        """只回放终态事件条目。

        Args:
            callback: 回调。

        Returns:
            实际回放的条目数。
        """
        count = 0
        for entry in self._trace.entries:
            if entry.event.is_terminal:
                callback(entry)
                count += 1
        self._position = self._trace.entry_count
        return count

    # ------------------------------------------------------------
    # 跳转
    # ------------------------------------------------------------

    def seek_to_event(self, event_id: str) -> bool:
        """跳转到指定 event_id 的条目之前。

        跳转后 position 指向该条目，下一次 replay_step 会回放它。

        Args:
            event_id: 事件 ID。

        Returns:
            True 表示找到并跳转，False 表示未找到。
        """
        for index, entry in enumerate(self._trace.entries):
            if entry.event_id == event_id:
                self._position = index
                return True
        return False

    def seek_to_sequence(self, sequence: int) -> bool:
        """跳转到指定序号。

        Args:
            sequence: 序号（从 1 开始）。

        Returns:
            True 表示序号合法，False 表示越界。
        """
        if 1 <= sequence <= self._trace.entry_count:
            self._position = sequence - 1
            return True
        return False

    # ------------------------------------------------------------
    # 摘要
    # ------------------------------------------------------------

    def current_entry(self) -> TraceEntry | None:
        """返回当前位置的条目（未回放的下一个）。"""
        if self.is_finished:
            return None
        return self._trace.entries[self._position]

    def next_entry(self) -> TraceEntry | None:
        """返回下一个待回放的条目（不推进位置）。"""
        return self.current_entry()

    def previous_entry(self) -> TraceEntry | None:
        """返回上一个已回放的条目。"""
        if self._position == 0:
            return None
        return self._trace.entries[self._position - 1]

    # ------------------------------------------------------------
    # 内部方法
    # ------------------------------------------------------------

    def _replay_range(
        self,
        start: int,
        end: int,
        callback: ReplayCallback,
    ) -> int:
        """回放 [start, end] 范围的条目。"""
        if start > end:
            return 0
        count = 0
        for sequence in range(start, end + 1):
            entry = self._trace.get_entry_at(sequence)
            if entry is None:
                continue
            callback(entry)
            self._position = sequence
            count += 1
        return count
