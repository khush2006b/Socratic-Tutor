import pytest

from app.services.tag_parser import StreamTagFilter, parse_tags, strip_voice_tags

REPLY = (
    "Look at `nums[i]` and [1, 2, 3]. What happens when [PAUSE:1] j moves?[WAIT]\n"
    "[MISCONCEPTION: thinks nums[i] is never revisited]"
    "[CALIBRATION: reasoning_weak][MASTERY: Sliding Window → application]"
    "[TRIGGER_VISUALIZATION: sliding_window][WAIT: 10][PROBLEM_SOLVED]"
)


def stream(text, size, **kwargs):
    f = StreamTagFilter(**kwargs)
    return "".join(f.feed(text[i:i + size]) for i in range(0, len(text), size)) + f.flush()


@pytest.mark.parametrize("size", [1, 2, 3, 7, 13, 1000])
def test_internal_tags_never_reach_the_student(size):
    visible = stream(REPLY, size)
    for leaked in ("MISCONCEPTION", "CALIBRATION", "MASTERY", "TRIGGER", "SOLVED", "PAUSE", "WAIT"):
        assert leaked not in visible
    assert "`nums[i]` and [1, 2, 3]" in visible


@pytest.mark.parametrize("size", [1, 5, 1000])
def test_voice_mode_keeps_only_speech_tags(size):
    visible = stream(REPLY, size, keep_voice_tags=True)
    assert "[PAUSE:1]" in visible and "moves?[WAIT]" in visible
    assert "[WAIT: 10]" not in visible and "CALIBRATION" not in visible


def test_unterminated_tag_is_dropped_but_brackets_survive():
    assert stream("ok [CALIBRATION: reasoning_", 4) == "ok "
    assert stream("array[", 2) == "array["


def test_parse_tags_extracts_everything():
    tags = parse_tags(REPLY)
    assert tags.misconceptions == ["thinks nums[i] is never revisited"]
    assert tags.mastery_events == [{"pattern": "Sliding Window", "level": "application"}]
    assert tags.visualizations == ["sliding_window"]
    assert tags.calibration_signals == ["reasoning_weak"]
    assert tags.wait_seconds == 10
    assert tags.problem_solved
    assert "CALIBRATION" not in tags.clean_text
    assert "[WAIT]" not in strip_voice_tags(tags.clean_text)


def test_invalid_values_are_ignored():
    tags = parse_tags("[MASTERY: DP → wizard][CALIBRATION: nonsense][TRIGGER_VISUALIZATION: heap]")
    assert not tags.mastery_events and not tags.calibration_signals and not tags.visualizations
