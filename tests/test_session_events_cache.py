"""#46 ② 的效果与不变量测试（零 API）。

① 效果：同一份日志反复读 `events` 应当是 **O(1)**（同一个元组对象），不再每次 12 ms；
② 正确性：`append` / `adopt` 之后必须看到新事件（缓存按变更失效），
   而且 `derive_messages()` 的结果与"从零重放"完全一致（缓存不能改变语义）。
"""
from __future__ import annotations

import time

from my_coder.state.session import Session
from my_coder.values.messages import TextBlock, create_user_message


def _fill(session: Session, count: int) -> None:
    for index in range(count):
        session.append('user/message', create_user_message([TextBlock(text=f'm{index}')]),
                       surface_op='append')


def test_events_is_cached_per_change():
    session = Session(id='cache')
    _fill(session, 50)

    first = session.events
    assert session.events is first, '没有变更时不该重新拷贝（这就是 12 ms 的来源）'
    assert len(first) == 50

    session.append('assistant/message', {
        'turn': 1, 'step': 1,
        'message': create_user_message([TextBlock(text='a')]),
    }, surface_op='append')
    second = session.events
    assert second is not first, '变更后必须是新的元组（否则读到旧日志）'
    assert len(second) == 51

    adopted = Session(id='replay')
    adopted.adopt(second[0])
    assert len(adopted.events) == 1, 'adopt 也要让缓存失效'
    adopted.adopt(second[1])
    assert len(adopted.events) == 2


def test_cached_events_do_not_change_semantics():
    """缓存不能改变语义：带压缩（replace）的会话，缓存后的 derive_messages 与重放一致。"""
    live = Session(id='live')
    _fill(live, 6)
    checkpoint_seq = live.events[2].seq
    live.append('user/message', create_user_message([TextBlock(text='<compacted-summary>摘要')]),
                surface_op='replace', shadowed=(checkpoint_seq, live.events[-1].seq))
    _fill(live, 3)
    live.derive_messages()          # 先读一次（让缓存热起来）
    live.append('user/message', create_user_message([TextBlock(text='再来一条')]),
                surface_op='append')

    replayed = Session(id='replay')
    for event in live.events:
        replayed.adopt(event)

    live_texts = [str(m.content) for m in live.derive_messages()]
    replay_texts = [str(m.content) for m in replayed.derive_messages()]
    assert live_texts == replay_texts, '缓存后的投影必须与从零重放逐字节一致'


def test_cached_access_is_flat_in_log_length():
    """效果护栏：42 万事件下，重复读 events 的**总**时间应远小于"每次拷贝"。

    用比值而不是绝对时间（避免机器差异导致 flaky）：一次冷读 vs 之后 200 次热读。
    """
    session = Session(id='big')
    _fill(session, 200_000)
    started = time.perf_counter()
    _ = session.events                  # 冷：一次 O(n) 拷贝
    cold = time.perf_counter() - started
    started = time.perf_counter()
    for _ in range(200):
        _ = session.events              # 热：应为 O(1)
    warm = time.perf_counter() - started
    assert warm < cold, f'热读总耗时应小于单次冷读（cold={cold:.4f}s warm={warm:.4f}s）'


def test_request_snapshot_survives_append_replace_and_replay():
    """请求尾部只对该次调用有效。重放和替换都不能改变已冻结的快照。"""
    session = Session(id='snapshot')
    first = create_user_message([TextBlock(text='正文')])
    extra = create_user_message([TextBlock(text='临时状态')])
    compact = create_user_message([TextBlock(text='摘要')])
    assert session.request_header() is None
    event = session.append('user/message', first, surface_op='append')
    session.append('request/header', {'model': 'first'})
    tail = [extra]
    snapshot = session.request_messages(tail)
    tail.clear()
    assert session.request_messages([]) == (first,)
    assert session.derive_messages() == [first]
    session.append('request/header', {'model': 'last'})
    session.append('user/message', compact, surface_op='replace', shadowed=(event.seq, event.seq))
    replayed = Session(id='replayed')
    for entry in session.events:
        replayed.adopt(entry)
    for current in (session, replayed):
        assert current.request_messages([]) == (compact,)
        assert current.request_messages([extra]) == (compact, extra)
        assert current.request_header() == {'model': 'last'}
        assert current.count_events('user/message') == 2
    assert snapshot == (first, extra)


def test_derived_messages_and_usage_projections_refresh_incrementally():
    """高频请求投影缓存命中，追加新 surface/usage 后仍能立即看到新值。"""
    from my_coder.app.compaction import cache_hit_rate, estimate_context_tokens, session_token_totals

    session = Session(id='projection-cache')
    session.append('user/message', create_user_message([TextBlock(text='hello')]),
                   surface_op='append')
    first = session.derive_messages()
    second = session.derive_messages()
    assert first == second and first is not second

    assistant = create_user_message([TextBlock(text='answer')])
    session.append('assistant/message', {
        'turn': 1, 'step': 1, 'message': assistant,
        'usage': {
            'prompt_tokens': 100, 'completion_tokens': 20,
            'prompt_cache_hit_tokens': 80, 'prompt_cache_miss_tokens': 20,
        },
    }, surface_op='append')
    assert len(session.derive_messages()) == 2
    assert session_token_totals(session) == {
        'input_tokens': 100, 'output_tokens': 20,
        'cache_hit_tokens': 80, 'cache_miss_tokens': 20,
    }
    assert cache_hit_rate(session) == 0.8
    totals = session.usage_totals()
    totals.clear()
    assert session.usage_totals()['input_tokens'] == 100
    assert estimate_context_tokens(session) == 100

    # 最新 assistant 没有 usage 时，当前上下文回退到字符估算，但历史总账保留。
    session.append('assistant/message', {
        'turn': 1, 'step': 2, 'message': create_user_message([TextBlock(text='next')]),
    }, surface_op='append')
    assert estimate_context_tokens(session) == 7
    assert session_token_totals(session)['input_tokens'] == 100

    # 恢复走 adopt 时也必须得到同一份增量投影，不能只在 live append 路径成立。
    replayed = Session(id='projection-cache-replayed')
    for event in session.events:
        replayed.adopt(event)
    assert replayed.derive_messages() == session.derive_messages()
    assert session_token_totals(replayed) == session_token_totals(session)
