"""Dialogue merge: overlaps, joins, and empty tracks."""

from __future__ import annotations

from dictaphone.core.dialogue import merge_dialogue
from dictaphone.core.models import Segment, TrackName, speaker_for


def _seg(track: TrackName, start: float, end: float, text: str) -> Segment:
    return Segment(
        track=track,
        start=start,
        end=end,
        text=text,
        speaker=speaker_for(track),
    )


def test_overlap_keeps_both_ordered_by_start() -> None:
    turns = merge_dialogue(
        [_seg("system", 1.0, 3.0, "them"), _seg("mic", 0.0, 2.0, "me")],
        gap_s=0.8,
    )
    assert [(turn.speaker, turn.text) for turn in turns] == [("me", "me"), ("them", "them")]


def test_same_start_orders_me_before_them() -> None:
    turns = merge_dialogue(
        [_seg("system", 0.0, 1.0, "them"), _seg("mic", 0.0, 1.0, "me")],
        gap_s=0.8,
    )
    assert [turn.speaker for turn in turns] == ["me", "them"]


def test_same_speaker_gap_under_threshold_joins() -> None:
    turns = merge_dialogue(
        [_seg("mic", 0.0, 1.0, "a"), _seg("mic", 1.2, 2.0, "b")],
        gap_s=0.8,
    )
    assert len(turns) == 1
    assert turns[0].text == "a b"
    assert turns[0].end == 2.0


def test_gap_equal_to_threshold_does_not_join() -> None:
    turns = merge_dialogue(
        [_seg("mic", 0.0, 1.0, "a"), _seg("mic", 1.8, 2.0, "b")],
        gap_s=0.8,
    )
    assert [turn.text for turn in turns] == ["a", "b"]


def test_large_gap_does_not_join() -> None:
    turns = merge_dialogue(
        [_seg("mic", 0.0, 1.0, "a"), _seg("mic", 3.0, 4.0, "b")],
        gap_s=0.8,
    )
    assert [turn.text for turn in turns] == ["a", "b"]


def test_same_speaker_overlap_joins() -> None:
    turns = merge_dialogue(
        [_seg("mic", 0.0, 2.0, "a"), _seg("mic", 1.0, 3.0, "b")],
        gap_s=0.8,
    )
    assert len(turns) == 1
    assert turns[0].text == "a b"
    assert turns[0].end == 3.0


def test_different_speaker_between_prevents_join() -> None:
    turns = merge_dialogue(
        [
            _seg("mic", 0.0, 1.0, "a"),
            _seg("system", 1.05, 1.4, "x"),
            _seg("mic", 1.5, 2.0, "b"),
        ],
        gap_s=0.8,
    )
    assert [turn.text for turn in turns] == ["a", "x", "b"]


def test_empty_track_returns_the_other_side() -> None:
    turns = merge_dialogue([_seg("system", 0.0, 1.0, "only")], gap_s=0.8)
    assert len(turns) == 1
    assert turns[0].speaker == "them"
    assert turns[0].track == "system"


def test_whitespace_is_dropped_and_does_not_block_a_join() -> None:
    turns = merge_dialogue(
        [
            _seg("mic", 0.0, 1.0, "a"),
            _seg("mic", 1.2, 1.5, "   "),
            _seg("mic", 1.6, 2.0, "b"),
        ],
        gap_s=0.8,
    )
    assert len(turns) == 1
    assert turns[0].text == "a b"


def test_three_segments_merge_two_mic_before_them() -> None:
    turns = merge_dialogue(
        [
            _seg("system", 3.0, 4.0, "c"),
            _seg("mic", 0.6, 1.0, "b"),
            _seg("mic", 0.0, 0.5, "a"),
        ],
        gap_s=0.8,
    )
    assert [(turn.speaker, turn.text) for turn in turns] == [("me", "a b"), ("them", "c")]


def test_track_wins_over_stored_speaker() -> None:
    segment = Segment(track="mic", start=0.0, end=1.0, text="hello", speaker="them")
    turns = merge_dialogue([segment], gap_s=0.8)
    assert turns[0].speaker == "me"
