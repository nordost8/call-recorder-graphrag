"""Merge per-track segments into an ordered Me / Them dialogue.

No diarization model is involved. The microphone is "me" and system audio is
"them". Consecutive turns by the same speaker are joined when the gap between
them is strictly less than ``gap_s`` (overlaps count as a negative gap and
join). A different speaker in between keeps the two turns apart. Ordering is
by start time, then "me" before "them".
"""

from __future__ import annotations

from collections.abc import Sequence

from dictaphone.core.models import DialogueTurn, Segment, Speaker, TrackName, speaker_for


def merge_dialogue(segments: Sequence[Segment], *, gap_s: float) -> list[DialogueTurn]:
    """Return ordered dialogue turns."""
    prepared: list[Segment] = []
    for segment in segments:
        text = segment.text.strip()
        if not text:
            continue
        track: TrackName = segment.track
        speaker: Speaker = speaker_for(track)
        end = segment.end if segment.end >= segment.start else segment.start
        prepared.append(
            Segment(
                track=track,
                start=segment.start,
                end=end,
                text=text,
                speaker=speaker,
                words=segment.words,
            )
        )
    prepared.sort(key=lambda item: (item.start, 0 if item.speaker == "me" else 1, item.end))
    turns: list[DialogueTurn] = []
    for segment in prepared:
        if turns and turns[-1].speaker == segment.speaker:
            gap = segment.start - turns[-1].end
            if gap < gap_s:
                previous = turns[-1]
                turns[-1] = DialogueTurn(
                    speaker=previous.speaker,
                    track=previous.track,
                    start=previous.start,
                    end=max(previous.end, segment.end),
                    text=f"{previous.text} {segment.text}",
                )
                continue
        turns.append(
            DialogueTurn(
                speaker=segment.speaker,
                track=segment.track,
                start=segment.start,
                end=segment.end,
                text=segment.text,
            )
        )
    return turns
